#!/usr/bin/env python3
"""The same campus as a world of Rustcraft (github.com/rustcraft-dev/rustcraft).

    rustcraft.py out/campus out/campus/rustcraft      # -> the world's folder, and a .zip beside it

Rustcraft is a game of its own and opens no Minecraft world. Its worlds are a folder of
`saves/`: `world.ron`, and the blocks in `chunks/<x>_<y>_<z>.region`. This writes both from
blocks.csv and the earth of under.py, the way `docs/reference/architecture/saves.md` and
`crates/server/src/world/chunk_files.rs` of the game say (format version 11, December 2026).

Its blocks are not Minecraft's. BLOCKS says which one stands for which: always one of the same
shape, so that every stair and door works, and the one nearest in colour: the same name is often
another shade there (its light_gray_concrete is Minecraft's smooth stone). The mean colours of the
pictures of both games were compared for this, December 2026.
"""
from __future__ import annotations

import collections
import json
import struct
import sys
import zipfile
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent))
import audit  # noqa: E402
from edits import parse  # noqa: E402
from pieces import read_blocks  # noqa: E402
from under import Earth  # noqa: E402

VERSION = 11
SPAWN = 0, 65, 0                 # where the feet of a new player are, in a world of the type Void
NOON = 20 * 60 * 20 * 3 // 4      # a day there has 24000 steps and begins at sunset
SIDE, REGION = 16, 8             # blocks to a chunk, chunks to a region
WOODS = "oak spruce jungle acacia birch dark_oak".split()
COLOURS = ("white orange magenta light_blue yellow lime pink gray light_gray cyan purple blue brown green red black").split()
# A shut door lies on its front there, the high half of a stair at its back, a ladder hangs on its front.
BACK = {"south": 0, "west": 1, "north": 2, "east": 3}
FRONT = {"north": 0, "east": 1, "south": 2, "west": 3}

BLOCKS = {
    "grass_block": "grass", "smooth_stone": "light_gray_concrete", "polished_andesite": "polished_stone", "andesite": "stone",
    "polished_diorite": "calcite", "smooth_quartz": "wool", "light_gray_concrete": "gray_concrete", "stripped_oak_wood": "larch_planks", "oak_planks": "larch_planks", "stone_bricks": "hewn_stone", "mossy_stone_bricks": "hewn_stone",
    "polished_deepslate": "polished_slate", "deepslate": "slate", "deepslate_bricks": "slate", "deepslate_tiles": "polished_slate",
    "chiseled_deepslate": "chiseled_slate", "tuff": "quay_stone", "granite": "red_sandstone", "bricks": "brick_wall",
    "moss_block": "moss", "mossy_cobblestone": "cobblestone", "warped_planks": "cyan_concrete", "mangrove_planks": "red_terracotta",
    "waxed_copper_block": "copper_block", "waxed_oxidized_copper": "cyan_terracotta", "gilded_blackstone": "gold_ore",
    "polished_blackstone": "polished_gloomrock", "polished_blackstone_bricks": "polished_gloomrock", "smooth_basalt": "basalt",
    "amethyst_block": "geodestone", "prismarine": "cyan_terracotta", "prismarine_bricks": "light_blue_terracotta",
    "dark_prismarine": "cyan_concrete", "sea_lantern": "lighthouse_lantern", "shroomlight": "lighthouse_lantern", "brown_mushroom_block": "terracotta",
    "red_mushroom_block": "red_terracotta", "mushroom_stem": "white_terracotta", "bone_block": "limestone", "emerald_block": "green_concrete",
    "white_wool": "wool", "blast_furnace": "lit_furnace", "smoker": "lit_furnace", "spawner": "polished_basalt", "amethyst_cluster": "azure_cluster",
    # Railings: panes of dark glass for bars, and the one fence there is for every wood.
    "iron_bars": "black_stained_glass_pane", "stone_brick_wall": "hewn_stone_low_wall", "cobblestone_wall": "cobblestone_low_wall",
    "pink_tulip": "poppy", "red_tulip": "poppy", "orange_tulip": "poppy", "white_tulip": "dandelion", "oxeye_daisy": "dandelion",
    "cornflower": "poppy", "azure_bluet": "dandelion", "allium": "heather", "short_grass": "fern", "tall_grass": "fern",
    # Ores: what it has no ore of is another's.
    "redstone_ore": "copper_ore", "lapis_ore": "tin_ore", "emerald_ore": "diamond_ore",
    # Slabs and stairs of stone: (what they are cut from)
    "smooth_stone_slab": "stone_slab", "andesite_slab": "stone_slab", "stone_slab": "stone_slab", "stone_brick_slab": "hewn_stone_slab",
    "polished_deepslate_slab": "slate_slab", "stone_brick_stairs": "hewn_stone_stairs", "polished_deepslate_stairs": "slate_stairs",
    "deepslate_brick_stairs": "slate_stairs", "stone_stairs": "stone_stairs", "cobblestone_stairs": "cobblestone_stairs",
    # Out of doors: gravel walks, brick, panels, stall lines and hydrants.
    "diorite": "calcite", "diorite_slab": "stone_slab", "polished_diorite_slab": "stone_slab", "polished_andesite_slab": "stone_slab",
    "smooth_sandstone": "limestone", "cut_sandstone": "limestone", "cherry_planks": "white_terracotta",
    "stripped_birch_log": "willow_planks", "stripped_mangrove_log": "red_terracotta",
    "birch_planks": "willow_planks", "jungle_planks": "larch_planks", "stripped_jungle_log": "larch_planks", "stripped_spruce_log": "spruce_planks",
    "iron_block": "tin_block", "gray_concrete": "polished_gloomrock", "cyan_terracotta": "quay_stone", "red_nether_brick_wall": "cobblestone_low_wall",
    # Canopies and what stands on the roofs.
    "cherry_slab": "limestone_slab", "smooth_sandstone_slab": "limestone_slab", "cut_sandstone_slab": "limestone_slab", "cobblestone_slab": "stone_slab",
    "warped_slab": "slate_slab", "mangrove_slab": "acacia_slab", "andesite_wall": "cobblestone_low_wall", "diorite_wall": "hewn_stone_low_wall",
    "smooth_quartz_stairs": "limestone_stairs", "smooth_quartz_slab": "limestone_slab", "quartz_stairs": "limestone_stairs",
}
SAME = set("""dirt coarse_dirt gravel clay stone bedrock cobblestone glass glass_pane bookshelf ladder water campfire chest calcite sand
    sandstone red_sandstone gold_block iron_block diamond_block coal_ore iron_ore copper_ore gold_ore diamond_ore poppy dandelion fern
    terracotta mycelium podzol ice packed_ice blue_ice snow obsidian basalt furnace torch""".split())
SAME |= {f"{c}_{k}" for c in COLOURS for k in ("wool", "concrete", "terracotta", "stained_glass", "stained_glass_pane", "carpet")} - {"white_wool"}
SAME |= {f"{w}_{k}" for w in WOODS for k in ("log", "planks", "stairs", "slab", "leaves", "fence_gate")}
FULL = {"slab": "", "stone_slab": "polished_stone", "hewn_stone_slab": "hewn_stone", "slate_slab": "polished_slate", "limestone_slab": "limestone"}


def translate(state, memo={}):                                                          # noqa: B006
    """A block of Minecraft -> (name, direction) in Rustcraft, or None where there is nothing like it."""
    if state in memo:
        return memo[state]
    body, props = parse(state)
    body = body.removeprefix("minecraft:")
    name, way = BLOCKS.get(body) or (body if body in SAME else None), 0
    wood = next((w for w in ("dark_oak", *WOODS) if body.removeprefix("stripped_").startswith(w + "_")), "oak")
    if body.endswith("_door"):
        wood = wood if wood != "oak" or body.startswith("oak") else "spruce"
        name = "door" if wood == "oak" else f"{wood}_door"
        name = ("open_" if props.get("open") == "true" else "") + name + ("_top" if props.get("half") == "upper" else "")
    elif body.endswith("_trapdoor"):                    # lockers and rims: open, it stands where a shut door would
        name = ("open_" if props.get("open") == "true" else "") + "willow_trapdoor"
    elif body.endswith(("_fence", "_fence_gate")) and name is None:
        name = "fence"
    elif name is None and (body.startswith("stripped_") or body.endswith("_wood")):
        name = f"{wood}_planks" if "wood" in body or wood == "jungle" else f"{wood}_log"
    elif body in ("lantern", "soul_lantern"):
        name = ("hanging_" if props.get("hanging") == "true" else "") + ("blue_lantern" if body[0] == "s" else "lantern")
    if name and name.endswith("_slab") and props.get("type") in ("top", "double") or name and name.endswith("_stairs") and props.get("half") == "top":
        # Neither hangs from a ceiling there. What a player walks into stays: the whole block.
        stem = name.rsplit("_", 1)[0]
        name = FULL.get(stem + "_slab") or (stem + "_planks" if stem in WOODS else stem)
    if name and "facing" in props and props["facing"] in FRONT:
        way = (FRONT if body in ("chest", "furnace", "blast_furnace", "smoker") else BACK)[props["facing"]]
    memo[state] = (name, way) if name else None
    return memo[state]


# -- the files ----------------------------------------------------------------
def varint(n):
    """bincode's: a byte, or 251 and two, or 252 and four."""
    return bytes([n]) if n < 251 else b"\xfb" + struct.pack("<H", n) if n < 65536 else b"\xfc" + struct.pack("<I", n)


def lz4(data):
    """An lz4 block that is one run of literals, after its size. The game packs it better when it saves."""
    n, head = len(data), b""
    if n >= 15:
        rest = n - 15
        head = b"\xff" * (rest // 255) + bytes([rest % 255])
    return struct.pack("<I", n) + bytes([min(n, 15) << 4]) + head + data


def chunk(cells, coded):
    """16x16x16 numbers in the order x, y, z -> the bytes of the chunk, as runs of the same block."""
    flat = cells.reshape(-1)
    cut = np.flatnonzero(np.r_[True, flat[1:] != flat[:-1]])
    size = np.diff(np.r_[cut, flat.size])
    if len(cut) == flat.size:                       # that many entries mean cells, not runs
        return lz4(varint(flat.size) + b"".join(coded[v] for v in flat.tolist()))
    return lz4(varint(len(cut)) + b"".join(varint(n) + coded[v] for n, v in zip(size.tolist(), flat[cut].tolist())))


def region(chunks):
    """{(x, y, z) in the region: bytes} -> the file."""
    index, body, at = b"", b"", 4 + REGION ** 3 * 8
    for slot in np.ndindex(REGION, REGION, REGION):
        c = chunks.get(slot, b"")
        index += struct.pack("<II", at, len(c))
        body += c
        at += len(c)
    return b"RCR1" + index + body


def tight(world):
    """Open trapdoors in a way one block wide. A player there is 0.8 blocks wide, not 0.6, and does not get past one
    unless there is a second block beside it: these stay out. (The cells that go.)"""
    ahead = {"north": (0, 0, -1), "south": (0, 0, 1), "east": (1, 0, 0), "west": (-1, 0, 0)}
    plates = {q: parse(b)[1]["facing"] for q, b in world.items() if "_trapdoor[" in b and "open=true" in b}
    out = set()
    for q, way in plates.items():
        n = tuple(a + b for a, b in zip(q, ahead[way]))
        if plates.get(n) != way and (n not in world or audit.kind_of(world[n])[0] in (audit.AIR, audit.DOOR)):
            continue
        out.add(q)
        for up in (1, -1):                           # and what stands on it, or under it
            p = q[0], q[1] + up, q[2]
            while plates.get(p) == way:
                out.add(p)
                p = p[0], p[1] + up, p[2]
    return out


def export(out, dest):
    out, dest = Path(out), Path(dest)
    world, earth = read_blocks(out / "blocks.csv"), Earth(out)
    dug = read_blocks(out / "dug.csv") if (out / "dug.csv").exists() else {}
    spawn = json.loads((out / "report.json").read_text()).get("spawn") if (out / "report.json").exists() else None
    if not spawn:
        spawn = min(world)
    shift = np.array(SPAWN) - spawn
    narrow = tight(world)
    world = {q: b for q, b in world.items() if q not in narrow}
    # Numbers: 0 is air, k the k-1st of `kinds`.
    kinds, number, lost, cells = [], {}, collections.Counter(), []

    def of(state):
        if state not in number:
            to = translate(state)
            if to and to not in kinds:
                kinds.append(to)
            number[state] = kinds.index(to) + 1 if to else 0
        if not number[state]:
            lost[state.split("[")[0].removeprefix("minecraft:")] += 1
        return number[state]
    at = np.array(list(world), int)
    value = np.fromiter((of(b) for b in world.values()), np.int64, len(world))
    lo, hi = at.min(0), at.max(0)
    if earth.vol is not None:
        nx, nz, ny = earth.vol.shape
        lo, hi = np.minimum(lo, [0, earth.y0, 0]), np.maximum(hi, [nx - 1, earth.y0 + ny - 1, nz - 1])
    lo = (lo + shift) // SIDE * SIDE                                      # the chunk that corner is in
    size = (hi + shift - lo) // SIDE * SIDE + SIDE
    vol = np.zeros(size, np.uint8)
    if earth.vol is not None:
        ids = np.array([0] + [of(n) for n in earth.names[1:]], np.uint8)
        a = shift + [0, earth.y0, 0] - lo
        v = ids[earth.vol].transpose(0, 2, 1)
        vol[a[0]:a[0] + v.shape[0], a[1]:a[1] + v.shape[1], a[2]:a[2] + v.shape[2]] = v
    if dug:
        vol[tuple((np.array(list(dug)) + shift - lo).T)] = 0
    if len(kinds) > 255:
        raise SystemExit("too many kinds of blocks for one byte")
    vol[tuple((at + shift - lo).T)] = value

    names = sorted({n for n, _ in kinds})
    # Some(block, direction, how far it is broken, how far a liquid has run), or None
    coded = [b"\x00"] + [b"\x01" + varint(names.index(n)) + bytes([way, 0, 0]) for n, way in kinds]
    regions = collections.defaultdict(dict)
    for c in np.ndindex(*(size // SIDE)):
        part = vol[tuple(slice(k * SIDE, k * SIDE + SIDE) for k in c)]
        if part.any():
            c = (lo // SIDE + c)
            regions[tuple((c // REGION).tolist())][tuple((c % REGION).tolist())] = chunk(part, coded)
    (dest / "chunks").mkdir(parents=True, exist_ok=True)
    for old in (dest / "chunks").glob("*.region"):
        old.unlink()
    for r, chunks in regions.items():
        (dest / "chunks" / f"{r[0]}_{r[1]}_{r[2]}.region").write_bytes(region(chunks))
    listed = ", ".join(f'"{n}"' for n in names)
    (dest / "world.ron").write_text(f"""(
    format_version: {VERSION},
    name: "{dest.name}",
    seed: (1994),
    time: {NOON},
    mobs: {{}},
    generation: (preset: Void, villages: false, dungeons: false, deep: true, great_structures: Some([]), biomes: Atlas, round: false),
    difficulty: Peaceful,
    game_mode: Creative,
    block_names: Some([{listed}]),
)
""")
    with zipfile.ZipFile(dest.with_suffix(".zip"), "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(dest.rglob("*")):
            if f.is_file():
                z.write(f, f"{dest.name}/{f.relative_to(dest)}")
    told = dict(blocks=int((vol > 0).sum()), kinds=len(names), regions=len(regions), shift=shift.tolist(), left_out=dict(lost), narrow=len(narrow))
    print(f"{dest}: {told['blocks']} blocks of {told['kinds']} kinds in {told['regions']} regions, {dest.with_suffix('.zip').stat().st_size / 1e6:.1f} MB zipped"
          + (f"; {len(narrow)} thin plates left out where the way is one wide" if narrow else "")
          + (f"; nothing like {', '.join(f'{k} ({n})' for k, n in lost.most_common())}" if lost else ""))
    return vol, lo, names, kinds, told


def main():
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    export(*sys.argv[1:])


if __name__ == "__main__":
    main()
