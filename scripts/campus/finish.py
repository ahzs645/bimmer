#!/usr/bin/env python3
"""What the rooms are made of: floors, walls, ceilings, doors, stairs and rails indoors.

    finish.py out/campus        # base.csv, blocks.csv -> the same, in other materials

Run it again after a change of the rules (make campus-materials): it starts from the plain blocks.

The build knows shapes and uses one plain material for each. This stage reads
campus/materials.json, written from photos of the real rooms, and swaps blocks for others
of the same shape: a full block for a full block, a stair for a stair, a door for a door,
a bar for a fence. So nothing that was walked and measured before moves. What PGMaps measured
indoors comes after that, from halls.py, with columns, lockers and ceilings where there is room.

Every air cell indoors belongs to a place: a room, or the hallway of the building whose
rooms are nearest. A wall takes the material of the hallway on one side of it before that
of the room on the other. A floor is also the ceiling of the storey below, and stays a floor.
"""
from __future__ import annotations

import collections
import csv
import json
import sys
from pathlib import Path

import numpy as np
from scipy import ndimage

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audit  # noqa: E402
import canopies  # noqa: E402
import halls  # noqa: E402
import shells  # noqa: E402
import under  # noqa: E402

RULES = Path(__file__).resolve().parents[2] / "campus" / "materials.json"
FLOOR = {"smooth_stone", "light_gray_wool", "polished_andesite"}
WALL = {"white_concrete"}
STEPS = {"stone_brick_stairs"}
LANDING = {"stone_bricks"}
RAIL = {"iron_bars"}
DOOR = {"oak_door"}
GLASS = {"glass"}
HALL = {"walkway", "floor", "hall"}
SLABS = {"stone_brick_slab"}
SIDES = ((1, 0), (-1, 0), (0, 1), (0, -1))


def bare(name):
    return name.strip('"').removeprefix("minecraft:").split("[")[0]


class World:
    """A blocks.csv. `block` is only the box round the rooms of `places`; the open ground beyond is
    kept as it is. Cells count from the corner `lo` of that box."""

    def __init__(self, path, places):
        names, ids, rows = [""], {"": 0}, []
        with open(path) as fh:
            next(fh)
            for line in fh:
                x, y, z, b = line.rstrip("\n").split(",", 3)
                b = b.strip('"')
                k = ids.setdefault(b, len(ids))
                if k == len(names):
                    names.append(b)
                rows.append((int(x), int(y), int(z), k))
        rooms = np.concatenate([np.array(r["cells"], int) for r in places["inside"] if r["cells"]])
        self.lo, hi = np.maximum(rooms.min(0) - (30, 4, 30), 0), rooms.max(0) + (30, 12, 30)
        self.at, size = np.array(rows), hi - self.lo + 1
        self.mine = ((self.at[:, :3] >= self.lo) & (self.at[:, :3] <= hi)).all(1)
        self.names, self.ids, self.new = names, ids, []
        self.block = np.zeros(size, np.int32)
        self.block[tuple((self.at[self.mine, :3] - self.lo).T)] = self.at[self.mine, 3]

    def among(self, wanted):
        return np.array([bare(n) in wanted for n in self.names])[self.block]

    def id(self, name):
        if name not in self.ids:
            self.ids[name] = len(self.names)
            self.names.append(name)
        return self.ids[name]

    def turn(self, cells, to):
        """These cells to another material, each with the state it had."""
        q = tuple(np.asarray(cells).T)
        old = self.block[q]
        new = np.array([self.id(state(self.names[k], to)) if k else 0 for k in range(len(self.names))]) \
            if len(old) > 4000 else None
        self.block[q] = new[old] if new is not None else [self.id(state(self.names[k], to)) for k in old]

    def add(self, cell, name):
        self.block[tuple(cell)] = self.id(name if ":" in name else "minecraft:" + name)
        self.new.append(cell)

    def settle(self):
        """The rows of the file say what the array says, and none is left of a block that is gone."""
        self.at[self.mine, 3] = self.block[tuple((self.at[self.mine, :3] - self.lo).T)]
        keep = self.at[:, 3] > 0
        self.at, self.mine = self.at[keep], self.mine[keep]

    def write(self, path):
        if self.new:
            self.at = np.concatenate([self.at, np.pad(np.array(self.new) + self.lo, ((0, 0), (0, 1)))])
            self.mine, self.new = np.append(self.mine, [True] * len(self.new)), []
        self.settle()
        with open(path, "w", newline="") as fh:
            fh.write("x,y,z,block\n")
            for (x, y, z), k in zip(self.at[:, :3].tolist(), self.at[:, 3].tolist()):
                b = self.names[k]
                fh.write(f'{x},{y},{z},"{b}"\n' if "," in b else f"{x},{y},{z},{b}\n")


def state(old, to):
    """`to` in the state `old` had, where both have one: a door keeps its hinge, a stair its way."""
    _, _, props = old.partition("[")
    to = to if ":" in to else "minecraft:" + to
    if "[" in to:
        return to
    return f"{to}[{props}" if props and to.endswith(("_stairs", "_door", "_fence", "_pane", "_bars", "_wall", "_slab")) else to


def places_of(world, places):
    """(place of every air cell indoors, or 0; [None, (building, storey, use, number, feet height), ...])"""
    n = world.block.shape
    here, known = np.zeros(n, np.int32), [None]
    floor = world.among(FLOOR | LANDING | STEPS | {"oak_planks", "moss_block"})
    air = np.array([k == 0 or audit.kind_of(b)[0] == audit.AIR for k, b in enumerate(world.names)])[world.block]
    soft = air | world.among(DOOR | RAIL)
    storeys, inside = collections.defaultdict(list), {}
    for r in places["inside"] + places.get("spaces", []):
        if not r["cells"] or r.get("use") == "deck":
            continue
        known.append((r["number"][:2] if r["number"][:2].isdigit() else "", r["storey"], r["use"], r["number"], r["cells"][0][1] - int(world.lo[1])))
        q = np.array(r["cells"], int) - world.lo
        here[tuple(q.T)] = len(known) - 1
        inside[len(known) - 1] = q
        storeys[int(np.median(q[:, 1]))].append(r["storey"])
    # Hallways: floor of ours with a roof over it and no room of its own; whose, the nearest room says.
    solid = ~soft
    roofed = np.flip(np.logical_or.accumulate(np.flip(solid, 1), 1), 1)
    for y in sorted(storeys):
        storey = collections.Counter(storeys[y]).most_common(1)[0][0]
        rooms = here[:, y] > 0
        numbered = np.isin(here[:, y], [i for i, k in enumerate(known) if k and k[0]])
        if not numbered.any():
            continue
        hall = floor[:, y - 1] & soft[:, y] & soft[:, y + 1] & ~rooms & roofed[:, y + 2]
        far, near = ndimage.distance_transform_edt(~numbered, return_indices=True)
        hall &= far < 25
        owner = np.array([k[0] if k else "" for k in known])[here[:, y][tuple(near)]]
        for code in np.unique(owner[hall]):
            known.append((str(code), storey, "hall", f"{code} hall {storey}", y))
            here[:, y][hall & (owner == code)] = len(known) - 1
    # Rooms without a number belong to the building round them.
    for i, k in enumerate(known):
        if k and not k[0]:
            q = inside.get(i, ())
            if len(q):
                x, y, z = q[len(q) // 2]
                box = here[max(x - 12, 0):x + 13, y, max(z - 12, 0):z + 13]
                codes = collections.Counter(known[v][0] for v in box[box > 0] if known[v][0])
                known[i] = (codes.most_common(1)[0][0] if codes else "", *k[1:])
    # Up from the floor to the ceiling, then a step aside into doorways and over stairs.
    for y in range(1, n[1]):
        up = (here[:, y] == 0) & soft[:, y] & (here[:, y - 1] > 0) & roofed[:, y]
        here[:, y][up] = here[:, y - 1][up]
    lack = (here == 0) & roofed & (soft | world.among(STEPS | {"stone_brick_slab", "smooth_stone_slab"}))
    q = np.argwhere(lack[1:-1, 1:-1, 1:-1]) + 1
    for _ in range(4):
        near = np.max([here[q[:, 0] + a, q[:, 1] + b, q[:, 2] + c] for a, b, c in
                       ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0), (0, 0, 1), (0, 0, -1))], 0)
        here[tuple(q[near > 0].T)] = near[near > 0]
        q = q[near == 0]
    return here, known


def fits(rule, k):
    code, storey, use, number, _ = k
    return code in rule.get("building", [code]) and storey in rule.get("storey", [storey]) \
        and ("hall" if use in HALL else use) in rule.get("use", ["hall" if use in HALL else use]) \
        and number in rule.get("rooms", [number])


class Finish:
    """The rules of materials.json on one world. `tally` counts the blocks of each surface."""

    def __init__(self, world, places, rules):
        self.w, self.rules, self.tally = world, rules["rules"], collections.Counter()
        self.here, self.known = places_of(world, places)
        self.hall = np.array([bool(k) and k[2] in HALL for k in self.known])
        # What each place wants: the last rule that fits wins, surface by surface.
        self.want = [{} for _ in self.known]
        for i, k in enumerate(self.known):
            for rule in self.rules if k else ():
                if not {"between", "across"} & set(rule) and fits(rule, k):
                    self.want[i].update({s: v for s, v in rule.items() if s not in ("name", "building", "storey", "use", "rooms", "seen")})

    # -- who sees a block ----------------------------------------------------
    def at(self, x, y, z):
        n = self.here.shape
        ok = (x >= 0) & (y >= 0) & (z >= 0) & (x < n[0]) & (y < n[1]) & (z < n[2])
        return np.where(ok, self.here[np.clip(x, 0, n[0] - 1), np.clip(y, 0, n[1] - 1), np.clip(z, 0, n[2] - 1)], 0)

    def beside(self, kinds):
        """The blocks of a kind seen from indoors, and by whom: a hallway before a room."""
        q = np.argwhere(self.w.among(kinds))
        best = np.zeros(len(q), int)
        for dx, dz in SIDES:
            v = self.at(q[:, 0] + dx, q[:, 1], q[:, 2] + dz)
            best = np.where((v > 0) & ((best == 0) | self.hall[v] & ~self.hall[best]), v, best)
        return q[best > 0], best[best > 0]

    def within(self, kinds, dy=0):
        """The blocks of a kind that stand in a place themselves, or `dy` under it."""
        q = np.argwhere(self.w.among(kinds))
        v = self.at(q[:, 0], q[:, 1] + dy, q[:, 2])
        return q[v > 0], v[v > 0]

    def value(self, owner, surface):
        return np.array([w.get(surface, "") if isinstance(w.get(surface, ""), str) else "" for w in self.want], object)[owner]

    def paint(self, cells, wanted, surface):
        for name in sorted(set(wanted) - {""}):
            q = cells[wanted == name]
            self.w.turn(q, name)
            self.tally[surface] += len(q)

    # -- patterns ------------------------------------------------------------
    def runs(self, cells, owner):
        """For cells of a floor or a ceiling: how far their place goes on along x and along z, and where in it they are."""
        index = {tuple(c): i for i, c in enumerate(cells.tolist())}
        long, place = np.zeros((len(cells), 2), int), np.zeros((len(cells), 2), int)
        for axis, step in enumerate(((1, 0, 0), (0, 0, 1))):
            for (x, y, z), i in index.items():
                before = index.get((x - step[0], y, z - step[2]))
                if before is not None and self.hall[owner[before]] == self.hall[owner[i]]:
                    continue
                run, at = [], (x, y, z)
                while at in index and self.hall[owner[index[at]]] == self.hall[owner[i]]:
                    run.append(index[at])
                    at = at[0] + step[0], y, at[2] + step[2]
                long[run, axis], place[run, axis] = len(run), np.arange(len(run))
        return long, place

    def bands(self, cells, owner, wanted, surface):
        """`band`: a strip of another block across the way every few blocks. `runner`: one down the
        middle of it. `border`: along the walls. All as [block, every]."""
        name = {"floor": ("band", "border"), "ceiling": ("runner",)}[surface]
        rules = [{s: w[s] for s in name if s in w} for w in self.want]
        busy = np.array([bool(r) for r in rules])[owner]
        if not busy.any():
            return wanted
        long, place = self.runs(cells, owner)
        have = {tuple(c) for c in cells.tolist()}
        for i in np.flatnonzero(busy):
            rule, along = rules[owner[i]], int(long[i, 1] > long[i, 0])        # 0: the way goes along x
            x, y, z = cells[i].tolist()
            if "band" in rule and long[i, along] > 5 and (x, z)[along] % rule["band"][1] == 0:
                wanted[i] = rule["band"][0]
            if "border" in rule and any((x + a, y, z + b) not in have for a, b in SIDES):
                wanted[i] = rule["border"][0]
            if "runner" in rule and long[i, 1 - along] > 2 and place[i, 1 - along] == (long[i, 1 - along] - 1) // 2 \
                    and (x, z)[along] % rule["runner"][1]:
                wanted[i] = rule["runner"][0]
        return wanted

    # -- the surfaces --------------------------------------------------------
    def run(self):
        w = self.w
        floors, walls, glass = w.among(FLOOR), w.among(WALL | {"light_gray_concrete"}), w.among(GLASS)
        # All found first: one block's new material must not hide it from the next question.
        q = np.argwhere(floors | walls)
        q = q[q[:, 1] > 1]
        under, over = self.at(q[:, 0], q[:, 1] - 1, q[:, 2]), self.at(q[:, 0], q[:, 1] + 1, q[:, 2])
        lid = (under > 0) & (over == 0)
        ceiling = q[lid], under[lid]
        door, near = self.within(DOOR)                       # both halves of a door are one door
        upper = np.array(["half=upper" in n for n in w.names])[w.block[tuple(door.T)]]
        leaf = {(x, y - int(u), z): o for (x, y, z), u, o in zip(door.tolist(), upper, near)}
        door = np.array([(x, y + k, z) for x, y, z in leaf for k in (0, 1)])
        near = np.repeat(list(leaf.values()), 2)
        jobs = dict(floor=self.within(FLOOR, 1), ceiling=ceiling, door=(door, near), stairs=self.within(STEPS),
                    slab=self.within(SLABS), landing=self.within(LANDING, 1), rail=self.within(RAIL))
        wall, sees = self.beside(WALL)
        accents = self.between(wall, sees)
        lintels = np.argwhere(w.among(WALL)[:, 1:] & w.among(DOOR)[:, :-1]) + (0, 1, 0)
        frames, seen = self.beside(GLASS)
        ends = [self.at(frames[:, 0] + a, frames[:, 1], frames[:, 2] + b) > 0 for a, b in SIDES]
        inner = (ends[0] & ends[1]) | (ends[2] & ends[3])
        post = inner & (np.where(ends[0] & ends[1], frames[:, 2], frames[:, 0]) % 3 == 0)
        # A pier is a bit of outside wall one or two blocks wide with a window on both sides.
        stone, by = self.beside(WALL | {"light_gray_concrete"})
        near = [np.zeros(len(stone), bool) for _ in SIDES]
        for k in (1, 2):
            for i, (a, b) in enumerate(SIDES):
                near[i] |= glass[np.clip(stone[:, 0] + k * a, 0, glass.shape[0] - 1), stone[:, 1], np.clip(stone[:, 2] + k * b, 0, glass.shape[2] - 1)]
        pier = (near[0] & near[1]) | (near[2] & near[3])
        spots = {tuple(c[[0, 2]]): o for c, o in zip(stone[pier], by[pier])}
        tall = np.array([spots.get((x, z), 0) for x, _, z in stone.tolist()])      # and all of its height

        for surface, (cells, owner) in jobs.items():
            wanted = self.value(owner, surface)
            if surface in ("floor", "ceiling"):
                wanted = self.bands(cells, owner, wanted, surface)
            if surface == "rail":
                self.screens(cells, owner)
            self.paint(cells, wanted, surface)
        self.paint(wall, self.value(sees, "wall"), "wall")
        self.paint(stone[tall > 0], self.value(tall[tall > 0], "pier"), "pier")
        for cells, names, what in accents:
            self.paint(cells, names, what)
        self.paint(lintels, self.value(self.at(lintels[:, 0], lintels[:, 1] - 1, lintels[:, 2]), "lintel"), "lintel")
        self.paint(frames[post], self.value(seen[post], "frame"), "frame")
        self.trees()
        return dict(self.tally)

    def between(self, wall, sees):
        """Rules for the wall between a hallway and certain rooms: its colour, `low` for its lower
        part (lockers), `window` for framed windows in it."""
        out = []
        for rule in self.rules:
            if "between" not in rule and "across" not in rule:
                continue
            rooms = np.array([bool(k) and k[3] in rule.get("between", rule.get("across")) and k[1] in rule.get("storey", [k[1]]) for k in self.known])
            hall = np.array([bool(k) and k[2] in HALL and k[1] in rule.get("storey", [k[1]]) for k in self.known])
            hit, along = np.zeros(len(wall), bool), np.zeros(len(wall), int)
            for a, b in SIDES:
                front = hall[self.at(wall[:, 0] + a, wall[:, 1], wall[:, 2] + b)]
                back = np.zeros(len(wall), bool)
                for k in (1, 2, 3):
                    back |= rooms[self.at(wall[:, 0] - k * a, wall[:, 1], wall[:, 2] - k * b)]
                along = np.where(front & back & ~hit, np.where(a, wall[:, 2], wall[:, 0]), along)
                hit |= front & back
            if "across" in rule:                       # the other side of the same hallway
                these, hit = {tuple(c) for c in wall[hit].tolist()}, np.zeros(len(wall), bool)
                for a, b in SIDES:
                    open_ = np.ones(len(wall), bool)
                    for k in range(1, 8):
                        at = wall + (k * a, 0, k * b)
                        hit |= open_ & (k > 2) & np.array([tuple(c) in these for c in at.tolist()])
                        open_ &= hall[self.at(*at.T)]
            q, along = wall[hit], along[hit]
            if not len(q):
                raise SystemExit(f"materials.json: no wall for {rule['name']!r}")
            y0 = np.array([0 if k is None else k[4] for k in self.known])[sees[hit]]
            up, names = q[:, 1] - y0, np.full(len(q), rule.get("wall", ""), object)
            if "low" in rule:
                names[up < 2] = rule["low"]
            if "window" in rule:
                cells = {tuple(c) for c in q.tolist()}
                whole = np.array([all((x + a, y + d, z + b) in cells for a, b in (SIDES[:2] if (x + 1, y, z) in cells or (x - 1, y, z) in cells else SIDES[2:])
                                      for d in (0,)) for x, y, z in q.tolist()], bool)
                names[(up == 1) & (along % 4 != 0) & whole] = "minecraft:glass"
                names[(up == 1) & (along % 4 == 0) & whole] = rule["window"]
            out.append((q, names, "accent"))
        return out

    def screens(self, cells, owner):
        """`screen`: glass from floor to ceiling, in posts, where the plan has only a rail on this floor."""
        level = np.array([0 if k is None else k[4] for k in self.known])[owner]
        names = self.value(owner, "screen")
        posts = 0
        for (x, y, z), post in zip(cells[(cells[:, 1] == level) & (names != "")].tolist(), names[(cells[:, 1] == level) & (names != "")]):
            for k in range(1, 4):
                if self.w.block[x, y + k, z]:
                    break
                self.w.add((x, y + k, z), post if (x + z) % 3 == 0 else "minecraft:glass")
                posts += 1
        self.tally["screen"] += posts

    def trees(self):
        """`column`: a pillar that stands free. `tree`: one that branches out under a high roof."""
        w = self.w
        kinds = w.among(WALL | {"light_gray_concrete"})
        for i, rule in enumerate(self.want):
            what = rule.get("tree") or rule.get("column")
            if not what:
                continue
            y = self.known[i][4]
            slab = kinds[:, y] & kinds[:, y + 1]
            label, n = ndimage.label(slab)
            for j, box in enumerate(ndimage.find_objects(label), 1):
                q = np.argwhere(label[box] == j) + [s.start for s in box]
                if len(q) > 4:
                    continue
                round_ = {(x + a, z + b) for x, z in q.tolist() for a, b in SIDES} - {tuple(c) for c in q.tolist()}
                seen = np.array([self.here[x, y, z] for x, z in round_])
                if (seen > 0).mean() < 0.7 or (seen == i).mean() < 0.4:      # a stub of wall, or in a room
                    continue
                top = y
                while all(kinds[x, top, z] for x, z in q.tolist()):
                    top += 1
                w.turn([(x, k, z) for x, z in q.tolist() for k in range(y, top)], what)
                self.tally["column"] += 1
                if top - y < 7 or "tree" not in rule:
                    continue
                x, z = q[0]
                for k, (a, b) in ((k, s) for k in (1, 2) for s in SIDES):
                    at = x + k * a, top - 4 + k, z + k * b
                    if not w.block[at] and not w.block[at[0], at[1] - 1, at[2]]:
                        w.add(at, rule["tree"])


def open_air(world, here):
    """What the sky reaches, and no place of the plan."""
    air = np.array([k == 0 or audit.kind_of(b)[0] in (audit.AIR, audit.RAIL) for k, b in enumerate(world.names)])[world.block] & (here == 0)
    label, _ = ndimage.label(air)
    top = label[:, -1][label[:, -1] > 0]                               # up here is sky, and here and there a tree
    return label == np.bincount(top).argmax()


def inner(world, rooms, measured=None):
    """The walls of a room that are the building's outside wall, but not its face: with earth, another
    wall or a floor of the building behind them. Nobody sees them from outside, so they are the room's own."""
    pad = np.pad(open_air(world, rooms.here), 1)
    shown = np.any([np.roll(pad, s, a)[1:-1, 1:-1, 1:-1] for a in range(3) for s in (-1, 1)], 0)
    cells, owner = rooms.beside({"light_gray_concrete"})
    ok = ~shown[tuple(cells.T)]
    if measured is not None:                                           # what halls.py knows better
        ok &= ~measured[tuple(cells.T)]
    cells, wanted = cells[ok], rooms.value(owner[ok], "wall")
    wanted[wanted == ""] = "minecraft:white_concrete"                  # as a plain wall indoors
    for name in sorted(set(wanted)):
        world.turn(cells[wanted == name], name)
    return {"inner wall": len(cells)}


def outside(world, here, lo, path):
    """The outside of the walls, and the roofs, as PGMaps has them from photos: brick, panels, siding.

    A block is one material all round, so the outside also shows on the inner face of an outside wall (not where
    something stands behind it: see `inner`).
    What a rule of materials.json has painted, a pier or a wall that a room shares, keeps that."""
    if not path.exists():
        return {}
    d = np.load(path)
    rules, heights, codes, plan = json.loads(str(d["outside"])), json.loads(str(d["heights"])), list(d["codes"]), d["plan"]
    walls = world.among(WALL | {"light_gray_concrete"})
    air = open_air(world, here)
    pad = np.pad(air, 1)
    beside = {s: pad[1 + s[0]:pad.shape[0] - 1 + s[0], 1:-1, 1 + s[1]:pad.shape[2] - 1 + s[1]] & walls for s in SIDES}
    over = pad[1:-1, 2:, 1:-1]
    q = np.argwhere(np.any(list(beside.values()), 0) | walls & over)
    x, z = q[:, 0] + lo[0], q[:, 2] + lo[2]
    ok = (x < plan.shape[2]) & (z < plan.shape[1])
    q, x, z = q[ok], x[ok], z[ok]
    code, px, pz = plan[:, z, x]
    ok = ~np.isnan(code)
    q, code, px, pz = q[ok], code[ok].astype(int), px[ok], pz[ok]
    side = np.any([b[tuple(q.T)] for b in beside.values()], 0)
    top = over[tuple(q.T)]
    seen = np.zeros(len(q), bool)                                     # from indoors: also a room's wall or its ceiling
    for a, b, c in ((1, 0, 0), (-1, 0, 0), (0, 0, 1), (0, 0, -1), (0, -1, 0)):
        at = np.clip(q + (a, b, c), 0, np.array(here.shape) - 1)
        seen |= here[tuple(at.T)] > 0
    kind = np.where(side & top, "edge", np.where(side, "wall", "roof")).astype(object)
    white = world.among(WALL)[tuple(q.T)]
    wanted, taken = np.full(len(q), "", object), white & seen | (kind == "roof") & seen
    for i, name in enumerate(codes):
        mine = code == i
        up, y = np.array(heights[name], float).T
        order = np.argsort(y, kind="stable")
        up, y = np.maximum.accumulate(up[order]), y[order]
        level = q[:, 1] + lo[1] + .5
        h = np.interp(level, y, up) + np.maximum(level - y[-1], 0) + np.minimum(level - y[0], 0)
        for b in (b for b in rules if b["model"] == name):
            own = mine & ~taken & (shells.covers(b["outline"], px, pz) if b["outline"] else True)
            for p in b["parts"]:
                hit = own & (wanted == "") & np.isin(kind, p["on"]) & (h >= p.get("from", -99)) & (h < p.get("to", 999))
                if "area" in p:
                    hit &= shells.covers(p["area"], px, pz)
                wanted[hit] = p["material"]
            for k, v in b["faces"].items():
                wanted[own & (wanted == "") & (kind == k)] = v
            taken = taken | own
    # Windows are glass already: a wall that PGMaps has as glass stays a wall, in the frame's grey.
    wanted[np.array(["glass" in w for w in wanted])] = ""
    for name in sorted(set(wanted) - {""}):
        world.turn(q[wanted == name], name)
    return {k: int(((wanted != "") & (kind == k)).sum()) for k in ("wall", "edge", "roof")}


def main():
    out = Path(sys.argv[1])
    under.undo(out)
    places = json.loads((out / "places.json").read_text())
    world = World(out / "base.csv", places)
    if (out / "plain.csv").exists():          # run again without a new build: first back to the plain blocks
        with open(out / "plain.csv", newline="") as fh:
            for x, y, z, now, plain in list(csv.reader(fh))[1:]:
                q = tuple((np.array([int(x), int(y), int(z)]) - world.lo).tolist())
                if not now and not world.block[q]:                      # taken away
                    world.add(q, plain)
                elif bare(world.names[world.block[q]]) == now:
                    world.block[q] = world.id(state(world.names[world.block[q]], plain)) if plain else 0
        world.settle()
    was = world.block.copy()
    away = canopies.away(world, out / "plan.npz")            # they are no ceiling, and have their own materials
    rules, stairs = json.loads(RULES.read_text()), json.loads((out / "stairs.json").read_text())["stairs"]
    rooms = Finish(world, places, rules)
    tally = rooms.run()
    guess = world.block.copy()
    tally |= halls.dress(world, rooms, was, places, stairs, out, rules.get("measured"))
    measured = world.block != guess
    tally |= {f"outside {k}": n for k, n in outside(world, rooms.here, world.lo, out / "plan.npz").items()} | inner(world, rooms, measured)
    world.block[away] = was[away]
    for f in ("base.csv", "blocks.csv"):
        world.write(out / f)
    # What each block is, whatever it is made of now: the plan pictures are drawn from this.
    q = np.argwhere(world.block != was)
    with open(out / "plain.csv", "w", newline="") as fh:
        rows = csv.writer(fh)
        rows.writerow(["x", "y", "z", "now", "plain"])
        for (x, y, z), a, b in zip((q + world.lo).tolist(), world.block[tuple(q.T)].tolist(), was[tuple(q.T)].tolist()):
            a, b = world.names[a], world.names[b]
            rows.writerow([x, y, z, bare(a), bare(b) if b and a and state(a, bare(b)) == b else b])      # its state too, if that is lost
    print("materials", dict(sorted(tally.items())))


if __name__ == "__main__":
    main()
