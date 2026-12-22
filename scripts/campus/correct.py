#!/usr/bin/env python3
"""Stage 2: straighten the plan without tearing it.

The campus is built on several axis systems (two families 32 degrees apart,
plus a few smaller ones). A voxel world has one. Two things have to happen, in
this order, and both on the *vectors*:

1. **Straighten** (`straighten`). Every place gets the rotation that puts its
   own walls on the grid. Rotating wings as rigid pieces tears the joints
   (RECTIFY.md: 27 walls still clipping, corridors re-stitched by hand), and
   blending the displacements smears them. Here the rotation is prescribed and
   the *positions are solved for*: one least-squares system asks every edge of
   a fine lattice to equal its rotated self. Inside a wing all rotations agree,
   so it moves rigidly; the disagreement is pushed to where it is cheap --
   open ground first, then lobbies. The result is one continuous map shared by
   every storey, so stair cores and shafts stay stacked by construction.

2. **Level** (`levels`). Slab heights go to whole blocks, monotonically, with
   enough room between any two slabs that overlap to stand up.

Snapping walls to block lines needs the walls, and lives in `snap.py`.
"""
from __future__ import annotations

import collections
import math

import numpy as np
import scipy.sparse as sp
import scipy.sparse.linalg as spla
import shapely as sh
from scipy import ndimage

from layout import grain

STEP = 1.5      # lattice pitch, metres
MARGIN = 45.0   # open ground carried along around the buildings


def wall_segments(plan, shortest=0.7):
    """Long straight wall edges: (midpoint, angle mod 90, length)."""
    out = []
    for s in plan["storeys"].values():
        for _, p in s["walls"] + s["glass"]:
            for ring in [p.exterior, *p.interiors]:
                xy = np.asarray(ring.coords)
                d = np.diff(xy, axis=0)
                length = np.hypot(*d.T)
                keep = length > shortest
                mid = (xy[:-1] + xy[1:]) / 2
                ang = np.degrees(np.arctan2(d[:, 1], d[:, 0])) % 90
                out.append(np.c_[mid[keep], ang[keep], length[keep]])
    return np.concatenate(out)


def fold(a):
    """An angle modulo a quarter turn, in [-45, 45)."""
    return (np.asarray(a) + 45) % 90 - 45


def axis_families(seg, least=0.02):
    """The building's axis systems, by wall length, in degrees mod 90."""
    hist = np.bincount((seg[:, 2] * 2).astype(int) % 180, seg[:, 3], minlength=180)
    smooth = ndimage.gaussian_filter1d(hist, 1.5, mode="wrap")
    peaks = []
    left = smooth.copy()
    while True:
        i = int(left.argmax())
        near = np.abs((np.arange(180) - i + 90) % 180 - 90) <= 5
        share = hist[near].sum() / hist.sum()
        if left[i] <= 0 or share < least:
            break
        around = seg[np.abs(fold(seg[:, 2] - i / 2)) < 2.5]
        exact = i / 2 + np.average(fold(around[:, 2] - i / 2), weights=around[:, 3])
        if all(abs(fold(exact - p)) > 5 for p, _ in peaks):        # not the shoulder of one we have
            peaks.append((float(exact % 90), float(share)))
        left[near] = 0
    return peaks


class Map:
    """A continuous plan map sampled on a lattice, with its inverse."""

    def __init__(self, x0, z0, step, X, Z, angle, inside):
        self.x0, self.z0, self.step = x0, z0, step
        self.X, self.Z = X, Z              # [row(z), col(x)] block coordinates
        self.angle, self.inside = angle, inside

    def _uv(self, pts):
        pts = np.asarray(pts, float)
        return (pts[..., 0] - self.x0) / self.step, (pts[..., 1] - self.z0) / self.step

    def forward(self, pts):
        u, v = self._uv(pts)
        c = np.stack([np.ravel(v), np.ravel(u)])
        out = [ndimage.map_coordinates(g, c, order=1, mode="nearest") for g in (self.X, self.Z)]
        return np.stack(out, -1).reshape(np.shape(u) + (2,))

    def shape(self, geom, most=1.0):
        """A geometry carried through the map, bending where the map bends."""
        if geom.is_empty:
            return geom
        moved = sh.transform(sh.segmentize(geom, most), lambda p: self.forward(p))
        return moved if moved.is_valid else sh.make_valid(moved)

    def inverse_grid(self, w, h):
        """Source x, z for the centre of every block column (nan outside)."""
        from scipy.interpolate import LinearNDInterpolator
        rows, cols = np.indices(self.X.shape)
        src = np.c_[self.x0 + cols.ravel() * self.step, self.z0 + rows.ravel() * self.step]
        f = LinearNDInterpolator(np.c_[self.X.ravel(), self.Z.ravel()], src)
        gx, gz = np.meshgrid(np.arange(w) + 0.5, np.arange(h) + 0.5)
        return f(gx, gz)

    def stretch(self):
        """Per lattice cell: area ratio against a rigid move, and shear."""
        du = np.stack([np.diff(self.X, axis=1)[:-1], np.diff(self.Z, axis=1)[:-1]]) / self.step
        dv = np.stack([np.diff(self.X, axis=0)[:, :-1], np.diff(self.Z, axis=0)[:, :-1]]) / self.step
        return du[0] * dv[1] - du[1] * dv[0], np.hypot(*du), np.hypot(*dv)


def straighten(plan, scale=1.0, reach=5.0, weights=(1.0, 0.03, 0.002), passes=14, before=None):
    """Solve the straightening map. `scale` is blocks per metre.

    `before` is the layout of the last build (layout.py). If the campus still
    stands on the ground it covers, its map is used as it is. If the campus has
    grown, the map is solved again with every old place held where it was.
    """
    seg = wall_segments(plan)
    families = axis_families(seg)
    base = float(fold(families[0][0]))     # the smallest turn, so north stays up
    footprint = sh.union_all([p for s in plan["storeys"].values()
                              for _, _, p in s["slabs"]]).buffer(1.0)
    x0, z0, x1, z1 = footprint.bounds
    x0, z0 = x0 - MARGIN, z0 - MARGIN
    nx = int((x1 + MARGIN - x0) / STEP) + 2
    nz = int((z1 + MARGIN - z0) / STEP) + 2
    gx, gz = x0 + np.arange(nx) * STEP, z0 + np.arange(nz) * STEP
    cx, cz = np.meshgrid(gx[:-1] + STEP / 2, gz[:-1] + STEP / 2)
    inside = sh.contains_xy(footprint, cx, cz)
    if before is not None and before.map.scale != scale:
        before = None
    if before is not None:
        m = before.map
        j = np.floor((cx - m.x0) / STEP).astype(int)
        i = np.floor((cz - m.z0) / STEP).astype(int)
        on = (i >= 0) & (j >= 0) & (i < m.inside.shape[0]) & (j < m.inside.shape[1])
        stood = np.zeros_like(inside)
        stood[on] = m.inside[i[on], j[on]]
        if (inside & ~stood).sum() * STEP ** 2 < 150 and on[inside].all():
            m.kept = "all"
            return m

    # Which axis system is each place on? Votes of nearby walls, by length.
    votes = []
    for a, _ in families:
        mine = np.abs(fold(seg[:, 2] - a)) < 2.5
        i = ((seg[mine, 1] - z0) / STEP).astype(int)
        j = ((seg[mine, 0] - x0) / STEP).astype(int)
        v = np.zeros((nz - 1, nx - 1))
        np.add.at(v, (i, j), seg[mine, 3])
        votes.append(ndimage.gaussian_filter(v, reach / STEP))
    votes = np.array(votes)
    label = votes.argmax(0)
    # Majority smoothing, so one odd partition does not become its own wing.
    for _ in range(6):
        share = np.array([ndimage.gaussian_filter(((label == k) & inside).astype(float), 1.6)
                          for k in range(len(families))])
        label = (share / (share.sum(0) + 1e-9) + votes / (votes.sum(0) + 1e-9)).argmax(0)
    # A room is one piece: it takes the axis its own walls are on, whole.
    room, solid = room_labels(plan, families, cx, cz)
    label = np.where(room >= 0, room, label)
    label = drop_islands(label, inside, 60 / STEP ** 2)
    turn = np.array([fold(a - base) for a, _ in families])
    angle = turn[label]
    # Open ground takes the average of what surrounds it.
    known = ndimage.gaussian_filter(inside.astype(float), 6)
    c = ndimage.gaussian_filter(np.where(inside, np.cos(np.radians(angle)), 0), 6)
    s = ndimage.gaussian_filter(np.where(inside, np.sin(np.radians(angle)), 0), 6)
    far = known < 1e-6
    outdoors = np.where(far, 0, np.degrees(np.arctan2(s, np.where(far, 1, c))))
    angle = np.where(inside, angle, outdoors)
    total = np.radians(-(angle + base))

    # Near a seam, circulation may give. Rooms hold their shape everywhere.
    size = 2 * int(9 / STEP) + 1
    lo = ndimage.minimum_filter(np.where(inside, angle, 999), size)
    hi = ndimage.maximum_filter(np.where(inside, angle, -999), size)
    seam = inside & (hi - lo > 1) & ~solid
    w = np.where(inside, np.where(seam, weights[1], weights[0]), weights[2])

    idx = np.arange(nz * nx).reshape(nz, nx)
    rows_a, rows_b, rx, rz = [], [], [], []
    cos, sin = np.cos(total), np.sin(total)
    for a, b, dx, dz in ((idx[:-1, :-1], idx[:-1, 1:], 1, 0), (idx[1:, :-1], idx[1:, 1:], 1, 0),
                         (idx[:-1, :-1], idx[1:, :-1], 0, 1), (idx[:-1, 1:], idx[1:, 1:], 0, 1)):
        rows_a.append(a.ravel()); rows_b.append(b.ravel())
        rx.append(((dx * cos - dz * sin) * STEP).ravel())
        rz.append(((dx * sin + dz * cos) * STEP).ravel())
    a, b, rx, rz = map(np.concatenate, (rows_a, rows_b, rx, rz))
    hold = np.zeros(nz * nx)
    was = np.zeros((nz * nx, 2))
    if before is not None:
        corner = np.zeros((nz, nx), bool)
        for di in (0, 1):
            for dj in (0, 1):
                corner[di:nz - 1 + di, dj:nx - 1 + dj] |= stood & inside
        gxx, gzz = np.meshgrid(gx, gz)
        hold[corner.ravel()] = 1e3
        was[corner.ravel()] = before.map.forward(np.c_[gxx[corner], gzz[corner]]) / scale
    n = len(a)
    # Where the solution folds or squeezes a cell flat, stiffen it and re-solve:
    # the strain spreads along the seam instead of closing a corridor.
    stiff = np.ones_like(w)
    for _ in range(passes):
        rw = np.tile(np.sqrt(w * stiff).ravel(), 4)
        D = sp.csr_matrix((np.r_[-rw, rw], (np.r_[np.arange(n), np.arange(n)], np.r_[a, b])),
                          (n, nz * nx))
        solve = spla.factorized((D.T @ D + sp.diags(1e-9 + hold)).tocsc())
        X = solve(D.T @ (rw * rx) + hold * was[:, 0]).reshape(nz, nx) * scale
        Z = solve(D.T @ (rw * rz) + hold * was[:, 1]).reshape(nz, nx) * scale
        area, su, sv = Map(x0, z0, STEP, X, Z, angle, inside).stretch()
        tight = np.minimum(np.minimum(su, sv), area / scale) / scale
        bad = tight < np.where(inside, 0.6, 0.15)
        if not bad.any():
            break
        grow = ndimage.maximum_filter(np.where(bad, 1 + 2 * np.clip(0.8 - tight, 0, 1.5), 1), 3)
        stiff = np.minimum(stiff * grow, 1 / w)
    if before is None:
        X -= X.min(); Z -= Z.min()
    else:                                  # only whole blocks, or every wall rounds anew
        dx, dz = -np.floor(X.min()), -np.floor(Z.min())
        X += dx; Z += dz
        before.shift(dx, dz)
    X, Z = grain(X), grain(Z)
    m = Map(x0, z0, STEP, X, Z, angle, inside)
    m.families, m.turn, m.label, m.seam, m.scale = families, turn, label, seam, scale
    m.kept = "none" if before is None else "old ground"
    return m


def room_labels(plan, families, cx, cz, biggest=700.0):
    """Lattice cells covered by rooms, and the axis family of each such room."""
    label = np.full(cx.shape, -1)
    solid = np.zeros(cx.shape, bool)
    shapes = []
    for s in plan["storeys"].values():
        shapes += [p for _, p in s["rooms"].values()]
        shapes += [p for _, use, p in s["slabs"] if use not in ("floor", "walkway", "staff")]
    shapes = [p for p in shapes if 1 < p.area < biggest]
    angles = np.array([a for a, _ in families])
    for p in sorted(shapes, key=lambda p: -p.area):
        length = np.zeros(len(families) + 1)
        for g in sh.get_parts(p):
            if g.geom_type != "Polygon":
                continue
            d = np.diff(np.asarray(g.exterior.coords), axis=0)
            size = np.hypot(*d.T)
            off = np.abs(fold(np.degrees(np.arctan2(d[:, 1], d[:, 0]))[:, None] - angles))
            k = np.where(off.min(1) < 2.5, off.argmin(1), len(families))
            np.add.at(length, k, size * (size > 0.6))
        x0, z0, x1, z1 = p.bounds
        j = slice(max(int((x0 - cx[0, 0]) / STEP), 0), int((x1 - cx[0, 0]) / STEP) + 2)
        i = slice(max(int((z0 - cz[0, 0]) / STEP), 0), int((z1 - cz[0, 0]) / STEP) + 2)
        cover = sh.contains_xy(p.buffer(0.3), cx[i, j], cz[i, j])
        solid[i, j] |= cover
        if length.sum() and length[:-1].max() > 0.55 * length.sum():
            label[i, j][cover] = int(length[:-1].argmax())
    return label, solid


def drop_islands(label, inside, least):
    """Give a patch too small to be a wing to whatever surrounds it."""
    label = label.copy()
    for _ in range(3):
        small = np.zeros_like(inside)
        for k in np.unique(label):
            comp, n = ndimage.label((label == k) & inside)
            size = np.bincount(comp.ravel(), minlength=n + 1)
            small |= (comp > 0) & (size[comp] < least)
        good = inside & ~small
        near = ndimage.distance_transform_edt(~good, return_distances=False, return_indices=True)
        label = label[near[0], near[1]]
    return label


def levels(plan, storey_blocks=4, extra=True):
    """Slab height (mm) -> the block level a player's feet are at.

    Storeys are 3 m apart in the source and a storey needs 4 blocks (one of
    slab, three of air: a stair flight under a slab needs 3). Between storeys
    the half-levels keep their share, rounded, at least one apart.
    """
    k = storey_blocks
    if "table" in plan:                    # a building of plain storeys: mm -> its number
        return {h: i * k for h, i in plan["table"].items()}
    table = {-2200: -k - 1, -1000: -1, 0: 0, 1000: 1, 3000: 3,
             4400: 1 + k, 7400: 1 + 2 * k, 9100: 1 + 2 * k + 2, 10400: 1 + 3 * k, 13400: 1 + 4 * k}
    # A level the source has added since takes the nearest whole block between
    # its neighbours. Last in the table, so the main levels keep their names.
    if not extra:                          # for height_curve: a small new level must not bend the ground
        return table
    curve = height_curve(table)
    for h in sorted({h for s in plan["storeys"].values() for h in s["levels"]} - set(table)):
        table[h] = int(round(float(curve(h))))
    return table


class height_curve:
    """Any height in mm -> fractional block level, through the slab levels."""

    def __init__(self, table):
        self.x = np.array(sorted(table), float)
        self.y = np.array([table[h] for h in sorted(table)], float)
        # Over the top floor a roof keeps the scale of the storey under it.
        self.above = (self.y[-1] - self.y[-2]) / (self.x[-1] - self.x[-2]) if len(self.x) > 1 else 1 / 750

    def __call__(self, mm):
        mm = np.asarray(mm, float)
        low, top = self.x[0], self.x[-1]
        return np.interp(mm, self.x, self.y) + np.maximum(mm - top, 0) * self.above \
            + np.minimum(mm - low, 0) / 750
