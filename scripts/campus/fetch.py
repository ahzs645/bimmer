#!/usr/bin/env python3
"""Pin the PGMaps files the campus is compiled from in this repository.

    fetch.py [PGMaps folder or git address] [--ref REF] [--to campus/source]

Copies only what source.py and facility.py read (about 9 MB), under the same
paths, and writes SOURCE.json: which commit, and a checksum of every file. So
the campus builds from a plain clone of this repository, and `git diff` shows
exactly when the source moved. PGMaps itself is never written to.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ADDRESS = "https://github.com/ahzs645/PGMaps"
PAGE = "src/pages/dev-indoor-maps/"
FILES = [PAGE + n for n in (
    "floor-details-B.bin", "floor-details-1.bin", "floor-details-2.bin", "floor-details-3.bin",
    "floor-details-4.bin", "campus-stats.bin", "campus-exterior.bin", "sport-exterior.bin", "lab-exterior.bin", "campus-ground.bin",
    "campus-ground.json", "fifth-plans.bin", "fifth-stairs.bin", "fifth-alignment.json",
    "unbc-187676.geojson", "floor-placement.json", "entrances.json", "facility-cells.json", "campus-paths.json", "trails.json", "unbc-roads.geojson", "unbc-187677.geojson",
    "unbc-187629.geojson", "courtyard.ts")] + [
    "scripts/indoor-maps/visitor.zip", "scripts/indoor-maps/photo_roofs.py", "LICENSE"]
# What came later, where the commit has it. A name that ends in / is all the .json files of a folder.
NEWER = ["scripts/indoor-maps/lidar_roofs.py"] + [PAGE + n for n in (
    "outdoor-pieces.json", "loading-bay.json", "outside/", "building-materials.json", "campus-roads.json", "campus-site.json",
    "campus-gardens.json", "campus-scenery.json", "campus-marks.json", "outdoor-seats.json", "closed-areas.json",
    "indoor-halls.json", "indoor-materials.json", "locker-banks.json", "door-leaves.json", "door-looks.json", "room-names.json",
    "room-windows.json", "lift-doors.json", "approaches.json")]
DIRECTORY, OFFICES = PAGE + "campus-directory.json", PAGE + "room-offices.json"


def git(folder, *args, text=True):
    return subprocess.run(["git", "-C", str(folder), *args], check=True, capture_output=True, text=text).stdout


def offices(directory):
    """Of the campus directory only which office, service or club has a room, the one with the fewest rooms.
    The people in it are left where they are."""
    at = {}
    for g in json.loads(directory).get("groups", []):
        for r in g.get("rooms", []):
            at.setdefault(r["room"], []).append((len(g["rooms"]), g["name"]))
    return (json.dumps({k: min(v)[1] for k, v in sorted(at.items())}, indent=0, ensure_ascii=False) + "\n").encode()


def fetch(where, ref, to):
    to = Path(to)
    with tempfile.TemporaryDirectory() as tmp:
        repo = Path(where)
        if not repo.is_dir():
            repo = Path(tmp) / "pgmaps"
            subprocess.run(["git", "clone", "-q", "--depth", "1", "--filter=blob:none", "--no-checkout",
                            *(["--branch", ref] if ref else []), where, str(repo)], check=True)
            ref = None
        ref = ref or "HEAD"
        commit, date = git(repo, "log", "-1", "--format=%H %cI", ref).split()
        # Read everything before writing anything: a renamed file stops here.
        there = set(git(repo, "ls-tree", "--name-only", commit, "scripts/indoor-maps/", PAGE, PAGE + "outside/").split())
        newer = [g for f in NEWER for g in (sorted(t for t in there if t.startswith(f) and t.endswith(".json")) if f.endswith("/") else [f])]
        files = FILES + [f for f in newer if f in there]
        data = {f: git(repo, "show", f"{commit}:{f}", text=False) for f in files}
        if DIRECTORY in there:
            files, data[OFFICES] = files + [OFFICES], offices(git(repo, "show", f"{commit}:{DIRECTORY}", text=False))
    old = json.loads((to / "SOURCE.json").read_text()) if (to / "SOURCE.json").exists() else {}
    sums = {f: hashlib.sha256(b).hexdigest() for f, b in data.items()}
    changed = [f for f in files if old.get("files", {}).get(f) != sums[f]]
    for f in changed:
        (to / f).parent.mkdir(parents=True, exist_ok=True)
        (to / f).write_bytes(data[f])
    gone = [f for f in old.get("files", {}) if f not in files]
    for f in gone:                                            # PGMaps took it away, or nothing here reads it any more
        (to / f).unlink(missing_ok=True)
    if changed or gone or not old:
        (to / "SOURCE.json").write_text(json.dumps(dict(
            repository=ADDRESS, commit=commit, date=date, files=sums), indent=1) + "\n")
    return commit, date, changed


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("where", nargs="?", default=ADDRESS)
    ap.add_argument("--ref", help="branch, tag or commit (default: what is checked out, or the default branch)")
    ap.add_argument("--to", default="campus/source")
    a = ap.parse_args()
    try:
        commit, date, changed = fetch(a.where, a.ref, a.to)
    except subprocess.CalledProcessError as e:
        err = e.stderr.decode() if isinstance(e.stderr, bytes) else e.stderr
        sys.exit(f"could not read PGMaps: {err or e}")
    print(f"PGMaps {commit[:9]} of {date}: " + (f"{len(changed)} files changed" if changed else "nothing new for the campus"))
    for f in changed:
        print("  " + f)


if __name__ == "__main__":
    main()
