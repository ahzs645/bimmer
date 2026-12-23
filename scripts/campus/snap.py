#!/usr/bin/env python3
"""Stage 3: give every wall one block line.

A straightened wall is 150-250 mm thick and sits anywhere between two grid
lines. Voxelising it directly rounds each piece on its own: walls step sideways
along their length, a 1.5 m corridor closes, the same shaft lands on different
blocks on each floor.

Here each straight run of wall is one integer unknown, and one linear program
per axis places all of them on all storeys together (difference constraints,
as in VLSI compaction; the matrix is totally unimodular, so the LP answer is
already whole numbers):

* walls with a passable space between them keep at least one clear block;
* walls that line up -- along a corridor, or one storey above another -- stay
  lined up unless a clear block has to be bought;
* otherwise, move as little as possible, longest walls first.

Everything that is not a wall follows its walls through `Layer.settle`.
"""
from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field

import numpy as np
import scipy.sparse as sp
import shapely as sh
from scipy import ndimage
from scipy.interpolate import LinearNDInterpolator, NearestNDInterpolator
from scipy.optimize import linprog

PX = 8          # raster pixels per block
THICK = 1.3     # blocks; more than this both ways is mass, not a wall
LEAN = 1.0      # a run whose middle drifts more than this is a diagonal
PASSABLE = 0.55 # metres of clear width a person can use
STALL = 1.8     # metres; partitions nearer than this to the next wall are left out
HALL = 1.45     # metres; a hallway of this width or more gets two blocks
# What a gap is worth: open at all, two clear blocks in a hallway, and in rooms the width they have.
PRICE = dict(open=200.0, hall=70.0, room=12.0)


@dataclass
class Run:
    axis: int                 # 0: runs along z at some x. 1: along x at some z.
    centre: float             # block coordinate across
    a: float                  # extent along
    b: float
    thick: float
    layer: int
    glass: bool = False
    line: int | None = None   # solved block index across
    cells: list = field(default_factory=list)


@dataclass
class Layer:
    key: tuple                # (storey, which) -- the gallery is its own layer
    levels: list              # slab heights in mm
    parts: dict               # mapped geometry, block coordinates
    runs: list = field(default_factory=list)
    mass: np.ndarray | None = None
    lean: list = field(default_factory=list)   # diagonal/curved wall cells
    index: list = field(default_factory=list)  # per axis, run id under each pixel
    stalls: int = 0                            # partitions left out
    shift: object = None

    def settle(self, pts):
        """Block coordinates before snapping -> after, following nearby walls."""
        pts = np.asarray(pts, float)
        return pts if self.shift is None else pts + self.shift(pts)


class Settle:
    """How far the snapped walls around a point moved."""

    def __init__(self, fields):
        self.fields = fields

    def __call__(self, p):
        out = []
        for lin, near in self.fields:
            v = lin(p)
            out.append(np.where(np.isnan(v), near(p), v))
        return np.stack(out, -1)


def raster(polys, shape):
    """Cover mask at PX pixels per block, sampled at pixel centres."""
    from PIL import Image, ImageDraw
    h, w = shape[0] * PX, shape[1] * PX
    img = Image.new("L", (w, h))
    for p in polys:
        for g in sh.get_parts(p):
            if g.geom_type != "Polygon" or g.is_empty:
                continue
            x0, z0, x1, z1 = (np.array(g.bounds) * PX).round().astype(int)
            x0, z0 = x0 - 1, z0 - 1
            size = (x1 - x0 + 2, z1 - z0 + 2)
            part = Image.new("L", size)
            d = ImageDraw.Draw(part)
            for ring, v in [(g.exterior, 255)] + [(r, 0) for r in g.interiors]:
                xy = np.asarray(ring.coords)[:, :2] * PX - [x0 + .5, z0 + .5]
                d.polygon([tuple(q) for q in xy], fill=v, outline=255)   # keep the thinnest partition
            img.paste(255, (x0, z0), part)
    return np.asarray(img, bool)


def run_lengths(mask, axis):
    """Length and middle of the straight run through each set pixel."""
    m = mask if axis == 1 else mask.T
    n = m.shape[1]
    pos = np.arange(n)
    start = np.where(m & ~np.pad(m, ((0, 0), (1, 0)))[:, :-1], pos, -1)
    start = np.maximum.accumulate(start, axis=1)
    end = np.where(m & ~np.pad(m, ((0, 0), (0, 1)))[:, 1:], pos, n + 1)
    end = np.minimum.accumulate(end[:, ::-1], axis=1)[:, ::-1]
    length = np.where(m, end - start + 1, 0)
    middle = np.where(m, (start + end + 1) / 2, 0)
    return (length, middle) if axis == 1 else (length.T, middle.T)


def find_runs(layer, number, shape):
    """Split a layer's walls into straight runs, diagonals and solid mass."""
    walls = layer.parts["walls"] + layer.parts["glass"]
    mask = raster(walls + layer.parts["doors"], shape)
    glass = raster(layer.parts["glass"], shape)
    lx, mx = run_lengths(mask, 1)
    lz, mz = run_lengths(mask, 0)
    fat = mask & (np.minimum(lx, lz) > THICK * PX)
    cover = fat.reshape(shape[0], PX, shape[1], PX).mean((1, 3))
    layer.mass = cover > 0.5
    layer.index = []
    for axis, (across, along, mid) in enumerate(((lx, lz, mx), (lz, lx, mz))):
        pick = mask & ~fat & (along >= across)
        comp, n = ndimage.label(pick, np.ones((3, 3)))
        where = np.full(comp.shape, -1, np.int32)
        for k, box in enumerate(ndimage.find_objects(comp), 1):
            here = comp[box] == k
            r, c = np.nonzero(here)
            r, c = r + box[0].start, c + box[1].start
            t = (r if axis == 0 else c)
            length = t.max() - t.min() + 1
            if length < 0.35 * PX:
                continue
            m = mid[r, c] / PX
            u, first = np.unique(t, return_index=True)
            line = m[first]
            lo, hi = np.percentile(line, [4, 96])
            if hi - lo > LEAN and length > 1.5 * PX:
                see = glass[r[first], c[first]]
                layer.lean.append((axis, u / PX, line, see))
                where[r, c] = -2 - len(layer.lean) + 1
                continue
            run = Run(axis, float(np.median(line)), t.min() / PX, (t.max() + 1) / PX,
                      float(np.median(across[r, c])) / PX, number,
                      bool(glass[r, c].mean() > 0.5))
            where[r, c] = len(layer.runs)
            layer.runs.append(run)
        layer.index.append(where)
    return thin_stalls(layer, mask)


def thin_stalls(layer, mask):
    """Leave out washroom and shower partitions that stand closer than a block of wall and a
    block of room allow. One stall a metre wide would push the whole wing along by another."""
    def ends_free(r):
        n = 0
        for t in (r.a - 0.3, r.b + 0.3):
            z, x = (t, r.centre) if r.axis == 0 else (r.centre, t)
            z, x = int(z * PX), int(x * PX)
            n += not mask[max(z - 1, 0):z + 2, max(x - 1, 0):x + 2].any()
        return n
    gone = set()
    for axis in (0, 1):
        runs = sorted((r.centre, i) for i, r in enumerate(layer.runs) if r.axis == axis)
        stall = {i for _, i in runs if layer.runs[i].b - layer.runs[i].a < 2.6 and layer.runs[i].thick < 0.3 and ends_free(layer.runs[i])}
        for k, (at, i) in enumerate(runs):
            r = layer.runs[i]
            if i in stall and any(
                    j not in gone and (j not in stall or c < at) and 0.45 < abs(c - at) < STALL
                    and min(r.b, layer.runs[j].b) - max(r.a, layer.runs[j].a) > 0.5 * (r.b - r.a) for c, j in runs if j != i):
                gone.add(i)
    keep = [i for i in range(len(layer.runs)) if i not in gone]
    new = np.full(len(layer.runs) + 1, -1, np.int32)
    new[keep] = np.arange(len(keep))
    layer.runs = [layer.runs[i] for i in keep]
    layer.index = [np.where(w >= 0, new[np.maximum(w, 0)], w) for w in layer.index]
    layer.stalls = len(gone)
    return layer


def flanks(runs, axis, wells):
    """The two walls either side of each stairwell, and how far apart a stair needs them."""
    for layer, box, want in wells:
        lo, hi, a, b = box[axis], box[axis + 2], box[1 - axis], box[3 - axis]
        side = [[], []]
        for i, r in enumerate(runs):
            if r.layer == layer and min(b, r.b) - max(a, r.a) > min(1.0, 0.4 * (b - a)):
                if lo - 1.2 < r.centre < lo + 0.5:
                    side[0].append((-r.centre, i))
                elif hi - 0.5 < r.centre < hi + 1.2:
                    side[1].append((r.centre, i))
        if all(side) and want[axis]:
            yield min(side[0])[1], min(side[1])[1], want[axis] + 1, 1.0


def solve_axis(runs, scale, before=None, wells=(), halls=()):
    """Place all runs of one axis. Returns their lines and how many gaps gave way.

    `before` gives the line a run had in the last build (NaN: a new run). Such a
    run aims for that line instead of its own middle, and leaves it only for a
    price no alignment pays, so walls the source did not touch stay put.
    """
    n = len(runs)
    c = np.array([r.centre for r in runs]) - 0.5
    a, b = np.array([r.a for r in runs]), np.array([r.b for r in runs])
    layer = np.array([r.layer for r in runs])
    thick = np.array([r.thick for r in runs])
    size = b - a
    order = np.argsort(c)
    gap, same, wide = [], [], []
    along = lambda i, j, k: sh.points(*(np.full(5, k), t)[::1 if runs[0].axis == 0 else -1]) if len(  # noqa: E731
        t := np.linspace(max(a[i], a[j]), min(b[i], b[j]), 7)[1:-1]) else None
    for ii, i in enumerate(order):
        open_ = np.ones(int(np.ceil(size[i] * 2)) + 1, bool)
        for j in order[ii + 1:]:
            d = c[j] - c[i]
            if d > 9:
                break
            lap = min(b[i], b[j]) - max(a[i], a[j])
            if layer[i] == layer[j]:
                if lap > 0.4:
                    s = slice(int((max(a[i], a[j]) - a[i]) * 2), int((min(b[i], b[j]) - a[i]) * 2) + 1)
                    if not open_[s].any():
                        continue       # another wall already stands between them
                    open_[s] = False
                    clear = d - (thick[i] + thick[j]) / 2
                    if d < 0.45:
                        same.append((i, j, 3 * lap))
                    else:
                        gap.append((i, j, 2 if clear > PASSABLE * scale else 1, lap))
                        middle = along(i, j, (c[i] + c[j]) / 2 + 0.5)
                        if len(halls) and clear > HALL * scale and sh.contains(halls[layer[i]], middle).mean() > 0.5:
                            wide.append((i, j, 3, PRICE["hall"]))
                        elif clear > 2.3 * scale:
                            wide.append((i, j, 3, PRICE["room"]))
                elif d < 0.5 and lap > -1.5:                  # one wall, interrupted by a door or a column
                    same.append((i, j, 5.0 * min(size[i], size[j], 6)))
                elif d < 0.35 and lap > -8:
                    same.append((i, j, 1.5 * min(size[i], size[j], 6)))
            elif d < 0.45 and lap > 0.5:
                same.append((i, j, 1.0 * min(lap, 10)))
    gap += flanks(runs, runs[0].axis, wells) if n else []
    dear = np.r_[np.full(len(gap), PRICE["open"]), [v[3] for v in wide]]
    first = len(gap)
    gap += wide
    # x = floor + p + u - v: convex, with breakpoints only at whole numbers.
    aim, w = c.copy(), np.sqrt(size + 0.5)
    known = np.zeros(n, bool) if before is None else ~np.isnan(before)
    if known.any():
        aim[known] = before[known]
        w[known] = w[known] * 20
    base = np.floor(aim)
    s = (np.abs(base + 1 - aim) - np.abs(base - aim))
    ng, ns = len(gap), len(same)
    gi, gj, gk, gl = (np.array(v) for v in zip(*gap))
    si, sj, sw = (np.array(v) for v in zip(*same))
    N = 3 * n + ng + 2 * ns
    cost = np.r_[w * s, w * 1.0 + 0.2, w * 1.0 + 0.2, dear, sw, sw]
    def pos(i, rows, sign, m):
        r = np.tile(rows, 3)
        return sp.csr_matrix((np.r_[np.full(len(i), sign), np.full(len(i), sign), np.full(len(i), -sign)],
                              (r, np.r_[i, n + i, 2 * n + i])), (m, N))
    rows = np.arange(ng)
    A = pos(gi, rows, 1.0, ng) + pos(gj, rows, -1.0, ng) \
        + sp.csr_matrix((np.full(ng, -1.0), (rows, 3 * n + rows)), (ng, N))
    ub = -(gk + base[gi] - base[gj])
    rows = np.arange(ns)
    E = pos(sj, rows, 1.0, ns) + pos(si, rows, -1.0, ns) + sp.csr_matrix(
        (np.r_[np.full(ns, -1.0), np.full(ns, 1.0)],
         (np.r_[rows, rows], np.r_[3 * n + ng + rows, 3 * n + ng + ns + rows])), (ns, N))
    eq = base[si] - base[sj]
    bounds = np.zeros((N, 2)); bounds[:, 1] = np.inf; bounds[:n, 1] = 1
    out = linprog(cost, A, ub, E, eq, bounds, method="highs-ds")
    if out.status:
        raise RuntimeError(out.message)
    x = base + out.x[:n] + out.x[n:2 * n] - out.x[2 * n:3 * n]
    line = np.rint(x).astype(int)
    if np.abs(x - line).max() > 1e-4:
        raise RuntimeError("wall lines did not come out whole")
    broke = (line[gj] - line[gi] < gk)[:first]
    thin = (line[gj] - line[gi] < gk)[first:] & (dear[first:] == PRICE["hall"])
    return line, dict(walls=n, new_walls=int((~known).sum()), rerouted=int((line != aim)[known].sum()), gaps=ng, aligned=ns, squeezed=int(broke.sum()), halls=int((dear == PRICE["hall"]).sum()), halls_one_wide=int(thin.sum()),
                      moved=np.abs(line - c), max_moved=float(np.abs(line - c).max()))


def wall_cells(layer, shape):
    """Rasterise the solved lines: {(row, col): glass?} on the block grid."""
    out = {}
    byaxis = ([r for r in layer.runs if r.axis == 0], [r for r in layer.runs if r.axis == 1])

    def end(run, t, others):
        """An end that met a cross wall still meets it, wherever that went."""
        best, far = None, 0.75
        for o in others:
            if o.a - 0.6 <= run.centre <= o.b + 0.6 and abs(o.centre - t) < far + o.thick / 2:
                best, far = o, abs(o.centre - t)
        return None if best is None else best.line

    for run in layer.runs:
        others = byaxis[1 - run.axis]
        a, b = end(run, run.a, others), end(run, run.b, others)
        at = np.full((2, 2), run.centre + 0.0)
        at[:, 1 - run.axis] = run.a + .02, run.b - .02
        free = np.floor(layer.settle(at)[:, 1 - run.axis]).astype(int)
        a, b = free[0] if a is None else a, free[1] if b is None else b
        for t in range(min(a, b), max(a, b) + 1):
            cell = (t, run.line) if run.axis == 0 else (run.line, t)
            if 0 <= cell[0] < shape[0] and 0 <= cell[1] < shape[1]:
                run.cells.append(cell)
                out[cell] = out.get(cell, True) and run.glass
    for axis, t, line, see in layer.lean:
        pts = np.c_[line, t] if axis == 0 else np.c_[t, line]
        cells = np.floor(layer.settle(pts)).astype(int)[:, ::-1]
        last = None
        for (r, c), g in zip(map(tuple, cells), see):
            steps = [(r, c)]
            if last and abs(last[0] - r) == 1 and abs(last[1] - c) == 1:
                steps.insert(0, (last[0], c))      # no diagonal leaks
            for cell in steps:
                if 0 <= cell[0] < shape[0] and 0 <= cell[1] < shape[1]:
                    out[cell] = out.get(cell, True) and bool(g)
            last = (r, c)
    for cell in zip(*np.nonzero(layer.mass)):
        out[tuple(int(v) for v in cell)] = False
    return out


def snap(layers, shape, scale=1.0, before=None, wells=()):
    with ProcessPoolExecutor() as pool:
        layers[:] = pool.map(find_runs, layers, range(len(layers)), [shape] * len(layers))
    report = {}
    halls = [sh.union_all([sh.make_valid(p) for _, kind, p in getattr(l, "slabs", ()) if kind == "walkway"]) for l in layers]
    for h in halls:
        sh.prepare(h)
    for axis, name in enumerate("xz"):
        runs = [r for layer in layers for r in layer.runs if r.axis == axis]
        old = None if before is None else before.lines(runs, ["-".join(l.key) for l in layers])
        line, report[name] = solve_axis(runs, scale, old, wells, halls)
        for r, v in zip(runs, line):
            r.line = int(v)
    for layer in layers:
        fields = []
        for axis in (0, 1):
            pts, val = [], []
            for r in layer.runs:
                if r.axis == axis:
                    t = np.arange(r.a, r.b + 1, 1.5)
                    pts.append(np.c_[np.full(len(t), r.centre), t][:, ::1 if axis == 0 else -1])
                    val.append(np.full(len(t), r.line + 0.5 - r.centre))
            pts, val = np.concatenate(pts), np.concatenate(val)
            pts, first = np.unique(pts, axis=0, return_index=True)
            fields.append((LinearNDInterpolator(pts, val[first]),
                           NearestNDInterpolator(pts, val[first])))

        layer.shift = Settle(fields)
    return report
