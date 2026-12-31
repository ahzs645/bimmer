"""What PGMaps placed out of doors: street lights, shelters, steps, ramps, garden bridges, fences,
the loading bay of 03, and small things from flag poles to hydrants.

Used by grounds.py. `outdoor-pieces.json`, `loading-bay.json` and the files in `THINGS` give the place,
the size and the way each thing faces; here they become blocks:

* A thing takes whole blocks and stands square to the grid, at the place nearest to its own where
  nothing else stands. The ground under it is one level.
* `prepare` comes before the paths are graded: it says which cells are level (`pin`), which are
  floor and which are built on. A floor is a piece of path, so grounds.py joins it to the others.
* `build` comes after, and lays the blocks. The lights stand on the finished ground.
"""
from __future__ import annotations

import json

import numpy as np
import shapely as sh

import shells
import source
from drawn import GRAVEL, POND, covers_cells

M = "minecraft:"
BIG = 10 ** 6
ROAD, PATH = 1, 2
AROUND = (("north", 0, -1), ("south", 0, 1), ("east", 1, 0), ("west", -1, 0))
THIN = ("_fence", "_bars", "_pane")
STEP = 0.15            # metres a step, as PGMaps takes it: it has counted the steps and not measured them
REACH = 8              # how far a flight may go from its own place, in blocks
# Blocks to the lamp, blocks of arm before it, lamps, and whether it stands on a stone foot.
LIGHTS = dict(road=(10, 0, 1, False), roadDouble=(10, 0, 2, False), lot=(9, 0, 1, True), lotDouble=(10, 0, 2, True),
              mast=(17, 1, 4, True), lab=(7, 1, 1, False), davit=(9, 2, 1, False), short=(5, 0, 1, False),
              trail=(4, 0, 1, False), tall=(12, 0, 1, False), tallDouble=(12, 0, 2, False), path=(3, 0, 0, False), globe=(5, 0, 0, False), lantern=(4, 0, 0, False))
POLE, FOOT, LAMP = "iron_bars", "stone_brick_wall", "sea_lantern"
RAILS = dict(teal="warped_fence", yellow="birch_fence", brown="spruce_fence", blue="warped_fence", grey="iron_bars", black="iron_bars")
THINGS = dict(scenery="campus-scenery.json", gardens="campus-gardens.json", seats="outdoor-seats.json", closed="closed-areas.json", marks="campus-marks.json")
FLAGS = dict(canada=("red_wool", "white_wool", "red_wool"), blue=("blue_wool",) * 3, red=("red_wool",) * 3, green=("green_wool",) * 3)
LEAVES = "oak_leaves[distance=1,persistent=true,waterlogged=false]"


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
        self.things = {k: read(f) for k, f in THINGS.items()}
        self.blocks, self.ramps, self.used, self.report = {}, [], set(), {}
        self.shells, self.rims, self.ends, self.at = [], {}, [], {}     # turned buildings, rails of decks, landings of steps, how far each head went
        self.closed, self.lanes, self.steps = set(), set(), set()      # cells with a rail, on a flight or a ramp, and on steps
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
        shelters, stairs = self.pieces.get("shelters", []), self.pieces.get("stairs", [])
        in_bay = [r["id"] for r in stairs if self.used and min(np.hypot(x + .5 - p[0], z + .5 - p[1]) for p in [self.spot(r["foot"])] for x, z in self.used) < 1.5]

        def shelter(s):
            make = getattr(self, s["kind"], None)
            (done if make and make(s, self.spot(s["at"]), self.heading(s["at"], s["toward"])) else off).append(s["id"])
        first = [s for s in shelters if s["kind"] == "pavilion"]     # its deck is what some steps go up to
        for s in first:
            shelter(s)
        self.shells, self.guarded = self.fronts(), np.zeros(g.shape, bool)
        flights, own = {}, []
        pieces = [*stairs, *(r for r in self.pieces.get("ramps", []) if r["id"] != "building-03-dock-ramp")]        # that one is in the bay
        # Those that are at their own place come first, then those that move with a building, and each after the one it goes on from.
        after = {r["id"]: q for r in pieces for q in pieces if q is not r and np.hypot(*(self.spot(q["head"]) - self.spot(r["foot"]))) < 2.5}
        deep = lambda r, n=0: deep(after[r["id"]], n + 1) if r["id"] in after and n < 9 else n                                   # noqa: E731
        for r in sorted(pieces, key=lambda r: (deep(r), self.turned(r) is not None, "steps" not in r)):
            if r["id"] in in_bay or self.by_the_building(r):
                own.append(r["id"])
            else:
                flights[r["id"]] = self.flight(r, self.at.get(after.get(r["id"], r)["id"]))
        self.report["flights"] = [k for k, why in flights.items() if not why]
        self.report["flights_of_a_building"] = own
        self.report["flights_without_a_place"] = {k: why for k, why in flights.items() if why}
        self.report["bridges"] = [r["id"] for r in self.pieces.get("bridges", []) if self.bridge(r)]
        for s in shelters:
            if s not in first:
                shelter(s)
        self.report.update(shelters=done, no_place=off)
        for x, z in self.used:
            g.keep_clear[max(z - 2, 0):z + 3, max(x - 2, 0):x + 3] = True

    # -- steps and ramps ---------------------------------------------------------
    def fronts(self):
        """The buildings that shells.py turns square to the grid: [(outline in metres, metres -> cells, turned with it)]"""
        g, page, out = self.g, self.g.root / source.PAGE, []
        if not (page / "outside").is_dir():
            return out
        blocks = shells.Blocks(page, g.keep)
        for groups in shells.groups_of(page).values():
            for some in shells.separate(groups):
                s = shells.Shell(some, g.to_cells, blocks, g.floor1, g.scale)
                hull = sh.union_all([sh.MultiPoint(shells.spots(q)).convex_hull for q in some])
                c, d = np.cos(s.turn), np.sin(s.turn)
                out.append((hull, lambda p, s=s, r=np.array([[c, d], [-d, c]]): s.middle + (np.asarray(p) - s.o) @ r))
        return out

    def turned(self, r):
        """Foot and head of a flight at a building that was turned square: they turn and move with it. Else None."""
        if self.shells:
            at = [np.array(self.g.survey.local(*r[k])) for k in ("foot", "head")]
            near, k = min((hull.distance(sh.Point(p)), k) for k, (hull, _) in enumerate(self.shells) for p in at)
            if near < 1:
                return [self.shells[k][1](p) for p in at]
        return None

    def lines(self, r, moved):
        """Where a flight may lie: [(foot, head, what that costs)]. Square to the grid is better, unless that turns it far."""
        a, b, by = self.spot(r["foot"]), self.spot(r["head"]), self.turned(r)
        ways, out = ([(*by, 0.0)] if by else []) + [(a, b, 3.0 * bool(by))], []
        if moved is not None:                                 # it goes on from another one: where that one ended
            ways = [(a + moved, b + moved, 0.0)]
        for a, b, cost in ways:
            long, way = np.hypot(*(b - a)), np.array(self.snap(b - a))
            turn = np.degrees(np.arccos(min((b - a) @ way / long, 1)))
            out.append(((a + b) / 2 - way * long / 2, (a + b) / 2 + way * long / 2, cost + turn / 12))
            if turn > 5:
                out.append((a, b, cost + 2.5))
        return sorted(out, key=lambda q: q[2])

    @staticmethod
    def climb(r, rise, long):
        """Half blocks over the foot, `s` blocks from it. The landings are where they are in life, if that leaves the
        steps between them room enough."""
        marks = r.get("landing") or []
        x, y = [0.0], [0.0]
        for q in marks if isinstance(marks, list) else [marks]:
            x, y = x + [q["from"] * long, q["to"] * long], y + [rise * q["after"] / r["steps"]] * 2
        x, y = np.array(x + [long]), np.array(y + [rise], float)
        if (np.diff(y) > np.diff(x) + 1e-6).any():
            x, y = np.array([0, long]), np.array([0, rise])
        return lambda s: np.floor(np.interp(s, x, y) + .5).astype(int)

    def place(self, r, a, b, wide, counted, short, on_from):
        """A flight from a to b as cells and their heights, or why it cannot be there."""
        g = self.g
        long, way = np.hypot(*(b - a)), (b - a) / np.hypot(*(b - a))
        if np.abs(way).max() > .999:                           # square to the grid: whole rows of whole blocks
            axis = int(abs(way[1]) > .5)
            long, a, way = max(np.rint(long), 1), a.copy(), np.rint(way)
            a[axis], a[1 - axis] = np.rint(a[axis]), np.rint(a[1 - axis] - wide / 2) + wide / 2
            b = a + way * long
        for _ in range(2):                                    # the second time as long as its climb needs
            c = (a + b) / 2
            half = int(long / 2 + wide / 2 + 6)
            z, x = np.mgrid[int(c[1]) - half:int(c[1]) + half + 1, int(c[0]) - half:int(c[0]) + half + 1].reshape(2, -1)
            dx, dz = x + .5 - a[0], z + .5 - a[1]
            s, off = dx * way[0] + dz * way[1], dz * way[0] - dx * way[1]
            on = np.abs(off) <= wide / 2 + .05
            fixed = np.where(g.pin[z, x] > -BIG, g.pin[z, x], np.where(g.touch[z, x], g.meet[z, x], -BIG))
            ends, levels = [], []
            for t in (-s, s - long):                          # a level landing at each end, two deep where there is room
                near, far = on & (t > 0) & (t <= 1), on & (t > 1) & (t <= 2)
                if not near.any() or not g.soft[z[near], x[near]].all():
                    return "a wall at its " + ("foot" if not ends else "head")
                held = np.unique(fixed[near][fixed[near] > -BIG])
                if len(held) > 1:
                    return "two heights at one end"
                if len(held) == 0 or len(np.unique(fixed[far])) == 1 and fixed[far][0] == held[0]:
                    near |= far if g.soft[z[far], x[far]].all() and np.isin(fixed[far], (-BIG, *held)).all() else False
                ends.append(near)
                levels.append((int(held[0]) if len(held) else int(np.rint(2 * np.median(g.want[z[near], x[near]]))), bool(len(held))))
            (low, foot_held), (high, head_held) = levels
            ground = high - low
            rise = ground if foot_held and head_held else max(counted, ground)
            if rise < 1:
                return "the wrong way up"
            if not foot_held:
                low = high - rise if head_held else (low + high - rise + 1) // 2
            goal = float(rise) if short else max(long, rise)
            if goal == long:
                break
            if on_from:                                       # steeper than a half in life: it is longer here
                b = a + way * goal
            a, long = b - way * goal, goal
        if rise > long + 1e-6:
            return "too steep"
        lane = on & (s > 0) & (s <= long)
        h = np.where(ends[0], low, np.where(ends[1], low + rise, low + self.climb(r, rise, long)(np.clip(s, 0, long))))
        all_, zl, xl = lane | ends[0] | ends[1], z[lane], x[lane]
        if not (g.soft[zl, xl] & (fixed[lane] == -BIG)).all():
            return "a wall, a door or another thing in its way"
        if any(q in self.closed and q not in self.rims for q in zip(x[all_].tolist(), z[all_].tolist())):
            return "a rail in its way"
        if (2 * (g.roof_over[z[all_], x[all_]] - 3) < h[all_]).any():
            return "a roof too low over it"
        if (g.paint[zl, xl] == POND).any():
            return "water in its way"
        # What is held at a height close by must be within reach of it, by half a block a block, or have a rail before it.
        near = ~all_ & (fixed > -BIG) & (g.kind[z, x] > 0) & g.soft[z, x] & ~self.guarded[z, x]
        r_, c_ = np.nonzero(all_ & (fixed == -BIG))[0], np.nonzero(near & (on | (s < 0) | (s > long) | (np.abs(off) < wide / 2 + 1.1) | ("rail" not in r and "steps" in r)))[0]
        if len(r_) and len(c_) and (np.abs(h[r_][:, None] - fixed[c_]) > np.abs(x[r_][:, None] - x[c_]) + np.abs(z[r_][:, None] - z[c_])).any():
            return "another height too close by"
        along = (np.abs(off) > wide / 2 + .05) & (np.abs(off) < wide / 2 + 1.1) & (s >= 0) & (s <= long)
        rail = along & (off < 0 if "sides" in r else True) & ("rail" in r or "steps" not in r)
        beside = ~lane & (np.abs(off) < wide / 2 + 5) & (s >= 0) & (s <= long) & ~along
        cells = lambda m: [(int(p), int(q)) for p, q in zip(x[m], z[m])]                                       # noqa: E731
        return dict(b=b, ground=ground, half=dict(zip(cells(all_), h[all_].tolist())), lane=cells(lane), foot=cells(ends[0]), head=cells(ends[1]), beside=cells(beside),
                    rail=dict(zip(cells(rail), h[rail].tolist())),
                    cost=.5 * abs(counted - ground) + .3 * np.abs(2 * g.want[zl, xl] - h[lane]).mean() + 5 * (g.kind[zl, xl] == ROAD).mean())

    def goes_on(self, spot):
        """From both ends one gets to a walk, a door or the front of a building, without the steps themselves."""
        g, ours = self.g, {*spot["half"], *spot["rail"]}
        for end in (spot["foot"], spot["head"]):
            seen, now, level = set(end) | ours, list(end), spot["half"][end[0]]
            for far in range(1, 11):
                now = [q for q in dict.fromkeys((x + a, z + b) for x, z in now for _, a, b in AROUND) if q not in seen]
                if far == 1 and any(not g.soft[z, x] and g.other[z, x] for x, z in now) or any(g.touch[z, x] or g.pin[z, x] > -BIG and g.kind[z, x] for x, z in end):
                    break
                now = [(x, z) for x, z in now if g.soft[z, x] and (x, z) not in self.closed]
                seen.update(now)
                if any(g.kind[z, x] and abs(2 * g.want[z, x] - level) <= far + 1 for x, z in now):
                    break
            else:
                return False
        return True

    def flight(self, r, moved=None):
        """Steps, or a ramp, where PGMaps has them: by half blocks, two wide or wider, a level landing at both ends, and its
        rail. It goes to the nearest place that is free, that suits the ground, and from where a walk goes on at both ends.
        As many half blocks as its steps were counted, or as the ground climbs if that is more. Returns why not, or None."""
        g = self.g
        counted = max(int(np.rint(2 * r.get("rise", STEP * r.get("steps", 0)))), 1)
        wide, best, why = max(int(np.rint(r["width"])), 2), None, None
        true = 2 * (g.level1 + r["low"]) if "low" in r else None      # its foot in half blocks, where PGMaps gives it
        shifts = sorted((float(np.hypot(i, j)), i, j) for i in range(-REACH, REACH + 1) for j in range(-REACH, REACH + 1))
        for a, b, turned in self.lines(r, moved):
            if not all(self.on_site(*np.floor(p + d).astype(int)) for p in (a, b) for d in (-25, 25)):
                return "off the map"
            bank = 2 * float(np.subtract(*(g.want[int(p[1]), int(p[0])] for p in (b, a))))      # what the ground climbs at its own place
            for far, i, j in shifts:
                if best and turned + far >= best[0]:
                    break
                for short, slim in ((0, 0), (1, 0), (0, 1), (1, 1))[:4 if wide > 2 else 2]:
                    spot = self.place(r, a + (i, j), b + (i, j), 2 if slim else wide, counted, short, moved is not None)
                    if isinstance(spot, str):
                        why = why or spot
                        continue
                    if spot["ground"] < bank / 2 - 1:
                        why = why or "no such climb near by"
                        continue
                    cost = turned + far + short + slim + spot["cost"]
                    if true is not None:
                        x, z = spot["foot"][0]
                        off = abs(spot["half"][x, z] - true - 2 * (g.want[z, x] - g.true[z, x]))
                        if off > 2.5:
                            why = why or "ground at another height"
                            continue
                        cost += off
                    if (best is None or cost < best[0]) and self.goes_on(spot):
                        best = cost, far, spot, spot["b"] - self.spot(r["head"])
        if best is None:
            return why or "no walk near both its ends"
        _, far, spot, self.at[r["id"]] = best
        for (x, z), h in spot["half"].items():
            if (x, z) in self.rims:                           # through the rail of a deck
                self.blocks.pop((x, self.rims[x, z], z), None)
                self.closed.discard((x, z))
                self.put(x, h // 2 - 1, z, "spruce_planks")
            elif g.pin[z, x] > -BIG:
                continue
            g.kind[z, x], g.pin[z, x], g.paint[z, x] = PATH, h, 0
            self.used.add((x, z))
        walk = lambda x, z: g.soft[z, x] and g.pin[z, x] == -BIG and not g.touch[z, x] and g.kind[z, x] in (0, PATH) and not g.paint[z, x]      # noqa: E731
        for (x, z), h in spot["rail"].items():
            if walk(x, z):
                g.kind[z, x], g.pin[z, x] = 0, 2 * ((h + 1) // 2)
                self.put(x, (h + 1) // 2, z, RAILS[r.get("rail", "grey")])
                self.used.add((x, z))
                self.closed.add((x, z))
                self.guarded[max(z - 1, 0):z + 2, max(x - 1, 0):x + 2] = True
        for x, z in spot["beside"]:                           # a walk is as wide as its steps
            if walk(x, z):
                g.kind[z, x] = 0
        self.steps.update(spot["lane"] if "steps" in r else ())
        self.lanes.update(spot["lane"])
        self.ends += [(spot["foot"], spot["lane"]), (spot["head"], spot["lane"])]
        self.ramps.append(dict(name=r["id"], storey="outdoors", cells=[(x, spot["half"][x, z] // 2, z) for x, z in self.through(spot)]))
        if far:
            self.report.setdefault("flights_moved", {})[r["id"]] = round(far, 1)
        return None

    @staticmethod
    def through(spot):
        """From the landing at the foot to the one at the head, cell by cell."""
        before, now = {spot["foot"][0]: None}, [spot["foot"][0]]
        for q in now:
            for _, a, b in AROUND:
                p = q[0] + a, q[1] + b
                if p in spot["half"] and p not in before:
                    before[p] = q
                    now.append(p)
        out, q = [], next((q for q in reversed(now) if q in spot["head"]), None)
        while q:
            out.append(q)
            q = before[q]
        return out[::-1]

    def by_the_building(self, r):
        """A flight on the roof or a deck of a building with floor plans: its own steps may be there, as build.py made them."""
        part = getattr(self.g, "parts", {}).get("main")
        a, b = self.spot(r["foot"]), self.spot(r["head"])
        if part is None or any(self.g.soft[int(p[1]), int(p[0])] for p in (a, b)):
            return False
        at, first, y = a, None, self.g.true[int(a[1]), int(a[0])] - part.shift[1]        # where the survey has the ground there
        for _ in range(12):
            x, z = np.floor(at).astype(int) - part.shift[[0, 2]]
            if not (0 <= x < part.stands.shape[0] and 0 <= z < part.stands.shape[2]):
                return False
            up = np.flatnonzero(part.stands[x, :, z])
            up = up[np.abs(up - y) <= (2 if first is None else 1)]
            if not len(up):
                return False
            y = int(up[np.abs(up - y).argmin()]) if first is None else int(up.max())
            first = y if first is None else first
            if 2 * (y - first) >= np.rint(2 * r.get("rise", STEP * r.get("steps", 0))) > 0:
                return True
            at = at + self.snap(b - a)
        return False

    def strip(self, a, b, wide):
        """The cells along a line, any way it runs: [(x, z, how far along, how far from its middle)]"""
        way = (b - a) / np.hypot(*(b - a))
        long = float((b - a) @ way)
        x0, z0 = np.floor(np.minimum(a, b) - wide - 2).astype(int)
        x1, z1 = np.ceil(np.maximum(a, b) + wide + 2).astype(int)
        z, x = np.mgrid[z0:z1, x0:x1]
        dx, dz = x + .5 - a[0], z + .5 - a[1]
        s, off = dx * way[0] + dz * way[1], dz * way[0] - dx * way[1]
        on = (s > -.5) & (s < long + .5) & (np.abs(off) < wide / 2 + 1.1)
        return [(int(p), int(q), float(u), float(v)) for p, q, u, v in zip(x[on], z[on], s[on], off[on]) if self.on_site(p, q)], long

    def bridge(self, r):
        """A footbridge of planks: its deck rises to the middle by half blocks, and the ground goes on beside it."""
        g = self.g
        a, b = self.spot(r["from"]), self.spot(r["to"])
        wide = max(r["width"], 1.8)
        cells, long = self.strip(a, b, wide)
        lane = [(x, z, s) for x, z, s, off in cells if abs(off) <= wide / 2]
        if not all(g.soft[z, x] and g.pin[z, x] == -BIG and not g.touch[z, x] for x, z, _ in lane):
            for x, z, _ in lane:                              # a pond's bank is no reason against it
                if not g.soft[z, x] or g.touch[z, x]:
                    return False
        ends = [2 * np.median([g.want[z, x] for x, z, s in lane if near(s)]) for near in (lambda s: s < 1.5, lambda s: s > long - 1.5)]
        # Half a block a step, from either end: where the hump is steeper, it is a little lower.
        t = np.arange(int(np.ceil(long)) + 1) / max(int(np.ceil(long)), 1)
        rise = np.rint(ends[0] + (ends[1] - ends[0]) * t + 2 * r["rise"] * 4 * t * (1 - t)).astype(int)
        rise = (rise[None] + np.abs(np.subtract.outer(np.arange(len(t)), np.arange(len(t))))).min(1)
        deck = {(x, z): int(rise[int(np.clip(np.floor(s), 0, len(t) - 1))]) for x, z, s in lane}
        for (x, z), h in deck.items():
            g.kind[z, x], g.pin[z, x], g.paint[z, x] = PATH, h, 0
            self.used.add((x, z))
            self.put(x, h // 2 - 1, z, "spruce_planks")
            if h % 2:
                self.put(x, h // 2, z, "spruce_slab[type=bottom,waterlogged=false]")
        for x, z, s, off in cells:
            if (x, z) in deck or not 1 <= s <= long - 1 or not self.on_site(x, z) or g.kind[z, x] or not g.soft[z, x]:
                continue
            by = [deck[x + c, z + d] for _, c, d in AROUND if (x + c, z + d) in deck]
            if by:
                y = (max(by) + 1) // 2
                foot = min(int(np.rint(g.want[z, x])), y)
                self.solid([(x, z)], foot, "spruce_planks")
                for k in range(foot, y):
                    self.put(x, k, z, "spruce_planks")
                self.put(x, y, z, "spruce_fence")
        return True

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
        """The garden's way in: a closed hut, a lower one behind it, and a deck ahead of it half a block up, or a whole one if
        that many steps go up to it."""
        long, wide, deck = int(np.ceil(s["length"])), int(np.ceil(s["width"])), 5
        box = self.box(at, ahead, long, wide, more=lambda b: [b.cell(u, v) for v in range(wide) for u in (-1, *range(long, long + deck + 1))])
        if box is None:
            return False
        y = self.level([box.cell(u, v) for u in range(-1, long + deck + 1) for v in range(wide)])
        heights = lambda u, v: int(np.rint(2 * lean(s["corners"], (u + .5) / long, (v + .5) / wide)))                            # noqa: E731
        self.hut(box, range(long - 2), range(wide), heights, y, "gray_concrete", "polished_deepslate")
        self.hut(box, [-1], range(wide), lambda u, v: 6, y, "spruce_planks", "polished_deepslate")
        self.roof(box, {(u, v): heights(u, v) for u in (long - 2, long - 1) for v in range(wide)}, "polished_deepslate", y)
        up = max([1, *(min(int(np.rint(2 * STEP * r["steps"])), 2) for r in self.pieces.get("stairs", []) if np.hypot(*(self.spot(r["head"]) - at)) < long)])
        middle = range(1, wide - 1)
        boards = [box.cell(u, v) for u in range(long - 2, long + deck) for v in middle]
        for x, z in boards:
            self.g.pin[z, x] += up
            self.put(x, y - 1, z, "spruce_planks")
            self.put(x, y, z, "spruce_planks" if up > 1 else "spruce_slab[type=bottom,waterlogged=false]")
        self.floor(boards)
        front = [box.cell(long + deck, v) for v in middle]
        self.floor(front)
        for x, z in front:
            self.g.pin[z, x] += up - 1
        for v in (0, wide - 1):
            x, z = box.cell(long - 1, v)
            self.closed.add((x, z))
            for k in range(slab("", heights(long - 1, v))[0]):
                self.put(x, y + k, z, "spruce_fence")
            for u in (long - 2, *range(long, long + deck)):
                x, z = box.cell(u, v)
                self.put(x, y, z, "spruce_planks")
                self.put(x, y + up // 2, z, "spruce_fence")
                self.g.pin[z, x] += up
                self.closed.add((x, z))
                if u >= long:
                    self.rims[x, z] = y + up // 2
        return True

    def gazebo(self, s, at, ahead):
        """Eight sides, open, under a peaked roof."""
        size = int(np.rint(s["length"])) // 2 * 2 + 1
        r = size // 2
        box = self.box(at, ahead, size, size) or self.box(at, ahead, size, size, path=True, reach=3)      # on a gravel yard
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
        self.edges()
        for (x, y, z), name in self.blocks.items():
            if name.endswith(THIN):
                name = self.joined(x, y, z, name)
            g.block[y, z, x] = g.id(M + name)
        self.lights()
        self.small()
        self.fences()

    def edges(self):
        """A step with more than a block down beside it, now that the ground is made, and no rail there: an open iron trapdoor
        on its own edge, as build.py has them indoors. It takes no room from the steps nor from the way below."""
        g, n = self.g, 0
        level = lambda x, z: g.pin[z, x] if g.pin[z, x] > -BIG else g.half[z, x] if g.kind[z, x] else 2 * g.feet[z, x]      # noqa: E731
        for x, z in sorted(self.lanes):
            for _, a, b in AROUND:
                q, y = (x + a, z + b), (level(x, z) + 1) // 2
                if q in self.lanes or q in self.closed or not g.soft[q[1], q[0]] or level(x, z) - level(*q) <= 2 or (x, y, z) in self.blocks:
                    continue
                self.put(x, y, z, f"iron_trapdoor[facing={next(k for k, i, j in AROUND if (i, j) == (-a, -b))},half=bottom,open=true,powered=false,waterlogged=false]")
                n += 1
        self.report["edges_of_steps"] = n

    def joined(self, x, y, z, name):
        def meets(q):
            other = self.blocks.get(q, "")
            return other.endswith(THIN) or bool(other) and "[" not in other and "_wall" not in other or "_log" in other
        s = {n: str(meets((x + a, y, z + b))).lower() for n, a, b in AROUND}
        return f"{name}[" + ",".join(f"{k}={s[k]}" for k in ("east", "north", "south", "west")) + ",waterlogged=false]"

    def small(self):
        """Poles, benches, hydrants, hedges, boulders, garden beds and walls: on the lawn, never on a way. Only raised
        beds also stand on a gravel yard."""
        g, things = self.g, self.things
        free = g.soft & (g.kind == 0) & ~g.touch & (g.roof_over == BIG) & (g.pin == -BIG) & (g.paint != 6)
        count = {}
        for x, z in g.lamps:
            free[z, x] = False

        def nearest(lnglat, reach=3.0, wide=1):
            """The free lawn nearest to a place: `wide` cells in a row along x, on one level."""
            at = self.spot(lnglat)
            if not (6 < at[0] < g.shape[1] - 6 and 6 < at[1] < g.shape[0] - 6):
                return None
            c, r = np.floor(at).astype(int)
            spots = [(np.hypot(x + wide / 2 - at[0], z + .5 - at[1]), x, z) for z in range(r - 4, r + 5) for x in range(c - 5, c + 5)]
            for far, x, z in sorted(spots):
                if far > reach:
                    return None
                if free[z, x:x + wide].all() and np.ptp(g.feet[z, x:x + wide]) == 0 and not g.block[g.feet[z, x], z, x:x + wide].any():
                    return x, z

        def stand(what, lnglat, stack, reach=3.0):
            """One column of blocks. `stack` is from the ground up."""
            spot = nearest(lnglat, reach)
            if spot:
                x, z = spot
                for k, name in enumerate(stack):
                    g.block[g.feet[z, x] + k, z, x] = g.id(M + (self.joined(x, -9, z, name) if name.endswith(THIN) else name))
                g.keep_clear[z - 1:z + 2, x - 1:x + 2] = True
                free[z, x] = False
                count[what] = count.get(what, 0) + 1
            return spot

        def row(what, lnglat, names):
            spot = nearest(lnglat, wide=len(names))
            if spot:
                x, z = spot
                for k, name in enumerate(names):
                    g.block[g.feet[z, x], z, x + k] = g.id(M + name)
                free[z - 1:z + 2, x - 1:x + len(names) + 1] = False
                g.keep_clear[z - 1:z + 2, x - 1:x + len(names) + 1] = True
                count[what] = count.get(what, 0) + 1

        bench = "spruce_slab[type=bottom,waterlogged=false]"
        for m in self.things["marks"].get("marks", []) if things["marks"] else []:
            if m.get("floor") != "outdoors":
                continue
            if m["kind"] == "flagpole":
                spot = stand("flag pole", m["at"], ["iron_bars"] * 10, 4)
                if spot:
                    x, z = spot
                    y = g.feet[z, x] + 8
                    for k, name in enumerate(FLAGS[m.get("flag", "blue")]):
                        for up in (0, 1):
                            if not g.block[y + up, z, x + 1 + k]:
                                g.block[y + up, z, x + 1 + k] = g.id(M + name)
            elif m["kind"] == "hydrant":
                stand("hydrant", m["at"], ["red_nether_brick_wall[east=none,north=none,south=none,up=true,waterlogged=false,west=none]"])
            elif m["kind"] == "emergency-phone":
                stand("help phone", m["at"], ["blue_concrete", "blue_concrete", "sea_lantern"])
            elif m["kind"] == "bike-rack":
                row("bike rack", m["at"], ["iron_bars[east=true,north=false,south=false,waterlogged=false,west=true]"] * 3)
            elif m["kind"] == "road-sign" and m.get("shape") == "stop":
                stand("stop sign", m["at"], ["iron_bars", "iron_bars", "red_concrete"])
            elif m["kind"] == "sign" and m.get("shape") == "entrance":
                for _ in (0, 1):
                    row("entrance sign", m["at"], ["orange_concrete"] * 4)
        for s in things["seats"] or []:
            names = dict(wooden=[bench] * 2, slatted=[bench] * 2, picnic=[bench, "spruce_planks", bench],
                         round=["smooth_stone_slab[type=bottom,waterlogged=false]", "smooth_stone", "smooth_stone_slab[type=bottom,waterlogged=false]"]).get(s["kind"])
            if names and "deck" not in s:
                row("bench", s["at"], names)
        scenery, gardens = things["scenery"] or {}, things["gardens"] or {}
        for lng, lat, tall in scenery.get("poles", []):
            stand("power pole", (lng, lat), ["stripped_spruce_log[axis=y]"] * int(np.rint(tall)))
        for lng, lat, wide, *_ in scenery.get("stones", []):
            if wide >= .75:
                stand("boulder", (lng, lat), ["cobblestone"])
        for lng, lat, *_ in scenery.get("bushes", []):
            stand("bush", (lng, lat), [LEAVES], 1.5)
        for what, areas, name in (("hedge", scenery.get("hedges", []), LEAVES), ("raised bed", gardens.get("raisedBeds", []), "coarse_dirt")):
            for area in areas:
                q = np.array([self.spot(p) for p in area["outline"]])
                here = covers_cells(q, g.shape)
                if what == "raised bed":                      # these also stand on the gravel, beside the walks
                    here &= free | g.soft & (g.kind == PATH) & (g.paint == GRAVEL) & (g.half % 2 == 0) & ~g.lanes & (g.pin == -BIG)
                else:
                    here &= free
                r, c = np.nonzero(here)
                r, c = r[ok := g.block[g.feet[r, c], r, c] == 0], c[ok]
                g.block[g.feet[r, c], r, c] = g.id(M + name)
                if what == "raised bed":
                    g.block[g.feet[r, c] + 1, r, c] = np.where((r + c) % 2, g.id(M + "fern"), 0)
                free[r, c] = False
                g.keep_clear[r, c] = True
                count[what] = count.get(what, 0) + bool(len(r))
        for wall in gardens.get("walls", []):
            for lng0, lat0, lng1, lat1, *_ in wall["runs"]:
                a, b = self.spot((lng0, lat0)), self.spot((lng1, lat1))
                for x, z in np.floor(np.linspace(a, b, int(np.hypot(*(b - a)) * 3) + 2)).astype(int):
                    if self.on_site(x, z) and free[z, x] and not g.block[g.feet[z, x], z, x]:
                        g.block[g.feet[z, x], z, x] = g.id(M + "stone_bricks")
                        g.keep_clear[z, x] = True
                        count["garden wall"] = count.get("garden wall", 0) + 1
        self.report["small"] = count

    def fences(self):
        """Along the edge of each yard, on the lawn only: where a road or a walk goes through, it is open."""
        g, posts = self.g, {}
        free = g.soft & (g.kind == 0) & ~g.touch & (g.pin == -BIG) & (g.roof_over == BIG) & (g.paint != 6)
        for x, z in g.lamps:
            free[z, x] = False
        for area in (self.things["closed"] or {}).get("areas", []):
            fence = area.get("fence")
            if not fence or area["floor"] != "outdoors":
                continue
            ring = [self.spot(p) for p in area["ring"]]
            gates = [(self.spot(q["at"]), q["width"] / 2 + .5) for q in fence.get("gates", [])]
            for a, b in zip(ring, ring[1:] + ([] if fence.get("open") else ring[:1])):
                last = None
                for q in np.linspace(a, b, int(np.hypot(*(b - a)) * 6) + 2):
                    x, z = np.floor(q).astype(int)
                    # From cell to cell by a side, never by a corner: a fence has no diagonal.
                    for c in ([(last[0], z)] if last and x != last[0] and z != last[1] else []) + [(x, z)]:
                        if self.on_site(*c) and free[c[1], c[0]] and not any(np.hypot(*(np.array(c) + .5 - p)) < w for p, w in gates):
                            posts[c] = ("spruce_fence" if fence["kind"] == "boards" else "iron_bars", 2 if fence["height"] >= 1.5 else 1)
                    last = x, z
        posts = {(x, z): v for (x, z), v in posts.items() if not g.block[g.feet[z, x], z, x]}
        for (x, z), (name, tall) in posts.items():
            y = g.feet[z, x]
            for k in range(tall):
                s = {n: str((x + a, z + b) in posts and g.feet[z + b, x + a] <= y + k < g.feet[z + b, x + a] + posts[x + a, z + b][1]).lower() for n, a, b in AROUND}
                g.block[y + k, z, x] = g.id(f"{M}{name}[" + ",".join(f"{k_}={s[k_]}" for k_ in ("east", "north", "south", "west")) + ",waterlogged=false]")
            g.keep_clear[z, x] = True
        self.report["fence"] = len(posts)

    def lights(self):
        """Each where it stands in life, or on the nearest free lawn; in a car park, between the cars."""
        g = self.g
        lawn = g.soft & (g.kind == 0) & (g.paint == 0) & ~g.touch & (g.roof_over == BIG) & ~g.keep_clear & (g.pin == -BIG)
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
