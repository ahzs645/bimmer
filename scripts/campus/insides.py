"""A way in, and an inside, for the buildings that have no floor plans (shells.py).

PGMaps has measured these from outside: where the doors are, and how high the windows. Nobody has drawn what
is behind them. **All of it is made up here**, by rule, plain, and only so that one can go in:

1. **Doors.** A door the source draws becomes one that opens, two wide if the drawn one is, on a level sill.
   A building without any gets one on the side nearest a path, and the report calls it assumed.
2. **Storeys.** A floor lies at every door, and under every row of windows: three or more on two sides, or one
   that runs along half the building. Other high windows light a hall. Floors are at least three blocks apart.
3. **Stairs**, two wide, in a well of their own, from floor to floor.
4. A house of three storeys or more has a corridor down each straight wing, with plain rooms off it. The rest is open.

Nothing here touches the outside but the doors: walls, floors and stairs go into the hollow, and stop at the shell.
"""
from __future__ import annotations

import collections
import re

import numpy as np
from scipy import ndimage

import under

M = "minecraft:"
BIG = 10 ** 6
FLOOR, BOARDS, WALL, STEP = "polished_diorite", "birch_planks", "white_concrete", "stone_stairs"
PANEL = "shroomlight"            # not a sea lantern: the audit takes those for something one walks through
WAYS = {(0, -1): "north", (0, 1): "south", (1, 0): "east", (-1, 0): "west"}          # by x, z
SIDES = ((0, 1), (0, -1), (1, 0), (-1, 0))
LEAST = 3                        # blocks from floor to floor
HOUSE = 150                      # as much floor as this gets a door even where none is drawn
NOT_ONE = re.compile(r"\b(by|at|round|of|in|on|over|above|under|beside|across|below|behind)\b")


def is_door(part):
    """By its look, or by its name: "Brown doors" is one, "window by the door" and "trim round the doors" are not."""
    return part["shape"] == "panes" and (part.get("look") == "door" or "door" in NOT_ONE.split(part["what"].lower())[0])


def drawn_doors(shell):
    """[(where it stands (x, z), the way out, metres wide, sill, down to the ground?, material, name)]"""
    out = []
    for part, at, axes in shell.ways:
        for move in shell.moves(part):
            a, b, o = shell.placed([*part["line"], np.array(part["line"][0][:2]) + shell.right(part["line"])], move, at, axes)
            way, runs = (b - a) / np.hypot(*(b - a)), []
            for s0, s1, h0, h1 in sorted(part["panes"]):
                if h1 - h0 < 1.6:
                    continue
                if runs and s0 - runs[-1][1] < .5 and abs(h0 - runs[-1][2]) < .5 and s1 - s0 < 1.3:          # leaves of one door
                    runs[-1][1] = s1
                else:
                    runs.append([s0, s1, h0])
            for s0, s1, h0 in runs:
                q = a + way * (s0 + s1) / 2
                if not any(np.hypot(*(q - d[0])) < 1.5 and abs(h0 - d[3]) < 1 for d in out):
                    out.append((q, o - a, s1 - s0, h0, bool(part.get("ground")), part["material"], part["what"]))
    return out


def window_rows(shell):
    """The lowest sill of each row of windows that says there is a storey."""
    panes, ends = [], collections.defaultdict(list)            # `at` is the same for all of one house, and not for a silo beside it
    for part, at, axes in shell.parts:
        ends[tuple(at)] += list(shell.corners(part, at, axes))
    size = {k: np.ptp(np.concatenate(v), axis=0) for k, v in ends.items() if v}
    for part, at, axes in shell.parts:
        if part["shape"] != "panes" or part.get("look") != "glass" or is_door(part):
            continue
        for move in shell.moves(part):
            a, b = shell.placed(part["line"], move, at, axes)
            axis = int(abs(b - a)[1] > abs(b - a)[0])
            side = axis, int(np.sign((b - a)[axis]))
            panes += [(h0, side, (s1 - s0) / size[tuple(at)][axis]) for s0, s1, h0, h1 in part["panes"] if min(s1 - s0, h1 - h0) >= .6]
    rows, sills = [], []
    for p in sorted(panes):
        if not rows or p[0] - rows[-1][0][0] > 1.6:
            rows.append([])
        rows[-1].append(p)
    for row in rows:
        if len(row) >= 3 and len({p[1] for p in row}) >= 2 or max(p[2] for p in row) >= .5:
            sills.append(row[0][0])
    return sills


def storeys(sills, rows):
    """Heights of the floors in blocks: from the sills of doors one gets to, and from rows of windows half a metre over a floor."""
    groups = []
    for h in sorted(sills):
        if groups and h - groups[-1][-1] < 1.6:
            groups[-1].append(h)
        else:
            groups.append([h])
    doors = [float(np.median(q)) for q in groups]
    floors = []
    for h in sorted(doors + [r - .5 for r in rows if not any(abs(r - .5 - d) < 1.6 for d in doors)]):
        if not floors or h > floors[-1] + LEAST - 1:
            floors.append(max(int(np.rint(h)), floors[-1] + LEAST if floors else -BIG))
    return floors


class Well:
    """Room for stairs: `long` cells along t, `wide` along u. The hall is at u = -1. `n` flights turn back over each other."""

    def __init__(self, corner, along, side, heights):
        self.at, self.along, self.side, self.y = np.array(corner), np.array(along), np.array(side), heights
        self.rise = np.diff(heights)
        self.long, self.wide = int(self.rise.max()) + 4, 2 if len(self.rise) == 1 else 5

    def cell(self, t, u):
        return tuple((self.at + t * self.along + u * self.side).tolist())

    def box(self, grow=0):
        return [self.cell(t, u) for t in range(-grow, self.long + grow) for u in range(-grow, self.wide + grow)]

    def flight(self, i):
        """[(t, height of the feet)] up flight i, and its two lanes."""
        low, high = self.y[i], self.y[i + 1]
        line = [(t, min(max(low, low + t - 1), high)) for t in range(self.long)]
        return [(self.long - 1 - t if i % 2 else t, y) for t, y in line], ((3, 4) if i % 2 else (0, 1))

    def landing(self, k):
        """The end of the well where storey k is entered."""
        return (self.long - 2, self.long - 1) if k % 2 else (0, 1)

    def mouth(self, k):
        return [self.cell(t, -1) for t in self.landing(k)]

    def open(self, k):
        """Cells to walk on storey k, and those where there is no floor."""
        walk, hole = {self.cell(t, u) for t in self.landing(k) for u in range(self.wide)}, set()
        if k < len(self.rise):
            line, lanes = self.flight(k)
            walk |= {self.cell(t, u) for t, _ in line[:self.rise[k] + 2] for u in lanes}
        if k:
            line, lanes = self.flight(k - 1)
            walk |= {self.cell(t, u) for t, _ in line for u in lanes if t in self.landing(k)}
            walk |= {self.cell(t, u) for t, y in line if y == self.y[k] for u in lanes}
            hole = {self.cell(t, u) for t, y in line[1:] if self.y[k] > y >= self.y[k] - 3 for u in lanes}
        return walk, hole


class Inside:
    """One building. Cells are (row, column) of the shell's own box; heights are blocks of the site."""

    def __init__(self, ground, shell, full, base, lowest, up, number):
        g = self.g = ground
        self.shell, self.full, self.base, self.lowest, self.up, self.number = shell, full, base, lowest, up, number
        self.corner = np.array([shell.z0, shell.x0])
        z, x = (slice(a, a + n) for a, n in zip(self.corner, full.shape[1:]))
        self.block, self.air, self.soft, self.want = g.block[:, z, x], g.air[:, z, x], g.soft[z, x], g.want[z, x]
        self.touch, self.meet, self.ring, self.roof_over = g.touch[z, x], g.meet[z, x], g.ring[z, x], g.roof_over[z, x]
        lawn, n = ndimage.label(g.soft & (g.other == 0))
        self.lawn = (lawn == np.bincount(lawn[lawn > 0]).argmax())[z, x] if n else np.zeros(self.soft.shape, bool)
        flat = np.stack([ndimage.binary_erosion(v, np.ones((3, 3))) for v in full])
        self.hollow = ndimage.binary_erosion(full, np.ones((3, 3, 3)))
        self.low = flat & np.roll(flat, -1, 0)                # hollow also where the drawn walls begin at the floor
        self.doors, self.wells, self.rooms, self.stairs, self.taken = [], [], [], [], set()
        self.entry = collections.defaultdict(set)             # by storey: straight in from a door, where no wall is put

    # -- blocks ----------------------------------------------------------------
    def put(self, y, cell, name):
        self.block[y, cell[0], cell[1]] = self.g.id(M + name) if name else 0

    def there(self, cell):
        return 0 <= cell[0] < self.full.shape[1] and 0 <= cell[1] < self.full.shape[2]

    def site(self, cell, y):
        """A cell as [x, y, z] of the site."""
        return [int(cell[1] + self.corner[1]), int(y), int(cell[0] + self.corner[0])]

    # -- where there is floor --------------------------------------------------
    def region(self, y):
        """Where one can stand on a floor at y: hollow for two blocks, and not buried. A building's walls are drawn
        two metres or more below its ground floor, so where they go no deeper the hill begins."""
        deep = self.base & (self.lowest <= y) & ((self.want <= y + 1) | (self.lowest <= y - 2))
        inner = self.hollow[y] & self.hollow[y + 1] & self.full[y - 1] & ((self.want <= y + 1) | (self.lowest <= y - 2))
        return inner | self.low[y] & self.low[y + 1] & deep & self.full[y + 2]

    def lay_out(self):
        drawn = drawn_doors(self.shell)
        ways, sills = [], []
        for q, out, wide, sill, ground, material, what in drawn:
            r, c = np.floor((q + 1.5 * out - self.corner[::-1])[::-1]).astype(int)
            near = self.want[r, c] - self.up if self.there((r, c)) else sill
            sill = max(sill, near) if ground else sill
            ways.append((q, out, wide, sill, material, what))
            if abs(near - sill) <= 3:
                sills.append(sill)
        rows = window_rows(self.shell)
        if not sills:                                         # no door drawn: the floor is at the ground
            sills = [float(np.median(self.want[self.base])) - self.up]
            rows = [r for r in rows if r - .5 > sills[0] - 1]
        self.y = [f + self.up for f in storeys(sills, rows)]
        self.floor = [self.region(y) for y in self.y]
        # Only what a door leads into, and what is as large as a house. A silo or a shed of the same number stays shut.
        label, n = ndimage.label(np.any(self.floor, 0))
        size = np.bincount(label.ravel(), minlength=n + 1)
        size[0] = 0
        if not n or size.max() < 20:
            return False
        ways = sorted(ways, key=lambda w: -w[2])
        led = {int(k) for w in ways for k in np.unique(self.near(label, w)) if k and size[k] >= 20}
        inside = led | {k for k in range(1, n + 1) if size[k] >= HOUSE} or {int(size.argmax())}
        self.floor = [f & np.isin(label, list(inside)) for f in self.floor]
        self.shut = int(sum(size[k] >= 4 for k in range(1, n + 1) if k not in inside))
        self.rooms_wanted = len(self.y) >= 3
        self.floors()
        self.no_way = [w[5] for w in ways if not self.open_door(*w)]
        for k in inside:
            if not any((label[r - 4:r + 5, c - 4:c + 5] == k).any() for d in self.doors for r, c in d["at"]):
                self.assume(label == k)
            # What little there is below its lowest door is no storey: closed up.
            low = min((d["storey"] for d in self.doors if any((label[r - 4:r + 5, c - 4:c + 5] == k).any() for r, c in d["at"])), default=0)
            for s in range(low):
                for q in map(tuple, np.argwhere(self.floor[s] & (label == k))):
                    self.wall(self.y[s], q)
                self.floor[s] &= label != k
        return bool(self.doors)

    def near(self, label, way, reach=6):
        r, c = np.floor((way[0] - self.corner[::-1])[::-1]).astype(int)
        return label[max(r - reach, 0):r + reach + 1, max(c - reach, 0):c + reach + 1]

    def top(self, y, cell):
        """The first block over a floor."""
        while not self.block[y, cell[0], cell[1]]:
            y += 1
        return y

    def wall(self, y, cell):
        """Wall from a floor up to what is over it. The shell itself is never touched."""
        for h in range(y, self.top(y, cell)):
            self.put(h, cell, WALL)

    def floors(self):
        """Empty the storeys, lay their floors and shut off what is no part of them."""
        up, air = np.arange(len(self.block))[:, None, None], np.zeros_like(self.full)
        for s, (y, floor) in enumerate(zip(self.y, self.floor)):
            top = self.y[s + 1] - 1 if s + 1 < len(self.y) else len(self.block)
            air |= floor & (up >= y) & (up < top) & (self.hollow | self.low & (up < y + 2))
        self.block[air], self.empty = 0, air
        name = BOARDS if self.rooms_wanted else FLOOR
        for s, (y, floor) in enumerate(zip(self.y, self.floor)):
            under_ = self.hollow[y - 1] | (self.block[y - 1] == 0) | self.base & (self.lowest >= y - 1)
            over = self.hollow[y - 1] & self.floor[s - 1] if s else floor
            for q in np.argwhere(floor & under_ | over):
                self.put(y - 1, q, name)
        if self.rooms_wanted:                                 # an attic, shut
            for q in np.argwhere(self.floor[-1] & self.hollow[self.y[-1] + LEAST]):
                self.put(self.y[-1] + LEAST, q, WALL)
        for s, (y, floor) in enumerate(zip(self.y, self.floor)):
            # Hollow at this height and no floor: the hill, or under a low roof. A wall in front of it.
            for q in np.argwhere(ndimage.binary_dilation(floor, np.ones((3, 3))) & ~floor & self.hollow[y]):
                self.wall(y, q)

    # -- doors -------------------------------------------------------------------
    def leads_out(self, cell, y):
        """From the front of a door to open ground, over a deck at the same height if need be: the cells of ground."""
        seen, line = {cell}, collections.deque([(cell, 0)])
        while line:
            (r, c), n = line.popleft()
            if not self.there((r, c)) or (self.block[y:y + 2, r, c] > 0).any():
                continue
            if self.soft[r, c]:
                # Two doors too close together for a path that rises half a block at a time cannot both be met.
                others = np.argwhere(self.meet > -BIG)
                apart = np.abs(others - (r, c)).sum(1) if len(others) else np.zeros(0)
                if self.lawn[r, c] and abs(self.want[r, c] - y) <= 2.5 and (np.abs(self.meet[tuple(others.T)] - 2 * y) <= apart).all():
                    return r, c
                continue
            if n > 7 or self.block[y - 1, r, c] == 0:
                continue
            for a, b in SIDES:
                if (r + a, c + b) not in seen:
                    seen.add((r + a, c + b))
                    line.append(((r + a, c + b), n + 1))
        return None

    def fits(self, s, door, out):
        """A door in these cells, the way out being `out`: what to clear and where it leads, or None."""
        y, floor, clear, fronts = self.y[s], self.floor[s], [], []
        ways = ((-out[0], -out[1]), out)
        for i, cell in enumerate(door):
            if not self.there(cell) or not self.full[y, cell[0], cell[1]]:
                return None
            for k, (a, b) in enumerate(ways):
                for n in range(1, 5):
                    q = cell[0] + n * a, cell[1] + n * b
                    if not self.there(q):
                        return None
                    if k == 0 and floor[q]:
                        break
                    if k == 1 and not self.full[y:y + 2, q[0], q[1]].any():
                        fronts.append(q)
                        break
                    if k == 1 and floor[q] or n == 4:
                        return None
                    clear.append((q, k))
        cells = {q for q, _ in clear} | set(door)
        for q, k in clear + [(q, 2) for q in door]:           # what is cleared inside sees no sky, and outside no room
            for a, b in SIDES:
                n = q[0] + a, q[1] + b
                if n in cells or k == 2 and (a, b) in ways or not self.there(n):
                    continue
                wall = self.full[y:y + 2, n[0], n[1]]
                if k != 1 and not wall.all() or k == 1 and floor[n]:
                    return None
            if k == 0 and not self.full[y + 2, q[0], q[1]]:
                return None
        ends = [self.leads_out(q, y) for q in fronts]
        return None if None in ends else ([q for q, _ in clear], fronts, ends)

    def open_door(self, at, out, wide, sill, material, what, reach=3, assumed=False):
        """The place for a door nearest to where it is drawn, in the wall that is there."""
        s = int(np.abs(np.array(self.y) - self.up - sill).argmin())
        if abs(self.y[s] - self.up - sill) > 1.6:
            return False
        r, c = (at - self.corner[::-1])[::-1]
        best = None
        for n in (2, 1) if wide >= 1.5 else (1,):
            for a, b in SIDES:
                turn = a * out[1] + b * out[0]
                if turn < .5:
                    continue
                for off in range(-reach, reach + 1):
                    for deep in range(-3, 5):
                        first = np.array([r, c]) - (n - 1) / 2 * np.array([b != 0, a != 0]) + off * np.array([b != 0, a != 0]) + deep * np.array([a, b])
                        first = np.floor(first).astype(int)
                        door = [(int(first[0] + k * (b != 0)), int(first[1] + k * (a != 0))) for k in range(n)]
                        far = abs(off) + abs(deep) * .7 + (1 - turn)
                        if best and far >= best[0] or any(abs(p[0] - q[0]) + abs(p[1] - q[1]) < 2 for p in door for d in self.doors for q in d["at"]):
                            continue
                        found = self.fits(s, door, (a, b))
                        if found:
                            best = far, door, (a, b), found
            if best:
                break
        if not best:
            return False
        _, door, way, (clear, fronts, ends) = best
        y, wood = self.y[s], self.wood(material)
        for q in clear + door:
            self.put(y, q, None), self.put(y + 1, q, None)
            if not self.block[y - 1, q[0], q[1]]:
                self.put(y - 1, q, "smooth_stone")
        self.hang(door, y, (-way[0], -way[1]), wood)
        for q in ends:                                        # the ground there is level with the sill, and gets a path
            self.touch[q], self.meet[q], self.ring[q], self.want[q] = True, 2 * y, y, y
        self.under_canopy(fronts, y)
        inner = [(q[0] - k * way[0], q[1] - k * way[1]) for q in door for k in range(1, 6)]
        inner = {q for q in inner if self.there(q) and self.floor[s][q]}
        self.taken |= inner
        self.entry[s] |= inner
        self.doors.append(dict(at=door, storey=s, wide=len(door), what=what, assumed=assumed))
        return True

    def under_canopy(self, fronts, y):
        """Paths keep three blocks clear under a roof, and would dip before a door whose canopy is two over the sill.
        Two are enough to walk under: there the path may come in level."""
        line, seen = [(q, 0) for q in fronts], set(fronts)
        while line:
            q, n = line.pop(0)
            if n > 8 or not self.there(q) or self.roof_over[q] != y + 2:
                continue
            self.roof_over[q] = y + 3
            for a, b in SIDES:
                if (q[0] + a, q[1] + b) not in seen:
                    seen.add((q[0] + a, q[1] + b))
                    line.append(((q[0] + a, q[1] + b), n + 1))

    def wood(self, material):
        light = self.shell.blocks.light(material) if hasattr(self.shell.blocks, "light") else 128
        return "birch_door" if light > 150 else "spruce_door" if light > 75 else "dark_oak_door"

    def hang(self, cells, y, facing, name):
        """One leaf, or two that open like a pair. `facing` is the way one walks in, by (row, column)."""
        way = WAYS[facing[1], facing[0]]
        left = {"east": (-1, 0), "south": (0, 1), "west": (1, 0), "north": (0, -1)}[way]
        order = sorted(cells, key=lambda q: -(q[0] * left[0] + q[1] * left[1]))
        for k, q in enumerate(order):
            for half, dy in (("lower", 0), ("upper", 1)):
                self.put(y + dy, q, f"{name}[facing={way},half={half},hinge={'right' if k else 'left'},open=false,powered=false]")

    def assume(self, part):
        """No door is drawn to this part, or none can be reached: one in the wall nearest to a path, and not in a window."""
        edge, most = [], max((f & part).sum() for f in self.floor)
        for s, floor in enumerate(self.floor):
            here = floor & part
            if here.sum() < most / 2:                         # a corner of it under the hill
                continue
            for a, b in SIDES:                                # (a, b): the way in
                for r, c in np.argwhere(here & ~np.roll(here, (a, b), (0, 1))).tolist():
                    q = r - a, c - b
                    if self.there(q) and not self.glass(q):
                        edge.append((round(float(self.g.near_path(q[1] + self.corner[1], q[0] + self.corner[0])), 1), s, q, (-a, -b)))
        for _, s, q, (a, b) in sorted(edge):
            at = np.array([q[1] + .5, q[0] + .5]) + self.corner[::-1]
            if any(self.open_door(at, np.array([b, a], float), wide, self.y[s] - self.up, "", "none: assumed on the side nearest a path", 0, True) for wide in (2, 1)):
                return

    # -- stairs --------------------------------------------------------------------
    def glass(self, cell):
        return any("glass" in self.g.names[k] for y in self.y for k in self.block[y:y + 2, cell[0], cell[1]] if k)

    def room_for(self, well, first):
        """Does a well fit, from storey `first` up? Its cost: windows it hides and floor it takes. None if it does not."""
        box, rim = set(well.box()), set(well.box(1)) - set(well.box())
        for k in range(len(well.y)):
            f = self.floor[first + k]
            if not all(self.there(q) and f[q] for q in box) or not all(self.there(q) and f[q] and q not in self.taken for q in well.mouth(k)):
                return None
        if (box | rim) & self.taken:
            return None
        ways = self.floor[first] | self.floor[first + 1]
        return 3 * sum(self.glass(q) for q in rim if not ways[q]) + sum(bool(ways[q]) for q in rim)

    def dig(self, well, first, rail):
        """Build a well. Its walls take the place of floor; `rail`: on the top storey only a rail round the hole."""
        k0 = len(self.wells) + 1
        self.wells.append((well, first))
        for k, y in enumerate(well.y):
            s = first + k
            walk, hole = well.open(k)
            for q in set(well.box(1)) - walk - hole - set(well.mouth(k)):
                if not self.floor[s][q]:
                    continue
                if rail and k == len(well.rise):
                    near = any((q[0] + a, q[1] + b) in hole for a in (-1, 0, 1) for b in (-1, 0, 1))
                    if near:
                        self.rails.setdefault(y, set()).add(q)
                        self.floor[s][q] = False
                    continue
                self.wall(y, q)
                self.floor[s][q] = False
            for q in hole:
                self.put(y - 1, q, None)
                self.floor[s][q] = False
        for i, rise in enumerate(well.rise):
            line, lanes = well.flight(i)
            way = well.along * (-1 if i % 2 else 1)
            for n, (t, y) in enumerate(line):
                for u in lanes:
                    q = well.cell(t, u)
                    for h in range(3 if 1 <= n <= rise else 2):          # three clear blocks before each step
                        self.put(y + h, q, None)
                        self.air[y + h, q[0], q[1]] = True
                    if 2 <= n <= rise + 1:
                        self.floor[first + i][q] = False
                        for h in range(well.y[i], y - 1):
                            self.put(h, q, WALL)
                        self.put(y - 1, q, f"{STEP}[facing={WAYS[way[1], way[0]]},half=bottom,shape=straight,waterlogged=false]")
            path, second = ([self.site(well.cell(t, u), y) for t, y in line] for u in lanes)
            self.stairs.append(dict(
                id=f"{self.number} stair {k0}, {first + i + 1}>{first + i + 2}", option="wide", rise=int(rise), source_treads=0, invented=True,
                follows=[self.stairs[-1]["id"]] if i else [], blocks=2 * int(rise), width=2, path=path, second=second,
                middle=[[(a[0] + b[0] + 1) / 2, a[1], (a[2] + b[2] + 1) / 2] for a, b in zip(path, second)]))

    def spots(self, s, count):
        """All wells of `count` flights from storey s, and what each costs."""
        rows, cols = np.nonzero(self.floor[s])
        y = self.y[s:s + count + 1]
        for along in ((0, 1), (1, 0), (0, -1), (-1, 0)):
            for side in ((along[1], along[0]), (-along[1], -along[0])):
                for r, c in zip(rows.tolist(), cols.tolist()):
                    well = Well((r, c), along, side, y)
                    far = well.cell(well.long - 1, well.wide - 1)
                    if not self.there(far) or not self.floor[s][far] or not self.floor[s + 1][far]:
                        continue
                    cost = self.room_for(well, s)
                    if cost is not None:
                        yield cost, (r, c), along, side, well

    def climb(self):
        """A stair to each upper floor no stair leads to yet, wherever one fits and shuts nobody in."""
        for s in range(1, len(self.y)):
            label, n = ndimage.label(self.floor[s])
            for k in range(1, n + 1):
                here = label == k
                if here.sum() < 20 or any(first < s <= first + len(w.rise) and any(here[q] for q in w.mouth(s - first)) for w, first in self.wells):
                    continue
                for *_, well in sorted((v for v in self.spots(s - 1, 1) if here[v[4].cell(0, 0)]), key=lambda v: v[:4]):
                    whole = [ndimage.label(self.floor[j] & ~self.of(well))[1] - ndimage.label(self.floor[j])[1] for j in (s - 1, s)]
                    if max(whole) <= 0:
                        self.dig(well, s - 1, not self.rooms_wanted)
                        break

    def of(self, well):
        """Where a well and its walls stand, without its mouths."""
        mask = np.zeros(self.base.shape, bool)
        for q in set(well.box(1)) - set(well.mouth(0)) - set(well.mouth(1)):
            if self.there(q):
                mask[q] = True
        return mask

    # -- corridors and rooms -----------------------------------------------------------
    def wings(self):
        """[(along z?, first line of the corridor, from, to)]: two lines of floor as long as they come, with rooms on both sides."""
        left, out = max(self.floor, key=lambda f: f.sum()).copy(), []
        while True:
            best = (0,)
            for turned in (False, True):
                f = left.T if turned else left                # rows: across, columns: along
                for r in range(4, len(f) - 5):
                    both = f[r] & f[r + 1]
                    if both.sum() < 20:
                        continue
                    up, down = (np.logical_and.accumulate(v, 0).sum(0) for v in (f[:r][::-1], f[r + 2:]))
                    ok = both & (up + down <= 16) & (up + down >= 4)
                    label, n = ndimage.label(ok)
                    for k in range(1, n + 1):
                        t = np.flatnonzero(label == k)
                        value = (np.minimum(np.minimum(up, down) - 1, 3) + 2 * (np.maximum(up, down) >= 6))[t].clip(0).sum()
                        if len(t) >= 20 and value > best[0]:
                            best = value, turned, r, int(t[0]), int(t[-1])
            if best[0] <= 0:
                return out
            _, turned, r, a, b = best
            out.append((turned, r, a, b))
            (left.T if turned else left)[:, a:b + 1] = False

    def divide(self):
        """Walls along each corridor and between the rooms, one stairwell to a wing, a door to every room."""
        lines = [(np.zeros(self.base.shape, bool), np.zeros(self.base.shape, bool)) for _ in self.y]      # corridor, walls
        for turned, r, a, b in self.wings():
            cell = (lambda t, u: (t, u)) if turned else (lambda t, u: (u, t))                              # noqa: E731
            wells = self.well_beside(cell, r, a, b)
            whole = max(self.floor, key=lambda f: f.sum())
            for side, start in ((-1, r - 1), (1, r + 2)):
                depth = []
                for t in range(a, b + 1):
                    n = 0
                    while self.there(cell(t, start + side * n)) and whole[cell(t, start + side * n)]:
                        n += 1
                    depth.append(n)
                box = {t for w in wells for t, u in [(q if turned else q[::-1]) for q in w.box(1)] if (u - start) * side >= 0}
                cuts = self.cuts(cell, a, b, start, side, depth, box)
                for s, floor in enumerate(self.floor):
                    for i, t in enumerate(range(a, b + 1)):
                        wall = [start] if depth[i] >= 3 else []
                        wall += [start + side * n for n in range(depth[i])] if t in cuts else []
                        for u in wall:
                            if floor[cell(t, u)] and not any(cell(t, u) in w.mouth(k) for w in wells for k in range(len(w.y)) if self.y[s] == w.y[k]):
                                lines[s][1][cell(t, u)] = True
            for s in range(len(self.y)):
                for t in range(a, b + 1):
                    lines[s][0][cell(t, r)] = lines[s][0][cell(t, r + 1)] = True
        for s, (corridor, walls) in enumerate(lines):
            walls &= self.floor[s]
            for q in self.entry[s]:
                walls[q] = False
            for q in map(tuple, np.argwhere(walls)):
                self.wall(self.y[s], q)
            self.floor[s] &= ~walls
            self.hang_rooms(s, corridor & self.floor[s], walls)

    def well_beside(self, cell, r, a, b):
        """The stairs of a wing: from its lowest floor to its highest, beside the corridor, where they hide the fewest windows."""
        best = None
        for t in range(a + 1, b):
            for side, start in ((-1, r - 1), (1, r + 2)):
                for first in range(len(self.y) - 1):
                    if not self.floor[first][cell(t, r)]:
                        continue
                    corner, along = np.array(cell(t, start + side)), np.array(cell(1, 0))
                    well = Well(corner, along, side * np.array(cell(0, 1)), self.y[first:])
                    cost = self.room_for(well, first) if t + well.long < b else None
                    if cost is not None and (best is None or cost + abs(t - (a + b) / 2) / 50 < best[0]):
                        best = cost + abs(t - (a + b) / 2) / 50, well, first
                    break
        if best:
            self.dig(best[1], best[2], False)
        return [best[1]] if best else []

    def cuts(self, cell, a, b, start, side, depth, box):
        """Where the walls between rooms go: every five blocks or so, at a step in the outside wall and not behind a window."""
        def cost(t):
            d = depth[t - a]
            if any(cell(t, start + side * n) in self.taken for n in range(d)):
                return 99
            end = cell(t, start + side * d)
            step = 0 < t - a < b - a and (depth[t - a - 1] != d or depth[t - a + 1] != d)
            return 3 * self.glass(end) - step
        cuts, run = set(), []
        shallow = [depth[t - a] < 3 for t in range(a, b + 1)]
        cuts |= {t for t in range(a, b + 1) if not shallow[t - a] and any(a <= t + n <= b and shallow[t + n - a] and t + n not in box for n in (-1, 1))}
        over = np.any(self.floor, 0)
        for t, n in ((a, -1), (b, 1)):                        # the wing goes on into another part of the house
            if any(self.there(cell(t + n, start + side * k)) and over[cell(t + n, start + side * k)] for k in range(depth[t - a])):
                cuts.add(t)
        for t in range(a, b + 2):
            if t <= b and t not in cuts and t not in box and not shallow[t - a]:
                run.append(t)
                continue
            if len(run) > 7:                                  # the cheapest row of cuts that leaves rooms of three to seven
                best = {run[0] - 1: (0, ())}
                for c in run + [run[-1] + 1]:
                    ways = [(v[0] + (0 if c > run[-1] else cost(c)) + abs(c - p - 6) * .7, v[1] + (c,)) for p, v in best.items() if 4 <= c - p <= 8]
                    if ways:
                        best[c] = min(ways)
                cuts |= set(best.get(run[-1] + 1, (0, ()))[1][:-1])
            run = []
        return cuts

    def hang_rooms(self, s, corridor, walls):
        """As many doors as join every room and corridor of a storey, and no more: a room's is on the corridor if it lies
        on one, and as near to its middle as may be. What is too small for a room is wall."""
        y, floor = self.y[s], self.floor[s]
        label, n = ndimage.label(floor)
        kept = {int(label[q]) for w, first in self.wells if first <= s < first + len(w.y) for q in w.mouth(s - first)}
        for k in range(1, n + 1):
            here = label == k
            if here.sum() < 4 and k not in kept and not (here & corridor).any() and not any(here[q] for q in self.taken):
                for q in map(tuple, np.argwhere(here)):
                    self.wall(y, q)
                floor[here] = False
        label, n = ndimage.label(floor)
        halls = set(np.unique(label[corridor & floor]).tolist())
        middle = {k: np.argwhere(label == k).mean(0) for k in range(1, n + 1)}
        ways, root = [], list(range(n + 1))
        for w in map(tuple, np.argwhere(walls)):
            for a, b in SIDES:
                p, q = (w[0] - a, w[1] - b), (w[0] + a, w[1] + b)          # from p into q
                beside = (w[0] - b, w[1] - a), (w[0] + b, w[1] + a)
                if all(self.there(v) for v in (p, q, *beside)) and floor[p] and floor[q] and label[p] != label[q] and not any(floor[v] for v in beside):
                    ways.append((label[p] not in halls, label[q] in halls, round(float(np.hypot(*(q - middle[label[q]]))), 3), w, (a, b), int(label[p]), int(label[q])))

        def top(k):
            while root[k] != k:
                k = root[k]
            return k
        for *_, w, way, p, q in sorted(ways):
            if top(p) != top(q):
                root[top(p)] = top(q)
                self.hang([w], y, way, "spruce_door")
                self.doors.append(dict(at=[w], storey=s, wide=1, inner=True))
                floor[w], walls[w] = True, False

    # -- what is left of it ----------------------------------------------------------------
    def name(self):
        """The rooms and halls one gets to, storey by storey, each with its cells."""
        labels, seen = [], set()
        for s, floor in enumerate(self.floor):
            f = floor.copy()
            for d in self.doors:
                if d.get("inner") and d["storey"] == s:
                    f[d["at"][0]] = False
            labels.append(ndimage.label(f)[0])
        link = collections.defaultdict(set)
        def near(s, q):
            return {(s, int(labels[s][q[0] + a, q[1] + b])) for a, b in SIDES if labels[s][q[0] + a, q[1] + b]}
        for d in self.doors:
            ends = set().union(*(near(d["storey"], q) for q in d["at"]))
            if d.get("inner"):
                for e in ends:
                    link[e] |= ends
            else:
                seen |= ends
        for w, first in self.wells:
            mouths = [(first + k, int(labels[first + k][w.mouth(k)[0]])) for k in range(len(w.y))]
            for e in mouths:
                link[e] |= set(mouths)
        line = list(seen)
        while line:
            for e in link[line.pop()] - seen:
                seen.add(e)
                line.append(e)
        self.lost = 0
        for s, label in enumerate(labels):
            count = 0
            for k in range(1, label.max() + 1):
                cells = np.argwhere(label == k)
                if (s, k) not in seen:
                    self.lost += len(cells)
                    continue
                count += 1
                self.rooms.append(dict(number=f"{self.number}-{s + 1}{count:02d}", storey=str(s + 1), use="other" if len(cells) < 60 else "hall",
                                       cells=[self.site(q, self.y[s]) for q in cells.tolist()]))

    def lamps(self, every=5):
        """A lantern under the ceiling as in the other buildings, on a bar where that is high. Where a storey is
        only two blocks clear a lantern would hang in the way: there a panel is lit, in the ceiling or in the floor."""
        for r in self.rooms:
            y = self.y[int(r["storey"]) - 1]
            cells = [(z - int(self.corner[0]), x - int(self.corner[1])) for x, _, z in r["cells"]]
            free = [q for q in cells if not self.air[y:y + 3, q[0], q[1]].any()]
            some = [q for q in free if (q[0] + self.corner[0]) % every == 0 and (q[1] + self.corner[1]) % every == 0]
            middle = np.mean(cells, 0)
            for q in some or sorted(free, key=lambda q: (np.hypot(*(q - middle)), q))[:1]:
                top = self.top(y, q)
                if top - y < 3:
                    self.put(top if self.hollow[top][q] else y - 1, q, PANEL)
                    continue
                hang = min(top - 1, y + 5)
                self.put(hang, q, under.LANTERN)
                for h in range(hang + 1, top):
                    self.put(h, q, under.bars((0, 0, 0), (), "iron_bars"))

    def build(self):
        """What there is now, for the audit and the walkers; None where nothing could be made."""
        if not self.lay_out():
            return None
        self.rails = {}
        if self.rooms_wanted:
            self.divide()
        self.climb()
        for y, posts in self.rails.items():
            have = {(q[1], y, q[0]) for q in posts}
            for q in posts:
                self.put(y, q, under.bars((q[1], y, q[0]), have, "iron_bars"))
        self.name()
        self.lamps()
        self.air |= self.empty                                # no leaves of the trees outside
        doors = [d for d in self.doors if not d.get("inner")]
        report = dict(invented="everything inside", storeys=len(self.y), feet=[int(y) for y in self.y], rooms=len(self.rooms), stairs=len(self.stairs),
                      doors=[dict(at=self.site(d["at"][0], self.y[d["storey"]]), wide=d["wide"], drawn_as=d["what"], **({"assumed": True} if d["assumed"] else {}))
                             for d in doors], inner_doors=len(self.doors) - len(doors), doors_that_stay_shut=self.no_way, parts_that_stay_shut=self.shut)
        report.update({"cells_nobody_gets_to": self.lost} if self.lost else {})
        return dict(number=self.number, rooms=self.rooms, stairs=self.stairs, report=report,
                    doors=[[self.site(q, self.y[d["storey"]]) for q in d["at"]] for d in self.doors])
