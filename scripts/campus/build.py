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
import shutil
import sys
import time
from pathlib import Path

import numpy as np
import shapely as sh
from scipy import ndimage

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audit  # noqa: E402
import correct  # noqa: E402
import layout  # noqa: E402
import snap  # noqa: E402
import stairs as st  # noqa: E402

FLOORS = {"deck": "smooth_stone", "walkway": "polished_andesite", "floor": "smooth_stone", "staff": "pink_terracotta",
          "teaching": "yellow_terracotta", "lab": "purple_terracotta", "study": "lime_terracotta",
          "meeting": "orange_terracotta", "office": "birch_planks", "retail": "magenta_terracotta",
          "dining": "acacia_planks", "suite": "light_gray_terracotta", "other": "white_terracotta",
          "washroom": "light_blue_terracotta"}
WALL_IN, WALL_OUT = "minecraft:white_concrete", "minecraft:light_gray_concrete"
MASS = "minecraft:polished_diorite"        # stone brick means "stair" to the other audits
STEP = "minecraft:stone_brick_stairs[facing={},half=bottom,shape=straight,waterlogged=false]"
LANDING = "minecraft:stone_bricks"
GLASS = "minecraft:glass"
ROOF, GLASS_ROOF = "minecraft:smooth_stone", "minecraft:light_blue_stained_glass"
LAMP = "minecraft:lantern[hanging=true,waterlogged=false]"


ROOM = 24       # empty blocks kept on every side


class World:
    """The block grid, with what each block is for."""

    KINDS = ("air", "floor", "wall", "door", "keep", "glass", "roof", "lamp", "landing")

    def __init__(self, shape, y0, y1):
        self.y0 = y0
        self.block = np.zeros((y1 - y0, *shape), np.uint16)
        self.use = np.zeros((y1 - y0, *shape), np.uint8)
        self.hold = np.zeros((y1 - y0, *shape), bool)     # air a stair needs: never fill
        self.leads = None              # places that connect to the rest of a floor
        self.names = [""]
        self.ids = {"": 0}

    def id(self, name):
        if name not in self.ids:
            self.ids[name] = len(self.names)
            self.names.append(name)
        return self.ids[name]

    def door(self, r, c, y):
        return 0 <= r < self.use.shape[1] and 0 <= c < self.use.shape[2] and \
            self.use[y - self.y0, r, c] == self.KINDS.index("door")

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

    def dead_end(self, q):
        r, c, y = q
        return 0.0 if self.leads is None or self.leads[y - self.y0, r, c] else 20.0

    def look_round(self, cells, reach=18):
        """Refresh `leads` near a stair, now that others have been built."""
        r, c = np.array(list(cells)).T[:2]
        box = (slice(max(r.min() - reach, 0), r.max() + reach), slice(max(c.min() - reach, 0), c.max() + reach))
        label = audit.flood(*self.codes(box)).transpose(1, 2, 0)[:self.block.shape[0]]
        size = np.bincount(label[label >= 0].ravel(), minlength=1)
        self.leads[(slice(None), *box)] = (label >= 0) & (size[np.maximum(label, 0)] >= 80)

    def codes(self, box=(slice(None), slice(None))):
        """The grid as audit.py sees it: what each block does to a walker."""
        block = self.block[(slice(None), *box)]
        kind = np.array([0] + [audit.kind_of(n)[0] for n in self.names[1:]], np.uint8)
        face = np.array([0] + [audit.kind_of(n)[1] for n in self.names[1:]], np.uint8)
        k = np.pad(kind[block], ((0, 4), (0, 0), (0, 0))).transpose(2, 0, 1)
        return k, np.pad(face[block], ((0, 4), (0, 0), (0, 0))).transpose(2, 0, 1)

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
                layer.slabs += [(h, "deck", m.shape(p)) for h, p in plan.get("decks", []) if h in group]
                layer.door_meta = [(p[0], p[2]) for p in s["doors"] if p[0] in group]
                layers.append(layer)
    return layers


class Builder:
    def __init__(self, plan, scale=1.0, storey=4, before=None):
        self.plan, self.scale, self.H = plan, scale, storey
        self.report = dict(scale=scale, storey_blocks=storey)
        self.map = correct.straighten(plan, scale, before=before)
        if before is not None and before.map.scale != scale:
            before = None
        self.shape = int(self.map.Z.max()) + 2, int(self.map.X.max()) + 2
        self.table = correct.levels(plan, storey)
        self.curve = correct.height_curve(correct.levels(plan, storey, extra=False))
        self.layers = make_layers(plan, self.map)
        self.find_flights()
        rep = snap.snap(self.layers, self.shape, scale, before, self.wells_wanted())
        for r in rep.values():
            mv = r.pop("moved")
            r["moved_median"], r["moved_p99"] = (round(float(np.percentile(mv, q)), 2) for q in (50, 99))
        self.report["snap"], self.report["map_kept"] = rep, self.map.kept
        self.world = World(self.shape, min(self.table.values()) - 9, max(self.table.values()) + 18)

    def read_ground(self):
        from scipy.interpolate import LinearNDInterpolator, NearestNDInterpolator
        g = self.plan["ground"]
        xy = self.map.forward(g[:, :2])
        inside = (xy[:, 0] > -20) & (xy[:, 1] > -20) & (xy[:, 0] < self.shape[1] + 20) & (xy[:, 1] < self.shape[0] + 20)
        xy, h = xy[inside], self.curve(g[inside, 2] * 1000)
        r, c = np.indices(self.shape)
        at = np.c_[c.ravel() + .5, r.ravel() + .5]
        ground = LinearNDInterpolator(xy, h)(at)
        ground = np.where(np.isnan(ground), NearestNDInterpolator(xy, h)(at), ground).reshape(self.shape)
        self.surface = ground

    def lay_out(self, tick=lambda what: None):
        self.floors(); tick("floors")
        self.read_ground(); tick("ground survey")

    def build(self, out, tick=lambda what: None):
        self.raise_shell(); self.pitched(); tick("walls and roofs")
        self.stairs(); self.terrain(); tick("ground")
        self.doors(); tick("doors")
        self.route_stairs(); tick("stairs")
        self.kerbs(); tick("level changes")
        # Before the lifts exist, so that stairs alone have to reach everything.
        self.reconcile(); self.kerbs(); tick("reconciled with the walking network")
        self.lifts(); self.free_doors(); self.pair_doors(); self.close_slots(); self.fill_traps(); self.guards(); self.fill_traps(); tick("lifts and rails")
        self.tiers(); self.windows(); self.lamps(); tick("seating, windows and lamps")
        self.save(out); tick("saved")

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
            # Penthouse roofs come down to the top storey; a stair tower's keeps its height.
            y = int(round(float(self.curve(h if h < 14500 else 13400))))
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
            # The first storey is a block taller: its roof is level with the terrace beside it.
            tall = np.isin(base + H + 1, list(self.table.values())) & ~np.isin(base + H, list(self.table.values()))
            ceiling = np.where(higher < 999, higher - 1, np.maximum(base + H - 1 + tall, roofs - 1))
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
            # A line on an open deck, with no room beside it, is a parapet.
            deck = (layer.use == layer.names.index("deck")) & (layer.level > -99)
            rooms = ndimage.binary_dilation((layer.level > -99) & ~deck & ~layer.walls, np.ones((3, 3)), iterations=2)
            parapet = ndimage.binary_dilation(deck, np.ones((3, 3))) & ~rooms
            layer.parapet = parapet
            for (r, c), glass in layer.wall.items():
                lo, hi = layer.lowest[r, c], layer.highest[r, c]
                if parapet[r, c]:
                    hi = lo + 1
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
            # A deck is outdoors: open sky, unless the source's shell has a roof there.
            sky = (layer.use == layer.names.index("deck")) & (layer.level > -99) & ~layer.walls \
                & (roofs < layer.level + 2)
            for r, c in zip(*np.nonzero(here & ~covered & ~sky & ~(layer.walls & layer.parapet))):
                y = max(layer.ceiling[r, c], layer.highest[r, c] if layer.walls[r, c] else -99)
                if w.kind(r, c, y) == "air":
                    void = layer.ceiling[r, c] - layer.level[r, c] > H and layer.level[r, c] > -50
                    w.put(r, c, y, GLASS_ROOF if void else ROOF, "roof")
            covered |= here

    def pitched(self):
        """The source's sloping roofs: glass ridges, skylights, the slanted glass front.

        Each block column takes the height of the slope over its middle; stone
        in half blocks, glass in whole ones, and the ends closed down to what
        they stand on. Under glass the flat lid goes, so the light comes in."""
        w = self.world
        FINE = 4
        total = np.zeros(self.shape)
        hits, clear = np.zeros(self.shape, int), np.zeros(self.shape, int)
        tall, see = {}, {}
        for tri, glass in self.plan.get("slopes", []):
            xz = self.map.forward(tri[:, [0, 2]]) * FINE
            v = self.curve(tri[:, 1] * 1000)
            (x0, z0), (x1, z1) = np.floor(xz.min(0)).astype(int), np.ceil(xz.max(0)).astype(int)
            gx, gz = np.meshgrid(np.arange(x0, x1 + 1) + .5, np.arange(z0, z1 + 1) + .5)
            m = np.array([xz[0] - xz[2], xz[1] - xz[2]]).T
            if abs(np.linalg.det(m)) < 1e-6:
                continue
            s, t = np.linalg.solve(m, np.stack([gx.ravel() - xz[2, 0], gz.ravel() - xz[2, 1]]))
            ok = (s > -1e-6) & (t > -1e-6) & (s + t < 1 + 1e-6)
            for x, z, h in zip(gx.ravel()[ok].astype(int), gz.ravel()[ok].astype(int),
                               (s * v[0] + t * v[1] + (1 - s - t) * v[2])[ok]):
                if h > tall.get((z, x), -99):
                    tall[z, x], see[z, x] = h, glass
        for (z, x), h in tall.items():
            r, c = z // FINE, x // FINE
            if 0 <= r < self.shape[0] and 0 <= c < self.shape[1]:
                total[r, c] += h
                hits[r, c] += 1
                clear[r, c] += see[z, x]
        on = hits >= 0.4 * FINE * FINE
        glass = on & (clear * 2 >= hits)
        halves = np.where(on, np.rint(2 * total / np.maximum(hits, 1)), 0).astype(int)
        halves = np.where(glass, 2 * -(-halves // 2), halves)
        # A skylight rises at least one block off its roof.
        top = np.where(on, halves // 2, 0)
        inside = ndimage.binary_erosion(on)
        for r, c in zip(*np.nonzero(on)):
            name = GLASS_ROOF if glass[r, c] else ROOF
            y = top[r, c] - 1                        # the highest whole block
            if glass[r, c]:
                for k in range(y, w.y0, -1):         # nothing between it and the room under it
                    if w.kind(r, c, k) == "floor" and (inside[r, c] or k == y):
                        w.drop(r, c, k)
                        break
                    if k < y and w.kind(r, c, k) == "wall" and inside[r, c]:
                        w.drop(r, c, k)
                    elif k < y - 9:
                        break
            around = [top[r + a, c + b] if on[r + a, c + b] else -99 for a, b, _ in st.DIRS]
            low = min([v for v in around if v > -99], default=top[r, c])
            down = y if low >= top[r, c] else low
            if min(around) == -99:
                down = y
                while down > w.y0 and w.kind(r, c, down - 1) == "air" and y - down < 14:
                    down -= 1
                if y - down >= 14:                   # an eave in the open
                    down = min(y, low)
            for k in range(down, y + 1):
                if w.kind(r, c, k) == "air" or w.kind(r, c, k) == "floor" and k == y:
                    w.put(r, c, k, name, "roof")
            if halves[r, c] % 2 and w.kind(r, c, y + 1) == "air":
                w.put(r, c, y + 1, "minecraft:smooth_stone_slab[type=bottom,waterlogged=false]", "glass")
        self.report["pitched"] = dict(columns=int(on.sum()), glass=int(glass.sum()))

    # -- doors --------------------------------------------------------------
    def doors(self):
        tally = collections.Counter()
        self.door_cells, self.hung = [], set()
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
                    and w.kind(r, c, y + dy - 1) in ("floor", "landing", "keep"):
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
            self.hung.add((r, c, y, axis))
            # Facing east, the hinge's left is north; facing south, it is east.
            first_is_left = axis == 0
            hinge = "left" if (k == 0) == first_is_left or len(cells) == 1 else "right"
            for half, dy in (("lower", 0), ("upper", 1)):
                self.world.put(r, c, y + dy, f"minecraft:oak_door[facing={face},half={half},"
                               f"hinge={hinge},open=false,powered=false]", "door")
            if self.world.kind(r, c, y - 1) not in ("floor", "landing", "keep"):
                self.world.put(r, c, y - 1, WALL_OUT, "floor")

    # -- stairs ------------------------------------------------------------
    def floor_cells(self, cells, y, reach):
        w = self.world
        out = set()
        for r, c in cells:
            for i in range(r - reach, r + reach + 1):
                for j in range(c - reach, c + reach + 1):
                    if abs(i - r) + abs(j - c) <= reach + 1 and w.kind(i, j, y - 1) in ("floor", "landing") \
                            and w.kind(i, j, y) == "air" and w.kind(i, j, y + 1) == "air":
                        out.add((i, j, y))
        return sorted(out)

    def layer_at(self, mm):
        return next(l for l in self.layers if mm in l.levels)

    def find_flights(self):
        slabs = {}
        for s in self.plan["storeys"].values():
            for h in s["levels"]:
                slabs.setdefault(h, []).extend(p for k, _, p in s["slabs"] if k == h)
        trees = {h: sh.STRtree(v) for h, v in slabs.items()}

        def touches(h, p):
            return not p.is_empty and len(trees[h].query(p, predicate="dwithin", distance=0.3)) > 0

        self.found = st.flights(self.plan, touches)

    def wells_wanted(self):
        """Room for a stair two blocks wide: (layer, box, clear blocks across x and z) for snap.py."""
        out = []
        for a, b, part in self.found[0]:
            treads = [self.map.shape(p) for _, p, _ in part]
            box = sh.union_all(treads).bounds
            size = np.array([box[2] - box[0], box[3] - box[1]])
            if max(size) > 9:
                continue                             # a grand stair has room enough
            each = np.median([[p.bounds[2] - p.bounds[0], p.bounds[3] - p.bounds[1]] for p in treads], 0)
            across = int(each.argmax())
            rise = self.table[b] - self.table[a]
            double = size[across] > 1.6 * each[across]                    # up one way, back the other
            want = [0, 0]
            want[across] = max(4 if double else 2, int(size[across]))
            if double:
                want[1 - across] = max(3 + -(-rise // 2), int(size[1 - across]))
            for mm in (a, b):
                out.append((self.layers.index(self.layer_at(mm)), box, want))
        return out

    def stairs(self):
        found, loose = self.found[0], list(self.found[1])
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
        # The rest of the well, between and beside the treads: free to use.
        if f.cells:
            rows, cols = np.array(list(f.cells)).T
            if np.ptp(rows) < 9 and np.ptp(cols) < 9:
                for r in range(rows.min(), rows.max() + 1):
                    for c in range(cols.min(), cols.max() + 1):
                        if not layer.walls[r, c]:
                            f.cells.setdefault((r, c), float("nan"))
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
            last = max(h for h, _, _ in part)
            if last > f.high + 1000:
                # It passes its last floor and climbs on, up a tower: a second
                # flight, to a landing on its topmost treads.
                on = self.flight(f.high, f.high, [t for t in part if t[0] > f.high - 100])
                on.top = int(round(float(self.curve(last))))
                for q, v in on.cells.items():
                    if v > on.top - 0.8:
                        self.world.put(*q, on.top - 1, LANDING, "floor")
                self.flights.append(on)
                f = self.flight(a, f.high, [t for t in part if t[0] < f.high + 100])
                self.flights.append(f)
                loose.remove(item)
                continue
            f.open_head = True
            for g in list(self.flights):       # the same well, one storey up
                if g.low == f.high and any((r + i, c + j) in f.cells for r, c in g.cells
                                           for i in (-1, 0, 1) for j in (-1, 0, 1)):
                    for q in g.cells:
                        f.cells.setdefault(q, float("nan"))
            self.flights.append(f)
            loose.remove(item)

    def top(self, f):
        return self.table[f.high] if f.top is None else f.top

    def route_stairs(self):
        """Solve every flight; whoever fails goes first next time round."""
        first = {}
        best = None
        self.wells = {q for f in self.flights for q in f.cells}
        self.world.leads = np.zeros(self.world.block.shape, bool)
        start = self.world.block.copy(), self.world.use.copy(), self.world.hold.copy()
        for attempt in range(9):
            self.world.block, self.world.use, self.world.hold = (v.copy() for v in start)
            # Tight wells first: a grand stair can give way, a shaft cannot.
            order = sorted(self.flights, key=lambda f: (-first.get(f.id, 0), len(f.cells)))
            for f in order:
                f.option, f.path, f.second, f.steps = None, [], [], {}
                self.world.look_round(f.cells)
                if st.solve(self.world, f, self.table[f.low], self.top(f), self.floor_cells):
                    self.lay(f)
            stranded = set()
            for f in order:
                if f.path:
                    self.world.look_round(f.cells)
                    if any(self.world.dead_end(q) for q in (f.path[0], f.path[-1])):
                        stranded.add(f.id)
            rank = [f.id for f in order if f.width == 1 or f.id in stranded]
            score = 10 * len(stranded) + sum({None: 100, "ladder": 20, "carved": 9, "wide, cut in": 1, "wide, moved": 0, "wide": 0}.get(f.option, 6) for f in order)
            if best is None or score < best[0]:
                since = 0
                best = score, [(f, f.option, f.path, f.steps, f.second, f.width, f.middle) for f in order], \
                    (self.world.block, self.world.use, self.world.hold)
            else:
                since += 1
            if not rank or since == 4:
                break
            for k in rank:
                first[k] = first.get(k, 0) + 1
        for f, *v in best[1]:
            f.option, f.path, f.steps, f.second, f.width, f.middle = v
        self.world.block, self.world.use, self.world.hold = best[2]
        self.report["stair_rounds"] = attempt + 1
        self.report["stair_score"] = best[0]

    def name_flights(self):
        """Name each flight by the nearest stair number the source uses."""
        raw = self.plan["graph"]["raw"]
        marks = [(row[1] or row[2], row[5] / 1000, row[6] / 1000) for row in raw["targets"].get("stairs", [])
                 if raw["storeys"][row[4]] in self.plan["bases"]]
        seen = collections.Counter()
        for f in self.flights:
            c = sh.union_all([p for _, p in f.treads]).centroid
            best = min(marks, key=lambda q: np.hypot(q[1] - c.x, q[2] - c.y), default=None)
            name = best[0] if best and np.hypot(best[1] - c.x, best[2] - c.y) < 9 else f"at {c.x:.0f},{c.y:.0f}"
            seen[name, f.low] += 1
            n = seen[name, f.low]
            f.id = f"{name} {f.low / 1000:g}>{'tower' if f.top else f'{f.high / 1000:g}'}" + (f" ({n})" if n > 1 else "")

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
                w.use[q[2] - 1 - w.y0, q[0], q[1]] = w.KINDS.index("landing")
            return
        if f.width == 1:
            st.widen(w, f)
        path = [tuple(p) for p in f.path]
        rises = {tuple(a) for p in (f.path, f.second) for a, b in zip(p, p[1:]) if b[2] > a[2]}
        path += [tuple(p) for p in f.second]
        for q in f.steps:
            tall = q in rises or q not in path
            for k in range(3 if tall else 2):
                w.drop(q[0], q[1], q[2] + k)
        for (r, c, y), face in f.steps.items():
            if face:
                w.put(r, c, y - 1, STEP.format(face), "keep")
            elif w.kind(r, c, y - 1) == "floor":
                w.use[y - 1 - w.y0, r, c] = w.KINDS.index("landing")
            elif w.kind(r, c, y - 1) not in ("keep", "landing"):
                w.put(r, c, y - 1, LANDING, "landing")
        for q in (f.path[0], f.path[-1]):
            self.keep_way_out(tuple(q))
        for q in f.steps:
            for k in range(3 if q in rises else 2):
                w.hold[q[2] + k - w.y0, q[0], q[1]] = True

    def free_doors(self):
        """No door may open onto a wall or a drop. One that does slides along its own wall to
        where both sides are open, or the wall behind it is opened, or it goes."""
        w = self.world
        solid = ("wall", "floor", "landing")
        tally = collections.Counter()

        def shut(q, y):
            return w.kind(*q, y) in solid or w.kind(*q, y + 1) in solid or \
                "_stairs" in w.names[w.block[y + 1 - w.y0][q]] or \
                all(w.kind(*q, y + k) == "air" for k in (0, -1, -2))

        def stand(q, y):
            return w.kind(*q, y - 1) in ("floor", "landing") and w.clear(*q, y) and w.clear(*q, y + 1)

        def wall(q, y):
            return all(w.kind(*q, y + k) == "wall" and not w.held(*q, y + k) for k in (0, 1))
        for i, (number, mm, kind, (cells, y)) in enumerate(self.door_cells):
            if not all(w.door(*q, y) for q in cells):
                continue
            axis = 0 if "facing=east" in w.names[w.block[y - w.y0][cells[0]]] else 1
            along, ahead = ((1, 0), (0, 1)) if axis == 0 else ((0, 1), (1, 0))

            def go(q, way, n):
                return q[0] + way[0] * n, q[1] + way[1] * n
            if any(not shut(go(q, ahead, 1), y) and not shut(go(q, ahead, -1), y) for q in cells):
                continue
            side = next((s for s in (1, -1) if any(stand(go(q, ahead, s), y) for q in cells)), None)
            fill = next((w.names[w.block[y - w.y0][q]] for n in range(1, 6) for q in (go(cells[0], along, -n), go(cells[-1], along, n))
                         if w.kind(*q, y) == "wall"), WALL_IN)

            def slide(reach):
                for n in range(1, reach + 1):
                    for d in (n, -n):
                        new = [go(q, along, d) for q in cells]
                        way = [go(cells[0], along, k) for k in range(min(d, 0), max(d, 0) + len(cells))]
                        if all(q in cells or wall(q, y) for q in new) and all(stand(go(q, ahead, side), y) for q in way) \
                                and all(stand(go(q, ahead, -side), y) for q in new):
                            return new
                return None

            def dig():
                for q in cells:
                    for n in (1, 2, 3):
                        if not wall(go(q, ahead, -side * n), y) or w.kind(*go(q, ahead, -side * n), y - 1) == "keep":
                            break
                        # Straight on, or beside a neighbouring leaf that is open there.
                        if stand(go(q, ahead, -side * (n + 1)), y) or n == 1 and any(
                                w.door(*go(q, along, d), y) and stand(go(go(q, ahead, -side), along, d), y) for d in (1, -1)):
                            return [go(q, ahead, -side * k) for k in range(1, n + 1)]
                return None
            new = slide(2) if side else None
            holes = dig() if side and not new else None
            new = new or (slide(3) if side and not holes else None)
            if holes:
                for q in holes:
                    for k in (0, 1):
                        w.drop(*q, y + k)
                    if w.kind(*q, y - 1) not in ("floor", "landing"):
                        w.put(*q, y - 1, LANDING, "floor")
                tally["wall opened"] += 1
                continue
            for q in cells:
                self.hung -= {(*q, y, 0), (*q, y, 1)}
                for k in (0, 1):
                    w.put(*q, y + k, fill, "wall")
            if new:
                self.hang(new, y, axis)
            self.door_cells[i] = (number, mm, kind, (new or [], y))
            tally["slid" if new else "walled up"] += 1
        self.door_cells = [d for d in self.door_cells if d[3][0]]
        self.report["blind_doors"] = dict(tally)

    def pair_doors(self):
        """Doors that ended up side by side open like a pair."""
        w = self.world
        lower = {(r, c, y): axis for r, c, y, axis in self.hung}
        for (r, c, y), axis in sorted(lower.items()):
            step = (1, 0) if axis == 0 else (0, 1)
            if lower.get((r - step[0], c - step[1], y)) == axis:
                continue
            run = [(r, c)]
            while lower.get((run[-1][0] + step[0], run[-1][1] + step[1], y)) == axis:
                run.append((run[-1][0] + step[0], run[-1][1] + step[1]))
            for i in range(0, len(run), 2):
                self.hang(run[i:i + 2], y, axis)

    def guards(self):
        """A rail along every edge a person could walk off: decks, bridges, wells, voids and
        the open sides of stairs. It stands on the last block of the floor where two
        clear blocks are left to walk on; else on a block of its own, over the drop."""
        w = self.world
        rails, sides, tally = {}, set(), collections.Counter()
        around = [(a, b) for a in (-1, 0, 1) for b in (-1, 0, 1) if a or b]

        def drop(q, y):
            """Two blocks down or more; or one, to a ledge that leads nowhere."""
            return all(w.kind(*q, y + k) == "air" for k in (1, 0, -1)) and (
                w.kind(*q, y - 2) == "air" or not was[y - 1 - w.y0, q[0], q[1]])

        def stand(q, y):                             # the top of a wall is as good as a floor
            return w.kind(*q, y - 1) in ("floor", "landing", "wall") and w.kind(*q, y) == "air" and w.kind(*q, y + 1) == "air"

        def walk(q, y):
            return (*q, y) not in rails and (stand(q, y) or w.door(*q, y) or w.held(*q, y) and w.kind(*q, y) == "air"
                                             and w.kind(*q, y - 1) != "air")

        def mount(q, y, floor):
            """Out over the drop, if nothing passes under it."""
            if any(w.door(q[0] + a, q[1] + b, y) for a, b, _ in st.DIRS):
                return False
            if any(w.held(*q, y + k) for k in (-1, 0)) or w.kind(*q, y) != "air" or w.kind(*q, y + 1) not in ("air", "wall"):
                return False
            if floor and w.kind(*q, y - 2) == "air" and w.kind(*q, y - 3) != "air":
                floor = None                         # somebody walks right under it
            if floor and (w.kind(*q, y - 1) != "air" or any(w.held(*q, y - k) for k in (2, 3, 4))):
                return False
            if floor:
                w.put(*q, y - 1, floor, "keep")
            rails[(*q, y)] = 1
            w.put(*q, y, "minecraft:iron_bars", "keep")
            return True
        was = audit.flood(*w.codes()).transpose(1, 2, 0)[:w.block.shape[0]]
        was = was == np.bincount(was[was >= 0]).argmax()
        # Everywhere people get to, but for the grass: that may end as it likes.
        lawn = [i for i, n in enumerate(w.names) if "grass_block" in n]
        base = np.isin(w.use, [w.KINDS.index(k) for k in ("floor", "landing", "wall", "roof", "glass")]) & ~np.isin(w.block, lawn)
        cells = {(int(r), int(c), int(i) + 1 + w.y0) for i, r, c in np.argwhere(base[:-1] & was[1:])}
        # The open sides of a stair first: they decide where the rails above and below meet it.
        for f in self.flights:
            for (r, c, y), face in f.steps.items():
                if face is None or face.startswith("ladder"):
                    continue
                d = next(i for i, v in enumerate(st.DIRS) if v[2] == face)
                for i in (d + 1, d + 3):
                    n = r + st.DIRS[i % 4][0], c + st.DIRS[i % 4][1]
                    if all(w.kind(*n, y + k) == "air" for k in (0, -1, -2)) and not w.held(*n, y) and not w.held(*n, y - 1):
                        for k in (-1, 0) if w.kind(*n, y - 3) == "air" else (0,):
                            rails[(*n, y + k)] = 1
                            w.put(*n, y + k, "minecraft:iron_bars", "keep")
                        tally["beside stairs"] += 1
        edge = []
        for q in sorted(cells):
            *p, y = q
            if stand(p, y) and any(drop((p[0] + a, p[1] + b), y) for a, b in around):
                edge.append((tuple(p), y))
        # Straight edges first. A corner that only touches the drop comes after them.
        edge.sort(key=lambda e: not any(drop((e[0][0] + a, e[0][1] + b), e[1]) for a, b, _ in st.DIRS))
        for p, y in edge:
            near = [(p[0] + a, p[1] + b) for a, b, _ in st.DIRS]
            over = [i for i, n in enumerate(near) if drop(n, y)]
            if not over and not any(drop((p[0] + a, p[1] + b), y) for a, b in around):
                continue                             # railed off already, from the next cell
            if not over and sum((*n, y) in rails for n in near) < 2:
                continue
            door = any(w.door(*n, y) for n in near)
            step = any("_stairs" in w.names[w.block[y - 1 - w.y0][n]] or "_stairs" in w.names[w.block[y - w.y0][n]]
                       for n in near if 0 <= n[0] < self.shape[0] and 0 <= n[1] < self.shape[1])
            back = [((p[0] - st.DIRS[i][0], p[1] - st.DIRS[i][1]), (p[0] - 2 * st.DIRS[i][0], p[1] - 2 * st.DIRS[i][1]))
                    for i in over]
            roomy = all(walk(m, y) and walk(n, y) for m, n in back)
            if roomy and not door and not step and not w.held(*p, y) and not self.blocks_way(*p, y):
                rails[(*p, y)] = 1
                w.put(*p, y, "minecraft:iron_bars", "keep")
                tally["on the floor"] += 1
                continue
            slab = w.names[w.block[y - 1 - w.y0][p]]
            slab = LANDING if "_stairs" in slab or slab == "" else slab
            for i in over:
                if mount(near[i], y, slab):
                    tally["over the drop"] += 1
                elif all(walk(m, y) for m, _ in back) and not door and not step and not w.held(*p, y) \
                        and not self.blocks_way(*p, y) and (*p, y) not in rails:
                    rails[(*p, y)] = 1
                    w.put(*p, y, "minecraft:iron_bars", "keep")
                    tally["narrow"] += 1
                else:
                    tally["left open"] += 1
                    self.open_edges = getattr(self, "open_edges", []) + [(*p, y)]
        # Round an outside corner two rails touch only at their tips, and a person fits
        # between: a post in the corner itself.
        for r, c, y in list(rails):
            for a, b in ((-1, -1), (-1, 1), (1, -1), (1, 1)):
                if (r + a, c + b, y) not in rails or (r + a, c, y) in rails or (r, c + b, y) in rails:
                    continue
                for q in ((r + a, c), (r, c + b)):
                    if drop(q, y) and mount(q, y, None):
                        tally["corner posts"] += 1
                        break
        # No rail may part what was joined: take away those that did.
        for _ in range(6):
            now = audit.flood(*w.codes()).transpose(1, 2, 0)[:w.block.shape[0]]
            main = np.bincount(now[(was >= 0) & (now >= 0)]).argmax()
            lost = was & (now >= 0) & (now != main)
            if not lost.any():
                break
            apart = {int(v) for v in np.unique(now[lost])}
            gone = []
            for r, c, y in rails:
                box = now[y - 2 - w.y0:y + 3 - w.y0, r - 1:r + 2, c - 1:c + 2]
                if (box == main).any() and apart & set(np.unique(box).tolist()):
                    gone.append((r, c, y))
            for q in gone:
                w.drop(*q)
                del rails[q]
                tally["taken away again"] += 1
            if not gone:
                tally["still apart"] = int(lost.sum())
                break
        # A post that joins nothing guards nothing, and stands in the way.
        for r, c, y in list(rails):
            if not any((r + a, c + b, y + k) in rails or k == 0 and w.kind(r + a, c + b, y) == "wall"
                       for a, b, _ in st.DIRS for k in (-1, 0, 1)):
                w.drop(r, c, y)
                del rails[r, c, y]
                tally["lone posts"] += 1
        for r, c, y in rails:
            joins = [(n, (r + a, c + b, y) in rails or w.kind(r + a, c + b, y) == "wall") for a, b, n in st.DIRS]
            w.put(r, c, y, "minecraft:iron_bars[" + ",".join(f"{n}={str(v).lower()}" for n, v in sorted(joins))
                  + ",waterlogged=false]", "keep")
        self.report["rails"] = dict(tally)

    def close_slots(self):
        """A slot one block wide between a stair's landing and the wall: floored over,
        when a person still fits under it."""
        w, n = self.world, 0
        for f in self.flights:
            for (r, c, y), face in list(f.steps.items()):
                for a, b, _ in st.DIRS:
                    q, far = (r + a, c + b), (r + 2 * a, c + 2 * b)
                    if face is None and w.kind(r, c, y - 1) != "air" and w.kind(*far, y) == w.kind(*far, y - 1) == "wall" \
                            and all(w.kind(*q, y - k) == "air" for k in (1, 2, 3)) \
                            and w.kind(*q, y) == w.kind(*q, y + 1) == "air" and not w.held(*q, y - 1):
                        w.put(*q, y - 1, LANDING, "landing")
                        n += 1
        self.report["slots_closed"] = n

    def fill_traps(self):
        """Holes beside a flight that a person can step into and not walk out of.
        Filled, block by block, until they are level with where one falls from.
        Only near stairs: other low places may be ground that the site joins on to."""
        w = self.world
        n = 0
        steps = np.isin(w.block, [i for i, name in enumerate(w.names) if "_stairs[" in name])
        near = ndimage.binary_dilation(steps, np.ones((9, 5, 5)))
        while True:
            K, F = w.codes()
            holes = [h for h in audit.traps(K, audit.flood(K, F)) if near[h[1], h[2], h[0]]]
            done = 0
            for c, i, r, _ in holes:
                y = i + w.y0
                if w.kind(r, c, y) == "air" and not w.held(r, c, y) and \
                        not any(w.door(r + a, c + b, y) for a, b, _ in st.DIRS):
                    under = w.names[w.block[i - 1, r, c]]
                    w.put(r, c, y, under if "grass_block" in under else LANDING, "landing")
                    done += 1
            n += done
            if not done:
                break
        self.report["traps_filled"] = self.report.get("traps_filled", 0) + n
        # Where a stair needs the air, or a door opens on to it: a ladder out.
        for c, i, r, _ in holes:
            y, high = i + w.y0, 0
            while w.kind(r, c, y + high) == "air" and high < 9:
                if any(w.kind(r + a, c + b, y + high - 1) in ("floor", "landing", "keep") and w.kind(r + a, c + b, y + high) == "air"
                       and high for a, b, _ in st.DIRS):
                    break
                high += 1
            for dr, dc, face in st.DIRS:
                if high and all(w.kind(r - dr, c - dc, y + k) in ("wall", "floor", "landing") for k in range(high)):
                    for k in range(high):
                        w.block[i + k, r, c] = w.id(f"minecraft:ladder[facing={face},waterlogged=false]")
                        w.use[i + k, r, c] = w.KINDS.index("keep")
                    self.report["ladders_out"] = self.report.get("ladders_out", 0) + 1
                    break
        self.report["traps_left"] = len(holes)

    def kerbs(self):
        """A stair block wherever two floors meet one block apart, so that no
        ramp or half-level of the real building turns into a jump."""
        w = self.world
        n = 0
        def low(q, y):
            return w.kind(*q, y - 1) in ("floor", "landing") and all(w.kind(*q, y + k) == "air" for k in range(3))

        def high(q, y):
            return w.kind(*q, y - 1) in ("floor", "landing") and all(w.kind(*q, y + k) in ("air", "door") for k in (0, 1)) \
                and (w.kind(*q, y) == "door" or w.kind(*q, y + 1) == "air")
        cells = set()
        for l in self.layers:
            for r, c in zip(*np.nonzero(l.level > -99)):
                cells.add((int(r), int(c), int(l.level[r, c])))
        for number, mm, kind, (doors, y) in self.door_cells:       # and out of doors, at a sill
            for r, c in doors:
                cells |= {(r + dr, c + dc, y - 1) for dr, dc, _ in st.DIRS}
        for r, c, y in sorted(cells):
            if not low((r, c), y) or any(w.held(r, c, y + k) for k in range(3)):
                continue
            best = None
            for dr, dc, name in st.DIRS:
                if high((r + dr, c + dc), y + 1):
                    score = 2 * low((r - dr, c - dc), y) + (w.kind(r + dr, c + dc, y + 1) == "door")
                    if best is None or score > best[0]:
                        best = score, name
            if best and best[0] >= 1:
                w.put(r, c, y, STEP.format(best[1]), "keep")
                n += 1
        self.report["kerb_steps"] = self.report.get("kerb_steps", 0) + n

    def blocks_way(self, r, c, y, also=None, reach=6):
        """Would filling this cell part the walkable cells around it?"""
        w = self.world

        def open_(q):
            return q != also and w.kind(*q, y) in ("air", "door") and w.kind(*q, y + 1) in ("air", "door") \
                and w.kind(*q, y - 1) in ("floor", "landing", "keep")
        side = [(r + a, c + b) for a, b, _ in st.DIRS if open_((r + a, c + b))]
        if len(side) < 2:
            return False
        seen, queue = {side[0]}, [side[0]]
        while queue:
            at = queue.pop()
            for a, b, _ in st.DIRS:
                n = at[0] + a, at[1] + b
                if n not in seen and n != (r, c) and max(abs(n[0] - r), abs(n[1] - c)) <= reach and open_(n):
                    seen.add(n)
                    queue.append(n)
        return not all(q in seen for q in side)

    def lifts(self):
        """Each lift shaft becomes a ladder shaft with a way off at every stop."""
        w = self.world
        self.lift_paths = []
        self.report["lifts_failed"] = []
        for name, stops in self.plan["lifts"].items():
            at = []
            for s in stops:
                mm = min((h for h in self.plan["storeys"][s["storey"]]["levels"]), key=lambda h: abs(h - s["y"] * 1000))
                p = self.layer_at(mm).settle(self.map.forward([s["at"]]))[0]
                at.append((self.table[mm], p))
            at.sort(key=lambda t: t[0])
            y0, y1 = at[0][0], at[-1][0]
            cx, cz = np.median([p for _, p in at], axis=0)
            best = None
            for r in range(int(cz) - 4, int(cz) + 5):
                for c in range(int(cx) - 4, int(cx) + 5):
                    if any(w.kind(r, c, y) in ("keep", "landing") or w.held(r, c, y) for y in range(y0 - 1, y1 + 2)):
                        continue
                    offs = []
                    for y, _ in at:
                        offs.append([q for q in ((r + a, c + b) for a, b, _ in st.DIRS)
                                     if w.kind(*q, y - 1) in ("floor", "landing") and w.clear(*q, y) and w.clear(*q, y + 1)])
                    if not all(offs):
                        continue
                    for dr, dc, face in st.DIRS:
                        back = [(r - dr, c - dc, y) for y in range(y0, y1)]
                        if any(w.kind(*q) in ("keep", "landing", None) or w.held(*q) for q in back):
                            continue
                        ways = [[q for q in o if q != (r - dr, c - dc)] for o in offs]
                        if not all(ways):
                            continue
                        built = sum(w.kind(*q) != "wall" for q in back)
                        cut = sum(w.kind(r, c, y) == "wall" for y in range(y0, y1 + 2))
                        if best is not None and built + 2 * cut >= best[0]:
                            continue
                        blocked = sum(self.blocks_way(r, c, y, (r - dr, c - dc)) or
                                      w.kind(r - dr, c - dc, y) == "air" and self.blocks_way(r - dr, c - dc, y, (r, c))
                                      for y, _ in at)
                        cost = built + 2 * cut + 100 * blocked + np.hypot(r + .5 - cz, c + .5 - cx)
                        if best is None or cost < best[0]:
                            best = cost, (r, c), face, back, ways
            if best is None:
                self.report["lifts_failed"].append(name)
                continue
            _, (r, c), face, back, ways = best
            for q in back:
                if w.kind(*q) != "wall":
                    w.put(*q, WALL_IN, "wall")
            for y in range(y0, y1 + 2):
                w.drop(r, c, y)
                if y < y1:
                    w.put(r, c, y, f"minecraft:ladder[facing={face},waterlogged=false]", "keep")
                else:
                    w.hold[y - w.y0, r, c] = True
            for (y, _), out in zip(at, ways):
                w.use[y - 1 - w.y0, out[0][0], out[0][1]] = w.KINDS.index("landing")
            for (ya, _), (yb, _), a, b in zip(at, at[1:], ways, ways[1:]):
                self.lift_paths.append((f"{name} {ya}>{yb}", [(*a[0], ya)] + [(r, c, y) for y in range(ya, yb + 1)]
                                        + [(*b[0], yb)]))

    def reconcile(self):
        """Open the wall wherever the source walks through it and we cannot.

        Two kinds of witness: a link of the source's walking network with its
        ends in different pieces of this world, and a stair whose landing is
        shut in. Each is joined to the main piece by the cheapest way there:
        across floor, through at most two blocks of wall, bridging a gap.
        """
        import heapq
        w, H = self.world, self.H
        label = audit.flood(*w.codes()).transpose(1, 2, 0)[:w.block.shape[0]]
        g = self.places(lambda p: list(p))
        at = [tuple(p) if p else None for p in g["nodes"]]
        votes = collections.Counter(int(label[p[2] - w.y0, p[0], p[1]]) for p in at if p)
        votes.pop(-1, None)
        main = votes.most_common(1)[0][0]
        joined = {main}
        tally = collections.Counter()

        def piece(p):
            r, c, y = p
            return int(label[y - w.y0, r, c]) if 0 <= r < label.shape[1] and 0 <= c < label.shape[2] else -1

        def near(p):
            r, c, y = p
            here = [(abs(i) + abs(j), (r + i, c + j, y)) for i in (-1, 0, 1) for j in (-1, 0, 1)
                    if piece((r + i, c + j, y)) >= 0]
            if any(piece(q) in joined for _, q in here):
                return None
            return min(here)[1] if here else None

        def join(p, limit, deep):
            r, c, y = p[:3]
            heap, came = [(0.0, r, c, 0, None)], {}
            while heap:
                cost, r, c, thick, prev = heapq.heappop(heap)
                if (r, c) in came or cost > limit:
                    continue
                came[r, c] = prev
                if piece((r, c, y)) in joined:
                    way, q = [], (r, c)
                    while q is not None:
                        way.append(q)
                        q = came[q]
                    return way[::-1]
                for dr, dc, _ in st.DIRS:
                    q = r + dr, c + dc
                    # Straight through a wall, never along inside it.
                    if thick and prev and (r - prev[0], c - prev[1]) != (dr, dc):
                        continue
                    body = [w.kind(*q, y + k) for k in (0, 1)]
                    foot = w.kind(*q, y - 1)
                    if any(w.held(*q, y + k) for k in (-1,)):
                        continue
                    if piece((*q, y)) >= 0:
                        step, t = 1.0, 0
                    elif body == ["wall", "wall"] and foot != "keep" and thick < deep:
                        step, t = 14.0, thick + 1
                    elif body == ["air", "air"] and foot == "air":
                        step, t = 5.0, 0
                    else:
                        continue
                    heapq.heappush(heap, (cost + step, *q, t, (r, c)))
            return None

        def cut(p, limit, why, deep=2):
            # A junction may be drawn in a wall; a room's floor is where it is.
            seat = p if why == "shut room" else near(p)
            if seat is None:
                return
            way = join(seat, limit, deep)
            if way is None:
                tally["no way: " + why] += 1
                return
            y = p[2]
            for i, (r, c) in enumerate(way):
                if w.kind(r, c, y) == "wall":
                    axis = 0 if way[i][0] == way[i - 1][0] else 1
                    single = w.kind(*way[i - 1], y) != "wall" and (i + 1 == len(way) or w.kind(*way[i + 1], y) != "wall")
                    if single:
                        self.hang([(r, c)], y, axis)
                        self.door_cells.append((0, 0, "added", ([(r, c)], y)))
                    else:
                        for k in (0, 1):
                            w.drop(r, c, y + k)
                        if w.kind(r, c, y - 1) not in ("floor", "landing"):
                            w.put(r, c, y - 1, LANDING, "floor")
                    tally["opened: " + why] += 1
                elif w.kind(r, c, y - 1) == "air":
                    w.put(r, c, y - 1, LANDING, "landing")
                    tally["bridged: " + why] += 1
            joined.update(piece((*q, y)) for q in way if piece((*q, y)) >= 0)
        for _ in range(3):
            for f in self.flights:
                if f.path:
                    for end in (f.path[0], f.path[-1]):
                        cut(tuple(end), 75, "stair landing")
            for a, b, kind, length in g["edges"]:
                if kind in (0, 1) and at[a] and at[b]:
                    for p in (at[a], at[b]):
                        cut(p, 40, "walking network")
        for limit, deep in ((60, 2), (120, 5)):
            for room in g["inside"]:
                cells = [tuple(q) for q in room["cells"] if piece(tuple(q)) >= 0]
                if cells and not any(piece(q) in joined for q in cells):
                    # From the room's biggest piece of floor, near its middle.
                    most = collections.Counter(piece(q) for q in cells).most_common(1)[0][0]
                    cells = np.array([q for q in cells if piece(q) == most])
                    mid = np.abs(cells - cells.mean(0)).sum(1).argmin()
                    cut(tuple(int(v) for v in cells[mid]), limit, "shut room", deep)
        self.report["reconciled"] = dict(tally)

    def keep_way_out(self, q):
        """Hold the floor that leads from a landing out of the stairwell, so
        the next flight cannot cut the landing off as an island."""
        w = self.world
        r, c, y = q
        came, queue = {(r, c): None}, collections.deque([(r, c)])
        while queue:
            at = queue.popleft()
            if at not in self.wells and abs(at[0] - r) + abs(at[1] - c) >= 1:
                while at is not None:
                    if w.kind(*at, y - 1) == "floor":
                        w.use[y - 1 - w.y0, at[0], at[1]] = w.KINDS.index("landing")
                    at = came[at]
                return
            for dr, dc, _ in st.DIRS:
                n = at[0] + dr, at[1] + dc
                if n not in came and w.kind(*n, y - 1) in ("floor", "landing") and \
                        w.kind(*n, y) in ("air", "door") and w.kind(*n, y + 1) in ("air", "door"):
                    came[n] = at
                    queue.append(n)

    # -- outdoors ----------------------------------------------------------
    def terrain(self, margin=16):
        """Ground from the LiDAR, eased to meet every outside stair and door."""
        ground = self.surface.copy()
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
                if l.key[0] in ("1", "2"):
                    x, z = l.settle(np.array([[geom.centroid.x, geom.centroid.y]]))[0]
                    y = self.table[mm]
                    r0, c0 = int(z), int(x)
                    # Drawn as an outside door, or on the edge of what is built.
                    if kind != "exterior" and built[max(r0 - 2, 0):r0 + 3, max(c0 - 2, 0):c0 + 3].all():
                        continue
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
                if self.blocks_way(r, c, base) or any(
                        w.door(r + a, c + b, base) for a, b, _ in st.DIRS):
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

    def places(self, feet):
        """The source's own walking network, in block coordinates: the answer
        sheet that audit.py marks this build against."""
        g = self.plan["graph"]
        n, names = g["nodes"], g["storeys"]
        base = self.plan["bases"]
        known = np.array(sorted(self.table))
        xy = self.map.forward(np.c_[n["x"], n["z"]] / 1000.0)
        nodes = []
        for i in range(len(xy)):
            s = names[n["storey"][i]]
            if s not in base:
                nodes.append(None)
                continue
            mm = int(known[np.abs(known - (base[s] + n["height"][i] - 100)).argmin()])
            q = self.layer_at(mm).settle(xy[i:i + 1])[0]
            nodes.append(feet((int(np.floor(q[1])), int(np.floor(q[0])), self.table[mm])))
        start = np.cumsum(g["edges"]["from"])
        edges = [[int(a), int(a + d), int(k), int(l)] for a, d, k, l in
                 zip(start, g["edges"]["to"], g["edges"]["kind"], g["edges"]["length"])]
        rooms = [dict(number=r[1], name=r[2], building=r[3], storey=names[r[4]], entries=r[7])
                 for r in g["raw"]["rooms"] + g["raw"]["others"] if names[r[4]] in base]
        inside = []
        for s in self.plan["storeys"].values():
            for number, (mm, shape) in s["rooms"].items():
                layer = self.layer_at(min(self.table, key=lambda h: abs(h - mm)))
                y = self.table[min(self.table, key=lambda h: abs(h - mm))]
                hit = cover([moved(layer, self.map.shape(shape))], self.shape) & ~layer.walls
                cells = np.argwhere(hit)
                inside.append(dict(number=str(number), storey=s["storey"],
                                   cells=[feet((int(r), int(c), y)) for r, c in cells]))
        return dict(nodes=nodes, edges=edges, rooms=rooms, inside=inside,
                    doors=[[feet((*q, y)) for q in cells] for *_, (cells, y) in self.door_cells])

    def save(self, out):
        w = self.world
        ys, rs, cs = np.nonzero(w.block)
        # Room around the campus for things built just outside it.
        base = np.array([cs.min() - ROOM, ys.min(), rs.min() - ROOM])
        self.origin = base
        names = np.array(w.names, object)[w.block[ys, rs, cs]]
        out.mkdir(parents=True, exist_ok=True)
        with open(out / "blocks.csv", "w", newline="") as fh:
            fh.write("x,y,z,block\n")
            quoted = {n: f'"{n}"' if "," in n else n for n in w.names}
            fh.writelines(f"{x},{y},{z},{quoted[n]}\n" for x, y, z, n in
                          zip(cs - base[0], ys - base[1], rs - base[2], names))
        # The map alone. edits.py puts what people added on top of it.
        shutil.copyfile(out / "blocks.csv", out / "base.csv")

        def feet(p):
            return [int(p[1] - base[0]), int(p[2] - w.y0 - base[1]), int(p[0] - base[2])]
        rows = [dict(id=f.id, option=f.option, low_mm=f.low, high_mm=f.high,
                     rise=self.top(f) - self.table[f.low], source_treads=len(f.treads),
                     blocks=len(f.steps), width=f.width, path=[feet(p) for p in f.path],
                     second=[feet(p) for p in f.second],
                     middle=[[float(c / 2 - base[0]), int(y - w.y0 - base[1]), float(r / 2 - base[2])] for r, c, y in f.middle]) for f in self.flights]
        rows += [dict(id=k, option="lift", path=[feet(q) for q in p]) for k, p in self.lift_paths]
        places = self.places(feet)
        places["origin"] = [int(v) for v in base]
        places["levels"] = {str(h): int(y - w.y0 - base[1]) for h, y in self.table.items()}
        (out / "places.json").write_text(json.dumps(places))
        (out / "stairs.json").write_text(json.dumps(dict(stairs=[r for r in rows if r["option"]],
                                                         unsolved=[r for r in rows if not r["option"]]), indent=0))
        label = {-2200: "B", -1000: "1-low", 0: "1", 1000: "1-high", 3000: "2-gallery", 4400: "2", 7400: "3",
                 9100: "3-06", 10400: "4", 13400: "5"}
        self.report["feet"] = {label.get(h, str(h)): int(y - w.y0 - base[1]) for h, y in sorted(self.table.items())}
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
    ap.add_argument("--layout", type=Path, help="folder that remembers the layout: start from it, then update it")
    ap.add_argument("--reuse", action="store_true", help="start from the laid-out plan of the last run")
    a = ap.parse_args()
    t = time.time()

    def tick(what):
        print(f"{time.time() - t:6.1f}s  {what}", flush=True)
    cache = a.out / "laid.pkl"
    if a.reuse and cache.exists():
        b = pickle.loads(cache.read_bytes())
    else:
        before = layout.Layout.load(a.layout) if a.layout else None
        b = Builder(pickle.loads(a.plan.read_bytes()), a.scale, a.storey, before)
        if a.layout:
            layout.Layout.of(b.map, b.layers).save(a.layout)
        tick("straightened and snapped")
        b.lay_out(tick)
        a.out.mkdir(parents=True, exist_ok=True)
        cache.write_bytes(pickle.dumps(b))
    b.build(a.out, tick)
    print(json.dumps({k: v for k, v in b.report.items()}, indent=1, default=int))
    for f in b.flights:
        if f.option not in ("faithful",):
            print(f"  {f.id:28} {f.option or 'UNSOLVED':10} cells {len(f.cells)}")


if __name__ == "__main__":
    main()
