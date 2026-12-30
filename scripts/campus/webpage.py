#!/usr/bin/env python3
"""The web page's data, pictures and downloads, all from one finished build.

    webpage.py out/campus out/page [--client folder with minecraft-web-client]

    index.html, map.js        from campus/page
    data/campus.json          rooms, floors, paths, in the world's own coordinates
    img/*.png                 one pixel a block: the site from above, its slopes, every floor
    downloads/                the world, and a schematic of each building

The page needs no server: any static host will do. `make campus-page` also puts
the browser client under play/, with the world in it.
"""
from __future__ import annotations

import argparse
import collections
import json
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np
from PIL import Image
from scipy import ndimage

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import picture  # noqa: E402
import pieces  # noqa: E402
import under  # noqa: E402

BASE_Y = 4                       # export_anvil.js sets the lowest block here
FLOORS = "B", "1", "2", "3", "4", "5"
NAMES = {"03": "Charles J. McCaffray Hall", "04": "Research Laboratory", "05": "Geoffrey R. Weller Library",
         "06": "Conference Centre", "07": "Agora", "08": "Teaching Laboratory", "09": "Northern Medical",
         "10": "Teaching and Learning Centre", "11": "Forestry Laboratory", "14": "Northern Sport Centre"}
SLOPES = (0.05, 1 / 12, 0.20, 0.35)     # where PGMaps' path classes break, then two for open ground
TINT = [(231, 236, 222), (201, 219, 182), (240, 205, 120), (226, 138, 66), (163, 52, 38)]
OUTDOORS = {"grass_block", "dirt", "andesite", "andesite_slab", "polished_deepslate", "polished_deepslate_slab",
            "stone_brick_slab", "spruce_leaves", "birch_leaves", "spruce_log", "birch_log", "stone_brick_wall"}


def slope_picture(ground):
    h = ground["true"]
    known = np.isfinite(h)
    near = ndimage.distance_transform_edt(~known, return_distances=False, return_indices=True)
    gz, gx = np.gradient(ndimage.gaussian_filter(h[near[0], near[1]], 1.5))
    steep = np.hypot(gx, gz)
    out = np.zeros((*h.shape, 4), np.uint8)
    out[..., :3] = np.array(TINT, np.uint8)[np.digitize(steep, SLOPES)]
    shade = np.clip(1 + 0.55 * (gx + gz), 0.75, 1.12)[..., None]
    out[..., :3] = np.clip(out[..., :3] * shade, 0, 255)
    out[..., 3] = 255 * (known & (ground["feet"] >= 0))
    share = np.bincount(np.digitize(steep, SLOPES)[known & (ground["feet"] >= 0)], minlength=5)
    return Image.fromarray(out), (100 * share / share.sum()).round().astype(int).tolist()


def floor_picture(g, names, colour, rooms):
    """One storey of every building at once: each spot at the height of its nearest room."""
    want = np.zeros((g.shape[0], g.shape[2]), int)
    for r in rooms:
        for x, y, z in r["cells"]:
            want[x, z] = y
    dist, near = ndimage.distance_transform_edt(want == 0, return_indices=True)
    want = np.where(dist <= 5, want[near[0], near[1]], 0)
    out = np.zeros((g.shape[2], g.shape[0], 4), np.uint8)
    outside = [i for i, n in enumerate(names) if n in OUTDOORS]
    for y in np.unique(want[want > 0]):
        here = (want == y).T
        out[here, :3] = picture.plan(g, names, colour, int(y), rooms=rooms)[here]
        solid = np.isin(g[:, y - 1:y + 2], [0, *outside], invert=True).any(1).T
        out[here, 3] = 255 * solid[here]
    return Image.fromarray(out)


def walks(places, rows, ground):
    """Each path as points with the steepness of the ground there: 0 easy, 1 as a ramp, 2 steeper."""
    kind, true = ground["kind"], ground["true"]
    out = []
    by = {r["path"]: r for r in rows}
    for p in places["paths"]:
        if p["id"] not in by:                        # the ways under the campus have no slope to show
            continue
        c = np.array(p["cells"])
        if len(c) < 2:
            continue
        h = np.array([true[z, x] for x, _, z in c])
        run = np.r_[0, np.cumsum(np.hypot(*np.diff(c[:, [0, 2]], axis=0).T))]
        at = np.interp(run + 4, run, h) - np.interp(run - 4, run, h)
        grade = np.abs(at) / np.maximum(np.minimum(run + 4, run[-1]) - np.maximum(run - 4, 0), 1)
        line, cut = [], np.r_[0, np.hypot(*np.diff(c[:, [0, 2]], axis=0).T)] > 6
        for i in range(0, len(c)):
            if i % 3 == 0 or i == len(c) - 1 or cut[i]:
                line.append([int(c[i, 0]), int(c[i, 2]), int(np.digitize(grade[i], (0.05, 1 / 12))), int(cut[i])])
        r = by[p["id"]]
        out.append(dict(id=p["id"], name=p["name"], line=line, **{k: r[k] for k in ("metres", "climb", "steepest", "easy", "ramp", "steep")}))
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("build", type=Path)
    ap.add_argument("site", type=Path)
    ap.add_argument("--no-downloads", action="store_true", help="pictures and data only")
    a = ap.parse_args()
    for d in ("data", "img", "downloads"):
        (a.site / d).mkdir(parents=True, exist_ok=True)
    for f in ("index.html", "map.js"):
        shutil.copyfile(HERE.parent.parent / "campus/page" / f, a.site / f)
    places, stairs, report, audit, rows = (json.loads((a.build / f"{n}.json").read_text())
                                           for n in ("places", "stairs", "report", "audit", "paths"))
    ground = np.load(a.build / "ground.npz")
    g, names, colour = picture.grid(a.build / "blocks.csv")
    outside = colour.copy()
    for i, n in enumerate(names):
        outside[i] = picture.OUTSIDE.get(n, colour[i])
    top = picture.overview(g, names, outside)
    clear = (g > 0).any(1).T
    Image.fromarray(np.dstack([top, 255 * clear.astype(np.uint8)])).save(a.site / "img/site.png", optimize=True)
    slopes, share = slope_picture(ground)
    slopes.save(a.site / "img/slope.png", optimize=True)
    by = collections.defaultdict(list)
    for r in places["inside"]:
        if r["cells"]:
            by[r["storey"]].append(r)
    for f in FLOORS:
        floor_picture(g, names, colour, by[f]).save(a.site / f"img/floor-{f}.png", optimize=True)
    low = [int(v) for v in np.argwhere(g > 0).min(0)]
    called = {r["number"]: r["name"] for r in places["rooms"]}
    rooms, spots = [], collections.defaultdict(list)
    for f in FLOORS:
        for r in sorted(by[f], key=lambda r: r["number"]):
            c = np.array(r["cells"])
            mid = c[np.hypot(*(c[:, [0, 2]] - c[:, [0, 2]].mean(0)).T).argmin()]
            number = r["number"]
            name = called.get(number, "")
            if " " in number:                        # the detached buildings' rooms without a number
                number, name = number.split("-")[0], number.split(" ", 1)[1].rsplit(" ", 1)[0]
            for y, z, x, n, _ in pieces.runs({tuple(q): "r" for q in r["cells"]}):
                spots[f].append([len(rooms), x, z, n])
            rooms.append([number, name, f, *(int(v) for v in mid), len(c)])
    drawn = {(r[0], r[2]) for r in rooms}
    for r in places["rooms"]:                        # known by its door alone: no outline in the plans
        f, at = r["storey"].split("-")[-1], places["nodes"][r["entries"][0]] if r["entries"] else None
        if at and (r["number"], f) not in drawn:
            rooms.append([r["number"], r["name"], f, *at, 0])
    below = [p for p in places["paths"] if p["name"].startswith(under.UNDER)]
    for p in below:
        rooms.append(["Below", p["name"].split(" · ")[1], FLOORS[0], *p["cells"][-1], 0])
    data = dict(
        size=[g.shape[0], g.shape[2]], shift=[-low[0], BASE_Y - low[1], -low[2]], floors=FLOORS, buildings=NAMES,
        spawn=report["spawn"], rooms=rooms, spots=spots, paths=walks(places, rows, ground), slopes=share,
        undrawn=[dict(at=v["at"], height=v["height"]) for v in report["undrawn"].values() if "at" in v],
        stairs=[[s["id"], *s["path"][0], s["path"][-1][1] - s["path"][0][1]] for s in stairs["stairs"] if s["option"] != "lift"],
        count=dict(blocks=report["blocks"], trees=report["trees"]["birch"] + report["trees"]["spruce"],
                   stairs=audit["stairs"]["total"], rooms=audit["rooms"]["reached"], paths=audit["paths"]["total"] - len(below),
                   undrawn=sum("at" in v for v in report["undrawn"].values()), size=report["size"]),
        source=json.loads((HERE.parent.parent / "campus/source/SOURCE.json").read_text())["date"][:10])
    downloads = []
    if not a.no_downloads:
        folder = a.site / "downloads"
        for code, name in NAMES.items():
            # Only the building: its storeys, from the pieces already split.
            world = {p: b for p, b in pieces.join(a.build / "pieces", [code]).items()}
            pieces.write_blocks(a.build / "one.csv", world)
            subprocess.run([sys.executable, HERE.parent / "blocks_to_minecraft.py", a.build / "one.csv",
                            folder / f"unbc-{code}.schem", "--format", "schem"], check=True, stdout=subprocess.DEVNULL)
            downloads.append(dict(file=f"unbc-{code}.schem", what=f"{code} {name}", blocks=len(world)))
        for f in folder.glob("*.summary.json"):
            f.unlink()
        if (a.build / "world.zip").exists():
            shutil.copyfile(a.build / "world.zip", folder / "unbc-campus.zip")
            downloads.insert(0, dict(file="unbc-campus.zip", what="The whole campus", blocks=report["blocks"]))
        rust = a.build / "rustcraft" / "unbc-campus.zip"
        if rust.exists():
            shutil.copyfile(rust, folder / "unbc-campus-rustcraft.zip")
            downloads.insert(1, dict(file="unbc-campus-rustcraft.zip", what="The whole campus, for Rustcraft", blocks=report["blocks"]))
        for d in downloads:
            d["mb"] = round((folder / d["file"]).stat().st_size / 1e6, 1)
            d["kb"] = round((folder / d["file"]).stat().st_size / 1e3)
    data["downloads"] = downloads
    (a.site / "data/campus.json").write_text(json.dumps(data, separators=(",", ":")))
    print(f"{len(rooms)} rooms, {len(data['paths'])} paths, {len(downloads)} downloads -> {a.site}")


if __name__ == "__main__":
    main()
