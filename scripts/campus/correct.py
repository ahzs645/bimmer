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
import json
import math
from pathlib import Path

import networkx as nx
import numpy as np
import scipy.sparse as sp
import scipy.sparse.linalg as spla
import shapely as sh
import shapely.affinity
from scipy import ndimage

from layout import grain

STEP = 1.5      # lattice pitch, metres
RULES = Path(__file__).resolve().parents[2] / "campus/straight.json"
RIGID = 1000.0  # how hard a place named there holds its shape; a room has 1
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


def read_rules(path=RULES):
    """campus/straight.json: the places that stay straight, by name."""
    path = Path(path)
    if not path.exists():
        return []
    d = json.loads(path.read_text())
    return d["keep"] + d.get("open", [])


def read_between(path=RULES):
    """"straight": no wall between the pieces is bent. Without it the lattice stretches what lies there."""
    path = Path(path)
    return json.loads(path.read_text()).get("between", "") if path.exists() else ""


def read_corners(plan, path=RULES):
    """Slanting hallways that are drawn again with square corners."""
    path = Path(path)
    return json.loads(path.read_text()).get("corners", []) if path.exists() and "table" not in plan else []


def read_gardens(plan, path=RULES):
    path = Path(path)
    return json.loads(path.read_text()).get("gardens", []) if path.exists() and "table" not in plan else []


def read_rails(plan, path=RULES):
    path = Path(path)
    return json.loads(path.read_text()).get("rails", []) if path.exists() and "table" not in plan else []


def amended(plan, path=RULES):
    """The plan with what straight.json changes in it before anything is moved:

    `clear`    walls, glass and doors that are left out
    `floor`    floor that is missing, at the height of the floor at its first point
    `screens`  thin walls that stand in an open hall: glass"""
    path = Path(path)
    rules = json.loads(path.read_text()) if path.exists() and "table" not in plan else {}
    if not any(rules.get(k) for k in ("clear", "floor", "screens")):
        return plan
    areas = lambda kind: [(a, sh.make_valid(sh.Polygon(a["area"]))) for a in rules.get(kind, [])]     # noqa: E731
    gone = sh.union_all([g for _, g in areas("clear")])
    plan = dict(plan, storeys={k: dict(s) for k, s in plan["storeys"].items()})
    for s in plan["storeys"].values():
        for kind in ("walls", "glass"):
            s[kind] = [(h, q) for h, g in s[kind] for q in (sh.get_parts(g.difference(gone)) if g.intersects(gone) else [g])
                       if q.geom_type == "Polygon" and q.area > 0.02]
        s["doors"] = [d for d in s["doors"] if not gone.contains(d[1].centroid)]
    for a, g in areas("floor"):
        s, at = plan["storeys"][a["storey"]], sh.Point(a["area"][0])
        h = min(s["slabs"], key=lambda t: (round(t[2].distance(at), 2), -t[2].area))[0]
        bare = g.difference(sh.union_all([sh.make_valid(p) for b, _, p in s["slabs"] if b == h]))
        s["slabs"] = s["slabs"] + [(h, "walkway", q) for q in sh.get_parts(bare) if q.geom_type == "Polygon" and q.area > 0.1]
    for a, g in areas("screens"):
        for k in a["storeys"]:
            s = plan["storeys"][k]
            thin = [w for w in s["walls"] if g.contains(w[1]) and w[1].buffer(-0.12).is_empty]
            s["walls"] = [w for w in s["walls"] if not any(w is t for t in thin)]
            s["glass"] = s["glass"] + thin
    return plan


def rule_shapes(rules, seg):
    """Every rule as (name, polygon in source metres, wall direction in degrees mod 90).

    The direction is a line's own, or that of most of the wall inside; and exactly that of
    `parallel_to` where it is drawn so, or where the walls inside do not say."""
    out, spots = {}, sh.points(seg[:, :2])
    for r in rules:
        if "between" in r:
            continue
        like, way, clear = r.get("parallel_to"), None, 0.0
        if like and like not in out:
            raise SystemExit(f"straight.json: {r['name']!r} is parallel to {like!r}, which must stand above it")
        if "line" in r:
            shape = sh.LineString(r["line"]).buffer(r.get("wide", 4) / 2, cap_style="square")
            (ax, az), (bx, bz) = r["line"][0], r["line"][-1]
            way, clear = math.degrees(math.atan2(bz - az, bx - ax)) % 90, 1.0
        else:
            shape = sh.make_valid(sh.Polygon(r["area"]))
            mine = seg[shape.contains(spots)]
            if len(mine):
                hist = np.bincount((mine[:, 2] * 2).astype(int) % 180, mine[:, 3], minlength=180)
                top = ndimage.gaussian_filter1d(hist, 1.5, mode="wrap").argmax() / 2
                near = np.abs(fold(mine[:, 2] - top)) < 2.5
                way = (top + np.average(fold(mine[near, 2] - top), weights=mine[near, 3])) % 90
                clear = mine[near, 3].sum() / mine[:, 3].sum()
        if like:
            # As drawn they are parallel, or this place's own walls do not agree on a direction.
            theirs = out[like][1] % 90
            if way is None or abs(fold(way - theirs)) < 5 or clear < 0.7:
                way = theirs
        if way is None:
            raise SystemExit(f"straight.json: no wall inside {r['name']!r}")
        out[r["name"]] = shape, float(way) + 90 * r.get("quarter", 0)
    return [(name, *v) for name, v in out.items()]


def facing(way, base):
    """The turn that squares a wall direction: the smallest, and the quarter turns asked for on top."""
    return float(fold(way % 90 - base)) + 90 * (way // 90)


class Map:
    """A continuous plan map sampled on a lattice, with its inverse."""

    def __init__(self, x0, z0, step, X, Z, angle, inside):
        self.x0, self.z0, self.step = x0, z0, step
        self.X, self.Z = X, Z              # [row(z), col(x)] block coordinates
        self.angle, self.inside = angle, inside
        self.pieces = []                   # beside an opening: (polygon, turn, x, z, where it is cut or None), exact
        self.away = {}
        self.own = {}                      # storey -> rooms that are pieces of their own there
        self.between = ""                  # "straight": no wall between the pieces is bent
        self.openings = []                 # the floor that opened: (polygon in blocks, its first side)

    def on(self, storey):
        """The map of one storey: this one, and the rooms of that storey that are pieces of their own."""
        if not self.own.get(storey):
            return self
        m = Map(self.x0, self.z0, self.step, self.X, self.Z, self.angle, self.inside)
        m.pieces, m.between = self.own[storey] + self.pieces, self.between
        if m.between:
            m.openings = self.openings
        return m

    def apart(self, k):
        """Does a room that is a piece of its own leave where the ground around it goes?"""
        if self.pieces[k][4] is None:
            return False
        if k not in self.away:
            p = sh.get_coordinates(sh.segmentize(self.pieces[k][0].boundary, 2.0))
            self.away[k] = bool(np.hypot(*(self.exactly(k, p) - Map.forward(self.plain(), p)).T).max() > 0.8)
        return self.away[k]

    def exactly(self, k, pts):
        """A point as piece k carries it."""
        _, t, x, z, _ = self.pieces[k]
        c, s, pts = math.cos(t), math.sin(t), np.asarray(pts, float)
        return np.stack([c * pts[..., 0] - s * pts[..., 1] + x, s * pts[..., 0] + c * pts[..., 1] + z], -1)

    def _uv(self, pts):
        pts = np.asarray(pts, float)
        return (pts[..., 0] - self.x0) / self.step, (pts[..., 1] - self.z0) / self.step

    def forward(self, pts):
        u, v = self._uv(pts)
        c = np.stack([np.ravel(v), np.ravel(u)])
        out = [ndimage.map_coordinates(g, c, order=1, mode="nearest") for g in (self.X, self.Z)]
        out = np.stack(out, -1).reshape(np.shape(u) + (2,))
        free = np.ones(np.shape(u), bool)
        for k, (area, *_) in enumerate(self.pieces):
            pts = np.asarray(pts, float)
            sh.prepare(area)
            here = free & sh.contains_xy(area, pts[..., 0], pts[..., 1])
            free &= ~here
            if here.any():
                out[here] = self.exactly(k, pts[here])
        return out

    def bend(self, geom, most=1.0):
        moved = sh.transform(sh.segmentize(geom, most), lambda p: Map.forward(self.plain(), p))
        return moved if moved.is_valid else sh.make_valid(moved)

    def plain(self):
        """This map without its exact pieces."""
        return self if not self.pieces else Map(self.x0, self.z0, self.step, self.X, self.Z, self.angle, self.inside)

    def shape(self, geom, most=1.0, solid=False, thin=False):
        """A geometry carried through the map, bending where the map bends.
        `solid`: a wall. One that stands alone, a pillar, keeps its own shape. `thin`: glass or a door."""
        if geom.is_empty:
            return geom
        x0, z0, x1, z1 = geom.bounds
        if solid and geom.geom_type == "Polygon" and max(x1 - x0, z1 - z0) < 9 and geom.area > 0.8 \
                and geom.area > 0.6 * geom.convex_hull.area and not geom.interiors:
            p = np.asarray(sh.segmentize(geom, 1.0).exterior.coords)
            to = Map.forward(self.plain(), p)
            u, _, v = np.linalg.svd((p - p.mean(0)).T @ (to - to.mean(0)))
            turn = (u @ np.diag([1, np.sign(np.linalg.det(u @ v))]) @ v).T       # the best turn of it
            if np.abs((p - p.mean(0)) @ turn.T - (to - to.mean(0))).max() > 0.6:
                t = math.atan2(turn[1, 0], turn[0, 0])
                return move(geom, t, np.median(to, axis=0) - turned(np.median(p, axis=0), t))
        out, rest, thin = [], geom, self.between == "straight" and (solid or thin)
        for k, (area, *_) in enumerate(self.pieces):
            sh.prepare(area)
            if not area.intersects(rest):
                continue
            whole = geom.area < 3 and area.contains(geom.centroid)      # a door or a tread is not cut in two
            part = sh.transform(rest if whole else rest.intersection(area), lambda p: self.exactly(k, p))
            if not whole and self.pieces[k][4] is None:
                out += self.joined(k, rest, solid, thin)
            out.append(part if self.pieces[k][4] is None else part.intersection(self.pieces[k][4]))
            # A wall between two rooms that move apart is a wall of both.
            rest = sh.Polygon() if whole else rest.difference(area.buffer(-0.45) if solid and self.apart(k) else area)
        if thin:
            out += self.squared(rest)
        elif not out:
            return self.bend(geom, most)
        elif not rest.is_empty:
            out.append(self.bend(rest, most))
        out = [g for q in out for g in sh.get_parts(q) if g.geom_type == geom.geom_type or g.geom_type == "Polygon"]
        out = sh.union_all([sh.make_valid(g) for g in out], grid_size=1e-6)
        return out if out.is_valid else sh.make_valid(out)

    def corner(self, a, b, most=5.2):
        """From where a wall was cut to where it goes on, round one square corner. a, b: the two ends of the cut."""
        c, a, b = np.abs(np.subtract(*a)), np.mean(a, 0), np.mean(b, 0)
        if not 0.15 < np.hypot(*(a - b)) < most:
            return []
        turn = sh.LineString([a, (b[0], a[1]) if c[0] < c[1] else (a[0], b[1]), b])
        return self.clear([turn.buffer(np.clip(c.max() / 2, 0.05, 0.3), cap_style="square", join_style="mitre")])

    def clear(self, parts):
        """Without what would stand across a hall that was let open."""
        return [g for g in parts if not any(g.intersection(gap.buffer(2)).length > min(6, 0.6 * g.length) for gap, *_ in self.openings)]

    def joined(self, k, geom, solid, thin=False, least=0.3, most=5.2):
        """What fills the joint where one wall or floor crosses the edge of a piece and its two
        halves end up apart: straight from the one to the other. Not over a hall that was let open,
        and not for a wall that lies along the edge."""
        area, out = self.pieces[k][0], []
        cut = geom.intersection(area.boundary)
        for line in sh.get_parts(sh.line_merge(cut) if cut.geom_type == "MultiLineString" else cut):
            if line.geom_type != "LineString" or line.length < 0.05 or solid and line.length > 1:
                continue
            p = np.asarray(sh.segmentize(line, 0.5).coords)
            way = (p[-1] - p[0]) / max(np.hypot(*(p[-1] - p[0])), 1e-9) * 0.03
            mid = np.array(line.interpolate(0.5, normalized=True).coords[0])
            side = next((n for n in (np.array([way[1], -way[0]]), np.array([-way[1], way[0]])) if not area.contains(sh.Point(mid + n))), None)
            if side is None:
                continue
            other = next((j for j, q in enumerate(self.pieces) if j != k and q[0].contains(sh.Point(mid + side))), None)
            if other is not None and self.pieces[other][4] is not None:
                continue
            a = self.exactly(k, p)
            b = self.exactly(other, p) if other is not None else Map.forward(self.plain(), p + side)
            if thin:                                        # straight; beside no piece it is for squared()
                out += self.corner(a[[0, -1]], b[[0, -1]]) if other is not None and line.length < 1 else []
                continue
            far = np.hypot(*(a - b).T)
            for i in range(len(p) - 1):
                if least < far[i:i + 2].max() < most:
                    fill = sh.convex_hull(sh.MultiPoint([*a[i:i + 2], *b[i:i + 2]]))
                    if solid:                               # halves that slid past each other leave no width
                        fill = fill.buffer(0.1, join_style="mitre")
                    if fill.area > 0.02 and not any(fill.intersection(gap).area > 0.3 * fill.area for gap, *_ in self.openings):
                        out.append(fill)
        return out

    def squared(self, geom, thick=1.2):
        """A wall between the pieces, straight. Each edge lies along the axis it is nearest to; the lattice
        says only where, and the two faces of a wall stay as far apart as they were. A wall that comes
        out of a piece goes on in line with it, and where the ends of one wall do not line up it goes
        round a square corner. What is round goes as it is."""
        out = []
        for poly in (g for g in sh.get_parts(geom) if g.geom_type == "Polygon" and g.area > 1e-3):
            near = [k for k, q in enumerate(self.pieces) if q[0].distance(poly) < 0.05]
            near = [k for k in near if not self.apart(k)] or near
            home = [(-self.pieces[k][0].buffer(0.05).intersection(poly.boundary).length, k) for k in near if self.pieces[k][0].buffer(0.8).covers(poly)]
            home = min(home)[1] if home and (len(near) == 1 or poly.length > 2.5) else None
            if home is not None:                            # a sliver along the edge of a piece
                out.append(sh.transform(poly, lambda p: self.exactly(home, p)))
                continue
            poly = poly.simplify(0.06)
            rings = [np.asarray(q.coords)[:-1] for q in (poly.exterior, *poly.interiors)]
            p, first = np.concatenate(rings), np.cumsum([0] + [len(q) for q in rings])
            ends = np.concatenate([np.r_[a + 1:b, a] for a, b in zip(first[:-1], first[1:])])      # edge i: from i to ends[i]
            at, pin = Map.forward(self.plain(), p), np.full(len(p), -1)
            for k in near:
                on = (pin < 0) & (sh.distance(self.pieces[k][0], sh.points(p)) < 0.05)
                if on.any():
                    pin[on], at[on] = k, self.exactly(k, p[on])
            along, mid = p[ends] - p, (p + p[ends]) / 2
            size, way = np.maximum(np.hypot(*along.T), 1e-9), np.arctan2(along[:, 1], along[:, 0])
            step = along * (np.clip(size, .5, 3) / size / 2)[:, None]
            image = Map.forward(self.plain(), mid + step) - Map.forward(self.plain(), mid - step)
            to = np.arctan2(image[:, 1], image[:, 0])
            held = np.flatnonzero(pin >= 0)
            if len(held):                                   # beside a piece it turns as the piece does
                far = np.hypot(*(mid[:, None] - p[held][None]).transpose(2, 0, 1))
                to = np.where(far.min(1) < 4, way + np.array([self.pieces[k][1] for k in pin[held]])[far.argmin(1)], to)
            back = np.empty_like(ends)
            back[ends] = np.arange(len(ends))
            bow = np.abs(np.degrees(np.angle(np.exp(1j * (way - way[back])))))
            cut = (pin >= 0) & (pin == pin[ends]) & (size < 1)          # not a face: where the piece's edge cuts it
            soft = (bow > 3) & (bow < 35) & ~cut & ~cut[back]
            bent = (size < 2) & (soft | soft[ends]) & (soft.sum() > 5)          # one kink is no curve
            if size[bent].sum() > 0.4 * size.sum():         # a round wall: with its piece, or else as its stair goes
                out.append(sh.transform(poly, lambda q: self.exactly(pin[held[0]], q)) if len(held) else self.bend(poly))
                continue
            level, goal = np.abs(np.cos(to)) > 0.7, at.copy()
            face = (np.abs(fold(np.degrees(to))) < 12) & ~bent & ~cut
            unit = along / size[:, None]
            joins = nx.Graph()                              # points on one line, with how far across it they are
            for axis in (0, 1):                             # an edge along z has one x, one along x has one z
                joins.clear()
                joins.add_nodes_from(range(len(p)))
                mine = np.flatnonzero(face & (level == (axis == 1)))
                joins.add_edges_from((int(i), int(ends[i]), dict(by=(int(i), 0.0))) for i in mine)
                for i in mine:
                    normal = np.array([-unit[i][1], unit[i][0]])
                    for j in mine:
                        if j <= i or abs(unit[i] @ unit[j]) < 0.998:
                            continue
                        gap = (mid[j] - p[i]) @ normal
                        s = np.sort([(p[j] - p[i]) @ unit[i], (p[ends[j]] - p[i]) @ unit[i]])
                        both = s.clip(0, size[i])
                        other = 0.03 < abs(gap) < thick and np.ptp(both) > 0.2 and \
                            poly.contains(sh.Point(p[i] + unit[i] * both.mean() + normal * gap / 2))
                        if other or abs(gap) < 0.1 and max(s[0] - size[i], -s[1]) < 1:       # its other face, or more of the same
                            side = np.array([-math.sin(to[i]), math.cos(to[i])])[axis]
                            joins.add_edge(int(i), int(j), by=(int(i), gap * np.sign(side)))
                weight = np.bincount(np.r_[mine, ends[mine]], np.r_[size[mine], size[mine]], len(p)) + 1e-3
                for body in nx.connected_components(joins):
                    if len(body) < 2:
                        continue
                    root = min(body)
                    off = {root: 0.0}
                    for a, b in nx.bfs_edges(joins, root):
                        i, gap = joins[a][b]["by"]
                        off[b] = off[a] + (gap if a == i else -gap)
                    body = np.array(sorted(body))
                    gaps = np.array([off[i] for i in body])
                    some = pin[body] >= 0
                    if some.any():                          # the piece it comes out of says where
                        some = pin[body] == pin[body][some].min()
                    else:
                        some = slice(None)
                    goal[body, axis] = np.average((at[body, axis] - gaps)[some], weights=weight[body][some]) + gaps
            loops = [goal[a:b] for a, b in zip(first[:-1], first[1:])]
            new = sh.make_valid(sh.Polygon(loops[0], loops[1:]))
            wide = lambda g: g.length / 4 - math.sqrt(max(g.length ** 2 / 16 - g.area, 0))        # noqa: E731, of a strip
            if wide(new) > 1.6 * max(wide(poly), *size[cut], 0):         # its faces went apart
                gone = {}
                for i in np.flatnonzero(cut):
                    gone.setdefault(pin[i], at[[i, ends[i]]])
                gone = list(gone.values())
                out += self.corner(*gone[:2], 15) if len(gone) > 1 else \
                    [sh.transform(poly, lambda q: self.exactly(near[0], q))] if near else [self.bend(poly)]
                continue
            out += self.clear(g for g in sh.get_parts(sh.get_parts(new)) if g.geom_type == "Polygon")
            for i in np.flatnonzero(cut):                   # where it leaves a piece
                out += self.corner(at[[i, ends[i]]], goal[[i, ends[i]]])
        return out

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


def straighten(plan, scale=1.0, reach=5.0, weights=(1.0, 0.03, 0.002), passes=14, before=None, rules=None):
    """Solve the straightening map. `scale` is blocks per metre.

    `before` is the layout of the last build (layout.py). If the campus still
    stands on the ground it covers, its map is used as it is. If the campus has
    grown, the map is solved again with every old place held where it was.
    """
    seg = wall_segments(plan)
    if rules is None:                      # they name places of the main campus
        rules = [] if "table" in plan else read_rules()
    between = read_between() if rules else ""
    text = json.dumps([rules, between] if between else rules, sort_keys=True)
    families = axis_families(seg)
    base = float(fold(families[0][0]))     # the smallest turn, so north stays up
    footprint = sh.union_all([p for s in plan["storeys"].values()
                              for _, _, p in s["slabs"]]).buffer(1.0)
    x0, z0, x1, z1 = footprint.bounds
    x0, z0 = x0 - MARGIN, z0 - MARGIN
    nx_ = int((x1 + MARGIN - x0) / STEP) + 2
    nz = int((z1 + MARGIN - z0) / STEP) + 2
    gx, gz = x0 + np.arange(nx_) * STEP, z0 + np.arange(nz) * STEP
    cx, cz = np.meshgrid(gx[:-1] + STEP / 2, gz[:-1] + STEP / 2)
    inside = sh.contains_xy(footprint, cx, cz)
    if before is not None and not before.fits(scale, text):
        before = None
    if before is not None:
        m = before.map
        j = np.floor((cx - m.x0) / STEP).astype(int)
        i = np.floor((cz - m.z0) / STEP).astype(int)
        on = (i >= 0) & (j >= 0) & (i < m.inside.shape[0]) & (j < m.inside.shape[1])
        stood = np.zeros_like(inside)
        stood[on] = m.inside[i[on], j[on]]
        if (inside & ~stood).sum() * STEP ** 2 < 150 and on[inside].all():
            m.kept, m.between = "all", between
            return m

    # Which axis system is each place on? Votes of nearby walls, by length.
    votes = []
    for a, _ in families:
        mine = np.abs(fold(seg[:, 2] - a)) < 2.5
        i = ((seg[mine, 1] - z0) / STEP).astype(int)
        j = ((seg[mine, 0] - x0) / STEP).astype(int)
        v = np.zeros((nz - 1, nx_ - 1))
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
    # What straight.json names is one piece, square to the grid, and so is the ground in it.
    held = np.zeros(inside.shape, bool)
    kept = {name: (shape, way) for name, shape, way in rule_shapes(rules, seg)}
    for shape, way in kept.values():
        here = sh.contains_xy(shape, cx, cz)
        angle[here] = facing(way, base)
        held |= here
    built, inside = inside, inside | held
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
    w[held] = RIGID
    inside = built
    # An opening: the plan may part along this line, but holds together at its first point.
    torn = np.zeros(inside.shape, bool)
    for o in (r for r in rules if "between" in r):
        cut = sh.LineString(o["line"])
        sheet = sh.points(cx, cz)
        torn |= (sh.distance(sheet, cut) < 0.8 * STEP) & (sh.distance(sheet, sh.Point(o["line"][0])) > 2 * STEP)
    w[torn] = 1e-4

    idx = np.arange(nz * nx_).reshape(nz, nx_)
    rows_a, rows_b, rx, rz = [], [], [], []
    cos, sin = np.cos(total), np.sin(total)
    for a, b, dx, dz in ((idx[:-1, :-1], idx[:-1, 1:], 1, 0), (idx[1:, :-1], idx[1:, 1:], 1, 0),
                         (idx[:-1, :-1], idx[1:, :-1], 0, 1), (idx[:-1, 1:], idx[1:, 1:], 0, 1)):
        rows_a.append(a.ravel()); rows_b.append(b.ravel())
        rx.append(((dx * cos - dz * sin) * STEP).ravel())
        rz.append(((dx * sin + dz * cos) * STEP).ravel())
    a, b, rx, rz = map(np.concatenate, (rows_a, rows_b, rx, rz))
    hold = np.zeros(nz * nx_)
    was = np.zeros((nz * nx_, 2))
    if before is not None:
        corner = np.zeros((nz, nx_), bool)
        for di in (0, 1):
            for dj in (0, 1):
                corner[di:nz - 1 + di, dj:nx_ - 1 + dj] |= stood & inside
        gxx, gzz = np.meshgrid(gx, gz)
        hold[corner.ravel()] = 1e3
        was[corner.ravel()] = before.map.forward(np.c_[gxx[corner], gzz[corner]]) / scale
    n = len(a)
    # Where the solution folds or squeezes a cell flat, stiffen it and re-solve:
    # the strain spreads along the seam instead of closing a corridor.
    stiff = np.ones_like(w)
    if kept:                               # the pieces first; only what lies between them can give
        for nodes, to in settle(rules, kept, base, footprint, (cx, cz), (gx, gz)):
            nodes = nodes.ravel() & (hold == 0)
            hold[nodes] = 1e3
            was[nodes] = to[nodes]
    for turn_ in range(passes):
        rw = np.tile(np.sqrt(w * stiff).ravel(), 4)
        D = sp.csr_matrix((np.r_[-rw, rw], (np.r_[np.arange(n), np.arange(n)], np.r_[a, b])),
                          (n, nz * nx_))
        solve = spla.factorized((D.T @ D + sp.diags(1e-9 + hold)).tocsc())
        X = solve(D.T @ (rw * rx) + hold * was[:, 0]).reshape(nz, nx_) * scale
        Z = solve(D.T @ (rw * rz) + hold * was[:, 1]).reshape(nz, nx_) * scale
        area, su, sv = Map(x0, z0, STEP, X, Z, angle, inside).stretch()
        tight = np.minimum(np.minimum(su, sv), area / scale) / scale
        bad = (tight < np.where(inside, 0.6, 0.15)) & ~torn
        if not bad.any():
            break
        grow = ndimage.maximum_filter(np.where(bad, 1 + 2 * np.clip(0.8 - tight, 0, 1.5), 1), 3)
        stiff = np.minimum(stiff * grow, np.maximum(1 / w, 1))
    if before is None:
        X -= X.min(); Z -= Z.min()
    else:                                  # only whole blocks, or every wall rounds anew
        dx, dz = -np.floor(X.min()), -np.floor(Z.min())
        X += dx; Z += dz
        before.shift(dx, dz)
    X, Z = grain(X), grain(Z)
    m = Map(x0, z0, STEP, X, Z, angle, inside)
    m.families, m.turn, m.label, m.seam, m.scale = families, turn, label, seam, scale
    m.rules, m.held = text, held
    m.between = between
    part(m, rules, kept, base)
    if kept:
        square_rooms(m, plan, kept, base)
        if between:
            whole_stairs(m, plan)
    m.kept = "none" if before is None else "old ground"
    return m


def square_rooms(m, plan, kept, base, most=0.25):
    """What still bends lies where pieces meet. A room there goes whole with the piece that holds most
    of it. One in no piece is a piece of its own: it only turns, square to the grid, and moves clear of
    its neighbours; where they still overlap it is cut. What gives way is the hallway beside it.

    These pieces hold for their own storey: over and under them there may be other rooms."""
    fits = {}                                                   # each rule's piece: its turn and its place
    for name, (shape, way) in kept.items():
        gx, gz = np.meshgrid(*(np.arange(lo, hi, 1.0) for lo, hi in zip(shape.bounds[:2], shape.bounds[2:])))
        p = np.c_[gx.ravel(), gz.ravel()]
        core = p[sh.contains_xy(shape.buffer(-1), *p.T)]
        t = -math.radians(facing(way, base) + base)
        if len(core):
            fits[name] = t, np.median(m.forward(core) - turned(core, t), axis=0)
    shafts = sh.union_all([sh.make_valid(t[1]) for s in plan["storeys"].values() for t in s["treads"]]
                          + [sh.Point(v["at"]).buffer(1) for stops in plan["lifts"].values() for v in stops])
    found, floors = [], {}
    for k, s in plan["storeys"].items():
        floors[k] = sh.union_all([sh.make_valid(p) for _, _, p in s["slabs"]])
        for p in {q.wkb: sh.make_valid(q) for _, q in s["rooms"].values() if q.area > 1}.values():
            if p.intersection(shafts).area > 0.2 * p.area:
                continue                                        # stairs and lifts line up from floor to floor
            q = sh.get_coordinates(sh.segmentize(p.boundary, 1.0))
            to = m.forward(q)
            a, b = q - q.mean(0), to - to.mean(0)
            u, _, v = np.linalg.svd(a.T @ b)
            turn = (u @ np.diag([1, np.sign(np.linalg.det(u @ v))]) @ v).T          # the best turn of it
            if np.abs(a @ turn.T - b).max() <= most:
                continue
            t = math.atan2(turn[1, 0], turn[0, 0])
            d = np.concatenate([np.diff(np.asarray(g.exterior.coords), axis=0) for g in sh.get_parts(p) if g.geom_type == "Polygon"])
            size, way = np.hypot(*d.T), np.degrees(np.arctan2(d[:, 1], d[:, 0]))
            hist = [size[np.abs(fold(way - i)) < 2.5].sum() for i in range(90)]
            own = None
            if max(hist) > 0.45 * size.sum():                   # not a round one
                near = np.abs(fold(way - int(np.argmax(hist)))) < 2.5
                own = int(np.argmax(hist)) + np.average(fold(way[near] - int(np.argmax(hist))), weights=size[near])
                t -= math.radians(float(fold(own + math.degrees(t))))
            part = {n: p.intersection(kept[n][0]).area / p.area for n in fits}
            if p.area > 60 and sorted(part.values())[-2:-1] > [0.12]:           # it lies round the corner: each half goes its way
                continue
            part = {n: v for n, v in part.items() if v > 0.5 or own is not None and v > 0.1 and abs(fold(own - kept[n][1])) < 4}
            if part:
                home = max(part, key=part.get)
                found.append((k, p, *fits[home], home))
                continue
            found.append((k, p, t, to.mean(0) - turned(q, t).mean(0), None))
    group = nx.Graph()
    group.add_nodes_from(range(len(found)))
    for i, (k, p, t, _, home) in enumerate(found):
        for j, (l, q, s, _, other) in enumerate(found[:i]):
            if home == other and (home or p.intersection(q).area > 0.3 * min(p.area, q.area) or p.distance(q) < 0.5
                                  and abs(math.remainder(t - s, math.tau)) < 0.03):
                group.add_edge(i, j)
    bodies = sorted((sorted(g, key=lambda i: -found[i][1].area) for g in nx.connected_components(group)),
                    key=lambda g: (found[g[0]][4] is None, -found[g[0]][1].area))
    fixed = {k: sh.union_all([move(shape.intersection(floor), *fits[n]) for n, (shape, _) in kept.items() if n in fits])
             for k, floor in floors.items()}
    m.own = {k: [] for k in floors}
    for body in bodies:
        t, home = found[body[0]][2], found[body[0]][4]
        weight = [found[i][1].area for i in body]
        to = found[body[0]][3] if home else np.average([found[i][3] for i in body], axis=0, weights=weight)
        rooms = {}
        for i in body:
            rooms.setdefault(found[i][0], []).append(found[i][1])
        rooms = {k: sh.union_all(v) for k, v in rooms.items()}
        if not home:
            there = {k: move(g, t, to) for k, g in rooms.items()}
            steps = np.arange(-3, 3.5, .5)
            best = min((sum(g.intersection(sh.affinity.translate(fixed[k], -dx, -dz)).area for k, g in there.items())
                        + 0.8 * math.hypot(dx, dz), abs(dx) + abs(dz), dx, dz) for dx in steps for dz in steps)
            to = to + best[2:]
        to = grain(np.asarray(to, float))
        for k, g in rooms.items():
            area = g.buffer(0.3, join_style="mitre")
            there = move(area, t, to)
            m.own[k].append((area, t, float(to[0]), float(to[1]), there if home else there.difference(fixed[k].buffer(-0.05))))
            fixed[k] = fixed[k].union(move(g, t, to))
    for v in m.own.values():
        v.sort(key=lambda p: p[0].area)                         # a room in a room before the one around it


def whole_stairs(m, plan, most=0.25):
    """A stair that would bend is a piece too, the same one on every storey: it goes with the room
    or the piece that holds most of it, or else as the ground does, a straight one square to the grid."""
    kept = list(m.pieces)
    wells = sh.union_all([sh.make_valid(t[1]).buffer(0.3) for s in plan["storeys"].values() for t in s["treads"]])
    for p in sh.get_parts(wells):
        q = sh.get_coordinates(sh.segmentize(p.boundary, 1.0))
        to = m.forward(q)
        a, b = q - q.mean(0), to - to.mean(0)
        u, _, v = np.linalg.svd(a.T @ b)
        turn = (u @ np.diag([1, np.sign(np.linalg.det(u @ v))]) @ v).T
        if np.abs(a @ turn.T - b).max() <= most:
            continue
        t = math.atan2(turn[1, 0], turn[0, 0])
        room = next((o for o in [o for v in m.own.values() for o in v] + kept if o[0].intersection(p).area > 0.5 * p.area), None)
        box = p.minimum_rotated_rectangle
        if p.area > 0.8 * box.area:
            side = np.diff(box.exterior.coords[:2], axis=0)[0]
            t -= math.radians(float(fold(math.degrees(math.atan2(side[1], side[0]) + t))))
        x, z = grain(to.mean(0) - turned(q, t).mean(0))
        m.pieces.insert(0, (p.buffer(0.3), *(room[1:4] if room else (t, float(x), float(z))), None))


def turned(p, t):
    c, s = math.cos(t), math.sin(t)
    return np.stack([c * p[..., 0] - s * p[..., 1], s * p[..., 0] + c * p[..., 1]], -1)


def move(geom, t, to):
    """A shape turned about the origin, then shifted."""
    c, s = math.cos(t), math.sin(t)
    return sh.make_valid(sh.affinity.affine_transform(geom, [c, -s, s, c, *to]))


def settle(rules, kept, base, footprint, cells, lines):
    """Where every piece goes, straight from the plan: turned square, then set so that the places
    where two pieces meet stay together as well as they can. Nothing is bent for this.

    Pieces that touch and face the same way are one body. Then come the moves the rules ask for."""
    moves = {o["name"]: o.get("move", (0, 0)) for o in rules}
    names, bodies = list(kept), nx.Graph()
    bodies.add_nodes_from(names)
    for i, a in enumerate(names):
        for b in names[:i]:
            if abs(facing(kept[a][1], base) - facing(kept[b][1], base)) < 0.3 and kept[a][0].distance(kept[b][0]) < 0.5:
                bodies.add_edge(a, b)
    bodies = [sorted(body, key=names.index) for body in nx.connected_components(bodies)]
    turns = [-math.radians(facing(kept[body[0]][1], base) + base) for body in bodies]
    shapes = [sh.union_all([kept[n][0] for n in body]) for body in bodies]
    # Joints: indoor ground that lies between two bodies, near both.
    x, z = (v[sh.contains_xy(footprint, *cells)] for v in cells)
    spots = np.c_[x, z]
    far = np.array([sh.distance(sh.points(spots), g) for g in shapes])
    rows, want = [], []
    links = nx.Graph()
    pairs = [(i, j) for i in range(len(bodies)) for j in range(i)]
    for i, j in pairs:
        links.add_edge(i, j, weight=(far[i] + far[j]).min())
    need = {tuple(sorted(e, reverse=True)) for e in nx.minimum_spanning_edges(links, data=False)}
    for i, j in pairs:
        way = far[i] + far[j]
        if way.min() > 6 and (i, j) not in need:
            continue
        for k in np.flatnonzero(way < max(4, way.min() + 2)):
            row = np.zeros(len(bodies))
            w = 1 / (1 + way[k])
            row[i], row[j] = w, -w
            rows.append(row)
            want.append(w * (turned(spots[k], turns[j]) - turned(spots[k], turns[i])))
    first = np.zeros(len(bodies))
    first[int(np.argmax([g.area for g in shapes]))] = 1e3         # the largest stays where it is
    more = np.array([np.sum([moves[n] for n in body], 0) for body in bodies])
    solids = [move(g.intersection(footprint.buffer(-1)).buffer(-0.3), t, (0, 0)) for g, t in zip(shapes, turns)]
    apart = {}                                                    # (i, j, axis) -> how far apart they have to be

    def solved():
        at = np.empty((len(bodies), 2))
        for axis in (0, 1):
            A, b = rows + [first], [v[axis] for v in want] + [0.0]
            for (i, j, k), d in apart.items():
                if k == axis:
                    row = np.zeros(len(bodies))
                    row[i], row[j] = 100, -100
                    A, b = A + [row], b + [100 * d]
            at[:, axis] = np.linalg.lstsq(np.array(A), np.array(b), rcond=None)[0]
        at += more
        there = [sh.affinity.translate(g, *v) for g, v in zip(solids, at)]
        return at, there, max(((there[i].intersection(there[j]).area, i, j) for i, j in pairs), default=(0, 0, 0))
    # No two may stand on the same ground: the worst pair parts, by the least it takes.
    for _ in range(40):
        at, there, (over, i, j) = solved()
        if over < 2:
            break
        d, axis, sign = min((d, axis, sign) for axis in (0, 1) for sign in (1, -1)
                            for d in [next((d for d in np.arange(.5, 40, .5) if there[j].intersection(
                                sh.affinity.translate(there[i], *(np.eye(2)[axis] * sign * d))).area < 1), 99)])
        apart[i, j, axis] = at[i, axis] - at[j, axis] + sign * d - more[i, axis] + more[j, axis]
    # Then every pair closes up again as far as it can, now that the others have moved too.
    for key in [*apart, *apart]:
        if key not in apart:
            continue
        d = apart.pop(key)
        free = solved()
        if free[2][0] < 2:
            continue
        i, j, axis = key
        rest = free[0][i, axis] - free[0][j, axis] - more[i, axis] + more[j, axis]
        ok, bad = d, rest
        while abs(ok - bad) > 0.5:
            apart[key] = (ok + bad) / 2
            ok, bad = (apart[key], bad) if solved()[2][0] < 2 else (ok, apart[key])
        apart[key] = ok
    at = solved()[0]
    grid = np.stack(np.meshgrid(*lines), -1)
    out = []
    for body, t, to in zip(bodies, turns, at):
        nodes = np.zeros(grid.shape[:2], bool)
        for name in body:
            here = sh.contains_xy(kept[name][0], *cells)
            for di in (0, 1):
                for dj in (0, 1):
                    nodes[di:nodes.shape[0] - 1 + di, dj:nodes.shape[1] - 1 + dj] |= here
        out.append((nodes, (turned(grid, t) + to).reshape(-1, 2)))
    return out


def part(m, rules, kept, base):
    """Give every piece its exact place, and the floor between two that part its shape.

    The lattice is coarse: where two pieces meet they share its cells, and would bend each other."""
    if m.scale != 1:
        return
    cx, cz = np.meshgrid(m.x0 + (np.arange(m.X.shape[1] - 1) + .5) * STEP, m.z0 + (np.arange(m.X.shape[0] - 1) + .5) * STEP)
    number = {}
    for name, (shape, way) in kept.items():
        core = sh.contains_xy(shape.buffer(-1), cx, cz)
        if not core.any():
            continue
        p, t = np.c_[cx[core], cz[core]], -math.radians(facing(way, base) + base)
        number[name] = len(m.pieces)
        to = grain(np.median(Map.forward(m.plain(), p) - turned(p, t), axis=0))
        m.pieces.append((shape, t, float(to[0]), float(to[1]), None))
    for o in (r for r in rules if "between" in r):
        cut = sh.LineString(o["line"])
        a, b = (m.exactly(number[n], np.array(o["line"], float)) for n in o["between"])
        gap = sh.make_valid(sh.Polygon(np.r_[a, b[::-1]]))
        m.openings.append((gap, sh.LineString(a), cut))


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


def sunk(plan):
    """Levels a foot under a storey, with ramps down to them. In blocks they are a whole one lower."""
    return {r["low"] for s in plan["storeys"].values() for r in s.get("ramps", ()) if r["high"] - r["low"] < 500}


def levels(plan, storey_blocks=4, extra=True):
    """Slab height (mm) -> the block level a player's feet are at.

    Storeys are 3 m apart in the source and a storey needs 4 blocks (one of
    slab, three of air: a stair flight under a slab needs 3). Between storeys
    the half-levels keep their share, rounded, at least one apart.
    """
    k = storey_blocks
    if "table" in plan:                    # a building of plain storeys: mm -> its number
        return {h: int(round(i * k)) for h, i in plan["table"].items()}
    table = {-2200: -k - 1, -1000: -1, 0: 0, 1000: 1, 3000: 3,
             4400: 1 + k, 7400: 1 + 2 * k, 9100: 1 + 2 * k + 2, 10400: 1 + 3 * k, 13400: 1 + 4 * k}
    # A level the source has added since takes the nearest whole block between
    # its neighbours. Last in the table, so the main levels keep their names.
    if not extra:                          # for height_curve: a small new level must not bend the ground
        return table
    curve = height_curve(table)
    for h in sorted({h for s in plan["storeys"].values() for h in s["levels"]} - set(table)):
        table[h] = int(round(float(curve(h))))
    for h in sunk(plan):
        table[h] = table[min(k for k in table if k > h)] - 1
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
