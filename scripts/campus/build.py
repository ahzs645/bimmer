#!/usr/bin/env python3
"""Stage 5: corrected plan -> blocks.

    build.py out/campus/plan.pkl out/campus [--scale 1.0] [--storey 4]

Writes blocks.csv (the format every other tool here reads), stairs.json for
walker/walk_stairs.mjs, and report.json.
"""
from __future__ import annotations

import argparse
import collections
import heapq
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
import fronts  # noqa: E402
import garden  # noqa: E402
import correct  # noqa: E402
import layout  # noqa: E402
import snap  # noqa: E402
import square  # noqa: E402
import stairs as st  # noqa: E402

# What a floor is made of. The colours PGMaps gives rooms are for its map, and for ours (picture.py).
CARPET, HARD = "light_gray_wool", "smooth_stone"
FLOORS = {"deck": HARD, "walkway": "polished_andesite", "floor": HARD, "staff": CARPET, "teaching": CARPET,
          "lab": HARD, "study": CARPET, "meeting": CARPET, "office": CARPET, "retail": HARD, "dining": HARD,
          "suite": CARPET, "other": HARD, "washroom": HARD}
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
        self.aim = {}                  # height -> where the drawn flight comes in or out there
        self.outer = set()             # outside walls: no stair is cut into them
        self.tight = False             # leave room beside a stair for the way to the next one
        self.clean = False             # shy of landings that would hang over the next flight
        self.flats = set()             # the landings of the stairs built so far in this well
        self.yard = None               # out of doors, for a stair that is not
        self.hall = set()              # hallway floor: a stair keeps to its own well
        self.meet = {}                 # height -> where the next flight of the same well is at hand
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
        far = 0.0 if y not in self.meet or tuple(q[:3]) in self.meet[y] else 24.0
        far += self.astray(q)
        return far + (0.0 if self.leads is None or self.leads[y - self.y0, r, c] else 20.0)

    def astray(self, q):
        """How far from the side of the well where the drawn flight starts or ends."""
        r, c, y = q[:3]
        if y not in self.aim or y in self.meet:      # where the next flight is counts for more
            return 0.0
        (ar, ac), slack = self.aim[y]
        return 1.5 * max(np.hypot(r - ar, c - ac) - slack, 0)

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


def open_decks(plan):
    """The shell's decks without what lies indoors and has no floor there: the air of a hall two storeys high."""
    high = sh.union_all([sh.make_valid(p) for h, p in plan.get("roofs", []) if h > 5000])
    # A raised roof over a street indoors: a clerestory.
    street = sh.union_all([sh.make_valid(q) for k in "1" for a, use, q in plan["storeys"].get(k, {"slabs": ()})["slabs"]
                           if use == "walkway"])
    raised = sh.union_all([sh.make_valid(sh.Polygon(t[:, [0, 2]])).buffer(.02) for t, _ in plan.get("slopes", []) if t[:, 1].min() > 6])
    high = high.union(raised.intersection(street).buffer(-.5).buffer(.5))
    out = []
    for h, p in plan.get("decks", []):
        floor = sh.union_all([sh.make_valid(q) for s in plan["storeys"].values() for a, _, q in s["slabs"] if a == h])
        hall = sh.make_valid(p).intersection(high).difference(floor.buffer(0.3)).buffer(-0.8).buffer(1.0, join_style="mitre")
        hall = sh.union_all([g for g in sh.get_parts(hall) if g.area > 12])
        out += [(h, g) for g in sh.get_parts(sh.make_valid(p).difference(hall)) if g.geom_type == "Polygon"]
    return out


def under_rakes(plan):
    """Room slabs without the part that hangs over raked seating, as {(storey, index): what is left}.

    A lecture theatre is drawn on both its storeys, and on the upper one its colour fills
    the whole room. Only behind the last row is there a floor."""
    rows = [(h, sh.make_valid(p)) for s in plan["storeys"].values() for h, p in s["seats"]]
    rows += [(t[0], sh.make_valid(t[1])) for t in st.clean_treads(plan) if t[1].area > 5]
    out = {}
    for name, s in plan["storeys"].items():
        for i, (h, use, p) in enumerate(s["slabs"]):
            if use in ("floor", "walkway", "deck") or p.area < 40:
                continue
            mine = [(a, q) for a, q in rows if h - 2900 < a < h - 40 and q.area > 2 and q.intersection(p).area > 0.6 * q.area]
            if len({a for a, _ in mine}) < 4:
                continue
            top = max(a for a, _ in mine) - 60
            x0, z0, x1, z1 = p.bounds
            gx, gz = np.meshgrid(np.arange(x0, x1, .25) + .125, np.arange(z0, z1, .25) + .125)
            at = sh.points(gx, gz)
            last = sh.distance(at, sh.union_all([q for a, q in mine if a >= top]))
            rest = sh.distance(at, sh.union_all([q for a, q in mine if a < top]))
            keep = (last > 0.05) & (last < rest)
            left = sh.union_all(sh.box(gx[keep] - .13, gz[keep] - .13, gx[keep] + .13, gz[keep] + .13)) if keep.any() else sh.Polygon()
            out[name, i] = p.intersection(left.buffer(.3).buffer(-.3))
    return out


def square_off(rule, m, parts, slabs, sheets):
    """A slanting hallway drawn again with square corners. The rooms along it grow to its new wall, and
    their doors go along. `parts` (walls, glass, doors) is changed; the new slabs come back.
    `sheets`: hallway floor that lies under everything, and says nothing about where rooms end."""
    piece = next(k for k in range(len(m.pieces) - 1, -1, -1) if m.pieces[k][0].contains(sh.Point(rule["of"])))
    line = [np.array(p) for p in m.exactly(piece, rule["hall"])]
    old = sh.Polygon(rule["area"])
    old = sh.make_valid(sh.Polygon(m.exactly(piece, rule["area"])) if rule.get("rigid") else m.shape(old))
    for i in range(1, len(line)):                       # each leg runs along the grid, on from the one before
        k = int(abs(line[i] - line[i - 1]).argmin())
        line[i][k] = line[i - 1][k]
    hall = sh.LineString(line).buffer(rule["wide"] / 2, cap_style="flat", join_style="mitre")
    rest = [(h, use, g) for h, use, p in slabs for g in sh.get_parts(sh.make_valid(p).difference(old)) if g.geom_type == "Polygon" and g.area > .05]
    halls = [t for t in rest if t[1] in ("floor", "walkway")]
    rest = [t for t in rest if t[1] not in ("floor", "walkway")]
    built = sh.union_all([g for *_, g in rest])
    around = sh.union_all([hall, old, *(sh.make_valid(p).buffer(.3) for *_, p in slabs if p.distance(old) < 25)])
    filled = sh.union_all([sh.Polygon(g.exterior) for g in sh.get_parts(around.buffer(.05)) if g.geom_type == "Polygon"])
    near = sh.union_all([sh.LineString(line), old]).convex_hull
    free = filled.intersection(near).difference(sh.union_all([hall, built.buffer(.25)])).buffer(-.2).buffer(.2, join_style="mitre")
    free = sh.union_all([g for g in sh.get_parts(free) if g.distance(old) < .3])
    level = min((g.distance(old), h) for h, _, g in rest)[1]
    # Every room that loses its wall takes the ground straight beside it.
    grown = []
    for h, use, g in sorted(rest, key=lambda t: -t[2].area):
        edge = g.boundary.intersection(old.buffer(.12))
        if edge.length < 1 or hall.intersects(g.buffer(-.3)):
            continue
        z0, z1 = edge.bounds[1], edge.bounds[3]
        grown.append([z1 - z0, h, use, g, sh.box(near.bounds[0], z0, near.bounds[2], z1)])
    grown.sort(key=lambda t: -t[0])
    new, left = [], free
    for _, h, use, g, band in grown:
        mine = sh.union_all([q for q in sh.get_parts(left.intersection(band)) if q.geom_type == "Polygon" and q.distance(g) < .3])
        if mine.area > 1:
            new.append([h, use, mine, g])
            left = left.difference(mine)
    for q in sorted(sh.get_parts(left), key=lambda q: -q.area):
        beside = [(n[2].buffer(.1).intersection(q.boundary).length, i) for i, n in enumerate(new)] if q.geom_type == "Polygon" else []
        if beside and max(beside)[0] > .3:
            new[max(beside)[1]][2] = new[max(beside)[1]][2].union(q.buffer(.02))
    walls = [sh.make_valid(p).difference(old) for p in parts["walls"]]
    beside = sh.union_all([built, *(sh.make_valid(p) for *_, p in sheets + halls)]).difference(sh.union_all([hall, free.buffer(.3), old if not rule.get("rigid") else sh.Polygon()]))
    side = hall.boundary.difference(beside.buffer(-.3).buffer(.65))
    inner = side.intersection(free.buffer(.3))
    lines = [(inner, .12), (side.difference(free.buffer(.3)), .2)]
    lines += [(n[2].boundary.difference(sh.union_all([n[3].buffer(.5), hall.buffer(.3)])), .12) for n in new]
    walls += [q.buffer(t, cap_style="square", join_style="mitre") for q, t in lines]
    glass = [sh.make_valid(p).difference(old) for p in parts["glass"]]
    polygons = lambda v: [g for p in v for g in sh.get_parts(p) if g.geom_type == "Polygon" and g.area > .02]      # noqa: E731
    parts["walls"], parts["glass"] = polygons(walls), polygons(glass)
    for i, d in enumerate(parts["doors"]):
        c = d.centroid
        if old.contains(c):                             # onto the new wall, straight across from where it was
            across = inner.intersection(sh.LineString([(near.bounds[0] - 1, c.y), (near.bounds[2] + 1, c.y)]))
            x = min(((abs(q - c.x), q) for q in sh.get_coordinates(across)[:, 0]), default=(0, c.x))[1]
            parts["doors"][i] = sh.box(x - .1, c.y - .5, x + .1, c.y + .5)
    return halls + rest + [(level, "floor", hall.difference(built))] + [(h, use, g) for h, use, g, _ in new]


def make_layers(plan, whole):
    layers = []
    decks, rakes = open_decks(plan), under_rakes(plan)
    for key, s in plan["storeys"].items():
        m = whole.on(key)
        # The 3 m gallery is drawn on Floor 2 but passes under its deck.
        for group in ([h for h in s["levels"] if h == 3000], [h for h in s["levels"] if h != 3000]):
            if group:
                parts = {k: [m.shape(p[1], solid=k == "walls", thin=k != "walls") for p in s[k] if p[0] in group]
                         for k in ("walls", "glass", "doors")}
                slabs = [(h, use, m.shape(rakes.get((key, i), p))) for i, (h, use, p) in enumerate(s["slabs"]) if h in group]
                # Hallway floor lies on in one sheet under the pieces, so that none shows between two.
                sheets = [(h, use, m.bend(p)) for h, use, p in s["slabs"] if h in group and m.pieces and use in ("floor", "walkway")]
                for gap, side, cut in whole.openings:      # where the plan was let part: a hall, walled on one side
                    for h in group:
                        floor = sh.union_all([sh.make_valid(p) for a, _, p in s["slabs"] if a == h])
                        if floor.intersection(cut.buffer(1.5)).area > 0.8 * cut.buffer(1.5).area:
                            sheets.append((h, "walkway", gap))
                            parts["walls"].append(side.buffer(0.1, cap_style="flat"))
                for rule in correct.read_corners(plan) if m.pieces else ():
                    if rule["storey"] == key and group != [3000]:
                        slabs = square_off(rule, m, parts, slabs, sheets)
                layer = snap.Layer((s["storey"], "gallery" if group == [3000] else "main"), group, parts)
                layer.slabs = sheets + slabs
                layer.slabs += [(h, "deck", m.shape(p)) for h, p in decks if h in group]
                layer.ramps = [[m.shape(p) for p in part] for r in s.get("ramps", ()) if r["high"] in group for part in r["parts"]]
                layer.falls = [(r["low"], r["high"]) for r in s.get("ramps", ()) if r["high"] in group]
                for r in s.get("ramps", ()):
                    if r["high"] in group:           # a ramp is low floor, half blocks on low floor, high floor
                        layer.slabs += [(r[h], "walkway", m.shape(p)) for h, part in zip(("low", "low", "high"), r["parts"]) for p in part]
                # The sheet of hallway floor lies over what is lower: a ramp, and a sunken room at the end of one.
                sunk = correct.sunk(plan)
                flat = sh.union_all([sh.make_valid(p) for h, _, p in slabs if h not in sunk]) if sunk & set(group) else None
                layer.over = [(h, use, q) for h, use, p in slabs if h in sunk for q in sh.get_parts(sh.make_valid(p).difference(flat))
                              if q.geom_type == "Polygon" and q.area > 0.2] + layer.slabs[len(sheets + slabs) + sum(h in group for h, _ in decks):]
                layer.door_meta = [(p[0], p[2]) for p in s["doors"] if p[0] in group]
                layers.append(layer)
    return layers


class Builder:
    def __init__(self, plan, scale=1.0, storey=4, before=None):
        plan = correct.amended(plan)
        self.plan, self.scale, self.H = plan, scale, storey
        self.report = dict(scale=scale, storey_blocks=storey)
        self.map = correct.straighten(plan, scale, before=before)
        if self.map.kept == "none":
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
        self.raise_shell(); self.pitched()
        self.posts, self.under_stairs = set(), {}
        self.home = np.any([ndimage.binary_fill_holes((l.level > -99) & (l.use != l.names.index("deck")) | l.walls & ~l.parapet) for l in self.layers], 0)
        self.gardens = []
        for rule in correct.read_gardens(self.plan) if self.map.openings else ():
            garden.roof(self, rule, cover, moved)
        tick("walls and roofs")
        self.stairs(); self.terrain(); tick("ground")
        self.doors(); self.cupboards(); self.seal(); tick("doors")
        self.grand_stairs(); self.route_stairs(); self.flights += self.grand; tick("stairs")
        self.kerbs(); tick("level changes")
        # Before the lifts exist, so that stairs alone have to reach everything.
        self.wall_up(); self.reconcile(); self.kerbs(); tick("reconciled with the walking network")
        self.lifts(); self.free_doors(); self.reconcile(again=True); self.free_doors()
        self.reconcile(again=True); self.free_doors(); self.pair_doors(); self.tiers(); self.close_slots(); self.fill_traps()
        self.seal(last=True); self.free_doors()
        fronts.close(self, cover, moved, WALL_IN); self.free_doors(); self.ways_out(); self.free_doors(); self.seal(last="again"); self.low_rows(); self.guards(); self.fill_traps(deep=True); self.rims(); tick("lifts and rails")
        self.windows(); self.free_doors(); garden.plant(self); self.lamps(); tick("seating, windows and lamps")
        self.save(out); tick("saved")

    # -- floors, walls and roofs -------------------------------------------
    def floors(self):
        for layer in self.layers:
            layer.wall = snap.wall_cells(layer, self.shape)
            level = np.full(self.shape, -99)
            use = np.zeros(self.shape, np.uint8)
            names = list(FLOORS)
            order = sorted(layer.slabs, key=lambda s: (s[0], s[1] != "deck", s[1] != "floor", -s[2].area)) + layer.over
            onto = [cover([moved(layer, p) for p in part], self.shape) if part else np.zeros(self.shape, bool) for part in layer.ramps]
            layer.ramp = np.any(onto, 0) if onto else np.zeros(self.shape, bool)
            layer.half = np.any(onto[1::3], 0) if onto else layer.ramp.copy()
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
        square.square(self, cover, moved, st.clean_treads(self.plan))
        self.ramps = []
        for layer in self.layers:
            self.tidy(layer)
            self.clear_ramps(layer)

    def clear_ramps(self, layer):
        """Squared walls may land on a ramp. Down each one there is a way of ramp and floor, a wall
        on the ramp itself the last resort. A ramp with walls on both sides is as wide as it is drawn."""
        for i in range(0, len(layer.ramps), 3):
            mine = [cover([moved(layer, p) for p in part], self.shape) if part else np.zeros(self.shape, bool) for part in layer.ramps[i:i + 3]]
            ramp, (low, high) = np.any(mine, 0), [self.table[h] for h in layer.falls[i // 3]]
            if not ramp.any():
                continue
            layer.half[mine[1] & (layer.level == high)] = False       # the floor above is drawn over it: already up there
            box = np.argwhere(ramp).min(0) - 1, np.argwhere(ramp).max(0) + 1
            foot = ndimage.binary_dilation(mine[0] if mine[0].any() else mine[1])
            for q in map(tuple, np.argwhere(ramp & layer.walls).tolist()):
                if all(ramp[q[0] + a, q[1] + b] or layer.walls[q[0] + a, q[1] + b] for a, b, _ in st.DIRS):
                    layer.walls[q] = False
                    layer.wall.pop(q, None)
            up = ~layer.walls & (layer.level == high)
            head = mine[2] & up if (mine[2] & up).any() else ndimage.binary_dilation(mine[1]) & ~ramp & up      # so short that no block of it is all the way up
            heap = [(0.0, tuple(q), None) for q in np.argwhere(head).tolist()]
            came = {}
            while heap:
                cost, q, prev = heapq.heappop(heap)
                if q in came:
                    continue
                came[q] = prev
                if foot[q] and layer.level[q] == low and not mine[1][q] and not layer.walls[q]:
                    way = [q]
                    while came[way[-1]]:
                        way.append(came[way[-1]])
                    for p in way:
                        if layer.walls[p]:
                            layer.walls[p] = False
                            layer.wall.pop(p, None)
                            layer.level[p] = low if mine[0][p] or mine[1][p] else high
                            self.report["ramp_walls_cleared"] = self.report.get("ramp_walls_cleared", 0) + 1
                    if not any(layer.half[p] for p in way):        # past the drawn middle: half a block all the same
                        layer.half[[p for p in way if layer.level[p] == low][-1]] = True
                    layer.ramp |= layer.half
                    self.ramps.append((layer.key[0], [(*p, int(layer.level[p])) for p in way]))
                    break
                for a, b, _ in st.DIRS:
                    n = q[0] + a, q[1] + b
                    if n not in came and box[0][0] <= n[0] <= box[1][0] and box[0][1] <= n[1] <= box[1][1]:
                        if mine[2][q] and mine[0][n]:                  # the other half of a ramp that turns, a rail between
                            continue
                        if ramp[n]:
                            heapq.heappush(heap, (cost + (50 if layer.walls[n] else 1), n, q))
                        elif not layer.walls[n] and layer.level[n] in (low, high):
                            heapq.heappush(heap, (cost + 30, n, q))
            else:
                q = tuple(np.argwhere(ramp)[0].tolist())
                self.report.setdefault("ramps_shut", []).append(list(q))
                self.ramps.append((layer.key[0], [(*q, int(low))]))         # the audit asks for it

    def tidy(self, layer, wide=60):
        """The outline of the floor and the outline of the walls are two drawings, and never quite agree.
        A strip of floor beyond the outside wall goes, and a niche in the front of a house
        whose outer wall is missing gets one. Neither where the walking network comes."""
        deck = (layer.level > -99) & (layer.use == layer.names.index("deck"))
        room = (layer.level > -99) & ~deck & ~layer.walls
        lab, _ = ndimage.label(~room & ~layer.walls)
        out = (lab > 0) & (np.bincount(lab.ravel())[lab] > wide)
        # The open middle of a theatre has a roof over it: that is not outside.
        roofed = self.roof_levels() > max(self.table[h] for h in layer.levels) + 1
        out &= np.bincount(lab.ravel(), roofed.ravel())[lab] < 0.5 * np.bincount(lab.ravel())[lab]
        walked = np.zeros(self.shape, bool)
        g = self.plan["graph"]["nodes"]
        on = np.array([self.plan["graph"]["storeys"][k] == layer.key[0] for k in g["storey"]])
        if on.any():
            at = layer.settle(self.map.on(layer.key[0]).forward(np.c_[g["x"], g["z"]][on] / 1000.0))
            c, r = np.clip(np.floor(at).astype(int), 0, np.array(self.shape)[::-1] - 1).T
            walked[r, c] = True
        lab, _ = ndimage.label(room)
        tally = collections.Counter()
        for i, box in enumerate(ndimage.find_objects(lab), 1):
            box = tuple(slice(max(b.start - 1, 0), b.stop + 1) for b in box)
            here, open_ = lab[box] == i, out[box]
            if layer.key[1] == "gallery" or here.sum() > 40 or walked[box][here].any():
                continue
            sides = [np.pad(open_, 1)[1 + a:1 + a + here.shape[0], 1 + b:1 + b + here.shape[1]] & here for a, b, _ in st.DIRS]
            edge = sum(int(v.sum()) for v in sides)
            if not edge:
                continue
            if edge > 0.6 * here.sum() and edge > 3 or here.sum() <= 2 and edge > here.sum():
                flat = deck[box]
                if flat.any():                       # beside a terrace it is more of the terrace
                    near = ndimage.distance_transform_edt(~flat, return_indices=True)
                    join = here & (near[0] < 3)
                    layer.level[box][join] = layer.level[box][near[1][0], near[1][1]][join]
                    layer.use[box][join] = layer.names.index("deck")
                    here = here & ~join
                layer.level[box][here] = -99
                tally["strips"] += 1
            else:
                for r, c in np.argwhere(np.any(sides, 0)):
                    q = int(r + box[0].start), int(c + box[1].start)
                    layer.wall[q], layer.walls[q] = 0, True
                tally["niches"] += 1
        self.report.setdefault("tidied", {})["-".join(layer.key)] = dict(tally)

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
        rooms = np.array([np.where(l.use == l.names.index("deck"), -99, l.level) for l in self.layers])
        order = np.argsort([max(l.levels) for l in self.layers])
        self.above = {}
        for i in order:
            layer = self.layers[i]
            own = np.where(layer.level > -99, layer.level, layer.near)
            base = np.where(own > -99, own, self.table[layer.levels[-1]])
            higher = np.where(stack > base[None] + 1, stack, 999).min(0)      # next slab up
            indoors = np.where(rooms > base[None] + 1, rooms, 999).min(0)
            # The first storey is a block taller: its roof is level with the terrace beside it.
            tall = np.isin(base + H + 1, list(self.table.values())) & ~np.isin(base + H, list(self.table.values()))
            ceiling = np.where(higher < 999, higher - 1, np.maximum(base + H - 1 + tall, roofs - 1))
            layer.base, layer.ceiling = base, ceiling
            # Where the next slab up is a floor indoors, and not a terrace on the roof.
            layer.under = (higher < 999) & (higher <= base + H + 2) & (indoors == higher) & (layer.level > -99)
            layer.box = np.zeros(self.shape, bool)
            if layer.key[1] != "gallery":
                self.lone_rooms(layer, base + H - 1 + tall)
            lowest = np.where(layer.level > -99, layer.level, 99)
            lowest = ndimage.minimum_filter(lowest, 3)
            # A wall is as high as the rooms beside it: its own column may stick out from under the terrace over them.
            highest = ndimage.maximum_filter(np.where((layer.level > -99) & ~layer.walls, layer.ceiling, -99), 3)
            layer.ceiling = ceiling = np.where(layer.walls & (highest > -99), highest, layer.ceiling)
            highest = np.where(highest > -99, highest, ndimage.maximum_filter(np.where(layer.level > -99, layer.ceiling, -99), 3))
            layer.lowest = np.where(lowest < 99, lowest, base)
            layer.highest = np.where(highest > -99, np.minimum(highest, base + H + 4), base + H - 1)
            # A wall between a room and a hall that goes on up ends under the floor over the room:
            # what stands on that floor is for the next storey to say, a wall or a rail.
            stop = ndimage.minimum_filter(np.where(layer.under, layer.ceiling, 999), 3)
            layer.stops = (stop < 999) & (stop < layer.highest)
            layer.highest = np.where(layer.stops, stop, layer.highest)
            # Where an outside wall ends: at the ceiling of the highest room beside it.
            room = (layer.level > -99) & (layer.use != layer.names.index("deck"))
            reach = ndimage.maximum_filter(np.where(room, layer.ceiling, -99), 3)
            layer.reach = np.where(layer.stops | (reach < -50), layer.highest, np.maximum(reach, layer.highest))
        # How high the rooms of every layer reach, two blocks out: a wall beside one is no parapet,
        # though the room is drawn on another floor plan.
        reach = [ndimage.maximum_filter(np.where((l.level > -99) & (l.use != l.names.index("deck")) & ~l.walls, l.ceiling, -99), 5)
                 for l in self.layers]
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
            rooms |= np.any([v > layer.lowest + 2 for v in reach], 0)
            parapet = ndimage.binary_dilation(deck, np.ones((3, 3))) & ~rooms
            layer.parapet = parapet
            for (r, c), glass in layer.wall.items():
                lo, hi = layer.lowest[r, c], layer.highest[r, c]
                if parapet[r, c]:                    # guards() puts a rail where one is needed
                    if layer.level[r, c] < -50:
                        w.put(r, c, lo - 1, WALL_OUT, "wall")
                        continue
                    hi = lo
                name = GLASS if glass else MASS if layer.mass[r, c] else \
                    WALL_OUT if outside[r, c] else WALL_IN
                w.put(r, c, lo - 1, WALL_OUT, "wall" if layer.level[r, c] < -50 else "floor")
                for y in range(lo, hi):
                    w.put(r, c, y, name, "glass" if glass else "wall")
                if layer.stops[r, c] and w.kind(r, c, hi) == "air":
                    w.put(r, c, hi, LANDING, "floor")
            for r, c in zip(*np.nonzero(layer.box)):
                w.put(r, c, layer.lid[r, c], ROOF, "floor")
        # Close the top of every column that has a floor and nothing over it: a hall with glass,
        # a lecture theatre with a roof like any room's.
        rakes = [self.map.on(k).shape(s["slabs"][i][2]) for (k, i) in under_rakes(self.plan) for s in [self.plan["storeys"][k]]]
        self.dark = set(zip(*(v.tolist() for v in np.nonzero(cover(rakes, self.shape, 1.0))))) if rakes else set()
        covered, self.shafts = np.zeros(self.shape, bool), np.zeros(self.shape, bool)
        for i in order[::-1]:
            layer = self.layers[i]
            here = (layer.level > -99) | layer.walls
            deck = (layer.use == layer.names.index("deck")) & (layer.level > -99)
            # A stairwell or a shaft has no floor here, and goes up under the same roof as the rooms round it.
            holes, n = ndimage.label(ndimage.binary_fill_holes(here & ~deck) & ~here)
            small = np.isin(holes, 1 + np.flatnonzero(np.bincount(holes.ravel())[1:] <= 60)) if n else here & False
            if small.any():
                near = ndimage.distance_transform_edt(~(here & ~deck & ~layer.walls), return_distances=False, return_indices=True)
                layer.ceiling = np.where(small, layer.ceiling[near[0], near[1]], layer.ceiling)
                self.shafts |= small
            here |= small
            # A deck is outdoors: open sky, unless the source's shell has a roof there.
            sky = (layer.use == layer.names.index("deck")) & (layer.level > -99) & ~layer.walls \
                & (roofs < layer.level + 2)
            for r, c in zip(*np.nonzero(here & ~covered & ~sky & ~(layer.walls & layer.parapet))):
                y = max(layer.ceiling[r, c], layer.highest[r, c] if layer.walls[r, c] else -99)
                if w.kind(r, c, y) == "air":
                    void = layer.ceiling[r, c] - layer.level[r, c] > H and layer.level[r, c] > -50 \
                        and (r, c) not in self.dark and not small[r, c]
                    w.put(r, c, y, GLASS_ROOF if void else ROOF, "roof")
            covered |= here

    def indoors(self):
        """Every cell that belongs inside a house: from the floor to the ceiling of each storey,
        walls, stairwells and shafts included. As [y, row, column]."""
        y0, out = self.world.y0, np.zeros(self.world.block.shape, bool)
        height = np.arange(out.shape[0])[:, None, None] + y0
        for l in self.layers:
            deck = (l.level > -99) & (l.use == l.names.index("deck"))
            home = (l.level > -99) & ~deck | l.walls & ~l.parapet
            holes, _ = ndimage.label(ndimage.binary_fill_holes(home) & ~home)
            home |= (holes > 0) & (np.bincount(holes.ravel())[holes] <= 60)
            low = np.where(l.level > -99, l.level, l.lowest)
            high = np.where(l.walls, l.reach, l.ceiling)
            out |= home & (height >= low) & (height < high)
        for (r, c), y in self.under_stairs.items():          # the sky over a stair is no room
            out[y - y0:, r, c] = False
        return out

    def drafts(self):
        """Where the air outside gets into a house, but for its doors: cells just inside."""
        w = self.world
        bars = [i for i, n in enumerate(w.names) if "iron_bars" in n or "lantern" in n]
        air = (w.use == w.KINDS.index("air")) | np.isin(w.block, bars)
        inside = self.indoors()
        lab, _ = ndimage.label(air & ~inside)
        sky = lab == lab[-1, 0, 0]
        return ndimage.binary_dilation(sky) & air & inside, sky, inside

    def seal(self, last=False):
        """Close the outside. Where a wall stops short of the roof it goes on up, and round a corner
        that was left open there is a wall. A way in with a floor to walk on waits for the last
        round, when the stairs are in: what is still open then is glazed."""
        w, n = self.world, 0
        firm = [w.KINDS.index(k) for k in ("wall", "glass", "roof")]
        porch = {(r + d * (axis == 1), c + d * (axis == 0), y + k): (d * (axis == 1), d * (axis == 0)) for r, c, y, axis in self.hung for d in (1, -1) for k in (0, 1)}
        for _ in range(12):
            leak, sky, inside = self.drafts()
            put = []
            for i, r, c in np.argwhere(leak):
                y = int(i) + w.y0
                if w.hold[i, r, c]:
                    continue
                wall = any(l.walls[r, c] and l.lowest[r, c] <= y < l.reach[r, c] for l in self.layers)
                ahead = porch.get((int(r), int(c), y))
                if ahead and (not wall or last == "again"):  # not right in front of a door: one block further out
                    out = [(int(r) + a, int(c) + b, y) for a, b, _ in st.DIRS if last and sky[i, r + a, c + b] and not (wall and (a, b) == ahead)]
                    put += [(*q, GLASS, "glass") for q in out if w.kind(*q) == "air" and not w.held(*q)]
                    if any(w.held(*q) for q in out):         # a stair is there: then the door has to go
                        put.append((int(r), int(c), y, GLASS, "glass"))
                    continue
                over = i + 1 < len(w.use) and w.use[i + 1, r, c] in firm
                walk = any(w.kind(r, c, y - k) != "air" for k in (1, 2))       # feet or a head would be here
                if wall and not walk or wall and over or not walk and (w.use[i - 1, r, c] in firm or over) or w.use[i - 1, r, c] in firm:
                    put.append((int(r), int(c), y, WALL_OUT, "wall"))
                elif last:
                    put.append((int(r), int(c), y, *((GLASS, "glass") if walk else (WALL_OUT, "wall"))))
            for r, c, y, name, kind in put:                  # like the wall it goes on from
                if kind == "wall":
                    name = next((w.names[w.block[i, r, c]] for i in (y - 1 - w.y0, y + 1 - w.y0)
                                 if 0 <= i < len(w.use) and w.use[i, r, c] == firm[0]), name)
                w.put(r, c, y, name, kind)
            n += len(put)
            if not put:
                break
        # Where a stair needs the room up to the open air, a bay is built round all the room it needs.
        if last:
            leak, sky, inside = self.drafts()
            free = sky & w.hold
            for r, c in self.under_stairs:                   # the stairs outside stay outside
                free[:, r, c] = False
            path = {tuple(q[:3]) for f in self.flights for q in (*f.path, *f.second)}
            lab, k = ndimage.label(free | leak & w.hold)
            size = np.bincount(lab.ravel(), minlength=k + 1)
            bay = np.isin(lab, [v for v in np.unique(lab[leak & w.hold]) if v and size[v] < 90])
            up = np.zeros_like(bay)                          # room to stand up in it
            up[1:] = bay[:-1]
            up[2:] &= w.use[:-2] > 0
            bay |= up & sky & (w.use == 0)
            shell, ways, taken = {}, {}, w.hold | bay
            for i, r, c in np.argwhere(bay):
                for u, a, b in ((1, 0, 0), *((0, a, b) for a, b, _ in st.DIRS)):
                    j, q = int(i) + u, (int(r) + a, int(c) + b, int(i) + u + w.y0)
                    if j < len(sky) and sky[j, q[0], q[1]] and not taken[j, q[0], q[1]] and w.kind(*q) == "air":
                        shell[q] = (ROOF, "roof", 0) if u else (GLASS, "glass", 0 if b else 1)
            floor = [q for q in shell if w.use[q[2] - 1 - w.y0, q[0], q[1]] not in (0, firm[0])]
            for q in sorted(floor):
                if q in path or self.blocks_way(*q):         # where the stair comes out, a door
                    ways[q] = shell[q][2]
                else:
                    w.put(*q, *shell[q][:2])
            for q in sorted(shell):
                if w.kind(*q) == "air" and not {q, (q[0], q[1], q[2] - 1)} & {*ways, *path}:
                    w.put(*q, *shell[q][:2])
            n += len(shell)
            for (r, c, y), axis in sorted(ways.items()):
                if all(w.kind(r, c, y + k) == "air" and not w.held(r, c, y + k) for k in (0, 1)) and w.kind(r, c, y - 1) != "air":
                    self.hang([(r, c)], y, axis)
                    self.door_cells.append((0, 0, "added", ([(r, c)], y)))
        if last == "again":                                  # slits a block high, where a stair cut into a wall
            full = w.use > 0
            slit = np.zeros_like(full)
            slit[1:-1] = ~full[1:-1] & ~w.hold[1:-1] & full[:-2] & full[2:]
            height = np.arange(len(w.use))[:, None, None] + w.y0
            slit &= np.any([l.walls & (height >= l.lowest) & (height < l.reach + 2) for l in self.layers], 0)
            for i, r, c in np.argwhere(slit):
                w.put(int(r), int(c), int(i) + w.y0, WALL_IN, "wall")
            self.report["slits"] = int(slit.sum())
        leak = self.drafts()[0]
        self.report["sealed"] = self.report.get("sealed", 0) + n
        left, k = ndimage.label(leak, np.ones((3, 3, 3)))
        self.ways_in = [(int(v), tuple((s.start, s.stop) for s in box))
                        for v, box in zip(np.bincount(left.ravel())[1:], ndimage.find_objects(left))]
        self.report["ways_in"] = len(self.ways_in)

    def lone_rooms(self, layer, lid):
        """A small room that stands in a hall two storeys high or more has a ceiling of its own."""
        layer.lid = lid
        open_ = (layer.level > -99) & (layer.ceiling > lid)
        for s in self.plan["storeys"].values():
            for mm, p in s["rooms"].values() if s["storey"] == layer.key[0] else ():
                if mm not in layer.levels or p.area > 80:
                    continue
                hit = cover([moved(layer, self.map.on(s["storey"]).shape(p))], self.shape) & (layer.level > -99)
                if not hit.any() or open_[hit].mean() < 0.6:
                    continue
                wide = ndimage.binary_dilation(hit, np.ones((3, 3)))
                ring = ndimage.binary_dilation(wide, np.ones((3, 3)), iterations=2) & ~wide
                walk = ring & (layer.level > -99) & (layer.use == layer.names.index("walkway"))
                if walk.sum() > 0.4 * ring.sum() and open_[walk].mean() > 0.6:
                    layer.box |= wide & (layer.level > -99)
                    layer.under |= hit
                    layer.ceiling = np.where(hit, lid, layer.ceiling)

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
        inside, eaves = ndimage.binary_erosion(on), []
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
            elif inside[r, c]:                       # a slope over a hall: the hall goes up to it
                for k in range(y - 1, max(y - 9, w.y0), -1):
                    if w.kind(r, c, k) != "air":
                        if w.use[k - w.y0, r, c] == w.KINDS.index("roof") and w.kind(r, c, k - 1) == "air" and w.kind(r, c, k - 2) == "air":
                            w.drop(r, c, k)
                        break
            around = [top[r + a, c + b] if on[r + a, c + b] else -99 for a, b, _ in st.DIRS]
            low = min([v for v in around if v > -99], default=top[r, c])
            down = y if low >= top[r, c] else low
            if min(around) == -99:
                down = y
                # As far as the flat roof beside it; to the ground where there is none.
                beside = [next((k for k in range(y, y - 14, -1) if w.kind(r + a, c + b, k) != "air"), -99)
                          for (a, b, _), v in zip(st.DIRS, around) if v == -99]
                while down > max(w.y0, min(beside)) and w.kind(r, c, down - 1) == "air" and y - down < 14:
                    down -= 1
                if y - down >= 14:                   # an eave in the open: the gable stands behind it
                    down = min(y, low)
                    eaves += [(r - a, c - b) for (a, b, _), v in zip(st.DIRS, around) if v == -99 and on[r - a, c - b]]
            for k in range(down, y + 1):
                if w.kind(r, c, k) == "air" or w.kind(r, c, k) == "floor" and k == y:
                    w.put(r, c, k, name, "roof")
            if halves[r, c] % 2 and w.kind(r, c, y + 1) == "air":
                w.put(r, c, y + 1, "minecraft:smooth_stone_slab[type=bottom,waterlogged=false]", "glass")
        for r, c in eaves:
            under = range(int(top[r, c]) - 2, int(top[r, c]) - 14, -1)
            foot = next((k for k in under if w.kind(r, c, k) != "air"), None)
            if foot is not None:
                for k in under[:under.index(foot)]:
                    w.put(r, c, k, GLASS_ROOF if glass[r, c] else ROOF, "roof")
        self.report["pitched"] = dict(columns=int(on.sum()), glass=int(glass.sum()))

    # -- doors --------------------------------------------------------------
    def doors(self):
        tally = collections.Counter()
        self.door_cells, self.hung = [], set()
        for number, layer in enumerate(self.layers):
            for n, (geom, (mm, kind)) in enumerate(zip(layer.parts["doors"], layer.door_meta)):
                if n in layer.seats:                 # on a wall that square.py moved
                    axis, cells = layer.seats[n]
                    placed = self.fit_door(layer, axis, cells[0][1 - axis], cells[0][axis], len(cells), tally)
                    if placed:
                        self.door_cells.append((number, mm, kind, placed))
                        continue
                rect = geom.minimum_rotated_rectangle
                if rect.geom_type != "Polygon":
                    continue
                xy = np.asarray(rect.exterior.coords)
                sides = np.diff(xy[:3], axis=0)
                size = np.hypot(*sides.T)
                centre = xy[:4].mean(0)
                i, j = (np.array(centre[::-1]) * snap.PX).astype(int)
                lies = 0 if abs(sides[size.argmax()][1]) > abs(sides[size.argmax()][0]) else 1
                runs = []
                for ax in (0, 1):
                    window = layer.index[ax][max(i - 3, 0):i + 4, max(j - 3, 0):j + 4]
                    ids = window[window >= 0]
                    if len(ids):
                        runs.append(layer.runs[np.bincount(ids).argmax()])
                # At a corner: the wall the door lies along; of two as likely, the longer.
                runs.sort(key=lambda run: (size.max() > 1.5 * size.min() and run.axis != lies, run.a - run.b))
                at = layer.settle(centre[None])[0]
                # Along a wall, the opening is the rectangle's extent along it.
                tries = [(run.axis, run.line, np.ptp(xy[:, 1 - run.axis])) for run in runs]
                if not runs:
                    line = int(np.floor(at[lies]))
                    options = [q for q in layer.wall if abs(q[1 - lies] - line) <= 1
                               and abs(q[lies] - int(at[1 - lies])) <= 1]
                    if not options:
                        tally["no wall"] += 1
                        continue
                    tries = [(lies, min(options, key=lambda q: abs(q[1 - lies] + .5 - at[lies]))[1 - lies], size.max())]
                for axis, line, width in tries:
                    wide = 2 if width > 1.45 * self.scale or width > 1.7 else 1
                    first = int(np.floor(at[1 - axis] - (wide - 1) / 2))
                    placed = self.fit_door(layer, axis, line, first, wide, tally)
                    if placed:
                        self.door_cells.append((number, mm, kind, placed))
                        break
                else:
                    tally["blocked"] += 1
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
                        # one side out of doors, or a step: the side that exists; and of two, the one indoors
                        level = [layer.level[r + k * ahead[0], c + k * ahead[1]] for k in (1, -1)]
                        a = b = a if b is None else b if a is None else a if a == level[0] != b and level[1] < -50 \
                            else b if b == level[1] != a and level[0] < -50 else max(a, b)
                        if a is None or slide in (0,) and n == wide and self.better(layer, axis, line, first, n, ahead):
                            ok = False
                            break
                    ys.append(a)
                if ok and len(set(ys)) == 1:
                    self.hang(here, ys[0], axis)
                    tally["double" if n == 2 else "single"] += 1
                    tally["slid"] += slide != 0
                    return here, ys[0]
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

    def cupboards(self, least=1.0):
        """Rooms so narrow that the walls, a whole block thick, took all their floor. Each gets one or two
        columns of its own again, as near as can be to where it is drawn, behind a door: out of the
        thickness of the walls where they allow it, else out of the room next to it."""
        w, self.cupboard = self.world, {}
        for s in self.plan["storeys"].values():
            for number, (mm, shape) in s["rooms"].items():
                if shape.area < least:                       # a sill, or a shaft for pipes
                    continue
                level = min(self.table, key=lambda h: abs(h - mm))
                layer, y = self.layer_at(level), self.table[level]
                here = moved(layer, self.map.on(s["storey"]).shape(shape))
                if (cover([here], self.shape) & ~layer.walls).any():
                    continue
                open_ = lambda q: w.kind(*q, y) == "air" and w.kind(*q, y + 1) == "air" and w.kind(*q, y - 1) == "floor"    # noqa: E731
                x0, z0, x1, z1 = here.bounds
                best = None
                for r in range(max(int(z0) - 3, 2), min(int(z1) + 4, self.shape[0] - 3)):
                    for c in range(max(int(x0) - 3, 2), min(int(x1) + 4, self.shape[1] - 3)):
                        for a, b, _ in st.DIRS:
                            for deep in (2, 1):
                                room = [(r - a * k, c - b * k) for k in range(deep)]
                                door, step = (r + a, c + b), (r + 2 * a, c + 2 * b)
                                ring = {(i + u, j + v) for i, j in room for u, v, _ in st.DIRS} - {*room, door}
                                frame = {(door[0] + b, door[1] + a), (door[0] - b, door[1] - a)}
                                if not open_(step) or any(w.kind(*q, y) not in ("wall", "air") or w.kind(*q, y + 2) in ("glass", "door") or w.hold[y - w.y0][q]
                                                          for q in (*room, door, *ring, *frame)):
                                    continue
                                if any(w.door(q[0] + u, q[1] + v, y) for q in (*ring, *room, door, *frame) for u, v, _ in st.DIRS):
                                    continue
                                new = [q for q in (*room, door, *ring, *frame) if w.kind(*q, y) == "air"]
                                if any(self.blocks_way(*q, y) for q in new):
                                    continue
                                far = np.mean([here.distance(sh.Point(j + 0.5, i + 0.5)) for i, j in room])
                                cost = far + 0.6 * len(new) + (0 if deep == 2 or shape.area < 2 else 1)
                                if best is None or cost < best[0]:
                                    best = cost, room, door, ring | frame
                if best is None:
                    self.report.setdefault("no_cupboard", []).append(str(number))
                    continue
                _, room, door, ring = best
                for q in ring:
                    for k in range(y, max(layer.ceiling[q], y + 3)):
                        if w.kind(*q, k) == "air":
                            w.put(*q, k, WALL_IN, "wall")
                for q in room:
                    for k in range(y, y + 3):
                        w.drop(*q, k)
                    w.put(*q, y - 1, "minecraft:" + FLOORS["other"], "floor")
                axis = 0 if door[0] == room[0][0] else 1
                for k in range(y + 2, max(layer.ceiling[door], y + 3)):
                    if w.kind(*door, k) == "air":
                        w.put(*door, k, WALL_IN, "wall")
                self.hang([door], y, axis)
                self.door_cells.append((0, 0, "added", ([door], y)))
                self.cupboard[str(number)] = [(*q, y) for q in room]
        self.report["cupboards"] = sorted(self.cupboard)

    # -- stairs ------------------------------------------------------------
    def meet(self, f, limit=14):
        """Flights stacked in one well follow on from each other: where a person who leaves
        the one below, or is bound for the one above, stands within a few steps."""
        out = {}
        for g in self.stacked.get(f.id, ()):
            if not g.path:
                continue
            end = g.path[-1] if self.top(g) == self.table[f.low] else g.path[0]
            seen, edge = {tuple(end)}, [tuple(end)]
            for _ in range(limit):
                new = []
                for r, c, y in edge:
                    for a, b, _ in st.DIRS:
                        q = r + a, c + b, y
                        if q not in seen and self.world.kind(r + a, c + b, y - 1) in ("floor", "landing") and all(
                                self.world.kind(r + a, c + b, y + k) in ("air", "door") for k in (0, 1)):
                            seen.add(q)
                            new.append(q)
                edge = new
            out[end[2]] = out.get(end[2], seen) & seen
        return out

    def parted(self):
        """Stacked flights whose ends a person has to walk round the building for."""
        return {f.id for f in self.flights if f.path for y, near in self.meet(f).items()
                if tuple(f.path[0] if y == f.path[0][2] else f.path[-1]) not in near}

    def floor_cells(self, cells, y, reach, through=False):
        w = self.world
        out = set()
        for r, c in cells:
            for i in range(r - reach, r + reach + 1):
                for j in range(c - reach, c + reach + 1):
                    if abs(i - r) + abs(j - c) <= reach + 1 and w.kind(i, j, y - 1) in ("floor", "landing") \
                            and w.kind(i, j, y) == "air" and w.kind(i, j, y + 1) == "air":
                        out.add((i, j, y))
        if not through:                    # and not on the far side of a wall
            seen, edge = set(cells), list(cells)
            for _ in range(reach + 1):
                edge = [q for q in {(r + a, c + b) for r, c in edge for a, b, _ in st.DIRS} - seen
                        if w.kind(*q, y) != "wall" and w.kind(*q, y + 1) != "wall"]
                seen |= set(edge)
            out = {q for q in out if q[:2] in seen}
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
            box = sh.MultiPolygon([g for p in treads for g in sh.get_parts(p) if g.geom_type == "Polygon"]).bounds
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
        # A stair that climbs on past its last floor turns in its well twice as often.
        for a, b, part in self.found[1]:
            if a is None or b is not None or len(part) < 4:
                continue
            passed = [h for h in self.table if a <= h < part[-1][0] - 1000 and self.table[h] - self.table[a] in range(0, 9)]
            if len(passed) < 2:
                continue
            box = sh.union_all([self.map.shape(p) for _, p, _ in part]).bounds
            want = [int(np.ceil(box[2] - box[0])) + 1, int(np.ceil(box[3] - box[1])) + 1]
            want[int(np.argmin(want))] -= 1
            for i in {self.layers.index(self.layer_at(h)) for h in passed}:
                out.append((i, box, want))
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
                        for y in (on.top, on.top + 1):       # headroom: a sloping roof may dip into it
                            if self.world.kind(*q, y) == "floor" and self.world.kind(*q, on.top + 2) == "floor":
                                self.world.drop(*q, y)
                self.flights.append(on)
                f = self.flight(a, f.high, [t for t in part if t[0] < f.high + 100])
                self.flights.append(f)
                loose.remove(item)
                continue
            f.open_head = True
            for g in list(self.flights):       # the same well, one storey up
                inside = [rows.min() - 2 <= r <= rows.max() + 2 and cols.min() - 2 <= c <= cols.max() + 2 for r, c in g.cells]
                if g.low == f.high and np.mean(inside) > 0.5 and any(
                        (r + i, c + j) in f.cells for r, c in g.cells for i in (-1, 0, 1) for j in (-1, 0, 1)):
                    for q in g.cells:
                        f.cells.setdefault(q, float("nan"))
            self.flights.append(f)
            loose.remove(item)

    def top(self, f):
        return self.table[f.high] if f.top is None else f.top

    def grand_stairs(self):
        """Stairs out of doors are as wide as a street, and have the room to be built as they are drawn:
        every block column at the height of the tread over it, in steps half a block high. Then
        they can be walked from every side, round the fan of the Agora too. A side that drops
        away stands on a wall with a rail. Where a stair is too steep for that, solve() plans it."""
        w, self.grand = self.world, []
        rooms = np.array([np.where(l.use == l.names.index("deck"), -99, l.level) for l in self.layers])
        for f in list(self.flights):
            y0, y1 = self.table[f.low], self.top(f)
            cells = {q: h for q, h in f.cells.items() if h == h}
            if len(cells) < 20 or "outdoors" not in f.storeys and np.mean([self.home[q] for q in cells]) > 0.9:
                continue
            indoors = (rooms == y1).any(0)                   # a storey of the house goes on over it
            lo, hi = np.array(list(cells)).min(0) - 3, np.array(list(cells)).max(0) + 4
            box = slice(max(lo[0], 0), hi[0]), slice(max(lo[1], 0), hi[1])
            r0, c0 = box[0].start, box[1].start
            tall = np.full((box[0].stop - r0, box[1].stop - c0), np.nan)
            for (r, c), h in cells.items():
                tall[r - r0, c - c0] = h
            on = tall == tall
            # A column the drawing missed, and a kerb between the last tread and its landing.
            solid = lambda y: np.isin(w.use[y - 1 - w.y0][box], [w.KINDS.index(k) for k in ("floor", "landing")])      # noqa: E731
            free = lambda y: np.isin(w.use[y - w.y0][box], [0, w.KINDS.index("lamp")]) & np.isin(w.use[y + 1 - w.y0][box], [0, w.KINDS.index("lamp")])  # noqa: E731
            gap = ndimage.binary_closing(on, np.ones((3, 3)), iterations=1) & ~on & ~(solid(y1) & free(y1) & self.home[box])
            cross = ndimage.generate_binary_structure(2, 1)
            gap &= ndimage.maximum_filter(np.where(on, tall, -99), 3) - ndimage.minimum_filter(np.where(on, tall, 99), 3) < 1.3
            near = ndimage.distance_transform_edt(~on, return_distances=False, return_indices=True)
            tall = np.where(gap, tall[near[0], near[1]], tall)
            on |= gap
            # Under the wall of a storey above it goes on where there is headroom, and stops where there is none.
            upper = np.isin(w.use[y1 - w.y0][box], [w.KINDS.index("wall"), w.KINDS.index("glass")]) & (w.use[y1 + 2 - w.y0][box] != 0) \
                & (w.use[y1 - 1 - w.y0][box] != 0)
            upper &= ~(tall > y1 - 1)                        # at its top it goes in through the wall
            on &= ~(upper & (tall > y1 - 2.8))
            # Where the fan passes over the house it stands on the wall of the house, which stays.
            cliff = np.where(on, ndimage.maximum_filter(np.where(on, tall, -99), footprint=cross) - tall, 0) > 1.3
            hall = np.isin(y0, rooms) and (rooms == y0).any(0)[box] & ~np.isin(w.use[y0 - w.y0][box], [w.KINDS.index("wall"), w.KINDS.index("glass")]) & ~on
            on &= ~((cliff | ndimage.binary_dilation(hall, cross) & (tall < y1 - 1)) & np.isin(w.use[y0 - w.y0][box], [w.KINDS.index("wall"), w.KINDS.index("glass")]))
            high = ndimage.binary_dilation(on & (tall > y1 - 0.75), cross)
            kerb = high & ~on & ~(solid(y1) & free(y1)) & ndimage.binary_dilation(solid(y1) & free(y1), cross) & (w.use[y1 + 2 - w.y0][box] == 0) \
                & ~ndimage.binary_dilation(on & (tall < y1 - 1.3), cross)
            tall[kerb], on = y1, on | kerb
            level = np.where(on, np.rint(2 * np.nan_to_num(tall)), 0).astype(int)
            top = ~on & solid(y1) & free(y1) & ndimage.binary_dilation(on & (tall > y1 - 0.75), cross)
            foot = ~on & solid(y0) & free(y0) & ndimage.binary_dilation(on & (tall < y0 + 0.75), cross)
            if not top.any() or not foot.any():
                continue
            pin = np.where(top, 2 * y1, np.where(foot, 2 * y0, 0))
            field = on | top | foot
            height = np.where(top, y1, np.where(foot, y0, np.where(on, tall, 0)))

            def reach(value, start, sign):
                """How high (sign 1) or low (-1) a walk of half steps from the start cells can be, cell by cell."""
                far = np.where(start, sign * value, 10 ** 6)
                for _ in range(200):
                    step = far.copy()
                    for a, b, _ in st.DIRS:                  # never up or down a cliff
                        to, by = np.roll(far, (a, b), (0, 1)), np.roll(height, (a, b), (0, 1))
                        step = np.where(field & (np.abs(by - height) < 1.3), np.minimum(step, to + 1), step)
                    if (step == far).all():
                        break
                    far = step
                return sign * far

            most, least = reach(pin, top | foot, 1), reach(pin, top | foot, -1)
            if (least > most)[field].any():
                continue                                     # too steep for half steps
            level = np.where(top | foot, pin, np.clip(level, least, most))
            level = np.where(field, (reach(level, field, 1) + reach(level, field, -1)) // 2, -999)
            flat = level.copy()                              # with the ground and the landing it joins
            for ends, y in ((top, y1), (foot, y0)):
                more = ndimage.binary_dilation(ends, np.ones((3, 3)), iterations=2) & solid(y) & free(y) & (flat < -900)
                flat[more] = 2 * y
            route = self.up_the_middle(flat)
            if route is None:
                continue
            for r, c in np.argwhere(on):
                q, h = (int(r) + r0, int(c) + c0), int(level[r, c])
                for y in range(h // 2, y1 - 1 if upper[r, c] else max(h // 2 + 4, y1 if indoors[q] else y1 + 2)):
                    w.drop(*q, y)
                for y in range(y0 - 2, h // 2):
                    if y == h // 2 - 1 or w.kind(*q, y) == "air" and not (self.home[q] and "floor" in (w.kind(*q, y0 - 1), w.kind(*q, y0 - 2))):
                        w.put(*q, y, LANDING, "landing")
                if h % 2:
                    w.put(*q, h // 2, "minecraft:stone_brick_slab[type=bottom,waterlogged=false]", "landing")
            # What is left of the walls under the landing does not stand in its way.
            for r, c in np.argwhere(ndimage.binary_dilation(top, np.ones((3, 3)), iterations=2) & ~on & (w.use[y1 - w.y0][box] == w.KINDS.index("wall"))
                                    & (w.use[y1 + 1 - w.y0][box] == 0) & ndimage.binary_dilation(on, np.ones((3, 3)), iterations=2)):
                w.drop(int(r) + r0, int(c) + c0, y1)
            # A wall that only holds the stair up is as high as the stair, and has a rail on it.
            room = (rooms > -99).any(0)
            for r, c in np.argwhere(ndimage.binary_dilation(on, cross) & ~on):
                q = int(r) + r0, int(c) + c0
                if w.kind(*q, y0) != "wall" or room[max(q[0] - 1, 0):q[0] + 2, max(q[1] - 1, 0):q[1] + 2].any():
                    continue
                beside = [int(level[r + a, c + b]) for a, b, _ in st.DIRS if on[r + a, c + b]]
                y = -(-max(beside) // 2)
                for k in range(y, y1 + 2):
                    w.drop(*q, k)
                w.put(*q, y - 1, LANDING, "keep")
                self.under_stairs[q] = y
            # A rail on the walls the stair runs down between, from the terrace.
            low = ndimage.binary_dilation(on & (level < 2 * y1 - 3), cross) & ~ndimage.binary_dilation(on & (level > 2 * y1 - 2), cross)
            for r, c in np.argwhere(low & ~on & ~top & ~foot & ~indoors[box]):
                q = int(r) + r0, int(c) + c0
                if w.kind(*q, y1 - 1) in ("wall", "floor") and all(w.kind(*q, y1 + k) == "air" for k in (0, 1)) and not self.blocks_way(*q, y1):
                    w.put(*q, y1, "minecraft:iron_bars", "keep")
                    self.posts.add((*q, y1))
            for r, c in np.argwhere(on):                     # the sides
                h = int(level[r, c])
                for a, b, _ in st.DIRS:
                    n = r + a, c + b
                    q = n[0] + r0, n[1] + c0
                    if field[n] or h < 2 * y0 + 2:
                        continue
                    y = -(-h // 2)
                    if any(w.kind(*q, k) != "air" for k in (y, y + 1)) or w.kind(*q, y - 1) not in ("air", "keep") or any(w.door(q[0] + i, q[1] + j, y0) for i in (-2, -1, 0, 1, 2) for j in (-2, -1, 0, 1, 2)):
                        continue
                    for k in range(y - 1, y0 - 3, -1):
                        if w.kind(*q, k) != "air":
                            break
                        w.put(*q, k, LANDING, "keep")
                    w.put(*q, y, "minecraft:iron_bars", "keep")
                    self.posts.add((*q, y))
            for r, c in np.argwhere(on):
                h = int(level[r, c])
                self.under_stairs[int(r) + r0, int(c) + c0] = h // 2
                for y in range(-(-h // 2), h // 2 + 3):      # a head, half a block up: not more, or the house beside it stays open
                    w.hold[y - w.y0, r + r0, c + c0] = True
            f.option, f.width, f.steps = "as drawn", 2, {}
            f.path = [(r + r0, c + c0, int(flat[r, c]) // 2) for r, c in route]
            f.second = [(r + r0 + 1, c + c0 + 1, int(flat[r + 1, c + 1]) // 2) for r, c in route]
            f.middle = [(2 * (r + r0) + 2, 2 * (c + c0) + 2, float(flat[r:r + 2, c:c + 2].max()) / 2) for r, c in route]
            f.blocks = int(on.sum())
            self.flights.remove(f)
            self.grand.append(f)
        self.report["grand_stairs"] = {f.id: f.blocks for f in self.grand}

    @staticmethod
    def up_the_middle(level):
        """The way up for two abreast, two by two columns at a time, away from the sides, with few turns."""
        two = lambda m: m[:-1, :-1] & m[1:, :-1] & m[:-1, 1:] & m[1:, 1:]       # noqa: E731
        field = level > -900
        spread = ndimage.maximum_filter(level, 2, origin=-1) - ndimage.minimum_filter(level, 2, origin=-1)
        good, last = two(field) & (spread[:-1, :-1] <= 2), two(field & (level >= level.max()))
        first = two(field & (level <= level[field].min()))
        side = ndimage.distance_transform_edt(np.pad(field, 1))[1:-1, 1:-1]
        cost = 1 + 3 / np.maximum(np.minimum(side[:-1, :-1], side[1:, 1:]), 1)
        heap = [(0.0, i, (int(r), int(c), -1), None) for i, (r, c) in enumerate(np.argwhere(first))]
        came, n = {}, len(heap)
        heapq.heapify(heap)
        while heap:
            far, _, state, prev = heapq.heappop(heap)
            if state in came:
                continue
            came[state] = prev
            r, c, d = state
            if last[r, c]:
                out = []
                while state is not None:
                    out.append(state[:2])
                    state = came[state]
                return out[::-1]
            for k, (a, b, _) in enumerate(st.DIRS):
                q = r + a, c + b
                if 0 <= q[0] < good.shape[0] and 0 <= q[1] < good.shape[1] and good[q] and (*q, k) not in came \
                        and np.abs(level[q[0]:q[0] + 2, q[1]:q[1] + 2] - level[r:r + 2, c:c + 2]).max() <= 1:
                    n += 1
                    heapq.heappush(heap, (far + cost[q] + (4.0 if d not in (-1, k) else 0), n, (*q, k), state))
        return None

    def route_stairs(self):
        """Solve every flight; whoever fails goes first next time round."""
        first = {}
        best = None
        self.wells = {q for f in self.flights for q in f.cells}
        self.world.hall = {(int(r), int(c), int(l.level[r, c])) for l in self.layers if "walkway" in l.names
                           for r, c in zip(*np.nonzero((l.use == l.names.index("walkway")) & (l.level > -99) & ~l.walls))}
        self.world.leads = np.zeros(self.world.block.shape, bool)
        cross = ndimage.generate_binary_structure(2, 1)
        house = {l.key: ndimage.binary_fill_holes((l.level > -99) & (l.use != l.names.index("deck")) | l.walls) for l in self.layers}
        self.world.outer = {(int(r), int(c), int(y)) for l in self.layers for r, c in l.wall
                            if not all(house[l.key][r + a, c + b] for a, b in np.argwhere(cross) - 1
                                       if 0 <= r + a < self.shape[0] and 0 <= c + b < self.shape[1])
                            for y in range(l.lowest[r, c], l.highest[r, c])}
        self.stacked = collections.defaultdict(list)
        for f in self.flights:
            around = {(r + a, c + b) for r, c in f.cells for a in (-1, 0, 1) for b in (-1, 0, 1)}
            for g in self.flights:
                near = np.abs(np.mean([*f.cells], 0) - np.mean([*g.cells], 0)).max() < 7
                if near and self.top(f) == self.table[g.low] and len(around & set(g.cells)) > 0.4 * min(len(f.cells), len(g.cells)):
                    self.stacked[f.id].append(g)
                    self.stacked[g.id].append(f)
        import networkx as nx
        links = nx.Graph((f.id, g.id) for f in self.flights for g in self.stacked[f.id])
        links.add_nodes_from(f.id for f in self.flights)
        wells = [[f for f in self.flights if f.id in ids] for ids in nx.connected_components(links)]
        start = self.world.block.copy(), self.world.use.copy(), self.world.hold.copy()
        cost = {None: 100, "ladder": 20, "carved": 9, "wide, cut in": 1, "wide, moved": 0, "wide": 0}

        def state(flights):
            return [(f, f.option, f.path, f.steps, f.second, f.width, f.middle) for f in flights], \
                [v.copy() for v in (self.world.block, self.world.use, self.world.hold)]

        def restore(kept):
            for f, *v in kept[0]:
                f.option, f.path, f.steps, f.second, f.width, f.middle = v
            self.world.block, self.world.use, self.world.hold = (v.copy() for v in kept[1])

        def climb(well, order):
            self.world.flats = set()
            for f in well:
                f.option, f.path, f.second, f.steps = None, [], [], {}
            for f in order:
                self.world.look_round(f.cells)
                self.world.meet = self.meet(f)
                # A stair that is drawn indoors stays there.
                home = house[self.layer_at(f.low).key] | (house[self.layer_at(f.high).key] if f.high in self.table else False)
                self.world.yard = ~home if np.mean([home[q] for q in f.cells]) > 0.5 else None
                if st.solve(self.world, f, self.table[f.low], self.top(f), self.floor_cells):
                    self.lay(f)
                    self.world.flats |= {q for q, face in f.steps.items() if face is None}
            self.world.meet, self.world.aim = {}, {}
            return 4 * len(self.parted() & {f.id for f in well}) + sum(cost.get(f.option, 6) for f in well) + self.unguarded(well)
        for attempt in range(3):
            self.world.block, self.world.use, self.world.hold = (v.copy() for v in start)
            # Tight wells first: a grand stair can give way, a shaft cannot. And one well at a time,
            # from the bottom, so that each flight starts where the last one ends; then from the top.
            order = []
            for f in self.flights:
                f.option, f.path, f.second, f.steps = None, [], [], {}
            for well in sorted(wells, key=lambda well: (-max(first.get(f.id, 0) for f in well), min(len(f.cells) for f in well))):
                up = sorted(well, key=lambda f: f.low)
                before, tried = state(well), None
                # From the bottom, from the top, or from any floor between: the first that joins up.
                ways = [up, up[::-1], *(up[i:] + up[:i][::-1] for i in range(1, len(up)))]
                for self.world.tight, way in [(False, up)] if len(up) == 1 else [(tight, way) for tight in (False, True) for way in ways]:
                    restore(before)
                    price = climb(well, way)
                    if tried is None or price < tried[0]:
                        tried = price, state(well)
                    if price < 1:
                        break
                restore(tried[1])
                # A landing that hangs over the next flight: once more, with that to be avoided.
                if rims := len(self.rim_sides(well)):
                    tried = tried[0] + 3 * rims, tried[1]
                    self.world.clean = True
                    for self.world.tight, way in [(tight, way) for tight in (False, True) for way in ways]:
                        restore(before)
                        price = climb(well, way) + 3 * len(self.rim_sides(well))
                        if price < tried[0]:
                            tried = price, state(well)
                    self.world.clean = False
                    restore(tried[1])
                order += up
            stranded, apart = set(), self.parted()
            for f in order:
                if f.path:
                    self.world.look_round(f.cells)
                    if any(self.world.dead_end(q) for q in (f.path[0], f.path[-1])):
                        stranded.add(f.id)
            rank = [f.id for f in order if f.width == 1 or f.id in stranded or f.id in apart]
            score = 10 * len(stranded) + 4 * len(apart) + sum(cost.get(f.option, 6) for f in order)
            if best is None or score < best[0]:
                since = 0
                best = score, [(f, f.option, f.path, f.steps, f.second, f.width, f.middle) for f in order], \
                    (self.world.block, self.world.use, self.world.hold)
                print("    stairs, round", attempt + 1, "score", score, "apart", sorted(apart), "stranded", sorted(stranded), flush=True)
            else:
                since += 1
            if not rank or since == 1:
                break
            for k in rank:
                first[k] = first.get(k, 0) + 1
        for f, *v in best[1]:
            f.option, f.path, f.steps, f.second, f.width, f.middle = v
        self.world.block, self.world.use, self.world.hold = best[2]
        self.report["stair_rounds"] = attempt + 1
        self.report["stair_score"] = best[0]
        self.report["stairs_apart"] = sorted(self.parted())

    def unguarded(self, well):
        """How many sides of these flights drop onto another one, too close under them for a rail."""
        w, open_sides = self.world, set()
        for r, c, y in {tuple(q) for f in well for q in (*f.path, *f.second)}:
            for a, b, _ in st.DIRS:
                n = r + a, c + b
                if w.held(*n, y) and all(w.kind(*n, y - k) == "air" for k in (0, 1, 2)) and w.kind(*n, y - 3) != "air":
                    open_sides.add((*n, y))
        return len(open_sides)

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
        solid = ("wall", "floor", "landing", "glass")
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
                                and all(stand(go(q, ahead, -side), y) for q in new) \
                                and all(w.kind(*go(q, along, k), y) in ("wall", "glass", "door", "keep") for q, k in ((new[0], -1), (new[-1], 1))):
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
        rails, sides, tally, self.open_edges = {}, set(), collections.Counter(), []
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

        def taken(q, y):
            """Kept free for a stair; but a rail may hang over one that has three clear blocks."""
            if w.held(*q, y) and all(w.kind(*q, y - k) == "air" for k in (1, 2, 3)) and (*q, y) not in self.between:
                w.hold[y - w.y0, q[0], q[1]] = False
            return w.held(*q, y)

        def mount(q, y, floor):
            """Out over the drop, if nothing passes under it."""
            if any(w.door(q[0] + a, q[1] + b, y) for a, b, _ in st.DIRS):
                return False
            if taken(q, y) or w.kind(*q, y) != "air" or w.kind(*q, y + 1) not in ("air", "wall"):
                return False
            if w.kind(*q, y - 2) == "air" and w.kind(*q, y - 3) != "air":
                floor = None                         # somebody walks right under it
            elif w.held(*q, y - 1):
                floor = None                         # the third clear block over a stair: the rail hangs just above it
            if floor and w.kind(*q, y - 1) != "air":
                return False
            if floor and any(w.held(*q, y - k) for k in (2, 3, 4)):
                if any(w.kind(*q, y - k) != "air" for k in (2, 3)):
                    return False
                floor = None                         # a stair passes under it: the rail alone leaves it room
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
                    if all(w.kind(*n, y + k) == "air" for k in (0, -1, -2)) and not taken(n, y):
                        for k in (-1, 0) if w.kind(*n, y - 3) == "air" and not w.held(*n, y - 1) else (0,):
                            rails[(*n, y + k)] = 1
                            w.put(*n, y + k, "minecraft:iron_bars", "keep")
                        tally["beside stairs"] += 1
        # A landing a block up from the floor: one step off it and the only way back is a jump.
        for f in self.flights:
            ends = {y for _, _, y in (min(f.steps, key=lambda q: q[2]), max(f.steps, key=lambda q: q[2]))} if f.steps else set()
            for (r, c, y), face in () if f in self.grand else f.steps.items():
                for n in [(r + a, c + b) for a, b, _ in st.DIRS] if face is None and y not in ends else ():
                    if all(w.kind(*n, y + k) == "air" and not w.held(*n, y + k) for k in (0, -1)) and w.kind(*n, y - 2) != "air":
                        for k in (-1, 0):
                            rails[(*n, y + k)] = 1
                            w.put(*n, y + k, "minecraft:iron_bars", "keep")
                        tally["beside landings"] += 1
        rails.update((q, 1) for q in self.posts)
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
            roomy = all(walk(m, y) and walk(n, y) and not w.door(*m, y) and not w.door(*n, y) for m, n in back)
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
                else:                                # rims() closes it on the edge itself
                    tally["left open"] += 1
                    self.open_edges.append((*p, y))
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
        # One of those may have been in the way of a better one.
        for r, c, y in self.open_edges if tally["taken away again"] else ():
            for a, b, _ in st.DIRS:
                if stand((r, c), y) and drop((r + a, c + b), y) and mount((r + a, c + b), y, None):
                    tally["over the drop"] += 1
                    tally["left open"] -= 1
        # A post that joins nothing guards nothing, and stands in the way; but over a deep drop it stays.
        for r, c, y in list(rails):
            if not all(w.kind(r, c, y - k) == "air" for k in (2, 3, 4)) and not any((r + a, c + b, y + k) in rails or k == 0 and w.kind(r + a, c + b, y) == "wall"
                       for a, b, _ in st.DIRS for k in (-1, 0, 1)):
                w.drop(r, c, y)
                del rails[r, c, y]
                tally["lone posts"] += 1
        # Rails the rules ask for, as between the two halves of a ramp: on the upper side's floor,
        # which reaches out under them.
        for (r, c), y in self.drawn_rails():
            if w.kind(r, c, y - 1) in ("air", "keep") and w.kind(r, c, y) == "air":
                w.put(r, c, y - 1, LANDING, "floor")
            if w.kind(r, c, y) == "air" and w.kind(r, c, y - 1) == "floor":
                rails[r, c, y] = 1
                w.put(r, c, y, "minecraft:iron_bars", "keep")
                tally["drawn"] += 1
        for r, c, y in rails:
            joins = [(n, (r + a, c + b, y) in rails or w.kind(r + a, c + b, y) == "wall") for a, b, n in st.DIRS]
            w.put(r, c, y, "minecraft:iron_bars[" + ",".join(f"{n}={str(v).lower()}" for n, v in sorted(joins))
                  + ",waterlogged=false]", "keep")
        self.report["rails"] = dict(tally)

    def rim_sides(self, flights):
        """The landings of these flights with a side over another flight, too close under it for a rail: [(cell, side)]."""
        w, out = self.world, []
        for f in flights:
            for r, c, y in sorted({tuple(q) for q in (*f.path, *f.second)}):
                if w.kind(r, c, y) != "air" or w.kind(r, c, y - 1) not in ("floor", "landing", "wall") or "_stairs" in w.names[w.block[y - 1 - w.y0, r, c]]:
                    continue
                for i, (a, b, _) in enumerate(st.DIRS):
                    q = r + a, c + b
                    if w.held(*q, y) and all(w.kind(*q, y - k) == "air" for k in (0, 1)) \
                            and any(w.kind(*q, y - k) != "air" for k in (2, 3)):
                        out.append(((r, c, y), i))
                        break
        return out

    def open_sides(self):
        """The sides on which one still walks off a floor and falls two blocks or more, or on to a ledge that leads nowhere:
        no rail had room there, or it had to be taken away again. The edge of a lawn may end as it likes."""
        w, n = self.world, len(self.world.block)
        label = audit.flood(*w.codes()).transpose(1, 2, 0)[:n]
        lawn = [i for i, name in enumerate(w.names) if "grass_block" in name]
        floor = np.isin(w.use, [w.KINDS.index(k) for k in ("floor", "landing", "wall", "roof", "glass")]) & ~np.isin(w.block, lawn)
        air, listed, out = w.use == w.KINDS.index("air"), set(self.open_edges), []
        for i, r, c in np.argwhere(floor[:-2] & air[1:-1] & air[2:] & (label[1:-1] == np.bincount(label[label >= 0]).argmax())).tolist():
            y = i + 1 + w.y0
            for d, (a, b, _) in enumerate(st.DIRS):
                if all(w.kind(r + a, c + b, y + k) == "air" for k in (1, 0, -1)) and (w.kind(r + a, c + b, y - 2) == "air" or (r, c, y) in listed):
                    out.append(((r, c, y), d))
        return out

    def rims(self):
        """The edge of a landing that a flight passes close under has no room for a rail over the drop.
        There an iron trapdoor stands open on the landing's own rim: three sixteenths thick, waist high,
        and no hand can shut it. So does every other edge that was left open: it takes no room from the way
        along it. It goes on beside the last step of the flight below, where no walk crosses:
        an end there would catch who comes back up. And it is two high where a step leads down onto it,
        for one walks off that step over the top of a single one."""
        w = self.world
        sides = self.rim_sides([f for f in self.flights if f not in self.grand])
        name = lambda r, c, y: w.names[w.block[y - w.y0, r, c]]
        crossed = {frozenset((tuple(p), tuple(q))) for f in self.flights for way in (f.path, f.second) for p, q in zip(way, way[1:])}
        rim = dict.fromkeys(sides)
        for (r, c, y), i in sides:
            a, b, _ = st.DIRS[i]
            for m in ((i + 1) % 4, (i + 3) % 4):
                (n, q), after = (((r + k * st.DIRS[m][0], c + k * st.DIRS[m][1]), (r + k * st.DIRS[m][0] + a, c + k * st.DIRS[m][1] + b)) for k in (1, 2))
                if w.kind(*n, y) == "air" and w.kind(*n, y - 1) in ("floor", "landing") and "_stairs" not in name(*n, y - 1) \
                        and w.kind(*q, y) == "air" and any(f"facing={st.DIRS[k][2]}," in name(*q, y - 1) for k in ((i + 1) % 4, (i + 3) % 4)) \
                        and "_stairs" in name(*q, y - 1) and frozenset(((*n, y), (*q, y))) not in crossed \
                        and all(w.kind(*k, y) == "air" and w.kind(*k, y - 1) in ("floor", "landing") for k in after):      # one walks round it there
                    rim[(*n, y), i] = None
                if "_stairs" in name(*n, y) and w.kind(r, c, y + 1) == "air":
                    rim[(r, c, y + 1), i] = None
        taken, left = {q for q, _ in rim}, 0
        for q, i in self.open_sides():
            if (q, i) not in rim:
                if q in taken:                                  # a cell holds one of them: the second hangs across the same edge
                    q, i = (q[0] + st.DIRS[i][0], q[1] + st.DIRS[i][1], q[2]), (i + 2) % 4
                left += q in taken
                rim.update({} if q in taken else {(q, i): None})
                taken.add(q)
        self.report.setdefault("rails", {})["left open"] = left
        for (r, c, y), i in rim:
            w.block[y - w.y0, r, c] = w.id(f"minecraft:iron_trapdoor[facing={st.DIRS[(i + 2) % 4][2]},half=bottom,open=true,"
                                           "powered=false,waterlogged=false]")
        self.report["rims"] = len(rim)

    def drawn_rails(self):
        """The cells of the `rails` of straight.json, each with the height of the higher floor beside it."""
        out = {}
        for rule in correct.read_rails(self.plan):
            layer = next(l for l in self.layers if l.key == (rule["storey"], "main"))
            line = moved(layer, self.map.on(rule["storey"]).shape(sh.LineString(rule["line"])))
            for t in np.arange(0, line.length + .01, .2):
                p = line.interpolate(min(t, line.length))
                q = int(p.y), int(p.x)
                y = max(int(layer.level[q[0] + a, q[1] + b]) for a in (-1, 0, 1) for b in (-1, 0, 1))
                if not layer.walls[q] and y > -99:
                    out[q] = y
            if y < -90:
                raise SystemExit(f"straight.json: no floor along the rail {rule['name']!r}")
        return sorted(out.items())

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
        # And one between two floors, where two pieces of the plan have parted by a block.
        flat = np.isin(w.use, [w.KINDS.index(k) for k in ("floor", "landing")])
        free = w.use == w.KINDS.index("air")
        for i in range(3, len(flat) - 2):
            hole = free[i] & free[i - 1] & free[i - 2] & free[i + 1] & free[i + 2] & ~w.hold[i]
            pair = np.zeros_like(hole)
            pair[1:-1] |= flat[i][:-2] & flat[i][2:]
            pair[:, 1:-1] |= flat[i][:, :-2] & flat[i][:, 2:]
            for r, c in zip(*np.nonzero(hole & pair)):
                w.put(int(r), int(c), i + w.y0, LANDING, "landing")
                n += 1
        self.report["slots_closed"] = n

    def wall_up(self):
        """A door that opens onto the side of a step, by way of a nook one block big, goes
        if its room has another way out: one would catch in the nook on the way down."""
        w, n = self.world, 0
        steps = {q[:2] + (q[2] + k,) for f in self.flights for q, face in f.steps.items() if face for k in (0, -1)}
        solid = ("wall", "floor", "landing", "keep")
        for *_, (cells, y) in self.door_cells:
            for q in cells if len(cells) == 1 and w.door(*cells[0], y) else ():
                for a, b, _ in st.DIRS:
                    nook, room = (q[0] + a, q[1] + b), (q[0] - a, q[1] - b)
                    ahead = (nook[0] + a, nook[1] + b)
                    if (*ahead, y) not in steps or not w.clear(*nook, y) or w.held(*nook, y) or not w.clear(*room, y) \
                            or any(w.kind(nook[0] + s * b, nook[1] + s * a, y) not in solid for s in (1, -1)):
                        continue
                    was = [(p, y + k, w.block[y + k - w.y0][p], w.use[y + k - w.y0][p]) for p in (q, nook) for k in (0, 1)]
                    for p, h, *_ in was:
                        w.drop(*p, h)
                        w.put(*p, h, WALL_IN, "wall")
                    label = audit.flood(*w.codes())
                    if label[room[1], y - w.y0, room[0]] == np.bincount(label[label >= 0]).argmax():
                        n += 1
                        self.hung -= {(*q, y, 0), (*q, y, 1)}
                        break
                    for p, h, block, use in was:
                        w.block[h - w.y0][p], w.use[h - w.y0][p] = block, use
        self.door_cells = [d for d in self.door_cells if all(w.door(*q, d[3][1]) for q in d[3][0])]
        self.report["walled_up"] = n

    def fill_traps(self, deep=False):
        """Holes beside a flight that a person can step into and not walk out of.
        Filled, block by block, until they are level with where one falls from.
        Near stairs; and `deep`, once the rails stand, every one of two blocks or more.
        Other low places may be ground that the site joins on to."""
        w = self.world
        n = 0
        steps = np.isin(w.block, [i for i, name in enumerate(w.names) if "_stairs[" in name])
        near = ndimage.binary_dilation(steps, np.ones((9, 5, 5)))
        while True:
            K, F = w.codes()
            holes = [h for h in audit.traps(K, audit.flood(K, F)) if near[h[1], h[2], h[0]] or deep and h[3] > 1]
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
            self.slope(l)
            for r, c in zip(*np.nonzero((l.level > -99) & ~l.ramp)):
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
                    score = 2 * (low((r - dr, c - dc), y) or w.door(r - dr, c - dc, y)) + (w.kind(r + dr, c + dc, y + 1) == "door")
                    if best is None or score > best[0]:
                        best = score, name
            if best and best[0] >= 1:
                w.put(r, c, y, STEP.format(best[1]), "keep")
                n += 1
        self.report["kerb_steps"] = self.report.get("kerb_steps", 0) + n

    def slope(self, layer):
        """The middle of a ramp: half a block up, half a block on."""
        w = self.world
        for storey, way in self.ramps:                   # nobody steps up where a stair passes low overhead: a step further on
            for a, b, more in zip(way, way[1:], way[2:]):
                if storey == layer.key[0] and layer.half[b[:2]] and layer.half[more[:2]] and not layer.half[a[:2]] and w.kind(a[0], a[1], a[2] + 2) != "air":
                    layer.half[b[:2]] = False
        for r, c in np.argwhere(layer.half & (layer.level > -99) & ~layer.walls).tolist():
            y = int(layer.level[r, c])
            if w.kind(r, c, y - 1) in ("floor", "landing") and all(w.kind(r, c, y + k) == "air" for k in range(3)) and not w.held(r, c, y):
                w.put(r, c, y, "minecraft:stone_brick_slab[type=bottom,waterlogged=false]", "keep")
                self.report["ramp_slabs"] = self.report.get("ramp_slabs", 0) + 1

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
                p = self.layer_at(mm).settle(self.map.on(s["storey"]).forward([s["at"]]))[0]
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

    def reconcile(self, again=False):
        """Open the wall wherever the source walks through it and we cannot.

        Two kinds of witness: a link of the source's walking network with its
        ends in different pieces of this world, and a stair whose landing is
        shut in. Each is joined to the main piece by the cheapest way there:
        across floor, through at most two blocks of wall, bridging a gap.
        `again` is for the rooms whose way in a lift has taken since.
        """
        w, H = self.world, self.H
        if not again:
            self.between = set()           # where one walks from a flight to the next
        kinds, faces = w.codes()
        kinds[kinds == audit.LADDER] = audit.AIR              # a lift is no way in: the stairs alone must do
        label = audit.flood(kinds, faces).transpose(1, 2, 0)[:w.block.shape[0]]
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

        def join(p, limit, deep, goal=None, bend=False, pace=1.0):
            r, c, y = p[:3]
            heap, came = [(0.0, r, c, 0, None)], {}
            while heap:
                cost, r, c, thick, prev = heapq.heappop(heap)
                if (r, c) in came or cost > limit:
                    continue
                came[r, c] = prev
                if (r, c) == goal[:2] if goal else piece((r, c, y)) in joined:
                    way, q = [], (r, c)
                    while q is not None:
                        way.append(q)
                        q = came[q]
                    return way[::-1]
                for dr, dc, _ in st.DIRS:
                    q = r + dr, c + dc
                    # Straight through a wall, never along inside it.
                    if thick and prev and not bend and (r - prev[0], c - prev[1]) != (dr, dc):
                        continue
                    body = [w.kind(*q, y + k) for k in (0, 1)]
                    foot = w.kind(*q, y - 1)
                    if any(w.held(*q, y + k) for k in (-1,)):
                        continue
                    if piece((*q, y)) >= 0:
                        step, t = pace, 0
                    elif body == ["wall", "wall"] and foot != "keep" and thick < deep:
                        step, t = 14.0, thick + 1
                    elif body == ["air", "air"] and foot == "air":
                        step, t = 5.0, 0
                    else:
                        continue
                    heapq.heappush(heap, (cost + step, *q, t, (r, c)))
            return None

        def cut(p, limit, why, deep=2, goal=None, door=False):
            # A junction may be drawn in a wall; a room's floor is where it is.
            seat = p if why == "shut room" or goal else near(p)
            if seat is None:
                return
            pace = 4.0 if door else 1.0               # the way round is there: it is the short one that is wanted
            way = join(seat, limit, deep, goal, pace=pace)
            if way is None and door:                  # round a corner in the wall, then
                way = join(seat, limit, deep, goal, True, pace)
            if way is None:
                tally["no way: " + why] += 1
                return
            y = p[2]
            for i, (r, c) in enumerate(way):
                if w.kind(r, c, y) == "wall":
                    axis = 0 if way[i][0] == way[i - 1][0] else 1
                    single = (door or not goal) and w.kind(*way[i - 1], y) != "wall" and (i + 1 == len(way) or w.kind(*way[i + 1], y) != "wall")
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
                if goal and w.kind(r, c, y) == "air":       # and no rail across it
                    w.hold[y - w.y0, r, c] = True
                    self.between.add((r, c, y))
            joined.update(piece((*q, y)) for q in way if piece((*q, y)) >= 0)
        for _ in range(0 if again else 3):
            for f in self.flights:
                if f.path:
                    for end in (f.path[0], f.path[-1]):
                        cut(tuple(end), 75, "stair landing")
            for a, b, kind, length in g["edges"]:
                if kind in (0, 1) and at[a] and at[b]:
                    for p in (at[a], at[b]):
                        cut(p, 40, "walking network")
        size = np.bincount(label[label >= 0])         # a corner of three cells or more is worth a door
        for limit, deep in ((60, 2), (120, 5)):
            for room in g["inside"] + g["spaces"]:
                every = [tuple(q) for q in room["cells"] if piece(tuple(q)) >= 0]
                # Every part of the room worth walking into, the biggest first, from near its middle.
                for most, n in collections.Counter(piece(q) for q in every).most_common():
                    if most in joined or size[most] < 3 and (n < min(4, -(-len(every) // 3)) or n < 0.12 * len(every)):
                        continue
                    cells = np.array([q for q in every if piece(q) == most])
                    mid = np.abs(cells - cells.mean(0)).sum(1).argmin()
                    cut(tuple(int(v) for v in cells[mid]), limit, "shut room", deep)
        # A step of the source's own network that leads all the way round here goes straight again.
        _, links, numbers = audit.flood(*w.codes(), graph=True)
        flat = dict(edges=g["edges"], nodes=[p and (p[1], p[2] - w.y0, p[0]) for p in at])
        for a, b, _ in audit.detours(flat, numbers, links)[0]:
            if a[1] == b[1]:
                cut((a[2], a[0], a[1] + w.y0), 45 + 4 * (abs(a[0] - b[0]) + abs(a[2] - b[2])), "led round", 3,
                    (b[2], b[0], b[1] + w.y0), True)
        if again:
            tally.update(self.report["reconciled"])
        self.report["reconciled"] = dict(tally)
        if again:
            return
        # A flight goes on where the last one ended: the way between is kept clear of rails.
        # If one ends in another part of the well than the next one starts in:
        # it goes through the wall between them, if there is no short way round.
        _, links, numbers = audit.flood(*w.codes(), graph=True)
        spot = np.zeros((numbers.max() + 1, 3), int)
        spot[numbers[numbers >= 0]] = np.argwhere(numbers >= 0)
        for f in self.flights:
            for g in self.stacked[f.id]:
                if self.top(f) != self.table[g.low] or not f.path or not g.path:
                    continue
                a, b = tuple(f.path[-1]), tuple(g.path[0])
                if a[2] != b[2]:
                    continue
                here, there = (int(numbers[c, y - w.y0, r]) for r, c, y in (a, b))
                far = abs(a[0] - b[0]) + abs(a[1] - b[1]) + 14
                far, back = (None, None) if min(here, there) < 0 else audit.dijkstra(
                    links, directed=False, unweighted=True, indices=here, limit=far, return_predecessors=True)
                if far is None or not np.isfinite(far[there]):
                    cut(a, 60, "from flight to flight", 2, b)
                    continue
                while there >= 0:
                    x, i, z = spot[there]
                    w.hold[i, z, x] = True
                    self.between.add((int(z), int(x), int(i) + w.y0))
                    there = int(back[there])

    def entrances(self):
        """The ways in that PGMaps leads people by: (room, height of the floor, the block inside, the block outside)."""
        known, out = np.array(sorted(self.table)), []
        for e in self.plan.get("entrances", ()):
            if "height" not in e:
                continue
            mm = int(known[np.abs(known - 1000 * e["height"]).argmin()])
            xz = np.array([(e["x"], e["z"]), *e.get("via", [])], float)
            q = np.floor(self.layer_at(mm).settle(self.map.on(str(e["floor"])).forward(xz))).astype(int)
            sill = min(e.get("sill", 1), len(q) - 1)               # the point just outside the door; the one before is inside
            out.append((e["room"], self.table[mm], *(tuple(int(v) for v in q[k][::-1]) for k in (max(sill - 1, 0), sill))))
        return out

    def ways_out(self, reach=9, deep=5):
        """Every entrance leads out of doors. Straightened, an outside wall may stand a block or two in front of the doors
        it had: who came through them stood before a wall. There it gets doors too, two wide if there is room."""
        w = self.world
        kinds, faces = w.codes()
        kinds[kinds == audit.LADDER] = audit.AIR
        label = audit.flood(kinds, faces).transpose(1, 2, 0)[:w.block.shape[0]]
        main = np.bincount(label[label >= 0]).argmax()
        _, sky, _ = self.drafts()
        self.report["entrances"] = told = {}

        def on(q, y):
            i = y - w.y0
            return 0 <= q[0] < label.shape[1] and 0 <= q[1] < label.shape[2] and label[i, q[0], q[1]] == main

        def firm(q, y):                                  # out there: a floor, or ground that grounds.py can bring up to it
            return w.kind(*q, y - 1) != "air" or self.ground[q] >= y - 3

        def through(q, d, y):
            """From here straight ahead into the open: the blocks passed, and those of them that are wall."""
            way, wall = [], []
            for n in range(1, deep + 1):
                p = q[0] + d[0] * n, q[1] + d[1] * n
                if not (0 <= p[0] < self.shape[0] and 0 <= p[1] < self.shape[1]) or w.held(*p, y) or w.held(*p, y + 1):
                    return None
                body = {w.kind(*p, y), w.kind(*p, y + 1)}
                if body == {"air"} and sky[y - w.y0, p[0], p[1]]:
                    return (way, wall) if wall and firm(p, y) else None
                if not body <= {"air", "wall"} or on(p, y):
                    return None
                way.append(p)
                if "wall" in body:
                    wall.append(p)
            return None

        for name, y, a, b in self.entrances():
            near = [(abs(i) + abs(j), (a[0] + i, a[1] + j), y + k) for i in range(-2, 3) for j in range(-2, 3) for k in (0, 1, -1)
                    if on((a[0] + i, a[1] + j), y + k)]
            if not near:
                told[name] = "no floor there"
                continue
            _, q, h = min(near, key=lambda v: (v[0] + 2 * abs(v[2] - y), v[1:]))
            seen, line, out = {(q, h): 0}, [(q, h)], False
            for q, h in line:                            # a queue: who is not out after a few steps has no way
                if sky[h - w.y0, q[0], q[1]]:
                    out = True
                    break
                if seen[q, h] < np.hypot(b[0] - a[0], b[1] - a[1]) + reach:
                    for dr, dc, _ in st.DIRS:
                        for k in (0, 1, -1):
                            p = (q[0] + dr, q[1] + dc), h + k
                            if on(*p) and p not in seen:
                                seen[p] = seen[q, h] + 1
                                line.append(p)
            if out:
                told[name] = "open"
                continue
            to, found = np.array(b, float) - a, []
            for (q, h), steps in seen.items():
                for dr, dc, _ in st.DIRS:
                    if steps > 6 or to @ (dr, dc) < .6 * np.hypot(*to):
                        continue
                    one = through(q, (dr, dc), h)
                    if not one:
                        continue
                    aside = abs((q[0] - b[0]) * dc - (q[1] - b[1]) * dr)
                    for s in (1, -1):
                        side = q[0] + dc * s, q[1] + dr * s
                        two = through(side, (dr, dc), h) if on(side, h) else None
                        two = two if two and len(two[0]) == len(one[0]) and two[1][-1] == (one[1][-1][0] + dc * s, one[1][-1][1] + dr * s) else None
                        found.append((3 * len(one[1]) + len(one[0]) + steps + 2 * aside - 6 * bool(two), q, (dr, dc), h, [one, two] if two else [one]))
            if not found:
                told[name] = "no way"
                continue
            _, q, (dr, dc), h, lanes = min(found, key=lambda v: v[:4])
            for way, wall in lanes:
                for p in way[:way.index(wall[-1])] + [wall[-1]]:
                    for k in (0, 1):
                        w.drop(*p, h + k)
                    if w.kind(*p, h - 1) not in ("floor", "landing"):
                        w.put(*p, h - 1, LANDING, "floor")
                    if w.kind(*p, h + 2) == "air":
                        w.put(*p, h + 2, WALL_OUT, "wall")
            for _, wall in lanes:                        # the lawn lies lower: a landing, and steps down to it
                p = wall[-1][0] + dr, wall[-1][1] + dc
                if w.kind(*p, h - 1) != "air" or self.ground[p] > h - 2:
                    continue
                w.put(*p, h - 1, LANDING, "floor")
                for n in range(1, 5):
                    p = p[0] + dr, p[1] + dc
                    if w.kind(*p, h - n) != "air" or self.ground[p] > h - n:
                        break
                    w.put(*p, h - n, STEP.format(next(f for a, b, f in st.DIRS if (a, b) == (-dr, -dc))), "floor")
                    if w.kind(*p, h - n - 1) == "air":
                        w.put(*p, h - n - 1, LANDING, "floor")
            cells = sorted(wall[-1] for _, wall in lanes)
            self.hang(cells, h, 0 if dc else 1)
            self.door_cells.append((0, 0, "entrance", (cells, h)))
            told[name] = f"doors, {len(cells)} wide"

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
    def no_earth_indoors(self):
        """A gap in a floor that stands on the ground, with the house over it and floor beside it,
        is floor too: a ramp of which the source has only the rails, or a seam. The ground stays
        outside. On a slope the second storey stands on the ground as well."""
        w, below, laid = self.world, np.zeros(self.shape, bool), 0
        for f in self.flights:
            for q in f.cells:
                below[q] = True
        for storeys in (("B", "1"), ("2",)):
            low = [l for l in self.layers if l.key[0] in storeys]
            if not low:
                continue
            floor, wall = np.any([l.level > -99 for l in low], 0), np.any([l.walls for l in low], 0)
            for k in {l.key[0] for l in low}:
                below |= cover([self.map.on(k).shape(p) for _, p, *_ in self.plan["storeys"][k]["treads"]], self.shape)
            over = np.any(w.block[max(int(l.level.max()) for l in low) + 2 - w.y0:] > 0, 0) | (self.roof_levels() > -99)
            gap, n = ndimage.label(~floor & ~wall & ~below)
            size = np.bincount(gap.ravel(), minlength=n + 1)
            under = ndimage.minimum(over.astype(int), gap, range(n + 1))
            for i in np.flatnonzero((size < 60) & (under > 0)):
                if not i:
                    continue
                cells = [tuple(q) for q in np.argwhere(gap == i)]
                beside = [(int(l.level[q]), k, q) for r, c in cells for a, b, _ in st.DIRS for k, l in enumerate(low)
                          for q in [(r + a, c + b)] if l.level[q] > -99 and not l.walls[q] and w.kind(*q, int(l.level[q])) == "air"]
                if not beside:                       # a shaft, or the inside of a pillar
                    continue
                y, k, q = min(beside)
                for r, c in cells:
                    if all(w.kind(r, c, y + j) == "air" for j in (-1, 0, 1)):
                        low[k].level[r, c], low[k].use[r, c] = y, low[k].use[q]
                        w.put(r, c, y - 1, "minecraft:" + FLOORS[low[k].names[low[k].use[q]]], "floor")
                        laid += 1
            below |= floor | wall
        self.report["gaps_floored"] = laid

    def terrain(self, margin=16):
        """Ground from the LiDAR, eased to meet every outside stair and door."""
        self.no_earth_indoors()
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
                    if abs(ground[r0, c0] - y) < (6 if kind == "exterior" else 3.5):
                        pins.append((r0, c0, y))
        for _, y, a, b in self.entrances():
            step = np.array(b, float) - a
            step /= max(np.abs(step).max(), 1)
            r0, c0 = next((tuple(np.rint(b + step * k).astype(int).tolist()) for k in range(6)          # the first bit of ground before it
                           if not built[tuple(np.clip(np.rint(b + step * k).astype(int), 0, np.array(self.shape) - 1))]), b)
            if 0 <= r0 < self.shape[0] and 0 <= c0 < self.shape[1] and not built[r0, c0] and abs(ground[r0, c0] - y) < 6:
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
        n, seats, house = 0, {}, {}
        for h, p in sorted(rows, key=lambda t: t[0]):
            layer = self.layer_at(max(k for k in self.table if k <= h + 40 and k != 3000))
            half = int(round(float(self.curve(h)) * 2))
            if layer.key not in house:           # a row that reaches past the wall is no seat
                house[layer.key] = ndimage.binary_fill_holes((layer.level > -99) | layer.walls)
            for r, c in zip(*np.nonzero(cover([moved(layer, self.map.on(layer.key[0]).shape(p))], self.shape, 0.1))):
                base = int(layer.near[r, c])
                if base < -50 or half <= 2 * base or not house[layer.key][r, c]:
                    continue
                top = half // 2
                cells = range(base, top + (half % 2))
                if len(cells) > 2:         # high enough to have a room under it: only the row itself
                    cells = range(cells[-1], cells[-1] + 1)
                    base = cells[0]
                if any(w.kind(r, c, y) not in ("air",) or w.held(r, c, y) for y in range(base, top + 3)):
                    continue
                # By a door the row is level with it.
                sill = [y for y in range(base, top + 3) for a, b, _ in st.DIRS if w.door(r + a, c + b, y)]
                if sill:
                    cells, half, top = range(base, min(sill)), 2 * min(sill), min(sill)
                elif self.blocks_way(r, c, base):
                    continue
                for y in cells:
                    last = half % 2 and y == top
                    w.put(r, c, y, "minecraft:oak_slab[type=bottom,waterlogged=false]" if last
                          else "minecraft:oak_planks", "floor")
                n += 1
                seats[r, c] = half
        # A slot between the last row and the floor behind it is that floor.
        for (r, c), half in list(seats.items()):
            for a, b, _ in st.DIRS:
                q, far = (r + a, c + b), (r + 2 * a, c + 2 * b)
                y = -(-half // 2)
                for y in (y, y + 1):
                    if q not in seats and w.kind(*far, y - 1) in ("floor", "landing") and w.kind(*far, y) in ("air", "door") \
                            and all(w.kind(*q, y + k) == "air" and not w.held(*q, y + k) for k in (-1, 0, 1)):
                        w.put(*q, y - 1, "minecraft:oak_planks", "floor")
                        break
        self.report["tier_columns"] = n
        self.rows = set(seats)

    def low_rows(self):
        """A strip of floor between rows of seats, a whole block under them on every side: one steps down to it and
        does not get back up without a jump. It gets half a block of its own."""
        w = self.world
        K, F = w.codes()
        label = audit.flood(K, F)
        low = {int(label[c, i, r]) for c, i, r, deep in audit.traps(K, label)
               if deep == 1 and any((r + a, c + b) in self.rows for a in (-1, 0, 1) for b in (-1, 0, 1))}
        for c, i, r in np.argwhere(np.isin(label, sorted(low))).tolist():
            y = i + w.y0
            if all(w.kind(r, c, y + k) == "air" and not w.held(r, c, y + k) for k in (0, 1, 2)) and K[c, i, r] == audit.AIR:
                w.put(r, c, y, "minecraft:oak_slab[type=bottom,waterlogged=false]", "floor")
        self.report["low_rows"] = len(low)

    def windows(self):
        """Glaze the walls that face the open air where the source's shell has panes, as high as they
        are there; and a wall that looks out on a courtyard is an outside wall like any other."""
        w, n = self.world, 0
        _, sky, _ = self.drafts()
        cross = ndimage.generate_binary_structure(2, 1)[None]
        out = ndimage.binary_dilation(sky, cross) & (w.use == w.KINDS.index("wall"))
        w.block[out & (w.block == w.id(WALL_IN))] = w.id(WALL_OUT)
        levels = sorted(self.table)
        for (x, z), lo, hi, _ in self.plan.get("panes", []):
            lo, hi = 1000 * lo, 1000 * hi
            for level in [k for k in levels if k <= (lo + hi) / 2][:-4:-1]:
                y = self.table[level]
                higher = [k for k in levels if k > level and self.table[k] >= y + self.H]
                tall, blocks = (higher[0] - level, self.table[higher[0]] - y) if higher else (3000, self.H)
                if lo > level + tall:
                    break
                layer = self.layer_at(level)
                q = layer.settle(self.map.on(layer.key[0]).forward([[x, z]]))[0]
                r, c = int(np.floor(q[1])), int(np.floor(q[0]))
                rows = range(round((lo - level) * blocks / tall), min(round((hi - level) * blocks / tall), blocks - 1))
                hit = next(((r + i, c + j) for i, j in ((0, 0), (0, 1), (0, -1), (1, 0), (-1, 0)) if (r + i, c + j) in layer.wall
                            and any(out[y + k - w.y0, r + i, c + j] for k in range(max(rows.start, 0), rows.stop))), None)
                if hit is None:
                    continue
                for k in rows:
                    if k >= 0 and out[y + k - w.y0][hit] and w.kind(*hit, y + k) == "wall":
                        w.put(*hit, y + k, GLASS, "glass")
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
                        and not any(w.held(r, c, y + j) for j in range(k)) \
                        and not (k == 3 and any(w.kind(r + a, c + b, y) in ("floor", "landing", "keep") for a, b in ((0, 0), (-1, 0), (1, 0), (0, -1), (0, 1)))):
                    w.put(r, c, y + k - 1, LAMP, "lamp")          # over a step it would hang in the way
                    n += 1
        self.report["lamps"] = n

    def places(self, feet):
        """The source's own walking network, in block coordinates: the answer
        sheet that audit.py marks this build against."""
        g = self.plan["graph"]
        n, names = g["nodes"], g["storeys"]
        base = self.plan["bases"]
        known = np.array(sorted(self.table))
        xy = np.c_[n["x"], n["z"]] / 1000.0
        on = np.array([names[k] for k in n["storey"]])
        for k in np.unique(on):
            xy[on == k] = self.map.on(str(k)).forward(xy[on == k])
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
                hit = square.across(layer, cover([moved(layer, self.map.on(s["storey"]).shape(shape))], self.shape)) & ~layer.walls
                cells = np.argwhere(hit) if hit.any() else [q[:2] for q in self.cupboard.get(str(number), [])]
                own = np.where(np.abs(layer.level - y) == 1, layer.level, y)       # a sunken floor is still the room's
                uses = np.bincount(layer.use[hit & (layer.level > -99)], minlength=1)
                inside.append(dict(number=str(number), storey=s["storey"], use=layer.names[int(uses.argmax())] if uses.any() else "other",
                                   cells=[feet((int(r), int(c), int(own[r, c]))) for r, c in cells]))
        # Rooms the plan draws and gives no number.
        spaces = []
        for s in self.plan["storeys"].values():
            for mm, use, shape in fronts.unnumbered(s):
                layer = self.layer_at(mm)
                hit = square.across(layer, cover([moved(layer, self.map.on(s["storey"]).shape(shape))], self.shape)) & ~layer.walls & (layer.level == self.table[mm])
                if hit.sum() > 2:
                    spaces.append(dict(number=f"no number ({use})", storey=s["storey"], use=use,
                                       cells=[feet((int(r), int(c), self.table[mm])) for r, c in np.argwhere(hit)]))
        ramps = []
        for storey, way in self.ramps:                # named after the room beside it
            r, c, y = way[len(way) // 2]
            x, h, z = feet((r, c, y))
            near = min((abs(p[0] - x) + abs(p[2] - z), k["number"]) for k in inside if k["storey"] == storey for p in k["cells"])
            ramps.append(dict(name=f"by {near[1]}", storey=storey, cells=[feet(p) for p in way]))
        ways = [dict(name=n, at=feet((*a, y)), out=feet((*b, y))) for n, y, a, b in self.entrances()]
        return dict(nodes=nodes, edges=edges, entrances=ways, rooms=rooms, inside=inside, spaces=spaces, ramps=ramps,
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
                     follows=[g.id for g in self.stacked[f.id] if self.top(g) == self.table[f.low]],
                     blocks=len(f.steps) or getattr(f, "blocks", 0), width=f.width, path=[feet(p) for p in f.path],
                     second=[feet(p) for p in f.second],
                     middle=[[float(c / 2 - base[0]), float(y - w.y0 - base[1]), float(r / 2 - base[2])] for r, c, y in f.middle]) for f in self.flights]
        rows += [dict(id=k, option="lift", path=[feet(q) for q in p]) for k, p in self.lift_paths]
        places = self.places(feet)
        places["origin"] = [int(v) for v in base]
        places["levels"] = {str(h): int(y - w.y0 - base[1]) for h, y in self.table.items()}
        (out / "places.json").write_text(json.dumps(places))
        (out / "settle.pkl").write_bytes(pickle.dumps(dict(map=self.map, shifts={l.key: l.shift for l in self.layers})))      # for halls.py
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
