"""Rooms that can be shut. The drawings leave some openings without a door or a wall: a doorway whose
door is not drawn, the folding gate of the Bookstore. Here a doorway of one or two blocks gets a
door, and a wider mouth of a room that has walls all round otherwise gets a glass front with a double
door. Halls, stairwells and the big open rooms (cafeteria, theatre) stay as open as they are drawn."""
import collections

import numpy as np
import shapely as sh
from scipy import ndimage

import square

WIDE = 9            # the widest mouth that gets a front, in blocks
CLOSED = 0.8        # how much of its edge has walls, for a room to count as closed
PLUS = ndimage.generate_binary_structure(2, 1)
OPEN_USES = ("walkway", "deck")


def arms(walk, r, c):
    """The four runs of open floor from a cell to the next wall, without the cell itself; None if there is none near."""
    out = []
    for a, b in ((-1, 0), (1, 0), (0, -1), (0, 1)):
        run = []
        for n in range(1, WIDE + 1):
            q = r + a * n, c + b * n
            if not (0 <= q[0] < walk.shape[0] and 0 <= q[1] < walk.shape[1]):
                run = None
                break
            if not walk[q]:
                break
            run.append(q)
        else:
            run = None
        out.append(run)
    return out


def barriers(walk, mouth, hall):
    """Straight and L-shaped rows of cells, from wall to wall, that might shut this mouth."""
    near = ndimage.binary_dilation(mouth, np.ones((3, 3)), iterations=1) & walk
    seen = set()
    # Right in front of it: the wall it goes on from may end at the corner of the hall.
    step = sorted((int(r), int(c)) for r, c in np.argwhere(ndimage.binary_dilation(mouth, PLUS) & hall))
    for axis in (0, 1):
        if len({q[1 - axis] for q in step}) == 1 and step[-1][axis] - step[0][axis] == len(step) - 1 < WIDE:
            seen.add(tuple(step))
            yield step, 1
            break
    for r, c in np.argwhere(near):
        up, down, left, right = arms(walk, r, c)
        here = [(int(r), int(c))]
        for one, two, straight in ((up, down, 1), (left, right, 1), (up, left, 0), (up, right, 0), (down, left, 0), (down, right, 0)):
            if one is None or two is None or not straight and not (one and two):
                continue
            row = sorted({*one, *here, *two})
            if len(row) <= WIDE and tuple(row) not in seen:
                seen.add(tuple(row))
                yield row, straight


def unnumbered(s):
    """Rooms the plan draws and gives no number."""
    known = sh.union_all([q.buffer(0) for _, q in s["rooms"].values()])
    for mm, use, shape in s["slabs"]:
        shape = sh.make_valid(shape)
        if use not in ("walkway", "deck", "floor") and shape.area >= 4 and shape.intersection(known).area <= 0.3 * shape.area:
            yield mm, use, shape


def drawn_open(s, shape):
    """Where the drawing leaves the edge of a room without a wall, a door or a window."""
    if "edges" not in s:
        s["edges"] = sh.STRtree([sh.make_valid(g).buffer(0.3) for g in [q[1] for k in ("walls", "doors", "glass") for q in s[k]]])
    tree, edge = s["edges"], shape.boundary
    gaps = edge.difference(sh.union_all(tree.geometries[tree.query(edge)]))
    return [g for g in sh.get_parts(sh.line_merge(gaps) if gaps.geom_type == "MultiLineString" else gaps) if g.length > 0.5]


def close(b, cover, moved, wall):
    w, tally, done = b.world, collections.Counter(), []
    kinds = {k: i for i, k in enumerate(w.KINDS)}
    for s in b.plan["storeys"].values():
        at, taken = {}, set()                               # height -> whose floor each cell is
        for number, (mm, shape) in [*s["rooms"].items(), *((f"no number ({use})", (mm, shape)) for mm, use, shape in unnumbered(s))]:
            level = min(b.table, key=lambda h: abs(h - mm))
            if shape.wkb in taken:
                continue
            taken.add(shape.wkb)
            layer, y = b.layer_at(level), b.table[level]
            ids, rooms = at.setdefault(y, (np.zeros(b.shape, int), []))
            hit = square.across(layer, cover([moved(layer, b.map.on(s["storey"]).shape(shape))], b.shape)) & ~layer.walls
            rooms.append((str(number), layer, shape))
            ids[hit & (ids == 0)] = len(rooms)
        for y, (ids, rooms) in at.items():
            for i, (number, layer, shape) in enumerate(rooms, 1):
                cells = np.argwhere(ids == i)
                if len(cells) < 2 or "-S" in number or "ramp" in number.lower():
                    continue
                lo, hi = np.maximum(cells.min(0) - 12, 2), np.minimum(cells.max(0) + 13, np.array(b.shape) - 2)
                box = slice(lo[0], hi[0]), slice(lo[1], hi[1])
                use, own = w.use[(slice(y - 1 - w.y0, y + 3 - w.y0), *box)], ids[box]
                free = np.isin(use, (kinds["air"], kinds["lamp"]))
                walk = free[1] & free[2] & np.isin(use[0], (kinds["floor"], kinds["landing"]))
                what = layer.names[np.bincount(layer.use[box][own == i]).argmax()]
                if what in OPEN_USES:
                    continue
                held = w.hold[(slice(y - w.y0, y + 2 - w.y0), *box)].any(0) | (use[1] == kinds["landing"])
                room = walk & (own == i)
                if room.sum() < 2:
                    continue
                # Leftover corners between the outline of the room and its walls are the room's too.
                lab, n = ndimage.label(walk & ~room)
                size = np.bincount(lab.ravel(), minlength=n + 1)
                other = np.bincount(lab.ravel(), ((own > 0) & (own != i)).ravel(), minlength=n + 1)
                rim = np.zeros(walk.shape, bool)
                rim[[0, -1]] = rim[:, [0, -1]] = True
                edge = np.bincount(lab.ravel(), rim.ravel(), minlength=n + 1)
                big = (size > 12) | (other > 1) | (edge > 0)
                big[0] = False
                hall = big[lab]
                room |= walk & ~hall
                mouth = room & ndimage.binary_dilation(hall, PLUS)
                if not mouth.any():
                    continue
                parts, m = ndimage.label(mouth, np.ones((3, 3)))
                wide = np.bincount(parts.ravel())[1:]
                gaps = drawn_open(s, shape)
                closed = 1 - sum(g.length for g in gaps) / shape.length
                near = np.zeros(walk.shape)                 # where the drawing is open too, and how wide
                for g in gaps:
                    there = cover([moved(layer, b.map.on(s["storey"]).shape(g.buffer(0.8)))], b.shape)[box]
                    near = np.maximum(near, g.length * ndimage.binary_dilation(there, np.ones((3, 3))))
                for k in range(1, m + 1):
                    here = parts == k
                    lost_wall = wide[k - 1] > 2 and not near[here].any()
                    if number.startswith("no number") and wide[k - 1] > 2:
                        continue                            # an area in a big office, more often than a room
                    best = None
                    others = mouth & ~here
                    core = room & ~ndimage.binary_dilation(here, np.ones((3, 3)))
                    if not core.any():
                        core = room & ~here if (room & ~here).any() else room
                    for row, straight in barriers(walk, here, hall):
                        if len(row) > 2 and not lost_wall and (closed < CLOSED or len(cells) < 16 or not straight and len(row) < 4):
                            continue
                        rr, cc = np.array(row).T
                        if held[rr, cc].any() or np.isin(use[3][rr, cc], (kinds["door"],)).any():
                            continue
                        left = walk & ~others
                        left[rr, cc] = False
                        lab, _ = ndimage.label(left)
                        inside = np.unique(lab[core & left])
                        inside = inside[inside > 0]
                        if not len(inside) or np.isin(lab[hall & left], inside).any():
                            continue
                        off = (room & left & ~np.isin(lab, inside)).sum() + (hall & left & np.isin(lab, inside)).sum()
                        seat = doors(row, walk, held, np.isin(lab, inside), np.isin(lab, np.setdiff1d(lab[hall & left], 0)))
                        if seat is None:
                            continue
                        cost = len(row) + 0.7 * off + (0 if straight else 1.5)
                        if best is None or cost < best[0]:
                            best = cost, row, seat
                    if best is None:
                        tally["left open"] += 1
                        done.append([number, "open", int(here.sum()), [int(v) for v in (np.argwhere(here)[0] + lo)[::-1]], y])
                        continue
                    _, row, (leaves, axis) = best
                    glass = len(row) > 2 and what != "washroom" and near[here].max() > 2.2
                    for q in row:
                        q = q[0] + lo[0], q[1] + lo[1]
                        for h in range(y, max(int(layer.ceiling[q]), y + 3)):
                            if w.kind(*q, h) == "air":
                                w.put(*q, h, "minecraft:glass" if glass and h < y + 3 else wall, "glass" if glass and h < y + 3 else "wall")
                    leaves = [(int(r + lo[0]), int(c + lo[1])) for r, c in leaves]
                    if lost_wall and (ndimage.binary_dilation(room, PLUS) & (use[1] == kinds["door"])).any():
                        for q in leaves:                    # there is a door already: only the wall was missing
                            for h in (y, y + 1):
                                w.put(*q, h, wall, "wall")
                    else:
                        b.hang(leaves, y, axis)
                        b.door_cells.append((0, 0, "added", (leaves, y)))
                    walk[tuple(np.array(row).T)] = False
                    tally["lost wall" if lost_wall else "front" if len(row) > 2 else "door"] += 1
                    done.append([number, "lost wall" if lost_wall else "front" if len(row) > 2 else "door", len(row), [leaves[0][1], leaves[0][0]], y])
    b.report["fronts"] = dict(tally)
    b.report["front_list"] = done


def doors(row, walk, held, room, hall):
    """Where in the row its door goes: in the middle of its longer arm, from the room to the hall."""
    best = None
    for axis in (0, 1):                                      # 0: the row runs along r, one walks through along c
        lines = collections.defaultdict(list)
        for q in row:
            lines[q[1 - axis]].append(q)
        for line in lines.values():
            line.sort()
            if len(line) == 1 and len(row) > 1:
                continue
            good = []
            for q in line:
                a, c = ((q[0], q[1] - 1), (q[0], q[1] + 1)) if axis == 0 else ((q[0] - 1, q[1]), (q[0] + 1, q[1]))
                good.append((room[a] and hall[c] or hall[a] and room[c]) and not held[a] and not held[c])
            mid = (len(line) - 1) / 2
            for n in (2, 1):
                for k in range(len(line) - n + 1):
                    if all(good[k:k + n]) and line[k + n - 1][axis] - line[k][axis] == n - 1:
                        cost = abs(k + (n - 1) / 2 - mid) + (2 - n) * 3 - 0.3 * len(line)
                        if best is None or cost < best[0]:
                            best = cost, line[k:k + n], axis
    return best and (best[1], best[2])
