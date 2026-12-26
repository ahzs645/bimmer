"""What PGMaps placed out of doors: street lights, shelters, two ramps and the loading bay of 03.

Used by grounds.py. `outdoor-pieces.json` and `loading-bay.json` give the place, the size and the
way each thing faces; here they become blocks:

* A thing takes whole blocks and stands square to the grid, at the place nearest to its own where
  nothing else stands. The ground under it is one level.
* `prepare` comes before the paths are graded: it says which cells are level (`pin`), which are
  floor and which are built on. A floor is a piece of path, so grounds.py joins it to the others.
* `build` comes after, and lays the blocks. The lights stand on the finished ground.
"""
from __future__ import annotations

import json

import numpy as np

import source

M = "minecraft:"
BIG = 10 ** 6
ROAD, PATH = 1, 2
AROUND = (("north", 0, -1), ("south", 0, 1), ("east", 1, 0), ("west", -1, 0))
THIN = ("_fence", "_bars", "_pane")
# Blocks to the lamp, blocks of arm before it, lamps, and whether it stands on a stone foot.
LIGHTS = dict(road=(10, 0, 1, False), roadDouble=(10, 0, 2, False), lot=(9, 0, 1, True), lotDouble=(10, 0, 2, True),
              mast=(17, 1, 4, True), lab=(7, 1, 1, False), davit=(9, 2, 1, False), short=(5, 0, 1, False),
              trail=(4, 0, 1, False), path=(3, 0, 0, False), globe=(5, 0, 0, False), lantern=(4, 0, 0, False))
POLE, FOOT, LAMP = "iron_bars", "stone_brick_wall", "sea_lantern"
RAILS = dict(teal="warped_fence", yellow="birch_fence", brown="spruce_fence", blue="warped_fence", grey="iron_bars")


def slab(name, half):
    """A slab whose top is `half` half blocks up: (which block above the ground, its state)."""
    return ((half - 1) // 2, f"{name}_slab[type=bottom,waterlogged=false]") if half % 2 else \
        (half // 2 - 1, f"{name}_slab[type=top,waterlogged=false]")


def lean(corners, u, v):
    """The height between four corners: behind left, behind right, ahead right, ahead left."""
    a, b, c, d = corners
    return (1 - u) * ((1 - v) * a + v * b) + u * ((1 - v) * d + v * c)


class Box:
    """Cells of a thing, `u` ahead and `v` to its right, on a grid of its own."""

    def __init__(self, at, ahead, long, wide):
        self.ahead, self.right = np.array(ahead), np.array((-ahead[1], ahead[0]))
        first = np.asarray(at) + self.ahead * (.5 - long / 2) + self.right * (.5 - wide / 2)
        self.first, self.long, self.wide = np.floor(first + 1e-6).astype(int), long, wide

    def cell(self, u, v):
        return tuple(int(k) for k in self.first + self.ahead * u + self.right * v)

    def all(self, grow=0):
        return [self.cell(u, v) for u in range(-grow, self.long + grow) for v in range(-grow, self.wide + grow)]


class Outdoors:
    def __init__(self, ground):
        self.g, page = ground, ground.root / source.PAGE
        read = lambda name: json.loads((page / name).read_text()) if (page / name).exists() else {}       # noqa: E731
        self.pieces, self.bay = read("outdoor-pieces.json"), read("loading-bay.json")
        self.blocks, self.ramps, self.used, self.report = {}, [], set(), {}
        self.has_bus = any(s["kind"] == "bus" for s in self.pieces.get("shelters", []))

    # -- places --------------------------------------------------------------
    def spot(self, lnglat):
        return self.g.to_cells(self.g.survey.local(*lnglat))

    def heading(self, lnglat, bearing):
        """A compass bearing at a place -> the nearest of the grid's four directions."""
        t = np.radians(bearing)
        there = lnglat[0] + 1e-4 * np.sin(t) / np.cos(np.radians(lnglat[1])), lnglat[1] + 1e-4 * np.cos(t)
        return self.snap(self.spot(there) - self.spot(lnglat))

    @staticmethod
    def snap(way):
        i = int(abs(way[1]) > abs(way[0]))
        return tuple(int(np.sign(way[i])) if k == i else 0 for k in (0, 1))

    def on_site(self, x, z):
        return 0 <= x < self.g.shape[1] and 0 <= z < self.g.shape[0]

    def free(self, cells, path=False):
        g = self.g
        return all(self.on_site(x, z) and g.soft[z, x] and not g.touch[z, x] and g.roof_over[z, x] == BIG and g.pin[z, x] == -BIG
                   and (g.kind[z, x] == 0 or path and g.kind[z, x] == PATH) and (x, z) not in self.used for x, z in cells)

    def box(self, at, ahead, long, wide, path=False, reach=7, more=None):
        """The free place nearest to `at`, or None."""
        steps = sorted((np.hypot(a, b), a, b) for a in range(-reach, reach + 1) for b in range(-reach, reach + 1))
        for _, a, b in steps:
            box = Box(np.asarray(at) + (a, b), ahead, long, wide)
            if self.free(box.all() + (more(box) if more else []), path):
                return box
        return None

    # -- what the grading has to know ----------------------------------------
    def level(self, cells, y=None):
        """These cells lie at one height: the middle one of the ground there. Returns where one stands."""
        x, z = np.array(cells).T
        y = int(np.rint(np.median(self.g.want[z, x]))) if y is None else y
        self.g.pin[z, x] = 2 * y
        self.used.update(cells)
        return y

    def floor(self, cells):
        for x, z in cells:
            self.g.kind[z, x] = PATH

    def solid(self, cells, y, name="stone_bricks"):
        """Built on: no ground and no path here, but a footing two blocks deep."""
        g = self.g
        for x, z in cells:
            g.soft[z, x] = g.touch[z, x] = False
            g.hard[z, x], g.kind[z, x] = True, 0
            self.used.add((x, z))
            for k in (1, 2):
                self.put(x, y - k, z, name)

    def put(self, x, y, z, name):
        self.blocks[x, y, z] = name

    # -- the things ----------------------------------------------------------
    def prepare(self):
        g = self.g
        done, off = [], []
        if self.bay:
            self.loading_bay()
        for r in self.pieces.get("ramps", []):
            if r["id"] != "building-03-dock-ramp":               # that one is part of the bay
                self.ramp(r)
        for s in self.pieces.get("shelters", []):
            make = getattr(self, s["kind"], None)
            (done if make and make(s, self.spot(s["at"]), self.heading(s["at"], s["toward"])) else off).append(s["id"])
        self.report.update(shelters=done, no_place=off)
        for x, z in self.used:
            g.keep_clear[max(z - 2, 0):z + 3, max(x - 2, 0):x + 3] = True

    def ramp(self, r):
        """A path with a rail on both sides, as high at its head as it was measured over its foot.
        The ground beside it is banked up to it."""
        g = self.g
        a, b = self.spot(r["foot"]), self.spot(r["head"])
        way = np.array(self.snap(b - a))
        long, wide = int(np.rint(abs((b - a) @ way))), max(int(np.rint(r["width"])), 2)
        box = Box((a + b) / 2, tuple(way), long + 2, wide)            # and a landing of two at the head
        box.first -= way * 0
        x, z = box.cell(0, 0)
        foot = 2 * int(np.rint(np.median([g.want[q[1], q[0]] for q in (box.cell(0, v) for v in range(wide))])))
        rise = max(int(np.rint(2 * r["rise"])), 1)
        half = [foot + min(int(np.ceil(rise * u / (long - 1) - 1e-9)) if u else 0, rise) for u in range(long + 2)]
        for u, h in enumerate(half):
            for v in range(-1, wide + 1):
                x, z = box.cell(u, v)
                if not g.soft[z, x]:
                    continue
                lane = 0 <= v < wide
                if lane:
                    g.kind[z, x], g.pin[z, x] = PATH, h
                    g.touch[z, x] = False
                elif g.kind[z, x] == 0:
                    g.pin[z, x] = 2 * ((h + 1) // 2)
                    self.put(x, (h + 1) // 2, z, RAILS[r.get("rail", "grey")])
                else:
                    continue
                self.used.add((x, z))
        cells = [(*box.cell(u, 0), h) for u, h in enumerate(half[:long])]
        self.ramps.append(dict(name=r["id"], storey="outdoors", cells=[(x, h // 2, z) for x, z, h in cells]))

    def roof(self, box, heights, name, y, walls=(), wall=None):
        """Slabs at `heights` (half blocks over the floor), and the walls filled up to them."""
        for (u, v), h in heights.items():
            x, z = box.cell(u, v)
            k, state = slab(name, h)
            if (u, v) in walls:
                for up in range(k):
                    if (x, y + up, z) not in self.blocks:
                        self.put(x, y + up, z, wall)
                state = state.replace("type=top", "type=double")
            self.put(x, y + k, z, state)

    def bus(self, s, at, ahead):
        """Timber and glass under a twisted roof: panes in front, boards behind, a bench along them."""
        long, wide = int(np.rint(s["length"])), int(np.rint(s["width"]))
        box = self.box(at, ahead, long, wide)
        if box is None:
            return False
        y = self.level(box.all())
        far, back = long - 2, wide - 2
        ring = {(u, v) for u in range(1, far + 1) for v in range(1, back + 1) if u in (1, far) or v in (1, back)}
        gaps = {(1, 2), (1, 3), (far - 1, 1), (far - 2, 1)}
        posts = {(1, 1), (5, 1), (far - 3, 1), (far, 1), (1, back), (far, back)} | ({(1, 4)} if back > 4 else set())
        self.solid([box.cell(*q) for q in ring - gaps], y)
        self.floor([box.cell(u, v) for u in range(1, far + 1) for v in range(1, back) if (u, v) not in ring - gaps])
        for u, v in ring - gaps:
            x, z = box.cell(u, v)
            for k in range(3):
                self.put(x, y + k, z, "stripped_spruce_log[axis=y]" if (u, v) in posts else "spruce_planks" if v == back else "glass_pane")
        heights = {(u, v): max(int(np.rint(2 * lean(s["corners"], (u + .5) / long, (v + .5) / wide))), 7) for u in range(long) for v in range(wide)}
        self.roof(box, heights, "smooth_quartz", y, ring - gaps, "spruce_planks")
        for u in range(3, far - 2):
            x, z = box.cell(u, back - 1)
            self.put(x, y, z, "spruce_slab[type=bottom,waterlogged=false]")
        x, z = box.cell(long // 2, 3)
        self.put(x, y + slab("", heights[long // 2, 3])[0] - 1, z, "lantern[hanging=true,waterlogged=false]")
        self.g.report["bus_shelter"] = [*box.cell(long // 2, 2)[:1], y, box.cell(long // 2, 2)[1]]
        return True

    def bike(self, s, at, ahead):
        """Two bays under smoked glass on green posts, open on the right, with lockers between them at some."""
        box = self.box(at, ahead, 7, 2)
        if box is None:
            return False
        y = self.level(box.all())
        self.solid([box.cell(u, 0) for u in (0, 1, 2, 4, 5, 6)] + [box.cell(u, 1) for u in (0, 2, 4, 6)], y)
        self.floor([box.cell(u, 1) for u in (1, 5)])
        for u in (0, 1, 2, 4, 5, 6):
            for v in (0, 1):
                x, z = box.cell(u, v)
                for k in (0, 1) if u % 2 == 0 or v == 0 else ():
                    self.put(x, y + k, z, "warped_fence" if u not in (1, 5) else "gray_stained_glass_pane")
                self.put(x, y + 2, z, "gray_stained_glass")
        if s.get("lockers"):
            self.solid([box.cell(3, v) for v in (0, 1)], y)
            for v in (0, 1):
                x, z = box.cell(3, v)
                self.put(x, y, z, "green_terracotta")
        return True

    def hut(self, box, us, vs, heights, y, wall, roof):
        """Closed all round, and empty: nobody drew what is in it."""
        cells = {(u, v) for u in us for v in vs}
        ring = {(u, v) for u, v in cells if u in (min(us), max(us)) or v in (min(vs), max(vs))}
        self.solid([box.cell(*q) for q in cells], y)
        self.roof(box, {q: heights(*q) for q in cells}, roof, y, ring, wall)

    def shed(self, s, at, ahead, wall="spruce_planks", roof="polished_deepslate"):
        long, wide = (max(int(np.rint(s[k])), 3) for k in ("length", "width"))
        box = self.box(at, ahead, long, wide)
        if box is None:
            return False
        y = self.level(box.all())
        self.hut(box, range(long), range(wide), lambda u, v: int(np.rint(2 * lean(s["corners"], (u + .5) / long, (v + .5) / wide))), y, wall, roof)
        return True

    def trailer(self, s, at, ahead):
        return self.shed(s, at, ahead, "white_terracotta", "smooth_stone")

    def pavilion(self, s, at, ahead):
        """The garden's way in: a closed hut, a lower one behind it, and a deck ahead of it half a block up."""
        long, wide, deck = int(np.ceil(s["length"])), int(np.ceil(s["width"])), 5
        box = self.box(at, ahead, long, wide, more=lambda b: [b.cell(u, v) for v in range(wide) for u in (-1, *range(long, long + deck + 1))])
        if box is None:
            return False
        y = self.level([box.cell(u, v) for u in range(-1, long + deck + 1) for v in range(wide)])
        heights = lambda u, v: int(np.rint(2 * lean(s["corners"], (u + .5) / long, (v + .5) / wide)))                            # noqa: E731
        self.hut(box, range(long - 2), range(wide), heights, y, "gray_concrete", "polished_deepslate")
        self.hut(box, [-1], range(wide), lambda u, v: 6, y, "spruce_planks", "polished_deepslate")
        self.roof(box, {(u, v): heights(u, v) for u in (long - 2, long - 1) for v in range(wide)}, "polished_deepslate", y)
        middle = range(1, wide - 1)
        boards = [box.cell(u, v) for u in range(long - 2, long + deck) for v in middle]
        for x, z in boards:
            self.g.pin[z, x] += 1
            self.put(x, y - 1, z, "spruce_planks")
            self.put(x, y, z, "spruce_slab[type=bottom,waterlogged=false]")
        self.floor(boards)
        self.floor([box.cell(long + deck, v) for v in middle])
        for v in (0, wide - 1):
            x, z = box.cell(long - 1, v)
            for k in range(slab("", heights(long - 1, v))[0]):
                self.put(x, y + k, z, "spruce_fence")
            for u in (long - 2, *range(long, long + deck)):
                x, z = box.cell(u, v)
                self.put(x, y, z, "spruce_fence")
        return True

    def gazebo(self, s, at, ahead):
        """Eight sides, open, under a peaked roof."""
        size = int(np.rint(s["length"])) // 2 * 2 + 1
        r = size // 2
        box = self.box(at, ahead, size, size)
        if box is None:
            return False
        y = self.level(box.all())
        cells = {(u, v) for u in range(size) for v in range(size) if abs(u - r) + abs(v - r) <= r + 1}
        posts = {(u, v) for u, v in cells if {abs(u - r), abs(v - r)} == {r, 1}}
        self.solid([box.cell(*q) for q in posts], y)
        self.floor([box.cell(*q) for q in cells - posts])
        for q in posts:
            x, z = box.cell(*q)
            for k in range(3):
                self.put(x, y + k, z, "birch_fence")
        self.roof(box, {(u, v): 7 + min(r - max(abs(u - r), abs(v - r)), 2) for u, v in cells}, "polished_deepslate", y)
        return True

    def rotary(self, s, at, ahead):
        """Two tall columns through a roof that is lowest over them. The garden's walk goes on under it."""
        long, wide = int(np.rint(s["length"])), int(np.rint(s["width"]))
        box = self.box(at, ahead, long, wide, path=True, reach=3)
        if box is None:
            return False
        y = self.level(box.all())
        far, valley = long / 2, -long / 6
        top = lambda t: 5.2 + (.2 * (valley - t) / (valley + far) if t < valley else 1.2 * (t - valley) / (far - valley))       # noqa: E731
        heights = {(u, v): int(np.rint(2 * top(u + .5 - far))) for u in range(long) for v in range(wide)}
        self.roof(box, heights, "polished_deepslate", y)
        at_u = int(far + valley)
        for v in (int(wide / 2 - 2.2), int(wide / 2 + 2.2)):
            for u in range(long):
                x, z = box.cell(u, v)
                self.put(x, y + slab("", heights[u, v])[0] - 1, z, "stripped_spruce_log[axis={}]".format("x" if box.ahead[0] else "z"))
            x, z = box.cell(at_u, v)
            self.solid([(x, z)], y)
            for k in range(10):
                self.put(x, y + k, z, "stripped_spruce_log[axis=y]")
        return True

    def arbour(self, s, at, ahead):
        """Timbers on two feet of stone, over the walk."""
        box = self.box(at, ahead, 2, 4, path=True, reach=3)
        if box is None:
            return False
        y = self.level(box.all())
        self.solid([box.cell(u, v) for u in (0, 1) for v in (0, 3)], y)
        self.floor([box.cell(u, v) for u in (0, 1) for v in (1, 2)])
        for u in (0, 1):
            for v in range(4):
                x, z = box.cell(u, v)
                if v in (0, 3):
                    for k, name in enumerate(("cobblestone_wall", "spruce_fence", "spruce_fence")):
                        self.put(x, y + k, z, name)
                self.put(x, y + 3, z, "spruce_slab[type=bottom,waterlogged=false]")
        return True

    def sculpture(self, s, at, ahead):
        """A metal tree on a stone foot."""
        box = self.box(at, ahead, 1, 1)
        if box is None:
            return False
        y = self.level(box.all())
        (x, z), = box.all()
        self.solid([(x, z)], y)
        for k, name in enumerate(("cobblestone", "spruce_fence", "spruce_fence")):
            self.put(x, y + k, z, name)
        return True

    def loading_bay(self):
        """The yard of Distribution Services, two blocks under floor 1: a ramp along its north side, steps to the
        door between the docks, a wall between the ramp and the yard and one on the south. The canopy is the building's."""
        g, b = self.g, self.bay
        corner, along = np.array(b["corner"], float), np.array(b["along"], float)
        place = lambda a, out: g.to_cells(corner + along * a + np.array([along[1], -along[0]]) * out)                      # noqa: E731
        south, east = self.snap(place(10, 0) - place(0, 0)), self.snap(place(0, 10) - place(0, 0))
        flight = [r for r in self.pieces.get("ramps", []) if r["id"] == "building-03-dock-ramp"]
        if not flight:
            return
        drop = int(np.rint(flight[0]["rise"]))
        axis = int(south[1] != 0)
        row = lambda a: int(np.floor(place(a, -5)[axis])) * south[axis]                                             # noqa: E731
        first, last = row(.5), row(b["yard"]["along"][1] + .15)
        # Out from the wall: the first cell of ground in the row of the ramp.
        q = np.floor(place(.5, -4)).astype(int)
        while g.soft[q[1], q[0]]:
            q -= east
        wall = q
        deep = int(np.rint((place(0, b["yard"]["out"][0]) - wall - .5) @ np.array(east)))
        cell = lambda r, i: tuple(int(k) for k in wall + np.array(south) * (r - first) + np.array(east) * (i + 1))    # noqa: E731
        top, yard = g.level1, g.level1 - drop
        ramp, curb = [first, first + 1], first + 2
        long = int(np.rint(abs((self.spot(flight[0]["foot"]) - self.spot(flight[0]["head"])) @ np.array(east))))
        # The plan's own door between the docks; the steps come out of it.
        doors = [r for r in range(curb + 1, last) if g.touch[cell(r, 0)[1], cell(r, 0)[0]]]
        door = doors[0] if doors else None
        for r in range(first, last + 1):
            for i in range(deep):
                x, z = cell(r, i)
                g.block[yard - 3:top + 1, z, x] = np.where(g.lawn[g.block[yard - 3:top + 1, z, x]], 0, g.block[yard - 3:top + 1, z, x])
        half = {}
        for i in range(long):
            for r in ramp:
                half[r, i] = int(np.ceil(2 * drop * (1 - (i + .5) / long)))
        steps = [door - 1, door] if door else []
        for r in steps:
            for i in range(2 * drop):
                half[r, i] = 2 * drop - i
        for (r, i), h in half.items():
            x, z = cell(r, i)
            self.solid([(x, z)], yard, "smooth_stone")
            for k in range(h // 2):
                self.put(x, yard + k, z, "smooth_stone")
            if h % 2:
                self.put(x, yard + h // 2, z, "smooth_stone_slab[type=bottom,waterlogged=false]")
        for i in range(long):                             # between ramp and yard, waist high over the ramp
            x, z = cell(curb, i)
            self.solid([(x, z)], yard, "smooth_stone")
            for k in range((half[ramp[1], i] + 1) // 2 + 1):
                self.put(x, yard + k, z, "yellow_concrete" if i == long - 1 else "light_gray_concrete")
        reach = int(np.rint(9.1 - 2.5))
        for i in range(reach):                            # the wall on the south, up to the canopy
            x, z = cell(last, i)
            self.solid([(x, z)], yard, "smooth_stone")
            for k in range(drop + 4):
                self.put(x, yard + k, z, "light_gray_concrete")
        for r in ([steps[0] - 1, steps[1] + 1] if steps else []):          # a rail on both sides of the steps
            for i in range(2):
                x, z = cell(r, i)
                for k in range(drop + 1 - i):
                    self.put(x, yard + k, z, RAILS["yellow"])
        for r in range(first, last + 1):
            for i in range(deep):
                x, z = cell(r, i)
                if g.soft[z, x] and (r < last or i > reach):
                    g.kind[z, x], g.pin[z, x], g.touch[z, x] = ROAD, 2 * yard, False
                    self.used.add((x, z))
        # The gates: closed, in the wall as it stands.
        gates = [(ramp, 3)] + ([([door - 4, door - 3], 2), ([door + 1, door + 2], 2)] if door else [])
        for rows, tall in gates:
            for r in rows:
                x, z = cell(r, -1)
                for k in range(tall + 1):
                    if g.block[top + k, z, x] and not g.names[g.block[top + k, z, x]].endswith("]"):
                        self.put(x, top + k, z, "iron_block" if k < tall else "gray_concrete")
                if tall == 2 and g.block[top - 1, z, x]:
                    self.put(x, top - 1, z, "yellow_concrete")
        self.ramps.append(dict(name="building-03-dock-ramp", storey="outdoors", cells=[
            (cell(ramp[0], i)[0], yard + half.get((ramp[0], i), 0) // 2, cell(ramp[0], i)[1]) for i in range(long, -1, -1)]))
        self.report["loading_bay"] = [*cell(curb + 1, deep // 2)[:1], yard, cell(curb + 1, deep // 2)[1]]

    # -- laying it -------------------------------------------------------------
    def build(self):
        """The blocks, thin ones joined to what they touch. Then the lights."""
        g = self.g
        for (x, y, z), name in self.blocks.items():
            if name.endswith(THIN):
                name = self.joined(x, y, z, name)
            g.block[y, z, x] = g.id(M + name)
        self.lights()

    def joined(self, x, y, z, name):
        def meets(q):
            other = self.blocks.get(q, "")
            return other.endswith(THIN) or bool(other) and "[" not in other and "_wall" not in other or "_log" in other
        s = {n: str(meets((x + a, y, z + b))).lower() for n, a, b in AROUND}
        return f"{name}[" + ",".join(f"{k}={s[k]}" for k in ("east", "north", "south", "west")) + ",waterlogged=false]"

    def lights(self):
        """Each where it stands in life, or on the nearest free lawn; in a car park, between the cars."""
        g = self.g
        lawn = g.soft & (g.kind == 0) & ~g.touch & (g.roof_over == BIG) & ~g.keep_clear & (g.pin == -BIG)
        lot = g.soft & (g.kind == ROAD) & (g.pin == -BIG) & (g.roof_over == BIG) & ~g.bridge
        alone = "[east=false,north=false,south=false,waterlogged=false,west=false]"
        done, off, blocked = {}, 0, 0
        for s in self.pieces.get("lights", []):
            tall, arm, lamps, foot = LIGHTS[s["kind"]]
            at = self.spot(s["at"])
            c, r = np.floor(at).astype(int)
            if not (6 <= c < g.shape[1] - 6 and 6 <= r < g.shape[0] - 6 and g.valid[r, c]):
                off += 1
                continue
            best = None
            for z in range(r - 5, r + 6):
                for x in range(c - 5, c + 6):
                    far = np.hypot(x + .5 - at[0], z + .5 - at[1])
                    if lawn[z, x] or foot and lot[z, x]:
                        far += 2 * (not lawn[z, x])
                        if best is None or far < best[0]:
                            best = far, x, z
            if best is None:
                blocked += 1
                continue
            _, x, z = best
            if any(np.hypot(x - a, z - b) < 3 for a, b in g.lamps):          # the courtyard's list has it too
                continue
            y = int(g.standing(z, x)) + int(g.kind[z, x] > 0 and g.half[z, x] % 2)
            if y > g.standing(z, x):                                           # on a half block, a whole one
                g.block[y - 1, z, x] = g.id(M + "smooth_stone")
            for k in range(tall):
                g.block[y + k, z, x] = g.id(M + FOOT + "[east=none,north=none,south=none,up=true,waterlogged=false,west=none]"
                                            if foot and k == 0 else M + POLE + alone)
            if not lamps:
                spots = [(x, z)]
            else:
                a, b = self.heading(s["at"], s["toward"])
                ways = [(a, b), (-a, -b), (-b, a), (b, -a)][:lamps]
                spots = [(x + a * (arm + 1), z + b * (arm + 1)) for a, b in ways]
                level = "east=true,north=false,south=false,waterlogged=false,west=true" if a else \
                    "east=false,north=true,south=true,waterlogged=false,west=false"
                if lamps == 4:
                    level = "east=true,north=true,south=true,waterlogged=false,west=true"
                g.block[y + tall, z, x] = g.id(f"{M}{POLE}[{level}]")
                for a, b in ways:
                    for k in range(1, arm + 1):
                        here = "east=true,north=false,south=false,waterlogged=false,west=true" if a else \
                            "east=false,north=true,south=true,waterlogged=false,west=false"
                        if not g.block[y + tall, z + b * k, x + a * k]:
                            g.block[y + tall, z + b * k, x + a * k] = g.id(f"{M}{POLE}[{here}]")
            for a, b in spots:
                if not g.block[y + tall, b, a]:
                    g.block[y + tall, b, a] = g.id(M + LAMP)
                g.air[y + tall - 1:y + tall + 2, b - 1:b + 2, a - 1:a + 2] = True         # no leaves round the lamp
            g.keep_clear[z - 2:z + 3, x - 2:x + 3] = True
            lawn[z - 1:z + 2, x - 1:x + 2] = lot[z - 1:z + 2, x - 1:x + 2] = False
            g.lamps.append((x, z))
            done[s["kind"]] = done.get(s["kind"], 0) + 1
        self.report["lights"] = dict(done, off_the_map=off, no_room=blocked)
