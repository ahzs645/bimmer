#!/usr/bin/env python3
"""The inside as PGMaps measured it from photos: floors, walls, glass, columns, ceilings, lockers, doors.

finish.py calls `dress` once the rooms have their materials. The source is

    indoor-halls.json     what stands in the halls, in each hall's own axes: t along, u across, h over Floor 1
    room-windows.json     windows between rooms, and tables
    locker-banks.json     the rows of lockers of Floor 1
    door-leaves.json      doors that are not like the rest
    room-names.json, room-offices.json      what the rooms are called

`keep` (from grounds.py) puts all of it into out/halls.pkl, with the maps that carried the plans: a place is
carried to its block just as the walls of its room were. Then, by rules:

* **A surface** gives its material to the blocks that are there. A cell takes the one that covers most of it.
  So walls and floors stay where they are, and what was proved about walking holds.
* **Glass** goes into a wall that has a place on both sides, never into the ground.
* **What stands** (columns, lockers, racks, tables, benches) and **ceilings that hang** are new blocks. `Room` tries
  each: every place one could walk to is still reached, and a way two wide stays two wide. Else it is left out.

campus/materials.json says which block stands for which material of the source ("measured").
"""
from __future__ import annotations

import collections
import json
import pickle
import sys
from pathlib import Path

import numpy as np
import shapely as sh
from scipy import ndimage

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audit  # noqa: E402

FILES = ("indoor-halls", "room-windows", "locker-banks", "door-leaves", "room-names", "room-offices")
STEP = 0.2                               # metres between the samples of a surface
PLAIN = ("", "Office", "Research Office", "Room", "Reception", "Lounge", "Storage")
SIDES = ((1, 0), (-1, 0), (0, 1), (0, -1))
HALL = {"hall", "other"}
AIR, SOLID, SLAB, DOOR = audit.AIR, audit.SOLID, audit.SLAB, audit.DOOR


# -- what grounds.py keeps for it ---------------------------------------------
def keep(ground, page):
    """The source files and the maps of the main campus and the detached buildings, for finish.py."""
    maps = {}
    for code, part in ground.parts.items():
        path = ground.out / "parts" / code / "settle.pkl"
        if path.exists():
            maps[code] = pickle.loads(path.read_bytes()) | dict(origin=part.origin, turn=part.turn, shift=part.shift[[0, 2]])
    read = {f: json.loads((page / f"{f}.json").read_text()) for f in FILES if (page / f"{f}.json").exists()}
    if maps:
        (ground.out / "halls.pkl").write_bytes(pickle.dumps(dict(source=read, maps=maps)))


def named(places, page):
    """The names people use for rooms: PGMaps' own, or whose office it is where the plan only says `Office`."""
    read = lambda f: json.loads((page / f).read_text()) if (page / f).exists() else {}      # noqa: E731
    offices, names, n = read("room-offices.json"), read("room-names.json"), 0
    for r in places["rooms"]:
        name = names.get(r["number"], {}).get("name") or (offices.get(r["number"]) if r["name"] in PLAIN else "")
        if name and name != r["name"]:
            r["name"], n = name, n + 1
    return n


class Carry:
    """Metres of the source -> places in the site's blocks. A detached building is in metres of its own, as its plan is."""

    def __init__(self, maps, origin):
        self.maps, self.origin, self.on = maps, np.array([origin[0], origin[2]]), {}

    def __call__(self, storey, p):
        code, _, k = storey.rpartition("-")
        m, p = self.maps[code or "main"], np.asarray(p, float).reshape(-1, 2)
        if storey not in self.on:
            self.on[storey] = m["map"].on(k), m["shifts"][k, "main"]
        lies, settle = self.on[storey]
        q = lies.forward(p)
        q = q + settle(q) if settle is not None else q
        if not code:
            return q - self.origin
        x, z = (q - m["origin"]).T
        for _ in range(m["turn"]):
            x, z = -z, x
        return np.stack([x + m["shift"][0], z + m["shift"][1]], -1)


# -- the parts of a hall, in metres of the plan ---------------------------------
Flat = collections.namedtuple("Flat", "material storey h shape")                     # level: a floor or a ceiling
Upright = collections.namedtuple("Upright", "material storey a b low top shape")     # shape: in metres along and up
Post = collections.namedtuple("Post", "material storey at wide low top")


class Hall:
    """One hall of indoor-halls.json: its floors' heights, and its parts as Flat, Upright and Post."""

    def __init__(self, hall, levels, floor=0):
        self.o, self.al, self.ac = (np.array(hall[k], float) for k in ("origin", "along", "across"))
        self.hall, self.id = hall, hall["id"]
        offsets = {k.rpartition("-")[2]: v for k, v in hall.get("floors", {}).items()}
        self.part = next((k.rpartition("-")[0] for k in hall.get("floors", {}) if "-" in k), "")
        # (metres in the hall's own heights, storey) of each floor, and (metres, block) to go by.
        main = {"B": -2200, "1": 0, "2": 4400, "3": 7400, "4": 10400, "5": 13400}
        self.floors = sorted((0.0 if k == "1" else main[k] / 1000 - v if v or k != "3" or "foot" not in hall else hall["foot"]["3"] - .06, k)
                             for k, v in offsets.items())
        curve = sorted((mm / 1000, y) for mm, y in levels.items() if mm != -300)
        if self.part:                              # a detached building: `floor` is the block its rooms stand on
            self.floors, self.curve = [(0.0, next(iter(offsets)))], [(0.0, floor)]
        elif any(offsets.values()):
            at = lambda mm: levels[min(levels, key=lambda v: abs(v - mm))]      # noqa: E731
            self.curve = [(h, at(main[k] if k != "1" else 1000 * offsets[k])) for h, k in self.floors]
        else:
            self.curve = curve

    def y(self, h):
        """Height in the hall -> height in blocks, its fraction included."""
        up, y = np.array(self.curve, float).T
        h = np.asarray(h, float)
        return np.interp(h, up, y) + np.maximum(h - up[-1], 0) * 4 / 3 + np.minimum(h - up[0], 0)

    def storey(self, h):
        """The storey a height belongs to."""
        k = [k for up, k in self.floors if up <= h + 0.35] or [self.floors[0][1]]
        return f"{self.part}-{k[-1]}" if self.part else k[-1]

    def plan(self, t, u):
        return self.o + np.multiply.outer(t, self.al) + np.multiply.outer(u, self.ac)

    # Each gives (material, points...) for the whole part: moved along by `at`, and mirrored.
    def copies(self, part):
        for t in part.get("at", [0]):
            for side in (1, -1) if part.get("mirror") else (1,):
                yield t, side

    def upright(self, m, a, b, low, top, shape=None):
        if top - low > 0.05 and np.hypot(*np.subtract(b, a)) > 0.05:
            yield Upright(m, self.storey(low), self.plan(*a), self.plan(*b), low, top, shape)

    def pieces(self):
        for part in self.hall["parts"]:
            if part.get("shown", True) and "seat" not in part and not part.get("door"):
                make = getattr(self, "of_" + part["shape"], None)
                for t, side in self.copies(part) if make else ():
                    yield from ((part, p) for p in make(part, part["material"], t, side))

    def flat(self, m, ring, h):
        ring = np.asarray(ring, float)
        shape = sh.Polygon(self.plan(ring[:, 0], ring[:, 1]))
        if shape.area > 0.01:
            yield Flat(m, self.storey(h), h, shape if shape.is_valid else sh.make_valid(shape))

    def of_floor(self, part, m, t, side):
        for a, b, c, d in part["areas"]:
            u = sorted((side * c, side * d))
            yield from self.flat(m, [(a + t, u[0]), (b + t, u[0]), (b + t, u[1]), (a + t, u[1])], part["height"])

    def of_wall(self, part, m, t, side):
        q = [(a + t, side * b) for a, b in part["line"]]
        for a, b in zip(q, q[1:]):
            yield from self.upright(m, a, b, part["from"], part["to"])

    def of_box(self, part, m, t, side):
        for a, b, c, d, low, top in part["boxes"]:
            a, b, (c, d) = a + t, b + t, sorted((side * c, side * d))
            wide, deep = b - a, d - c
            if top - low < 0.2 and min(wide, deep) > 0.28:
                yield from self.flat(m, [(a, c), (b, c), (b, d), (a, d)], top)
            elif max(wide, deep) < 1.3 and top - low > 1.2:
                yield Post(m, self.storey(low), self.plan((a + b) / 2, (c + d) / 2), max(wide, deep), low, top)
            elif wide > deep:
                yield from self.upright(m, (a, (c + d) / 2), (b, (c + d) / 2), low, top)
            else:
                yield from self.upright(m, ((a + b) / 2, c), ((a + b) / 2, d), low, top)

    def of_beam(self, part, m, t, side):
        w, d = part["size"]
        for p, q in part["lines"]:
            p, q = (np.array([v[0] + t, side * v[1], v[2]], float) for v in (p, q))
            run, rise = np.hypot(*(q - p)[:2]), abs(q[2] - p[2])
            if rise > 1.2 and run < 0.25 * rise:
                yield Post(m, self.storey(min(p[2], q[2])), self.plan(*(p + q)[:2] / 2), max(w, d), min(p[2], q[2]), max(p[2], q[2]))
            elif rise < 0.1 and d < 0.1 and w > 0.28 and run > 0.8:        # a board: the top of a bench or a counter
                n = np.array([q[1] - p[1], p[0] - q[0]]) / run * w / 2
                yield from self.flat(m, [p[:2] + n, q[:2] + n, q[:2] - n, p[:2] - n], p[2] + d / 2)
            elif rise < 0.3 and d >= 0.4:
                h = (p[2] + q[2]) / 2
                yield from self.upright(m, p[:2], q[:2], h - d / 2, h + d / 2)

    def of_face(self, part, m, t, side):
        for ring in part["faces"]:
            q = np.array(ring, float) * (1, side, 1) + (t, 0, 0)
            n = np.cross(q - q[0], np.roll(q, -1, 0) - q[0]).sum(0)
            size = np.linalg.norm(n)
            if size < 1e-3:
                continue
            n /= size
            if abs(n[2]) > 0.97:
                yield from self.flat(m, q[:, :2], float(q[:, 2].mean()))
            elif abs(n[2]) < 0.2:                         # a sloping roof is neither: the glass roofs have those
                way = np.array([-n[1], n[0]]) / np.hypot(*n[:2])
                s = (q[:, :2] - q[0, :2]) @ way
                a, b = q[0, :2] + s.min() * way, q[0, :2] + s.max() * way
                shape = sh.Polygon(np.c_[s - s.min(), q[:, 2]])
                yield from self.upright(m, a, b, q[:, 2].min(), q[:, 2].max(), shape if shape.is_valid else sh.make_valid(shape))

    def of_arc(self, part, m, t, side):
        """[r, r, angle, angle, low, top] round the hall's origin, the angle from `along` to `across`."""
        for r, far, a, b, low, top in part["pieces"]:
            w = np.radians(np.linspace(a, b, max(int(abs(b - a) * np.pi / 180 * r), 1) + 1))
            q = np.c_[np.cos(w), np.sin(w)]
            if top - low > .3 and far - r < .3:
                for i, j in zip(q * r, q[1:] * r):
                    yield from self.upright(m, i, j, low, top)
            elif far - r > 1:
                yield from self.flat(m, np.r_[q * r, q[::-1] * far], top)

    def of_figure(self, part, m, t, side):
        x, y, z = part["place"]
        for limb in part["limbs"]:
            p, q = limb[0], limb[-1]
            if q[2] - p[2] > 1.5 and np.hypot(q[0] - p[0], q[1] - p[1]) < 0.3 and min(p[3:5]) >= 0.3:
                yield Post(m, self.storey(z + p[2]), self.plan(x + t, side * y), max(p[3:5]), z + p[2], z + q[2])


# -- the blocks -----------------------------------------------------------------
class Dress:
    def __init__(self, world, here, known, plain, carry, table, places, levels):
        self.w, self.here, self.known, self.carry, self.table = world, here, known, carry, table
        self.levels, self.places, self.tally, self.left = levels, places, collections.Counter(), collections.Counter()
        self.boards = []
        bare = np.array([n.strip('"').removeprefix("minecraft:").split("[")[0] for n in world.names])
        among = lambda *names: np.isin(bare, names)[plain]                                  # noqa: E731
        self.wall, self.glass = among("white_concrete", "light_gray_concrete"), among("glass")
        self.floor = among("smooth_stone", "light_gray_wool", "polished_andesite", "stone_bricks", "oak_planks")
        self.feet = np.array([0 if k is None else k[4] for k in known])
        air = (world.block == 0) & (here == 0)
        label, _ = ndimage.label(air)
        sky = label == np.bincount(label[:, -1][label[:, -1] > 0]).argmax()
        self.outer = self.wall & ndimage.binary_dilation(sky, ndimage.generate_binary_structure(3, 1))
        self.done = np.zeros(plain.shape, bool)                     # measured once: a general rule keeps off it

    def inside(self, x, y, z):
        n = self.here.shape
        return (x >= 1) & (y >= 1) & (z >= 1) & (x < n[0] - 1) & (y < n[1] - 1) & (z < n[2] - 1)

    def lies(self, storey, p):
        return self.carry(storey, p) - self.w.lo[[0, 2]]

    def block(self, material, use):
        t = self.table.get(use, {})
        return t[material] if material in t else self.table["blocks"].get(material, "")

    # -- walls and glass -----------------------------------------------------
    def onto_wall(self, q, rows, across):
        """Samples of a line -> the wall it is: the cells under it, or one beside, whichever the wall stands on."""
        x, z = np.floor(q).astype(int).T
        best = []
        for k in (0, 1, -1):
            a, b = x + k * (across == 0), z + k * (across == 1)
            ok = self.inside(a, rows, b)
            ok[ok] = (self.wall | self.glass)[a[ok], rows[ok], b[ok]]
            best.append((ok.mean() + 0.15 * (k == 0), k, a, b, ok))
        best.sort(key=lambda t: -t[0])
        _, _, a, b, ok = best[0]
        for _, _, c, d, too in best[1:]:
            new = ~ok & too
            a, b, ok = np.where(new, c, a), np.where(new, d, b), ok | too
        return a, b, ok

    def uprights(self, items):
        """[(hall, Upright)] onto the walls that are there. Each cell takes what covers most of it."""
        votes = collections.defaultdict(collections.Counter)
        for hall, p in items:
            name = self.block(p.material, "walls")
            if not name:
                continue
            long = np.hypot(*(p.b - p.a))
            s, h = np.meshgrid((np.arange(max(round(long / STEP), 1)) + .5) / max(round(long / STEP), 1) * long,
                               p.low + (np.arange(max(round((p.top - p.low) / STEP), 1)) + .5) / max(round((p.top - p.low) / STEP), 1) * (p.top - p.low))
            s, h = s.ravel(), h.ravel()
            if p.shape is not None:
                ok = sh.contains_xy(p.shape, s, h)
                s, h = s[ok], h[ok]
            if not len(s):
                continue
            q = self.lies(p.storey, p.a + np.outer(s / long, p.b - p.a))
            rows = np.floor(hall.y(h)).astype(int) - self.w.lo[1]
            ends = self.lies(p.storey, np.array([p.a, p.b]))
            across = int(abs(ends[1, 0] - ends[0, 0]) > abs(ends[1, 1] - ends[0, 1]))
            x, z, ok = self.onto_wall(q, rows, across)
            self.left["walls: samples off a wall"] += int((~ok).sum())
            self.left["walls: samples on a wall"] += int(ok.sum())
            for c in zip(x[ok].tolist(), rows[ok].tolist(), z[ok].tolist()):
                votes[c][name] += STEP * STEP
        glass = []
        for c, by in votes.items():
            name, most = by.most_common(1)[0]
            if sum(by.values()) < 0.3:
                continue
            if name == "glass" or by["glass"] > 0.4 * sum(by.values()):
                glass.append(c)
            elif not self.outer[c] or name in self.table.get("through", ()):
                self.paint(c, name, "wall")
        for c in glass:
            self.glaze(c)

    def paint(self, c, name, what):
        self.w.turn([c], name)
        self.done[c] = True
        self.tally[f"measured {what}"] += 1

    def glaze(self, c, name="glass", indoors=False):
        """Glass in place of wall, where one can look through it: a place on one side, a place or the sky on the other."""
        x, y, z = c
        if self.glass[c] or not self.wall[c]:
            return False
        for a, b in ((1, 0), (0, 1)):
            here = [self.here[x + s * a, y, z + s * b] > 0 and self.w.block[x + s * a, y, z + s * b] == 0 for s in (1, -1)]
            if all(here) or any(here) and self.outer[c] and not indoors:
                self.paint(c, name, "glass")
                return True
        self.left["glass: nothing to look at behind it"] += 1
        return False

    # -- floors and ceilings -------------------------------------------------
    def flats(self, items):
        """[(hall, part, [Flat])]: what lies on a floor, and what hangs over one."""
        votes, bands, hung, banded = collections.defaultdict(collections.Counter), {}, {}, []
        for hall, part, flat in items:
            storey, h = flat[0].storey, flat[0].h
            low = max((up for up, _ in hall.floors if up <= h + 0.35), default=None)
            floor = low is not None and h < low + 0.25
            if low is not None and low + 0.25 <= h < low + 1.3:
                self.boards.append((hall, flat, h - low, float(hall.y(low))))
            if low is None or not floor and h < low + 2.2:
                continue
            name = self.block(flat[0].material, "floors" if floor else "ceilings")
            if not name:
                continue
            for q in sh.get_parts(sh.union_all([f.shape.buffer(.01) for f in flat])):
                corner = sh.get_coordinates(q.minimum_rotated_rectangle)
                side = np.hypot(*np.diff(corner[:3], axis=0).T) if len(corner) > 3 else (0, 0)
                thin = floor and min(side) < 1.1 and max(side) > 2 * min(side)
                if thin:                                             # a strip: the cells its middle runs through
                    i = int(side[0] < side[1])                       # 0: long from corner 0 to 1
                    a, b = (corner[0] + corner[3]) / 2, (corner[1] + corner[2]) / 2
                    if i:
                        a, b = (corner[0] + corner[1]) / 2, (corner[2] + corner[3]) / 2
                    p = a + np.outer((np.arange(round(max(side) / STEP)) + .5) / round(max(side) / STEP), b - a)
                else:
                    x0, z0, x1, z1 = q.bounds
                    p = np.stack(np.meshgrid(np.arange(x0 + STEP / 2, x1, STEP), np.arange(z0 + STEP / 2, z1, STEP)), -1).reshape(-1, 2)
                    p = p[sh.contains_xy(q, *p.T)]
                if not len(p):
                    continue
                cells = np.floor(self.lies(storey, p)).astype(int)
                if thin:                                             # straight on the grid, whichever line most of it is on
                    k = int(np.ptp(cells[:, 0]) >= np.ptp(cells[:, 1]))
                    line, count = np.unique(cells[:, k], return_counts=True)
                    if count.max() > .5 * len(cells):
                        cells[:, k] = line[count.argmax()]
                for x, z in cells.tolist():
                    if not floor:
                        hung.setdefault((x, z), (float(hall.y(h)), float(hall.y(low)), collections.Counter()))[2][name] += STEP * STEP
                    elif thin:
                        banded.append(hall)
                        bands[x, z, float(hall.y(low))] = name
                    else:
                        votes[x, z, float(hall.y(low))][name] += STEP * STEP
        chosen = {c: v.most_common(1)[0][0] for c, v in votes.items() if sum(v.values()) > .45} | bands
        for (x, z, y), name in chosen.items():
            y = round(y) - self.w.lo[1] - 1
            for k in (0, 1, -1):
                c = x, y + k, z
                if self.inside(*c) and self.floor[c] and self.here[x, y + k + 1, z] > 0:
                    self.paint(c, name, "floor")
                    break
        # materials.json only guesses where the slate bands lie: between the measured ones it lays none.
        ruled = np.isin(self.w.block, [i for i, n in enumerate(self.w.names) if n in self.guess]) & self.floor & ~self.done
        for hall in {id(h): h for h in banded}.values():
            e = hall.hall["extent"]
            q = self.lies(hall.floors[0][1], hall.plan(np.array([e[0], e[1], e[1], e[0]]), 0) + np.outer(np.array([e[2], e[2], e[3], e[3]]), hall.ac))
            for low, _ in hall.floors:
                y = round(float(hall.y(low))) - self.w.lo[1] - 1
                cells = np.argwhere(ruled[:, y])
                cells = cells[sh.contains_xy(sh.Polygon(q), *(cells + .5).T)]
                for x, z in cells.tolist():
                    name = self.want[self.here[x, y + 1, z]].get("floor")
                    if name:
                        self.w.turn([(x, y, z)], name)
        self.hang(hung)

    def hang(self, hung):
        """A ceiling under the slab, where three clear blocks are left; or the slab itself, if nobody walks on it."""
        w, new = self.w, {}
        for (x, z), (h, low, by) in hung.items():
            if sum(by.values()) < .35 or not self.inside(x, 1, z):
                continue
            name, at = by.most_common(1)[0][0], round(low) - w.lo[1]
            feet = next((y for y in (at, at + 1, at - 1) if self.here[x, y, z] > 0 and self.floor[x, y - 1, z]), None)
            if feet is None:
                continue
            top = next((k for k in range(feet + 1, feet + 14) if w.block[x, k, z] and self.room.K[x, k, z] == SOLID), None)
            half = max(round(2 * (h - w.lo[1])), 2 * feet + 6)
            if top is None or (self.room.K[x, feet:top, z] == DOOR).any():
                continue
            if half // 2 < top:
                if not w.block[x, half // 2:top, z].any():             # a lamp keeps a gap in it to shine through
                    new[x, half // 2, z] = name, half % 2
            elif self.here[x, top + 1, z] == 0 and (self.wall | self.floor)[x, top, z] and not self.outer[x, top, z]:
                self.paint((x, top, z), name, "ceiling")
        for c in self.room.over_heads(list(new)):
            name, half = new[c]
            self.stand([c], f"{self.table['slabs'][name]}[type=top,waterlogged=false]" if half else name, "ceiling")

    def stand(self, cells, name, what):
        """New blocks, once `room` has allowed them."""
        for c in cells:
            self.w.add(c, name)
            self.room.fill(c, name if ":" in name else "minecraft:" + name)
            self.done[c] = True
        self.tally[f"measured {what}"] += len(cells)

    # -- what stands on a floor ------------------------------------------------
    def foot(self, x, z, y):
        """The height of the feet in this column, near `y`, or None where nobody could stand."""
        for k in (0, 1, -1):
            if self.inside(x, y + k, z) and self.here[x, y + k, z] > 0 and self.room.K[x, y + k - 1, z] == SOLID and not self.w.block[x, y + k, z]:
                return y + k
        return None

    def columns(self, items):
        """[(hall, Post)]: a pillar or wall that is there takes its material; else it is built, if there is room for it."""
        at = {}
        for hall, p in items:
            name = self.block(p.material, "columns")
            if not name or p.wide < .24:
                continue
            q = self.lies(p.storey, p.at)[0]
            low = max((up for up, _ in hall.floors if up <= p.low + 1), default=None)
            if low is not None and p.low < low + 1.2 and p.top > low + 2:
                x, z, y = *np.floor(q).astype(int).tolist(), round(float(hall.y(low))) - self.w.lo[1]
                if not any((x + a, z + b, y) in at for a in (-1, 0, 1) for b in (-1, 0, 1)):
                    at[x, z, y] = name, q, float(hall.y(p.top)) - self.w.lo[1]
        for (x, z, y), (name, q, top) in at.items():
            near = sorted(((x + a, z + b) for a in (-1, 0, 1) for b in (-1, 0, 1)), key=lambda c: abs(c[0] + .5 - q[0]) + abs(c[1] + .5 - q[1]))
            there = [c for c in near if self.inside(c[0], y, c[1]) and self.wall[c[0], y:y + 3, c[1]].all() and self.small(c, y)]
            if there:                                          # its pillar of the plan
                for c in {c for t in there[:1] for c in self.small(t, y)}:
                    k = y
                    while self.wall[c[0], k, c[1]] and k < top:
                        self.paint((c[0], k, c[1]), name, "column")
                        k += 1
                continue
            for a, b in near[:4]:
                f = self.foot(a, b, y)
                if f is None:
                    continue
                k = f
                while k < min(top, self.w.block.shape[1] - 1) and not self.w.block[a, k, b]:
                    k += 1
                cells = [(a, j, b) for j in range(f, k)]
                if k > f + 2 and self.room.allows(cells):
                    self.stand(cells, name, "column")
                    break
            else:
                self.left["columns: no room, or a wall is there"] += 1

    def small(self, c, y):
        """The cells of the pillar that stands here, or () if it is a wall."""
        box = self.wall[max(c[0] - 4, 0):c[0] + 5, y, max(c[1] - 4, 0):c[1] + 5]
        label, _ = ndimage.label(box, np.ones((3, 3)))
        i, j = min(c[0], 4), min(c[1], 4)
        q = np.argwhere(label == label[i, j]) + (c[0] - i, c[1] - j) if label[i, j] else ()
        return [tuple(v) for v in np.asarray(q).tolist()] if 0 < len(q) <= 6 else ()

    def rows(self, items):
        """[(storey, a, b, toward, height of the foot in blocks, block, name)]: lockers and racks along a wall. They stand
        before it where two clear blocks are left to walk; where not, the wall itself is their colour."""
        for storey, a, b, toward, y, name, what in items:
            a, b, toward = (np.asarray(v, float) for v in (a, b, toward))
            long = np.hypot(*(b - a))
            n = max(int(long / STEP), 2)
            line = self.lies(storey, a + np.outer((np.arange(n) + .5) / n, b - a))
            y = self.level(storey, *np.floor(line[n // 2]).astype(int).tolist()) if y is None else round(y) - self.w.lo[1]
            if y is None:
                self.left[f"{what}: no place there"] += 1
                continue
            across = int(abs(np.ptp(line[:, 0])) > abs(np.ptp(line[:, 1])))                # 0: the row goes along z
            way = [0, 0]
            if np.isnan(toward).any():                                              # the side with the hallway
                sees = [0, 0]
                for x, z in np.floor(line).astype(int).tolist():
                    for i, k in ((0, -2), (0, -1), (1, 1), (1, 2)):
                        v = self.here[x + k * (across == 0), y, z + k * (across == 1)] if self.inside(x, y, z) else 0
                        sees[i] += v > 0 and {"hall": 3, "other": 1}.get(self.known[v][2], 0)
                way[across] = 1 if sees[1] > sees[0] else -1
            else:
                d = self.lies(storey, [(a + b) / 2, toward])
                way[across] = 1 if d[1][across] > d[0][across] else -1                    # out of the wall, to the hall
            stands, wall = {}, set()
            for x, z in sorted({tuple(c) for c in np.floor(line).astype(int).tolist()}):
                for k in (0, -1, 1, -2, 2):                   # the last free cell before the wall
                    c, back = (x + k * way[0], z + k * way[1]), (x + (k - 1) * way[0], z + (k - 1) * way[1])
                    if self.inside(back[0], y, back[1]) and self.wall[back[0], y, back[1]] and self.here[c[0], y, c[1]] > 0 \
                            and self.known[self.here[c[0], y, c[1]]][2] in HALL and self.foot(*c, y) == y:
                        stands[c] = back
                        wall.add(back)
                        break
            cells = sorted(stands)
            if not cells:
                self.left[f"{what}: no wall there"] += 1
            if "trapdoor" in name:                             # thin: three sixteenths of a block, and the way stays as wide as it is
                face = {(1, 0): "east", (-1, 0): "west", (0, 1): "south", (0, -1): "north"}[tuple(way)]
                for x, z in cells:
                    q, front = [(x, y, z), (x, y + 1, z)], (x + way[0], y, z + way[1])
                    if self.w.block[tuple(np.array(q).T)].any() or self.room.step[x, y, z] \
                            or self.room.K[front] != AIR or self.room.K[front[0], y + 1, front[2]] != AIR or self.room.K[front[0], y - 1, front[2]] != SOLID:
                        self.left[f"{what}: a stair or a narrow way"] += 1
                        continue
                    for c, half in zip(q, ("bottom", "top")):
                        self.w.add(c, f"{name}[facing={face},half={half},open=true,powered=false,waterlogged=false]")
                        self.room.fill(c, self.w.names[self.w.block[c]])
                    self.tally[f"measured {what}"] += 2
                continue
            parts = []
            for c in cells:                                    # stretches in one line
                if parts and abs(parts[-1][-1][0] - c[0]) + abs(parts[-1][-1][1] - c[1]) == 1:
                    parts[-1].append(c)
                else:
                    parts.append([c])
            for part in [q for part in parts for q in self.room.free(part, y)]:
                for c in part if not self.room.allows([(x, y + k, z) for x, z in part for k in (0, 1)]) else ():
                    q = [(stands[c][0], y + k, stands[c][1]) for k in (0, 1)]
                    for v in q:
                        if self.wall[v] and not self.outer[v]:
                            self.paint(v, name, f"{what}, in the wall")
                    part = []
                self.stand([(x, y + k, z) for x, z in part for k in (0, 1)], name, what)


    # -- windows and doors between rooms --------------------------------------
    def level(self, storey, x, z):
        """The floor of this storey at a cell: PGMaps' storey 3 is two heights here, and storey 1 is three."""
        main = {"B": -2200, "1": 0, "2": 4400, "3": 7400, "4": 10400, "5": 13400}[storey]
        for mm in sorted(self.levels, key=lambda mm: abs(mm - main)):
            y = self.levels[mm] - self.w.lo[1]
            if abs(mm - main) < 1800 and any(
                    self.here[x + a, y, z + b] > 0 and self.feet[self.here[x + a, y, z + b]] == y and self.known[self.here[x + a, y, z + b]][1][0] == storey[0]
                    for a in (-1, 0, 1) for b in (-1, 0, 1)):
                return y
        return None

    def windows(self, source, stay, halls):
        """room-windows.json: panes in the walls between rooms, and glass where the plan has a row of doors for a screen.
        A style without a frame is an opening without glass: nothing is done there, but over a counter, where glass
        stands for what one sees through and does not walk through."""
        shut = set()
        for storey, rows in source["floors"].items():
            for a in rows:
                style = source["styles"][a[4]]
                if not style.get("frame") and not style.get("glazed") and not any(lo == 0 for lo, *_ in style.get("panels", [])):
                    continue
                p, q = np.array(a[:2], float), np.array(a[2:4], float)
                long = np.hypot(*(q - p))
                n = max(round(long / STEP), 2)
                line = self.lies(storey, p + np.outer((np.arange(n) + .5) / n, q - p))
                x, z = np.floor(line[n // 2]).astype(int).tolist()
                y = self.level(storey, x, z) if self.inside(x, 1, z) else None
                if y is None:
                    self.left["windows: no room there"] += 1
                    continue
                clear = next((k for k in range(3, 9) if any(self.room.K[x + a, y + k, z + b] == SOLID and self.here[x + a, y + k - 1, z + b] > 0
                                                            for a in (-1, 0, 1) for b in (-1, 0, 1))), 3)
                metres = {"1": 4.1, "2": 2.7 if clear < 4 else 4.1, "B": 3.9}.get(storey, 2.7)
                across, done = int(abs(np.ptp(line[:, 0])) > abs(np.ptp(line[:, 1]))), 0
                post = [self.lies(storey, p + (q - p) * d / long)[0] for d in a[5:]]
                for k in range(round(style["low"] / metres * clear), min(round(style["high"] / metres * clear), clear)):
                    h = (k + .5) / clear * metres
                    name = next((self.block(m, "walls") for lo, hi, m in style.get("panels", []) if lo <= h < hi), "glass")
                    cx, cz, ok = self.onto_wall(line, np.full(n, y + k), across)
                    cells, count = np.unique(np.c_[cx, cz][ok], axis=0, return_counts=True) if ok.any() else ((), ())
                    cells = [tuple(c) for c, m in zip(np.asarray(cells).tolist(), count) if m > 1]
                    frames = [min(cells, key=lambda c: abs(c[0] + .5 - v[0]) + abs(c[1] + .5 - v[1])) for v in post] if cells else []
                    done += any(self.glass[c[0], y + k, c[1]] for c in cells)
                    for c in cells:
                        thin = name == "glass" and len(cells) > 4 and c in frames \
                            and all(abs(c[0] - f[0]) + abs(c[1] - f[1]) > 2 or f == c for f in frames[:frames.index(c)])
                        if name == "glass" and not thin:
                            done += self.glaze((c[0], y + k, c[1]), indoors=True)
                        elif self.wall[c[0], y + k, c[1]] and not self.outer[c[0], y + k, c[1]]:
                            self.paint((c[0], y + k, c[1]), self.block(style.get("frame"), "frames") if thin else name, "window frame" if thin else "window panel")
                            done += 1
                self.left["windows: no wall there" if not done else "windows built"] += 1
                if style["low"] < .05 and style.get("frame") and not a[4].endswith("door"):     # glass down to the floor
                    shut |= self.across(line, y)
        # So it is where a rail is fixed all along a glass screen, at the height of a hand.
        for hall in halls:
            parts = [p for p in hall.hall["parts"] if p["shape"] == "beam" and p["material"] in self.table["frames"]]
            if not any(p["size"][1] > 2.5 for p in parts):                      # the posts of a screen
                continue
            for a, b in (v for p in parts if p["size"][1] < .2 for v in p["lines"]):
                low = max((up for up, _ in hall.curve if up <= a[2]), default=None)
                if low is None or abs(a[2] - b[2]) > .05 or not .7 < a[2] - low < 1.2:
                    continue
                a, b = hall.plan(*a[:2]), hall.plan(*b[:2])
                n = max(round(np.hypot(*(b - a)) / STEP), 2)
                shut |= self.across(self.lies(hall.storey(low), a + np.outer((np.arange(n) + .5) / n, b - a)), round(float(hall.y(low))) - self.w.lo[1])
        # A leaf that a photo shows as a door stays one, and so does the way on.
        for c in sorted(shut):
            two = [c, (c[0], c[1] + 1, c[2])]
            if c in stay or self.room.way[c] or not self.room.shuts(two):
                self.left["glass screens: a door left in it"] += 1
                continue
            self.w.turn(two, "glass")
            for v in two:
                self.room.fill(v, "minecraft:glass")
            self.tally["measured glass for a door"] += 1

    def across(self, line, y):
        """The doors of the plan that stand in this line. They may have settled a block beside it."""
        along, found = int(abs(np.ptp(line[:, 0])) < abs(np.ptp(line[:, 1]))), set()          # 0: it runs along x
        ends = np.sort(line[[0, -1], along])
        for x, z in {tuple(c) for c in np.floor(line).astype(int).tolist()}:
            for k in (0, 1, -1):
                c = (x + k, y, z) if along else (x, y, z + k)
                if self.room.K[c] == DOOR and ends[0] < c[2 if along else 0] + .5 < ends[1] \
                        and any(f"facing={f}" in self.w.names[self.w.block[c]] for f in ("east", "west")) == bool(along):
                    found.add(c)
        return found

    def doors(self, leaves):
        """door-leaves.json: how a door looks. Returns the doors it names."""
        named = set()
        for d in leaves:
            q = self.lies(d["floor"], d["at"])[0]
            x, z = np.floor(q).astype(int).tolist()
            y = self.level(d["floor"], x, z)
            near = sorted((np.hypot(a + .5 - q[0], b + .5 - q[1]), (a, y, b)) for a in range(x - 3, x + 4) for b in range(z - 3, z + 4)
                          if y is not None and self.room.K[a, y, b] == DOOR and self.room.K[a, y + 1, b] == DOOR)
            if not near or near[0][0] > 2.2:
                self.left["door looks: no door there"] += 1
                continue
            c = near[0][1]
            face = [n.split("facing=")[1].split(",")[0] for n in (self.w.names[self.w.block[c]],)][0]
            pair = [c] + [q for a, b in SIDES for q in [(c[0] + a, y, c[2] + b)]
                          if (a == 0) == (face in ("east", "west")) and self.room.K[q] == DOOR][:1]
            name = self.table["doors"][d["look"]]
            self.w.turn([(a, y + k, b) for a, _, b in pair for k in (0, 1)], name)
            named |= set(pair)
            self.tally["measured door"] += len(pair)
        return named

    def wells(self, hall):
        """`open`: no floor over a stair. The builder lays one over a hole that it knows no stair up through: it is taken
        away again, and a rail stands on what is left at its edge."""
        for storey in hall.hall.get("open", {}).get("floors", []):
            h = hall.hall.get("foot", {}).get(storey, max(up for up, k in hall.floors if k <= storey))
            y = round(float(hall.y(h))) - self.w.lo[1]
            ring = sh.Polygon(self.lies(storey, np.array([hall.plan(*v) for v in hall.hall["open"]["outline"]])))
            x0, z0, x1, z1 = (int(v) for v in np.floor(ring.bounds))
            K = self.room.K
            hole = {(x, z) for x in range(x0, x1 + 1) for z in range(z0, z1 + 1)
                    if ring.intersection(sh.box(x, z, x + 1, z + 1)).area > .4 and self.inside(x, y, z) and K[x, y - 1, z] == SOLID
                    and (K[x, y:y + 2, z] == AIR).all() and (K[x, y - 4:y - 1, z] == AIR).all() and not self.room.way[x, y, z]}
            edge = {(x, z) for x, z in hole for a, b in SIDES
                    if (x + a, z + b) not in hole and K[x + a, y, z + b] in (AIR, DOOR) and K[x + a, y - 1, z + b] in (SOLID, SLAB)}
            if len(hole - edge) < 2:
                self.left["wells: nothing to open"] += 1
                continue
            before = audit.flood(K, self.room.F)
            for x, z in hole - edge:
                K[x, y - 1, z] = AIR
            for x, z in edge:
                K[x, y, z] = audit.RAIL
            if not self.room.same(before, audit.flood(K, self.room.F)):
                raise SystemExit(f"{hall.id}: the way goes over its opening on storey {storey}")
            for x, z in hole - edge:
                self.w.block[x, y - 1, z] = 0
                self.tally["measured well"] += 1
            rail = next((w["rail"] for (x, z) in sorted(edge) for a, b in SIDES for w in [self.want[self.here[x + a, y, z + b]]] if w.get("rail")), "iron_bars")
            for x, z in edge:
                joins = {n: K[x + a, y, z + b] in (SOLID, audit.RAIL) for n, (a, b) in audit.DIRS.items()}
                self.w.add((x, y, z), f"{rail}[" + ",".join(f"{n}={str(joins[n]).lower()}" for n in sorted(joins)) + ",waterlogged=false]")
                self.tally["measured rail"] += 1

    # -- benches, tables, raked seats ------------------------------------------
    def furniture(self, tables):
        """Boards at the height of a seat or a table: a slab in the lower half of a cell, or in the upper."""
        rows = [(f.storey, f.shape, high, self.table["tops"].get(f.material), y - self.w.lo[1]) for _, flat, high, y in self.boards for f in flat]
        rows += [(t["storey"], t["shape"], t["height"], self.table["tops"].get(t["table"]), None) for t in tables]
        for storey, shape, high, name, y in rows:
            corner = sh.get_coordinates(shape.minimum_rotated_rectangle)
            if not name or len(corner) < 4:
                continue
            x0, z0, x1, z1 = shape.bounds
            p = np.stack(np.meshgrid(np.arange(x0 + .05, x1, .1), np.arange(z0 + .05, z1, .1)), -1).reshape(-1, 2)
            p = p[sh.contains_xy(shape, *p.T)]
            if not len(p):
                continue
            cells, count = np.unique(np.floor(self.lies(storey, p)).astype(int), axis=0, return_counts=True)
            stand = []
            for (x, z), n in zip(cells.tolist(), count):
                feet = self.level(storey, x, z) if y is None else round(y)
                f = self.foot(x, z, feet) if feet is not None and n > 25 and self.inside(x, 1, z) else None
                if f is not None:
                    stand.append((x, f, z))
            stand = [c for c in stand if self.room.allows([c])] if high < .6 or not self.room.allows(stand) else stand
            for c in stand:                                      # each may close a gap the one before it left
                if self.room.allows([c]):
                    self.stand([c], f"{name}[type={'bottom' if high < .6 else 'top'},waterlogged=false]", "bench" if high < .6 else "table")
            if not stand:
                self.left["benches and tables: no room, or a wall is there"] += 1

    def raked(self, hall):
        """The rows of a theatre are there already, each on its step. Where a row has seats it is their colour, with the
        aisles between them in the carpet's. A row is one block deep, so a seat on it would be in the way."""
        look = self.table["raked"]
        plank = np.array([n.removeprefix("minecraft:").startswith(("oak_planks", "oak_slab")) for n in self.w.names])[self.w.block]
        e = hall.hall["extent"]
        corner = self.lies("2", hall.plan(np.array([e[0], e[1], e[0], e[1]]), 0) + np.outer(np.array([e[2], e[2], e[3], e[3]]), hall.ac))
        (x0, z0), (x1, z1) = np.floor(corner.min(0)).astype(int), np.ceil(corner.max(0)).astype(int)
        room = [i for i, k in enumerate(self.known) if k and k[3] in look["rooms"]]
        seats = sh.union_all([sh.Polygon(np.r_[w * (r - .5), w[::-1] * (r + .65)] @ np.array([hall.al, hall.ac]) + hall.o)
                              for r, _, a, b, _ in hall.hall["seats"] for t in [np.radians(np.linspace(a, b, 12))] for w in [np.c_[np.cos(t), np.sin(t)]]])
        x, y, z = np.argwhere(plank[x0:x1, :, z0:z1]).T
        x, z = x + x0, z + z0
        ring = hall.hall.get("outline") or [[e[0], e[2]], [e[1], e[2]], [e[1], e[3]], [e[0], e[3]]]
        ring = sh.Polygon(self.lies("2", np.array([hall.plan(*v) for v in ring])))
        ok = np.isin(self.here[x, y + 1, z], room) | np.isin(self.here[x, y, z], room) | sh.contains_xy(ring, x + .5, z + .5) & (self.room.K[x, y + 1, z] != SOLID)
        x, y, z = x[ok], y[ok], z[ok]
        # Which cells a seat covers: the plan carried here, sampled.
        a, b, c, d = seats.bounds
        p = np.stack(np.meshgrid(np.arange(a, c, STEP), np.arange(b, d, STEP)), -1).reshape(-1, 2)
        q = np.floor(self.lies("2", p[sh.contains_xy(seats, *p.T)])).astype(int)
        cells, count = np.unique(q, axis=0, return_counts=True)
        has = {tuple(c) for c, n in zip(cells.tolist(), count) if n >= 13}
        for i, j, k in zip(x.tolist(), y.tolist(), z.tolist()):
            what = "seat" if (i, k) in has else "carpet"
            self.w.turn([(i, j, k)], look[what][int("slab" in self.w.names[self.w.block[i, j, k]])])
            self.done[i, j, k] = True
            self.tally[f"measured rows: {what}"] += 1


class Room:
    """May something stand here? It keeps the walk of audit.py: what is reached now is reached after, a way that is two
    wide stays two wide, and no door, stair, ramp or junction of the walking network has it in the way."""

    def __init__(self, world, places, stairs=()):
        kind = np.array([audit.kind_of(n) if n else (AIR, 0) for n in world.names], np.uint8)
        self.K, self.F = kind[world.block, 0], kind[world.block, 1]
        self.w, self.way = world, np.zeros(world.block.shape, bool)
        way = [p for p in places["nodes"] if p] + [p for r in places.get("ramps", []) for p in r["cells"]] \
            + [p for s in stairs for k in ("path", "second") for p in s.get(k) or []]
        q = np.array(way, int).reshape(-1, 3) - world.lo
        q = q[((q > 1) & (q < np.array(world.block.shape) - 3)).all(1)]
        for k in (0, 1, 2):
            self.way[q[:, 0], q[:, 1] + k, q[:, 2]] = True
        self.step = ndimage.binary_dilation(np.isin(self.K, (audit.STAIR, audit.LADDER, SLAB)), np.ones((3, 5, 3)))
        # Nothing right before a door, or beside a step.
        near = ndimage.binary_dilation(np.isin(self.K, (DOOR, audit.STAIR, audit.LADDER)), ndimage.generate_binary_structure(3, 1))
        self.busy = self.way | near | np.pad(near, ((0, 0), (1, 0), (0, 0)))[:, :-1]

    def fill(self, c, name):
        self.K[c], self.F[c] = audit.kind_of(name)

    def free(self, part, y):
        """A row of cells without those that must stay clear, in the stretches that leaves."""
        out = [[]]
        for x, z in part:
            if self.busy[x, y, z] or self.busy[x, y + 1, z]:
                out.append([])
            else:
                out[-1].append((x, z))
        return [q for q in out if q]

    def shuts(self, cells):
        """May this door be glass? Only if every place round it is still reached, by a way that is not long."""
        return self.allows(cells, 24, door=True)

    def allows(self, cells, reach=12, door=False):
        q = np.array(cells)
        if len(q) == 0 or not door and (self.busy[tuple(q.T)].any() or self.w.block[tuple(q.T)].any()):
            return False
        lo, hi = np.maximum(q.min(0) - (reach, 3, reach), 0), q.max(0) + (reach + 1, 5, reach + 1)
        box = tuple(slice(a, b) for a, b in zip(lo, hi))
        K, F = self.K[box].copy(), self.F[box]
        before = audit.flood(K, F)
        wide = self.two(before >= 0)
        K[tuple((q - lo).T)] = SOLID
        after = audit.flood(K, F)
        if door:
            return self.same(before, after)
        still = self.two(after >= 0)
        less = (wide >= 0) & (still < 0) & (after >= 0)                      # still walked on, but no longer two wide
        return self.same(before, after) and self.same(wide, still) and less.sum() <= 3

    @staticmethod
    def two(stand):
        """The ways two blocks wide, each a number of its own."""
        a = np.pad(stand, ((0, 1), (0, 0), (0, 1)))
        square = a[:-1, :, :-1] & a[1:, :, :-1] & a[:-1, :, 1:] & a[1:, :, 1:]
        label, _ = ndimage.label(square, ndimage.generate_binary_structure(3, 1))
        out = np.full(stand.shape, -1)
        for i, k in ((0, 0), (1, 0), (0, 1), (1, 1)):
            part = np.zeros_like(label)
            part[i:, :, k:] = label[:label.shape[0] - i, :, :label.shape[2] - k]
            out = np.maximum(out, np.where(part > 0, part, -1))
        return out

    @staticmethod
    def same(before, after):
        """Does what is left still hang together as it did?"""
        both = (before >= 0) & (after >= 0)
        pair = np.unique(np.stack([before[both], after[both]]), axis=1)
        return len(np.unique(pair[0])) == pair.shape[1]

    def over_heads(self, cells):
        """Of these cells under a ceiling, those that no head and no stair needs."""
        if not cells:
            return []
        q = np.array(cells)
        stand = audit.flood(self.K, self.F) >= 0
        step = np.isin(self.K, (audit.STAIR, audit.LADDER, SLAB))
        near = lambda a: ndimage.maximum_filter(a, (3, 1, 3))                                    # noqa: E731
        no = near(stand | step)
        no[:, 1:] |= no[:, :-1].copy()                                    # someone stands here, or a block lower
        low = near(step)
        for k in (2, 3):
            no[:, k:] |= low[:, :-k]
        q = q[~no[tuple(q.T)] & ~self.busy[tuple(q.T)]]
        for _ in range(4):
            K = self.K.copy()
            K[tuple(q.T)] = SOLID
            gone = stand & ~(audit.flood(K, self.F) >= 0)
            hit = ndimage.maximum_filter(gone, (3, 7, 3))[tuple(q.T)]
            if not hit.any():
                break
            q = q[~hit]
        return [tuple(c) for c in q.tolist()]


def dress(world, rooms, plain, places, stairs, out, table):
    """Everything measured, onto a world whose rooms have their materials. Returns what was done, counted."""
    path = out / "halls.pkl"
    if not path.exists() or not table:
        print("nothing measured indoors: no halls.pkl. It needs parts/*/settle.pkl of build.py, then grounds.py", file=sys.stderr)
        return {}
    kept = pickle.loads(path.read_bytes())
    source, levels = kept["source"], {int(k): v for k, v in places["levels"].items()}
    d = Dress(world, rooms.here, rooms.known, plain, Carry(kept["maps"], places["origin"]), table, places, levels)
    d.room, d.want = Room(world, places, stairs), rooms.want
    d.guess = {f"minecraft:{w['band'][0]}" for w in rooms.want if "band" in w}
    floor = {}
    for r in places["inside"]:                                             # what a detached building stands on
        if r["cells"]:
            floor.setdefault(f"{r['number'][:2]}-{r['storey']}", collections.Counter())[r["cells"][0][1]] += len(r["cells"])
    halls = []
    for h in source.get("indoor-halls", {}).get("halls", []):
        own = next((k for k in h.get("floors", {}) if "-" in k), None)
        if own is None or own in floor:
            halls.append(Hall(h, levels, floor[own].most_common(1)[0][0] if own else 0))
    pieces = [(h, part, p) for h in halls for part, p in h.pieces()]
    for h in halls:
        d.wells(h)
    d.uprights([(h, p) for h, _, p in pieces if isinstance(p, Upright)])
    flats = collections.defaultdict(list)
    for h, part, p in pieces:
        if isinstance(p, Flat):
            flats[id(part), p.storey, round(p.h, 1)].append((h, part, p))
    d.flats([(v[0][0], v[0][1], [p for *_, p in v]) for v in flats.values()])
    named = d.doors(source.get("door-leaves", []))
    windows = source.get("room-windows", {"floors": {}, "lids": {}})
    d.windows(windows, named, halls)
    d.columns([(h, p) for h, _, p in pieces if isinstance(p, Post)])
    rows = [("1" if "-" not in b["floor"] else b["floor"], b["a"], b["b"], (np.nan, np.nan), None, table["lockers"], "lockers") for b in source.get("locker-banks", [])]
    for h in halls:
        for part in h.hall["parts"]:
            for b in part.get("banks", []) + part.get("racks", []) if part["shape"] in ("lockers", "racks") else ():
                rows.append((h.storey(b["foot"]), h.plan(*b["line"][0]), h.plan(*b["line"][1]), h.plan(*b["toward"]), float(h.y(b["foot"])),
                             d.block(part["material"], part["shape"]), part["shape"]))
    d.rows(rows)
    d.furniture([dict(storey=k, shape=sh.union_all([sh.Polygon(np.reshape(t, (3, 2))) for t in v["triangles"]]), height=v["height"], table=v["table"])
                 for k, lids in windows.get("lids", {}).items() for v in lids if "table" in v])
    for h in halls:
        if "seats" in h.hall and "seats" in h.hall.get("shows", ["seats"]):
            d.raked(h)
    if "-v" in sys.argv:
        for k, n in sorted(d.left.items()):
            print(f"  {k}: {n}")
    return dict(d.tally)
