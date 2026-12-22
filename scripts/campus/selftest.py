#!/usr/bin/env python3
"""The whole compiler on a made-up building, and proof that the audit can fail.

Two storeys, one wing on the grid and one turned 30 degrees, with a straight
stair, a switchback in the turned wing and a spiral. No PGMaps data needed.
Runs the real-physics walker too when walker/node_modules is installed.
"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

import numpy as np
import shapely as sh
from shapely import affinity

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import build  # noqa: E402
import stairs as st  # noqa: E402

RISE = 4000
TURN = 30


def turned(shape):
    """Into the frame of the wing that is off the grid."""
    return affinity.translate(affinity.rotate(shape, TURN, origin=(0, 0)), 31.2, -3)


def ring(x0, z0, x1, z1, t=0.2):
    return sh.box(x0, z0, x1, z1).difference(sh.box(x0 + t, z0 + t, x1 - t, z1 - t))


def treads(place, lo, n):
    return [(lo + int(round((i + 1) * RISE / n)), place(i)) for i in range(n)]


def make_plan():
    n = 26
    straight = treads(lambda i: sh.box(3 + i * .28, 1, 3.3 + i * .28, 2.6), 0, n)

    def back_and_forth(i):
        if i < 12:
            return turned(sh.box(3.0 + i * .28, 1, 3.28 + i * .28, 2.4))
        if i == 12:
            return turned(sh.box(3 + 12 * .28, 1, 8.0, 4))
        return turned(sh.box(3.0 + (24.6 - i) * .28, 2.6, 3.28 + (24.6 - i) * .28, 4))
    switchback = treads(back_and_forth, 0, 25)

    def wedge(i):
        a = np.radians(np.linspace(i * 15, i * 15 + 15, 4))
        return sh.Polygon([(20 + r * np.cos(t), 9 + r * np.sin(t)) for r, ts in ((2, a), (.4, a[::-1])) for t in ts])
    spiral = treads(wedge, 0, n)
    wells = [sh.box(3, 1, 10.6, 2.6), turned(sh.box(3, 1, 8, 4)), sh.Point(20, 9).buffer(2.05)]

    storeys = {}
    for k, base in enumerate((0, RISE)):
        a, b = sh.box(0, 0, 26, 12), turned(sh.box(0, 0, 20, 10))
        floor = sh.union_all([a, b])
        if k:
            floor = floor.difference(sh.union_all(wells))
        rooms = {f"A{k}{i}": sh.box(4 * i + .2, 7.2, 4 * i + 4, 11.8) for i in range(4)}
        rooms |= {f"B{k}{i}": turned(sh.box(4 * i + 4.2, 6.2, 4 * i + 8, 9.8)) for i in range(3)}
        walls = [ring(0, 0, 26, 12), turned(ring(0, 0, 20, 10)), sh.box(0, 7, 16, 7.2), turned(sh.box(4, 6, 20, 6.2))]
        walls += [sh.box(4 * i, 7, 4 * i + .2, 12) for i in range(1, 5)]
        walls += [turned(sh.box(4 * i, 6, 4 * i + .2, 10)) for i in range(1, 5)]
        doors = [(base, sh.box(4 * i + 1.5, 7, 4 * i + 2.5, 7.2), "door") for i in range(4)]
        doors += [(base, turned(sh.box(4 * i + 5.5, 6, 4 * i + 6.5, 6.2)), "door") for i in range(2)]   # B?2 has none
        link = sh.box(24, 3.0, 30, 5.4)
        body = sh.union_all(walls).difference(link).difference(sh.union_all([d for _, d, _ in doors]))
        if not k:
            front = sh.box(12, 0, 13.6, .2)
            body = body.difference(front)
            doors.append((base, front, "exterior"))
        body = body.intersection(sh.union_all([a, b]))
        storeys[str(k + 1)] = dict(
            storey=str(k + 1), levels=[base], glass=[], seats=[], rails=[],
            slabs=[(base, "floor", p) for p in sh.get_parts(sh.union_all([floor, link]))]
            + [(base, "office", p) for p in rooms.values()],
            walls=[(base, p) for p in sh.get_parts(body) if p.geom_type == "Polygon"], doors=doors,
            treads=[(h, p, False) for h, p in straight + switchback + spiral] if not k else [],
            rooms={name: (base, p) for name, p in rooms.items()})
    spots, index = [], {}
    for s, v in storeys.items():
        for name, (_, p) in v["rooms"].items():
            index[name] = len(spots)
            spots.append((int(s) - 1, p.centroid.x * 1000, p.centroid.y * 1000))
    pos = np.array(spots)
    raw = dict(storeys=["1", "2"], targets=dict(stairs=[]), others=[],
               rooms=[[name, name, name, "T", spots[i][0], *spots[i][1:], [i]] for name, i in index.items()])
    graph = dict(raw=raw, storeys=["1", "2"],
                 nodes=dict(storey=pos[:, 0].astype(int), x=pos[:, 1], z=pos[:, 2], height=np.full(len(pos), 100)),
                 edges={"from": [0] + [1] * (len(pos) - 2), "to": [1] * (len(pos) - 1),
                        "length": [1000] * (len(pos) - 1), "kind": [0] * (len(pos) - 1)})
    gx, gz = np.meshgrid(np.arange(-30, 80, 2.0), np.arange(-30, 50, 2.0))
    return dict(storeys=storeys, graph=graph, lifts={}, entrances=[], bases={"1": 0, "2": RISE},
                table={0: 0, RISE: 1}, ground=np.c_[gx.ravel(), gz.ravel(), np.zeros(gx.size)])


def check(ok, what):
    print(("ok    " if ok else "FAIL  ") + what)
    return ok


def audit(out):
    run = subprocess.run([sys.executable, HERE / "audit.py", out], capture_output=True, text=True)
    return run.returncode, json.loads((out / "audit.json").read_text()) if not run.stderr else run.stderr


def ladder_works():
    """A shaft with room for nothing else must end in a ladder."""
    w = build.World((7, 7), -2, 9)
    for y in range(-1, 6):
        for r in range(7):
            for c in range(7):
                if y in (-1, 3):
                    w.put(r, c, y, "minecraft:stone", "floor")
                elif (r, c) in ((2, 3), (4, 3), (3, 2)):
                    w.put(r, c, y, "minecraft:stone", "wall")
    w.drop(3, 3, 3)
    f = st.Flight("shaft", 0, 4000, [], cells={(3, 3): 2.0})

    def near(cells, y, reach):
        return [(r, c, y) for r, c in ((3, 4),) if w.kind(r, c, y - 1) == "floor" and w.kind(r, c, y) == "air"]
    return st.ladder(w, f, 0, 4, near, [(3, 3)]) and f.option == "ladder"


def main():
    good = check(ladder_works(), "a shaft too tight for stairs gets a ladder")
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp)
        b = build.Builder(make_plan())
        b.lay_out()
        b.build(out)
        good &= check(sum(len(l.lean) for l in b.layers) == 0, "every wall of the turned wing lies on the grid")
        good &= check(sum(r["squeezed"] for r in b.report["snap"].values()) == 0, "no room lost its width")
        good &= check(len(b.flights) == 3 and all(f.option for f in b.flights),
                      f"three stairs solved: {[(f.id, f.option) for f in b.flights]}")
        code, found = audit(out)
        good &= check(code == 0, f"everything is reached by stairs alone {'' if code == 0 else found}")
        good &= check(b.report["reconciled"].get("opened: shut room", 0)
                      + b.report["reconciled"].get("opened: walking network", 0) >= 1, "a room drawn without a door got one")
        walker = HERE.parents[1] / "walker"
        if (walker / "node_modules").is_dir():
            for extra in ([], ["--tour", out / "tours.json"]):
                run = subprocess.run(["node", walker / "walk_stairs.mjs", out, *extra], capture_output=True, text=True)
                good &= check(run.returncode == 0, "real physics: " + (run.stdout.strip().splitlines() or [run.stderr])[-1])
        else:
            print("skip  real physics (cd walker && npm ci)")

        # An audit that cannot fail proves nothing: break each stair both ways.
        rows = (out / "blocks.csv").read_text().splitlines()
        for s in json.loads((out / "stairs.json").read_text())["stairs"]:
            x, y, z = s["path"][len(s["path"]) // 2]
            step = f"{x},{y - 1},{z},"
            (out / "blocks.csv").write_text("\n".join(r for r in rows if not r.startswith(step)) + "\n")
            _, found = audit(out)
            good &= check(found["stairs"]["broken"] == [s["id"]] and walk_one(walker, out, s["id"]) is not True,
                          f"a step taken out of '{s['id']}' is noticed")
        (out / "blocks.csv").write_text("\n".join(rows) + "\n")
    print("campus self-test " + ("passed" if good else "FAILED"))
    return not good


def walk_one(walker, out, name):
    """True/False from the physics walker, None when it is not installed."""
    if not (walker / "node_modules").is_dir():
        return None
    run = subprocess.run(["node", walker / "walk_stairs.mjs", out, "--only", name], capture_output=True, text=True)
    return run.returncode == 0


if __name__ == "__main__":
    sys.exit(main())
