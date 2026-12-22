#!/usr/bin/env python3
"""Stage 4: rebuild every staircase out of stair blocks a player can walk up.

The source gives each flight as exact tread polygons with heights. Real treads
rise 150 mm per 280 mm; a stair block rises 1 m per 1 m. So a flight is not
voxelised, it is *re-planned*: a path is searched from the landing below to
the landing above, through the stairwell the source drew, using only moves
that walker/ proved work with real Minecraft physics and no jumping --

* a step up is a stair block facing the way it is entered;
* turning on the flight is fine, doubling back needs one flat block;
* three clear blocks over every step that has a higher one after it.

Each stair tries these in order and keeps the first that works:

  faithful   inside the drawn treads, at the drawn heights
  adapted    inside the well, heights free: flights move to fit the blocks
  opened     may cut a wall that stands under the drawn treads
  widened    may use up to two blocks of floor around the well
  carved     may also cut through partitions beside the well
  ladder     a ladder in the well (climbable in survival, not walkable)
"""
from __future__ import annotations

import collections
import heapq
from dataclasses import dataclass, field

import networkx as nx
import numpy as np
import shapely as sh

DIRS = ((-1, 0, "north"), (0, 1, "east"), (1, 0, "south"), (0, -1, "west"))
OPTIONS = {
    #            outside  off-height  carve   reach
    "faithful": (None, 1.2, None, 2),
    "adapted": (None, 0.15, None, 3),
    "opened": (None, 0.3, "treads", 3),
    "widened": (1.5, 0.1, None, 4),
    "carved": (2.0, 0.1, 8.0, 5),
}


@dataclass
class Flight:
    id: str
    low: int                       # slab heights, mm
    high: int
    treads: list                   # [(mm, polygon in source metres)]
    storeys: tuple = ()
    cells: dict = field(default_factory=dict)      # (row, col) -> source height, blocks
    open_head: bool = False        # the source cuts the drawing before the top
    top: int | None = None         # block level of a landing no floor plan shows
    option: str | None = None
    path: list = field(default_factory=list)       # feet cells, bottom to top
    steps: dict = field(default_factory=dict)      # (row, col, y) -> facing or None
    note: str = ""


def clean_treads(plan):
    """All treads of all drawings, each physical tread once, at its top."""
    raw = [(h, sh.make_valid(p), s["storey"]) for s in plan["storeys"].values() for h, p, _ in s["treads"]]
    raw += [(h, sh.make_valid(p), "outdoors") for h, p in plan.get("outdoor_treads", [])]
    raw.sort(key=lambda t: -t[0])
    tree = sh.STRtree([t[1] for t in raw])
    keep, gone = [], np.zeros(len(raw), bool)
    for i, (h, p, s) in enumerate(raw):
        if gone[i]:
            continue
        for j in tree.query(p):
            if j > i and h - raw[j][0] <= 60:
                if p.intersection(raw[j][1]).area > 0.6 * min(p.area, raw[j][1].area):
                    gone[j] = True
        keep.append((h, p, s))
    return keep


def flights(plan, touches):
    """Group treads into flights between two slabs.

    `touches(mm, polygon)` says whether a floor at that height meets it.
    """
    treads = clean_treads(plan)
    shapes = [t[1] for t in treads]
    tree = sh.STRtree(shapes)
    g = nx.Graph()
    g.add_nodes_from(range(len(treads)))
    for i, j in zip(*tree.query(shapes, predicate="dwithin", distance=0.4)):
        rise = abs(treads[i][0] - treads[j][0])
        # Two risers up, the tread between may be missing from the drawing.
        if i < j and rise <= 330 and (rise > 200 or shapes[i].distance(shapes[j]) < 0.08):
            g.add_edge(i, j)
    levels = sorted({h for s in plan["storeys"].values() for h in s["levels"]})
    out, loose = [], []
    for group in nx.connected_components(g):
        ts = sorted((treads[i] for i in group), key=lambda t: t[0])
        lo, hi = ts[0][0], ts[-1][0]
        cuts = [h for h in levels if lo + 300 < h < hi - 300 and
                touches(h, sh.union_all([p for y, p, _ in ts if abs(y - h) < 220] or [sh.Point()]))]
        below = min(levels, key=lambda h: abs(h - lo))
        above = min((h for h in levels if h > below), key=lambda h: abs(h - hi), default=below)
        marks = [below if abs(below - lo) < 420 else None] + cuts + [above if abs(above - hi) < 420 else None]
        for a, b in zip(marks, marks[1:]):
            part = [t for t in ts if (a is None or t[0] > a - 30) and (b is None or t[0] < b + 30)]
            if not part or (a is not None and b is not None and b <= a):
                continue
            (loose if a is None or b is None else out).append((a, b, part))
    # One well drawn in two pieces, its middle hidden: join them.
    loose.sort(key=lambda t: t[0] is None)
    left = []
    while loose:
        a, b, part = loose.pop(0)
        if a is not None:
            mine = sh.union_all([p for _, p, _ in part])
            mate = next((o for o in loose if o[0] is None and o[1] is not None and o[1] > a
                         and mine.distance(sh.union_all([p for _, p, _ in o[2]])) < 1.5), None)
            if mate:
                loose.remove(mate)
                out.append((a, mate[1], part + mate[2]))
                continue
        left.append((a, b, part))
    return out, left


def step_free(world, r, c, y, high):
    """Can a body be here with its feet at y (3 clear if it goes on up)?"""
    return all(world.clear(r, c, y + k) for k in range(3 if high else 2))


def plan_path(world, f, y0, y1, starts, ends, option):
    """Cheapest climb from any start to any end under one option's rules."""
    outside, off, carve, _ = OPTIONS[option]
    cells = f.cells

    def price(r, c, y, rising):
        cost = 0.0
        h = cells.get((r, c))
        if h is None:
            if (r, c, y) in ends or (r, c, y) in starts:
                cost += 0.5
            elif outside is None:
                return None
            else:
                cost += outside
        else:
            cost += off * abs(y - h) if h == h else 0.2     # nan: in the well, height unknown
        for k in range(3 if rising else 2):
            kind = world.kind(r, c, y + k)
            if kind == "wall":
                if carve is None or carve == "treads" and h is None:
                    return None
                cost += 1.0 if carve == "treads" else carve
            elif kind == "floor" and h is None:
                cost += 1.0                                  # a hole in someone's floor
            elif kind in ("keep", "landing"):
                return None
        # The block under the feet: free air, a floor, or this flight's own.
        if world.kind(r, c, y - 1) == "keep" and (r, c, y) not in ends:
            return None
        if rising and (world.kind(r, c, y - 1) in ("keep", "landing") or world.held(r, c, y - 1)):
            return None
        if not rising and world.held(r, c, y - 1):
            return None
        return cost

    # Landings on floor that leads somewhere come first; a cupboard costs extra.
    heap = [(world.dead_end(s), i, s + (-1, False), None) for i, s in enumerate(starts)]
    heapq.heapify(heap)
    came, count = {}, len(heap)
    arrive = {q: world.dead_end(q) for q in ends}
    while heap:
        cost, _, state, prev = heapq.heappop(heap)
        if state in came:
            continue
        came[state] = prev
        r, c, y, last, rose = state
        if last == "there":
            state = prev
            path = []
            while state is not None:
                path.append(state)
                state = came[state]
            return path[::-1], cost
        if (r, c, y) in ends and y == y1:
            count += 1
            heapq.heappush(heap, (cost + arrive[r, c, y], count, (r, c, y, "there", False), state))
        for d, (dr, dc, _) in enumerate(DIRS):
            if last >= 0 and (d + 2) % 4 == last:
                continue
            q = r + dr, c + dc
            for up in (0, 1):
                if y + up > y1:
                    continue
                if up:
                    if not step_ok(world, r, c, y, carve):
                        continue
                here = price(*q, y + up, up)
                if here is None:
                    continue
                bend = 0.25 if last >= 0 and d != last else 0.0
                nxt = q + (y + up, d, bool(up))
                if nxt not in came:
                    count += 1
                    heapq.heappush(heap, (cost + 1 + here + bend, count, nxt, state))
    return None


def step_ok(world, r, c, y, carve):
    """Head room where a step up starts."""
    kind = world.kind(r, c, y + 2)
    return kind not in ("keep", "landing") and (kind != "wall" or carve is not None)


def walled_in(world, q, built, enough=25):
    """Do a stair's own steps shut its landing in?"""
    def spread(barred):
        seen, queue = {q[:2]}, [q[:2]]
        while queue and len(seen) < enough:
            r, c = queue.pop(0)
            for dr, dc, _ in DIRS:
                n = r + dr, c + dc
                if n not in seen and n not in barred and world.kind(*n, q[2] - 1) in ("floor", "landing", "keep") \
                        and all(world.kind(*n, q[2] + k) in ("air", "door") or world.door(*n, q[2] + k) for k in (0, 1)):
                    seen.add(n)
                    queue.append(n)
        return len(seen)
    return spread(built) < enough <= spread(())


def self_clear(path):
    """A path may pass over itself only with a storey between."""
    seen = collections.defaultdict(list)
    for r, c, y, *_ in path:
        if any(abs(y - o) < 4 for o in seen[r, c]):
            return False
        seen[r, c].append(y)
    return True


def solve(world, f, y0, y1, near):
    """Fill in a flight's path and blocks. `near(cells, y, reach)` -> floor cells."""
    known = [h for h in f.cells.values() if h == h]
    foot = [q for q, h in f.cells.items() if h <= min(known) + 0.75]
    head = [q for q, h in f.cells.items() if h >= max(known) - 0.75]
    if f.open_head:
        head = list(f.cells)
    for option, (*_, reach) in OPTIONS.items():
        for r in range(1, reach + 1):
            starts, ends = near(foot, y0, r), near(head, y1, r)
            if not starts or not ends:
                continue
            starts, ends = list(starts), set(ends)
            for _ in range(12):
                found = plan_path(world, f, y0, y1, starts, ends, option)
                if not found:
                    break
                built = {s[:2] for s in found[0]}
                shut_in = [walled_in(world, q[:3], built) for q in (found[0][0], found[0][-1])]
                if shut_in[0]:
                    starts.remove(found[0][0][:3])
                if shut_in[1]:
                    ends.discard(found[0][-1][:3])
                if not any(shut_in):
                    break
                found = None
            if found and self_clear(found[0]):
                f.option = option
                f.path = [s[:3] for s in found[0]]
                f.steps = {s[:3]: (DIRS[s[3]][2] if s[4] else None) for s in found[0]}
                return True
    return ladder(world, f, y0, y1, near, foot)


def ladder(world, f, y0, y1, near, foot):
    """Last resort: one column of ladder against a wall of the well."""
    for r, c in sorted(f.cells, key=lambda q: min(abs(q[0] - a) + abs(q[1] - b) for a, b in foot)):
        if any(world.kind(r, c, y) in ("keep", "landing") or world.held(r, c, y) for y in range(y0, y1 + 2)):
            continue
        ins = [q for q in near([(r, c)], y0, 1) if abs(q[0] - r) + abs(q[1] - c) == 1]
        outs = [q for q in near([(r, c)], y1, 1) if abs(q[0] - r) + abs(q[1] - c) == 1]
        for dr, dc, name in DIRS:
            back = [(r - dr, c - dc, y) for y in range(y0, y1)]
            if all(world.kind(*q) in ("wall", "floor", "landing") for q in back) and ins and outs:
                f.option = "ladder"
                f.path = [ins[0]] + [(r, c, y) for y in range(y0, y1 + 1)] + [outs[0]]
                f.steps = {(r, c, y): "ladder:" + name for y in range(y0, y1)}
                return True
    return False


def widen(world, f, most=12):
    """Repeat each step sideways as far as the drawn tread carries on."""
    states = list(f.steps.items())
    taken = {(r, c) for (r, c, _), _ in states}
    for i, ((r, c, y), face) in enumerate(states[1:-1], 1):
        if face is None:
            (r0, c0, _), (r1, c1, _) = states[i - 1][0], states[i][0]
            dr, dc = r1 - r0, c1 - c0
        else:
            dr, dc = next((a, b) for a, b, n in DIRS if n == face)
        h = f.cells.get((r, c))
        if h is None:
            continue
        for sign in (1, -1):
            for k in range(1, most):
                q = r + sign * k * dc, c + sign * k * dr
                o = f.cells.get(q)
                if o is None or q in taken or not abs(o - h) <= 0.45:
                    break
                if not all(world.kind(*q, y + j) in ("air", "floor") for j in range(3)) \
                        or world.kind(*q, y - 1) in ("keep", "landing") or world.held(*q, y - 1):
                    break
                f.steps[q + (y,)] = face
                taken.add(q)
