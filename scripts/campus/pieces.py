#!/usr/bin/env python3
"""Keep the campus as small pieces: one file per building and storey.

    pieces.py split out/campus campus/main        # write campus/main/world, say what changed
    pieces.py join  campus/main out.csv [07 04/2]  # put them (or some) back together
    pieces.py list  campus/main

A piece is a CSV of runs, `y,z,x,n,block`: n blocks eastward from x. Positions
count from the piece's own corner, which only index.json knows, so a building
that slides over as a whole changes one line and not its file.

A piece of trees starts with one row for each tree, `y,z,x,height,tree:spruce`:
trees.py grows it. The runs after them are what is different from that, `air`
for a leaf that is missing because something stands there.
"""
from __future__ import annotations

import argparse
import collections
import csv
import gzip
import hashlib
import json
import sys
from pathlib import Path

import numpy as np
from scipy import ndimage

sys.path.insert(0, str(Path(__file__).resolve().parent))
import trees  # noqa: E402

TREES = tuple(f"minecraft:{k}_{p}" for k in ("birch", "spruce") for p in ("log", "leaves"))
REACH = 4        # blocks around its rooms that still belong to a building
TILE = 128       # open ground, and the trees on it, are cut into squares


def read_blocks(path):
    """blocks.csv -> {(x, y, z): state}"""
    with open(path, newline="") as fh:
        rows = csv.reader(fh)
        next(rows)
        return {(int(x), int(y), int(z)): b for x, y, z, b in rows}


def write_blocks(path, world):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="") as fh:
        fh.write("x,y,z,block\n")
        fh.writelines(f'{x},{y},{z},"{b}"\n' if "," in b else f"{x},{y},{z},{b}\n"
                      for (x, y, z), b in sorted(world.items(), key=lambda k: (k[0][1], k[0][2], k[0][0])))


def stamp(out):
    """The name of a build: the map it holds and the earth under it, without the edits."""
    name = hashlib.sha256((Path(out) / "base.csv").read_bytes())
    earth = Path(out) / "earth.gz"
    if earth.exists():
        with gzip.open(earth) as fh:
            name.update(fh.read())
    return name.hexdigest()[:8]


def short(b):
    return b.removeprefix("minecraft:")


def bands(places, building):
    """[(first y, storey)] going up: a storey starts with its own slab."""
    first = {}
    for r in places["inside"]:
        if building is not None and r["number"].split("-")[0] != building:
            continue
        for _, y, _ in r["cells"][:1]:
            first.setdefault(r["storey"], collections.Counter())[y - 1] += len(r["cells"])
    low = {s: min(y for y, n in c.items() if n > 0.05 * sum(c.values())) for s, c in first.items()}
    return sorted((y, s) for s, y in low.items())


def owners(world, places, only=None, other=None, deep=frozenset()):
    """{(x, y, z): piece name}. `other` numbers the buildings without floor plans, by [z, x];
    `deep` is what under.py put below them all."""
    at = np.array(list(world))
    lo, hi = at.min(0), at.max(0)
    shape = hi[0] - lo[0] + 1, hi[2] - lo[2] + 1
    names, votes = [], {}
    for r in places["inside"]:
        b = only or r["number"].split("-")[0]
        if not only and not b.isalnum():
            continue
        v = votes.setdefault(b, np.zeros(shape, np.int32))
        for x, _, z in r["cells"]:
            v[x - lo[0], z - lo[2]] += 1
    names = sorted(votes)
    count = np.array([votes[n] for n in names])
    which = np.where(count.max(0) > 0, count.argmax(0), -1)
    dist, near = ndimage.distance_transform_edt(which < 0, return_indices=True)
    which = np.where(dist <= REACH, which[near[0], near[1]], -1)
    levels = [bands(places, None if only else n) for n in names]
    starts = [np.array([y for y, _ in v]) for v in levels]
    out = {}
    for (x, y, z), b in world.items():
        if b.startswith(TREES):
            out[x, y, z] = f"trees/{(x - lo[0]) // TILE}-{(z - lo[2]) // TILE}"
            continue
        if (x, y, z) in deep:
            out[x, y, z] = "under/campus"
            continue
        if other is not None and other[z, x]:
            out[x, y, z] = f"undrawn/{other[z, x]}"
            continue
        k = which[x - lo[0], z - lo[2]]
        if k < 0:
            out[x, y, z] = f"ground/{(x - lo[0]) // TILE}-{(z - lo[2]) // TILE}"
        else:
            out[x, y, z] = f"{names[k]}/{levels[k][max(int(np.searchsorted(starts[k], y, 'right')) - 1, 0)][1]}"
    return out


def runs(blocks):
    """{(x, y, z): state} -> sorted [y, z, x, n, state]"""
    out = []
    for (y, z, x), b in sorted(((y, z, x), short(b)) for (x, y, z), b in blocks.items()):
        if out and out[-1][0] == y and out[-1][1] == z and out[-1][4] == b and out[-1][2] + out[-1][3] == x:
            out[-1][3] += 1
        else:
            out.append([y, z, x, 1, b])
    return out


def load_piece(folder, name, origin):
    ox, oy, oz = origin
    out, forest = {}, []
    with open(Path(folder) / "world" / f"{name}.csv", newline="") as fh:
        for r in csv.DictReader(fh):
            x, y, z = int(r["x"]) + ox, int(r["y"]) + oy, int(r["z"]) + oz
            if r["block"].startswith("tree:"):
                forest.append((x, y, z, int(r["n"]), r["block"] == "tree:birch"))
                continue
            for k in range(int(r["n"])):
                out[x + k, y, z] = "minecraft:" + r["block"]
    return grow(forest) | out if forest else out


def grow(forest):
    """All trunks stand; where two crowns meet, the first tree's leaves stay."""
    out = {}
    for t in forest:
        for p, b in trees.blocks(*t):
            if p not in out or "_log" in b:
                out[p] = b
    return out


def index(folder):
    path = Path(folder) / "world" / "index.json"
    return json.loads(path.read_text()) if path.exists() else dict(pieces={})


def join(folder, only=()):
    pieces = index(folder)["pieces"]
    pick = [n for n in pieces if not only or any(n == o or n.startswith(o + "/") for o in only)]
    missing = [o for o in only if not any(n == o or n.startswith(o + "/") for n in pieces)]
    if missing or not pick:
        raise SystemExit(f"no such piece: {', '.join(missing) or folder}. Try: pieces.py list {folder}")
    world = {}
    for n in pick:
        # "air" is a leaf missing from this piece's own trees, not a hole in another piece.
        world.update((p, b) for p, b in load_piece(folder, n, pieces[n]["at"]).items() if b != "minecraft:air")
    return world


def rooms_of(places):
    out = {}
    for r in places["inside"]:
        if r["cells"]:
            c = np.array(r["cells"])
            lo, hi = c.min(0), c.max(0)
            out[f"{r['number']} {r['storey']}"] = [int(v) for v in (lo[0], lo[1], lo[2], hi[0], hi[2], len(c))]
    return out


def split(out, folder):
    """Write the pieces of a finished build; return what is different from before."""
    out, folder = Path(out), Path(folder)
    world, places = read_blocks(out / "blocks.csv"), json.loads((out / "places.json").read_text())
    only = None if any(r["number"].split("-")[0].isalnum() and "-" in r["number"] for r in places["inside"]) else "all"
    site = out / "ground.npz"
    other = np.load(site)["other"] if site.exists() else None
    forest = collections.defaultdict(list)
    if site.exists():
        lo = min(p[0] for p in world), min(p[2] for p in world)
        for x, y, z, tall, leafy in np.load(site)["trees"].tolist():
            if world.get((x, y, z), "").endswith("_log[axis=y]"):
                forest[f"trees/{(x - lo[0]) // TILE}-{(z - lo[1]) // TILE}"].append((x, y, z, tall, bool(leafy)))
    parts, below = collections.defaultdict(dict), out / "under.json"
    deep = {tuple(p) for p in json.loads(below.read_text())["cells"]} if below.exists() else ()
    for p, name in owners(world, places, only, other, deep).items():
        parts[name][p] = world[p]
    # A crown reaches over the edge of its square: leaves go where their tree is.
    for name, stand in forest.items():
        for p in grow(stand):
            there = world.get(p, "")
            if there.startswith(TREES):
                for other in {name, f"trees/{(p[0] - lo[0]) // TILE}-{(p[2] - lo[1]) // TILE}"}:
                    parts[other][p] = there
            else:
                parts[name][p] = "minecraft:air"
    old, dest = index(folder)["pieces"], folder / "world"
    before = {n: load_piece(folder, n, old[n]["at"]) for n in old}
    new, news = {}, {}
    for name, blocks in sorted(parts.items()):
        at = np.array(list(blocks)).min(0).tolist()
        new[name] = dict(at=at, blocks=sum(b != "minecraft:air" for b in blocks.values()))
        local = {(x - at[0], y - at[1], z - at[2]): b for (x, y, z), b in blocks.items()}
        path = dest / f"{name}.csv"
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "w", newline="") as fh:
            w = csv.writer(fh, lineterminator="\n")
            w.writerow(("y", "z", "x", "n", "block"))
            if name in forest:
                stand = [(x - at[0], y - at[1], z - at[2], h, k) for x, y, z, h, k in forest[name]]
                w.writerows((y, z, x, h, "tree:birch" if k else "tree:spruce") for x, y, z, h, k in stand)
                grown = grow(stand)
                w.writerows(runs({p: b for p, b in local.items() if grown.get(p, "minecraft:air") != b}))
            else:
                w.writerows(runs(local))
        was = before.get(name)
        if was is None:
            news[name] = "new" if old else ""
            continue
        oa = old[name]["at"]
        was = {(x - oa[0], y - oa[1], z - oa[2]): b for (x, y, z), b in was.items()}
        n = sum(was.get(p) != local.get(p) for p in was.keys() | local.keys())
        if n:
            news[name] = f"{n} blocks"
        elif oa != at:
            news[name] = "moved whole by " + ",".join(str(b - a) for a, b in zip(oa, at))
    for name in old.keys() - new.keys():
        (dest / f"{name}.csv").unlink(missing_ok=True)
        news[name] = "gone"
    dest.mkdir(parents=True, exist_ok=True)
    (dest / "index.json").write_text(
        f'{{"build": "{stamp(out)}",\n"pieces": {{\n' + ",\n".join(f"{json.dumps(n)}: {json.dumps(v)}" for n, v in new.items()) + "\n}}\n")
    rooms, path = rooms_of(places), dest / "rooms.csv"
    olds = {}
    if path.exists():
        with open(path, newline="") as fh:
            olds = {r[0]: [int(v) for v in r[1:]] for r in list(csv.reader(fh))[1:]}
    with open(path, "w", newline="") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(("room", "x0", "y", "z0", "x1", "z1", "cells"))
        w.writerows([k, *v] for k, v in sorted(rooms.items()))
    room_news = dict(new=sorted(rooms.keys() - olds.keys()) if olds else [], gone=sorted(olds.keys() - rooms.keys()),
                     changed=sorted(k for k in rooms.keys() & olds.keys() if rooms[k] != olds[k]))
    return {k: v for k, v in news.items() if v}, room_news, len(new)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("do", choices=("split", "join", "list"))
    ap.add_argument("args", nargs="+")
    a = ap.parse_args()
    if a.do == "split":
        news, rooms, n = split(*a.args[:2])
        print(f"{n} pieces in {a.args[1]}/world, {len(news)} of them different from before")
        for k, v in sorted(news.items()):
            print(f"  {k:12} {v}")
        for k, v in rooms.items():
            if v:
                print(f"  rooms {k}: {', '.join(v[:12])}{f' and {len(v) - 12} more' if len(v) > 12 else ''}")
    elif a.do == "join":
        world = join(a.args[0], a.args[2:])
        write_blocks(a.args[1], world)
        print(f"{len(world)} blocks -> {a.args[1]}")
    else:
        for n, v in index(a.args[0])["pieces"].items():
            print(f"{n:12} {v['blocks']:7} blocks at {v['at']}")


if __name__ == "__main__":
    sys.exit(main())
