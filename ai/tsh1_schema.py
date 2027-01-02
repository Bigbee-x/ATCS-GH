"""Normalisation scales of the corridor's 46-value observation, without SUMO or TraCI.

ai/tsh1_corridor.py divides received measurements by these to rebuild the
state CorridorEnv makes. scripts/validate_deployment_contracts.py checks that
they still equal the constants in ai/corridor_env.py.
"""
MAX_QUEUE_LANE = 75.0
MAX_SPEED = 13.89
MAX_WAIT = 1200.0
MAX_QUEUE = 150.0
MAX_PHASE_T = 96.0
MAX_PED_QUEUE = 15.0
