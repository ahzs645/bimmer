#!/usr/bin/env python3
"""What the LiDAR adds around the buildings: ground, trees, and buildings nobody has drawn.

    lidar.py [folder with dtm-1m.tif and dsm-1m.tif] [--to campus/source/lidar.npz]

Reads the 1 m rasters PGMaps publishes (LidarBC tile 093G086 4.4.4, flown
13 July 2024; EPSG:3157 metres, CGVD2013 heights) and checks them against the
digests in PGMaps' own campus-ground.json. Keeps only the campus:

    ground     bare earth in cm, one cell a metre, 0 where there is none
    building   0, or the number of a building PGMaps has no floors for
    roof       its roof above the ground, in dm
    bridge     1 where a deck spans the ground
    trees      [column, row, height in dm]: one per top of the canopy

It only has to run again if the survey changes: the result is in the repository.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
import tempfile
import urllib.request
from pathlib import Path

import numpy as np
import shapely as sh
from scipy import ndimage

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from source import PAGE  # noqa: E402

ADDRESS = "https://pgmaps.ahmadjalil.com/data/lidar-analysis/bc-093g086/"
WEST, NORTH = 511498, 5972415            # the rasters' own corner
BOX = 400, 489, 1118, 1393               # the campus in them: first column, first row, last, last
KNOWN = "187676", "187677", "187629"     # City outlines of the three buildings with floor plans
ROOFS = "building-candidates.geojson"


def utm(lng, lat):
    """Longitude and latitude -> EPSG:3157 (zone 10), by Krueger's series: good to a millimetre here."""
    a, f = 6378137.0, 1 / 298.257222101
    n = f / (2 - f)
    A = a / (1 + n) * (1 + n ** 2 / 4 + n ** 4 / 64)
    alpha = n / 2 - 2 * n ** 2 / 3 + 5 * n ** 3 / 16, 13 * n ** 2 / 48 - 3 * n ** 3 / 5, 61 * n ** 3 / 240
    e = np.sqrt(f * (2 - f))
    s, turn = np.sin(np.radians(lat)), np.radians(np.asarray(lng, float) + 123)
    t = np.sinh(np.arctanh(s) - e * np.arctanh(e * s))
    xi, eta = np.arctan2(t, np.cos(turn)), np.arctanh(np.sin(turn) / np.sqrt(1 + t * t))
    x = eta + sum(c * np.cos(2 * k * xi) * np.sinh(2 * k * eta) for k, c in enumerate(alpha, 1))
    y = xi + sum(c * np.sin(2 * k * xi) * np.cosh(2 * k * eta) for k, c in enumerate(alpha, 1))
    return 500000 + 0.9996 * A * x, 0.9996 * A * y


def raster(path):
    from PIL import Image
    Image.MAX_IMAGE_PIXELS = None
    x0, y0, x1, y1 = BOX
    return np.array(Image.open(path))[y0:y1, x0:x1].astype(float)


def outline(geometry):
    return sh.transform(sh.geometry.shape(geometry), lambda p: np.c_[utm(*p.T)])


def mask(shapes, like):
    r, c = np.indices(like)
    out = np.zeros(like, bool)
    for p in shapes:
        out |= sh.contains_xy(p, WEST + BOX[0] + c + .5, NORTH - BOX[1] - r - .5)
    return out


def buildings(height, roofs, known, least=60):
    """Whole buildings from flat patches of roof: join the patches of one, square off the edges."""
    like = height.shape
    seed = mask([p for p in roofs if p.area >= 25], like)
    blob = ndimage.binary_closing(np.pad(seed, 8), np.ones((9, 9)))[8:-8, 8:-8] & (height > 2.4)
    blob |= ndimage.binary_dilation(seed, iterations=2) & (height > 2.4)
    blob = ndimage.binary_opening(ndimage.binary_fill_holes(blob), np.ones((4, 4)))
    blob &= ~ndimage.binary_dilation(known, iterations=3)
    label, n = ndimage.label(blob)
    size = np.bincount(label.ravel(), minlength=n + 1)
    out, k = np.zeros(like, np.uint8), 0
    for i in range(1, n + 1):
        here = label == i
        # A real roof was seen over a good part of it; a clump of trees has none.
        if size[i] >= least and (seed & here).sum() > 0.35 * size[i]:
            k += 1
            out[here] = k
    return out


def tree_tops(height, keep_off, least=3.0):
    """One tree per top of the canopy. The taller it is, the wider its crown."""
    h = np.where(keep_off, 0, np.clip(height, 0, 45))
    smooth = ndimage.gaussian_filter(h, 0.7)
    r, c = np.nonzero((smooth == ndimage.maximum_filter(smooth, 3)) & (h > least))
    top = h[r, c]
    taken = np.zeros((h.shape[0] + 16, h.shape[1] + 16), bool)
    out = []
    for i in np.lexsort((c, r, -top)):
        reach = int(1 + top[i] / 14)
        y, x = r[i] + 8, c[i] + 8
        if not taken[y - reach:y + reach + 1, x - reach:x + reach + 1].any():
            taken[y, x] = True
            out.append((c[i], r[i], round(top[i] * 10)))
    return np.array(sorted(out, key=lambda t: (t[1], t[0])), np.uint16)


def extract(folder, root):
    want = json.loads((root / PAGE / "campus-ground.json").read_text())["inputs"]
    for name in ("dtm-1m.tif", "dsm-1m.tif"):
        got = hashlib.sha256((folder / name).read_bytes()).hexdigest()
        if got != want[name]:
            raise SystemExit(f"{name} is not the survey PGMaps' ground was made from")
    ground, top = raster(folder / "dtm-1m.tif"), raster(folder / "dsm-1m.tif")
    bare = ground > 0
    height = np.where(bare & (top > 0), top - ground, 0)
    known = mask([outline(json.loads((root / PAGE / f"unbc-{n}.geojson").read_text())["geometry"]) for n in KNOWN],
                 ground.shape)
    roofs = [outline(f["geometry"]) for f in json.loads((folder / ROOFS).read_text())["features"]]
    # A flat patch over a road is a bridge, not a roof.
    roads = sh.union_all([outline(f["geometry"]) for f in
                          json.loads((root / PAGE / "unbc-roads.geojson").read_text())["features"]
                          if f["properties"]["highway"] == "secondary"])
    spans = [p for p in roofs if p.distance(roads) < 6]
    deck = np.zeros(ground.shape, bool)
    if spans:
        whole = sh.union_all(spans).convex_hull.buffer(6)
        deck = mask([whole], ground.shape) & (height > 0.8) & mask([roads.buffer(9)], ground.shape)
        deck = ndimage.binary_opening(deck, np.ones((3, 3)))
    label = buildings(np.where(deck, 0, height), [p for p in roofs if p.distance(roads) >= 6], known)
    off = known | (label > 0) | deck
    off = ndimage.binary_dilation(off, iterations=1)
    trees = tree_tops(height, off)
    return dict(west=WEST + BOX[0], north=NORTH - BOX[1], ground=np.where(bare, np.rint(ground * 100), 0).astype("<u4"),
                building=label, roof=np.where((label > 0) | deck, np.clip(np.rint(height * 10), 0, 255), 0).astype("u1"),
                bridge=deck.astype("u1"), trees=trees)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("folder", nargs="?", type=Path, help="default: download them")
    ap.add_argument("--source", type=Path, default=Path("campus/source"))
    ap.add_argument("--to", type=Path, default=Path("campus/source/lidar.npz"))
    a = ap.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        folder = a.folder or Path(tmp)
        if a.folder is None:
            for name in ("dtm-1m.tif", "dsm-1m.tif", ROOFS):
                urllib.request.urlretrieve(ADDRESS + name, folder / name)
        got = extract(folder, a.source)
    # Row differences pack to a quarter of the size.
    g = got.pop("ground").astype("<i4")
    got["ground"] = np.diff(g, axis=1, prepend=0).astype("<i4")
    np.savez_compressed(a.to, **got)
    print(f"{g.shape[1]} x {g.shape[0]} m, {(g > 0).mean():.1%} with ground, {len(got['trees'])} trees, "
          f"{got['building'].max()} buildings without plans -> {a.to} ({a.to.stat().st_size / 1e6:.1f} MB)")


if __name__ == "__main__":
    main()
