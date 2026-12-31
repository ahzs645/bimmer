#!/usr/bin/env python3
"""Draw a build: one plan per floor and a cutaway from above the south-east.

    picture.py out/campus [--scale 4]

Plans show what a player standing on that floor meets: walls, doors (orange),
stairs (red, lighter towards the top step), lifts (magenta), and the floor's
own colours by use.
"""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw

from shells import PALETTE

COLOUR = {
    "light_gray_wool": (222, 222, 218), "white_concrete": (70, 74, 80), "light_gray_concrete": (38, 41, 46), "polished_diorite": (110, 114, 120),
    "glass": (120, 196, 232), "light_blue_stained_glass": (150, 210, 235), "oak_door": (236, 140, 30),
    "ladder": (214, 60, 190), "stone_brick_stairs": (214, 48, 48), "stone_bricks": (236, 170, 160),
    "smooth_stone": (226, 226, 222), "polished_andesite": (214, 224, 230), "birch_planks": (232, 218, 176),
    "acacia_planks": (232, 178, 140), "oak_planks": (206, 170, 112), "oak_slab": (206, 170, 112),
    "grass_block": (176, 204, 142), "dirt": (150, 120, 90), "iron_bars": (96, 150, 150), "lantern": (250, 220, 120),
    "pink_terracotta": (226, 190, 194), "yellow_terracotta": (246, 214, 140), "purple_terracotta": (200, 186, 226),
    "lime_terracotta": (180, 220, 190), "orange_terracotta": (248, 222, 170), "magenta_terracotta": (228, 184, 214),
    "light_gray_terracotta": (214, 206, 200), "white_terracotta": (236, 228, 220),
    "light_blue_terracotta": (176, 206, 226),
    "andesite": (196, 192, 184), "andesite_slab": (206, 202, 194), "stone_brick_slab": (178, 168, 160),
    "polished_deepslate": (92, 94, 100), "polished_deepslate_slab": (100, 102, 108), "stone_brick_wall": (120, 120, 120),
    "spruce_leaves": (62, 98, 62), "birch_leaves": (112, 148, 74), "spruce_log": (84, 62, 40), "birch_log": (214, 210, 200),
    "sea_lantern": (250, 240, 170), "shroomlight": (244, 200, 130), "campfire": (240, 120, 40), "smooth_stone_slab": (190, 190, 186),
}


# A room's colour says what it is for, as on PGMaps' own map. In the world floors are floors.
TINT = {"staff": (226, 190, 194), "teaching": (246, 214, 140), "lab": (200, 186, 226), "study": (180, 220, 190),
        "meeting": (248, 222, 170), "office": (232, 218, 176), "retail": (228, 184, 214), "dining": (232, 178, 140),
        "suite": (214, 206, 200), "other": (236, 228, 220), "washroom": (176, 206, 226)}

# From outside, walls in their own colours; on a plan they are ink.
OUTSIDE = {k: tuple(int(v[i:i + 2], 16) for i in (0, 2, 4)) for k, v in PALETTE.items()} | {
    "podzol": (110, 80, 45), "water": (62, 108, 196), "coarse_dirt": (119, 85, 59), "moss_block": (89, 109, 45), "short_grass": (120, 170, 90), "fern": (90, 140, 60),
    "poppy": (214, 48, 44), "dandelion": (246, 214, 62), "oak_leaves": (74, 122, 52), "grass_block": (124, 170, 86), "polished_andesite": (132, 135, 134),
    "polished_andesite_slab": (132, 135, 134), "andesite": (136, 136, 137), "andesite_slab": (136, 136, 137), "stone_brick_slab": (122, 121, 122),
    "polished_deepslate": (74, 74, 77), "polished_deepslate_slab": (74, 74, 77), "polished_diorite_slab": (192, 193, 194), "diorite": (189, 188, 189),
    "diorite_slab": (189, 188, 189), "smooth_quartz": (236, 230, 223), "smooth_quartz_slab": (236, 230, 223), "smooth_stone_slab": (160, 160, 160),
    "iron_block": (220, 220, 220), "cobblestone": (127, 127, 127), "cut_sandstone": (218, 207, 160), "cherry_planks": (226, 178, 172), "stripped_spruce_wood": (115, 89, 52),
    "stripped_spruce_log": (115, 89, 52), "glass": (150, 190, 205), "blue_stained_glass": (51, 76, 178), "gray_stained_glass": (76, 76, 76), "spruce_fence": (114, 84, 48),
    "spruce_slab": (114, 84, 48), "iron_bars": (110, 114, 113), "yellow_concrete": (240, 175, 21), "red_concrete": (142, 32, 32), "blue_concrete": (44, 46, 143),
    "orange_concrete": (224, 97, 0), "blue_terracotta": (74, 59, 91), "red_wool": (160, 39, 34), "white_wool": (233, 236, 236), "blue_wool": (53, 57, 157),
    "green_wool": (84, 109, 27), "red_nether_brick_wall": (150, 24, 24), "birch_door": (216, 200, 150), "spruce_door": (106, 80, 48), "dark_oak_door": (75, 49, 24), "stone_stairs": (126, 126, 126), "light_gray_wool": (142, 142, 134),
    "stripped_oak_wood": (177, 144, 86), "red_terracotta": (143, 61, 47), "gray_wool": (63, 68, 72), "bricks": (151, 98, 83), "stripped_jungle_log": (172, 133, 85),
    "dark_oak_planks": (67, 43, 20), "warped_fence": (43, 105, 99), "mangrove_fence": (118, 54, 48), "glass_pane": (150, 190, 205), "light_blue_concrete": (36, 137, 199),
    "stripped_jungle_wood": (172, 133, 85), "bookshelf": (117, 95, 59), "oak_stairs": (162, 131, 79), "birch_fence": (192, 175, 121), "oak_log": (109, 85, 51),
    # What halls.py measures indoors.
    "acacia_door": (168, 91, 50), "spruce_door": (107, 81, 49), "warped_door": (43, 105, 99), "birch_slab": (192, 175, 121), "dark_oak_slab": (67, 43, 20),
    "clay": (161, 166, 179), "cyan_concrete": (21, 119, 136), "cyan_terracotta": (87, 91, 91), "dark_prismarine": (52, 92, 76), "gray_concrete": (55, 58, 62),
    "iron_trapdoor": (203, 202, 202), "smooth_sandstone": (224, 214, 170), "stripped_birch_log": (197, 176, 118), "stripped_mangrove_log": (120, 54, 48),
    "stripped_oak_log": (177, 144, 86), "tuff": (108, 109, 103), "white_stained_glass": (225, 228, 230), "orange_terracotta": (161, 83, 37),
    "white_concrete": (222, 226, 226), "light_gray_concrete": (158, 158, 150), "polished_diorite": (192, 193, 194),
    "cherry_slab": (226, 178, 172), "smooth_sandstone_slab": (223, 214, 170), "cut_sandstone_slab": (218, 207, 160), "cobblestone_slab": (127, 127, 127),
    "warped_slab": (43, 105, 99), "mangrove_slab": (118, 54, 48), "jungle_slab": (160, 115, 80), "birch_slab": (192, 175, 121), "jungle_fence": (160, 115, 80),
    "andesite_wall": (136, 136, 137), "diorite_wall": (189, 188, 189),
           "smooth_stone": (178, 178, 176), "white_terracotta": (214, 190, 172), "stone_bricks": (150, 146, 142)}


def grid(path, real=False):
    """A wall is a wall in these pictures, and a floor a floor, whatever finish.py made them of. Not in a `real` one."""
    names, ids, rows, plain = [""], {}, [], {}
    if not real and (Path(path).parent / "plain.csv").exists():
        with open(Path(path).parent / "plain.csv") as fh:
            next(fh)
            plain = {tuple(r[:3]): [r[3], r[4].removeprefix("minecraft:").split("[")[0]] for r in csv.reader(fh)}
    with open(path) as fh:
        next(fh)
        for line in fh:
            x, y, z, block = line.rstrip("\n").split(",", 3)
            name = block.strip('"').split("[")[0].removeprefix("minecraft:")
            now = plain.get((x, y, z))
            if now and now[0] == name and now[1]:
                name = now[1]
            if name not in ids:
                ids[name] = len(names)
                names.append(name)
            rows.append((int(x), int(y), int(z), ids[name]))
    a = np.array(rows)
    g = np.zeros(a[:, :3].max(0) + 1, np.uint8)
    g[tuple(a[:, :3].T)] = a[:, 3]
    colour = np.array([(255, 255, 255)] + [COLOUR.get(n, (200, 120, 200)) for n in names[1:]], np.uint8)
    return g, names, colour


def plan(g, names, colour, y, storey=4, rooms=(), corner=(0, 0)):
    """The floor at feet height y: what stands on it, else the floor itself."""
    out = np.full((g.shape[0], g.shape[2], 3), 255, np.uint8)
    skip = [names.index(n) for n in ("lantern",) if n in names]
    for k in range(y - 1, min(y + 2, g.shape[1])):
        layer = g[:, k].copy()
        layer[np.isin(layer, skip)] = 0
        if k == y + 1:             # only walls rise this high; keep doors and steps on show
            layer[(g[:, y] != 0)] = 0
        out[layer > 0] = colour[layer[layer > 0]]
        if k == y - 1:
            for r in rooms:
                if r.get("use") in TINT:
                    for x, h, z in r["cells"]:
                        x, z = x - corner[0], z - corner[1]
                        if h == y and 0 <= x < out.shape[0] and 0 <= z < out.shape[1] and layer[x, z]:
                            out[x, z] = TINT[r["use"]]
    stair = names.index("stone_brick_stairs") if "stone_brick_stairs" in names else -1
    for k in range(y, min(y + storey, g.shape[1])):
        hit = g[:, k] == stair
        t = (k - y) / storey
        out[hit] = (214, int(48 + 120 * t), int(48 + 100 * t))
    return out.transpose(1, 0, 2)


def cutaway(g, colour, s=3):
    """Seen from the south-east, 2:1, painter's order."""
    nx, ny, nz = g.shape
    width, height = (nx + nz) * s, (nx + nz) * s // 2 + ny * s + 2 * s
    img = np.full((height, width, 3), 255, np.uint8)
    x, y, z = np.nonzero(g)
    # Skip blocks nobody can see: covered above, east and south.
    pad = np.pad(g, ((0, 1), (0, 1), (0, 1)))
    seen = (pad[x + 1, y, z] == 0) | (pad[x, y + 1, z] == 0) | (pad[x, y, z + 1] == 0)
    x, y, z = x[seen], y[seen], z[seen]
    order = np.lexsort((y, x + z))
    x, y, z = x[order], y[order], z[order]
    c = colour[g[x, y, z]].astype(float)
    left = (x - z + nz - 1) * s
    top = (x + z) * s // 2 + (ny - 1 - y) * s
    for i in range(2 * s):
        half = i if i < s else 2 * s - 1 - i
        for j in range(2 * s):
            lid = s // 2
            row = top + j + (lid - half // 2)
            shade = 1.0 if j < half + 1 else (0.72 if i < s else 0.86)
            if j > s + half:
                continue
            img[np.clip(row, 0, height - 1), left + i] = (c * shade).astype(np.uint8)
    return img


def overview(g, names, colour):
    """The whole site from straight above, lit from the north-west, taller things casting shade."""
    top = g.shape[1] - 1 - (g[:, ::-1] > 0).argmax(1)
    any_ = (g > 0).any(1)
    seen = np.take_along_axis(g, top[:, None], 1)[:, 0]
    c = colour[seen].astype(float)
    h = np.where(any_, top, 0).astype(float)
    dx, dz = np.gradient(h)
    c *= np.clip(1 + 0.11 * (dx + dz), 0.55, 1.25)[..., None]
    c[~any_] = 255
    return np.clip(c, 0, 255).astype(np.uint8).transpose(1, 0, 2)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("build", type=Path)
    ap.add_argument("--scale", type=int, default=4)
    a = ap.parse_args()
    g, names, colour = grid(a.build / "blocks.csv")
    report = json.loads((a.build / "report.json").read_text())
    places = a.build / "places.json"
    rooms = json.loads(places.read_text()).get("inside", []) if places.exists() else []
    whole = [0, 0, g.shape[0] - 1, g.shape[2] - 1]
    for name, (y, x0, z0, x1, z1) in (report.get("views") or {k: [y, *whole] for k, y in report["feet"].items()}).items():
        part = plan(g[x0:x1 + 1, :, z0:z1 + 1], names, colour, y, rooms=rooms, corner=(x0, z0))
        img = Image.fromarray(part).resize((part.shape[1] * a.scale, part.shape[0] * a.scale), Image.NEAREST)
        ImageDraw.Draw(img).text((8, 8), f"{name}  (feet at y={y})", fill=(0, 0, 0))
        img.save(a.build / f"plan_{name}.png")
    if "views" in report:                                    # from outside, what it is made of
        g, names, colour = grid(a.build / "blocks.csv", real=True)
    for i, n in enumerate(names):
        colour[i] = OUTSIDE.get(n, colour[i])
    if "views" in report:
        Image.fromarray(overview(g, names, colour)).resize((2 * g.shape[0], 2 * g.shape[2]), Image.NEAREST).save(
            a.build / "overview.png")
    Image.fromarray(cutaway(g, colour, 2 if "views" in report else 3)).save(a.build / "cutaway.png")


if __name__ == "__main__":
    main()
