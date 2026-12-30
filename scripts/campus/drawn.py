"""The ground as PGMaps has traced it: every road, lot, walk, crossing, garden bed and pond, as an area.

grounds.py asks for it cell by cell. `kind` says what one walks on, and `paint` what it looks like there.
"""
from __future__ import annotations

import json

import numpy as np
import shapely as sh
from shapely.geometry import shape

import source

ROAD, PATH = 1, 2
PLAZA, GRAVEL, STRIPE, LINE, BED, POND = 1, 2, 3, 4, 5, 6
M = "minecraft:"
# A whole block, and a half one where the ground is half a block up.
PAINT = {PLAZA: (M + "polished_andesite", M + "polished_andesite_slab[type=bottom]"), GRAVEL: (M + "diorite", M + "diorite_slab[type=bottom]"),
         STRIPE: (M + "white_concrete", M + "smooth_quartz_slab[type=bottom]"), LINE: (M + "polished_diorite", M + "polished_diorite_slab[type=bottom]"),
         BED: (M + "podzol[snowy=false]", None), POND: (M + "water[level=0]", None)}
AREAS = dict(road=(ROAD, 0), parking=(ROAD, 0), track=(PATH, GRAVEL), gravel=(PATH, GRAVEL), plaza=(PATH, PLAZA), walk=(PATH, 0),
             bed=(0, BED), plot=(0, BED), water=(0, POND))
FLOWERS = "fern", "poppy", "fern", "dandelion"


def covers_cells(ring, size):
    """The cells of a grid with their middle in a ring of positions."""
    out, area = np.zeros(size, bool), sh.make_valid(sh.Polygon(ring))
    x0, z0, x1, z1 = area.bounds
    c0, r0, c1, r1 = max(int(x0), 0), max(int(z0), 0), min(int(x1) + 2, size[1]), min(int(z1) + 2, size[0])
    if c0 < c1 and r0 < r1:
        z, x = np.mgrid[r0:r1, c0:c1] + .5
        out[r0:r1, c0:c1] = sh.contains_xy(area, x, z)
    return out


class Drawn:
    def __init__(self, page, local, to_cells, size):
        self.size, self.cells = size, lambda lnglat: to_cells(local(*np.asarray(lnglat, float).T[:2]))
        self.page = page
        self.there = (page / "campus-roads.json").exists()
        self.kind, self.paint = np.zeros(size, np.uint8), np.zeros(size, np.uint8)
        self.known = np.zeros(size, bool)                    # traced: an older line close by is the same thing again
        self.lots, self.driven = np.zeros(size, bool), np.zeros(size, bool)
        if self.there:
            self.areas()
            self.lines()

    def mask(self, area):
        """The cells with their middle in an area of longitudes and latitudes."""
        out = np.zeros(self.size, bool)
        area = sh.make_valid(sh.transform(area, self.cells))
        if area.is_empty:
            return out
        x0, z0, x1, z1 = area.bounds
        c0, r0, c1, r1 = max(int(x0), 0), max(int(z0), 0), min(int(x1) + 2, self.size[1]), min(int(z1) + 2, self.size[0])
        if c0 >= c1 or r0 >= r1:
            return out
        sh.prepare(area)
        z, x = np.mgrid[r0:r1, c0:c1] + .5
        out[r0:r1, c0:c1] = sh.contains_xy(area, x, z)
        return out

    def areas(self):
        found = json.loads((self.page / "campus-roads.json").read_text())["features"]
        order = list(AREAS)
        for f in sorted((f for f in found if f["properties"].get("kind") in AREAS), key=lambda f: order.index(f["properties"]["kind"])):
            kind, paint = AREAS[f["properties"]["kind"]]
            here = self.mask(shape(f["geometry"]))
            if not kind:
                here &= self.kind == 0
            elif kind == PATH:
                here &= self.kind != ROAD
            self.kind[here], self.paint[here] = kind, paint
            self.lots |= here & (f["properties"]["kind"] == "parking")
            if f["properties"]["kind"] in ("road", "parking", "track"):
                self.driven |= here
        self.known = self.kind > 0
        for f in found:
            if f["properties"].get("kind") != "crossing":
                continue
            area = sh.transform(shape(f["geometry"]), self.cells)
            whole = area.convex_hull
            box = np.array(whole.minimum_rotated_rectangle.exterior.coords)[:3]
            side = box[1] - box[0], box[2] - box[1]
            x0, z0, x1, z1 = (int(v) for v in whole.bounds)
            z, x = np.mgrid[z0:z1 + 2, x0:x1 + 2]
            hit = sh.contains_xy(whole, x + .5, z + .5) & (x >= 0) & (z >= 0) & (x < self.size[1]) & (z < self.size[0])
            way = max(side, key=lambda s: np.hypot(*s))       # one walks along the longer side
            stripe = (x if abs(way[0]) > abs(way[1]) else z)[hit] % 2 == 0
            r, c = z[hit], x[hit]
            free = self.kind[r, c] == 0
            self.kind[r[free], c[free]] = ROAD
            self.paint[r, c] = np.where(stripe, STRIPE, 0)

    def lines(self):
        """The white lines between the stalls of a lot, a block wide."""
        path = self.page / "campus-site.json"
        if not path.exists():
            return
        site = json.loads(path.read_text())
        o, k = np.array(site["origin"], float), site["unit"] / np.array(site["metres"], float)
        for lot in site["stalls"]:
            off = set(lot.get("unpainted") or [])
            for i, line in enumerate(lot["lines"]):
                if i in off:
                    continue
                q = self.cells(o + np.array(line, float).reshape(-1, 2) * k)
                for a, b in zip(q, q[1:]):
                    self.line(a, b)

    def line(self, a, b):
        """Square to the grid, if it nearly is: a slanting line one block wide looks broken."""
        way = int(abs(b[1] - a[1]) > abs(b[0] - a[0]))
        if abs(b - a)[1 - way] > 0.35 * abs(b - a)[way]:
            ends = np.linspace(a, b, int(np.hypot(*(b - a)) * 3) + 1)
        else:
            n = int(np.rint(abs(b - a)[way]))
            first, across = np.rint(min(a[way], b[way])), np.floor((a + b)[1 - way] / 2)
            ends = np.full((n, 2), across + .5)
            ends[:, way] = first + np.arange(n) + .5
        c, r = np.floor(ends).astype(int).T
        ok = (c >= 0) & (r >= 0) & (c < self.size[1]) & (r < self.size[0])
        ok[ok] &= self.lots[r[ok], c[ok]] & (self.paint[r[ok], c[ok]] == 0)
        self.paint[r[ok], c[ok]] = LINE
