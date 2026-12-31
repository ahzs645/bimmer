"""The buildings with no floor plans: residences, childcare, plants, workshops.

PGMaps has measured them in the LiDAR survey and in photos (`outside/*.json`): walls, roofs, windows
and doors, each in the axes of its own building. Here one becomes blocks in four steps:

1. It is turned to stand square to the grid, about its middle. Parts within ten degrees of
   square to the rest are made square; a wing that really stands at an angle keeps it.
2. Everything it encloses is filled, up to and with the roofs, half a block at a time.
3. It is hollowed out. So it is closed, however the parts met. Nobody drew what is in it: what one finds
   there is made up, by insides.py.
4. Windows and doors go into its outer blocks, as many blocks wide and high as in life, rounded.
"""
from __future__ import annotations

import collections
import json

import numpy as np
from scipy import ndimage
from scipy.spatial import ConvexHull

import insides
import source

M = "minecraft:"
BIG = 10 ** 6
SLABS = {"stone_bricks": "stone_brick_slab", "smooth_stone": "smooth_stone_slab", "andesite": "andesite_slab"} | {
    f"polished_{k}": f"polished_{k}_slab" for k in ("andesite", "diorite", "deepslate")}
# For a material that campus/outside.json does not name.
PALETTE = dict(white_concrete="cfd5d6", light_gray_concrete="7d7d73", gray_concrete="36393d", smooth_stone="9e9e9e", polished_diorite="c0c1c2",
               calcite="dfe0dc", white_terracotta="d1b2a1", terracotta="985e43", brown_terracotta="4d3323", light_gray_terracotta="876a61",
               cyan_terracotta="565b5b", smooth_sandstone="dfd6aa", spruce_planks="725430", jungle_planks="a07350", birch_planks="c0af79",
               mangrove_planks="753630", warped_planks="2b6963", dark_prismarine="335b4b", prismarine_bricks="63ab9e", clay="a0a6b3")


def rgb(text):
    return np.array([int(text.lstrip("#")[i:i + 2], 16) for i in (0, 2, 4)], float)


class Blocks:
    """PGMaps' material -> a block."""

    def __init__(self, page, keep):
        self.named = json.loads((keep.parent / "outside.json").read_text())["blocks"]
        self.real = json.loads((page / "building-materials.json").read_text())["materials"]

    def __getitem__(self, name):
        if name not in self.named:
            light = rgb(self.real[name]["light"]) if name in self.real else rgb("9e9e9e")
            self.named[name] = min(PALETTE, key=lambda b: ((rgb(PALETTE[b]) - light) ** 2).sum())
        return M + self.named[name]

    def light(self, name):
        return rgb(self.real[name]["light"]).mean() if name in self.real else 128


def covers(ring, x, z):
    """Which of the points lie in a ring (even-odd)."""
    ring, hit = np.asarray(ring, float), np.zeros(np.shape(x), bool)
    for (ax, az), (bx, bz) in zip(ring, np.roll(ring, -1, 0)):
        if az != bz:
            hit ^= ((az > z) != (bz > z)) & (x < (bx - ax) * (z - az) / (bz - az) + ax)
    return hit


def plane(points):
    """Height over (x, z) of the plane through some corners, or None where it stands upright."""
    p = np.asarray(points, float)
    a = np.c_[p[:, :2] - p[:, :2].mean(0), np.ones(len(p))]
    if np.linalg.svd(a[:, :2], compute_uv=False).min() < 0.05:
        return None
    k, *_ = np.linalg.lstsq(a, p[:, 2], rcond=None)
    middle = p[:, :2].mean(0)
    return lambda x, z: k[0] * (x - middle[0]) + k[1] * (z - middle[1]) + k[2]


def spots(group):
    """The corners of a group's walls, in plan metres."""
    ax, az = group["along"]
    q = [p[:2] for part in group["parts"] for p in part.get("ring") or part.get("line") or [q for f in part.get("faces", []) for q in f]] or [[0, 0]]
    q = np.array(q, float)
    return np.array(group["origin"]) + np.c_[q[:, 0] * ax + q[:, 1] * az, q[:, 0] * az - q[:, 1] * ax]


class Shell:
    """One building: a box of blocks round it, in cells of the site and half blocks of height."""

    def __init__(self, groups, to_cells, blocks, floor1, scale=1.0):
        self.blocks, first = blocks, groups[0]
        along, every = np.array(first["along"], float), np.concatenate([spots(g) for g in groups])
        o = (every.min(0) + every.max(0)) / 2
        self.middle = to_cells(o)
        there = to_cells(o + 5 * along) - to_cells(o - 5 * along)
        square = np.round(np.arctan2(there[1], there[0]) / (np.pi / 2)) * (np.pi / 2)
        self.turn = square - np.arctan2(along[1], along[0])
        self.o, self.floor1, self.parts, self.ways = o, floor1, [], []
        for g in groups:
            way = np.arctan2(g["along"][1], g["along"][0]) + self.turn
            near = np.round(way / (np.pi / 2)) * (np.pi / 2)
            way = near if abs(way - near) < np.radians(10) else way
            c, s = np.cos(self.turn), np.sin(self.turn)
            d = np.array(g["origin"], float) - o
            at = self.middle + (c * d[0] - s * d[1], s * d[0] + c * d[1])
            c, s = np.cos(way), np.sin(way)
            self.parts += [(p, at, np.array([[c, s], [s, -c]])) for p in g["parts"] if p.get("only") != "simple" and not g.get("months")]
            self.ways += [(p, at, np.array([[c, s], [s, -c]])) for p in g["parts"] if insides.is_door(p)]        # a door may be in one of two models only
        ends = np.concatenate([q[:, :2] for p in self.parts for q in self.corners(*p)])
        self.x0, self.z0 = np.floor(ends.min(0)).astype(int) - 2
        self.w, self.d = np.ceil(ends.max(0)).astype(int) + 3 - (self.x0, self.z0)
        self.z, self.x = np.mgrid[0:self.d, 0:self.w] + .5
        self.solid = {}                                       # y -> which material fills each cell there
        self.names, self.slabs = [""], {}
        self.roofs = np.full((self.d, self.w), -BIG)          # half blocks
        self.tiles = np.zeros((self.d, self.w), np.uint8)     # and what they are made of

    def corners(self, part, at, axes):
        """Every corner of a part, for the size of the box."""
        shape = part["shape"]
        if shape == "block":
            rings = [part["ring"]]
        elif shape == "box":
            rings = [[(b[i], b[j]) for i in (0, 1) for j in (2, 3)] for b in part["boxes"]]
        elif shape == "wall":
            rings = [part["line"]]
        elif shape == "face":
            rings = part["faces"]
        elif shape == "round":
            r = max(q[0] for q in part["profile"])
            rings = [[(part["middle"][0] + a * r, part["middle"][1] + b * r) for a in (-1, 1) for b in (-1, 1)]]
        else:
            return
        for ring in rings:
            for move in self.moves(part):
                yield self.placed([q[:2] for q in ring], move, at, axes)

    @staticmethod
    def moves(part):
        for by in part.get("at") or [0]:
            dt, du = (by, 0) if isinstance(by, (int, float)) else by
            for side in (1, -1) if part.get("mirror") else (1,):
                yield dt, du, side

    @staticmethod
    def placed(points, move, at, axes):
        dt, du, side = move
        q = np.asarray(points, float)[:, :2]
        return at + np.c_[q[:, 0] + dt, side * (q[:, 1] + du)] @ axes

    # -- filling ---------------------------------------------------------------
    def index(self, name):
        if name not in self.names:
            self.names.append(name)
        return self.names.index(name)

    def layer(self, y):
        return self.solid.setdefault(int(y), np.zeros((self.d, self.w), np.uint8))

    def fill(self, mask, low, top, name):
        """Metres over floor 1 -> whole blocks of a material."""
        k, low = self.index(name), int(np.rint(low))
        top = np.broadcast_to(np.rint(top).astype(int), mask.shape)
        for y in range(low, int(top[mask].max(initial=low))):
            here = mask & (y < top)
            self.layer(y)[here] = k

    def mask(self, ring):
        ring = np.asarray(ring, float) - (self.x0, self.z0)
        hit = covers(ring, self.x, self.z)
        if not hit.any():                                     # thinner than a block: the cells along it
            ends = ring[[0, np.hypot(*(ring - ring[0]).T).argmax()]]
            n = int(np.hypot(*(ends[1] - ends[0])) * 3) + 2
            line = np.linspace(*ends, n) * .9 + ring.mean(0) * .1
            c = np.clip(np.floor(line).astype(int), 0, (self.w - 1, self.d - 1))
            hit[c[:, 1], c[:, 0]] = True
        return hit

    def lay(self):
        order = dict(block=0, box=0, wall=0, round=0, face=1, panes=2)
        for part, at, axes in sorted((p for p in self.parts if p[0]["shape"] in order), key=lambda p: order[p[0]["shape"]]):
            for move in self.moves(part):
                getattr(self, part["shape"])(part, lambda q: self.placed(q, move, at, axes))
        self.clean()
        return self

    def clean(self):
        """Walls end under their roof: rounding leaves some a block too high. A chimney goes on, and stays."""
        for r, c in np.argwhere(self.roofs > -BIG):
            y, odd = divmod(int(self.roofs[r, c]), 2)
            over = [q for q in range(y + odd, y + odd + 4) if q in self.solid and self.solid[q][r, c]]
            if over and max(over) <= y + odd + 1:
                for q in over:
                    self.solid[q][r, c] = 0
                over = []
            if not over:
                self.layer(y - 1 + odd)[r, c] = self.tiles[r, c]
                if odd:
                    self.slabs.setdefault(y, np.zeros(self.x.shape, np.uint8))[r, c] = self.tiles[r, c]
                # A steep roof shows more than its top: tiles down to the lowest roof beside it.
                by = [self.roofs[r + a, c + b] for a, b in ((0, 1), (1, 0), (0, -1), (-1, 0)) if self.roofs[r + a, c + b] > -BIG]
                for q in range(max(min(by, default=2 * y) // 2, y - 3), y - 1):
                    if self.layer(q)[r, c]:
                        self.layer(q)[r, c] = self.tiles[r, c]

    def small(self, part, *sizes):
        return sum(s >= 0.6 for s in sizes) < 2 or part.get("only") == "real" and min(sizes) < 0.6

    def block(self, part, place):
        ring, to = part["ring"], part["to"]
        q = np.array(ring, float)
        if self.small(part, *np.ptp(q, 0), np.max(to) - part["from"]):
            return
        ring = place(ring)
        mask, top = self.mask(ring), np.full(self.x.shape, np.max(to), float)
        if isinstance(to, list) and (h := plane(np.c_[ring, to])):
            top = np.clip(h(self.x + self.x0, self.z + self.z0), min(to), max(to))
        self.fill(mask, part["from"], np.maximum(top, np.rint(part["from"]) + (np.max(to) - part["from"] > .5)), part["material"])
        if part.get("roof"):
            self.cap(mask, top, part["roof"]["material"])

    def box(self, part, place):
        for t0, t1, u0, u1, h0, h1 in part["boxes"]:
            if not self.small(part, t1 - t0, u1 - u0, h1 - h0):
                self.fill(self.mask(place([(t0, u0), (t1, u0), (t1, u1), (t0, u1)])), h0, max(h1, np.rint(h0) + 1), part["material"])

    def wall(self, part, place):
        line = place(part["line"])
        if np.hypot(*(line[0] - line[-1])) < 0.1 or len(line) > 3:         # it goes round something
            self.fill(self.mask(line), part["from"], part["to"], part["material"])
            return
        for a, b in zip(line, line[1:]):
            self.fill(self.mask([a, b, b, a]), part["from"], part["to"], part["material"])

    def round(self, part, place):
        turn = part.get("arc") or (0, 360)
        if turn[1] - turn[0] < 359:
            return
        (x, z), = place([part["middle"]])
        far = np.hypot(self.x + self.x0 - x, self.z + self.z0 - z)
        r, h = np.array(part["profile"], float).T
        if r.max() < 0.3 or np.ptp(h) < 0.5:
            return
        order = np.argsort(h, kind="stable")
        for y in range(int(np.rint(h.min())), max(int(np.rint(h.max())), int(np.rint(h.min())) + 1)):
            wide = np.interp(y + .5, h[order], r[order])
            here = far <= max(wide, far.min() + 1e-6)
            if wide > 0.2:
                self.layer(y)[here] = self.index(part["material"])

    def cap(self, mask, heights, name):
        """The top of a roof: half blocks where its material has a slab, and full underneath."""
        half = np.rint(2 * np.where(mask, heights, 0)).astype(int)
        if self.blocks[name][len(M):] not in SLABS:
            half = half + half % 2
        k = self.index(name)
        for h in np.unique(half[mask]):
            here = mask & (half == h) & (h >= self.roofs - 40)
            y = int(h) // 2
            if h % 2:
                put = here & (self.layer(y) == 0)
                self.layer(y)[put] = k
                self.slabs.setdefault(y, np.zeros(mask.shape, np.uint8))[put] = k
            self.layer(y - 1)[here] = k
        # What the roof is over is filled up to it, so that the space under it is closed and hollow.
        low = int(min(self.solid))
        for r, c in np.argwhere(mask):
            y = half[r, c] // 2 - 2
            under = next((q for q in range(y, max(y - 7, low) - 1, -1) if q in self.solid and self.solid[q][r, c]), None)
            if under is not None:
                for q in range(under + 1, y + 1):
                    self.layer(q)[r, c] = self.solid[under][r, c]
        self.tiles = np.where(mask & (half >= self.roofs), k, self.tiles)
        self.roofs = np.where(mask, np.maximum(self.roofs, half), self.roofs)

    def face(self, part, place):
        for face in part["faces"]:
            q = np.array(face, float)
            if part.get("only") == "real" and np.ptp(q, 0).max() < 2 or np.sort(np.ptp(q, 0))[1] < 0.6:
                continue                                      # a letter, a strut, the edge of a sign
            ring = place(q[:, :2])
            height = plane(np.c_[ring, q[:, 2]])
            if height is None or np.abs(np.diff([height(*ring[0]), height(*(ring[0] + (1, 0))), height(*(ring[0] + (0, 1)))])).max() > 6:
                self.upright(np.c_[ring, q[:, 2]], part["material"])
                continue
            hit = covers(ring - (self.x0, self.z0), self.x, self.z)
            if hit.any():
                self.cap(hit, np.clip(height(self.x + self.x0, self.z + self.z0), q[:, 2].min(), q[:, 2].max()), part["material"])

    def upright(self, corners, name):
        """A flat upright shape, as a gable: it colours the wall it is on."""
        line = corners[:, :2] - corners[0, :2]
        i = np.hypot(*line.T).argmax()
        long = np.hypot(*line[i])
        if long < 0.6:
            return
        way = line[i] / long
        s = line @ way
        n = int((s.max() - s.min()) * 2) + 1
        ss, hh = np.meshgrid(np.linspace(s.min(), s.max(), n), np.arange(np.floor(corners[:, 2].min()), np.ceil(corners[:, 2].max())) + .5)
        hit = covers(np.c_[s, corners[:, 2]], ss, hh)
        for a, h in zip(ss[hit], hh[hit]):
            x, z = corners[0, :2] + way * a - (self.x0, self.z0)
            side = np.array([way[1], -way[0]])
            for k in (.4, -.4):
                c, r = np.floor((x, z) + side * k).astype(int)
                layer = self.solid.get(int(np.floor(h)))
                if layer is not None and 0 <= r < self.d and 0 <= c < self.w and layer[r, c]:
                    layer[r, c] = self.index(name)

    def panes(self, part, place):
        """Windows and doors: whole blocks of the wall's outer side."""
        a, b, out = place([part["line"][0], part["line"][1], np.array(part["line"][0]) + self.right(part["line"])])
        way, side = (b - a) / np.hypot(*(b - a)), out - a
        k = self.index(part["material"])
        axis = int(abs(way[1]) > abs(way[0]))
        square = abs(way[axis]) > .999
        for s0, s1, h0, h1 in part["panes"]:
            if min(s1 - s0, h1 - h0) < 0.35 or part.get("only") == "real" and min(s1 - s0, h1 - h0) < 0.6:
                continue
            tall = max(int(np.rint(h1 - h0)), 1)
            low = int(np.rint((h0 + h1) / 2 - tall / 2))
            wide = max(int(np.rint(s1 - s0)), 1)
            if square:
                middle = a + way * (s0 + s1) / 2
                first = int(np.rint(middle[axis] - wide / 2))
                n = side[1 - axis]
                row = int(np.ceil(a[1 - axis] - .5)) - (n > 0)
                cells = [(first + i, row) if axis == 0 else (row, first + i) for i in range(wide)]
            else:
                cells = {tuple(np.floor(a + way * s - side * .4).astype(int)) for s in np.arange(s0 + .25, s1, .5)}
            back = np.rint(side).astype(int) if square else np.zeros(2, int)
            for x, z in cells:
                for y in range(low, low + tall):
                    layer = self.solid.get(y)
                    for step in (0, 1, -1):                   # a block further in, or out, if the wall is there
                        c, r = x - self.x0 - step * back[0], z - self.z0 - step * back[1]
                        if layer is not None and 0 <= r < self.d and 0 <= c < self.w and layer[r, c]:
                            layer[r, c] = k
                            break

    @staticmethod
    def right(line):
        (a, b), (c, d) = line[0][:2], line[1][:2]
        run = np.hypot(c - a, d - b)
        return np.array([(d - b) / run, -(c - a) / run])

    # -- the outcome -------------------------------------------------------------
    def volume(self):
        """(lowest y over floor 1, [y, z, x] of materials, which are slabs)"""
        low, top = min(self.solid), max(self.solid)
        v = np.stack([self.layer(y) for y in range(low, top + 1)])
        s = np.stack([self.slabs.get(y, np.zeros(self.x.shape, np.uint8)) for y in range(low, top + 1)])
        return low, v, (s == v) & (v > 0)             # a wall that came after the half block is whole


def outside(page, keep):
    """The outside of the buildings that do have floor plans, with a block for every material. The first part that
    fits a place has it, else the building's own; finish.py uses it."""
    path = page / "building-materials.json"
    if not path.exists():
        return []
    blocks = Blocks(page, keep)
    return [dict(model=b["model"], outline=b.get("outline"), faces={k: blocks[v] for k, v in b["faces"].items() if k in ("wall", "edge", "roof")},
                 parts=[{**p, "material": blocks[p["material"]]} for p in b.get("parts", []) if {"wall", "edge", "roof"} & set(p["on"])])
            for b in json.loads(path.read_text())["buildings"]]


def groups_of(page):
    """{building number: its groups}, for the buildings that no drawing has."""
    out = collections.defaultdict(list)
    for path in sorted((page / "outside").glob("*.json")):
        for g in json.loads(path.read_text())["groups"]:
            if g["on"] == "site" and not g.get("months"):
                out[g["building"]].append(g)
    return out


def separate(groups, reach=9.0):
    """Groups of one number that stand apart are buildings of their own: a silo, a shed, a greenhouse."""
    at, left, out = {g["id"]: spots(g) for g in groups}, list(groups), []
    while left:
        now = [left.pop(0)]
        for g in now:
            for o in list(left):
                if np.hypot(*(at[g["id"]][:, None] - at[o["id"]][None]).reshape(-1, 2).T).min() < reach:
                    now.append(o)
                    left.remove(o)
        out.append(now)
    return out


def build(ground, page, keep):
    """Put them all on the site. Returns the cells they cover."""
    g, blocks = ground, Blocks(page, keep)
    g.insides = []
    covered, report = np.zeros(g.shape, bool), {}
    z, x = np.mgrid[0:g.shape[0], 0:g.shape[1]] + .5
    for number, groups in sorted(groups_of(page).items()):
        for some in separate(groups):
            for group in some:                                # where it is before it is turned: nothing else is there
                hull = g.to_cells(spots(group)[ConvexHull(spots(group)).vertices]) if len(spots(group)) > 3 else None
                if hull is not None:
                    covered |= covers(hull, x, z)
            shell = Shell(some, g.to_cells, blocks, g.floor1, g.scale).lay()
            low, v, slabs = shell.volume()
            r, c = np.mgrid[0:shell.d, 0:shell.w] + np.array([shell.z0, shell.x0])[:, None, None]
            on = (r > 5) & (c > 5) & (r < g.shape[0] - 5) & (c < g.shape[1] - 5)
            rr, cc = np.clip(r, 0, g.shape[0] - 1), np.clip(c, 0, g.shape[1] - 1)
            on &= g.soft[rr, cc] & (g.ring[rr, cc] == -BIG)
            if on.sum() < 0.5 * on.size and (v.any(0) & on).sum() < 0.8 * v.any(0).sum():
                report[some[0]["id"]] = "off the map"
                continue
            v = np.where(on, v, 0)
            # The heights are true over floor 1; the ground here may be shifted a little.
            under = v.any(0)
            shift = int(np.rint(np.median((g.want - g.true)[rr, cc][under])))
            y0 = g.level1 + low + shift
            foot = np.rint(g.want[rr, cc]).astype(int)
            lowest = np.where(under, (v > 0).argmax(0) + y0, BIG)
            highest = np.where(under, len(v) - 1 - (v[::-1] > 0).argmax(0) + y0, -BIG)
            sunk = under & (highest <= foot + 1)              # nothing of it shows
            under &= ~sunk
            v = np.where(sunk, 0, v)
            base = under & (lowest <= foot + 1)               # it stands on the ground: the rest hangs over it
            base = ndimage.binary_fill_holes(base)
            level = int(np.median(foot[base])) if base.any() else 0
            full = v > 0
            inner = ndimage.binary_erosion(full, np.ones((3, 3, 3)))
            ys = np.arange(len(v)) + y0
            inner &= (ys != level - 1)[:, None, None]
            v = np.where(inner, 0, v)
            deep = int(foot[base].min(initial=level)) - 3
            names = [M + "air"] + [blocks[n] for n in shell.names[1:]]
            for k, y in enumerate(ys):
                if y < deep or y >= g.block.shape[0]:
                    continue
                for n in np.unique(v[k]):
                    if n:
                        for flat in (False, True):
                            here = (v[k] == n) & (slabs[k] == flat)
                            if here.any():
                                name = names[n] if not flat else f"{M}{SLABS[names[n][len(M):]]}[type=bottom,waterlogged=false]"
                                g.block[y, rr[here], cc[here]] = g.id(name)
            # Walls that end over the ground go down into it.
            edge = base & ~ndimage.binary_erosion(base)
            for a, b in np.argwhere(edge):
                q = lowest[a, b]
                n = names[v[q - y0, a, b]] if q < BIG and v[q - y0, a, b] else M + "stone_bricks"
                for y in range(deep, min(q, foot[a, b] + 1) if q < BIG else foot[a, b] + 1):
                    g.block[y, rr[a, b], cc[a, b]] = g.id(n)
            hangs = under & ~base
            g.roof_over[rr[hangs], cc[hangs]] = np.minimum(g.roof_over[rr[hangs], cc[hangs]], lowest[hangs])
            g.other[rr[base], cc[base]] = 1 + len(report)
            covered[rr[base], cc[base]] = True
            g.soft[rr[base], cc[base]] = False
            q = np.argwhere(base).mean(0) if base.any() else (0, 0)
            here = report[some[0]["id"]] = dict(blocks=int(base.sum()), height=int(ys[-1] + 1 - level), at=[int(q[1] + shell.x0), int(q[0] + shell.z0)])
            whole = np.zeros((len(g.block), *full.shape[1:]), bool)
            whole[y0:y0 + len(full)] = full[:len(whole) - y0]
            made = insides.Inside(g, shell, whole, base, lowest, g.level1 + shift, number).build()
            if made:
                here["inside"] = made["report"]
                g.insides.append(dict(made, id=some[0]["id"]))
    return covered, report
