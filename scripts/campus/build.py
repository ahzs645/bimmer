#!/usr/bin/env python3
"""Stage 5: corrected plan -> blocks.

    build.py out/campus/plan.pkl out/campus [--scale 1.0] [--storey 4]

Writes blocks.csv (the format every other tool here reads), stairs.json for
walker/walk_stairs.mjs, and report.json.
"""
from __future__ import annotations

import argparse
import collections
import csv
import json
import pickle
import sys
import time
from pathlib import Path

import numpy as np
import shapely as sh
from scipy import ndimage

sys.path.insert(0, str(Path(__file__).resolve().parent))
import correct  # noqa: E402
import snap  # noqa: E402
import stairs as st  # noqa: E402

FLOORS = {"deck": "smooth_stone", "walkway": "polished_andesite", "floor": "smooth_stone", "staff": "pink_terracotta",
          "teaching": "yellow_terracotta", "lab": "purple_terracotta", "study": "lime_terracotta",
          "meeting": "orange_terracotta", "office": "birch_planks", "retail": "magenta_terracotta",
          "dining": "acacia_planks", "suite": "light_gray_terracotta", "other": "white_terracotta",
          "washroom": "light_blue_terracotta"}
WALL_IN, WALL_OUT = "minecraft:white_concrete", "minecraft:light_gray_concrete"
MASS = "minecraft:stone_bricks"
STEP = "minecraft:stone_brick_stairs[facing={},half=bottom,shape=straight,waterlogged=false]"
LANDING = "minecraft:stone_bricks"
GLASS = "minecraft:glass"
ROOF, GLASS_ROOF = "minecraft:smooth_stone", "minecraft:light_blue_stained_glass"
LAMP = "minecraft:lantern[hanging=true,waterlogged=false]"
FENCE = "minecraft:iron_bars"


class World:
    """The block grid, with what each block is for."""

    KINDS = ("air", "floor", "wall", "door", "keep", "glass", "roof", "lamp")

    def __init__(self, shape, y0, y1):
        self.y0 = y0
        self.block = np.zeros((y1 - y0, *shape), np.uint16)
        self.use = np.zeros((y1 - y0, *shape), np.uint8)
        self.hold = np.zeros((y1 - y0, *shape), bool)     # air a stair needs: never fill
        self.names = [""]
        self.ids = {"": 0}

    def id(self, name):
        if name not in self.ids:
            self.ids[name] = len(self.names)
            self.names.append(name)
        return self.ids[name]

    def held(self, r, c, y):
        i = y - self.y0
        return 0 <= r < self.hold.shape[1] and 0 <= c < self.hold.shape[2] and bool(self.hold[i, r, c])

    def put(self, r, c, y, name, kind):
        if 0 <= r < self.block.shape[1] and 0 <= c < self.block.shape[2] and not self.hold[y - self.y0, r, c]:
            self.block[y - self.y0, r, c] = self.id(name)
            self.use[y - self.y0, r, c] = self.KINDS.index(kind)

    def drop(self, r, c, y):
        self.block[y - self.y0, r, c] = 0
        self.use[y - self.y0, r, c] = 0

    def kind(self, r, c, y):
        if not (0 <= r < self.block.shape[1] and 0 <= c < self.block.shape[2]
                and 0 <= y - self.y0 < self.block.shape[0]):
            return "keep"
        k = self.KINDS[self.use[y - self.y0, r, c]]
        return {"glass": "wall", "roof": "floor", "lamp": "air", "door": "keep"}.get(k, k)

    def clear(self, r, c, y):
        return self.kind(r, c, y) == "air"


def cover(polys, shape, grow=0.0):
    """Block columns whose centre a shape covers."""
    mask = np.zeros(shape, bool)
    for p in polys:
        if grow:
            p = p.buffer(grow)
        if p.is_empty:
            continue
        x0, z0, x1, z1 = np.floor(p.bounds).astype(int)
        x0, z0, x1, z1 = max(x0, 0), max(z0, 0), min(x1 + 1, shape[1]), min(z1 + 1, shape[0])
        if x1 <= x0 or z1 <= z0:
            continue
        gx, gz = np.meshgrid(np.arange(x0, x1) + .5, np.arange(z0, z1) + .5)
        sh.prepare(p)
        mask[z0:z1, x0:x1] |= sh.contains_xy(p, gx, gz)
    return mask


def moved(layer, geom):
    """Straightened geometry, carried along with its snapped walls."""
    if geom.is_empty:
        return geom
    out = sh.transform(geom, layer.settle)
    return out if out.is_valid else sh.make_valid(out)


def make_layers(plan, m):
    layers = []
    for s in plan["storeys"].values():
        # The 3 m gallery is drawn on Floor 2 but passes under its deck.
        for group in ([h for h in s["levels"] if h == 3000], [h for h in s["levels"] if h != 3000]):
            if group:
                parts = {k: [m.shape(p[1]) for p in s[k] if p[0] in group]
                         for k in ("walls", "glass", "doors")}
                layer = snap.Layer((s["storey"], "gallery" if group == [3000] else "main"), group, parts)
                layer.slabs = [(h, use, m.shape(p)) for h, use, p in s["slabs"] if h in group]
                if 4400 in group:
                    layer.slabs += [(h, "deck", m.shape(p)) for h, p in plan.get("decks", [])]
                layer.door_meta = [(p[0], p[2]) for p in s["doors"] if p[0] in group]
                layers.append(layer)
    return layers


class Builder:
    def __init__(self, plan, scale=1.0, storey=4):
        self.plan, self.scale, self.H = plan, scale, storey
        self.report = dict(scale=scale, storey_blocks=storey)
        self.map = correct.straighten(plan, scale)
        self.shape = int(self.map.Z.max()) + 2, int(self.map.X.max()) + 2
        self.table = correct.levels(plan, storey)
        self.curve = correct.height_curve(self.table)
        self.layers = make_layers(plan, self.map)
        rep = snap.snap(self.layers, self.shape, scale)
        for r in rep.values():
            mv = r.pop("moved")
            r["moved_median"], r["moved_p99"] = (round(float(np.percentile(mv, q)), 2) for q in (50, 99))
        self.report["snap"] = rep
        self.world = World(self.shape, min(self.table.values()) - 3, max(self.table.values()) + 8)

    # -- floors, walls and roofs -------------------------------------------
    def floors(self):
        for layer in self.layers:
            layer.wall = snap.wall_cells(layer, self.shape)
            level = np.full(self.shape, -99)
            use = np.zeros(self.shape, np.uint8)
            names = list(FLOORS)
            order = sorted(layer.slabs, key=lambda s: (s[0], s[1] != "deck", s[1] != "floor", -s[2].area))
            for h, kind, p in order:
                hit = cover([moved(layer, p)], self.shape)
                level[hit], use[hit] = self.table[h], names.index(kind)
            isroom = level > -99
            walls = np.zeros(self.shape, bool)
            for q in layer.wall:
                walls[q] = True
            # Rooms are drawn to the wall face; close the last part-block to the wall.
            gap = ndimage.binary_closing(isroom | walls, np.ones((3, 3))) & ~isroom
            gap &= ndimage.binary_dilation(walls, np.ones((3, 3))) | walls
            dist, near = ndimage.distance_transform_edt(~isroom, return_indices=True)
            fill = gap & (dist < 3)
            level[fill], use[fill] = level[near[0], near[1]][fill], use[near[0], near[1]][fill]
            layer.level, layer.use, layer.names, layer.walls = level, use, names, walls
            layer.near = np.where(dist < 6, level[near[0], near[1]], -99)

    def roof_levels(self):
        """Where the source's shell has a roof, and how high, in blocks."""
        top = np.full(self.shape, -99)
        for h, p in self.plan.get("roofs", []):
            y = int(round(float(self.curve(min(h, 13400)))))
            hit = cover([self.map.shape(p)], self.shape)
            top[hit] = np.maximum(top[hit], y)
        return top

    def raise_shell(self):
        w, H = self.world, self.H
        roofs = self.roof_levels()
        stack = np.array([l.level for l in self.layers])
        order = np.argsort([max(l.levels) for l in self.layers])
        self.above = {}
        for i in order:
            layer = self.layers[i]
            own = np.where(layer.level > -99, layer.level, layer.near)
            base = np.where(own > -99, own, self.table[layer.levels[-1]])
            higher = np.where(stack > base[None] + 1, stack, 999).min(0)      # next slab up
            ceiling = np.where(higher < 999, higher - 1, np.maximum(base + H - 1, roofs - 1))
            layer.base, layer.ceiling = base, ceiling
            lowest = np.where(layer.level > -99, layer.level, 99)
            lowest = ndimage.minimum_filter(lowest, 3)
            highest = ndimage.maximum_filter(np.where(layer.level > -99, layer.ceiling, -99), 3)
            layer.lowest = np.where(lowest < 99, lowest, base)
            layer.highest = np.where(highest > -99, np.minimum(highest, base + H + 4), base + H - 1)
        for i in order:
            layer = self.layers[i]
            indoors = ndimage.binary_fill_holes((layer.level > -99) | layer.walls)
            outside = ~ndimage.binary_erosion(indoors, np.ones((3, 3)))
            layer.outside = outside
            for r, c in zip(*np.nonzero(layer.level > -99)):
                y = layer.level[r, c]
                if not layer.walls[r, c]:
                    w.put(r, c, y - 1, "minecraft:" + FLOORS[layer.names[layer.use[r, c]]], "floor")
            for (r, c), glass in layer.wall.items():
                lo, hi = layer.lowest[r, c], layer.highest[r, c]
                name = GLASS if glass else MASS if layer.mass[r, c] else \
                    WALL_OUT if outside[r, c] else WALL_IN
                w.put(r, c, lo - 1, WALL_OUT, "wall" if layer.level[r, c] < -50 else "floor")
                for y in range(lo, hi):
                    w.put(r, c, y, name, "glass" if glass else "wall")
        # Close the top of every column that has a floor and nothing over it.
        covered = np.zeros(self.shape, bool)
        for i in order[::-1]:
            layer = self.layers[i]
            here = (layer.level > -99) | layer.walls
            for r, c in zip(*np.nonzero(here & ~covered)):
                y = max(layer.ceiling[r, c], layer.highest[r, c] if layer.walls[r, c] else -99)
                if w.kind(r, c, y) == "air":
                    void = layer.ceiling[r, c] - layer.level[r, c] > H and layer.level[r, c] > -50
                    w.put(r, c, y, GLASS_ROOF if void else ROOF, "roof")
            covered |= here

    # -- doors --------------------------------------------------------------
    def doors(self):
        tally = collections.Counter()
        self.door_cells = []
        for number, layer in enumerate(self.layers):
            for geom, (mm, kind) in zip(layer.parts["doors"], layer.door_meta):
                rect = geom.minimum_rotated_rectangle
                if rect.geom_type != "Polygon":
                    continue
                xy = np.asarray(rect.exterior.coords)
                sides = np.diff(xy[:3], axis=0)
                size = np.hypot(*sides.T)
                centre = xy[:4].mean(0)
                i, j = (np.array(centre[::-1]) * snap.PX).astype(int)
                run = None
                for ax in (0, 1):
                    window = layer.index[ax][max(i - 3, 0):i + 4, max(j - 3, 0):j + 4]
                    ids = window[window >= 0]
                    if len(ids):
                        k = np.bincount(ids).argmax()
                        cand = layer.runs[k]
                        if run is None or cand.b - cand.a > run.b - run.a:
                            run = cand
                at = layer.settle(centre[None])[0]
                if run is not None:
                    axis = run.axis
                    line = run.line
                    # Along a wall, the opening is the rectangle's extent along it.
                    width = np.ptp(xy[:, 1 - axis])
                else:
                    long = sides[size.argmax()]
                    axis = 0 if abs(long[1]) > abs(long[0]) else 1
                    line = int(np.floor(at[axis]))
                    width = size.max()
                    options = [q for q in layer.wall if abs(q[1 - axis] - line) <= 1
                               and abs(q[axis] - int(at[1 - axis])) <= 1]
                    if not options:
                        tally["no wall"] += 1
                        continue
                    line = min(options, key=lambda q: abs(q[1 - axis] + .5 - at[axis]))[1 - axis]
                wide = 2 if width > 1.45 * self.scale or width > 1.7 else 1
                first = int(np.floor(at[1 - axis] - (wide - 1) / 2))
                placed = self.fit_door(layer, axis, line, first, wide, tally)
                if placed:
                    self.door_cells.append((number, mm, kind, placed))
        self.report["doors"] = dict(tally)

    def side_ok(self, layer, r, c, y):
        w = self.world
        for dy in (0, 1, -1):
            if w.kind(r, c, y + dy) == "air" and w.kind(r, c, y + dy + 1) == "air" \
                    and w.kind(r, c, y + dy - 1) in ("floor", "keep"):
                return y + dy
        return None

    def fit_door(self, layer, axis, line, first, wide, tally):
        """Seat a door where both sides can be stood on, sliding along the wall."""
        w = self.world

        def cells(t, n):
            return [((t + k, line) if axis == 0 else (line, t + k)) for k in range(n)]
        ahead = (0, 1) if axis == 0 else (1, 0)
        for n in ([2, 1] if wide == 2 else [1]):
            for slide in (0, 1, -1, 2, -2):
                here = cells(first + slide, n)
                ok, ys = True, []
                for r, c in here:
                    if not (1 < r < self.shape[0] - 2 and 1 < c < self.shape[1] - 2) \
                            or (r, c) not in layer.wall or any(
                                w.kind(r, c, layer.base[r, c] + k) != "wall" for k in (0, 1)):
                        ok = False
                        break
                    guess = layer.base[r, c]
                    a = self.side_ok(layer, r + ahead[0], c + ahead[1], guess)
                    b = self.side_ok(layer, r - ahead[0], c - ahead[1], guess)
                    if a is None or b is None or a != b:
                        # one side out of doors, or a step: use the side that exists
                        a = b = a if b is None else b if a is None else max(a, b)
                        if a is None or slide in (0,) and n == wide and self.better(layer, axis, line, first, n, ahead):
                            ok = False
                            break
                    ys.append(a)
                if ok and len(set(ys)) == 1:
                    self.hang(here, ys[0], axis)
                    tally["double" if n == 2 else "single"] += 1
                    tally["slid"] += slide != 0
                    return here, ys[0]
        tally["blocked"] += 1
        return None

    def better(self, layer, axis, line, first, n, ahead):
        """Is there a neighbouring seat with floor on both sides?"""
        for slide in (1, -1):
            good = True
            for k in range(n):
                r, c = (first + slide + k, line) if axis == 0 else (line, first + slide + k)
                if (r, c) not in layer.wall:
                    return False
                y = layer.base[r, c]
                a = self.side_ok(layer, r + ahead[0], c + ahead[1], y)
                b = self.side_ok(layer, r - ahead[0], c - ahead[1], y)
                good &= a is not None and a == b
            if good:
                return True
        return False

    def hang(self, cells, y, axis):
        face = "east" if axis == 0 else "south"
        for k, (r, c) in enumerate(cells):
            # Facing east, the hinge's left is north; facing south, it is east.
            first_is_left = axis == 0
            hinge = "left" if (k == 0) == first_is_left or len(cells) == 1 else "right"
            for half, dy in (("lower", 0), ("upper", 1)):
                self.world.put(r, c, y + dy, f"minecraft:oak_door[facing={face},half={half},"
                               f"hinge={hinge},open=false,powered=false]", "door")
            if self.world.kind(r, c, y - 1) not in ("floor", "keep"):
                self.world.put(r, c, y - 1, WALL_OUT, "floor")

    # -- stairs ------------------------------------------------------------
    def floor_cells(self, cells, y, reach):
        w = self.world
        out = set()
        for r, c in cells:
            for i in range(r - reach, r + reach + 1):
                for j in range(c - reach, c + reach + 1):
                    if abs(i - r) + abs(j - c) <= reach + 1 and w.kind(i, j, y - 1) == "floor" \
                            and w.kind(i, j, y) == "air" and w.kind(i, j, y + 1) == "air":
                        out.add((i, j, y))
        return sorted(out)

    def layer_at(self, mm):
        return next(l for l in self.layers if mm in l.levels)

    def stairs(self):
        w = self.world
        slabs = {}
        for s in self.plan["storeys"].values():
            for h in s["levels"]:
                slabs.setdefault(h, []).extend(p for k, _, p in s["slabs"] if k == h)
        trees = {h: sh.STRtree(v) for h, v in slabs.items()}

        def touches(h, p):
            return not p.is_empty and len(trees[h].query(p, predicate="dwithin", distance=0.3)) > 0

        found, loose = st.flights(self.plan, touches)
        self.flights = []
        for a, b, part in found:
            self.flights.append(self.flight(a, b, part))
        self.continue_cut_flights(loose)
        self.flights = [f for f in self.flights if f.cells]
        self.name_flights()
        self.loose = [(a, b, len(p), [round(v, 1) for v in sh.union_all([t[1] for t in p]).centroid.coords[0]])
                      for a, b, p in loose if len(p) > 1]

    def flight(self, a, b, part):
        f = st.Flight("", a, b, [(h, p) for h, p, _ in part], tuple(sorted({s for *_, s in part})))
        layer = self.layer_at(a)
        for h, p in f.treads:
            y = float(self.curve(h))
            hit = cover([moved(layer, self.map.shape(p))], self.shape, 0.12)
            for r, c in zip(*np.nonzero(hit)):
                f.cells[int(r), int(c)] = max(y, f.cells.get((int(r), int(c)), -99))
        return f

    def continue_cut_flights(self, loose):
        """A flight the source cuts off at the drawing plane still goes somewhere:
        up its own well, to the next floor beside it."""
        for item in list(loose):
            a, b, part = item
            if a is None or b is not None or len(part) < 4:
                continue
            f = self.flight(a, a, part)
            if not f.cells:
                continue
            rows, cols = np.array(list(f.cells)).T
            box = slice(rows.min() - 2, rows.max() + 3), slice(cols.min() - 2, cols.max() + 3)
            tops = sorted({int(v) for l in self.layers for v in np.unique(l.level[box]) if v > self.table[a] + 2})
            if not tops:
                continue
            f.high = next(h for h, y in self.table.items() if y == tops[0])
            f.open_head = True
            for g in list(self.flights):       # the same well, one storey up
                if g.low == f.high and any((r + i, c + j) in f.cells for r, c in g.cells
                                           for i in (-1, 0, 1) for j in (-1, 0, 1)):
                    for q in g.cells:
                        f.cells.setdefault(q, float("nan"))
            self.flights.append(f)
            loose.remove(item)

    def route_stairs(self):
        """Solve every flight; whoever fails goes first next time round."""
        first = {}
        best = None
        start = self.world.block.copy(), self.world.use.copy(), self.world.hold.copy()
        for attempt in range(6):
            self.world.block, self.world.use, self.world.hold = (v.copy() for v in start)
            # Tight wells first: a grand stair can give way, a shaft cannot.
            order = sorted(self.flights, key=lambda f: (-first.get(f.id, 0), len(f.cells)))
            for f in order:
                f.option, f.path, f.steps = None, [], {}
                if st.solve(self.world, f, self.table[f.low], self.table[f.high], self.floor_cells):
                    self.lay(f)
            rank = [f.id for f in order if f.option in (None, "carved", "ladder")]
            score = sum({None: 100, "ladder": 20, "carved": 5, "widened": 1}.get(f.option, 0) for f in order)
            if best is None or score < best[0]:
                best = score, [(f, f.option, f.path, f.steps) for f in order], \
                    (self.world.block, self.world.use, self.world.hold)
            if not rank:
                break
            for k in rank:
                first[k] = first.get(k, 0) + 1
        for f, *v in best[1]:
            f.option, f.path, f.steps = v
        self.world.block, self.world.use, self.world.hold = best[2]
        self.report["stair_rounds"] = attempt + 1

    def name_flights(self):
        """Name each flight by the nearest stair number the source uses."""
        raw = self.plan["graph"]["raw"]
        marks = [(row[1], row[5] / 1000, row[6] / 1000) for row in raw["targets"].get("stairs", [])]
        seen = collections.Counter()
        for f in self.flights:
            c = sh.union_all([p for _, p in f.treads]).centroid
            best = min(marks, key=lambda q: np.hypot(q[1] - c.x, q[2] - c.y), default=None)
            name = best[0] if best and np.hypot(best[1] - c.x, best[2] - c.y) < 9 else f"at {c.x:.0f},{c.y:.0f}"
            seen[name, f.low] += 1
            n = seen[name, f.low]
            f.id = f"{name} {f.low / 1000:g}>{f.high / 1000:g}" + (f" ({n})" if n > 1 else "")

    def lay(self, f):
        """Cut the well and set the blocks of a solved flight."""
        w = self.world
        if f.option == "ladder":
            for (r, c, y), face in f.steps.items():
                w.drop(r, c, y)
                w.put(r, c, y, f"minecraft:ladder[facing={face[7:]},waterlogged=false]", "keep")
            r, c, y = f.path[-2]
            for k in (0, 1):
                w.drop(r, c, y + k)
                w.hold[y + k - w.y0, r, c] = True
            for q in (f.path[0], f.path[-1]):
                w.use[q[2] - 1 - w.y0, q[0], q[1]] = w.KINDS.index("keep")
            return
        st.widen(w, f)
        path = [tuple(p) for p in f.path]
        rises = {a for a, b in zip(path, path[1:]) if b[2] > a[2]}
        for q in f.steps:
            tall = q in rises or q not in path
            for k in range(3 if tall else 2):
                w.drop(q[0], q[1], q[2] + k)
        for (r, c, y), face in f.steps.items():
            if face:
                w.put(r, c, y - 1, STEP.format(face), "keep")
            elif w.kind(r, c, y - 1) == "floor":
                w.use[y - 1 - w.y0, r, c] = w.KINDS.index("keep")
            elif w.kind(r, c, y - 1) != "keep":
                w.put(r, c, y - 1, LANDING, "keep")
        for q in f.steps:
            for k in range(3 if q in rises else 2):
                w.hold[q[2] + k - w.y0, q[0], q[1]] = True

    # -- outdoors ----------------------------------------------------------
    def terrain(self, margin=16):
        """Ground from the LiDAR, eased to meet every outside stair and door."""
        from scipy.interpolate import LinearNDInterpolator, NearestNDInterpolator
        g = self.plan["ground"]
        xy = self.map.forward(g[:, :2])
        inside = (xy[:, 0] > -20) & (xy[:, 1] > -20) & (xy[:, 0] < self.shape[1] + 20) & (xy[:, 1] < self.shape[0] + 20)
        xy, h = xy[inside], self.curve(g[inside, 2] * 1000)
        r, c = np.indices(self.shape)
        at = np.c_[c.ravel() + .5, r.ravel() + .5]
        ground = LinearNDInterpolator(xy, h)(at)
        ground = np.where(np.isnan(ground), NearestNDInterpolator(xy, h)(at), ground).reshape(self.shape)

        built = np.zeros(self.shape, bool)
        for l in self.layers:
            if l.key[0] in ("B", "1"):
                built |= (l.level > -99) | l.walls
        solid = ndimage.binary_fill_holes(built & ndimage.binary_opening(built, np.ones((3, 3)))) & built
        everything = solid.copy()
        for l in self.layers:
            everything |= l.level > -99
        pins = []
        for f in self.flights:
            y0 = self.table[f.low]
            for q, v in f.cells.items():
                if v <= y0 + 1.3 and not built[q]:
                    pins.append((*q, y0))
        for l in self.layers:
            for geom, (mm, kind) in zip(l.parts["doors"], l.door_meta):
                if kind == "exterior" and l.key[0] in ("1", "2"):
                    x, z = l.settle(np.array([[geom.centroid.x, geom.centroid.y]]))[0]
                    y = self.table[mm]
                    r0, c0 = int(z), int(x)
                    if abs(ground[r0, c0] - y) < 3.5:
                        pins.append((r0, c0, y))
        if pins:
            pins = np.array(pins)
            mark = np.ones(self.shape, bool)
            mark[pins[:, 0], pins[:, 1]] = False
            value = np.zeros(self.shape)
            value[pins[:, 0], pins[:, 1]] = pins[:, 2]
            dist, near = ndimage.distance_transform_edt(mark, return_indices=True)
            pull = np.clip(1 - (dist - 3) / 12, 0, 1)
            ground = ground * (1 - pull) + value[near[0], near[1]] * pull
        # No step taller than one block, so the grounds can be walked.
        level = np.rint(ground).astype(int)
        for _ in range(60):
            low = ndimage.minimum_filter(level, footprint=np.array([[0, 1, 0], [1, 1, 1], [0, 1, 0]])) + 1
            if (level <= low).all():
                break
            level = np.minimum(level, low)
        level = np.clip(level, self.world.y0 + 4, max(self.table.values()))
        show = ndimage.binary_dilation(everything, iterations=margin) & ~built
        w = self.world
        self.ground = np.where(show, level, -99)
        for r, c in zip(*np.nonzero(show)):
            y = level[r, c]
            # Under a deck the ground stays low enough to stand on.
            over = [int(l.level[r, c]) for l in self.layers if l.level[r, c] > -99]
            if over:
                y = min(y, min(over) - 3) if min(over) - y < 4 and min(over) - y > 0 else min(y, min(over) - 1)
                if y == min(over) - 1:
                    continue
            self.ground[r, c] = y
            w.put(r, c, y - 1, "minecraft:grass_block[snowy=false]", "floor")
            for k in (2, 3):
                if w.kind(r, c, y - k) == "air":
                    w.put(r, c, y - k, "minecraft:dirt", "floor")

    def tiers(self):
        """Raked seating: every row on its own half-block step."""
        rows = []
        for s in self.plan["storeys"].values():
            rows += [(h, p) for h, p in s["seats"]]
        single = [t for t in st.clean_treads(self.plan) if t[1].area > 5]
        used = {id(p) for f in self.flights for _, p in f.treads}
        rows += [(h, p) for h, p, _ in single if id(p) not in used]
        w = self.world
        n = 0
        for h, p in sorted(rows, key=lambda t: t[0]):
            layer = self.layer_at(max(k for k in self.table if k <= h + 40 and k != 3000))
            half = int(round(float(self.curve(h)) * 2))
            for r, c in zip(*np.nonzero(cover([moved(layer, self.map.shape(p))], self.shape, 0.1))):
                base = int(layer.near[r, c])
                if base < -50 or half <= 2 * base:
                    continue
                top = half // 2
                cells = range(base, top + (half % 2))
                if any(w.kind(r, c, y) not in ("air",) or w.held(r, c, y) for y in range(base, top + 3)):
                    continue
                for y in cells:
                    last = half % 2 and y == top
                    w.put(r, c, y, "minecraft:oak_slab[type=bottom,waterlogged=false]" if last
                          else "minecraft:oak_planks", "floor")
                n += 1
        self.report["tier_columns"] = n

    def windows(self):
        """Glaze the outside walls where the source's shell has panes."""
        w = self.world
        n = 0
        for (x, z), lo, hi, _ in self.plan.get("panes", []):
            mid = (lo + hi) / 2 * 1000
            storey = [k for k in self.table if k <= mid]
            if not storey:
                continue
            layer = self.layer_at(max(storey))
            q = layer.settle(self.map.forward([[x, z]]))[0]
            r, c = int(np.floor(q[1])), int(np.floor(q[0]))
            y = self.table[max(storey)]
            for i, j in ((0, 0), (0, 1), (0, -1), (1, 0), (-1, 0)):
                if (r + i, c + j) in layer.wall and layer.outside[r + i, c + j]:
                    for k in (1, 2):
                        if w.kind(r + i, c + j, y + k) == "wall":
                            w.put(r + i, c + j, y + k, GLASS, "glass")
                            n += 1
                    break
        self.report["window_blocks"] = n

    def lamps(self, every=5):
        """Hang a lantern under each ceiling, clear of heads and stairs."""
        w = self.world
        n = 0
        for layer in self.layers:
            for r, c in zip(*np.nonzero((layer.level > -99) & ~layer.walls)):
                if r % every or c % every:
                    continue
                y = layer.level[r, c]
                for k in range(3, self.H + 2):
                    if w.kind(r, c, y + k) != "air":
                        break
                if w.kind(r, c, y + k) == "floor" and w.clear(r, c, y + k - 1) and not w.held(r, c, y + k - 1) \
                        and not any(w.held(r, c, y + j) for j in range(k)):
                    w.put(r, c, y + k - 1, LAMP, "lamp")
                    n += 1
        self.report["lamps"] = n

    def save(self, out):
        w = self.world
        ys, rs, cs = np.nonzero(w.block)
        base = np.array([cs.min(), ys.min(), rs.min()])
        self.origin = base
        names = np.array(w.names, object)[w.block[ys, rs, cs]]
        out.mkdir(parents=True, exist_ok=True)
        with open(out / "blocks.csv", "w", newline="") as fh:
            fh.write("x,y,z,block\n")
            quoted = {n: f'"{n}"' if "," in n else n for n in w.names}
            fh.writelines(f"{x},{y},{z},{quoted[n]}\n" for x, y, z, n in
                          zip(cs - base[0], ys - base[1], rs - base[2], names))
        def feet(p):
            return [int(p[1] - base[0]), int(p[2] - w.y0 - base[1]), int(p[0] - base[2])]
        rows = [dict(id=f.id, option=f.option, low_mm=f.low, high_mm=f.high,
                     rise=self.table[f.high] - self.table[f.low], source_treads=len(f.treads),
                     blocks=len(f.steps), path=[feet(p) for p in f.path]) for f in self.flights]
        (out / "stairs.json").write_text(json.dumps(dict(stairs=[r for r in rows if r["option"]],
                                                         unsolved=[r for r in rows if not r["option"]]), indent=0))
        self.report["blocks"] = len(ys)
        self.report["size"] = [int(np.ptp(v)) + 1 for v in (cs, ys, rs)]
        self.report["stairs"] = dict(collections.Counter(f.option or "UNSOLVED" for f in self.flights))
        self.report["loose_treads"] = self.loose
        (out / "report.json").write_text(json.dumps(self.report, indent=1, default=int))


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("plan", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--scale", type=float, default=1.0, help="blocks per metre")
    ap.add_argument("--storey", type=int, default=4, help="blocks per storey")
    ap.add_argument("--reuse", action="store_true", help="start from the laid-out plan of the last run")
    a = ap.parse_args()
    t = time.time()

    def tick(what):
        print(f"{time.time() - t:6.1f}s  {what}", flush=True)
    cache = a.out / "laid.pkl"
    if a.reuse and cache.exists():
        b = pickle.loads(cache.read_bytes())
    else:
        b = Builder(pickle.loads(a.plan.read_bytes()), a.scale, a.storey)
        tick("straightened and snapped")
        b.floors(); tick("floors")
        a.out.mkdir(parents=True, exist_ok=True)
        cache.write_bytes(pickle.dumps(b))
    b.raise_shell(); tick("walls and roofs")
    b.stairs(); b.terrain(); tick("ground")
    b.route_stairs(); tick("stairs")
    b.doors(); tick("doors")
    b.tiers(); b.windows(); b.lamps(); tick("seating, windows and lamps")
    b.save(a.out); tick("saved")
    print(json.dumps({k: v for k, v in b.report.items()}, indent=1, default=int))
    for f in b.flights:
        if f.option not in ("faithful",):
            print(f"  {f.id:28} {f.option or 'UNSOLVED':10} cells {len(f.cells)}")


if __name__ == "__main__":
    main()
