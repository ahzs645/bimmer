#!/usr/bin/env python3
"""Stage 1: read the PGMaps indoor map into one neutral plan.

PGMaps publishes UNBC as *drawings*: coloured triangles per floor, a cut at
610 mm, and a routing graph. The colours are semantic (each material of the
drawing is one RGB), so they can be read back into the things a building is
made of: slabs, walls, glazing, doors, treads, rooms. Nothing downstream knows
the drawing format; a different source only has to produce the same dict.

Axes everywhere: metres, x right, z down the plan, y up from Floor 1's datum.

    source.py <pgmaps checkout> out/campus/plan.pkl
"""
from __future__ import annotations

import ast
import collections
import gzip
import json
import pickle
import struct
import sys
import zipfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import shapely as sh
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

PAGE = "src/pages/dev-indoor-maps"
STOREYS = ("B", "1", "2", "3", "4")
# storeyElevation() - floor1 in mapFloors.ts: what a drawing's own y=0 stands for.
BASE_MM = {"B": -2200, "1": -1000, "2": 4400, "3": 7400, "4": 10400, "5": 13400}

WALL_CAP, GLASS_CAP, EXTERIOR_DOOR = 0xDEDED9, 0x557E8C, 0x83B9EB
SILL = 0x9ECBF1
TREADS = (0xBDD5C9, 0xC8DED2, 0xBCD7D0, 0x90B6AE)
SEATS = (0xF7AF52, 0xF8B65F, 0xF9BD6A, 0xFBC373, 0xFCC97C, 0xFDCF84, 0xFED58B)
RAIL = 0x305465
HANDRAIL = (0x406576, 0x274654)
FLOOR = 0xF7F7F5
WALK, STAFF = 0xDCEBF2, 0xDFB6BD
RAMP = 0xD5EEF6, 0xD3D6D4                # a ramp, and the side aisle of a lecture theatre
USES = {0xFFCE7C: "teaching", 0xBBA9E6: "lab", 0xA1D9BF: "study", 0xFFDB95: "meeting",
        0xC9B9ED: "office", 0xEAB9D4: "retail", 0xF7CEA0: "dining", 0xDCD7ED: "suite",
        0xF1F2F4: "other", 0xBCE7F1: "washroom"}
PAINT = {FLOOR: "floor", WALK: "walkway", STAFF: "staff", **USES}


def decode(raw):
    """One packed drawing: (triangles[n,3,(x,y,z,rgb)], common, plain, labels)."""
    version, n, size, common, plain = struct.unpack_from("<5I", raw)
    if version != 1:
        raise ValueError("Unknown drawing format")
    data = np.frombuffer(raw, "<i4", n * 4, 20).reshape(4, n).T
    order = np.frombuffer(raw, "<i4", size, 20 + n * 16).cumsum()
    return data[order].reshape(-1, 3, 4), common // 3, plain // 3, raw[20 + 16 * n + 4 * size:]


def load_floor(root, storey):
    """Triangles with absolute heights, exactly the ones PGMaps shows.

    Applies the drawing's own corrections: retired triangles, and plain walls
    in place of posts and boxed columns (`plainWalls` in roomAreas.ts).
    """
    with zipfile.ZipFile(root / "scripts/indoor-maps/visitor.zip") as z:
        name = next(n for n in z.namelist() if n.startswith(f"assets/{storey}-"))
        base, common, _, labels = decode(gzip.decompress(z.read(name)))
    raw = gzip.decompress((root / PAGE / f"floor-details-{storey}.bin").read_bytes())
    end = 4 + struct.unpack_from("<I", raw)[0]
    detail, dcommon, _, _ = decode(raw[4:end])
    meta = json.loads(raw[end:])

    shown = np.ones(len(base), bool)
    shown[np.array(meta["overhead"], int) // 3] = False
    dshown = np.ones(len(detail), bool)
    patch = meta.get("posts")
    if patch:
        shown[np.cumsum(patch["omit"])] = False
        dshown[np.cumsum(patch["hide"])] = False
        points = np.cumsum(np.array(patch["points"]), axis=1).T
        added = points[np.cumsum(patch["indices"])].reshape(-1, 3, 4) if patch["indices"] else None
    # A tread retired from one floor's view because something hides it is still
    # a tread. Keep those out of `shown` but hand them to the stair reader.
    base = base.copy()
    base[:, :, 1] += BASE_MM[storey]
    parts = [base[shown], detail[dshown]]
    if patch and added is not None:
        parts.append(added)
        for key, rings in patch["rooms"].items():
            meta["rooms"][key][1] = rings
    return np.concatenate(parts), base[~shown], meta, json.loads(labels)


def slab_under(y, slabs):
    """The slab a cap, a room top or a floor tint belongs to."""
    best = [s for s in slabs if -12 <= y - s <= 45 or 570 <= y - s <= 625]
    return max(best) if best else None


def merge(polys, grow=0.004):
    polys = [p for p in polys if p.area > 1e-6]
    if not polys:
        return []
    joined = sh.union_all(sh.buffer(polys, grow, join_style="mitre", quad_segs=1))
    return [p for p in sh.get_parts(sh.make_valid(sh.buffer(joined, -grow, join_style="mitre", quad_segs=1)))
            if p.area > 0.004 and p.geom_type == "Polygon"]


def low_walls(storey, roofs):
    """Take away the walls that are only guards. Returns metres taken away.

    The drawings cut every wall at 610 mm, so the kerb under a handrail beside an
    atrium looks like a wall that goes on up: the bridge across 03 had one closed
    side. Such a wall has a rail along it, no floor behind it, and a roof over that."""
    gone = 0.0
    for level in storey["levels"]:
        rails = [p for h, p in storey["rails"] if h - level in (1000, 1050, 1100)]
        if not rails:
            continue
        near = sh.union_all(rails).buffer(0.4, cap_style="flat", join_style="mitre")
        floor = sh.union_all([p for h, _, p in storey["slabs"] if h == level]).buffer(0.05)
        indoors = sh.union_all([p for h, p in roofs if h > level + 2000])
        keep = []
        for h, p in storey["walls"]:
            if h == level and p.intersects(near):
                for g in sh.get_parts(p.intersection(near)):
                    if g.geom_type != "Polygon" or g.length < 2.5:
                        continue
                    around = g.buffer(0.7, join_style="mitre").difference(sh.union_all([g.buffer(0.1), floor]))
                    drop = around.intersection(indoors).area / (0.6 * g.length / 2)
                    if drop > 0.6:
                        p = p.difference(g.buffer(0.02, join_style="mitre"))
                        gone += g.length / 2
                keep += [(h, q) for q in sh.get_parts(sh.make_valid(p)) if q.geom_type == "Polygon" and q.area > 0.02]
            else:
                keep.append((h, p))
        storey["walls"] = keep
    return round(gone, 1)


def slopes(tri, lowered=()):
    """The pitched roofs and skylights: [(three corners in metres, glass?)].

    `lowered` is what lower_roofs() did: (outline, its height here, the measured one)."""
    p = tri[:, :, :3] / 1000.0
    n = np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0])
    area = np.linalg.norm(n, axis=1) / 2
    up = np.abs(n[:, 1]) / np.maximum(2 * area, 1e-9)
    c = tri[:, 0, 3]
    fair = (area > 0.01) & ~np.isin(c, HANDRAIL)
    # A big roof may slope so little that it is all but flat.
    pick = (up > 0.05) & ((up < 0.9995) | (np.ptp(p[:, :, 1], axis=1) > 0.1)) & fair
    # The top of a rounded roof is flat: it goes with the slopes that rise to it, and rise no further.
    for _ in range(3):
        crest = {}
        for q, h in zip(np.round(p[pick].reshape(-1, 3), 1).tolist(), np.repeat(p[pick][:, :, 1].max(1), 3)):
            crest[tuple(q)] = max(crest.get(tuple(q), -99), h)
        for i in np.flatnonzero((up >= 0.9995) & fair & ~pick):
            near = [crest.get(tuple(q)) for q in np.round(p[i], 1).tolist()]
            near = [h for h in near if h is not None]
            pick[i] = len(near) > 1 and max(near) < p[i][:, 1].max() + 0.05
    pick = np.flatnonzero(pick)
    p, area, c = p[pick].copy(), area[pick], c[pick]
    if not len(p):
        return []
    glass = ((c >> 8 & 255) - (c >> 16 & 255) >= 0x22) | (c == 0x617E91)
    flat = [sh.Polygon(t[:, [0, 2]]).buffer(0.05) for t in p]
    a, b = sh.STRtree(flat).query(flat, "intersects")
    low, high = p[:, :, 1].min(1), p[:, :, 1].max(1)
    met = np.maximum(low[a], low[b]) < np.minimum(high[a], high[b]) + 1      # one far over the other is another roof
    a, b = a[met], b[met]
    _, group = connected_components(coo_matrix((np.ones(len(a)), (a, b)), (len(p),) * 2))
    for g in range(group.max() + 1):
        me = group == g
        if area[me].sum() < 12 or area[me].sum() < 40 and glass[me].any():
            glass[me] = True                         # a skylight, frame and all
        base = p[me][:, :, 1].min() * 1000
        at = sh.Point(p[me][:, :, [0, 2]].reshape(-1, 2).mean(0))
        down = max(((real, real - model) for block, model, real in lowered
                    if base > real - 300 and block.distance(at) < 1), default=(0, 0))[1]
        if base - down > 14500:                      # on a penthouse: that comes down too, see roof_levels()
            down = base - 13400
        p[me, :, 1] -= down / 1000
    return list(zip(p, glass.tolist()))


def read_ramps(tri, slabs):
    """The sloping floors: {"low", "high": the levels they join, "parts": [low third, middle, high third]}.
    The parts are areas: under a quarter of the way up, up to three quarters, and over."""
    p, c = tri[:, :, :3] / 1000.0, tri[:, 0, 3]
    n = np.cross(p[:, 1] - p[:, 0], p[:, 2] - p[:, 0])
    size = np.linalg.norm(n, axis=1)
    p = p[np.isin(c, RAMP) & (size > 1e-6) & (np.abs(n[:, 1]) > 0.5 * size)]
    if not len(p) or not slabs:
        return []
    flat = [sh.Polygon(t[:, [0, 2]]).buffer(0.05) for t in p]
    a, b = sh.STRtree(flat).query(flat, "intersects")
    low, high = p[:, :, 1].min(1), p[:, :, 1].max(1)
    met = np.maximum(low[a], low[b]) < np.minimum(high[a], high[b]) + 1      # one far over the other is another roof
    a, b = a[met], b[met]
    _, group = connected_components(coo_matrix((np.ones(len(a)), (a, b)), (len(p),) * 2))
    out = []
    for g in range(group.max() + 1):
        q = p[group == g]
        lift = q[:, :, 1] * 1000 - 25
        low = max((s for s in slabs if s <= lift.min() + 120), default=None)
        high = min((s for s in slabs if s >= lift.max() - 120), default=None)
        if low is None or high is None or high <= low or high - low > 1500:
            continue
        parts = [[], [], []]
        for t, h in zip(q[:, :, [0, 2]], (lift - low) / (high - low)):
            for k, (lo, hi) in enumerate(((-9, .25), (.25, .75), (.75, 9))):
                piece = [(*xy, f) for xy, f in zip(t, h)]
                for limit, sign in ((lo, 1), (hi, -1)):          # cut the triangle at a height
                    cut = []
                    for u, v in zip(piece, piece[1:] + piece[:1]):
                        a, b = sign * (u[2] - limit), sign * (v[2] - limit)
                        if a >= 0:
                            cut.append(u)
                        if a * b < 0:
                            cut.append(tuple(np.array(u) + a / (a - b) * (np.array(v) - u)))
                    piece = cut
                if len(piece) > 2:
                    parts[k].append(sh.Polygon([v[:2] for v in piece]).buffer(0))
        out.append(dict(low=low, high=high, parts=[merge(k) for k in parts]))
    return out


def read_storey(args):
    root, storey = args
    tri, retired, meta, labels = load_floor(root, storey)
    level = np.ptp(tri[:, :, 1], axis=1) == 0
    flat = tri[level]
    y, rgb = flat[:, 0, 1], flat[:, 0, 3]
    poly = sh.polygons(flat[:, :, [0, 2]] / 1000.0)

    # Slabs are where the bare plate or the walking tint lies, on 100 mm steps.
    counts = collections.Counter()
    for h, c, p in zip(y, rgb, poly):
        if c in (FLOOR, WALK) and p.area > 0:
            for lift in (25, 26, 5, 28, 0, 30):
                if (h - lift) % 100 == 0:
                    counts[int(h - lift)] += p.area
                    break
    slabs = sorted(h for h, a in counts.items() if a > 4)

    grouped = collections.defaultdict(list)
    for h, c, p in zip(y, rgb, poly):
        grouped[int(c), int(h)].append(p)
    out = dict(storey=storey, slabs=[], walls=[], glass=[], doors=[], treads=[], seats=[], rails=[])
    floor = collections.defaultdict(list)
    for (c, h), ps in grouped.items():
        s = slab_under(h, slabs)
        if c in PAINT and s is not None:
            floor[s, PAINT[c]] += ps
        elif c == WALL_CAP and s is not None and h - s > 500:
            out["walls"] += [(s, p) for p in merge(ps)]
        elif c == GLASS_CAP and s is not None:
            out["glass"] += [(s, p) for p in merge(ps)]
        elif c == EXTERIOR_DOOR and s is not None and h - s > 500:
            out["doors"] += [(s, p, "exterior") for p in merge(ps)]
        elif c == SILL and s is not None and h > s:
            out["doors"] += [(s, p, "door") for p in merge(ps)]
        elif c in SEATS:
            out["seats"] += [(h, p) for p in merge(ps)]
        elif c == RAIL:
            out["rails"] += [(h, p) for p in merge(ps)]
    # A lecture theatre is coloured twice: over its low floor, and level with its door over all of it.
    # Where the plate lies low, so does the floor.
    for (s, use), ps in list(floor.items()):
        low = [q for h in slabs if s - 1200 <= h < s for q in floor.get((h, use), ())]
        if use not in ("floor", "walkway") and low:
            deep = sh.union_all(low).difference(sh.union_all(floor.get((s, "floor"), []) + floor.get((s, "walkway"), [])).buffer(0.02))
            floor[s, use] = [g for q in ps for g in sh.get_parts(sh.make_valid(q).difference(deep)) if g.geom_type == "Polygon"]
    out["ramps"] = read_ramps(tri, slabs)
    for (s, use), ps in floor.items():
        out["slabs"] += [(s, use, p) for p in merge(ps, 0.01)]
    hidden = retired[np.ptp(retired[:, :, 1], axis=1) == 0]
    for source in (flat, hidden):
        g = collections.defaultdict(list)
        keep = np.isin(source[:, 0, 3], TREADS)
        for t, p in zip(source[keep], sh.polygons(source[keep][:, :, [0, 2]] / 1000.0)):
            g[int(t[0, 1])].append(p)
        out["treads"] += [(h, p, source is hidden) for h, ps in g.items() for p in merge(ps)]
    rooms = {}
    for key, (h, rings, *_) in meta["rooms"].items():
        shape = sh.Polygon()
        for ring in rings:
            pts = np.array(ring, float).reshape(-1, 2) / 1000
            if len(pts) > 2:
                shape = shape.symmetric_difference(sh.make_valid(sh.Polygon(pts)))
        absolute = h + BASE_MM[storey]
        s = slab_under(absolute, slabs)
        rooms[key] = (s if s is not None else absolute, shape)
    out["rooms"] = rooms
    out["levels"] = slabs
    return out


def read_graph(root):
    """The walking network PGMaps gives directions on, in metres."""
    d = json.loads(gzip.open(root / PAGE / "campus-stats.bin").read())
    n = {k: np.cumsum(v) if k in ("x", "z") else np.array(v) for k, v in d["nodes"].items()}
    e = d["edges"]
    return dict(raw=d, storeys=d["storeys"], nodes=n, edges=e)


def read_fifth(root):
    """Floor 5 of 04, 08 and 10, registered into the campus frame (fifthFloor.ts)."""
    plans = json.loads(gzip.open(root / PAGE / "fifth-plans.bin").read())
    align = json.loads((root / PAGE / "fifth-alignment.json").read_text())
    flights = json.loads(gzip.open(root / PAGE / "fifth-stairs.bin").read())["stairs"]
    y = BASE_MM["5"]
    out = dict(storey="5", slabs=[], walls=[], glass=[], doors=[], treads=[], seats=[],
               rails=[], rooms={}, levels=[y])
    wells = {f["number"] for f in flights}
    for b in plans["buildings"]:
        sheet, code = b["floors"][0], b["code"]

        def at(x, z):
            key = code if code != "10" else ("10E" if z > 3.2 or (x > 6.7 and z > 0) else "10W")
            a = align[key]
            return a[0] * x + a[1] * z + a[2], a[3] * x + a[4] * z + a[5]

        def faces(v, height=None):
            t = np.array(v, float).reshape(-1, 3, 3)
            t = t[np.ptp(t[:, :, 1], axis=1) == 0]
            if height is not None:
                t = t[t[:, 0, 1] == height]
            return [sh.Polygon([at(p[0], p[2]) for p in tri]) for tri in t]

        for region in sheet["regions"]:
            room = sheet["rooms"][region["room"]]
            shapes = merge(faces(region["positions"]), 0.01)
            if room["number"] in wells or not shapes:
                continue
            out["slabs"] += [(y, "other", p) for p in shapes]
            out["rooms"][room["number"]] = (y, sh.union_all(shapes))
        walls = np.array(sheet["walls"], float).reshape(-1, 3, 3)
        out["walls"] += [(y, p) for p in merge(faces(sheet["walls"], walls[:, :, 1].max()))]
        for o in sheet.get("openings") or []:
            a, b2 = np.array(at(*o["span"][:2])), np.array(at(*o["span"][2:]))
            out["doors"].append((y, sh.LineString([a, b2]).buffer(0.08, cap_style="flat"),
                                 "door" if o["betweenRooms"] else "exterior"))
    for f in flights:
        v = np.array(f["faces"], float).reshape(-1, 3, 4)
        g = collections.defaultdict(list)
        for t in v:
            if np.ptp(t[:, 1]) == 0 and int(t[0, 3]) in TREADS:
                g[int(round(t[0, 1] * 1000))].append(sh.Polygon(t[:, [0, 2]]))
        out["treads"] += [(h, p, False) for h, ps in g.items() for p in merge(ps)]
    return out


def frame(root):
    """Longitude and latitude -> metres in the main campus' drawings (x, z)."""
    # The public alignment: a similarity through six surveyed corners (alignment.ts).
    ring = np.array(json.loads((root / PAGE / "unbc-187676.geojson").read_text())["geometry"]["coordinates"][0])
    corners = [(40.095, -195.391, 0), (-30.25, -151.482, 891), (74.331, -108.744, 115),
               (-47.688, -47.538, 848), (-77.143, 128.572, 608), (79.343, 170.775, 378)]
    R = 6378137.0

    def mercator(p):
        p = np.radians(np.asarray(p, float))
        return R * (p[..., 0] + 1j * np.log(np.tan(np.pi / 4 + p[..., 1] / 2)))
    local = np.array([x - 1j * z for x, z, _ in corners])
    world = mercator(ring[[i for *_, i in corners]])
    (a, b), *_ = np.linalg.lstsq(np.c_[local, np.ones(6)], world, rcond=None)

    def to_local(lng, lat):
        q = (mercator(np.stack([lng, lat], -1)) - b) / a
        return np.stack([q.real, -q.imag], -1)
    return to_local


def survey(root):
    """The LiDAR ground: longitude, latitude, metres above sea level."""
    g = json.loads((root / PAGE / "campus-ground.json").read_text())
    packed = np.frombuffer((root / PAGE / "campus-ground.bin").read_bytes(), "<u2").reshape(g["rows"], g["columns"])
    r, c = np.nonzero(packed)
    return (g["west"] + (c + 0.5) * g["step"][0], g["north"] - (r + 0.5) * g["step"][1],
            g["base"] + packed[r, c] / 100)


def constants(path):
    """What a script of PGMaps gives its names at the top, unread. Nothing of it is run."""
    tree = ast.parse(path.read_text()) if path.exists() else ast.Module([], [])
    return {n.targets[0].id: n.value for n in tree.body if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name)}


def lower_roofs(root, roofs, panes):
    """Put the shell's raised buildings back on the drawings' own storeys.

    PGMaps lifts the roofs of some buildings to their measured height and spreads
    their windows to match (photo_roofs.py), but indoors every storey stays 3 m
    from the next. A window has to be found on the storey it belongs to.
    """
    known = constants(root / "scripts/indoor-maps/photo_roofs.py")
    raised = ast.literal_eval(known["RAISED"]) if "RAISED" in known else {}
    floors = ast.literal_eval(known["FLOORS"]) if "FLOORS" in known else (4400, 7400, 10400)
    roofs, panes, lowered = list(roofs), list(panes), []
    # The surveyed roofs (lidar_roofs.py): one whole building raised, one wing lowered, and
    # flat blocks on the roof of a lower storey, where indoors there is nothing but that storey.
    survey = constants(root / "scripts/indoor-maps/lidar_roofs.py")
    if "RAISED" in survey:
        point, model, measured = ast.literal_eval(survey["RAISED"])
        raised["surveyed"] = point, {model: measured}
    back = [ast.literal_eval(survey["LOWERED"])] if "LOWERED" in survey else []
    for block in survey["BLOCKS"].elts if "BLOCKS" in survey else ():
        _, base, outline, top = block.elts
        if isinstance(top, ast.Constant) and isinstance(outline, (ast.List, ast.Tuple)) and base.value < 13400:
            back.append((ast.literal_eval(outline), base.value, top.value))
    for ring, model, measured in back:           # an outline, or a point in the piece of roof it is
        ring = sh.Point(ring) if isinstance(ring, tuple) else sh.Polygon(ring)
        roofs = [(model, p) if h == measured and (p.contains(ring) or p.intersection(ring).area > 0.5 * p.area) else (h, p)
                 for h, p in roofs]
    spots = sh.points([q[0] for q in panes]) if panes else np.array([])
    for point, heights in raised.values():
        near = sh.Point(point)
        for model, measured in heights.items():
            mine = [p for h, p in roofs if h == measured]
            block = [sh.Polygon(g.exterior) for g in sh.get_parts(sh.union_all(sh.buffer(mine, 8)))]
            block = min(block, key=near.distance, default=None)
            if block is None or block.distance(near) > 60:
                continue
            lowered.append((block, model, measured))
            roofs = [(model, p) if h == measured and p.intersects(block) else (h, p) for h, p in roofs]
            if model != 13400:
                continue
            scale = (measured - floors[0]) / (model - floors[0])
            real = [floors[0] + (f - floors[0]) * scale for f in floors]
            for i in np.flatnonzero(sh.distance(spots, block.buffer(-8)) < 5):
                at, lo, hi, wide = panes[i]
                k = sum(lo * 1000 >= f - 5 for f in real) - 1
                if k >= 0 and lo * 1000 < measured:
                    down = (real[k] - floors[k]) / 1000
                    panes[i] = at, lo - down, hi - down, wide
    return roofs, panes, lowered


def windows(tri):
    """The panes of a shell: their triangles in metres, and [(middle, low, high, width)]."""
    pick = np.isin(tri[:, 0, 3], (0x9CCBD2, 0x83B4BF)) & (np.ptp(tri[:, :, 1], axis=1) > 0)  # the upper and the lower lights
    panes = tri[pick].astype(float) / 1000
    return panes, [(t[:, [0, 2]].mean(0), t[:, 1].min(), t[:, 1].max(), float(np.ptp(t[:, 0]) + np.ptp(t[:, 2]))) for t in panes]


def split(tri, panes, step=0.8):
    """A point every step along each pane, not only one in the middle: [(x, z), low, high, width]."""
    out = {}
    for t, (_, lo, hi, wide) in zip(tri, panes):
        flat = t[:, [0, 2]]
        a, b = max(((flat[i], flat[j]) for i, j in ((0, 1), (1, 2), (2, 0))), key=lambda e: np.hypot(*(e[0] - e[1])))
        n = max(int(np.ceil(np.hypot(*(a - b)) / step)), 1)
        for k in range(n):
            at = a + (b - a) * (k + 0.5) / n
            out[tuple(np.round(at, 1).tolist()), round(float(lo), 2), round(float(hi), 2)] = wide
    return [(np.array(at), lo, hi, wide) for (at, lo, hi), wide in sorted(out.items())]


def read_outdoors(root):
    """The shell and the ground: open decks, roofs, window panes, LiDAR heights."""
    tri = decode(gzip.decompress((root / PAGE / "campus-exterior.bin").read_bytes()))[0]
    y, rgb = tri[:, :, 1], tri[:, 0, 3]
    level = np.ptp(y, axis=1) == 0
    out = dict(decks=[], outdoor_treads=[])
    for h in (3000, 4400):
        decks = level & (y[:, 0] == h) & np.isin(rgb, (0xAAC3CE, 0xD5DEDF))
        out["decks"] += [(h, p) for p in merge(list(sh.polygons(tri[decks][:, :, [0, 2]] / 1000.0)), 0.01)]
    # The Agora stairs are cut off in the floor drawings and whole in the shell.
    steps = collections.defaultdict(list)
    for t in tri[level & np.isin(rgb, (0x92ABB8, 0xD2E0E3)) & (y[:, 0] < 4400)]:
        steps[int(t[0, 1])].append(sh.Polygon(t[:, [0, 2]] / 1000.0))
    out["outdoor_treads"] = [(h, p) for h, ps in steps.items() for p in merge(ps) if p.area > 0.05]
    roofs = collections.defaultdict(list)
    for t, p in zip(tri[level], sh.polygons(tri[level][:, :, [0, 2]] / 1000.0)):
        if t[0, 1] >= 4400 and p.area > 0.5:
            roofs[int(t[0, 1])].append(p)
    out["roofs"] = [(h, p) for h, ps in roofs.items() for p in merge(ps, 0.01)]
    panes, out["panes"] = windows(tri)
    out["roofs"], out["panes"], lowered = lower_roofs(root, out["roofs"], out["panes"])
    out["panes"] = split(panes, out["panes"])
    out["slopes"] = slopes(tri, lowered)

    lng, lat, height = survey(root)
    x, z = frame(root)(lng, lat).T
    floor1 = json.loads((root / PAGE / "campus-ground.json").read_text())["floor1"]
    out["ground"] = np.c_[x, z, height - floor1]
    return out


def read(root):
    root = Path(root)
    with ProcessPoolExecutor() as pool:
        fifth = pool.submit(read_fifth, root)
        outdoors = pool.submit(read_outdoors, root)
        storeys = list(pool.map(read_storey, [(root, s) for s in STOREYS]))
        storeys.append(fifth.result())
        outdoors = outdoors.result()
    print("guards, not walls:", {s["storey"]: low_walls(s, outdoors["roofs"]) for s in storeys if s["rails"]}, "metres")
    lifts = json.loads((root / PAGE / "floor-placement.json").read_text())["main"]
    base = {k: BASE_MM[k] / 1000 for k in lifts}
    stops = collections.defaultdict(list)
    for s, v in lifts.items():
        for name, x, y, z, unsure in v["lifts"]:
            stops[name].append(dict(storey=s, at=(x, z), y=base[s] + y, unsure=bool(unsure)))
    ways = root / PAGE / "approaches.json"               # the ways in that people are led by; an older map has a few of them
    entrances = json.loads((ways if ways.exists() else root / PAGE / "entrances.json").read_text())["candidates"]
    return dict(storeys={s["storey"]: s for s in storeys}, graph=read_graph(root),
                lifts=dict(stops), entrances=entrances,
                bases={k: v for k, v in BASE_MM.items() if k != "5"}, **outdoors)


if __name__ == "__main__":
    plan = read(sys.argv[1])
    out = Path(sys.argv[2])
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(pickle.dumps(plan))
    for s in plan["storeys"].values():
        print(s["storey"], "levels", s["levels"],
              {k: len(v) for k, v in s.items() if k not in ("storey", "levels")})
    print({k: len(plan[k]) for k in ("decks", "roofs", "panes", "ground")})
    print("lifts", {k: len(v) for k, v in plan["lifts"].items()})
