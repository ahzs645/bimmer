"""What stands out of the buildings that do have floor plans: canopies, porches, deep roof edges, the columns
under them, and what stands on their roofs: plant rooms, vents, raised roofs.

PGMaps has measured these (`outside/*.json`), part by part, each group in the axes of its building. shells.py
builds whole buildings from the same files. Here the building stands already, turned square and moved, so:

1. Parts that touch are one thing. It is carried as a solid piece, with the spot of the building that it is
   nearest to, and turned square with it. Heights go with the storeys, which are 4 blocks here.
2. It is filled in half blocks. A part counts if it is about half a block or more in two directions; bars,
   letters, sills and pipes are left out. A flat roof becomes a slab at the nearest half block.
3. Only what is new is kept: over a roof of ours what rises from it, over open ground what hangs there. Walls,
   steps, planters and terraces stay with the stages that build the ground and the walls.
4. Three clear blocks stay over all ground, paths and terraces. Nothing goes before a window or near a door.
   The thing moves by a block or two if that helps, and what is still in the way is left out.
5. A column goes under a roof only where it stands on lawn or paving and leaves the way beside it two wide.
6. What then touches nothing that stands is left out: nothing floats.
"""
from __future__ import annotations

import collections
import json

import numpy as np
from scipy import ndimage
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import connected_components

import audit
import shells
from shells import BIG, M, covers, plane

HALF = 0.5                 # how big a part has to be in two directions, in metres
NEAR = 0.4                 # parts nearer than this are one thing
SIDES = ((0, 1), (0, -1), (1, 0), (-1, 0))
CRUMB = 4                  # fewer blocks than this are nothing
THICK = 0.7                # a column from here on is a whole block, a thinner one a post
THIN = {"mangrove": "mangrove_fence", "jungle": "jungle_fence", "spruce": "spruce_fence", "birch": "birch_fence", "iron": "iron_bars",
        "white_concrete": "diorite_wall", "prismarine": "warped_fence"}
# Half blocks for materials without a slab of their own, the nearest in colour; and thin columns.
SLABS = shells.SLABS | {k: k + "_slab" for k in ("cobblestone", "diorite", "smooth_sandstone", "cut_sandstone")} | {
    f"{w}_planks": f"{w}_slab" for w in ("jungle", "spruce", "birch", "mangrove", "warped", "cherry", "oak")} | {
    "white_concrete": "smooth_quartz_slab", "calcite": "smooth_quartz_slab", "smooth_quartz": "smooth_quartz_slab", "iron_block": "polished_diorite_slab",
    "light_gray_concrete": "smooth_stone_slab", "gray_concrete": "polished_deepslate_slab", "cyan_terracotta": "polished_deepslate_slab",
    "clay": "polished_andesite_slab", "white_terracotta": "cherry_slab", "dark_prismarine": "warped_slab", "prismarine_bricks": "warped_slab",
    "stripped_spruce_wood": "spruce_slab", "terracotta": "jungle_slab", "light_gray_terracotta": "spruce_slab", "polished_deepslate": "polished_deepslate_slab"}


def prisms(part):
    """A part as upright pieces, each (corners along and across, lowest, highest or one for each corner, how it stands).
    `solid` fills its plan, `sheet` is flat and lies, `skin` is flat and stands. None of what is too small."""
    shape, big = part["shape"], lambda *s: sum(v >= HALF for v in s) >= 2                              # noqa: E731
    if shape == "block":
        q, top = np.array(part["ring"], float), part["to"]
        if big(*np.ptp(q, 0), np.max(top) - part["from"]):
            yield q, part["from"], top, "solid"
    elif shape == "box":
        for t0, t1, u0, u1, h0, h1 in part["boxes"]:
            if big(t1 - t0, u1 - u0, h1 - h0):
                yield np.array([(t0, u0), (t1, u0), (t1, u1), (t0, u1)], float), h0, h1, "solid" if min(t1 - t0, u1 - u0) >= HALF else "skin"
    elif shape == "wall":
        for a, b in zip(part["line"], part["line"][1:]):
            if big(np.hypot(a[0] - b[0], a[1] - b[1]), part["to"] - part["from"]):
                yield np.array([a[:2], b[:2]], float), part["from"], part["to"], "skin"
    elif shape == "beam":
        for a, b in part["lines"]:
            a, b = np.array(a, float), np.array(b, float)
            wide, tall = part["size"]
            run = np.hypot(*(b - a)[:2])
            if run > HALF and abs(a[2] - b[2]) < run and max(wide, tall) >= HALF:
                side = np.array([a[1] - b[1], b[0] - a[0]]) / run * wide / 2
                yield np.array([a[:2] - side, b[:2] - side, b[:2] + side, a[:2] + side]), min(a[2], b[2]) - tall / 2, \
                    np.array([a[2], b[2], b[2], a[2]]) + tall / 2, "solid" if wide >= HALF else "skin"
    elif shape == "face":
        for face in part["faces"]:
            q = np.array(face, float)
            if not big(*np.ptp(q, 0)):
                continue
            h = plane(q)
            steep = h is None or max(abs(h(1, 0) - h(0, 0)), abs(h(0, 1) - h(0, 0))) > 3
            if not steep:
                yield q[:, :2], None, q[:, 2], "sheet"
            else:                                             # as wide as it is, up to its own top along it
                long = q[:, :2] - q[0, :2]
                way = long[np.hypot(*long.T).argmax()]
                s = long @ way / max(np.hypot(*way), 1e-9)
                if np.ptp(s) >= HALF:
                    yield np.c_[s, q[:, 2]], (q[0, :2], way / np.hypot(*way)), None, "gable"
    elif shape == "round":
        r, h = np.array(part["profile"], float).T
        a, b = part.get("arc") or (0, 360)
        inner = r.min() if b - a < 359 or len(r) > 1 and (h[-1] < h.max() - 1e-6 or r[0] > 0 and r[-1] > 0) else 0
        if big(2 * r.max(), 2 * r.max(), np.ptp(h)) and (b - a > 359 or np.ptp(r) >= HALF):
            t = np.radians(np.linspace(a, b, max(int((b - a) / 6), 3)))
            ring = np.c_[np.cos(t), np.sin(t)] * r.max() + part["middle"]
            if b - a < 359:
                ring = np.concatenate([ring, (np.c_[np.cos(t), np.sin(t)] * inner + part["middle"])[::-1]])
            yield ring, h.min(), h.max(), "solid"


def posts(part):
    """Upright and slender: (place of its foot, lowest, highest, how thick)."""
    if part["shape"] == "box":
        for t0, t1, u0, u1, h0, h1 in part["boxes"]:
            if .15 <= min(t1 - t0, u1 - u0) and max(t1 - t0, u1 - u0) <= 1.5 and h1 - h0 >= 1.5:
                yield np.array([(t0 + t1) / 2, (u0 + u1) / 2]), h0, h1, max(t1 - t0, u1 - u0)
    elif part["shape"] == "round" and not part.get("arc"):
        r, h = np.array(part["profile"], float).T
        if .1 <= np.median(r) <= .75 and np.ptp(h) >= 1.5:
            yield np.array(part["middle"], float), h.min(), h.max(), 2 * np.median(r)
    elif part["shape"] == "block":
        q = np.array(part["ring"], float)
        if .15 <= np.ptp(q, 0).min() and np.ptp(q, 0).max() <= 1.5 and np.max(part["to"]) - part["from"] >= 1.5:
            yield q.mean(0), part["from"], np.max(part["to"]), np.ptp(q, 0).max()
    elif part["shape"] == "beam":
        for a, b in part["lines"]:
            a, b = sorted((np.array(a, float), np.array(b, float)), key=lambda p: p[2])
            if min(part["size"]) >= .15 and b[2] - a[2] >= 1.5 and np.hypot(*(b - a)[:2]) < .5 * (b[2] - a[2]):
                yield (a[:2] + b[:2]) / 2, a[2], b[2], max(part["size"])


def pieces(group):
    """The parts of a group that count, as (material, prism or post, its copies), in things that touch."""
    out = []
    for number, part in enumerate(group["parts"]):
        if part.get("only"):                                  # detail of the finer look, or a stand-in for it
            continue
        for move in shells.Shell.moves(part):
            put = lambda q, m=move: np.c_[np.asarray(q)[..., 0] + m[0], m[2] * (np.asarray(q)[..., 1] + m[1])]                # noqa: E731
            stands = list(posts(part))
            for foot, low, top, thick in stands:
                out.append(dict(material=part["material"], ring=put([foot]), low=low, top=top, how="post", thick=thick, part=number))
            if stands:
                continue
            for ring, low, top, how in prisms(part):
                if how == "gable":
                    a, way = low
                    ends = put([a + way * ring[:, 0].min(), a + way * ring[:, 0].max()])
                    out.append(dict(material=part["material"], ring=ends, low=ring[:, 1].min(), top=ring[:, 1].max(), how="gable",
                                    outline=ring - (ring[:, 0].min(), 0), part=number))
                else:
                    out.append(dict(material=part["material"], ring=put(ring), low=low, top=top, how=how, part=number))
    for p in out:
        p["high"] = float(np.max(p["top"]))
        p["deep"] = float(np.min(p["top"]) - .25 if p["low"] is None else p["low"])
    return touching(out)


def touching(out):
    """Items that touch are one thing."""
    lo = np.array([[*p["ring"].min(0), p["deep"]] for p in out]).reshape(-1, 3) - NEAR / 2
    hi = np.array([[*p["ring"].max(0), p["high"]] for p in out]).reshape(-1, 3) + NEAR / 2
    left, things = set(range(len(out))), []
    while left:
        now = [left.pop()]
        for i in now:
            near = [j for j in left if (lo[j] <= hi[i]).all() and (lo[i] <= hi[j]).all()]
            left -= set(near)
            now += near
        things.append([out[i] for i in sorted(now)])
    return things


class Thing:
    """Parts that touch, as half blocks: `full` [half block of height, z, x] is the number of the item there, from 1."""

    def __init__(self, items, to_cells, up):
        self.items, self.posts = items, []
        rings = [to_cells(p["ring"]) for p in items]
        every = np.concatenate(rings)
        self.x0, self.z0 = np.floor(every.min(0)).astype(int) - 2
        w, d = np.ceil(every.max(0)).astype(int) + 3 - (self.x0, self.z0)
        self.z, self.x = np.mgrid[0:d, 0:w] + .5
        self.h0 = 2 * int(np.floor(up(min(p["deep"] for p in items)))) - 2
        tall = 2 * int(np.ceil(up(max(p["high"] for p in items)))) + 4 - self.h0
        self.full = np.zeros((tall, d, w), np.uint16)
        self.at = np.zeros((tall, d, w), "f4")                # how high the top of that item is there
        half = np.arange(tall) / 2 + self.h0 / 2 + .25
        order, plates = dict(solid=0, sheet=1, gable=2, skin=3), None
        for i in sorted(range(len(items)), key=lambda i: order.get(items[i]["how"], 9)):
            p, ring = items[i], rings[i]
            if p["how"] == "post":
                self.posts.append((ring[0], up(p["low"]), up(p["high"]), p["thick"], p["material"]))
                continue
            ring = ring - (self.x0, self.z0)
            if p["how"] in ("skin", "gable"):
                if plates is None:
                    plates = (self.full > 0).any(0)
                for (a, b), low, high in zip(*self.line(p, ring, up)):
                    if high - low < 1 and plates[max(b - 1, 0):b + 2, max(a - 1, 0):a + 2].any():
                        continue                              # the edge of a plate is the plate's
                    on = (half > low) & (half < high)
                    self.full[on, b, a], self.at[on, b, a] = i + 1, high
                continue
            hit = covers(ring, self.x, self.z)
            if not hit.any():
                c = np.clip(np.floor(ring.mean(0)).astype(int), 0, (w - 1, d - 1))
                hit[c[1], c[0]] = True
            top = np.full(hit.shape, p["high"])
            if np.ndim(p["top"]) and (h := plane(np.c_[ring, p["top"]])):
                top = np.clip(h(self.x, self.z), np.min(p["top"]), p["high"])
            for b, a in np.argwhere(hit):
                high = up(top[b, a])
                on = np.zeros(tall, bool) if p["how"] == "sheet" else (half > up(p["low"])) & (half < high)
                if not on.any():
                    on[int(np.clip(np.rint(2 * high) - self.h0 - 1, 0, tall - 1))] = True
                if p["how"] == "sheet":                       # the upper of a roof and its underside
                    on &= self.at[:, b, a] < high
                self.full[on, b, a], self.at[on, b, a] = i + 1, high
        self.how = np.array(["", *(p["how"] for p in items)])
        flat = (self.how == "sheet")[self.full]
        self.full[:-1][flat[:-1] & flat[1:]] = 0
        self.low = np.array([0, *(int(np.floor(up(p["deep"]))) for p in items)])

    def line(self, p, ring, up):
        """The cells along something that stands and is thin, with its lowest and highest there."""
        if len(ring) == 4:                                    # its middle line
            ring = (ring[[0, 3]] + ring[[1, 2]]) / 2 if np.hypot(*(ring[0] - ring[1])) < np.hypot(*(ring[1] - ring[2])) else (ring[[0, 1]] + ring[[3, 2]]) / 2
        n = max(int(np.hypot(*(ring[1] - ring[0])) * 4), 1)
        s = (np.arange(n) + .5) / n
        c = np.floor(ring[0] + s[:, None] * (ring[1] - ring[0])).astype(int)
        if p["how"] == "skin":
            return c, [up(p["deep"])] * n, [up(p["high"])] * n
        line = p["outline"]
        hh = np.linspace(line[:, 1].min(), line[:, 1].max(), 60)
        hit = covers(line, *np.meshgrid(s * line[:, 0].max(), hh)).T
        return c, [up(hh[v].min()) if v.any() else BIG for v in hit], [up(hh[v].max()) if v.any() else -BIG for v in hit]


class Canopies:
    def __init__(self, ground, page, keep):
        self.g, self.page = ground, page
        self.blocks = shells.Blocks(page, keep)
        kinds = [audit.kind_of(n) if i else (0, 0) for i, n in enumerate(ground.names)]
        kind, face = (np.array([c[k] for c in kinds], np.uint8) for k in (0, 1))
        K, F = (np.ascontiguousarray(np.pad(v[ground.block], ((0, 4), (0, 0), (0, 0))).transpose(2, 0, 1)) for v in (kind, face))
        K[K == audit.LADDER] = audit.AIR
        label = audit.flood(K, F)
        self.walk = (label == np.bincount(label[label >= 0]).argmax()).transpose(1, 2, 0)[:-4]         # where people get to
        self.solid = kind[ground.block] != audit.AIR
        self.door = kind[ground.block] == audit.DOOR
        self.glass = np.array(["glass" in n for n in ground.names])[ground.block] | self.door
        tall = np.arange(len(self.solid))[:, None, None]
        self.top = np.where(self.solid, tall, -1).max(0)      # the highest block that stands there
        self.reach = np.where(self.walk, tall, -1).max(0)     # and the highest floor people get to
        self.terrace = self.way()
        self.done, self.whose, self.posts, self.wanted, self.report = {}, {}, {}, [], collections.Counter()

    def way(self):
        """Under the open sky, and joined to the ground: a terrace or a deck is, a roof with a door onto it is not."""
        on, ids = self.reach >= self.top, np.arange(self.top.size).reshape(self.top.shape)
        a, b = [], []
        for one, two in (((slice(None), slice(None, -1)), (slice(None), slice(1, None))), ((slice(None, -1), slice(None)), (slice(1, None), slice(None)))):
            ok = on[one] & on[two] & (np.abs(self.reach[one] - self.reach[two]) <= 1)
            a.append(ids[one][ok]), b.append(ids[two][ok])
        a, b = np.concatenate(a), np.concatenate(b)
        _, part = connected_components(coo_matrix((np.ones(len(a), bool), (a, b)), (ids.size,) * 2), directed=False)
        part = part.reshape(self.top.shape)
        return on & np.isin(part, np.unique(part[on & self.g.soft]))

    def heights(self, on):
        """Metres over the first floor of a drawing -> blocks of the site, as finish.py has it."""
        part = self.g.parts["main" if on == "main" else on]
        up = {int(h) / 1000: int(y + part.shift[1]) for h, y in part.places["levels"].items()}
        first = 0 if on == "main" else min(up)
        h, y = np.array(sorted((h - first, y) for h, y in up.items()), float).T
        y = np.maximum.accumulate(y)
        return lambda v: float(np.interp(v, h, y) + max(v - h[-1], 0) + min(v - h[0], 0))

    def carried(self, group, items):
        """Along and across of a group -> cells of the site: turned square with the spot of the building it is nearest to."""
        g, part = self.g, self.g.parts["main" if group["on"] == "main" else group["on"]]
        (ax, az), o = group["along"], np.array(group["origin"], float)
        plan = lambda q: o + np.c_[q[:, 0] * ax + q[:, 1] * az, q[:, 0] * az - q[:, 1] * ax]                 # noqa: E731
        put = g.to_cells if group["on"] == "main" else lambda q: part.point(part.map.forward(q) - part.origin)
        code = list(g.parts).index("main" if group["on"] == "main" else group["on"])
        every = np.concatenate([plan(p["ring"]) for p in items])
        ours = np.argwhere(g.hard & (g.plan[0] == code))
        there = g.plan[1:, ours[:, 0], ours[:, 1]].T
        some = every[:: max(len(every) // 300, 1)]
        far = np.min([np.hypot(*(there - q).T) for q in some], 0) + .1 * np.hypot(*(there - (every.min(0) + every.max(0)) / 2).T)
        near = there[np.argsort(far)[:200:4]]                 # spots of the building; the middle one of what they say counts
        way = put(near + (3, 0)) - put(near - (3, 0))
        turn = np.angle(np.median(np.exp(1j * np.arctan2(way[:, 1], way[:, 0])).view(float).reshape(-1, 2), 0) @ (1, 1j))
        lie = turn + np.arctan2(az, ax)
        square = np.round(lie / (np.pi / 2)) * (np.pi / 2)
        turn += square - lie if abs(square - lie) < np.radians(10) else 0
        turned = np.array([[np.cos(turn), np.sin(turn)], [-np.sin(turn), np.cos(turn)]])
        move = np.median(put(near) - near @ turned, 0)
        return lambda q: plan(np.asarray(q, float)) @ turned + move

    def fits(self, t, by=(0, 0, 0)):
        """Which half blocks of a thing are new and in nobody's way, moved `by` (east, up, south)."""
        g, (n, b, a) = self.g, np.nonzero(t.full)
        x, y, z = t.x0 + a + by[0], (t.h0 + n) // 2 + by[1], t.z0 + b + by[2]
        ok = (x > 1) & (z > 1) & (x < g.shape[1] - 2) & (z < g.shape[0] - 2) & (y > 0) & (y < len(self.solid) - 1)
        x, y, z = (np.where(ok, v, 2) for v in (x, y, z))
        item, top = t.full[n, b, a], self.top[z, x]
        roof = g.hard[z, x] & ~self.terrace[z, x]
        base = np.where(self.terrace[z, x], self.reach[z, x], top + 1)
        ok &= (y > top) & (g.other[z, x] == 0) & ~g.air[y, z, x] & (roof | self.terrace[z, x] | g.soft[z, x])
        # Over open ground only what hangs there, and is no cladding of a wall.
        ok &= roof | (y >= base + 3) & (t.low[item] + by[1] >= base + 2) & self.stout(t)[item]
        near = roof & self.glass[top, z, x]                   # a skylight stays open
        for r, c in SIDES:
            near |= self.glass[y, z + r, x + c]
        for r in range(-2, 3):
            for c in range(-2, 3):
                near |= roof & (self.door[np.maximum(y - 1, 0), z + r, x + c] | self.door[np.maximum(y - 2, 0), z + r, x + c])
        return dict(n=n, b=b, a=a, x=x, y=y, z=z, item=item, roof=roof, ok=ok & ~near)

    @staticmethod
    def stout(t):
        """Items that may hang on their own: a plate, or as deep as a bay."""
        out = [False]
        for p in t.items:
            q = p["ring"]
            area = abs(np.sum(q[:, 0] * np.roll(q[:, 1], -1) - q[:, 1] * np.roll(q[:, 0], -1))) / 2
            deep = 2 * area / max(np.hypot(*(q - np.roll(q, -1, 0)).T).sum(), 1e-9)
            out.append(p["how"] == "sheet" or p["how"] == "solid" and (deep >= 1 or p["high"] - p["deep"] <= 1.4))
        return np.array(out)

    def place(self, t):
        """Where a thing goes. On a roof: down to ours, where the storeys there are higher than here. Over open
        ground: a block or two aside, if more of it has room there and it touches the building."""
        got = self.fits(t)
        roof, ok, up = got["roof"], got["ok"], got["y"] - self.top[got["z"], got["x"]] - 1
        if ok.any() and (ok & roof).sum() >= (ok & ~roof).sum():
            stands = np.array([False, *(p["how"] != "sheet" and p["high"] - p["deep"] >= 2 for p in t.items)])[got["item"]]
            some = ok & roof & stands if (ok & roof & stands).any() else ok & roof       # its walls say it, if it has any
            low = np.full(t.x.shape, BIG)
            np.minimum.at(low, (got["b"][some], got["a"][some]), up[some])
            return 0, -max(int(np.median(low[low < BIG])), 0), 0
        tall = np.array([False, *(p["how"] == "solid" and p["high"] - p["deep"] > 1.4 for p in t.items)])
        if tall[got["item"]].mean() > .5:                     # not a roof but a storey: it is where it is, or not at all
            return 0, 0, 0
        best = None
        for by in sorted(((a, c, b) for a in range(-2, 3) for b in range(-2, 3) for c in (0, 1)), key=lambda v: abs(v[0]) + abs(v[2]) + 1.5 * v[1]):
            got = self.fits(t, by)
            x, y, z = (got[k][got["ok"] & ~got["roof"]] for k in "xyz")
            touch = any(self.solid[y, z + r, x + c].any() for r, c in SIDES)
            score = len(x) / len(got["ok"]) - .08 * (abs(by[0]) + abs(by[2]) + 1.5 * by[1]) + .2 * touch
            if best is None or score > best[0] + 1e-9:
                best = score, by
        return best[1]

    def shown(self, t):
        """The items of a thing that are not all in the ground or in our building. None: then all, it may need a step aside."""
        got = self.fits(t)
        return [p for i, p in enumerate(t.items, 1) if (got["ok"] & (got["item"] == i)).any()] or (t.items if len(got["ok"]) else [])

    def add(self, t, group=""):
        """What fits of a thing goes to `done`: {(x, y, z): [material of the lower half, of the upper]}."""
        by = self.place(t)
        got = self.fits(t, by)
        n, b, a, x, y, z, item, roof, ok = (got[k] for k in ("n", "b", "a", "x", "y", "z", "item", "roof", "ok"))
        rise = np.zeros(t.x.shape, int)                       # how high it goes over a roof, in half blocks
        np.maximum.at(rise, (b[ok & roof], a[ok & roof]), (t.h0 + n + 2 * by[1] - 2 * self.top[z, x] - 1)[ok & roof])
        flat = roof & ndimage.binary_opening((rise > 0) & (rise <= 2), np.ones((3, 3)))[b, a]       # the roof itself, which is there
        # A part of which less than half comes out is left out: crumbs of a roof that ours swallows.
        part = np.array([-1, *(p["part"] for p in t.items)])[item]
        for k in np.unique(part):
            mine = np.flatnonzero((part == k) & ~flat)
            highest = {}
            for i in mine[np.argsort(n[mine])]:
                highest[b[i], a[i]] = i
            if highest and ok[list(highest.values())].mean() < .5:
                ok[part == k] = False
        ok &= ~flat
        # A wall on a roof, long and with nothing behind it, is the edge of ours: one block. In life more of
        # the building stands behind it, which the plans do not have.
        there = np.zeros(t.x.shape, bool)
        there[b[ok & roof], a[ok & roof]] = True
        wide = ndimage.binary_dilation(ndimage.binary_opening(there, np.ones((3, 3))), np.ones((3, 3)))
        label, _ = ndimage.label(there & ~wide, np.ones((3, 3)))
        for k, box in enumerate(ndimage.find_objects(label), 1):
            if max(v.stop - v.start for v in box) > 5:
                ok &= ~(roof & (label[b, a] == k) & (y > self.top[z, x] + 1))
        for i in np.flatnonzero(ok):
            self.whose[x[i], y[i], z[i]] = group
            self.done.setdefault((x[i], y[i], z[i]), [0, 0])[(t.h0 + n[i]) % 2] = t.items[item[i] - 1]["material"]
        self.report["over roofs"] += int((ok & roof).sum())
        self.report["over open ground"] += int((ok & ~roof).sum())
        self.report["moved"] += bool(by != (0, 0, 0) and ok.any())

    def take(self, group):
        up = self.heights(group["on"])
        for items in pieces(group):
            put = self.carried(group, items)
            t = Thing(items, put, up)
            self.wanted += t.posts
            for some in touching(self.shown(t)):
                self.add(Thing(some, put, up), group["building"])

    # -- what becomes of it --------------------------------------------------
    def settle(self):
        """Nothing floats, no crumbs, and what is thick is hollow."""
        cells = np.array(list(self.done), int).reshape(-1, 3)
        if not len(cells):
            return
        lo, hi = np.maximum(cells.min(0) - 2, 0), cells.max(0) + 3
        new = np.zeros(hi - lo, bool)
        new[tuple((cells - lo).T)] = True
        old = np.ascontiguousarray(self.solid[lo[1]:hi[1], lo[2]:hi[2], lo[0]:hi[0]].transpose(2, 0, 1))
        old = np.pad(old, [(0, n - m) for n, m in zip(new.shape, old.shape)])
        label, n = ndimage.label(new)
        held = np.unique(label[ndimage.binary_dilation(old) & new])
        size = np.bincount(label.ravel(), minlength=n + 1)
        keep = np.isin(np.arange(n + 1), held) & (size >= CRUMB)
        inner = ndimage.binary_erosion(new & keep[label] | old, np.ones((3, 3, 3))) & new
        for c, k, hid in zip(cells.tolist(), label[tuple((cells - lo).T)], inner[tuple((cells - lo).T)]):
            if not keep[k]:
                self.report["floating" if k not in held else "crumbs"] += 1
            if hid or not keep[k]:
                del self.done[tuple(c)]

    def column(self, at, low, top, thick, name):
        """A column under what hangs, on the ground or a terrace. It takes no door's place and no path's, and the way beside it stays two wide."""
        g = self.g
        x0, z0 = np.floor(at).astype(int)
        under = False                                         # does it stand under anything of ours?
        for _, a, b in sorted((np.hypot(x0 + a + .5 - at[0], z0 + b + .5 - at[1]), a, b) for a in range(-2, 3) for b in range(-2, 3)):
            x, z = x0 + a, z0 + b
            if not (8 < x < g.shape[1] - 9 and 8 < z < g.shape[0] - 9) or not (g.soft[z, x] or self.terrace[z, x]) or g.other[z, x]:
                continue
            y = max(int(self.top[z, x]) + 1, 1)
            over = next((k for k in range(y + 2, int(top) + 4) if (x, k, z) in self.done), None)
            if over is None or over - y < 3 or g.air[y:over, z, x].any():
                continue
            if any((x + i, y + 1, z + j) in self.posts for i in (-1, 0, 1) for j in (-1, 0, 1)):
                return True                                   # two so near are one here
            under = True
            if self.door[y - 1:y + 3, z - 2:z + 3, x - 2:x + 3].any() or self.glass[y:over, z - 1:z + 2, x - 1:x + 2].any() or g.touch[z, x] or g.lanes[z, x] \
                    or not self.passes(x, y, z):
                continue
            block = self.blocks[name]
            for k in range(y, over):
                self.posts[x, k, z] = block if thick >= THICK else M + next((v for w, v in THIN.items() if w in block), "andesite_wall")
            for k in (y, y + 1):
                self.walk[k, z, x] = False
            self.report["columns"] += 1
            return True
        self.report["columns in the way" if under else "columns under nothing"] += 1
        return False

    def stack(self, at, low, top, thick, name):
        """An upright pipe on a roof, as high over it as in life."""
        x, z = np.floor(at).astype(int)
        if thick < HALF or not self.g.hard[z, x] or self.terrace[z, x]:
            return False
        y = max(int(self.top[z, x]) + 1, max((k + 1 for a, k, b in self.done if (a, b) == (x, z)), default=0))
        high = int(np.rint(min(top - y, top - low)))
        if high < 2 or self.glass[y - 1:y + 1, z - 1:z + 2, x - 1:x + 2].any() or self.door[y - 1:y + 2, z - 2:z + 3, x - 2:x + 3].any():
            return False
        for k in range(y, y + high):
            self.posts[x, k, z] = self.blocks[name]
        self.report["stacks"] += 1
        return True

    def passes(self, x, y, z, r=6):
        """Do the ways two wide near a column stay joined with it there?"""
        way = self.walk[y - 1:y + 2, z - r:z + r + 1, x - r:x + r + 1].any(0)
        two = np.ones((2, 2))
        before, after = ndimage.binary_opening(way, two), way.copy()
        after[r, r] = False
        after = ndimage.binary_opening(after, two)
        side = ndimage.binary_dilation(~way & (np.hypot(*np.mgrid[-r:r + 1, -r:r + 1]) < 3), np.ones((3, 3)))
        lost = before & ~after
        lost[r, r] = False
        if (lost & ~side).any() or lost.sum() > 3:            # a nook behind it is no way, a passage is
            return False
        first, n = ndimage.label(before)
        second, _ = ndimage.label(after)
        return all(len(np.unique(second[(first == k) & after])) <= 1 for k in range(1, n + 1))

    def write(self):
        """The blocks: whole ones, and slabs where only one half is filled."""
        g = self.g
        self.settle()
        for at, low, top, thick, name in self.wanted:
            self.stack(at, low, top, thick, name) or self.column(at, low, top, thick, name)
        for (x, y, z), (low, top) in self.done.items():
            block = self.blocks[top or low]
            name = block.split("[")[0].removeprefix(M)
            if not (low and top) and name in SLABS:
                block = f"{M}{SLABS[name]}[type={'top' if top else 'bottom'},waterlogged=false]"
                self.report["half blocks"] += 1
            g.block[y, z, x] = g.id(block)
        for (x, y, z), block in self.posts.items():
            g.block[y, z, x] = g.id(block)
        cells = np.array([*self.done, *self.posts], int).reshape(-1, 3)
        for x, y, z in cells.tolist():                        # no tree through it
            if g.soft[z, x]:
                g.roof_over[z, x] = min(g.roof_over[z, x], y)
                g.keep_clear[z, x] = True
        self.report["blocks"] = len(cells)
        self.report["by_building"] = dict(collections.Counter(self.whose[k] for k in self.done))
        return cells


def build(ground, page, keep):
    """All of them, on the site as it is before its trees. Returns their cells (x, y, z)."""
    c = Canopies(ground, page, keep)
    for path in sorted((page / "outside").glob("*.json")):
        for group in json.loads(path.read_text())["groups"]:
            if group["on"] != "site" and not group.get("months"):
                c.take(group)
    cells = c.write()
    ground.report["canopies"] = dict(c.report)
    return cells


def away(world, path):
    """For finish.py: takes them out of its world for as long as it looks at the rooms. Returns where they go back."""
    cells = np.zeros((0, 3), int)
    if path.exists():
        with np.load(path) as d:
            cells = d["canopies"] if "canopies" in d else cells
    cells = cells - world.lo
    cells = tuple(cells[((cells >= 0) & (cells < world.block.shape)).all(1)].T)
    world.block[cells] = 0
    return cells
