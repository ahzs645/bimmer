#!/usr/bin/env python3
"""What lies under the campus: earth down to bedrock, a fence round the edge, and somewhere to go.

    under.py out/campus        # base.csv, blocks.csv, places.json, stairs.json -> the same, and more

* **Earth.** The ground of grounds.py is two blocks thick, over nothing. Here every column goes on
  down from its lowest block. That is some twenty million blocks, so they are not in blocks.csv:
  `earth.gz` holds them, a byte a block, and the export of the world reads it. Earth only ever
  goes *under* the lowest block of a column, so it can close no place where somebody stands.
  Beside a lawn that lies lower than a building's wall, the wall goes on down through it.
* **The edge.** A fence on a rim of its own, one block outside the survey.
* **The heat main.** In life, hot water runs from the Bioenergy plant to the buildings of the
  campus loop through buried pipes. Their course is not public, and nobody can walk along them.
  Here they hang in a tunnel, from the plant to the three real basements: 05, 09 and 10.
* **The dungeon.** Made up, all of it: nine rooms off the tunnel.
"""
from __future__ import annotations

import csv
import gzip
import json
import sys
from pathlib import Path

import numpy as np
from scipy import ndimage

sys.path.insert(0, str(Path(__file__).resolve().parent))
from pieces import TREES  # noqa: E402

M = "minecraft:"
EARTH = ["air", "dirt", "coarse_dirt", "gravel", "clay", "stone", "andesite", "granite", "deepslate[axis=y]", "bedrock",
         "coal_ore", "iron_ore", "copper_ore", "gold_ore", "redstone_ore[lit=false]", "lapis_ore", "diamond_ore", "emerald_ore", "light_gray_concrete"]
ID = {n.split("[")[0]: i for i, n in enumerate(EARTH)}
ORES = dict(coal_ore=30, iron_ore=26, copper_ore=20, redstone_ore=9, lapis_ore=6, gold_ore=5, diamond_ore=3, emerald_ore=1)
BOTTOM, THICK = 18, 10      # bedrock at y 18, and never less than this under the lowest ground
Y0 = -14                    # the first layer in earth.gz
MAIN, DEEP = 36, 30         # where one stands in the tunnel, and in the dungeon
BASEMENT = 45
UNDER = "Under the campus"
TURN = {"n": (0, -1), "s": (0, 1), "e": (1, 0), "w": (-1, 0)}
FACING = {(0, -1): "north", (0, 1): "south", (1, 0): "east", (-1, 0): "west"}
LANTERN = "lantern[hanging=true,waterlogged=false]"


def bars(p, others, name):
    """A fence or a rail, joined to its neighbours."""
    x, y, z = p
    s = {n: str((x + a, y, z + b) in others).lower() for (a, b), n in FACING.items()}
    return f"{name}[{','.join(f'{k}={s[k]}' for k in ('east', 'north', 'south', 'west'))},waterlogged=false]"


class Earth:
    """What earth.gz holds, for whoever asks what is at a place."""

    def __init__(self, out):
        self.vol, path = None, Path(out) / "earth.gz"
        if path.exists():
            with gzip.open(path) as fh:
                head = json.loads(fh.readline())
                self.vol = np.frombuffer(fh.read(), np.uint8).reshape(head["size"])
            self.names, self.y0 = head["names"], head["y0"]

    def at(self, p, other="minecraft:air"):
        if self.vol is None:
            return other
        x, z, y = p[0], p[2], p[1] - self.y0
        if not (0 <= x < self.vol.shape[0] and 0 <= z < self.vol.shape[1] and 0 <= y < self.vol.shape[2]):
            return other
        k = self.vol[x, z, y]
        return self.names[k] if k else other


def rows(blocks):
    return [f'{x},{y},{z},"{b}"\n' if "," in b else f"{x},{y},{z},{b}\n"
            for (x, y, z), b in sorted(blocks.items(), key=lambda k: (k[0][1], k[0][2], k[0][0]))]


def without(lines, cells):
    gone = {f"{x},{y},{z}" for x, y, z in cells}
    return [k for k in lines if ",".join(k.split(",", 3)[:3]) not in gone]


def undo(out):
    """The build as it was before this put anything in it."""
    path = Path(out) / "under.json"
    if not path.exists():
        return
    did = json.loads(path.read_text())
    lines = without((Path(out) / "base.csv").read_text().splitlines(keepends=True), did["cells"] + did["rim"])
    (Path(out) / "base.csv").write_text("".join(lines + rows({(x, y, z): b for x, y, z, b in did["was"]})))
    for name in ("places", "stairs"):
        path_ = Path(out) / f"{name}.json"
        data = json.loads(path_.read_text())
        if name == "places":
            data["paths"] = [p for p in data["paths"] if not p["name"].startswith(UNDER)]
            for r in data["inside"]:
                r["cells"] += r.pop("under", [])
        else:
            data["stairs"] = [s for s in data["stairs"] if not s["id"].startswith(UNDER)]
        path_.write_text(json.dumps(data, indent=0 if name == "stairs" else None))
    path.unlink()
    (Path(out) / "earth.gz").unlink(missing_ok=True)


class Under:
    def __init__(self, out):
        self.out = Path(out)
        undo(out)
        self.places = json.loads((self.out / "places.json").read_text())
        self.stairs = json.loads((self.out / "stairs.json").read_text())
        with np.load(self.out / "ground.npz") as z:
            self.feet = z["feet"].astype(int)
        nz, nx = self.feet.shape
        self.low = np.full((nx, nz), 10 ** 6)
        self.base = {}               # only what lies deep: the rest of the file is copied as it is
        self.least = [10 ** 6] * 3
        self.half = np.zeros((nx, nz), bool)                   # paths and roads, half a block up
        self.tall = set()            # what stands on the two sides where the map begins
        with open(self.out / "base.csv", newline="") as fh:
            for x, y, z, b in list(csv.reader(fh))[1:]:
                x, y, z = int(x), int(y), int(z)
                if not b.startswith(TREES):          # a crown may hang over the edge
                    self.low[x, z] = min(self.low[x, z], y)
                self.least = [min(a, b_) for a, b_ in zip(self.least, (x, y, z))]
                if "type=bottom" in b and y == self.feet[z, x]:
                    self.half[x, z] = True
                if min(x, z) < 2:
                    self.tall.add((x, y, z))
                if y <= BASEMENT + 4:
                    self.base[x, y, z] = b
        self.new, self.air, self.gone = {}, set(), set()
        self.lining, self.entities, self.ways = {}, [], []
        self.report = {}

    # -- building ------------------------------------------------------------
    def put(self, p, name):
        self.new[p] = M + name
        self.air.discard(p)

    def hollow(self, x0, x1, y0, y1, z0, z1, lining):
        """Air from corner to corner, both included; `lining` is (floor, walls, ceiling)."""
        for x in range(x0, x1 + 1):
            for z in range(z0, z1 + 1):
                for y in range(y0, y1 + 1):
                    if (x, y, z) in self.base:
                        raise SystemExit(f"under.py: {self.base[x, y, z]} of the campus stands at {x},{y},{z}, in the way")
                    if (x, y, z) not in self.new:
                        self.air.add((x, y, z))
                    self.lining.setdefault((x, y, z), lining)

    def flight(self, name, top, way, down, block="deepslate_brick_stairs", rail=False):
        """Stairs two blocks wide, down from the feet cell `top` towards `way`. Where they start in a
        room they go through its floor, with a rail round the hole."""
        dx, dz = TURN[way]
        ax, az = abs(dz), abs(dx)                 # across
        x, y, z = top
        lanes = [[], []]
        for i in range(0, down + 2):
            for k in (0, 1):
                a, b = x + i * dx + k * ax, z + i * dz + k * az
                h = y - min(max(i - 1, 0), down)
                lanes[k].append((a, h, b))
                if not i and not rail:
                    self.hollow(a, a, h, h + 2, b, b, ("polished_andesite", "stone_bricks", "smooth_stone"))
                if 1 <= i <= down:
                    self.put((a, h - 1, b), f"{block}[facing={FACING[-dx, -dz]},half=bottom,shape=straight,waterlogged=false]")
                    for up in range(3):
                        q = a, h + up, b
                        if q[1] < y or not rail:
                            if q in self.base:
                                self.gone.add(q)
                            self.air.add(q)
                            self.lining.setdefault(q, ("polished_andesite", "stone_bricks", "smooth_stone"))
                    if (a, h - 1, b) in self.base:
                        self.gone.add((a, h - 1, b))
        if rail:
            hole = {(q[0], q[2]) for lane in lanes for q in lane[1:4 + 1]}
            room = next(r for r in self.places["inside"] if list(lanes[0][0]) in r["cells"])
            cells = {(q[0], q[2]) for q in room["cells"] if q[1] == y}
            round_ = {(a + i, b + j) for a, b in hole for i in (-1, 0, 1) for j in (-1, 0, 1)} - hole
            round_ -= {(q[0] + s * ax, q[2] + s * az) for q in (lanes[0][0], lanes[1][0]) for s in (-1, 0, 1)}
            if not (hole | round_) <= cells:
                raise SystemExit(f"under.py: no room for {name} in {room['number']}")
            posts = {(a, y, b) for a, b in round_}
            for p in posts:
                self.put(p, bars(p, posts, "iron_bars"))
            lost = hole | round_                  # no floor there now, or a rail on it
            room["under"] = [q for q in room["cells"] if (q[0], q[2]) in lost]
            room["cells"] = [q for q in room["cells"] if (q[0], q[2]) not in lost]
        self.stairs["stairs"].append(dict(
            id=f"{UNDER} · {name}", option="wide", rise=down, source_treads=0, follows=[], blocks=2 * down, width=2,
            path=[list(q) for q in lanes[0][::-1]], second=[list(q) for q in lanes[1][::-1]],
            middle=[[a[0] + (1 if ax else .5), float(a[1]), a[2] + (1 if az else .5)] for a in lanes[0][::-1]]))
        return lanes[0][-1]

    def way(self, name, cells):
        self.ways.append(dict(id=f"U{len(self.ways) + 1}", name=f"{UNDER} · {name}", cells=[list(c) for c in cells]))

    # -- the heat main -------------------------------------------------------
    def tunnel(self, x0, x1, z0, z1):
        """Four blocks wide and four high. The pipes hang under the ceiling, out of the way."""
        f, along = MAIN, x1 - x0 > z1 - z0
        self.hollow(x0, x1, f, f + 3, z0, z1, ("polished_andesite", "stone_bricks", "smooth_stone"))
        for t in range(x0, x1 + 1) if along else range(z0, z1 + 1):
            at = lambda k: (t, f + 3, z0 + k) if along else (x0 + k, f + 3, t)          # noqa: E731
            self.put(at(0), "waxed_copper_block")                  # there
            self.put(at(1), "waxed_oxidized_copper")               # and back
            if t % 7 == 0:
                for k in range(4):
                    self.put(at(k), f"stripped_spruce_log[axis={'z' if along else 'x'}]")
            elif t % 7 == 3:
                self.put(at(2), LANTERN)

    def heat_main(self):
        # Plant - trunk - basements. Every number is a block of the campus; `hollow` and `flight`
        # stop the build if the map has moved something into the way.
        self.tunnel(262, 517, 338, 341)
        self.tunnel(514, 517, 210, 341)
        self.tunnel(514, 525, 210, 213)
        self.tunnel(522, 525, 195, 213)
        self.tunnel(514, 528, 303, 306)
        self.hollow(503, 504, MAIN, MAIN + 2, 342, 342, ("polished_andesite", "stone_bricks", "smooth_stone"))
        self.flight("Heat main, basement 05", (503, BASEMENT, 352), "n", 9, rail=True)
        self.flight("Heat main, basement 09", (538, BASEMENT, 304), "w", 9, rail=True)
        self.flight("Heat main, basement 10", (512, BASEMENT, 196), "e", 9, rail=True)
        # Under the plant: the boiler, and tanks for the water.
        f = MAIN
        self.hollow(246, 261, f, f + 5, 332, 347, ("polished_andesite", "bricks", "smooth_stone"))
        for z in (335, 339, 343):
            for x in range(246, 249):
                for y in range(f, f + 3):
                    for k in range(2):
                        self.put((x, y, z + k), "bricks" if (x, y) != (248, f) else "blast_furnace[facing=east,lit=true]")
        for x in (252, 256):
            for a in range(2):
                for b in range(2):
                    for y in range(f, f + 4):
                        self.put((x + a, y, 333 + b), "waxed_copper_block" if x == 252 else "waxed_oxidized_copper")
        for x, z in ((251, 340), (257, 340), (251, 346), (257, 346), (254, 337)):
            self.put((x, f + 5, z), LANTERN)
        self.way("the heat main, plant to basement 05", [(x, f, 340) for x in range(250, 504)])
        self.way("the heat main, 05 to basement 10", [(516, f, z) for z in range(340, 211, -1)])

    # -- the dungeon ---------------------------------------------------------
    def chest(self, p, facing, loot):
        self.put(p, f"chest[facing={facing},type=single,waterlogged=false]")
        self.entities.append(dict(at=list(p), id=M + "chest", loot=M + "chests/" + loot))

    def spawner(self, p, mob):
        self.put(p, "spawner")
        self.entities.append(dict(at=list(p), id=M + "mob_spawner", mob=M + mob))

    def dungeon(self):
        f, step, half = DEEP, 15, 5
        old = ("deepslate_tiles", "deepslate_bricks", "deepslate_tiles")
        cx, cz = [455, 470, 485], [292, 307, 322]
        rooms = [("the cistern", "old mine", "the hoard"),
                 ("the deep stacks", "crossing", "crystal cave"),
                 ("the crypt", "gate hall", "mushroom grove")]
        dress = {"the cistern": ("prismarine_bricks", "dark_prismarine", "prismarine"),
                 "old mine": ("coarse_dirt", "stone", "stone"),
                 "the hoard": ("polished_blackstone", "gilded_blackstone", "polished_blackstone"),
                 "the deep stacks": ("dark_oak_planks", "deepslate_bricks", "dark_oak_planks"),
                 "crystal cave": ("calcite", "amethyst_block", "smooth_basalt"),
                 "the crypt": ("mossy_cobblestone", "mossy_stone_bricks", "cobblestone"),
                 "mushroom grove": ("moss_block", "brown_mushroom_block", "smooth_basalt")}
        for r, row in enumerate(rooms):
            for c, name in enumerate(row):
                x, z = cx[c], cz[r]
                self.hollow(x - half, x + half, f, f + 4, z - half, z + half, dress.get(name, old))
        # Doorways: a way round, and two rooms at the end of theirs.
        for (r, c), (s, d) in (((2, 1), (1, 1)), ((1, 1), (1, 0)), ((1, 1), (1, 2)), ((1, 0), (2, 0)), ((1, 0), (0, 0)), ((0, 0), (0, 1)),
                               ((0, 1), (0, 2)), ((1, 2), (2, 2)), ((1, 1), (0, 1))):
            (x0, x1), (z0, z1) = sorted((cx[c], cx[d])), sorted((cz[r], cz[s]))
            if x0 != x1:
                self.hollow(x0 + half + 1, x1 - half - 1, f, f + 2, z0 - 1, z0 + 1, old)
            else:
                self.hollow(x0 - 1, x0 + 1, f, f + 2, z0 + half + 1, z1 - half - 1, old)
        self.flight("Dungeon stair", (470, MAIN, 337), "n", 6)
        self.hollow(470, 471, f, f + 2, 328, 330, old)
        for r, row in enumerate(rooms):
            for c, name in enumerate(row):
                self.furnish(name, cx[c], cz[r], f)
                self.way(name, [(cx[1], f, cz[2] + 3), (cx[c] + (2 if (r, c) != (1, 1) else 0), f, cz[r] + 2)])

    def furnish(self, name, x, z, f):
        lamp = "soul_" + LANTERN if name in ("the crypt", "the hoard", "crossing", "gate hall") else LANTERN
        for a, b in ((-3, -3), (3, 3), (-3, 3), (3, -3)):
            self.put((x + a, f + 4, z + b), lamp)
        corners = [(a, b) for a in (-5, 5) for b in (-5, 5)]
        if name == "the crypt":                         # the bones are quiet until somebody comes
            self.spawner((x, f, z), "zombie")
            self.chest((x - 5, f, z - 3), "east", "simple_dungeon")
            self.chest((x - 5, f, z + 3), "east", "simple_dungeon")
            for b in (-4, 4):
                for a in (-3, 3):
                    self.put((x + a, f, z + b), "bone_block[axis=x]")
        elif name == "old mine":
            for b in (-4, 4):
                for a in (-4, 0, 4):
                    for y in range(4):
                        if b == 4 or a:
                            self.put((x + a, f + y, z + b), "oak_log[axis=y]")
                for a in range(-5, 6):
                    self.put((x + a, f + 4, z + b), "oak_log[axis=x]")
            self.spawner((x + 5, f, z + 5), "skeleton")
            self.chest((x - 5, f, z - 5), "south", "abandoned_mineshaft")
        elif name == "the hoard":
            for a, b in ((0, 0), (1, 0), (0, 1), (-1, 0), (0, -1)):
                self.put((x + a, f, z + b), "gold_block")
            self.put((x, f + 1, z), "diamond_block")
            for a, b in corners:
                for y in range(3):
                    self.put((x + a, f + y, z + b), "emerald_block" if y == 2 else "polished_blackstone_bricks")
            self.chest((x + 5, f, z), "west", "stronghold_corridor")
            self.chest((x, f, z - 5), "south", "stronghold_crossing")
        elif name == "the deep stacks":                 # under the Library, more or less
            for b in (-5, -3, 3, 5):
                for a in (-5, -4, -3, 3, 4, 5):
                    for y in range(3):
                        self.put((x + a, f + y, z + b), "bookshelf")
            self.chest((x - 5, f, z), "east", "stronghold_library")
        elif name == "crystal cave":
            for a, b in corners:
                for y in range(4 - (a > 0)):
                    self.put((x + a, f + y, z + b), "calcite" if y == 1 else "amethyst_block")
            for a, b in ((-2, -4), (4, -1), (4, 4)):
                self.put((x + a, f, z + b), "amethyst_block")
                self.put((x + a, f + 1, z + b), "amethyst_cluster[facing=up,waterlogged=false]")
        elif name == "the cistern":
            for a in range(-3, 4):
                for b in range(-3, 4):
                    self.put((x + a, f - 1, z + b), "sea_lantern" if a % 3 == 0 and b % 3 == 0 else "light_blue_stained_glass")
                    self.lining[x + a, f - 1, z + b] = ("prismarine",) * 3
                    self.put((x + a, f - 2, z + b), "prismarine")
        elif name == "mushroom grove":
            for a, b in ((-4, 3), (4, 3), (4, -4)):
                for y in range(3):
                    self.put((x + a, f + y, z + b), "mushroom_stem")
                self.put((x + a, f + 3, z + b), "shroomlight")
                for i, j in TURN.values():
                    if (x + a + i, f + 4, z + b + j) in self.air:
                        self.put((x + a + i, f + 4, z + b + j), "red_mushroom_block")
                self.put((x + a, f + 4, z + b), "red_mushroom_block")
        elif name == "gate hall":
            for a in (-3, 3):
                for y in range(4):
                    self.put((x + a, f + y, z), "chiseled_deepslate" if y == 1 else "polished_deepslate")
        elif name == "crossing":
            for a, b in ((-3, -3), (3, 3), (-3, 3), (3, -3)):
                self.put((x + a, f, z + b), "polished_deepslate")

    def line(self):
        """Something solid round every hollow, so that no earth is seen and nothing falls in."""
        lined = {}
        # At the height of a basement stands the basement: a hole in its floor stays open.
        solid = lambda q: q[1] >= BASEMENT or q in self.new or q in self.base and q not in self.gone          # noqa: E731
        cells = sorted(self.lining)
        for x, y, z in cells:
            floor, wall, ceiling = self.lining[x, y, z]
            for q, what in (((x, y - 1, z), floor), ((x, y + 1, z), ceiling), *(((x + a, y, z + b), wall) for a, b in FACING)):
                if q not in self.lining and not solid(q):
                    lined[q] = what
        for x, y, z in cells:
            for a in (-1, 0, 1):
                for h in (-1, 0, 1):
                    for b in (-1, 0, 1):
                        q = x + a, y + h, z + b
                        if q not in self.lining and not solid(q):
                            lined.setdefault(q, self.lining[x, y, z][1])
        self.new.update((q, M + name) for q, name in lined.items())
        self.deep = set(self.new)

    # -- the edge ------------------------------------------------------------
    def edge(self):
        """A rim one block outside the survey, as high as the ground beside it, with a fence on it."""
        feet = self.feet.T                                      # by x, z
        ours = self.low < 10 ** 6
        rim = ndimage.binary_dilation(ours, np.ones((3, 3))) & ~ours
        rim[:self.least[0]] = rim[:, :self.least[2]] = False      # the world starts at this corner, and stays there
        lip = np.zeros_like(ours)
        lip[self.least[0]], lip[:, self.least[2]] = ours[self.least[0]], ours[:, self.least[2]]
        high = ndimage.maximum_filter(np.where(ours, feet, -1), 3)
        top = high + 1 + ndimage.maximum_filter(self.half, 5)      # a jump from a road, half a block up, clears two
        posts = {}
        for x, z in np.argwhere(rim | lip).tolist():
            h = int(high[x, z])
            if h < 0:
                continue
            if rim[x, z]:
                self.new[x, h - 1, z] = M + "grass_block[snowy=false]"
                self.new[x, h - 2, z] = M + "dirt"
                self.low[x, z] = h - 2
            for y in range(h if rim[x, z] else int(feet[x, z]), int(top[x, z]) + 1):
                posts[x, y, z] = True
        for p in posts:
            if p in self.tall:                    # a wall or a bush stands there already
                continue
            self.new[p] = M + bars(p, posts, "spruce_fence")
        self.report["edge"] = int((rim | lip).sum())
        return ours

    # -- the earth -----------------------------------------------------------
    def earth(self, ours):
        """[x, z, y] of numbers in EARTH, from Y0 up."""
        rng = np.random.default_rng(1994)
        have = self.low < 10 ** 6
        low = np.where(have, self.low, 0)
        nx, nz = low.shape
        floor = np.minimum(BOTTOM, low - THICK)
        floor = np.where(have, ndimage.minimum_filter(np.where(have, floor, 10 ** 6), 5), 0)
        height = int(low.max()) - Y0
        y = np.arange(Y0, Y0 + height)
        surface = np.where(have, ndimage.gaussian_filter(low.astype(float), 2), 0)

        def blobs():
            v = ndimage.gaussian_filter(rng.standard_normal((nx // 8 + 3, nz // 8 + 3, height // 4 + 3)), 1)
            v = ndimage.zoom((v / v.std()).astype(np.float32), (4, 4, 2), order=1)
            return v.repeat(2, 0).repeat(2, 1).repeat(2, 2)[:nx, :nz, :height]
        a = blobs()
        deep = (surface[..., None] - y).astype(np.float32)
        inside = (y < low[..., None]) & (y >= floor[..., None]) & have[..., None]
        vol = np.full((nx, nz, height), ID["stone"], np.uint8)
        vol[a > 1.5] = ID["andesite"]
        vol[a < -1.7] = ID["granite"]
        vol[..., y < BOTTOM + 7] = ID["deepslate"]
        till = deep < 9 + 2 * a                                  # what the ice left on the hill
        vol[till] = ID["coarse_dirt"]
        vol[till & (a > .9)] = ID["gravel"]
        vol[till & (a < -1.1)] = ID["clay"]
        vol[deep < 3] = ID["dirt"]
        # Ore, in veins of up to eight blocks.
        rock = np.isin(np.arange(len(EARTH)), [ID[k] for k in ("stone", "andesite", "granite", "deepslate")])
        n = int(inside.sum() / 1800)
        kinds = rng.choice([ID[k] for k in ORES], n, p=np.array(list(ORES.values())) / sum(ORES.values())).astype(np.uint8)
        at = np.stack([rng.integers(0, m - 2, n) for m in vol.shape], 1)
        for d in np.ndindex(2, 2, 2):
            some = rng.random(n) < .6
            q = at[some] + d
            ok = rock[vol[tuple(q.T)]]
            vol[tuple(q[ok].T)] = kinds[some][ok]
        # As thick as the step to the next column, or one could dig out under it.
        vol[y <= ndimage.maximum_filter(floor, 3)[..., None]] = ID["bedrock"]
        inner = ours & ndimage.binary_dilation(~ours, np.ones((3, 3)))   # behind the rim: nobody digs out sideways
        vol[inner[..., None] & (deep > 3)] = ID["bedrock"]
        vol[~inside] = 0
        for p in list(self.air) + list(self.new) + [p for p in self.base if p[1] < Y0 + height]:
            if Y0 <= p[1] < Y0 + height:
                vol[p[0], p[2], p[1] - Y0] = 0
        self.report["footings"] = self.footings(vol, low, y)
        self.report["earth"] = int((vol > 0).sum())
        return vol

    def footings(self, vol, low, y):
        """Where the lawn beside a building lies lower than its walls, one would look at bare earth.
        There the wall goes on down, to a block under the lawn."""
        feet = self.feet.T
        lawn = (low < feet) & (feet - low <= 3)
        n = 0
        for a, b in ((0, 1), (0, -1), (1, 0), (-1, 0)):
            down = np.pad(np.where(lawn, feet - 1, 10 ** 6), 1, constant_values=10 ** 6)
            down = np.roll(down, (a, b), (0, 1))[1:-1, 1:-1]            # the lowest block of wall there is to see, less one
            shown = (y >= down[..., None]) & (vol > 0) & (vol != ID["bedrock"]) & (down < low - 1)[..., None]
            vol[shown] = ID["light_gray_concrete"]
            n += int(shown.sum())
        return n

    def run(self):
        self.heat_main()
        self.dungeon()
        self.line()
        ours = self.edge()
        vol = self.earth(ours)
        self.save(vol)

    def save(self, vol):
        out = self.out
        head = dict(size=list(vol.shape), y0=Y0, names=[M + n for n in EARTH], shift=[-self.least[0], 4 - self.least[1], -self.least[2]])
        with open(out / "earth.gz", "wb") as fh, gzip.GzipFile(fileobj=fh, mode="wb", compresslevel=6, mtime=0) as zf:
            zf.write(json.dumps(head).encode() + b"\n" + vol.tobytes())
        lines = without((out / "base.csv").read_text().splitlines(keepends=True), self.gone | self.new.keys())
        more = rows(self.new)
        for f in ("base.csv", "blocks.csv"):
            (out / f).write_text("".join(lines + more))
        self.places["paths"] += self.ways
        (out / "places.json").write_text(json.dumps(self.places))
        (out / "stairs.json").write_text(json.dumps(self.stairs, indent=0))
        (out / "under.json").write_text(json.dumps(dict(
            entities=self.entities, cells=sorted(self.deep), rim=sorted(self.new.keys() - self.deep),
            was=[[*p, self.base[p]] for p in sorted(self.base.keys() & (self.gone | self.new.keys()))]), indent=0))
        path = out / "report.json"
        path.write_text(json.dumps(json.loads(path.read_text()) | dict(under=self.report | dict(blocks=len(self.new), dungeon_rooms=9)), indent=1))
        print("under", self.report, len(self.new), "blocks")


def main():
    Under(sys.argv[1]).run()


if __name__ == "__main__":
    main()
