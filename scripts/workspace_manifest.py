#!/usr/bin/env python3
"""Record and compare hashes of the corridor's control and presentation inputs.

Control results depend on the traffic/control manifest only: SUMO network,
demand, services, schemas, policies and the Python runtime. Presentation files
(Godot scripts, scenes, shaders, artwork, dashboard pages) are recorded
separately, so an art change is visible without invalidating numerical results.

    python scripts/workspace_manifest.py --output logs/RUN/manifest-before.json
    python scripts/workspace_manifest.py --compare A.json B.json
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
from importlib.metadata import PackageNotFoundError, version
import json
from pathlib import Path
import platform
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]

# Ordered by meaning. Globs are resolved relative to the project root.
CATEGORIES = {
    "control_source": ["ai/*.py", "scripts/*.py"],
    "network_demand": ["simulation/*.xml", "simulation/*.sumocfg"],
    "services_schemas": ["visualizer/assets/transit/stations.json",
                         "visualizer/assets/network/corridor.json", "docs/*.schema.json"],
    "models": ["ai/checkpoints/corridor/best_*.pth", "ai/checkpoints/corridor/manifest.json"],
    "presentation": ["visualizer/scripts/*.gd", "visualizer/tools/*.gd", "visualizer/*.tscn",
                     "visualizer/scenes/**/*.tscn", "visualizer/shaders/*", "visualizer/project.godot",
                     "dashboard/**/*"],
}
PACKAGES = ("torch", "numpy", "eclipse-sumo", "libsumo")


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def _git(*args: str) -> str | None:
    try:
        return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True,
                              text=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def collect() -> dict:
    files = {}
    for category, patterns in CATEGORIES.items():
        rows = {}
        for pattern in patterns:
            for path in sorted(ROOT.glob(pattern)):
                if not path.is_file() or "__pycache__" in path.parts or path.suffix == ".uid":
                    continue
                stat = path.stat()
                rows[str(path.relative_to(ROOT))] = {
                    "sha256": sha256(path), "bytes": stat.st_size,
                    "modified": datetime.fromtimestamp(stat.st_mtime, timezone.utc).isoformat()}
        files[category] = rows
    packages = {}
    for name in PACKAGES:
        try:
            packages[name] = version(name)
        except PackageNotFoundError:
            packages[name] = None
    status = _git("status", "--porcelain")
    return {
        "recorded": datetime.now(timezone.utc).isoformat(),
        "root": str(ROOT),
        "python": sys.version, "platform": platform.platform(), "packages": packages,
        "git": {"head": _git("rev-parse", "HEAD"), "branch": _git("rev-parse", "--abbrev-ref", "HEAD"),
                "dirty": [] if not status else status.splitlines()},
        "files": files,
        # One digest per category: the control cache keys on the first four only.
        "digests": {category: hashlib.sha256(json.dumps({p: r["sha256"] for p, r in rows.items()},
                    sort_keys=True).encode()).hexdigest() for category, rows in files.items()},
    }


def compare(before: dict, after: dict) -> dict:
    changes = {}
    for category in sorted(set(before["files"]) | set(after["files"])):
        old, new = before["files"].get(category, {}), after["files"].get(category, {})
        changed = sorted(p for p in set(old) & set(new) if old[p]["sha256"] != new[p]["sha256"])
        added, removed = sorted(set(new) - set(old)), sorted(set(old) - set(new))
        if changed or added or removed:
            changes[category] = {"changed": changed, "added": added, "removed": removed}
    return changes


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--output", help="Write a new manifest here")
    parser.add_argument("--compare", nargs=2, metavar=("BEFORE", "AFTER"),
                        help="Report differences between two manifests (AFTER may be 'current')")
    args = parser.parse_args()
    if args.compare:
        before = json.loads(Path(args.compare[0]).read_text())
        after = collect() if args.compare[1] == "current" else json.loads(Path(args.compare[1]).read_text())
        result = compare(before, after)
        print(json.dumps(result, indent=2))
        sys.exit(1 if any(c in result for c in ("control_source", "network_demand", "services_schemas", "models")) else 0)
    manifest = collect()
    if args.output:
        path = Path(args.output)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(manifest, indent=2) + "\n")
    print(json.dumps({"recorded": manifest["recorded"], "git": manifest["git"]["head"],
                      "digests": manifest["digests"],
                      "counts": {c: len(r) for c, r in manifest["files"].items()}}, indent=2))


if __name__ == "__main__":
    main()
