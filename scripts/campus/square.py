"""Slanted walls become straight walls with square corners.

snap.py puts every straight wall on a line of blocks. What is left are the walls drawn at an angle, or
bent by the map between two solid pieces: on the grid those are little stairs. Here each such stretch is
taken out and its two ends are joined again by an L, or by a Z with one step, on the side that costs the
least. Nothing may be lost by it: every room keeps its neighbours, its two clear blocks and most of its
floor; stairs and the points of the walking network stay on their side; every door finds a new place
between the same two rooms. Where no such line exists the wall stays as it was.

It works on the grid of one storey, after the floors are laid and before anything is built.
"""
from __future__ import annotations

import collections

import numpy as np
import shapely as sh
from scipy import ndimage

BOX = np.ones((3, 3), bool)
REACH = 3        # how far along the walls at its ends a new line may start
BAY = 5          # how far a line may go past its ends, round a bay
PAD = 9          # blocks of surroundings looked at
TRIES = 1500     # lines tested per place, the cheapest first
CORNER = 4.0     # blocks of moved wall that a corner is worth
GREAT = 20.0     # a theatre whose rows are longer than this is a round building, not a room with slanted walls
LOSS = 0.25      # share of its floor a room may lose


def crooked(walls, straight=4):
    """Wall blocks in no straight stretch of `straight`, where they run on both ways: [mask]."""
    flat = ndimage.binary_opening(walls, np.ones((1, straight))) | ndimage.binary_opening(walls, np.ones((straight, 1)))
    lab, _ = ndimage.label(walls & ~flat, BOX)
    return [(lab == i, b) for i, b in enumerate(ndimage.find_objects(lab), 1)
            if min(b[0].stop - b[0].start, b[1].stop - b[1].start) >= 3 and (lab[b] == i).sum() >= 5]


def arms(p, q):
    """Lines of at most three arms between two blocks: (blocks in order, corners)."""
    def line(*stops):
        out = [stops[0]]
        for (r, c), (i, j) in zip(stops, stops[1:]):
            n = max(abs(i - r), abs(j - c))
            out += [(r + (i - r) * k // n, c + (j - c) * k // n) for k in range(1, n + 1)]
        return tuple(out)
    (r, c), (i, j) = p, q
    if r == i or c == j:
        yield line(p, q), 0
    else:
        yield line(p, (r, j), q), 1
        yield line(p, (i, c), q), 1
    for k in range(min(r, i) - BAY, max(r, i) + BAY + 1):
        if k not in (r, i):
            yield line(p, (k, c), (k, j), q), 2
    for k in range(min(c, j) - BAY, max(c, j) + BAY + 1):
        if k not in (c, j):
            yield line(p, (r, k), (i, k), q), 2


def near(mask, steps):
    return ndimage.binary_dilation(mask, BOX, iterations=steps)


def label(free):
    return ndimage.label(free)[0]


def wide(free):
    """Floor that is part of a clear square of two by two."""
    return ndimage.binary_opening(free, np.ones((2, 2)))


class Place:
    """One slanted stretch with its surroundings, cut out of the grid."""

    def __init__(self, walls, gone, keep, still, nodes, doors, other, void, straight):
        self.walls, self.gone, self.keep = walls, gone, keep        # all walls; the stretch; walls that stay
        self.still, self.nodes, self.other, self.void, self.straight = still, nodes, other, void, straight
        self.doors = doors                                          # [(row, column, blocks wide, (way out))] on the stretch
        self.old = label(~walls)
        self.size = np.bincount(self.old.ravel())
        w = wide(~walls)
        self.clear = {i: ndimage.label(w & (self.old == i), BOX)[1] for i in range(1, len(self.size))}
        self.away = ndimage.distance_transform_edt(~gone)
        self.slant = sum(int(m.sum()) for m, _ in crooked(walls, straight))
        self.beside = []
        for r, c, _, (a, b) in doors:                            # the rooms in front of it and behind
            pair = set()
            for way in (1, -1):
                for far in np.arange(0.6, 3.6, 0.25):
                    i, j = int(r + way * far * a), int(c + way * far * b)
                    if 0 <= i < walls.shape[0] and 0 <= j < walls.shape[1] and self.old[i, j]:
                        pair.add(int(self.old[i, j]))
                        break
            self.beside.append(pair)

    def ends(self):
        """The walls that the stretch joins, each as the blocks a new line may start from."""
        touch = near(self.gone, 1) & self.keep
        lab, n = ndimage.label(touch, BOX)
        out = []
        for i in range(1, n + 1):
            grow = lab == i
            for _ in range(REACH):
                grow = ndimage.binary_dilation(grow) & self.keep
            out.append((np.argwhere(lab == i).mean(0), [tuple(int(v) for v in q) for q in np.argwhere(grow)]))
        cells = np.argwhere(self.gone)
        while len(out) < 2:                                      # a wall that ends in the open
            at = out[0][0] if out else cells.mean(0)
            q = tuple(int(v) for v in cells[np.abs(cells - at).sum(1).argmax()])
            out.append((np.array(q, float), [q]))
        return out

    def lines(self):
        """Every way to join the ends again, the cheapest first: (cost, new wall blocks)."""
        ends = self.ends()
        far, i, j = max((np.abs(a[0] - b[0]).sum(), i, j) for i, a in enumerate(ends) for j, b in enumerate(ends) if i < j)
        rest = [e for k, e in enumerate(ends) if k not in (i, j)]
        old = np.argwhere(self.gone)
        seen, out = set(), []
        for p in ends[i][1]:
            for q in ends[j][1]:
                if p == q:
                    continue
                for path, corners in arms(p, q):
                    new = frozenset(path)
                    if new in seen:
                        continue
                    seen.add(new)
                    at = np.array(path)
                    if at.min() < 1 or (at >= np.array(self.walls.shape) - 1).any():
                        continue
                    fresh = ~self.keep[at[:, 0], at[:, 1]]
                    if (self.still[at[:, 0], at[:, 1]] & fresh & ~self.gone[at[:, 0], at[:, 1]]).any() or not fresh.any():
                        continue
                    moved = self.away[at[:, 0], at[:, 1]][fresh]
                    if moved.max() > 9:
                        continue
                    shared = self.other[at[:, 0], at[:, 1]][fresh]           # walls over one another stay so
                    back = np.abs(old[:, None] - at[None]).max(2).min(1)
                    out.append((moved[~shared].sum() + back.sum() + CORNER * corners - shared.sum(), path))
        out.sort(key=lambda t: t[0])
        return out, rest

    def join(self, path, rest):
        """The walls with this line in them; the other walls that ended here brought up to it, or cut back."""
        new = self.keep.copy()
        for q in path:
            new[q] = True
        line = np.zeros_like(new)
        for q in path:
            line[q] = True
        for _, cells in rest:
            lab = label(new)
            mine = [q for q in cells if near(self.gone, 1)[q]] or cells
            if any(lab[q] == lab[path[0]] and np.abs(np.array(path) - q).sum(1).min() <= 1 for q in mine):
                continue
            best = None
            for r, c in mine:
                for a, b in ((0, 1), (0, -1), (1, 0), (-1, 0)):
                    way = []
                    for k in range(1, 8):
                        q = r + a * k, c + b * k
                        if not (0 <= q[0] < new.shape[0] and 0 <= q[1] < new.shape[1]):
                            break
                        if line[q]:
                            if best is None or len(way) < len(best):
                                best = way
                            break
                        if self.still[q] and not self.gone[q]:
                            break
                        way.append(q)
            if best is None:
                return None
            for q in best:
                new[q] = True
        # A stub that now sticks out on the far side of the line.
        for q in map(tuple, np.argwhere(near(self.gone, 1) & self.keep)):
            for _ in range(4):
                around = [(q[0] + a, q[1] + b) for a, b in ((0, 1), (0, -1), (1, 0), (-1, 0))]
                around = [n for n in around if 0 <= n[0] < new.shape[0] and 0 <= n[1] < new.shape[1] and new[n]]
                if len(around) != 1 or line[q]:
                    break
                new[q] = False
                q = around[0]
        return new

    def judge(self, new):
        """None if something is lost by it, else (which old room every block belongs to, seats for the doors)."""
        lab = label(~new)
        both = (self.old > 0) & (lab > 0)
        n = self.old.max() + 1
        shared = np.bincount((lab[both] * n + self.old[both]), minlength=n * (lab.max() + 1)).reshape(-1, n)
        owner = shared.argmax(1)                                 # new label -> old one
        owner[0] = 0
        now = np.bincount(owner[lab].ravel(), minlength=n)
        if len(set(owner[1:].tolist())) < len(owner) - 1:
            return "splits a room"
        w = wide(~new)
        for i in range(1, n):
            if self.size[i] <= 2:
                continue
            if not now[i]:
                return "loses a room"
            if self.size[i] - now[i] > max(3, LOSS * self.size[i]):
                return "room too small"
            k = np.flatnonzero(owner == i)[0]
            if self.clear[i] and not (w & (lab == k)).any() or ndimage.label(w & (lab == k), BOX)[1] > max(self.clear[i], 1):
                return "too narrow"
        side = owner[lab]
        # A hall two storeys high gives nothing to a room with a floor over it: that would leave a hole up into the hall.
        for i in np.unique(side[(side != self.old) & self.void & (side > 0)]):
            if self.void[self.old == i].mean() < 0.5:
                return "open above"
        if ((side != self.old) & (self.nodes | self.still) & (self.old > 0)).any():
            return "walked or stair"
        if sum(int(m.sum()) for m, _ in crooked(new, self.straight)) > self.slant - 0.8 * self.gone.sum():
            return "still slanted"
        seats, used = [], set()
        for (r, c, width, _), pair in zip(self.doors, self.beside):
            best = None
            for i, j in np.argwhere(new & (np.hypot(*(np.indices(new.shape) + .5 - np.array([r, c])[:, None, None])) < 7)):
                for axis, (a, b) in enumerate(((0, 1), (1, 0))):
                    cells = [(i + k * b, j + k * a) for k in range(width)]
                    if not all(1 <= u < new.shape[0] - 1 and 1 <= v < new.shape[1] - 1 and new[u, v] and (u, v) not in used
                               and not new[u + a, v + b] and not new[u - a, v - b] for u, v in cells):
                        continue
                    if any({side[u + a, v + b], side[u - a, v - b]} != pair for u, v in cells) and len(pair) == 2:
                        continue
                    if any(self.still[u + s * a, v + s * b] for u, v in cells for s in (1, -1)):
                        continue
                    mid = np.mean(cells, 0) + .5
                    far = np.hypot(mid[0] - r, mid[1] - c)
                    if best is None or far < best[0]:
                        best = far, axis, cells
            if best is None:
                return "no place for a door"
            used |= {(u + p, v + q) for u, v in best[2] for p in (-1, 0, 1) for q in (-1, 0, 1)}
            seats.append((best[1], [tuple(int(v) for v in q) for q in best[2]]))
        return side, seats


def standing(b, cover, moved, treads):
    """Per layer: blocks no wall may take or cut off (stairs and seating), and those of round things."""
    still, rounded = ([np.zeros(b.shape, bool) for _ in b.layers] for _ in range(2))
    turned, arcs = ([[] for _ in b.layers] for _ in range(2))
    span = [0.0] * len(b.layers)
    heights = sorted({h for l in b.layers for h in l.levels})
    rows = [(t[0], sh.make_valid(t[1])) for t in treads] + [(h, sh.make_valid(p)) for s in b.plan["storeys"].values() for h, p in s["seats"]]
    for h, p in rows:
        low = max((v for v in heights if v <= h + 40), default=heights[0])
        high = min((v for v in heights if v >= h - 40), default=heights[-1])
        there = b.map.shape(p)
        if there.is_empty:
            continue
        rect = there.minimum_rotated_rectangle
        turn = 0.0                                               # degrees off the grid, either way
        if rect.geom_type == "Polygon":
            side = np.diff(np.asarray(rect.exterior.coords)[:3], axis=0)
            side = side[np.hypot(*side.T).argmax()]
            turn = (np.degrees(np.arctan2(*side)) + 45) % 90 - 45
        for k, layer in enumerate(b.layers):
            if low in layer.levels or high in layer.levels:
                hit = cover([moved(layer, there)], b.shape, 0.12)
                still[k] |= hit
                if there.area > 5 and there.area < 0.5 * rect.area:
                    arcs[k].append(there)
                    span[k] = max(span[k], np.hypot(*np.ptp(sh.get_coordinates(there), 0)))
                if abs(turn) > 7 and hit.any():
                    rounded[k] |= hit
                    turned[k].append((np.argwhere(hit)[0], turn))
    # Round is what turns step by step: many steps, each at its own angle.
    for k, m in enumerate(rounded):
        lab, n = ndimage.label(ndimage.binary_closing(m, BOX, iterations=2) | m, BOX)
        angles = collections.defaultdict(list)
        for q, turn in turned[k]:
            angles[lab[tuple(q)]].append(turn)
        rounded[k] = np.isin(lab, [i for i, v in angles.items() if i and len({int(t // 5) for t in v}) >= 5])
        # A theatre with rows on an arc is round as far as its outer wall.
        if len(arcs[k]) >= 4 and span[k] > GREAT:
            hall = sh.union_all([moved(b.layers[k], sh.union_all(arcs[k]).buffer(1.5))])
            rounded[k] |= cover([g.convex_hull for g in sh.get_parts(hall)], b.shape, 4.0)
    return still, rounded


def square(b, cover, moved, treads):
    """Every layer's slanted walls, square. Sets `layer.seats`: {door number: (axis, blocks)} for the doors on them."""
    still, rounded = standing(b, cover, moved, treads)
    report = dict(squared=0, round=0, outdoors=0, left=[], done=[])
    fresh, slant = np.zeros(b.shape, bool), np.zeros(b.shape, bool)      # the new lines, and those they replace
    known, roofs = [], b.roof_levels()
    for k, layer in enumerate(b.layers):
        layer.seats, layer.swaps = {}, []
        known.append((still[k], rounded[k], *standpoints(b, layer)))
    # Then once more, with an eye for walls over one another: what is square on one storey is so on the next.
    for straight in (4, 5):
        for k, layer in enumerate(b.layers):
            void = above(b, layer, roofs)
            for _ in range(3):                                   # one that is square now may free the next
                left, before = [], report["squared"]
                for mask, box in crooked(layer.walls, straight):
                    if straight > 4 and (mask & near(slant, 1)).sum() < 0.6 * mask.sum():
                        continue
                    what = one(layer, mask, *known[k], fresh, void, straight)
                    at = ["-".join(layer.key), int(box[1].start), int(box[0].start), int(box[1].stop), int(box[0].stop)]
                    if what == "done":
                        report["squared"] += 1
                        report["done"].append(at)
                        slant |= mask
                    elif what != "gone":
                        left.append(at + [what])
                if report["squared"] == before:
                    break
            if straight == 4:
                report["left"] += left
                for name in ("round", "outdoors"):
                    report[name] += sum(at[-1] == name for at in left)
    b.report["square"] = report


def above(b, layer, roofs):
    """Where the next storey up is only the open upper half of a hall: no floor there, but a roof over it."""
    over = [l for l in b.layers if min(l.levels) > max(layer.levels) and l.key[1] != "gallery"]
    if not over:
        return np.zeros(b.shape, bool)
    up = min(over, key=lambda l: min(l.levels))
    return (up.level < -50) & ~up.walls & (roofs > max(b.table[h] for h in up.levels) + 1)


def standpoints(b, layer):
    """Where the walking network stands in this layer, and its doors: (mask, [(number, row, column, blocks wide, way out)])."""
    graph = b.plan["graph"]
    on = np.array([graph["storeys"][s] == layer.key[0] for s in graph["nodes"]["storey"]])
    nodes = np.zeros(b.shape, bool)
    if on.any() and layer.key[1] != "gallery":
        at = layer.settle(b.map.on(layer.key[0]).forward(np.c_[graph["nodes"]["x"], graph["nodes"]["z"]][on] / 1000.0))
        c, r = np.clip(np.floor(at).astype(int), 0, np.array(b.shape)[::-1] - 1).T
        nodes[r, c] = True
    doors = []
    for i, geom in enumerate(layer.parts["doors"]):
        rect = geom.minimum_rotated_rectangle
        if rect.geom_type == "Polygon":
            xy = np.asarray(rect.exterior.coords)
            sides = np.diff(xy[:3], axis=0)
            size = np.hypot(*sides.T)
            along, size = sides[size.argmax()] / size.max(), size.max()
            x, z = layer.settle(xy[:4].mean(0)[None])[0]
            doors.append((i, z, x, 2 if size > 1.45 * b.scale or size > 1.7 else 1, (float(along[0]), -float(along[1]))))
    return nodes, doors


def one(layer, mask, still, rounded, nodes, doors, fresh, void, straight):
    mask = mask & layer.walls & ~layer.mass
    if mask.sum() < 4:
        return "gone"
    if (near(rounded, 3) & mask).sum() > 0.5 * mask.sum():
        return "round"
    deck = (layer.use == layer.names.index("deck")) & (layer.level > -99)
    room = (layer.level > -99) & ~deck & ~layer.walls
    room |= ndimage.binary_fill_holes(room | layer.walls) & ~deck & ~layer.walls
    if not (near(mask, 2) & room).any():
        return "outdoors"
    r, c = np.nonzero(mask)
    cut = np.s_[max(r.min() - PAD, 0):r.max() + PAD + 1, max(c.min() - PAD, 0):c.max() + PAD + 1]
    corner = np.array([cut[0].start, cut[1].start])
    walls = layer.walls[cut]
    # As it is; then together with the short straight bits between two slanted ones.
    short, _ = ndimage.label(walls & ~layer.mass[cut] & ~(ndimage.binary_opening(walls, np.ones((1, 7))) | ndimage.binary_opening(walls, np.ones((7, 1)))), BOX)
    whole = np.isin(short, np.unique(short[mask[cut]])) & (short > 0) | mask[cut]
    best, why = None, collections.Counter()
    for gone in (mask[cut], whole) if (whole != mask[cut]).any() else (mask[cut],):
        keep = walls & ~gone
        off = ndimage.distance_transform_edt(~gone) + 0.0
        solid = ndimage.distance_transform_edt(~keep)
        mine, bar = [], still[cut].copy()
        for i, z, x, width, out in doors:
            q = z - corner[0], x - corner[1]
            cell = int(np.floor(q[0])), int(np.floor(q[1]))
            if not (0 <= cell[0] < walls.shape[0] and 0 <= cell[1] < walls.shape[1]):
                continue
            if off[cell] <= 1.5 and off[cell] <= solid[cell]:
                mine.append((i, *q, width, out))
            else:                                            # room in front of the other doors
                bar[max(cell[0] - 1, 0):cell[0] + 2, max(cell[1] - 1, 0):cell[1] + 2] = True
        place = Place(walls, gone, keep, bar | nodes[cut], nodes[cut], [d[1:] for d in mine], fresh[cut], void[cut], straight)
        place.still = bar | nodes[cut] & ~walls
        lines, rest = place.lines()
        # Only stairs may not change sides; the ground in front of a door may.
        firm = still[cut] & ~walls
        for cost, path in lines[:TRIES]:
            if best is not None and cost >= best[0]:
                break
            new = place.join(path, rest)
            if new is None:
                why["no join"] += 1
                continue
            was, place.still = place.still, firm
            got = place.judge(new)
            place.still = was
            if isinstance(got, str):
                why[got] += 1
                continue
            best = cost, new, gone, got, mine
            break
        if not lines:
            why["no line"] += 1
    if best is None:
        return " ".join(f"{k}:{v}" for k, v in why.most_common(4))
    _, new, gone, (side, seats), mine = best
    apply(layer, cut, walls, new, gone, side, place.old)
    fresh[cut] |= new & ~walls
    for (i, *_), (axis, cells) in zip(mine, seats):
        layer.seats[i] = axis, [(q[0] + int(corner[0]), q[1] + int(corner[1])) for q in cells]
    return "done"


def across(layer, room):
    """The blocks of a drawn room, with those that its moved walls gave it and without those they took."""
    for here, there in layer.swaps:
        room[tuple(here.T)] = room[tuple(there.T)]
    return room


def apply(layer, cut, walls, new, gone, side, old):
    """The new walls in the grid; what changed sides gets the floor of the side it is on now."""
    level, use = layer.level[cut], layer.use[cut]
    glass = [q for q in np.argwhere(gone) if layer.wall.get((q[0] + cut[0].start, q[1] + cut[1].start))]
    clear = len(glass) > 0.5 * gone.sum()
    changed = ~new & (side != old)
    known = ~new & ~changed
    todo, origin = changed.copy(), {}
    while todo.any():
        rows, step = np.argwhere(todo), []
        for r, c in rows:
            for a, b in ((0, 1), (0, -1), (1, 0), (-1, 0)):
                i, j = r + a, c + b
                if 0 <= i < new.shape[0] and 0 <= j < new.shape[1] and known[i, j]:
                    step.append((r, c, level[i, j], use[i, j], *origin.get((i, j), (i, j))))
                    break
        if not step:
            break
        for r, c, h, u, *q in step:
            level[r, c], use[r, c], known[r, c], todo[r, c] = h, u, True, False
            origin[int(r), int(c)] = tuple(int(v) for v in q)
    if origin:
        layer.swaps.append((np.array(list(origin)) + (cut[0].start, cut[1].start), np.array(list(origin.values())) + (cut[0].start, cut[1].start)))
    for r, c in np.argwhere(new != walls):
        q = int(r + cut[0].start), int(c + cut[1].start)
        layer.walls[q] = new[r, c]
        if new[r, c]:
            layer.wall[q] = clear
        else:
            layer.wall.pop(q, None)
    turned = changed | (new != walls)
    _, at = ndimage.distance_transform_edt(level < -50, return_indices=True)
    layer.near[cut][turned] = level[at[0], at[1]][turned]
