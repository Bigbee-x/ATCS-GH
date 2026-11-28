#!/usr/bin/env python3
"""Corridor observation, model-bundle and sensor-boundary regressions (no SUMO socket)."""
from pathlib import Path
import copy
import sys
import tempfile
import unittest
from types import SimpleNamespace
import torch
ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'ai'),str(ROOT/'scripts')]
import tsh1_schema
import corridor_env
from tsh1_interface import LaneSpeedBlend,FrameValidationError,validate_frames
from tsh1_corridor import CorridorMap,SCHEMA
from corridor_bundle import settings,write_manifest
from corridor_env import CorridorEnv
from train_corridor_deployment import calibration_factor
from crossing_safety import CrossingSafety
from corridor_env import JUNCTIONS

# J0's surveyed arm map; the frame checks are the same for every junction.
ARMS=CorridorMap().arms['J0']


def frames(time=100,limited=True):
    return [{'schema':SCHEMA,'junction':'J0','arm':arm,'edge':cfg['edge'],
             'sample_time':time,'range_m':200.0 if limited else None,
             'corner':{'area':cfg['corner'],'persons':1},
             'lanes':[{'lane':lane,'lane_length_m':1500.0,'speed_limit_ms':13.89,'vehicles':2,
                       'halting':1,'wait_sum_s':10.0,'window_speed_ms':5.0,'queue_at_range_edge':False,
                       'tracks':[{'track':lane+':a','distance_m':190.0,'speed_ms':10.0},
                                 {'track':lane+':b','distance_m':10.0,'speed_ms':0.0}]} for lane in cfg['lanes']]}
            for arm,cfg in ARMS.items()]


def check(group,**options):
    validate_frames(group,arms=ARMS,junction='J0',schema=SCHEMA,**options)


def blend():
    return LaneSpeedBlend(200,arms=ARMS,junction='J0',schema=SCHEMA)


class Contracts(unittest.TestCase):
    def test_crossing_guard_preserves_right_turn_yellow(self):
        occupied=set()
        api=SimpleNamespace(simulation=SimpleNamespace(getTime=lambda:0),
            edge=SimpleNamespace(getLastStepPersonIDs=lambda edge: ['ped'] if edge in occupied else []),
            # Empty junction box and exit lanes (the guard also scans exit lanes for
            # vehicles whose rear is still inside, 28 Nov 2026).
            lane=SimpleNamespace(getLastStepVehicleNumber=lambda lane: 0, getLastStepVehicleIDs=lambda lane: []),
            trafficlight=SimpleNamespace(setRedYellowGreenState=lambda *args:None))
        configs={j:c.phase_signals for j,c in JUNCTIONS.items()}
        guard=CrossingSafety(api,ROOT/'simulation/corridor.net.xml')
        # Real sequences: a yellow follows its own green. Right turns that were
        # green with the through movement keep their yellow (14 Nov fix).
        for green,yellow in ((0,2),(3,5)):
            guard.apply({j:signals[green] for j,signals in configs.items()})
            requested={j:signals[yellow] for j,signals in configs.items()}
            guard.apply(requested)
            for j,links in guard.links.items():
                for index,link in links.items():
                    if link['dir']=='r' and requested[j][index] in 'yY':
                        self.assertEqual(guard.states[j][index],requested[j][index])
        for phase in (1,4):
            guard.apply({j:signals[phase] for j,signals in configs.items()})
            for j,links in guard.links.items():
                for index,link in links.items():
                    if link['dir']=='r': self.assertEqual(guard.states[j][index],'r')
        # 26 Nov: after a protected left the axis's through and right links were
        # red, so its yellow must not light them (no phantom yellow).
        for left,yellow in ((1,2),(4,5)):
            guard.apply({j:signals[left] for j,signals in configs.items()})
            guard.apply({j:signals[yellow] for j,signals in configs.items()})
            for j,links in guard.links.items():
                for index,link in links.items():
                    if link['dir'] in ('s','r') and configs[j][left][index] not in 'Gg':
                        self.assertEqual(guard.states[j][index],'r',(j,index,'phantom yellow'))
    def test_sensor_scales_match_corridor_env(self):
        for name in ('MAX_QUEUE_LANE','MAX_SPEED','MAX_WAIT','MAX_QUEUE','MAX_PHASE_T','MAX_PED_QUEUE'):
            self.assertEqual(getattr(tsh1_schema,name),getattr(corridor_env,name),name)
    def test_window_speed_cannot_silently_replace_whole_lane_speed(self):
        with self.assertRaisesRegex(FrameValidationError,'Whole-lane speed'): check(frames())
        check(frames(),require_whole_lane_speed=False)
    def test_estimator_needs_only_wire_frames(self):
        observed=blend().update(frames())
        hidden=(1/120)*1300/10
        expected=(10+hidden*10)/(2+hidden)
        self.assertAlmostEqual(observed[0]['lanes'][0]['lane_speed_ms'],expected)
        self.assertEqual(observed[0]['lanes'][0]['speed_basis'],'estimated_whole_lane')
        check(observed,now=100)
    def test_missing_duplicate_wrong_lane_or_corner_rejected(self):
        malformed=[]
        f=frames(limited=False); f.pop(); malformed.append(f)
        f=frames(limited=False); f[1]=copy.deepcopy(f[0]); malformed.append(f)
        f=frames(limited=False); f[0]['lanes'][0]['lane']='WRONG'; malformed.append(f)
        f=frames(limited=False); del f[0]['corner']['persons']; malformed.append(f)
        f=frames(limited=False); f[0]['schema']='atcs-gh/tsh1-arm/1'; malformed.append(f)
        for f in malformed:
            with self.assertRaises(FrameValidationError): check(f)
    def test_invalid_counts_and_nonfinite_values_rejected(self):
        for key,value in [('halting',3),('vehicles',-1),('window_speed_ms',float('nan')),('wait_sum_s',float('inf'))]:
            f=frames(limited=False); f[0]['lanes'][0][key]=value
            with self.assertRaises(FrameValidationError): check(f)
    def test_freshness_and_synchronization(self):
        check(frames(limited=False),now=100)
        with self.assertRaisesRegex(FrameValidationError,'Stale'): check(frames(101,False),now=105)
        f=frames(limited=False); f[0]['sample_time']=99
        with self.assertRaisesRegex(FrameValidationError,'synchronized'): check(f,now=100)
    def test_truncated_queue_requires_explicit_research_opt_in(self):
        f=blend().update(frames()); f[0]['lanes'][0]['queue_at_range_edge']=True
        with self.assertRaisesRegex(FrameValidationError,'boundary'): check(f,now=100)
        check(f,allow_truncated=True)
    def test_estimator_does_not_double_count_replayed_frames(self):
        estimator=blend(); estimator.update(frames())
        with self.assertRaisesRegex(FrameValidationError,'advancing'): estimator.update(frames())
    def test_bad_batch_cannot_change_estimator_history(self):
        estimator=blend()
        bad=frames(); bad[-1]['lanes'][-1]['tracks'][0]['distance_m']=201
        with self.assertRaises(FrameValidationError): estimator.update(bad)
        self.assertFalse(estimator.entries); self.assertFalse(estimator.seen)
        estimator.update(frames())
    def test_model_manifest_rejects_feature_and_checkpoint_mismatch(self):
        with tempfile.TemporaryDirectory() as d:
            directory=Path(d)
            for j in ('J0','J1','J2'): (directory/f'best_{j}.pth').write_bytes(j.encode())
            write_manifest(directory,'fullness')
            self.assertEqual(settings(directory)['occupancy_feature'],'fullness')
            (directory/'best_J1.pth').write_bytes(b'different training run')
            with self.assertRaisesRegex(ValueError,'J1 checkpoint'): settings(directory)
    def test_input_configuration_is_per_environment(self):
        legacy=CorridorEnv(occupancy_feature='legacy'); full=CorridorEnv(occupancy_feature='fullness')
        self.assertEqual(legacy.occupancy_feature,'legacy'); self.assertEqual(full.occupancy_feature,'fullness')
        with self.assertRaises(ValueError): CorridorEnv(occupancy_feature='percent')
    def test_calibration_preserves_first_layer_for_unsaturated_links(self):
        torch.manual_seed(1)
        layer=torch.nn.Linear(46,256)
        transferred=copy.deepcopy(layer)
        factor=calibration_factor()
        with torch.no_grad(): transferred.weight[:,45].mul_(factor)
        new=torch.rand(64,46); old=new.clone(); old[:,45]*=factor
        torch.testing.assert_close(layer(old),transferred(new),rtol=1e-6,atol=1e-7)

if __name__=='__main__':unittest.main(verbosity=2)
