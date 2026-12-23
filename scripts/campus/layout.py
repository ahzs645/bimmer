#!/usr/bin/env python3
"""The layout's memory: where everything went last time.

Straightening and snapping each solve the whole campus at once, so on their own
one new room in the source nudges hundreds of others by a block (measured: 378
of 1,206), and whatever was placed by hand no longer fits. So the answer is kept:

    map.npz    the straightening map (lattice of source metres -> blocks)
    runs.csv   every wall run and the block line it was given

The next build starts from it. A place the campus already stood on keeps its
map, and a wall run found where one was before keeps its line. Only what the
source really changed is solved again.
"""
from __future__ import annotations

import collections
import csv
import json
from pathlib import Path

import numpy as np
import shapely as sh

FIELDS = ("X", "Z", "angle", "inside", "turn", "label", "seam")
GRAIN = 1024.0                 # map values are kept to 1/1024 block, exact in float32


def grain(v):
    return np.round(np.asarray(v) * GRAIN) / GRAIN


class Layout:
    """`map` is a correct.Map; `runs` is {(layer, axis): array[centre, a, b, line]}."""

    def __init__(self, map_, runs):
        self.map, self.runs = map_, runs

    def fits(self, scale, rules):
        """Was it solved for this scale and these rules (campus/straight.json)? Else it starts anew."""
        return self.map.scale == scale and self.map.rules == json.dumps(rules, sort_keys=True)

    @classmethod
    def of(cls, m, layers):
        runs = {}
        for layer in layers:
            for axis in (0, 1):
                runs["-".join(layer.key), axis] = np.array(
                    [(r.centre, r.a, r.b, r.line) for r in layer.runs if r.axis == axis], float).reshape(-1, 4)
        return cls(m, runs)

    @classmethod
    def load(cls, folder):
        from correct import Map
        folder = Path(folder)
        if not (folder / "map.npz").exists():
            return None
        with np.load(folder / "map.npz") as z:
            m = Map(*(float(z[k]) for k in ("x0", "z0", "step")), z["X"].astype(float), z["Z"].astype(float),
                    z["angle"].astype(float), z["inside"])
            m.families = [tuple(map(float, f)) for f in z["families"]]
            m.turn, m.label, m.seam, m.scale = z["turn"], z["label"].astype(int), z["seam"], float(z["scale"])
            m.rules = str(z["rules"]) if "rules" in z else "[]"
            if "pieces" in z:
                for a, v, c, k in zip(z["areas"], z["pieces"], z["clips"], z["storeys"]):
                    (m.own.setdefault(str(k), []) if str(k) else m.pieces).append(
                        (sh.from_wkb(bytes.fromhex(str(a))), *map(float, v), sh.from_wkb(bytes.fromhex(str(c))) if str(c) else None))
                m.openings = [tuple(sh.from_wkb(bytes.fromhex(str(g))) for g in o) for o in z["openings"]]
        runs = collections.defaultdict(list)
        with open(folder / "runs.csv", newline="") as fh:
            for r in csv.DictReader(fh):
                runs[r["layer"], int(r["axis"] == "z")].append([float(r[k]) for k in ("centre", "from", "to", "line")])
        return cls(m, {k: np.array(v) for k, v in runs.items()})

    def save(self, folder):
        folder = Path(folder)
        folder.mkdir(parents=True, exist_ok=True)
        old, m = Layout.load(folder), self.map
        if old is None or old.map.X.shape != m.X.shape or old.map.scale != m.scale \
                or (old.map.X != m.X).any() or (old.map.Z != m.Z).any() or old.map.rules != m.rules:
            every = [("", p) for p in m.pieces] + [(k, p) for k, v in m.own.items() for p in v]
            beside = dict(pieces=np.array([p[1:4] for _, p in every]), storeys=np.array([k for k, _ in every]),
                          clips=np.array([sh.to_wkb(p[4], hex=True) if p[4] is not None else "" for _, p in every]),
                          areas=np.array([sh.to_wkb(p[0], hex=True) for _, p in every]),
                          openings=np.array([[sh.to_wkb(g, hex=True) for g in o] for o in m.openings])) if every else {}
            np.savez_compressed(folder / "map.npz", x0=m.x0, z0=m.z0, step=m.step, scale=m.scale,
                                families=np.array(m.families), turn=m.turn, X=m.X.astype("f4"), Z=m.Z.astype("f4"),
                                angle=m.angle.astype("f4"), inside=m.inside, label=m.label.astype("i1"), seam=m.seam, rules=m.rules, **beside)
        with open(folder / "runs.csv", "w", newline="") as fh:
            out = csv.writer(fh, lineterminator="\n")
            out.writerow(("layer", "axis", "centre", "from", "to", "line"))
            for (layer, axis), v in sorted(self.runs.items()):
                for c, a, b, line in sorted(v.tolist()):
                    out.writerow((layer, "xz"[axis], f"{c:.4f}", f"{a:g}", f"{b:g}", int(line)))

    def shift(self, dx, dz):
        """The same layout on a grid whose corner moved by whole blocks."""
        self.map.X += dx
        self.map.Z += dz
        shifted = lambda g: None if g is None else sh.affinity.translate(g, dx, dz)     # noqa: E731
        for v in (self.map.pieces, *self.map.own.values()):
            v[:] = [(a, t, x + dx, z + dz, shifted(c)) for a, t, x, z, c in v]
        self.map.openings = [(shifted(gap), shifted(side), cut) for gap, side, cut in self.map.openings]
        for (_, axis), v in self.runs.items():
            v[:, [0, 3]] += (dx, dz)[axis]
            v[:, 1:3] += (dz, dx)[axis]

    def lines(self, runs, keys, near=0.12):
        """The line each run had before, or NaN for a run that is new."""
        out = np.full(len(runs), np.nan)
        for i, r in enumerate(runs):
            old = self.runs.get((keys[r.layer], r.axis))
            if old is None or not len(old):
                continue
            lap = np.minimum(old[:, 2], r.b) - np.maximum(old[:, 1], r.a)
            hit = (np.abs(old[:, 0] - r.centre) < near) & (lap > 0.5 * min(r.b - r.a, 8))
            if hit.any():
                k = np.flatnonzero(hit)[np.argmax(lap[hit])]
                out[i] = old[k, 3]
        return out
