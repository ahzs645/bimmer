#!/usr/bin/env python3
"""Stage 5: one world for the whole campus, on its LiDAR ground.

    grounds.py out/campus campus/source campus/main

Takes the finished buildings (out/campus/parts/main, 14 and 11) and puts them
where they stand, then builds everything between them:

1. **One map** (`site_map`). The straightening map of the main campus goes on
   outwards over the whole survey, by the same least squares: what is built
   stays rigid and square to the grid, open ground takes up the turning. The two
   detached buildings and the ones without floor plans are rigid patches in it.
2. **Ground**. The 1 m LiDAR, one block to the metre, eased into the ground each
   building was finished with. No step is taller than one block.
3. **Paths and roads** (`settle`). Graded in half blocks, so that no two
   neighbouring cells differ by more than a slab: the whole network is walkable
   without a jump by construction. Every outside door gets a walk to it.
4. **What stands on it**: trees at their measured place and height, buildings
   nobody has drawn (shells.py, with an inside of insides.py), the bridge, the fire circle, and street lights,
   shelters, ramps and a loading bay (outdoors.py).
"""
from __future__ import annotations

import collections
import csv
import json
import re
import sys
from pathlib import Path

import numpy as np
import scipy.sparse as sp
import scipy.sparse.linalg as spla
import shapely as sh
from scipy import ndimage
from scipy.sparse.csgraph import dijkstra

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import audit  # noqa: E402
import canopies  # noqa: E402
import drawn  # noqa: E402
import facility  # noqa: E402
import halls  # noqa: E402
import lidar  # noqa: E402
import shells  # noqa: E402
import source  # noqa: E402
from correct import STEP, Map, fold  # noqa: E402
from edits import turned  # noqa: E402
from layout import Layout, grain  # noqa: E402
from outdoors import Outdoors  # noqa: E402
from trees import TREE, crown  # noqa: E402

DETACHED = "14", "11"
EASE = 40              # blocks over which the ground leaves a building's own level
WIDTH = dict(secondary=3.6, residential=3.2, unclassified=3.4, service=2.6, track=1.8)   # half widths, metres
BAY = 8.0              # a parking aisle and the stalls on both sides of it
WALK = 1.2             # half width of a walking path
ROAD, PATH, STEEP = 1, 2, 3
SURFACE = {ROAD: ("minecraft:polished_deepslate", "minecraft:polished_deepslate_slab[type=bottom]"),
           PATH: ("minecraft:andesite", "minecraft:andesite_slab[type=bottom]"),
           STEEP: ("minecraft:stone_bricks", "minecraft:stone_brick_slab[type=bottom]")}
GRASS, DIRT = "minecraft:grass_block[snowy=false]", "minecraft:dirt"
BIG = 10 ** 6
SIDES = ((0, 1), (0, -1), (1, 0), (-1, 0))


# -- places -----------------------------------------------------------------
def quadratic(p):
    x, y = p[..., 0], p[..., 1]
    return np.stack([np.ones_like(x), x, y, x * x, x * y, y * y], -1)


def fitted(a, b):
    """A smooth function taking the points a to b (to a few millimetres over the campus)."""
    mid, size = a.mean(0), np.abs(a - a.mean(0)).max()
    k, *_ = np.linalg.lstsq(quadratic((a - mid) / size), b, rcond=None)
    f = lambda p: quadratic((np.asarray(p, float) - mid) / size) @ k          # noqa: E731
    f.error = float(np.abs(f(a) - b).max())
    return f


class Survey:
    """The rasters of lidar.py, asked for in the main campus' own metres."""

    def __init__(self, root):
        z = np.load(root / "lidar.npz")
        self.ground = np.cumsum(z["ground"], 1) / 100
        self.building, self.roof, self.bridge, self.trees = z["building"], z["roof"] / 10, z["bridge"] > 0, z["trees"]
        west, north = float(z["west"]), float(z["north"])
        self.local = source.frame(root)
        lng, lat = (v.ravel() for v in np.meshgrid(np.linspace(-122.8205, -122.8075, 24), np.linspace(53.886, 53.897, 24)))
        grid = np.stack(lidar.utm(lng, lat), -1) - (west, north)
        grid = grid * (1, -1)                                   # column and row of the raster
        here = self.local(lng, lat)
        self.to_grid, self.from_grid = fitted(here, grid), fitted(grid, here)
        self.lnglat = np.stack([lng, lat], -1), here
        bare = self.ground > 0
        near = ndimage.distance_transform_edt(~bare, return_distances=False, return_indices=True)
        filled = self.ground[near[0], near[1]]
        self.ground = np.where(bare, self.ground, ndimage.gaussian_filter(filled, 3))

    def inside(self, p, edge=0.0):
        g, (h, w) = self.to_grid(p), self.ground.shape
        return (g[..., 0] > edge) & (g[..., 1] > edge) & (g[..., 0] < w - edge) & (g[..., 1] < h - edge)

    def smooth(self, p, layer, order=1):
        g = self.to_grid(p)
        return ndimage.map_coordinates(layer.astype(float), [g[..., 1] - .5, g[..., 0] - .5], order=order, mode="nearest")


# -- buildings that are finished --------------------------------------------
class Part:
    """One finished building world, and where it goes in the site."""

    def __init__(self, folder, layout, to_own):
        self.places = json.loads((folder / "places.json").read_text())
        self.stairs = json.loads((folder / "stairs.json").read_text())
        self.report = json.loads((folder / "report.json").read_text())
        self.map, self.to_own = Layout.load(layout).map, to_own
        ox, _, oz = self.places["origin"]
        self.origin = np.array([ox, oz])
        self.names, ids, rows = [], {}, []
        with open(folder / "base.csv", newline="") as fh:
            read = csv.reader(fh)
            next(read)
            for x, y, z, b in read:
                if b not in ids:
                    ids[b] = len(self.names)
                    self.names.append(b)
                rows.append((int(x), int(y), int(z), ids[b]))
        self.rows = np.array(rows)
        K, F, _ = audit.load(folder / "base.csv")
        K[K == audit.LADDER] = audit.AIR
        label = audit.flood(K, F)
        count = collections.Counter(int(label[tuple(p)]) for p in self.places["nodes"] if p and label[tuple(p)] >= 0)
        self.reached = label == count.most_common(1)[0][0]
        self.stands, self.stair = label >= 0, K == audit.STAIR
        self.columns = (K > 0).any(1)
        self.turn, self.shift = 0, np.zeros(3, int)

    def at(self, p):
        """Main-campus metres -> this building's own blocks."""
        return self.map.forward(self.to_own(p)) - self.origin

    def point(self, q):
        """Own blocks (x, z) -> blocks of the site, both as positions and not as cells."""
        x, z = np.asarray(q, float)[..., 0], np.asarray(q, float)[..., 1]
        for _ in range(self.turn):
            x, z = -z, x
        return np.stack([x + self.shift[0], z + self.shift[2]], -1)

    def cells(self, xyz):
        xyz = np.asarray(xyz)
        q = np.floor(self.point(xyz[..., [0, 2]] + .5)).astype(int)
        return np.stack([q[..., 0], xyz[..., 1] + self.shift[1], q[..., 1]], -1)


# -- the map of the whole site ----------------------------------------------
def solve(shape, total, weight, scale, hold, was):
    """Positions of a lattice whose every edge wants to be its own turned self."""
    nz, nx = shape
    idx = np.arange(nz * nx).reshape(nz, nx)
    cos, sin = np.cos(total), np.sin(total)
    A, B, rx, rz = [], [], [], []
    for a, b, dx, dz in ((idx[:-1, :-1], idx[:-1, 1:], 1, 0), (idx[1:, :-1], idx[1:, 1:], 1, 0),
                         (idx[:-1, :-1], idx[1:, :-1], 0, 1), (idx[:-1, 1:], idx[1:, 1:], 0, 1)):
        A.append(a.ravel()), B.append(b.ravel())
        rx.append(((dx * cos - dz * sin) * STEP).ravel()), rz.append(((dx * sin + dz * cos) * STEP).ravel())
    a, b, rx, rz = map(np.concatenate, (A, B, rx, rz))
    w, n = np.tile(np.sqrt(weight).ravel(), 4), len(a)
    D = sp.csr_matrix((np.r_[-w, w], (np.r_[np.arange(n), np.arange(n)], np.r_[a, b])), (n, nz * nx))
    keep = np.where(hold.ravel(), 1e3, 0)
    lu = spla.splu((D.T @ D + sp.diags(1e-9 + keep)).tocsc(), permc_spec="MMD_AT_PLUS_A",
                   options=dict(SymmetricMode=True), diag_pivot_thresh=0.0)
    out = [lu.solve(D.T @ (w * r) + keep * was[..., i].ravel() / scale) * scale for i, r in enumerate((rx, rz))]
    return np.stack(out, -1).reshape(nz, nx, 2)


def site_map(parts, survey, keep):
    """The straightening map carried over the whole survey. Sets each detached part's place."""
    main = parts["main"]
    m, scale = main.map, main.map.scale
    base = float(fold(m.families[0][0]))
    h, w = survey.ground.shape
    rim = survey.from_grid(np.array([(x, y) for x in np.linspace(0, w, 9) for y in np.linspace(0, h, 9)]))
    lo, hi = rim.min(0) - 15, rim.max(0) + 15
    x0, z0 = m.x0 - STEP * np.ceil((m.x0 - lo[0]) / STEP), m.z0 - STEP * np.ceil((m.z0 - lo[1]) / STEP)
    nx, nz = int((hi[0] - x0) / STEP) + 2, int((hi[1] - z0) / STEP) + 2
    node = np.stack(np.meshgrid(x0 + np.arange(nx) * STEP, z0 + np.arange(nz) * STEP), -1)
    mid = node[:-1, :-1] + STEP / 2

    def held_by(part, grow=2):
        """Lattice nodes on the ground a part was finished with, and their place in it."""
        q = part.at(node)
        inside = np.ones(node.shape[:2], bool)
        p = part.to_own(node)
        for i, (o, size) in enumerate(((part.map.x0, part.map.X.shape[1]), (part.map.z0, part.map.X.shape[0]))):
            inside &= (p[..., i] >= o) & (p[..., i] <= o + (size - 1) * STEP)
        c = np.floor(q).astype(int)
        there = ndimage.binary_dilation(np.pad(part.columns, grow), iterations=grow)
        ok = inside & (c[..., 0] >= -grow) & (c[..., 1] >= -grow) \
            & (c[..., 0] < there.shape[0] - grow) & (c[..., 1] < there.shape[1] - grow)
        ok[ok] = there[c[ok][:, 0] + grow, c[ok][:, 1] + grow]
        return ok, q
    hold, was = held_by(main)
    total, weight = np.full(mid.shape[:2], -np.radians(base)), np.full(mid.shape[:2], 0.002)
    rigid = np.zeros(mid.shape[:2], bool)
    placed = {}
    for code in DETACHED:
        ok, q = placed[code] = held_by(parts[code])
        p, own = node[ok], q[ok]
        (a, c), *_ = np.linalg.lstsq(np.c_[p, np.ones(len(p))], own, rcond=None)[0][:2], None
        angle = np.arctan2(a[1], a[0])                       # how far its own world is already turned
        parts[code].turn = int(np.rint((-np.radians(base) - angle) / (np.pi / 2))) % 4
        cell = ok[:-1, :-1] & ok[1:, 1:]
        total[cell], rigid[cell] = angle + parts[code].turn * np.pi / 2, True
    g = np.floor(survey.to_grid(mid)).astype(int)
    on = (g >= 0).all(-1) & (g[..., 0] < w) & (g[..., 1] < h)
    grown = ndimage.maximum_filter(survey.building, 5)
    number = np.zeros(on.shape, int)
    number[on] = grown[g[on][:, 1], g[on][:, 0]]
    survey.angle = {}
    for k in range(1, survey.building.max() + 1):
        r, c = np.nonzero(survey.building == k)
        rect = sh.MultiPoint(survey.from_grid(np.c_[c + .5, r + .5])).minimum_rotated_rectangle
        side = np.diff(np.asarray(rect.exterior.coords)[:3], axis=0)
        side = side[np.hypot(*side.T).argmax()]
        survey.angle[k] = -np.radians(base + fold(np.degrees(np.arctan2(side[1], side[0])) - base))
        total[number == k], rigid[number == k] = survey.angle[k], True
    # Open ground leans the way of what stands nearest, less and less.
    lean = [ndimage.gaussian_filter(np.where(rigid, f(total + np.radians(base)), 0), 9) for f in (np.sin, np.cos)]
    near = ndimage.gaussian_filter(rigid.astype(float), 9)
    total = np.where(rigid, total, np.arctan2(lean[0], lean[1] + 0.15 * (1 - near)) - np.radians(base))
    weight[rigid] = 1.0

    path = keep / "layout" / "site.npz"
    if path.exists():
        with np.load(path) as z:
            same = z["X"].shape == (nz, nx) and float(z["scale"]) == scale and z["x0"] == x0 and z["z0"] == z0
            F = np.stack([z["X"], z["Z"]], -1).astype(float) if same else None
            spots = {c: z[f"at{c}"] for c in DETACHED}
        if same and np.abs(F[hold] - (was[hold] + main.origin)).max() < 0.1 and \
                all(int(spots[c][0]) == parts[c].turn for c in DETACHED):
            for c in DETACHED:
                parts[c].shift[[0, 2]] = spots[c][1:]
            if all(np.abs(F[placed[c][0]] - parts[c].point(placed[c][1][placed[c][0]])).max() < 0.1 for c in DETACHED):
                return Map(x0, z0, STEP, F[..., 0], F[..., 1], None, None), "remembered"
    was = np.where(hold[..., None], was + main.origin, 0)
    first = solve((nz, nx), total, weight, scale, hold, was)
    for code in DETACHED:                                    # whole blocks, whole quarter turns
        ok, q = placed[code]
        parts[code].shift[[0, 2]] = 0
        parts[code].shift[[0, 2]] = np.rint((first[ok] - parts[code].point(q[ok])).mean(0))
        was[ok], hold = parts[code].point(q[ok]), hold | ok
    F = grain(solve((nz, nx), total, weight, scale, hold, was))
    path.parent.mkdir(parents=True, exist_ok=True)
    np.savez_compressed(path, x0=x0, z0=z0, step=STEP, scale=scale, X=F[..., 0].astype("f4"), Z=F[..., 1].astype("f4"),
                        **{f"at{c}": np.r_[parts[c].turn, parts[c].shift[[0, 2]]] for c in DETACHED})
    return Map(x0, z0, STEP, F[..., 0], F[..., 1], None, None), "solved"


def inverse(m, target, base, scale, rounds=40):
    """Metres for every block position: walk back along the map's general direction."""
    c, s = np.cos(base) / scale, np.sin(base) / scale
    p = np.stack([target[..., 0] * c - target[..., 1] * s, target[..., 0] * s + target[..., 1] * c], -1)
    for _ in range(rounds):
        off = target - m.forward(p)
        p = p + np.stack([off[..., 0] * c - off[..., 1] * s, off[..., 0] * s + off[..., 1] * c], -1)
    return p, np.hypot(*np.moveaxis(target - m.forward(p), -1, 0))


# -- grading ------------------------------------------------------------------
def lowest(v, where, step, rounds=2000):
    """The highest surface under v that never rises by more than `step` from one cell to the next."""
    v = np.where(where, v, BIG).astype(np.int32)
    for _ in range(rounds):
        old = v.copy()
        v[1:] = np.minimum(v[1:], old[:-1] + step)
        v[:-1] = np.minimum(v[:-1], old[1:] + step)
        v[:, 1:] = np.minimum(v[:, 1:], old[:, :-1] + step)
        v[:, :-1] = np.minimum(v[:, :-1], old[:, 1:] + step)
        v[~where] = BIG
        if (v == old).all():
            break
    return v


def settle(v, where, step, fixed=None, value=None):
    """The nearest thing to v without a step over `step`: cut and fill in equal parts.

    `fixed` cells keep `value`. Where two of them are too close together for
    the drop between them, both cannot be met; how many is returned."""
    low, high = lowest(v, where, step), -lowest(-v, where, step)
    out = (low + high) // 2
    missed = 0
    if fixed is not None and fixed.any():
        # Beyond the range of v and the fixed cells they no longer matter.
        both = np.concatenate([v[where], np.asarray(value)[where & fixed]])
        top = lowest(np.where(fixed, value, both.max() + 1), where, step)
        bottom = -lowest(np.where(fixed, -value, 1 - both.min()), where, step)
        out = np.where(bottom <= top, np.clip(out, bottom, np.maximum(top, bottom)), (top + bottom) // 2)
        missed = int((where & fixed & (out != value)).sum())
    return np.where(where, out, -BIG), missed


# -- the network --------------------------------------------------------------
def network(root):
    """PGMaps' revised walking paths (campusPaths.ts): {id: (name, [[lng, lat], ...])}"""
    page = root / source.PAGE
    t, patch = (json.loads((page / f).read_text()) for f in ("trails.json", "campus-paths.json"))
    if patch["sourceSha256"] != t["sourceSha256"]:
        raise SystemExit("campus-paths.json and trails.json are not from the same revision")
    nodes = {k: v["coordinate"] for k, v in t["nodes"].items()} | patch["coordinates"]
    joins, legs = patch["joins"], collections.defaultdict(list)
    for e in t["edges"]:
        a, b = joins.get(e["from"], e["from"]), joins.get(e["to"], e["to"])
        if e["assumptionId"] != "M01" and a != b:             # M01 would run through a laboratory
            legs[e["sourceRoute"] or "links"].append((nodes[a], nodes[b]))
    names = {k: v["name"] for k, v in t["paths"].items()} | {"links": "Short links"}
    for b in patch["additions"]:
        names[b["id"]] = b["name"]
        legs[b["id"]] += [(nodes[p], nodes[q]) for p, q in zip(b["nodes"], b["nodes"][1:])]
    shelter = nodes[t["anchors"]["P01"]]
    return {k: (names[k], legs[k]) for k in legs}, shelter


def along(p, q, every=0.4):
    n = max(int(np.hypot(*(np.array(q) - p)) / every), 1)
    return np.linspace(p, q, n + 1)


class Grounds:
    def __init__(self, out, root, keep):
        self.out, self.root, self.keep = out, root, keep
        self.survey = s = Survey(root)
        place = json.loads((root / source.PAGE / "floor-placement.json").read_text())["facilities"]
        self.floor1 = json.loads((root / source.PAGE / "campus-ground.json").read_text())["floor1"]
        self.parts = {"main": Part(out / "parts/main", keep / "layout", lambda p: np.asarray(p, float))}
        for code in DETACHED:
            lnglat, here = s.lnglat
            to_own = fitted(here, facility.frame(place[code])(*lnglat.T))
            self.parts[code] = Part(out / "parts" / code, keep / "layout" / code, to_own)
        self.report = {}
        self.map, self.report["map"] = site_map(self.parts, s, keep)
        main = self.parts["main"]
        self.scale, self.turn = main.map.scale, np.radians(float(fold(main.map.families[0][0])))
        # The site's own blocks count from the corner of what was surveyed.
        node = np.stack(np.meshgrid(self.map.x0 + np.arange(self.map.X.shape[1]) * STEP,
                                    self.map.z0 + np.arange(self.map.X.shape[0]) * STEP), -1)
        have = s.inside(node)
        lo = np.floor([self.map.X[have].min(), self.map.Z[have].min()]).astype(int)
        hi = np.ceil([self.map.X[have].max(), self.map.Z[have].max()]).astype(int)
        self.origin, self.shape = lo, tuple((hi - lo)[::-1])          # rows (south), columns (east)
        # Floor 1 of the main campus is at 760.9 m. The others stand on their own measured floors.
        for code in ("main", *DETACHED):
            p = self.parts[code]
            low = 0 if code == "main" else min(place[code]["elevations"].values()) - self.floor1
            p.shift[1] = int(np.rint(low)) - p.places["levels"]["0"]
            p.shift[[0, 2]] += (main.origin if code == "main" else 0) - lo
        bottom = int(np.floor(s.ground.min() - self.floor1)) - 4
        self.y0 = min([bottom] + [int(p.rows[:, 1].min() + p.shift[1]) for p in self.parts.values()])
        top = max(int(p.rows[:, 1].max() + p.shift[1]) for p in self.parts.values())
        top = max(top, int(s.ground.max() - self.floor1) + 48)
        for p in self.parts.values():
            p.shift[1] -= self.y0
        self.level1 = -self.y0                                # feet of floor 1
        self.block = np.zeros((top - self.y0 + 2, *self.shape), np.uint16)
        self.air = np.zeros(self.block.shape, bool)           # what has to stay open over a stair
        self.names, self.ids = [""], {"": 0}
        self.keep_clear = np.zeros(self.shape, bool)          # no trees here
        self.pin = np.full(self.shape, -BIG)                  # the half-block level a cell has to have
        self.lamps = []
        self.outdoors = Outdoors(self)

    def id(self, name):
        if name not in self.ids:
            self.ids[name] = len(self.names)
            self.names.append(name)
        return self.ids[name]

    def to_cells(self, p):
        """Metres -> positions in the site (column, row)."""
        return self.map.forward(p) - self.origin

    def lay(self, tick):
        r, c = np.indices(self.shape)
        self.metres, miss = inverse(self.map, np.stack([c + .5, r + .5], -1) + self.origin, self.turn, self.scale)
        # Beside a turned building the map can fold over itself: take the nearest place that did not.
        near = ndimage.distance_transform_edt(miss > 0.5, return_distances=False, return_indices=True)
        self.metres = self.metres[near[0], near[1]]
        self.valid = self.survey.inside(self.metres, 1)
        self.report["folded"] = int(((miss > 0.5) & self.valid & (miss < 20)).sum())
        tick("site map " + self.report["map"])
        self.put_parts(); tick("buildings in place")
        self.shape_ground(); tick("ground")
        self.undrawn(); tick("buildings without plans")
        self.lines(); self.fire_circle(); self.ponds(); self.outdoors.prepare(); self.grade(); tick("paths and roads")
        self.lay_ground(); self.furniture(); self.outdoors.build(); tick("bridge, lights, shelters and fire circle")
        self.canopies = canopies.build(self, self.root / source.PAGE, self.keep); tick("canopies and roof plant")
        self.plant(); tick("trees")
        self.fill_holes(); tick("holes")
        self.save(); tick("saved")

    def put_parts(self):
        self.hard = np.zeros(self.shape, bool)
        self.ring = np.full(self.shape, -BIG)                 # feet on the ground a building was finished with
        self.touch = np.zeros(self.shape, bool)               # ground one step from a door or a stair
        self.roof_over = np.full(self.shape, BIG)
        self.plan = np.full((3, *self.shape), np.nan, "f4")   # which drawing a block belongs to, and where on it
        self.meet = np.full(self.shape, -BIG)                 # the half-block level a path should reach it at
        for part in self.parts.values():
            at = part.cells(part.rows[:, :3])
            ids = np.array([self.id(turned(n, 90 * part.turn)) for n in part.names])
            self.block[at[:, 1], at[:, 2], at[:, 0]] = ids[part.rows[:, 3]]
            soil = np.array([n.startswith(("minecraft:grass_block", "minecraft:dirt")) for n in part.names])[part.rows[:, 3]]
            size = part.columns.shape
            top, solid = np.full(size, -1), np.zeros(size, bool)
            x, y, z = part.rows[:, 0], part.rows[:, 1], part.rows[:, 2]
            np.maximum.at(top, (x[soil], z[soil]), y[soil] + 1)
            solid[x[~soil], z[~soil]] = True
            # Open to walk on: grass with room for a player, whatever is higher up.
            over = np.full(size, BIG)
            above = ~soil & (y >= top[x, z])
            np.minimum.at(over, (x[above], z[above]), y[above])
            soft = (top >= 0) & (over - top >= 3)
            # Both lanes of a stair stay as they were built, with the air over them.
            for s in part.stairs["stairs"]:
                lane = np.array(s["path"] + (s.get("second") or []))
                soft[lane[:, 0], lane[:, 2]] = False
                solid[lane[:, 0], lane[:, 2]] = True
                q = part.cells(lane)
                for k in range(3):
                    self.air[q[:, 1] + k, q[:, 2], q[:, 0]] = True
            mine = np.zeros(size, bool)
            i, j = np.nonzero(soft)
            mine[i, j] = part.reached[i, top[i, j], j]
            step, level = np.zeros(size, bool), np.zeros(size, bool)
            up = np.zeros(size, bool)
            for di, dj in SIDES:
                a, b = i + di, j + dj
                ok = (a >= 0) & (b >= 0) & (a < size[0]) & (b < size[1])
                ok[ok] &= solid[a[ok], b[ok]] & ~soft[a[ok], b[ok]]
                near = np.zeros(len(i), bool)
                for d in (-1, 0, 1):
                    near[ok] |= part.reached[a[ok], np.clip(top[i[ok], j[ok]] + d, 0, None), b[ok]]
                step[i, j] |= near & mine[i, j]
                y = np.clip(top[i, j], 1, part.stands.shape[1] - 2)
                level[i[ok], j[ok]] |= part.stands[a[ok], y[ok], b[ok]] | part.stair[a[ok], y[ok], b[ok]]
                up[i[ok], j[ok]] |= part.stands[a[ok], y[ok] + 1, b[ok]] & ~part.stair[a[ok], y[ok], b[ok]]
            up &= ~level                                      # a floor one block up and no step to it: half a block
            x, z = np.nonzero(solid | (top >= 0))
            q = part.cells(np.c_[x, np.zeros_like(x), z])
            self.hard[q[:, 2], q[:, 0]] = ~soft[x, z]
            self.plan[0][q[:, 2], q[:, 0]] = list(self.parts.values()).index(part)
            self.plan[1:, q[:, 2], q[:, 0]] = np.asarray(part.to_own(self.metres[q[:, 2], q[:, 0]])).T
            self.ring[q[:, 2], q[:, 0]] = np.where(soft[x, z], top[x, z] + part.shift[1], -BIG)
            self.touch[q[:, 2], q[:, 0]] = step[x, z]
            self.meet[q[:, 2], q[:, 0]] = np.where(step[x, z] | up[x, z], 2 * (top[x, z] + part.shift[1]) + up[x, z], -BIG)
            self.roof_over[q[:, 2], q[:, 0]] = np.where(over[x, z] < BIG, over[x, z] + part.shift[1], BIG)

    def shape_ground(self):
        s = self.survey
        blur = ndimage.gaussian_filter(s.ground, 1.2)
        true = s.smooth(self.metres, blur) - self.floor1 + self.level1
        self.true = true
        ring = self.ring > -BIG
        # The buildings' own ground stands a little off the true height (storeys are
        # stretched to whole blocks). Carry that outwards and let it fade.
        weight = ndimage.gaussian_filter(ring.astype(float), 3)
        off = ndimage.gaussian_filter(np.where(ring, self.ring - true, 0), 3) / np.maximum(weight, 1e-9)
        dist, near = ndimage.distance_transform_edt(~ring, return_indices=True)
        t = np.clip(1 - dist / EASE, 0, 1)
        self.want = true + off[near[0], near[1]] * t * t * (3 - 2 * t)
        self.want = np.where(ring, self.ring, self.want)
        self.soft = self.valid & ~self.hard
        self.report["ground_shift"] = [round(float(v), 1) for v in np.percentile(off[ring], [5, 50, 95])]

    def undrawn(self):
        """Buildings PGMaps has no floors for: as PGMaps has measured their outsides, with an inside that is made up
        (insides.py), and any other that the LiDAR sees as walls and a roof, with none."""
        s, page = self.survey, self.root / source.PAGE
        wall, roof = self.id("minecraft:white_terracotta"), self.id("minecraft:light_gray_concrete")
        self.other = np.zeros(self.shape, np.uint8)
        self.others, self.insides, known = {}, [], np.zeros(self.shape, bool)
        if (page / "outside").is_dir():
            known, self.others = shells.build(self, page, self.keep)
            known = ndimage.binary_dilation(known, iterations=3)
        r, c = np.indices(self.shape)
        for k, angle in s.angle.items():
            i, j = np.nonzero(s.building == k)
            middle = s.from_grid(np.array([[j.mean() + .5, i.mean() + .5]]))[0]
            at = self.to_cells(middle)
            box = np.hypot(np.ptp(i), np.ptp(j)) / 2 * self.scale + 4
            near = (np.abs(c + .5 - at[0]) < box) & (np.abs(r + .5 - at[1]) < box) & self.soft & (self.ring == -BIG)
            dx, dz = (c[near] + .5 - at[0]) / self.scale, (r[near] + .5 - at[1]) / self.scale
            p = np.stack([dx * np.cos(angle) + dz * np.sin(angle), -dx * np.sin(angle) + dz * np.cos(angle)], -1) + middle
            here = np.zeros(self.shape, bool)
            here[near] = s.smooth(p, ndimage.gaussian_filter((s.building == k).astype(float), 1.0)) > 0.5
            here = ndimage.binary_opening(ndimage.binary_closing(here, np.ones((5, 5))), np.ones((4, 4)))
            if here.sum() < 25 or (here & known).sum() > 0.2 * here.sum():
                continue
            tall = np.zeros(self.shape)
            fill = np.where(s.building == k, s.roof, np.median(s.roof[s.building == k]))
            tall[near] = s.smooth(p, ndimage.median_filter(fill, 7))
            foot = int(np.rint(np.median(self.want[here])))
            low = int(np.floor(self.want[here].min())) - 2
            # The roof keeps its measured height over the ground it was measured from.
            top = np.where(here, np.rint(np.median(self.want[here] + tall[here]) * .5 + (self.want + tall) * .5), 0).astype(int)
            top = np.where(here, ndimage.median_filter(np.where(here, top, int(np.median(top[here]))), 5), 0)
            top[here] = np.maximum(top[here], foot + 3)
            for y, x in zip(*np.nonzero(here)):
                beside = min(top[y + a, x + b] if here[y + a, x + b] else low for a, b in SIDES)
                self.block[top[y, x], y, x] = roof
                self.block[beside + (beside != low):top[y, x], y, x] = wall
                if beside != low:
                    self.block[foot - 1, y, x] = roof
            self.other[here] = 100 + k
            self.others[k] = dict(blocks=int(here.sum()), height=round(float(np.median(s.roof[s.building == k])), 1),
                                  at=[int(v) for v in at])
            self.soft &= ~here

    def from_lines(self, lines):
        """Blocks from every cell to the nearest of the lines (in metres)."""
        q = np.concatenate([self.to_cells(along(*leg)) for leg in lines])
        mark = np.ones(self.shape, bool)
        c = np.floor(q).astype(int)
        ok = (c >= 0).all(1) & (c[:, 0] < self.shape[1]) & (c[:, 1] < self.shape[0])
        mark[c[ok][:, 1], c[ok][:, 0]] = False
        return ndimage.distance_transform_edt(mark)

    def near_lines(self, lines, reach):
        """Cells within `reach` metres of any of the lines (in metres)."""
        return self.from_lines(lines) <= reach * self.scale if lines else np.zeros(self.shape, bool)

    def near_path(self, x, z):
        """Blocks from a cell to the walking network: for a door that nobody drew."""
        if not hasattr(self, "path_field"):
            self.path_field = self.from_lines([(self.survey.local(*a), self.survey.local(*b)) for _, legs in network(self.root)[0].values() for a, b in legs])
        return self.path_field[z, x]

    def lines(self):
        page = self.root / source.PAGE
        paths, self.shelter = network(self.root)
        self.paths = {k: (name, [(self.survey.local(*a), self.survey.local(*b)) for a, b in legs])
                      for k, (name, legs) in paths.items()}
        self.kind = np.zeros(self.shape, np.uint8)
        gy, gx = np.gradient(ndimage.gaussian_filter(self.true, 2))
        flat = np.hypot(gx, gy) < 0.10
        for f in json.loads((page / "unbc-roads.geojson").read_text())["features"]:
            line = self.survey.local(*np.array(f["geometry"]["coordinates"], float).T)
            legs = list(zip(line, line[1:]))
            self.kind[self.near_lines(legs, WIDTH[f["properties"]["highway"]])] = ROAD
            if f["properties"]["category"] == "parking":
                self.kind[self.near_lines(legs, BAY) & flat] = ROAD
        lot = ndimage.binary_opening(ndimage.binary_closing(self.kind == ROAD, np.ones((3, 3))), np.ones((3, 3)))
        self.kind[lot] = ROAD
        walk = self.near_lines([leg for _, legs in self.paths.values() for leg in legs], WALK)
        self.lanes = walk.copy()                              # where the walking network runs: nothing is put there
        ground = drawn.Drawn(page, self.survey.local, self.to_cells, self.shape)
        self.paint = ground.paint
        if ground.there:
            # The traced areas stand, and a line only where nothing traced is near: the same road is up to 3.5 m off.
            far = ndimage.distance_transform_edt(~ground.driven)
            self.kind[(far < 7) | (ground.kind > 0)] = 0
            lots = ndimage.distance_transform_edt(~ground.lots) < 14 if ground.lots.any() else np.zeros(self.shape, bool)
            self.kind[lots] = 0
            self.kind = np.where(ground.kind > 0, ground.kind, self.kind).astype(np.uint8)
            walk &= ndimage.distance_transform_edt(~ground.known) > 1.5
        self.kind[walk & (self.kind == 0)] = PATH
        self.paint[(self.kind > 0) & (self.paint >= drawn.BED)] = 0
        # The bridge: a road over ground that stays open below it.
        s = self.survey
        deck = s.smooth(self.metres, s.bridge) > 0.3
        height = s.smooth(self.metres, ndimage.median_filter(np.where(s.bridge, s.roof, 0), 3))
        road = ndimage.binary_closing(np.pad(deck, 9), np.ones((13, 13)))[9:-9, 9:-9] & (self.kind > 0)
        self.bridge = road & self.soft
        edge = ndimage.binary_dilation(self.bridge, iterations=3) & ~self.bridge & (self.kind > 0)
        if self.bridge.any():
            # Straight from one end to the other: the surface model is ragged at the parapets.
            i, j = np.nonzero(edge)
            a = np.c_[i, j, np.ones(len(i))]
            k, *_ = np.linalg.lstsq(a, self.want[edge], rcond=None)
            i, j = np.nonzero(self.bridge)
            self.want_deck = self.want.copy()
            self.want_deck[self.bridge] = np.c_[i, j, np.ones(len(i))] @ k
            self.report["bridge"] = dict(blocks=int(self.bridge.sum()), above_ground=round(float(
                np.median((self.want_deck - self.want)[self.bridge])), 1), measured=round(float(height[deck].max()), 1))
        else:
            self.want_deck = self.want

    def fire_circle(self):
        """Fire, seats and floor of the courtyard's fire circle on one level, that of the nearest path.
        The ground falls a block across it: each cell at its own height made it a heap of steps."""
        text = (self.root / source.PAGE / "courtyard.ts").read_text()
        fire = tuple(map(float, re.search(r"at: \[(-[\d.]+), ([\d.]+)\]", text).groups()))
        benches = [tuple(map(float, m)) for m in re.findall(r"\[(\d+), (\d+)\]", text[text.index("benches"):text.index("pit:")])]
        middle = self.survey.local(*fire)
        x, z = self.fire = np.floor(self.to_cells(middle)).astype(int)
        r, c = np.indices(self.shape)
        far = np.hypot(c - x, r - z)
        self.round = (far < 4.6) & self.soft                  # a step of grass behind the seats is level too
        self.seats = np.zeros(self.shape, bool)
        if not (self.soft & ~self.touch)[far < 4.6].all():
            self.round[:] = False
            return
        # A gap in the benches is a way in: one block wide at least, however short it is.
        ends = sorted((a % 360, b % 360) for a, b in benches)
        gaps = [(b, (a - b) % 360) for (_, b), (a, _) in zip(ends, ends[1:] + ends[:1]) if (a - b) % 360 > 5]
        ring = np.argwhere((far >= 2.5) & (far < 3.5))
        self.seats[tuple(ring.T)] = True
        for b, wide in gaps:
            t = np.radians(b + wide / 2)
            q = self.to_cells(middle + 3 * np.array([np.cos(t), -np.sin(t)])) - .5
            self.seats[tuple(ring[np.hypot(*(ring - q[::-1]).T).argmin()])] = False
        near = np.where((self.kind == PATH) & self.soft & (far >= 4.6), far, np.inf)
        self.start = np.unravel_index(near.argmin(), self.shape)
        self.kind[far < 3.5] = PATH
        self.pin[self.round] = 2 * np.rint(self.want_deck[self.start])

    def ponds(self):
        """Water lies level, at the lowest of its banks, and its banks no lower."""
        label, n = ndimage.label((self.paint == drawn.POND) & self.soft)
        for k in range(1, n + 1):
            here = label == k
            banks = ndimage.binary_dilation(here, np.ones((3, 3)), iterations=1) & self.soft & (self.kind == 0) & ~self.touch
            self.pin[banks & (self.pin == -BIG)] = 2 * int(np.rint(np.percentile(self.want[here], 10)))
            self.keep_clear |= banks

    def mark(self, cells):
        """These cells (x, z) as a mask."""
        out = np.zeros(self.shape, bool)
        if len(cells):
            x, z = np.array(list(cells)).T
            out[z, x] = True
        return out

    def grade(self):
        soft = self.soft
        pinned = self.pin > -BIG
        self.want, self.want_deck = (np.where(pinned, self.pin / 2, v) for v in (self.want, self.want_deck))
        self.kind[~soft] = 0
        # Every door and stair that meets the ground gets a walk to the nearest path.
        spots, n = ndimage.label(self.touch & soft, np.ones((3, 3)))
        ids = np.full(self.shape, -1)
        ids[soft] = np.arange(soft.sum())
        rows, cols, cost = [], [], []
        o = self.outdoors
        rail = self.mark(o.closed)                            # of steps and decks: no way leads through one
        by_wall = ndimage.binary_dilation(~soft, iterations=1)
        for di, dj in ((0, 1), (1, 0)):
            a, b = (slice(None), slice(None, -1)) if dj else (slice(None, -1), slice(None)), \
                (slice(None), slice(1, None)) if dj else (slice(1, None), slice(None))
            ok = soft[a] & soft[b] & ~rail[a] & ~rail[b]
            c = 1 + 4 * np.abs(self.want[a] - self.want[b])[ok] + 1.5 * by_wall[a][ok]
            rows += [ids[a][ok], ids[b][ok]]
            cols += [ids[b][ok], ids[a][ok]]
            cost += [c, c]
        g = sp.csr_matrix((np.concatenate(cost), (np.concatenate(rows), np.concatenate(cols))), (soft.sum(),) * 2)
        where = np.argwhere(soft)
        added, alone = np.zeros(self.shape, bool), 0
        # First the network itself: PGMaps draws some paths through a corner of a building.
        piece, count = ndimage.label(self.kind > 0)
        size = np.bincount(piece.ravel())
        size[0] = 0
        dist, before, _ = dijkstra(g, indices=np.flatnonzero((piece == size.argmax())[soft]), min_only=True,
                                   return_predecessors=True)
        cut = piece[soft]
        for k in range(1, count + 1):
            here = np.flatnonzero(cut == k)
            i = int(here[dist[here].argmin()])
            if k == size.argmax() or dist[i] > 260:
                continue
            while i >= 0:
                added[tuple(where[i])] = True
                i = int(before[i])
        self.kind[added & (self.kind == 0)] = PATH
        # Then the steps: on from both ends to a walk, and not by the steps themselves. At a front they have arrived.
        lanes, front = self.mark(o.lanes), ndimage.binary_dilation(self.touch | ~soft)
        on = np.ones(soft.sum())
        on[(lanes | rail)[soft]] = 0
        free = sp.diags(on) @ g @ sp.diags(on)
        free.eliminate_zeros()
        joined = 0
        for end, own in o.ends:
            here = self.mark(end)
            piece, count = ndimage.label((self.kind > 0) & ~lanes)
            size = np.bincount(piece.ravel(), ~here.ravel())
            size[0] = 0
            if ((front | ndimage.binary_dilation(lanes & ~self.mark(own))) & here).any() or size[piece[here]].max() >= 12:
                continue
            dist, before, _ = dijkstra(free, indices=np.flatnonzero(here[soft]), min_only=True, return_predecessors=True, limit=60)
            goal = np.flatnonzero((size >= 12)[piece[soft]] & np.isfinite(dist))
            if len(goal):
                joined, i = joined + 1, int(goal[dist[goal].argmin()])
                while i >= 0:
                    added[tuple(where[i])] = True
                    i = int(before[i])
                self.kind[added & (self.kind == 0)] = PATH
        self.report["steps_joined_to_a_walk"] = joined
        paved = np.flatnonzero(self.kind[soft] > 0)
        dist, before, _ = dijkstra(g, indices=paved, min_only=True, return_predecessors=True)
        for k in range(1, n + 1):
            here = np.flatnonzero(((spots == k) & self.touch)[soft])
            if not len(here):
                continue
            i = int(here[dist[here].argmin()])
            if dist[i] > 260:
                alone += 1
                continue
            while i >= 0:
                added[tuple(where[i])] = True
                i = int(before[i])
        wide = ndimage.binary_dilation(added, np.ones((3, 3))) & soft & (self.kind == 0) & (~self.touch | added) & ~rail
        self.kind[wide] = PATH
        self.report["doors_and_stairs_outside"] = dict(joined=n - alone, no_way=alone)
        # Half blocks. What a door or stair was built to meet stays as it is.
        paved = self.kind > 0
        level = ndimage.gaussian_filter(self.want_deck, 1.5)
        level = np.where((self.ring > -BIG) | self.bridge, self.want_deck, level)
        level[pinned] = self.want[pinned]
        fixed = paved & ((self.meet > -BIG) | pinned)
        self.half, missed = settle(np.rint(2 * level).astype(np.int32), paved, 1, fixed, np.where(pinned, self.pin, self.meet).astype(np.int32))
        near_top = paved & (self.roof_over < BIG)
        self.half[near_top] = np.minimum(self.half[near_top], 2 * (self.roof_over[near_top] - 3))
        self.report["thresholds_missed"] = missed
        # The rest of the ground, banked to meet the paths.
        ground = soft & ~self.bridge
        fixed = (paved | self.touch | pinned) & ground
        value = np.where(paved, self.half // 2, np.where(pinned, self.pin // 2, self.ring)).astype(np.int32)
        self.feet, _ = settle(np.rint(ndimage.median_filter(np.rint(self.want), 3)).astype(np.int32), soft, 1, fixed, value)
        self.feet = np.where(self.touch & ~paved & soft, self.ring, self.feet)
        self.feet = np.minimum(self.feet, np.where(self.roof_over < BIG, self.roof_over - 2, BIG))
        self.bridge &= ~paved | (self.half // 2 - self.feet > 1)       # a deck that lies on the ground is ground
        self.feet = np.where(paved & ~self.bridge, self.half // 2, self.feet)
        around = ndimage.maximum_filter(np.where(paved, self.half, -BIG), 7) - \
            -ndimage.maximum_filter(np.where(paved, -self.half, -BIG), 7)
        self.kind[(self.kind == PATH) & (around >= 3)] = STEEP
        steps = self.mark(o.steps) & (self.kind > 0)
        self.report["steps_outside"] = int(steps.sum())
        self.kind[steps] = STEEP

    def lay_ground(self):
        soft, half, kind = self.soft, self.half, self.kind
        grass, dirt = self.id(GRASS), self.id(DIRT)
        r, c = np.nonzero(soft & (self.ring > -BIG))
        for k in (1, 2, 3):                                   # the buildings' own ring is laid afresh
            y = self.ring[r, c] - k
            soil = np.isin(self.block[y, r, c], (grass, dirt))
            self.block[y[soil], r[soil], c[soil]] = 0
        r, c = np.nonzero(soft)
        y = self.feet[r, c]
        self.block[y - 1, r, c] = grass
        self.block[y - 2, r, c] = dirt
        deep = self.block[y - 3, r, c] == 0
        close = ndimage.binary_dilation(self.hard, iterations=3)[r, c] & deep
        self.block[y[close] - 3, r[close], c[close]] = dirt
        for k, (full, slab) in SURFACE.items():
            full, slab = self.id(full), self.id(slab)
            r, c = np.nonzero(kind == k)
            y = half[r, c] // 2
            self.block[y - 1, r, c] = full
            odd = half[r, c] % 2 == 1
            self.block[y[odd], r[odd], c[odd]] = slab
        dice = (np.arange(self.shape[0])[:, None] * 7919 + np.arange(self.shape[1]) * 104729) % 100
        for k, (full, slab) in drawn.PAINT.items():
            on = (kind > 0) & ~self.bridge if slab else (kind == 0) & (self.feet < self.roof_over)
            r, c = np.nonzero(soft & on & (self.paint == k))
            y = half[r, c] // 2 if slab else self.feet[r, c]
            self.block[y - 1, r, c] = self.id(full)
            if slab:
                odd = half[r, c] % 2 == 1
                self.block[y[odd], r[odd], c[odd]] = self.id(slab)
            elif k == drawn.BED:
                grow = (dice[r, c] < 36) & (self.block[y, r, c] == 0) & ~self.touch[r, c]
                for i, name in enumerate(drawn.FLOWERS):
                    some = grow & (dice[r, c] % len(drawn.FLOWERS) == i)
                    self.block[y[some], r[some], c[some]] = self.id("minecraft:" + name)
        # A parapet along the bridge, on its own edge beam.
        if self.bridge.any():
            beam, rail = self.id("minecraft:stone_bricks"), self.id("minecraft:stone_brick_wall")
            edge = ndimage.binary_dilation(self.bridge, np.ones((3, 3))) & ~self.bridge & (kind == 0) & soft
            level = ndimage.maximum_filter(np.where(self.bridge, half, -BIG), 3)
            for y, x in zip(*np.nonzero(edge)):
                h = (level[y, x] + 1) // 2
                if h - self.feet[y, x] >= 1:
                    self.block[h - 1, y, x], self.block[h, y, x] = beam, rail

    @property
    def lawn(self):
        """Which of the block numbers are soil."""
        return np.array(["grass_block" in n or n == DIRT for n in self.names])

    def standing(self, r, c):
        return (self.half[r, c] // 2) if self.kind[r, c] else self.feet[r, c]

    def furniture(self):
        text = (self.root / source.PAGE / "courtyard.ts").read_text()
        part = text[text.index("lampPosts"):text.index("LAMP_HEIGHT")]
        lamps = [tuple(map(float, m)) for m in re.findall(r"\[(-[\d.]+), ([\d.]+)\]", part)]
        free = self.soft & (self.kind == 0) & ~self.touch & (self.roof_over == BIG) & (self.pin == -BIG) & (self.paint == 0)
        done = 0
        for p in lamps:
            x, z = self.to_cells(self.survey.local(*p))
            r, c = np.nonzero(free)
            i = np.hypot(c + .5 - x, r + .5 - z).argmin()
            if np.hypot(c[i] + .5 - x, r[i] + .5 - z) < 4:
                y = self.feet[r[i], c[i]]
                self.block[y:y + 4, r[i], c[i]] = self.id("minecraft:iron_bars")
                self.block[y + 4, r[i], c[i]] = self.id("minecraft:sea_lantern")
                self.keep_clear[max(r[i] - 2, 0):r[i] + 3, max(c[i] - 2, 0):c[i] + 3] = True
                self.lamps.append((int(c[i]), int(r[i])))
                done += 1
        self.report["lamps"] = done
        x, z = self.fire
        if self.round.any():
            self.block[self.feet[self.seats], *np.nonzero(self.seats)] = self.id("minecraft:smooth_stone_slab[type=bottom]")
            self.block[self.feet[z, x], z, x] = self.id("minecraft:campfire[facing=north,lit=true,signal_fire=false,waterlogged=false]")
            self.keep_clear[z - 5:z + 6, x - 5:x + 6] = True
            self.report["fire_circle"] = [int(x), int(self.feet[z, x]), int(z)]
        # Visitors start on the path nearest to the courtyard's fire circle, outside it.
        r, c = np.nonzero((self.kind == PATH) & (self.roof_over == BIG) & ~self.round)
        i = np.hypot(c - x, r - z).argmin()
        self.report["spawn"] = [int(c[i]), int(self.half[r[i], c[i]] // 2 + self.half[r[i], c[i]] % 2), int(r[i])]
        if self.outdoors.has_bus:                             # PGMaps has since drawn it
            return
        # The bus shelter: a glass back and a roof over open ground beside the stop.
        x, z = np.floor(self.to_cells(self.survey.local(*self.shelter))).astype(int)
        best = min(((np.hypot(r - z + .5, c - x + 1), r, c) for r in range(z - 7, z + 7) for c in range(x - 7, x + 7)
                    if free[r:r + 2, c:c + 4].all() and np.ptp(self.feet[r:r + 2, c:c + 4]) == 0), default=None)
        if best:
            _, r, c = best
            y = self.feet[r, c]
            back = r if (self.kind[r + 2, c:c + 4] > 0).sum() >= (self.kind[r - 1, c:c + 4] > 0).sum() else r + 1
            self.block[y:y + 3, back, c:c + 4] = self.id("minecraft:glass")
            self.block[y + 3, r:r + 2, c:c + 4] = self.id("minecraft:smooth_stone")
            self.keep_clear[r - 2:r + 4, c - 2:c + 6] = True
            self.report["bus_shelter"] = [int(c), int(y), int(r)]

    def plant(self):
        """One tree for each top in the canopy, as tall as it was measured. Its kind is a guess."""
        s = self.survey
        p = self.to_cells(s.from_grid(s.trees[:, :2] + .5))
        c, r = np.floor(p).astype(int).T
        tall = np.rint(s.trees[:, 2] / 10).astype(int)
        ok = (r > 5) & (c > 5) & (r < self.shape[0] - 5) & (c < self.shape[1] - 5)
        r, c, tall = r[ok], c[ok], tall[ok]
        paved = self.kind > 0
        busy = ndimage.binary_dilation(paved | self.keep_clear) | ndimage.binary_dilation(self.touch, iterations=2) \
            | ndimage.binary_dilation(self.hard | (self.other > 0), iterations=2) | self.bridge
        ok = self.soft[r, c] & ~busy[r, c] & (self.block[np.maximum(self.feet[r, c], 0), r, c] == 0)
        r, c, tall = r[ok], c[ok], tall[ok]
        planted = ndimage.distance_transform_edt(~paved)[r, c] < 9
        dice = (r * 7919 + c * 104729) % 100
        leafy = np.where(tall < 9, planted | (dice < 40), dice < 15)
        self.grown = np.c_[c, self.feet[r, c], r, tall, leafy]
        count = collections.Counter()
        for kind in (True, False):
            wood, leaf = (self.id(b) for b in TREE[kind])
            for h in np.unique(tall[leafy == kind]):
                mine = (leafy == kind) & (tall == h)
                a, b, y = r[mine], c[mine], self.feet[r[mine], c[mine]]
                count["birch" if kind else "spruce"] += len(a)
                for k in range(h - 1):
                    self.block[y + k, a, b] = wood
                for dy, dr, dc in crown(int(h), bool(kind)):
                    q = y + dy, np.clip(a + dr, 0, self.shape[0] - 1), np.clip(b + dc, 0, self.shape[1] - 1)
                    free = (self.block[q] == 0) & ~self.air[q] & ~((paved | self.touch)[q[1:]] & (q[0] < self.over_path(q[1], q[2]))) \
                        & self.valid[q[1:]]
                    self.block[q[0][free], q[1][free], q[2][free]] = leaf
        self.report["trees"] = dict(count, seen=len(s.trees))

    def fill_holes(self):
        """Holes between walls that one can fall into and not walk out of, now that
        all the ground is there: filled up to where one falls from."""
        codes = [audit.kind_of(n) if i else (0, 0) for i, n in enumerate(self.names)]
        kind, face = (np.array([c[k] for c in codes], np.uint8) for k in (0, 1))
        stone = self.id("minecraft:smooth_stone")
        lawn = [i for i, name in enumerate(self.names) if "grass_block" in name]

        joined = None                 # where one gets to from the lawn, on the whole site

        def fill(z0, z1, x0, x1):
            nonlocal joined
            block, air = self.block[:, z0:z1, x0:x1], self.air[:, z0:z1, x0:x1]
            K, F = (np.ascontiguousarray(np.pad(v[block], ((0, 4), (0, 0), (0, 0))).transpose(2, 0, 1)) for v in (kind, face))
            label, done = audit.flood(K, F), []
            if joined is None:
                main = int(np.bincount(label[label >= 0]).argmax())
                joined = label == main
            else:                     # cut out of the site, what is joined may be in several pieces
                ours = np.unique(label[joined[x0:x1, :, z0:z1] & (label >= 0)])
                main = int(ours[0]) if len(ours) else -2
                label[np.isin(label, ours)] = main
            # A paved nook of a block or three is filled even if it is one step deep. On a slope
            # of grass that would only make the next block along the deep one.
            nooks = [p for p in audit.traps(K, label, small=3, main=main) if block[p[1] - 1, p[2], p[0]] not in lawn]
            for x, y, z, deep in sorted({*audit.traps(K, label, least=2, main=main), *nooks}):
                up = slice(y, y + deep)
                if air[up, z, x].any() or any((K[x + a, up, z + b] == audit.DOOR).any() for a, b in SIDES):
                    continue
                block[up, z, x] = block[y - 1, z, x] if K[x, y - 1, z] == audit.SOLID else stone
                done.append((z0 + z, x0 + x))
            return done
        n, (_, rows, cols) = 0, self.block.shape
        for _ in range(10):
            joined = None
            new = fill(0, rows, 0, cols)
            n += len(new)
            if not new:
                break
            # A filled block may leave the next one deeper. That is looked at close by only.
            spots = np.zeros((rows // 32 + 1, cols // 32 + 1), bool)
            for z, x in new:
                spots[z // 32, x // 32] = True
            for a, b in ndimage.find_objects(ndimage.label(spots, np.ones((3, 3)))[0]):
                box = max(a.start * 32 - 32, 0), min(a.stop * 32 + 32, rows), max(b.start * 32 - 32, 0), min(b.stop * 32 + 32, cols)
                for _ in range(24):
                    new = fill(*box)
                    n += len(new)
                    if not new:
                        break
        self.report["holes_filled"] = n

    def over_path(self, r, c):
        return np.where(self.kind[r, c] > 0, self.half[r, c] // 2, self.feet[r, c]) + 4

    # -- the outcome --------------------------------------------------------
    def walks(self):
        """Every path: where it runs here, and how steep the LiDAR says it is."""
        rows, places = [], []
        for k, (name, legs) in self.paths.items():
            if k == "links":
                continue
            at = np.concatenate([along(*leg) for leg in legs])
            h = self.survey.smooth(at, self.survey.ground)
            over = self.survey.smooth(at, ndimage.binary_dilation(self.survey.bridge, iterations=4)) > 0.5
            if over.any() and not over.all():                 # on the bridge, not down in the ravine
                h = np.interp(np.arange(len(at)), np.flatnonzero(~over), h[~over])
            run = np.r_[0, np.cumsum(np.hypot(*np.diff(at, axis=0).T))]
            jump = np.r_[False, np.hypot(*np.diff(at, axis=0).T) > 1]
            grade = [abs(np.interp(min(x + 8, run[-1]), run, h) - np.interp(x, run, h)) / min(8, max(run[-1], 1))
                     for x in np.arange(0, max(run[-1] - 8, 0.1), 2)]
            c = np.floor(self.to_cells(at)).astype(int)
            on = (c >= 0).all(1) & (c[:, 0] < self.shape[1]) & (c[:, 1] < self.shape[0])
            on[on] &= self.kind[c[on][:, 1], c[on][:, 0]] > 0
            cells = [(int(x), int(self.half[z, x] // 2), int(z)) for x, z in dict.fromkeys(map(tuple, c[on].tolist()))]
            places.append(dict(id=k, name=name, cells=cells))
            rows.append(dict(path=k, name=name, metres=round(float(run[~jump][-1])), low=round(float(h.min()), 1),
                             high=round(float(h.max()), 1), climb=round(float(np.ptp(h)), 1),
                             steepest=round(100 * float(max(grade))), paved=round(100 * float(on.mean())),
                             **{n: round(100 * float(np.mean([a <= g < b for g in grade])))
                                for n, a, b in (("easy", 0, .05), ("ramp", .05, 1 / 12), ("steep", 1 / 12, 9))}))
        return rows, places

    def save(self):
        ys, rs, cs = np.nonzero(self.block)
        out, base = self.out, int(ys.min())
        names = np.array([f'"{n}"' if "," in n else n for n in self.names], object)[self.block[ys, rs, cs]]
        text = "x,y,z,block\n" + "".join(f"{x},{y},{z},{n}\n" for x, y, z, n in
                                          zip(cs.tolist(), (ys - base).tolist(), rs.tolist(), names))
        for old in ("plain.csv", "under.json", "earth.gz"):       # of the materials and the earth of the last build
            (self.out / old).unlink(missing_ok=True)
        for f in ("base.csv", "blocks.csv"):
            (out / f).write_text(text)
        main = self.parts["main"].places
        places = dict(nodes=[None] * len(main["nodes"]), edges=main["edges"], rooms=[], inside=[], spaces=[], ramps=[], doors=[],
                      origin=[int(self.origin[0]), 0, int(self.origin[1])],
                      levels={h: int(y + self.parts["main"].shift[1] - base) for h, y in main["levels"].items()})
        stairs, views = dict(stairs=[], unsolved=[]), {}
        for code, part in self.parts.items():
            move = lambda cells: (part.cells(cells) - (0, base, 0)).tolist() if len(cells) else []      # noqa: E731
            line = lambda pts: [[float(a), y + int(part.shift[1]) - base, float(b)] for (a, b), y in          # noqa: E731
                                zip(part.point(np.array(pts)[:, [0, 2]]), (p[1] for p in pts))] if pts else []
            for i, p in enumerate(part.places["nodes"]):
                if p:
                    places["nodes"][i] = move(p)
            places["rooms"] += part.places["rooms"]
            for k in ("inside", "spaces", "ramps"):
                places[k] += [{**r, "cells": move(r["cells"])} for r in part.places.get(k, [])]
            places["doors"] += [move(d) for d in part.places["doors"]]
            places.setdefault("entrances", []).extend({**e, "at": move([e["at"]])[0], "out": move([e["out"]])[0]} for e in part.places.get("entrances", []))
            for k in stairs:
                stairs[k] += [{**s, "id": s["id"] if code == "main" else f"{code} {s['id']}", "path": move(s["path"]),
                               "second": move(s.get("second") or []), "middle": line(s.get("middle") or [])}
                              for s in part.stairs[k]]
            box = part.cells(np.array([(x, 0, z) for x, z in (np.argwhere(part.columns).min(0), np.argwhere(part.columns).max(0))]))
            for label, y in part.report["feet"].items():
                name = label if code == "main" else f"{code}-{1 + list(part.report['feet']).index(label)}"
                views[name] = [int(y + part.shift[1] - base), *map(int, (*box[:, [0, 2]].min(0), *box[:, [0, 2]].max(0)))]
        self.report["spawn"][1] -= base
        # The buildings without plans, whose insides are made up: a list of their own, so that nobody takes them for rooms of
        # the plans. The audit asks for every door, stair and room in it, and the walkers go there.
        lower = lambda cells: [[x, y - base, z] for x, y, z in cells]                                            # noqa: E731
        for i in self.insides:
            i["report"]["feet"] = [y - base for y in i["report"]["feet"]]
            for d in i["report"]["doors"]:
                d["at"][1] -= base
        places["shells"] = [dict(id=i["id"], number=i["number"], doors=[lower(d) for d in i["doors"]],
                                 rooms=[{**r, "cells": lower(r["cells"])} for r in i["rooms"]]) for i in self.insides]
        stairs["stairs"] += [{**s, "path": lower(s["path"]), "second": lower(s["second"]), "middle": lower(s["middle"])}
                             for i in self.insides for s in i["stairs"]]
        places["ramps"] += [{**q, "cells": [(x, y - base, z) for x, y, z in q["cells"]]} for q in self.outdoors.ramps]
        self.report["outdoors"] = self.outdoors.report
        rows, places["paths"] = self.walks()
        for p in places["paths"]:
            p["cells"] = [(x, y - base, z) for x, y, z in p["cells"]]
        feet = np.where(self.soft, self.feet - base, -1)
        feet = np.where(self.kind > 0, self.half // 2 - base, feet)
        np.savez_compressed(out / "ground.npz", feet=feet.astype("i2"), kind=self.kind, other=self.other,
                            true=np.where(self.valid, self.true - self.level1 + self.floor1, np.nan).astype("f4"),
                            bridge=self.bridge, trees=self.grown - (0, base, 0, 0, 0))
        # For the materials of the outside (finish.py): each drawing's metres of height, and the block that is.
        heights = {}
        for code, part in self.parts.items():
            up = {int(h) / 1000: int(y + part.shift[1] - base) for h, y in part.places["levels"].items()}
            first = 0 if code == "main" else min(up)
            heights[code] = sorted((h - first, y) for h, y in up.items())
        np.savez_compressed(out / "plan.npz", plan=self.plan, codes=np.array(list(self.parts)), heights=json.dumps(heights),
                            outside=json.dumps(shells.outside(self.root / source.PAGE, self.keep)),
                            canopies=self.canopies - (0, base, 0))
        self.report["named"] = halls.named(places, self.root / source.PAGE)
        halls.keep(self, self.root / source.PAGE)
        (out / "places.json").write_text(json.dumps(places))
        (out / "stairs.json").write_text(json.dumps(stairs, indent=0))
        (out / "paths.json").write_text(json.dumps(rows, indent=1))
        self.report.update(
            blocks=len(ys), size=[self.shape[1], int(np.ptp(ys)) + 1, self.shape[0]], views=views, scale=self.scale,
            feet={k: v[0] for k, v in views.items() if "-" not in k or not k.startswith(DETACHED)},
            detached={c: dict(quarter_turns=self.parts[c].turn, at=self.parts[c].shift.tolist()) for c in DETACHED},
            surface={n: int((self.kind == k).sum()) for n, k in (("road", ROAD), ("path", PATH), ("steep path", STEEP))},
            grass=int((self.soft & (self.kind == 0)).sum()), undrawn=self.others)
        (out / "report.json").write_text(json.dumps(self.report, indent=1, default=int))


def spawn(out):
    """How to export this world: where a visitor starts, and no flat plain under the site."""
    path = out / "report.json"
    at = json.loads(path.read_text()).get("spawn") if path.exists() else None
    under = "".join(f" --{what} {out / name}" for what, name in (("earth", "earth.gz"), ("dug", "dug.csv"), ("entities", "under.json"))
                    if (out / name).exists())
    return "--no-floor --spawn " + ",".join(map(str, at)) + under if at else ""


def main():
    import time
    if sys.argv[1] == "spawn":
        print(spawn(Path(sys.argv[2])))
        return
    out, root, keep = map(Path, sys.argv[1:4])
    t = time.time()
    g = Grounds(out, root, keep)
    print(f"{time.time() - t:6.1f}s  read", flush=True)
    g.lay(lambda what: print(f"{time.time() - t:6.1f}s  {what}", flush=True))
    print(json.dumps({k: v for k, v in g.report.items() if k not in ("views", "undrawn", "feet")}, default=int))


if __name__ == "__main__":
    main()
