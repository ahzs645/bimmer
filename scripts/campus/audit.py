#!/usr/bin/env python3
"""Can you get everywhere on foot, without jumping?

    audit.py out/campus [-v] [--lifts]

Reads only blocks.csv and what the build claims (stairs.json, places.json),
and floods the world with the moves walker/ proved against real Minecraft
physics: level steps, stair blocks entered the way they face with three clear
blocks above the foot, half-block steps, ladders. Doors open. No jumps, no
drops, and unless --lifts is given no lift ladders either. Then asks of the source's own walking network: is every room, stair
and corridor junction in the same connected piece as here?
"""
from __future__ import annotations

import collections
import json
import re
import sys
from pathlib import Path

import numpy as np
from scipy import ndimage
from scipy.sparse import coo_matrix
from scipy.sparse.csgraph import breadth_first_order, connected_components, dijkstra

DIRS = {"north": (0, -1), "south": (0, 1), "east": (1, 0), "west": (-1, 0)}
AIR, SOLID, SLAB, DOOR, LADDER, STAIR, RAIL = 0, 1, 2, 3, 4, 5, 6
PLATE = 10                                                   # and the side of its cell that an open trapdoor shuts


# Blocks a player walks through (or over: a carpet is a sixteenth high).
OPEN = re.compile(r":(air|cave_air|light|snow|cobweb|vine|fern|grass|short_grass|tall_grass|dandelion|poppy|allium|"
                  r"cornflower|.*((?<!sea_)lantern|torch|carpet|sign|banner|button|lever|pressure_plate|rail|tulip|orchid|daisy|"
                  r"bluet|sapling|_mushroom|tripwire|redstone_wire))$")


def kind_of(name):
    """What a block state does to a walker, and which way a stair faces."""
    body = name.split("[")[0]
    kind = (DOOR if body.endswith("_door") else LADDER if body.endswith("ladder") else
            STAIR if body.endswith("_stairs") else SLAB if "type=bottom" in name else
            RAIL if body.endswith(("_bars", "_fence", "_wall", "_pane", "fence_gate")) else
            AIR if OPEN.search(body) or body.endswith("iron_trapdoor") and "open=true" in name else SOLID)
    if kind == AIR and "trapdoor" in body:                   # it shuts the side it stands on, the one behind it
        return kind, PLATE + (list(DIRS).index(name.split("facing=")[1].split(",")[0].rstrip("]")) ^ 1)
    return kind, 1 + list(DIRS).index(name.split("facing=")[1].split(",")[0].rstrip("]")) if kind == STAIR else 0


def load(path):
    names, ids, rows = [], {}, []
    with open(path) as fh:
        next(fh)
        for line in fh:
            x, y, z, block = line.rstrip("\n").split(",", 3)
            k = ids.get(block)
            if k is None:
                k = ids[block] = len(names)
                names.append(block.strip('"'))
            rows.append((int(x), int(y), int(z), k))
    a = np.array(rows)
    shape = tuple(a[:, :3].max(0) + (3, 6, 3))
    kind = np.zeros(len(names), np.uint8)
    face = np.zeros(len(names), np.uint8)
    for i, n in enumerate(names):
        kind[i], face[i] = kind_of(n)
    K, F = np.zeros(shape, np.uint8), np.zeros(shape, np.uint8)
    at = tuple(a[:, :3].T)
    K[at], F[at] = kind[a[:, 3]], face[a[:, 3]]
    names = np.array(names)
    grass = np.zeros(shape, bool)
    grass[at] = np.char.find(names, "grass_block")[a[:, 3]] >= 0
    return K, F, grass


def flood(K, F, graph=False):
    """Label every place a player can stand with its walk-connected piece.

    With `graph`, also the links themselves, to trace routes along."""
    free = np.isin(K, (AIR, DOOR, LADDER))
    air = K == AIR
    up = lambda a, k: np.pad(a, ((0, 0), (0, k), (0, 0)))[:, k:]          # noqa: E731
    under = np.pad(np.isin(K, (SOLID, STAIR)), ((0, 0), (1, 0), (0, 0)))[:, :-1]
    foot = np.pad(F, ((0, 0), (1, 0), (0, 0)))[:, :-1]                    # facing of the stair stood on
    full = free & up(free, 1) & (under | (K == LADDER) |
                                 np.pad(K == LADDER, ((0, 0), (1, 0), (0, 0)))[:, :-1])
    half = (K == SLAB) & up(air, 1) & up(air, 2)
    stand = full | half
    # Number only the places to stand: the grounds are mostly air.
    ids = np.full(stand.shape, -1, np.int32)
    ids[stand] = np.arange(stand.sum(), dtype=np.int32)
    A, B = [], []

    def pair(d, rise):
        """Views of every cell and its neighbour in direction d, `rise` higher."""
        lo, hi = [], []
        for n, k in zip(stand.shape, (d[0], rise, d[1])):
            lo.append(slice(max(0, -k), n - max(0, k)))
            hi.append(slice(max(0, k), n + min(0, k)))
        return tuple(lo), tuple(hi)

    def link(a, b, ok):
        A.append(a[ok])
        B.append(b[ok])
    tall = up(free, 2)
    plate = (F >= PLATE) & (K == AIR)
    for i, d in enumerate(DIRS.values()):
        shut, back = (plate & (F == PLATE + k) for k in (i, i ^ 1))
        shut, back = shut | up(shut, 1), back | up(back, 1)
        p, q = pair(d, 0)
        clear = ~(shut[p] | back[q])
        link(ids[p], ids[q], full[p] & full[q] & clear)
        link(ids[p], ids[q], half[p] & half[q] & clear)
        link(ids[p], ids[q], full[p] & half[q] & tall[p] & clear)
        p, q = pair(d, 1)
        clear = ~(shut[p] | back[q])
        link(ids[p], ids[q], full[p] & full[q] & tall[p] & (foot[q] == i + 1) & clear)
        link(ids[p], ids[q], half[p] & full[q] & clear)
    p, q = pair((0, 0), 1)
    link(ids[p], ids[q], full[p] & full[q] & (K[p] == LADDER))
    a, b = np.concatenate(A), np.concatenate(B)
    n = int(stand.sum())
    links = coo_matrix((np.ones(len(a), bool), (a, b)), (n, n))
    _, part = connected_components(links, directed=False)
    label = np.full(stand.shape, -1, np.int32)
    label[stand] = part
    return (label, links.tocsr(), ids) if graph else label


def traps(K, label, small=25, deep=8, least=1, main=None):
    """Holes: places one can fall into from the main piece, `least` blocks or more,
    and never walk out of again. (x, y, z, how deep) of each, in pieces of at most `small` cells."""
    size = np.bincount(label[label >= 0])
    main = size.argmax() if main is None else main
    pit = np.argwhere((label >= 0) & (label != main) & (size[np.maximum(label, 0)] <= small))
    out = []
    for x, y, z in pit.tolist():
        if not (0 < x < label.shape[0] - 1 and 0 < z < label.shape[2] - 1):
            continue
        for k in range(1, min(deep, label.shape[1] - y - 2)):
            if K[x, y + k, z] != AIR or K[x, y + k + 1, z] != AIR:
                break
            if k >= least and main in (label[x + 1, y + k, z], label[x - 1, y + k, z],
                                       label[x, y + k, z + 1], label[x, y + k, z - 1]):
                out.append((x, y, z, k))
                break
    return out


def tours(ids, links, start, goals):
    """One continuous walk from the start to each goal, for walk_stairs.mjs --tour."""
    where = np.argwhere(ids >= 0)
    _, back = breadth_first_order(links, int(ids[tuple(start)]), directed=False)
    out = []
    for name, p in goals:
        i, way = int(ids[tuple(p)]), []
        while i >= 0:
            way.append(where[i].tolist())
            i = int(back[i])
        if len(way) > 1:
            out.append(dict(id=name, path=way[::-1]))
    return out


def ways_in(places, K, label, main, number, both, ground, more=14):
    """The main ways in, each walked from inside to the first place out of doors. A door that is reached from
    inside only, with a wall before it, is found here: the way out is then the long one, round by another door."""
    ways, astray = [], []
    if not places.get("entrances"):
        return ways, astray
    x, y, z = np.nonzero(number >= 0)
    at = np.empty((len(x), 3), int)
    at[number[x, y, z]] = np.stack([x, y, z], 1)
    height = K.shape[1] - 1 - (K[:, ::-1] != AIR).argmax(1)               # the highest block of each column
    free = height[at[:, 0], at[:, 2]] < at[:, 1]
    if ground.exists():
        feet = np.load(ground)["feet"]
        ok = (at[:, 2] < feet.shape[0]) & (at[:, 0] < feet.shape[1])
        free[ok] |= feet[at[ok, 2], at[ok, 0]] == at[ok, 1]
    good = label[tuple(at.T)] == main
    for e in places["entrances"]:
        far = np.where(good, np.hypot(at[:, 0] - e["at"][0], at[:, 2] - e["at"][2]) + 2 * np.abs(at[:, 1] - e["at"][1]), np.inf)
        i = int(far.argmin())
        limit = np.hypot(e["at"][0] - e["out"][0], e["at"][2] - e["out"][2]) + more
        dist, back = dijkstra(both, directed=False, indices=i, unweighted=True, limit=limit, return_predecessors=True)
        j = int(np.where(free & good, dist, np.inf).argmin())
        if far[i] > 5 or not (free[j] and np.isfinite(dist[j])):
            astray.append((e["name"], e["at"]))
            continue
        way = []
        while j >= 0:
            way.append(at[j].tolist())
            j = int(back[j])
        ways.append(dict(id=f"entrance {e['name']}", path=way))
    return ways, astray


def find(label, main, p, reach=1):
    """The piece a named place belongs to: the main one if it is right there."""
    x, y, z = p
    got = set()
    for dy in (0, 1, -1):
        for i in range(x - reach, x + reach + 1):
            for j in range(z - reach, z + reach + 1):
                if 0 <= i < label.shape[0] and 0 <= j < label.shape[2] and 0 <= y + dy < label.shape[1]:
                    got.add(int(label[i, y + dy, j]))
    got.discard(-1)
    return main if main in got else max(got, default=-1)


def detours(places, number, links, slack=14):
    """Steps of the source's own walking network that take a walk round the building here: a
    bridge or a doorway that leads nowhere. Everything is still reached, so nothing else sees it."""
    def spot(p):
        if p is None:
            return -1, None
        x, y, z = p
        near = [(abs(i) + abs(j) + 2 * abs(k), int(number[x + i, y + k, z + j]), (x + i, y + k, z + j)) for i in (0, -1, 1) for j in (0, -1, 1) for k in (0, 1, -1)
                if 0 <= x + i < number.shape[0] and 0 <= z + j < number.shape[2] and 0 <= y + k < number.shape[1] and number[x + i, y + k, z + j] >= 0]
        return min(near, default=(0, -1, None))[1:]
    at, where = zip(*[spot(p) for p in places["nodes"]])
    both = links + links.T
    legs = collections.defaultdict(list)
    for a, b, kind, mm in places["edges"]:
        if kind == 0 and at[a] >= 0 and at[b] >= 0 and at[a] != at[b] and abs(where[a][1] - where[b][1]) < 2:
            straight = max(mm / 1000, abs(where[a][0] - where[b][0]) + abs(where[a][2] - where[b][2]))
            legs[at[a]].append((a, b, 1.5 * straight + slack))
    out = []
    for i, ends in legs.items():
        far = dijkstra(both, unweighted=True, indices=i, limit=max(e[2] for e in ends))
        out += [(where[a], where[b], round(most)) for a, b, most in ends if far[at[b]] > most]
    return sorted(out, key=lambda t: (t[0][1], t[0])), sum(map(len, legs.values()))


def drafty(K, places):
    """Rooms the open air gets into with every door shut: there is a hole in the outside somewhere."""
    lab, _ = ndimage.label(np.isin(K, (AIR, RAIL)))      # half blocks and ladders fill their hole
    sky = lab == lab[0, -1, 0]
    out = []
    for r in places.get("inside", []) + places.get("spaces", []):
        if r.get("use") != "deck":
            open_ = [q for q in r["cells"] if sky[q[0], q[1] + 1, q[2]] and K[q[0], q[1] - 1, q[2]] != AIR]
            if open_:
                out.append((r["number"], r["storey"], open_[len(open_) // 2], len(open_), len(r["cells"])))
    return out


def earth(K, grass, places):
    """Ground to be seen in a room or a hallway with every door shut: it belongs outside."""
    lab, _ = ndimage.label(np.isin(K, (AIR, RAIL)))
    sky, indoors = int(lab[0, -1, 0]), np.zeros(lab.max() + 1, bool)
    for r in places.get("inside", []) + places.get("spaces", []):
        q = np.array(r["cells"], int).reshape(-1, 3)
        indoors[np.unique(lab[q[:, 0], q[:, 1] + 1, q[:, 2]])] = True
    indoors[[0, sky]] = False
    over = np.zeros_like(lab)
    over[:, :-1] = lab[:, 1:]
    return [tuple(int(v) for v in q) for q in np.argwhere(grass & indoors[over])]


def ajar(K, places):
    """Rooms that cannot be shut: places where one walks out of a room through no door. Those of one or
    two blocks are doorways without a door; wider ones are open fronts."""
    air = (K == AIR) | (K == SLAB)
    walk = air[:, 1:-1] & (K[:, 2:] == AIR) & np.isin(K[:, :-2], (SOLID, SLAB))
    rooms = [r for r in places.get("inside", []) + places.get("spaces", []) if r["cells"]]
    whose = np.zeros(walk.shape, np.int32)
    for i, r in enumerate(rooms, 1):
        for x, y, z in r["cells"]:
            whose[x, y - 1, z] = i
    plus = ndimage.generate_binary_structure(2, 1)
    narrow, wide, shut = [], [], 0
    for i, r in enumerate(rooms, 1):
        y = r["cells"][0][1]
        if r.get("use") in ("walkway", "deck") or "-S" in r["number"] or len(r["cells"]) < 2:
            continue
        a = np.array([c for c in r["cells"] if c[1] == y])[:, [0, 2]]
        lo, hi = np.maximum(a.min(0) - 12, 0), a.max(0) + 13
        box = slice(lo[0], hi[0]), y - 1, slice(lo[1], hi[1])
        here = (whose[box] == i) & walk[box]
        lab, n = ndimage.label(walk[box] & ~here)
        size = np.bincount(lab.ravel(), minlength=n + 1)
        other = np.bincount(lab.ravel(), (whose[box] > 0).ravel(), minlength=n + 1)
        big = (size > 12) | (other > 1)                      # smaller: a corner of the room itself
        big[0] = False
        for k in np.unique(lab[[0, -1]]).tolist() + np.unique(lab[:, [0, -1]]).tolist():
            big[k] = k > 0
        here |= walk[box] & ~big[lab]
        parts, m = ndimage.label(here & ndimage.binary_dilation(big[lab], plus), np.ones((3, 3)))
        shut += m == 0
        for k in range(1, m + 1):
            q = np.argwhere(parts == k)
            (narrow if len(q) < 3 else wide).append((r["number"], r["storey"], (int(q[0][0] + lo[0]), y, int(q[0][1] + lo[1])), len(q)))
    return shut, narrow, wide


def shells(places, label, main, number, links):
    """The buildings whose insides are made up (insides.py): what cannot be walked of them. Each leaf of each door is
    gone through, level, from one side to the other, and every cell of every room is reached.
    Returns that, and a walk through each door for the physics engine."""
    bad, walks = [], []
    joined = lambda p, q: number[p] >= 0 and number[q] >= 0 and (links[number[p], number[q]] or links[number[q], number[p]])      # noqa: E731
    for s in places.get("shells", []):
        for i, door in enumerate(s["doors"], 1):
            for x, y, z in door:
                ways = [((x - a, y, z - b), (x, y, z), (x + a, y, z + b)) for a, b in ((1, 0), (0, 1))]
                way = next((w for w in ways if label[w[1]] == main and joined(w[0], w[1]) and joined(w[1], w[2])), None)
                if way:
                    walks.append(dict(id=f"door {s['number']} {i} at {x},{y},{z}", path=[list(p) for p in way]))
                else:
                    bad.append((s["id"], "door", [x, y, z]))
        for r in s["rooms"]:
            lost = [c for c in r["cells"] if label[tuple(c)] != main]
            if lost or not r["cells"]:
                bad.append((s["id"], f"room {r['number']}", *lost[:1]))
        if not s["doors"] or not s["rooms"]:
            bad.append((s["id"], "no way in" if not s["doors"] else "no room"))
    return bad, walks


def main():
    out = Path(sys.argv[1])
    K, F, grass = load(out / "blocks.csv")
    lifts = "--lifts" in sys.argv
    shafts = K == LADDER
    if not lifts:                       # stairs alone must do: ladders count as empty air
        K[shafts] = AIR
    label, links, number = flood(K, F, graph=True)
    places = json.loads((out / "places.json").read_text())
    for s in places.get("shells", []):                       # asked for the same as all other rooms and doors, and more: shells()
        places["inside"] = places["inside"] + s["rooms"]
        places["doors"] = places["doors"] + s["doors"]
    stairs = json.loads((out / "stairs.json").read_text())
    count = collections.Counter(int(label[tuple(p)]) for p in places["nodes"] if p and label[tuple(p)] >= 0)
    main_piece = count.most_common(1)[0][0]
    nodes = [find(label, main_piece, p) if p else None for p in places["nodes"]]
    result = dict(main_piece_cells=int((label == main_piece).sum()))

    bad = [s["id"] for s in stairs["stairs"] for end in (s["path"][0], s["path"][-1])
           if s["option"] != "lift" and label[tuple(end)] != main_piece]
    n = [s for s in stairs["stairs"] if s["option"] != "lift"]
    ids = {s["id"]: [int(number[tuple(p)]) for p in s["path"]] for s in n}
    broken = [k for k, way in ids.items() if not all(a >= 0 and b >= 0 and (links[a, b] or links[b, a]) for a, b in zip(way, way[1:]))]
    # A flight that carries on from the one under it starts where that one ends, not round the building.
    apart, by = [], {s["id"]: s for s in n}
    for s in n:
        for k in s.get("follows", []):
            if k in by:
                a, b = tuple(by[k]["path"][-1]), tuple(s["path"][0])
                near = abs(a[0] - b[0]) + abs(a[2] - b[2]) + 14
                if number[a] < 0 or number[b] < 0 or dijkstra(
                        links, directed=False, unweighted=True, indices=int(number[a]), limit=near)[int(number[b])] > near:
                    apart.append(f"{k} -> {s['id']}")
    result["stairs"] = dict(apart=apart, total=len(n) + len(stairs["unsolved"]), unsolved=[s["id"] for s in stairs["unsolved"]],
                            cut_off=sorted(set(bad)), broken=broken)
    rooms, lost = collections.Counter(), []
    for r in places["rooms"]:
        if not r["entries"]:
            continue
        ok = any(nodes[e] == main_piece for e in r["entries"])
        rooms[ok] += 1
        if not ok:
            lost.append((r["number"], r["storey"], places["nodes"][r["entries"][0]]))
    result["rooms"] = dict(reached=rooms[True], lost=lost)
    # Inside each drawn room, not just at its door.
    # A lift's own shaft is entered by the lift, which is not counted as a way here.
    shut, open_, gone = [], 0, []
    for r in places.get("inside", []) + places.get("spaces", []):
        here = [label[x, y + d, z] for x, y, z in r["cells"] for d in (0, 1)]
        here = [v for v in here if v >= 0]
        if not here:
            gone.append((r["number"], r["storey"], len(r["cells"])))
        elif here.count(main_piece) > 0.5 * len(here) or any(shafts[max(0, x - 1):x + 2, y, max(0, z - 1):z + 2].any() for x, y, z in r["cells"]):
            open_ += 1
        else:
            shut.append((r["number"], r["storey"], r["cells"][len(r["cells"]) // 2]))
    result["inside"] = dict(open=open_, shut=shut, no_floor=gone)
    # A corner of a room that nobody can get to, of three cells or more.
    size, shut_in = np.bincount(label[label >= 0]), {}
    for r in places.get("inside", []) + places.get("spaces", []):
        for x, y, z in r["cells"]:
            v = int(label[x, y, z])
            if v >= 0 and v != main_piece and size[v] > 2 and not shafts[max(0, x - 1):x + 2, y, max(0, z - 1):z + 2].any():
                shut_in.setdefault(v, (r["number"], r["storey"], [x, y, z], int(size[v])))
    result["corners"] = list(shut_in.values())
    known = [i for i, v in enumerate(nodes) if v is not None]
    result["junctions"] = dict(reached=sum(nodes[i] == main_piece for i in known), total=len(known))
    doors = [any(label[x + a, y, z + b] == main_piece for x, y, z in d for a, b in ((0, 1), (1, 0), (0, -1), (-1, 0)))
             for d in places["doors"]]
    # A door is no use with a wall behind it: some leaf must be open in front and behind.
    def blocked(x, y, z):
        return K[x, y, z] in (SOLID, RAIL) or K[x, y + 1, z] in (SOLID, RAIL, STAIR) or \
            (K[x, y - 2:y + 1, z] == AIR).all() and not (not lifts and shafts[x, y - 1:y + 1, z].any())
    blind = [d[0] for d in places["doors"]
             if not any(not blocked(x + a, y, z + b) and not blocked(x - a, y, z - b) for x, y, z in d for a, b in ((0, 1), (1, 0)))]
    result["doors"] = dict(reached=sum(doors), total=len(doors), blind=blind)
    # Nowhere to fall in and be stuck: two blocks deep, out of a jump's reach.
    result["traps"] = [p[:3] for p in traps(K, label, least=2) if lifts or not shafts[p[:3]]]
    around, legs = detours(places, number, links)
    result["detours"] = dict(total=legs, around=around)
    result["drafts"] = drafty(K, places)
    result["earth"] = earth(K, grass, places)
    closed, gaps, fronts = ajar(K, places)
    result["ajar"] = dict(closed=closed, gaps=gaps, open=fronts)
    # The paths outside: every cell of each on the same piece as the buildings.
    paths = places.get("paths", [])
    torn = [(p["id"], p["name"], int(sum(label[tuple(c)] != main_piece for c in p["cells"])), len(p["cells"])) for p in paths
            if any(label[tuple(c)] != main_piece for c in p["cells"])]
    result["paths"] = dict(total=len(paths), torn=torn)
    # Down each ramp from cell to cell, by half blocks and no stair block. One cell alone: the build found no way down it.
    ramps, both = places.get("ramps", []), links + links.T
    broken_ramps = [(r["name"], r["storey"], r["cells"][0]) for r in ramps
                    if len(r["cells"]) < 2 or any(number[tuple(p)] < 0 or number[tuple(q)] < 0 or not both[number[tuple(p)], number[tuple(q)]] for p, q in zip(r["cells"], r["cells"][1:]))
                    or any(K[tuple(p)] not in (AIR, SLAB, DOOR) for p in r["cells"])]
    result["ramps"] = dict(total=len(ramps), broken=broken_ramps)
    ways, astray = ways_in(places, K, label, main_piece, number, both, out / "ground.npz")
    result["entrances"] = dict(total=len(places.get("entrances", [])), astray=astray)
    lost_shells, through = shells(places, label, main_piece, number, links)
    result["shells"] = dict(total=len(places.get("shells", [])), doors=len(through), rooms=sum(len(s["rooms"]) for s in places.get("shells", [])), lost=lost_shells)
    # Real walks for the physics engine: from the grass to every stair and to
    # rooms spread over every storey.
    outside = np.argwhere(np.pad(grass, ((0, 0), (1, 0), (0, 0)))[:, :-1] & (label == main_piece))
    result["grass_cells_joined"] = len(outside)
    if len(outside):
        middle = np.mean([s["path"][0] for s in n], 0) if n else outside.mean(0)
        start = tuple(outside[np.abs(outside - middle).sum(1).argmin()])
        goals = [(f"{s['id']} {end}", tuple(s["path"][i])) for s in n for i, end in ((0, "foot"), (-1, "head"))]
        inside = [(r, [q for q in r["cells"] if label[tuple(q)] == main_piece]) for r in places.get("inside", [])]
        inside = [(r, q) for r, q in inside if q]
        goals += [(f"room {r['number']} {r['storey']}", tuple(q[len(q) // 2])) for r, q in inside[::8]]
        goals = [(k, p) for k, p in goals if label[p] == main_piece]
        walks = tours(number, links, start, goals)
        for p in paths:                 # each path on its own, end to end and wherever it is widest apart
            c = [q for q in p["cells"] if label[tuple(q)] == main_piece]
            if len(c) > 1:
                walks += tours(number, links, c[0], [(f"path {p['id']} {p['name']}", c[-1]),
                                                     (f"path {p['id']} {p['name']}, middle", c[len(c) // 2])])
        walks += [w for w in ways if len(w["path"]) > 1]
        walks += [dict(id=f"ramp {r['name']}", path=r["cells"]) for r in ramps if len(r["cells"]) > 1]
        walks += tours(number, links, start, [(f"building {s['number']} {s['id']}, storey {r['storey']}", tuple(r["cells"][len(r["cells"]) // 2]))
                                              for s in places.get("shells", []) for r in {r["storey"]: r for r in s["rooms"]}.values()
                                              if label[tuple(r["cells"][len(r["cells"]) // 2])] == main_piece]) + through
        (out / "tours.json").write_text(json.dumps(dict(tours=walks)))
    (out / "audit.json").write_text(json.dumps(result, indent=1))
    print(f"stairs    {result['stairs']['total']}: unsolved {result['stairs']['unsolved']}, "
          f"broken {broken}, cut off from the rest {result['stairs']['cut_off']}, not joined to the next flight {apart}")
    print(f"rooms     {rooms[True]} of {sum(rooms.values())} reached without a jump")
    print(f"inside    {open_} rooms entered, {len(shut)} less than half open, {len(gone)} with no floor of their own")
    print(f"corners   {len(result['corners'])} parts of rooms that nobody can get to")
    print(f"junctions {result['junctions']['reached']} of {result['junctions']['total']}")
    print(f"grass     {result['grass_cells_joined']} cells joined to the building")
    print(f"doors     {sum(doors)} of {len(doors)}, {len(blind)} open onto a wall or a drop")
    print(f"traps     {len(result['traps'])} holes one can fall into and not climb out of")
    print(f"detours   {len(around)} of {legs} legs of the source's walking network lead round the building instead")
    print(f"outside   {len(result['drafts'])} rooms the open air gets into with the doors shut")
    print(f"earth     {len(result['earth'])} blocks of ground to be seen inside a building")
    print(f"closed    {closed} rooms have walls and doors all round, {len({r[:2] for r in gaps})} have a doorway without a door, "
          f"{len({r[:2] for r in fronts})} are open to the hall")
    if ramps:
        print(f"ramps     {len(ramps) - len(broken_ramps)} of {len(ramps)} walked from end to end {broken_ramps or ''}")
    if places.get("entrances"):
        print(f"entrances {len(ways)} of {len(ways) + len(astray)} main ways in lead straight out of doors {astray or ''}")
    if places.get("shells"):
        n = result["shells"]
        print(f"shells    {n['total']} buildings nobody drew inside: {n['doors']} door leaves gone through, {n['rooms']} rooms, "
              f"{len(lost_shells)} places that cannot be reached {lost_shells[:5] or ''}")
    if paths:
        print(f"paths     {len(paths) - len(torn)} of {len(paths)} joined to the buildings without a jump")
    if "-v" in sys.argv:
        for r in gaps:
            print("  doorway without a door", *r)
        for r in fronts:
            print("  open", *r)
        for r in torn:
            print("  torn", *r)
        for r in lost:
            print("  lost", *r)
        for r in shut:
            print("  shut", *r)
        for r in result["corners"]:
            print("  shut corner", *r)
        for p in blind:
            print("  blind door", *p)
        for p in result["traps"]:
            print("  trap", *p)
        for i in known:
            if nodes[i] != main_piece:
                print("  junction", *places["nodes"][i])
        for r in gone:
            print("  no floor", *r)
        for a, b, _ in around:
            print("  detour", a, b)
        for r in result["drafts"]:
            print("  open to the air", *r)
        for r in result["earth"]:
            print("  earth", *r)
    return bool(result["stairs"]["unsolved"] or result["stairs"]["cut_off"] or apart or broken or lost or torn or blind or result["traps"]
                or result["drafts"] or result["earth"] or broken_ramps or astray or lost_shells or not len(outside))


if __name__ == "__main__":
    sys.exit(main())
