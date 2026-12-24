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

A stair one block wide that turns on a step can be climbed by a program and
hardly by a person. So each stair is first tried two blocks wide: straight
flights, turns only on a flat landing as wide as the stair, a landing two deep
to double back on. The first of these that works is kept:

  wide          inside the well, near the drawn heights
  wide, moved   heights free, and up to a block of floor beside the well
  wide, cut in  may also cut partitions beside the well

Where none fits, one block wide:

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

from correct import sunk

DIRS = ((-1, 0, "north"), (0, 1, "east"), (1, 0, "south"), (0, -1, "west"))
OPTIONS = {
    #            outside  off-height  carve   reach
    "faithful": (None, 1.2, None, 2),
    "adapted": (None, 0.15, None, 3),
    "opened": (None, 0.3, "treads", 3),
    "widened": (1.5, 0.1, None, 4),
    "carved": (2.0, 0.1, 8.0, 5),
}
WIDE = {            # two blocks wide. The same columns.
    "wide": (None, 0.6, "treads", 2),
    "wide, moved": (1.2, 0.1, None, 4),
    "wide, cut in": (2.0, 0.1, 5.0, 5),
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
    second: list = field(default_factory=list)     # the other lane of a wide stair
    middle: list = field(default_factory=list)     # up its middle, in half blocks: (row, col, y)
    width: int = 1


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
    levels = sorted({h for s in plan["storeys"].values() for h in s["levels"]} - sunk(plan))     # no stair ends in a sunken room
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
            elif outside is None or world.yard is not None and world.yard[r, c]:
                return None
            else:
                cost += outside
        else:
            cost += off * abs(y - h) if h == h else 0.2     # nan: in the well, height unknown
        for k in range(3 if rising else 2):
            kind = world.kind(r, c, y + k)
            if kind == "wall":
                if carve is None or carve == "treads" and h is None or (r, c, y + k) in world.outer:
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
        return cost + (6.0 * hangs(world, (r, c), y, rising) if world.clean else 0.0)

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
                bend = 0.0 if last < 0 or d == last else 0.25 if not rose and not up else 4.0    # turn on the flat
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
    # Only steps at this height are in the way: one that passes overhead is not.
    return spread({b[:2] for b in built if b[2] != q[2] and -3 <= b[2] - q[2] <= 2}) < enough <= spread(())


def self_clear(path):
    """A path may pass over itself only with a storey between."""
    seen = collections.defaultdict(list)
    for r, c, y, *_ in path:
        if any(abs(y - o) < 4 for o in seen[r, c]):
            return False
        seen[r, c].append(y)
    return True


def hangs(world, q, y, up):
    """Would this cell of a stair leave a side open, where the flight beside it is too close for a rail?"""
    n = 0
    for dr, dc, _ in DIRS:
        o = q[0] + dr, q[1] + dc
        if not up and world.held(*o, y) and world.kind(*o, y) == "air" == world.kind(*o, y - 1) \
                and any(world.kind(*o, y - k) not in ("air", "keep") for k in (2, 3)):
            n += 1                         # a landing over a flight that is there
        n += any((*o, y + k) in world.flats for k in (1, 2))       # a flight under a landing that is there
    return n


def plan_wide(world, f, y0, y1, starts, ends, rule):
    """Cheapest climb for two people abreast: straight flights two blocks wide,
    that turn only on a flat landing two blocks deep.

    A state is one row of the stair, seen in the way it is climbed: its left
    cell, its height, the way ahead, and how many flat rows lie behind it.
    Returns the rows as (left, right, y, way, stepped up?, turn)."""
    outside, off, carve, _ = WIDE[rule]
    starts, cells, memo = set(starts), f.cells, {}
    where = np.array(list(cells))
    r0, c0, r1, c1 = *(where.min(0) - 4), *(where.max(0) + 4)      # never far from its well

    def price(q, y, up):
        """One cell of a row, or None. As in plan_path, but never over a stair that is there."""
        key = q, y, up
        if key in memo:
            return memo[key]
        memo[key] = None
        h, cost = cells.get(q), 0.0
        if not (r0 <= q[0] <= r1 and c0 <= q[1] <= c1):
            return None
        if h is None:
            if (*q, y) in ends or (*q, y) in starts:
                cost += 0.3
            elif outside is None or world.yard is not None and world.yard[q]:
                return None
            else:
                cost += outside + (3.0 if (*q, y0) in world.hall or (*q, y1) in world.hall else 0.0)
        else:
            cost += off * abs(y - h) if h == h else 0.1
        if y0 < y < y0 + 3 and any(world.door(q[0] + a, q[1] + b, y0) for a in (-1, 0, 1) for b in (-1, 0, 1)):
            cost += 6.0                    # a door would open against its side
        for k in range(3 if up else 2):
            kind = world.kind(*q, y + k)
            if kind == "wall":
                if carve is None or carve == "treads" and h is None or (*q, y + k) in world.outer:
                    return None
                cost += 1.0 if carve == "treads" else carve
            elif kind == "floor" and h is None:
                cost += 8.0                # a hole in somebody's hallway
            elif kind in ("keep", "landing"):
                return None
        under = world.kind(*q, y - 1)
        if under == "keep" and (*q, y) not in ends or world.held(*q, y - 1) or up and under == "landing":
            return None
        if world.clean:
            cost += 6.0 * hangs(world, q, y, up)
        memo[key] = cost
        return cost

    def right(d):
        return DIRS[(d + 1) % 4][:2]

    def other(r, c, d):
        a, b = right(d)
        return r + a, c + b
    heap, came, n = [], {}, 0
    for r, c, y in starts:
        for d in range(4):
            o = other(r, c, d)
            if (*o, y) in starts:
                n += 1
                hang = 6.0 * sum(hangs(world, q, y, False) for q in ((r, c), o)) if world.clean else 0.0
                heap.append((world.dead_end((r, c, y)) + world.dead_end((*o, y)) + hang, n, (r, c, y, d, 1, False, 0), None))
    heapq.heapify(heap)
    while heap:
        cost, _, state, prev = heapq.heappop(heap)
        if state in came:
            continue
        came[state] = prev
        r, c, y, d, flat, up, turn = state
        if turn == 9:
            rows, state = [], prev
            while state is not None:
                r, c, y, d, _, up, turn = state
                rows.append(((r, c), other(r, c, d), y, d, up, turn))
                state = came[state]
            return rows[::-1], cost
        o = other(r, c, d)
        if y == y1 and flat and not turn and (r, c, y) in ends and (*o, y) in ends:
            n += 1
            heapq.heappush(heap, (cost + world.dead_end((r, c, y)) + world.dead_end((*o, y)), n,
                                  (r, c, y, d, 0, False, 9), state))
        dr, dc = DIRS[d][:2]
        for rise in (0, 1):
            if y + rise > y1 or rise and not all(step_ok(world, *q, y, carve) for q in ((r, c), o)):
                continue
            row = (r + dr, c + dc), (o[0] + dr, o[1] + dc)
            here = [price(q, y + rise, rise) for q in row]
            if None in here:
                continue
            nxt = (*row[0], y + rise, d, 0 if rise else min(flat + 1, 2), bool(rise), 0)
            if nxt not in came:
                n += 1
                heapq.heappush(heap, (cost + 1 + sum(here) / 2 + 0.05 * (not rise), n, nxt, state))
        if flat == 2:
            # The landing is this row and the one behind it. Its sides are the next rows.
            for turn, at in ((1, o), (-1, (r - dr, c - dc))):
                nxt = (*at, y, (d + turn) % 4, 0, False, turn)
                if nxt not in came:
                    n += 1
                    heapq.heappush(heap, (cost + 0.3, n, nxt, state))
    return None


def lanes(rows):
    """The two single files up a wide stair: against the left side, against the right."""
    out = [], []
    for left, right, y, _, _, turn in rows:
        if turn == 1:                      # to the right: the right lane cuts the corner
            out[1].pop()
            out[0].append((*left, y))
        elif turn == -1:
            out[0].pop()
            out[1].append((*right, y))
        else:
            out[0].append((*left, y))
            out[1].append((*right, y))
    return sorted(out, key=len)


def spread_out(world, f, rows, most=12):
    """As wide as the drawn treads are, where the room is there."""
    taken = {q[:2] for q in f.steps}
    for left, right, y, d, up, turn in rows[1:-1]:
        if turn:
            continue
        dr, dc = DIRS[(d + 1) % 4][:2]
        for q, sign in ((left, -1), (right, 1)):
            h = f.cells.get(q)
            for k in range(1, most):
                n = q[0] + sign * k * dr, q[1] + sign * k * dc
                o = f.cells.get(n)
                if h is None or o is None or n in taken or not abs(o - h) <= 0.45 or \
                        not all(world.kind(*n, y + j) in ("air", "floor") for j in range(3)) or \
                        world.kind(*n, y - 1) in ("keep", "landing") or world.held(*n, y - 1):
                    break
                f.steps[(*n, y)] = DIRS[d][2] if up else None
                taken.add(n)


def aim(f, end, sign):
    """Where the drawn flight comes in (sign -1) or out (1): beyond its last tread, the way it climbs there."""
    level = np.mean([f.cells[q] for q in end])
    near = [(*q, h) for q, h in f.cells.items() if h == h and abs(h - level) < 1.3
            and min(abs(q[0] - a) + abs(q[1] - b) for a, b in end) < 4]
    if len(near) < 4:
        return None
    p = np.array(near, float)
    way = np.linalg.lstsq(np.c_[p[:, :2] - p[:, :2].mean(0), np.ones(len(p))], p[:, 2], rcond=None)[0][:2]
    if np.hypot(*way) < 0.15:
        return None
    way /= np.hypot(*way)
    e = np.array(end, float)
    out = (e @ way * sign).max() * sign                # the edge of the treads, that way
    mid = e.mean(0)
    return tuple(mid + way * (out - mid @ way + sign)), 1.5


def solve(world, f, y0, y1, near):
    """Fill in a flight's path and blocks. `near(cells, y, reach)` -> floor cells."""
    known = [h for h in f.cells.values() if h == h]
    foot = [q for q, h in f.cells.items() if h <= min(known) + 0.75]
    head = [q for q, h in f.cells.items() if h >= max(known) - 0.75]
    if f.open_head:
        head = list(f.cells)
    f.second, f.middle, f.width = [], [], 1
    world.aim = {} if f.open_head else {y: a for y, a in ((y0, aim(f, foot, -1)), (y1, aim(f, head, 1))) if a}

    def search(plan, option, reach, ends_of, all_of):
        """The first climb that works, best with its ends near the flights above and below it."""
        spare = None
        through = isinstance({**OPTIONS, **WIDE}[option][2], float)        # may cut walls, so may arrive behind one
        for r in range(1, reach + 1):
            starts, ends = near(foot, y0, r, through), near(head, y1, r, through)
            if not starts or not ends:
                continue
            starts, ends = list(starts), set(ends)
            for _ in range(12):
                found = plan(world, f, y0, y1, starts, ends, option)
                if not found:
                    break
                built = all_of(found[0])
                first, last = ends_of(found[0])
                shut_in = [walled_in(world, q[0], built) for q in (first, last)]
                if shut_in[0]:
                    starts = [q for q in starts if q not in first]
                if shut_in[1]:
                    ends -= set(last)
                if not any(shut_in):
                    break
                found = None
            if found and self_clear(all_of(found[0])):
                price = found[1]
                parted = sum(e[0][2] in world.meet and not any(tuple(q) in world.meet[e[0][2]] for q in e) for e in ends_of(found[0]))
                if spare is None or (parted, price) < (spare[1], spare[2] - 1):
                    spare = found[0], parted, price
                if not spare[1] and max(world.astray(q[0]) for q in ends_of(spare[0])) < 1.5:
                    break                  # it comes in and out where the drawn one does
        return spare

    def cells_of(rows):
        return sorted({(*q, y) for a, b, y, *_ in rows for q in (a, b)})
    best = None
    for option, (*_, reach) in WIDE.items():
        found = search(plan_wide, option, reach, lambda rows: [[(*rows[i][0], rows[i][2]), (*rows[i][1], rows[i][2])]
                                                               for i in (0, -1)], cells_of)
        if found and (best is None or found[1] < best[1][1]):
            best = option, found
        if best and not best[1][1]:
            break
    if best:
        option, (rows, *_) = best
        f.option, f.width = option, 2
        f.path, f.second = lanes(rows)
        f.middle = [(a[0] + b[0] + 1, a[1] + b[1] + 1, y) for a, b, y, *_, turn in rows if not turn]
        f.steps = {(*q, y): DIRS[d][2] if up else None for a, b, y, d, up, turn in rows if not turn for q in (a, b)}
        if not world.tight:
            spread_out(world, f, rows)
        return True
    for option, (*_, reach) in OPTIONS.items():
        found = search(plan_path, option, reach, lambda p: ([p[0][:3]], [p[-1][:3]]), lambda p: [s[:3] for s in p])
        if found:
            states = found[0]
            f.option = option
            f.path = [s[:3] for s in states]
            f.steps = {s[:3]: (DIRS[s[3]][2] if s[4] else None) for s in states}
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
