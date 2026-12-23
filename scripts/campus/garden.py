"""The winter garden: what grows where straight.json let the plan part.

Turning two wings square opens a wedge between them that no plan shows. A bare hall
of that size is dull, so `gardens` in straight.json makes something of it: the roof
goes up and turns to glass, and beds of moss with trees, a fountain and benches lie
level with the floor, so that every way across stays a way."""
from __future__ import annotations

import numpy as np
import shapely as sh
from scipy import ndimage

import trees

RIB = "minecraft:white_concrete"
PANE = "minecraft:light_blue_stained_glass"
MOSS = "minecraft:moss_block"
EDGE = "minecraft:oak_planks"
STONE = "minecraft:polished_andesite"
WATER = "minecraft:water[level=0]"
BENCH = "minecraft:oak_stairs[facing={},half=bottom,shape=straight,waterlogged=false]"
POST = "minecraft:oak_fence[east=false,north=false,south=false,waterlogged=false,west=false]"
LAMP = "minecraft:lantern[hanging=false,waterlogged=false]"
FLOWERS = ("minecraft:azure_bluet", "minecraft:oxeye_daisy", "minecraft:cornflower", "minecraft:fern", "minecraft:pink_tulip")


def ground(build, rule, cover, moved):
    """(layer, its floor cells) of the opening a garden is made in."""
    gap = next(g for g, _, cut in build.map.openings if sh.dwithin(cut, sh.Point(rule["at"]), 3))
    layer = next(l for l in build.layers if l.key == (rule["storey"], "main"))
    here = cover([moved(layer, gap)], build.shape) & (layer.level > -99) & ~layer.walls
    here &= layer.use == layer.names.index("walkway")
    label, n = ndimage.label(here)
    if n > 1:
        here = label == np.argmax(np.bincount(label.ravel())[1:]) + 1
    return layer, here


def roof(build, rule, cover, moved):
    """A glass box on the roof over the garden, on the rim of the old one."""
    w, (layer, here) = build.world, ground(build, rule, cover, moved)
    y = int(np.median(layer.level[here]))
    lid = next(k for k in range(y + 2, y + 9) if np.mean([w.kind(r, c, k) == "floor" for r, c in zip(*np.nonzero(here))]) > .5)
    # Six blocks wide or more, and a block clear of the wings beside it.
    clear = here & np.array([bool(here[q]) and w.kind(*q, lid + 1) == "air" for q in np.ndindex(here.shape)]).reshape(here.shape)
    box = ndimage.binary_opening(ndimage.binary_erosion(clear, np.ones((3, 3))), np.ones((6, 6)))
    top, rim = lid + rule["rise"], ndimage.binary_dilation(box, np.ones((3, 3))) & ~box
    for r, c in zip(*np.nonzero(box)):
        w.drop(r, c, lid)
        w.put(r, c, top, RIB if r % 5 == 0 else PANE, "roof")
    for r, c in zip(*np.nonzero(rim)):
        w.put(r, c, lid, RIB, "roof")
        for k in range(lid + 1, top + 1):
            w.put(r, c, k, RIB if k == top or r % 5 == 0 and (box[r, c - 1:c + 2].any()) or c % 5 == 0 and box[r - 1:r + 2, c].any() else PANE, "glass")
    build.gardens.append((layer, here, box, y, top))
    build.report.setdefault("gardens", []).append(dict(name=rule["name"], floor=int(here.sum()), glass=int(box.sum())))


def plant(build):
    """Beds, trees, water and benches, last of all: never where a door, a stair or a narrow way is."""
    w = build.world
    for n, (layer, here, box, y, top) in enumerate(build.gardens):
        free = here & np.array([w.kind(r, c, y) == "air" and w.kind(r, c, y + 1) == "air" if here[r, c] else False
                                for r, c in np.ndindex(here.shape)]).reshape(here.shape)
        bed = ndimage.binary_erosion(free, np.ones((3, 3)), iterations=2) & box       # two blocks of way all round
        rows = np.flatnonzero(bed.any(1))
        if len(rows) < 12:
            continue
        mid = (rows[0] + rows[-1]) // 2
        square = np.zeros(bed.shape, bool)
        cols = np.flatnonzero(bed[mid - 3:mid + 4].all(0))
        c0 = int(cols.mean())
        square[mid - 4:mid + 5, c0 - 4:c0 + 5] = True
        cross = square.copy()
        for r in (mid - 11, mid + 11):                      # and across it
            cross[r:r + 2] = True
        bed &= ~cross
        bed = ndimage.binary_opening(bed, np.ones((3, 3)))
        rim = bed & ~ndimage.binary_erosion(bed)
        for r, c in zip(*np.nonzero(bed)):
            w.put(r, c, y - 1, EDGE if rim[r, c] else MOSS, "floor")
        inner, taken = bed & ~rim, np.zeros(bed.shape, bool)
        # Trees, a crown apart, under the glass.
        tall = top - y - 1
        spots = sorted(zip(*np.nonzero(inner)), key=lambda q: ((q[0] * 7 + q[1] * 13) % 5, q))
        stood = []
        for r, c in spots:
            if all((r - a) ** 2 + (c - b) ** 2 >= 13 for a, b in stood):
                stood.append((r, c))
                size = tall - (r + c) % 2
                for (x, k, z), name in trees.blocks(c, y, r, size, len(stood) % 3 != 0):
                    if ("_log" in name or k >= y + 2) and w.kind(z, x, k) == "air":
                        w.put(z, x, k, name, "keep")
                taken[r, c] = True
        for r, c in zip(*np.nonzero(inner & ~taken)):
            if (r * 31 + c * 17) % 7 < 2 and w.kind(r, c, y) == "air":
                w.put(r, c, y, FLOWERS[(r * 5 + c * 3) % len(FLOWERS)], "lamp")
        # Benches on the edge of the beds, their backs to the green; a lamp now and then.
        for i, (r, c) in enumerate(sorted(zip(*np.nonzero(rim)))):
            green = [(d, way) for d, way in (((0, 1), "east"), ((0, -1), "west"), ((1, 0), "south"), ((-1, 0), "north")) if inner[r + d[0], c + d[1]]]
            if len(green) == 1 and i % 6 in (0, 1) and w.kind(r, c, y) == "air":
                w.put(r, c, y, BENCH.format(green[0][1]), "keep")
            elif not green:
                w.put(r, c, y, POST, "keep")
                w.put(r, c, y + 1, LAMP, "keep")
        # The fountain, on a square of its own.
        for a in range(-2, 3):
            for b in range(-2, 3):
                r, c = mid + a, c0 + b
                if max(abs(a), abs(b)) == 2:
                    w.put(r, c, y, STONE, "keep")
                elif a or b:
                    w.put(r, c, y, WATER, "keep")
                else:
                    for k in range(3):
                        w.put(r, c, y + k, STONE if k < 2 else "minecraft:sea_lantern", "keep")
        build.report["gardens"][n].update(trees=len(stood), bed=int(bed.sum()))
