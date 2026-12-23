#!/usr/bin/env python3
"""Stage 1 for the two detached buildings: 14 Northern Sport Centre and
11 Enhanced Forestry Laboratory.

    facility.py path/to/PGMaps 14 out/campus-14/plan.pkl

They are drawn in another format, in their own frame, so each becomes a plan
of its own with the same fields as source.py's and goes through the same
stages into a world of its own.
"""
from __future__ import annotations

import gzip
import json
import pickle
import sys
from pathlib import Path

import numpy as np
import shapely as sh

sys.path.insert(0, str(Path(__file__).resolve().parent))
from source import PAGE, decode, merge, read_graph, slopes, split, survey, windows  # noqa: E402

SHELLS = {"14": "sport", "11": "lab"}
USES = {"gym": "meeting", "field": "study", "walkway": "walkway", "change": "washroom", "washroom": "washroom",
        "desk": "retail", "fitness": "lab", "clinic": "staff", "office": "office", "court": "meeting",
        "track": "dining", "lab": "lab"}


def frame(place):
    """Longitude and latitude -> metres in this building's own drawings (mapFloors.ts, venueFrame)."""
    R = 6378137.0
    lng0, lat0 = place["center"]
    k = np.cos(np.radians(lat0))
    c, s = np.cos(place["angle"]), np.sin(place["angle"])

    def north(v):
        return R * np.log(np.tan(np.pi / 4 + np.radians(v) / 2))

    def to_local(lng, lat):
        east, south = R * np.radians(lng - lng0) * k, -(north(lat) - north(lat0)) * k
        return np.stack([east * c - south * s, east * s + south * c], -1) + place["anchor"]
    return to_local


def read(root, code):
    root = Path(root)
    floors = {f["id"]: f for f in json.loads((root / PAGE / "facility-floors.json").read_text())["floors"]}
    details = json.loads((root / PAGE / "facility-cells.json").read_text())
    place = json.loads((root / PAGE / "floor-placement.json").read_text())["facilities"][code]
    lifts_up = place["elevations"]
    ground = min(lifts_up.values())
    bases = {k: int(round((v - ground) * 1000)) for k, v in lifts_up.items()}

    def quads(v, omit=()):
        q = np.array(v, float).reshape(-1, 4, 2) / 10
        return [p for i, t in enumerate(q) if i not in omit
                for p in sh.get_parts(sh.make_valid(sh.Polygon(t))) if p.geom_type == "Polygon" and p.area > 1e-4]

    def triangles(v, unit, omit=()):
        t = np.array(v, float).reshape(-1, 3, 2) / unit
        return [sh.Polygon(p) for i, p in enumerate(t) if i not in omit and sh.Polygon(p).area > 1e-6]
    storeys = {}
    for key, base in bases.items():
        plan, more = floors[key], details[key]
        name = key.split("-")[1]
        steps = more["steps"]
        fill = triangles(plan["fill"], 10, set(steps["omit"])) + triangles(steps["fill"], 1000) \
            + triangles(more.get("passages") or [], 1000)
        whole = sh.union_all([p.buffer(0.02) for p in fill])
        out = dict(storey=name, levels=[base], glass=[], seats=[], rails=[], rooms={},
                   slabs=[(base, "floor", p) for p in merge(fill, 0.02)])
        # The drawings' walls are 100 mm lines: give them a body to line up with.
        out["walls"] = [(base, p) for p in merge(quads(plan["walls"], set(more.get("omitWalls") or []))
                                                 + quads(more["walls"]), 0.02)]
        out["doors"] = []
        for a, b, c, d in np.array(plan["doors"] + more["doors"], float).reshape(-1, 4) / 10:
            span = np.array([c - a, d - b])
            if not 0.5 < np.hypot(*span) < 6:
                continue
            side = np.array([-span[1], span[0]]) / np.hypot(*span) * 0.7
            mid = np.array([a + c, b + d]) / 2
            both = all(whole.contains(sh.Point(mid + s * side)) for s in (1, -1))
            out["doors"].append((base, sh.LineString([(a, b), (c, d)]).buffer(0.12, cap_style="flat"),
                                 "door" if both else "exterior"))
        for i, cell in enumerate(more["cells"]):
            shape = sh.Polygon()
            for ring in cell["rings"]:
                shape = shape.symmetric_difference(sh.make_valid(sh.Polygon(np.array(ring, float).reshape(-1, 2) / 1000)))
            out["rooms"][cell.get("number") or f"{key} {cell['use']} {i}"] = (base, shape)
            out["slabs"] += [(base, USES.get(cell["use"], "other"), p) for p in sh.get_parts(shape)
                             if p.geom_type == "Polygon"]
        out["treads"] = [(base + int(t[0]), sh.Polygon(np.array(t[1:], float).reshape(4, 2) / 1000), False)
                         for t in steps["tops"]]
        storeys[name] = out
    g = read_graph(root)
    names = g["storeys"]
    lifts = []
    start = np.cumsum(g["edges"]["from"])
    for a, d, kind in zip(start, g["edges"]["to"], g["edges"]["kind"]):
        for i in (a, a + d):
            s = names[g["nodes"]["storey"][i]]
            if kind == 5 and s in bases and s not in [q["key"] for q in lifts]:
                lifts.append(dict(key=s, storey=s.split("-")[1], y=bases[s] / 1000, unsure=False,
                                  at=(g["nodes"]["x"][i] / 1000, g["nodes"]["z"][i] / 1000)))

    lng, lat, h = survey(root)
    xy = frame(place)(lng, lat)
    near = np.abs(xy - xy.mean(0) * 0 - place["anchor"]).max(1) < 160
    # The highest storey rings its halls (a running track over a field): one roof.
    top = max(bases.values())
    ring = sh.union_all([p for h, _, p in storeys[max(storeys)]["slabs"]]).buffer(0.6)
    roofs = [(top + 3000, sh.Polygon(p.exterior)) for p in sh.get_parts(ring)]
    shell = decode(gzip.decompress((root / PAGE / f"{SHELLS[code]}-exterior.bin").read_bytes()))[0]
    return dict(storeys=storeys, graph=g, roofs=roofs, slopes=slopes(shell),
                panes=split(*windows(shell)), lifts={f"Lift {code}": lifts} if lifts else {}, entrances=[],
                bases=bases, table={mm: i for i, mm in enumerate(sorted(bases.values()))},
                ground=np.c_[xy[near], h[near] - ground])


if __name__ == "__main__":
    plan = read(sys.argv[1], sys.argv[2])
    out = Path(sys.argv[3])
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(pickle.dumps(plan))
    for s in plan["storeys"].values():
        print(s["storey"], s["levels"], {k: len(v) for k, v in s.items() if k not in ("storey", "levels")})
    print("ground", len(plan["ground"]), "lifts", plan["lifts"])
