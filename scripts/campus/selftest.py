#!/usr/bin/env python3
"""The whole compiler on a made-up building, and proof that the audit can fail.

Two storeys, one wing on the grid and one turned 30 degrees, with a straight
stair, a switchback in the turned wing and a spiral. No PGMaps data needed.
Runs the real-physics walker too when walker/node_modules is installed.
"""
from __future__ import annotations

import gzip
import json
import struct
import pickle
import shutil
import subprocess
import sys
import tempfile
import types
import zipfile
from pathlib import Path

import numpy as np
import shapely as sh
from scipy import ndimage
from shapely import affinity

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import audit as checks  # noqa: E402
import build
import correct  # noqa: E402
import edits  # noqa: E402
import under  # noqa: E402
import rustcraft  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import play  # noqa: E402
import finish  # noqa: E402
import canopies  # noqa: E402
import fronts  # noqa: E402
import fetch  # noqa: E402
import halls  # noqa: E402
import square  # noqa: E402
import layout  # noqa: E402
import grounds  # noqa: E402
import insides  # noqa: E402
import drawn  # noqa: E402
import outdoors  # noqa: E402
import shells  # noqa: E402
import pieces  # noqa: E402
import source  # noqa: E402
import stairs as st  # noqa: E402
import trees  # noqa: E402

RISE = 4000
TURN = 30


def turned(shape):
    """Into the frame of the wing that is off the grid."""
    return affinity.translate(affinity.rotate(shape, TURN, origin=(0, 0)), 31.2, -3)


def ring(x0, z0, x1, z1, t=0.2):
    return sh.box(x0, z0, x1, z1).difference(sh.box(x0 + t, z0 + t, x1 - t, z1 - t))


def treads(place, lo, n):
    return [(lo + int(round((i + 1) * RISE / n)), place(i)) for i in range(n)]


def make_plan(moved=0.0, renumber=()):
    """`moved` shifts the wall between rooms 1 and 2 of the straight wing east."""
    n = 26
    straight = treads(lambda i: sh.box(3 + i * .28, 1, 3.3 + i * .28, 2.6), 0, n)

    def back_and_forth(i):
        if i < 12:
            return turned(sh.box(3.0 + i * .28, 1, 3.28 + i * .28, 2.4))
        if i == 12:
            return turned(sh.box(3 + 12 * .28, 1, 8.0, 4))
        return turned(sh.box(3.0 + (24.6 - i) * .28, 2.6, 3.28 + (24.6 - i) * .28, 4))
    switchback = treads(back_and_forth, 0, 25)

    def wedge(i):
        a = np.radians(np.linspace(i * 15, i * 15 + 15, 4))
        return sh.Polygon([(20 + r * np.cos(t), 9 + r * np.sin(t)) for r, ts in ((2, a), (.4, a[::-1])) for t in ts])
    spiral = treads(wedge, 0, n)
    wells = [sh.box(3, 1, 10.6, 2.6), turned(sh.box(3, 1, 8, 4)), sh.Point(20, 9).buffer(2.05)]

    storeys = {}
    for k, base in enumerate((0, RISE)):
        a, b = sh.box(0, 0, 26, 12), turned(sh.box(0, 0, 20, 10))
        floor = sh.union_all([a, b])
        if k:
            floor = floor.difference(sh.union_all(wells))
        at = [0, 4, 8 + moved, 12, 16]
        rooms = {f"A{k}{i}": sh.box(at[i] + .2, 7.2, at[i + 1], 11.8) for i in range(4)}
        rooms |= {f"B{k}{i}": turned(sh.box(4 * i + 4.2, 6.2, 4 * i + 8, 9.8)) for i in range(3)}
        walls = [ring(0, 0, 26, 12), turned(ring(0, 0, 20, 10)), sh.box(0, 7, 16, 7.2), turned(sh.box(4, 6, 20, 6.2))]
        walls += [sh.box(x, 7, x + .2, 12) for x in at[1:]]
        walls += [turned(sh.box(4 * i, 6, 4 * i + .2, 10)) for i in range(1, 5)]
        doors = [(base, sh.box(4 * i + 1.5, 7, 4 * i + 2.5, 7.2), "door") for i in range(4)]
        doors += [(base, turned(sh.box(4 * i + 5.5, 6, 4 * i + 6.5, 6.2)), "door") for i in range(2)]   # B?2 has none
        rooms = {dict(renumber).get(name, name): p for name, p in rooms.items()}
        link = sh.box(24, 3.0, 30, 5.4)
        body = sh.union_all(walls).difference(link).difference(sh.union_all([d for _, d, _ in doors]))
        if not k:
            front = sh.box(12, 0, 13.6, .2)
            body = body.difference(front)
            doors.append((base, front, "exterior"))
        body = body.intersection(sh.union_all([a, b]))
        storeys[str(k + 1)] = dict(
            storey=str(k + 1), levels=[base], glass=[], seats=[], rails=[],
            slabs=[(base, "floor", p) for p in sh.get_parts(sh.union_all([floor, link]))]
            + [(base, "office", p) for p in rooms.values()],
            walls=[(base, p) for p in sh.get_parts(body) if p.geom_type == "Polygon"], doors=doors,
            treads=[(h, p, False) for h, p in straight + switchback + spiral] if not k else [],
            rooms={name: (base, p) for name, p in rooms.items()})
    spots, index = [], {}
    for s, v in storeys.items():
        for name, (_, p) in v["rooms"].items():
            index[name] = len(spots)
            spots.append((int(s) - 1, p.centroid.x * 1000, p.centroid.y * 1000))
    pos = np.array(spots)
    raw = dict(storeys=["1", "2"], targets=dict(stairs=[]), others=[],
               rooms=[[name, name, name, "T", spots[i][0], *spots[i][1:], [i]] for name, i in index.items()])
    graph = dict(raw=raw, storeys=["1", "2"],
                 nodes=dict(storey=pos[:, 0].astype(int), x=pos[:, 1], z=pos[:, 2], height=np.full(len(pos), 100)),
                 edges={"from": [0] + [1] * (len(pos) - 2), "to": [1] * (len(pos) - 1),
                        "length": [1000] * (len(pos) - 1), "kind": [0] * (len(pos) - 1)})
    gx, gz = np.meshgrid(np.arange(-30, 80, 2.0), np.arange(-30, 50, 2.0))
    return dict(storeys=storeys, graph=graph, lifts={}, entrances=[], bases={"1": 0, "2": RISE},
                table={0: 0, RISE: 1}, ground=np.c_[gx.ravel(), gz.ravel(), np.zeros(gx.size)])


def make(plan, out, keep):
    before = layout.Layout.load(keep / "layout")
    b = build.Builder(plan, before=before)
    layout.Layout.of(b.map, b.layers).save(keep / "layout")
    b.lay_out()
    b.build(out)
    return b


def edits_survive(tmp):
    """Build in the game, change the source, and look where everything went."""
    keep, one, two = tmp / "kept" / "main", tmp / "one", tmp / "two"
    (tmp / "kept" / "things").mkdir(parents=True)
    (tmp / "kept" / "things" / "desk.json").write_text(json.dumps(dict(blocks=[
        [0, 0, 0, "minecraft:oak_stairs[facing=north,half=bottom]"], [1, 0, 0, "minecraft:bookshelf"]])))
    (keep / "edits").mkdir(parents=True)
    (keep / "edits" / "desks.json").write_text(json.dumps(dict(things=[
        dict(thing="desk", room="A03", storey="1", corner="nw", at=[1, 0, 1], turn=90)])))
    make(make_plan(), one, keep)
    edits.apply(one, keep)
    good = check(pieces.split(one, keep) and pieces.join(keep) == pieces.read_blocks(one / "blocks.csv"),
                 "the pieces put together are the build, block for block")

    def room(out, name):
        x0, y, z0, x1, _, z1 = edits.Place(out, keep).rooms[name, "1"]
        return x0, y, z0, x1, z1
    x0, y, z0, x1, z1 = room(one, "A01")
    world = pieces.read_blocks(one / "blocks.csv")
    gold, wool, east = "minecraft:gold_block", "minecraft:red_wool", "minecraft:oak_stairs[facing=east,half=bottom]"
    good &= check(world.get((room(one, "A03")[0] + 1, y, room(one, "A03")[2] + 1)) == east, "a thing from the library, turned")
    fx, _, fz, *_ = room(one, "A00")
    bx, _, bz, *_ = room(one, "B00")
    ax, _, az, *_ = room(one, "A02")
    stair = json.loads((one / "stairs.json").read_text())["stairs"][0]["path"][1]
    played = dict(world)
    played |= {(x0, y, z0): gold, (x1, y, z1): wool, (fx, y, fz): gold, (bx, y, bz): wool, (ax, y, az + 2): gold,
               (stair[0], stair[1] + 1, stair[2]): "minecraft:stone"}
    played = {(x + 100, y + 7, z - 40): b.replace("open=false", "open=true") for (x, y, z), b in played.items()}
    pieces.write_blocks(tmp / "played.csv", played)
    edits.capture(one, keep, tmp / "played.csv")
    first = (keep / "edits" / edits.CAPTURED).read_text()
    good &= check(len(json.loads(first)["things"]) == 6, "six things found in a world standing somewhere else")
    edits.capture(one, keep, tmp / "played.csv")
    good &= check(first == (keep / "edits" / edits.CAPTURED).read_text(), "keeping the same world twice changes nothing")
    rows = json.loads((one / "edits.json").read_text())
    good &= check(sum(r["left"] for r in rows) == 1 and any("stair" in w for r in rows for w in r["why"]),
                  "a block on a stair is kept in the file and out of the world")

    make(make_plan(), two, keep)
    good &= check((two / "base.csv").read_bytes() == (one / "base.csv").read_bytes(), "the same source gives the same blocks")
    b = make(make_plan(moved=1.0, renumber=[("B00", "B09")]), two, keep)
    good &= check(sum(r["rerouted"] for r in b.report["snap"].values()) == 0, "no other wall moved when one did")
    rows = edits.apply(two, keep)
    now = pieces.read_blocks(two / "blocks.csv")
    X0, _, Z0, X1, Z1 = room(two, "A01")
    good &= check((X0, Z0, Z1, X1) == (x0, z0, z1, x1 + 1), "the room grew by the block its wall moved")
    good &= check(now.get((X0, y, Z0)) == gold and now.get((X1, y, Z1)) == wool,
                  "what stood by the moved wall went with it, the rest stayed")
    good &= check(now.get((fx, y, fz)) == gold and now.get((bx, y, bz)) == wool, "a renumbered room keeps its things")
    good &= check(any("no longer on floor" in w for r in rows for w in r["why"]), "and is reported")
    code, _ = audit(two)
    return good & check(code == 0, "every stair and room is still reached with the edits in")


def earth_kept(tmp):
    """Through a real save: what was dug out of the earth, and built in it, and nothing else."""
    mc = HERE.parents[1] / "renderers" / "mcweb"
    if not (mc / "node_modules").is_dir():
        print("skip  digging in the earth (cd renderers/mcweb && npm ci)")
        return True
    keep, out = tmp / "kept" / "main", tmp / "one"
    base = pieces.read_blocks(out / "base.csv")
    size = [max(p[i] for p in base) + 1 for i in (0, 2)]
    names = [under.M + n for n in under.EARTH]
    vol = np.zeros((*size, 9), np.uint8)
    x0, _, z0, *_ = edits.Place(out, keep).rooms["A01", "1"]
    first = [min(p[i] for p in base) for i in range(3)]
    vol[:] = under.ID["deepslate"]                  # over the roofs, for once: there is nothing under this map
    y0 = max(p[1] for p in base) + 4
    with gzip.open(out / "earth.gz", "wb") as fh:
        fh.write(json.dumps(dict(size=list(vol.shape), y0=y0, names=names, shift=[-first[0], 4 - first[1], -first[2]])).encode()
                 + b"\n" + vol.tobytes())
    edits.apply(out, keep)
    want = pieces.read_blocks(out / "blocks.csv")
    hole, gold = (x0, y0 + 3, z0), (x0 + 1, y0 + 3, z0)

    def export(name, blocks, dug):
        pieces.write_blocks(tmp / "now.csv", blocks)
        pieces.write_blocks(tmp / "now_dug.csv", dug)
        subprocess.run(["node", mc / "export_anvil.js", tmp / "now.csv", "--out", tmp / name, "--no-floor", "--earth", out / "earth.gz",
                        "--dug", tmp / "now_dug.csv"], check=True, stdout=subprocess.DEVNULL)
        edits.capture(out, keep, tmp / name)
        return (keep / "edits" / edits.CAPTURED).read_text()
    before = (keep / "edits" / edits.CAPTURED).read_text()
    good = check(export("same", want, {}) == before, "earth nobody touched is nobody's work")
    after = export("dug", want | {gold: "minecraft:gold_block"}, {hole: "minecraft:air"})
    now, dug = pieces.read_blocks(out / "blocks.csv"), pieces.read_blocks(out / "dug.csv")
    good &= check(now == want | {gold: "minecraft:gold_block"} and list(dug) == [hole], "a hole dug in the earth, and gold in it, are kept")
    good &= check(export("again", now, dug) == after, "and kept once")
    return good & check(export("filled", want, {}) == before, "a hole filled again is forgotten")


def other_game(tmp):
    """The world of Rustcraft, read back from its files: the blocks that were meant, where they were meant."""
    out = tmp / "one"
    vol, lo, names, kinds, told = rustcraft.export(out, tmp / "rust" / "campus")
    back = np.zeros_like(vol)
    for path in (tmp / "rust" / "campus" / "chunks").glob("*.region"):
        data, corner = path.read_bytes(), np.array([int(v) for v in path.stem.split("_")]) * 8
        for k, slot in enumerate(np.ndindex(8, 8, 8)):
            at, n = struct.unpack_from("<II", data, 4 + 8 * k)
            if not n:
                continue
            raw, i, cells = data[at + 4:at + n], 0, []
            if raw[0] >> 4 == 15:                        # literals of lz4: their number, then themselves
                i = 1
                while raw[i] == 255:
                    i += 1
            raw = raw[i + 1:]
            assert len(raw) == struct.unpack_from("<I", data, at)[0]

            def number(i):
                return (raw[i], i + 1) if raw[i] < 251 else (struct.unpack_from("<H", raw, i + 1)[0], i + 3)
            runs, i = number(0)
            for _ in range(runs):
                length, i = number(i) if runs < 4096 else (1, i)
                if raw[i]:
                    what, i = number(i + 1)
                    cells += [kinds.index((names[what], raw[i])) + 1] * length
                    i += 3
                else:
                    cells, i = cells + [0] * length, i + 1
            c = (corner + slot) * 16 - lo
            back[tuple(slice(v, v + 16) for v in c)] = np.array(cells, np.uint8).reshape(16, 16, 16)
    good = check((back == vol).all() and not told["left_out"], f"a world of Rustcraft holds the same {told['blocks']} blocks")
    # A plate beside a wall leaves too little there, and the one on top of it goes too; beside a second block it stays.
    plate, wall = "minecraft:iron_trapdoor[facing=east,half=bottom,open=true,powered=false,waterlogged=false]", "minecraft:stone"
    lane = {(0, 0, 0): plate, (0, 1, 0): plate, (1, 0, 0): wall, (0, 0, 5): plate, (2, 0, 5): wall}
    good &= check(rustcraft.tight(lane) == {(0, 0, 0), (0, 1, 0)}, "a thin plate in a way one wide stays out of Rustcraft")
    shapes = [b for b in pieces.read_blocks(out / "blocks.csv").values() if "_stairs" in b or "_door" in b]
    return good & check(all(("stairs" in b) == ("stairs" in rustcraft.translate(b)[0]) for b in shapes), "stairs are stairs there, and doors doors")


def either_game(tmp):
    """play.py: a world goes into saves/ once, and a newer one leaves the played one where it can be found."""
    saves, good = tmp / "saves", True
    zips = [tmp / "rust" / "campus.zip", tmp / "newer.zip"]
    with zipfile.ZipFile(zips[0]) as a, zipfile.ZipFile(zips[1], "w") as b:
        for i in a.infolist():
            b.writestr(i, a.read(i) + (b"\n" if i.filename.endswith("world.ron") else b""))
    at = play.put(zips[0], "unbc-campus", saves)
    (at / "mine").write_text("built by hand")
    play.put(zips[0], "unbc-campus", saves)
    good &= check((at / "mine").exists() and (at / "world.ron").exists() and len(list(saves.iterdir())) == 1, "playing again finds the world as it was left")
    play.put(zips[1], "unbc-campus", saves)
    old = [p for p in saves.iterdir() if p != at]
    return good & check(len(old) == 1 and (old[0] / "mine").exists() and (at / "world.ron").exists() and not (at / "mine").exists(),
                        "a newer campus comes beside the played one")


def rules_hold():
    """campus/straight.json: what is named there turns square as one solid piece."""
    plan = make_plan()
    hall, wing = sh.box(-.5, -.5, 26.5, 12.5), turned(sh.box(-.5, -.5, 20.5, 10.5)).difference(sh.box(-1, -1, 26.5, 13))
    area = [[float(v) for v in p] for p in wing.exterior.coords]
    good = True
    for quarter in (0, 1):
        rules = [dict(name="hall", area=[list(p) for p in hall.exterior.coords]),
                 dict(name="wing", area=area, parallel_to="hall", quarter=quarter)]
        m = correct.straighten(plan, rules=rules)
        bent, tilt, gone = [], [], []
        for s in plan["storeys"].values():
            on, rooms = m.on(s["storey"]), []
            for name, (_, p) in s["rooms"].items():
                q = on.shape(p)
                box = q.minimum_rotated_rectangle
                bent.append(abs(q.area - p.area) / p.area + 1 - q.area / box.area)
                (ax, ay), (bx, by) = box.exterior.coords[:2]
                tilt.append(abs((np.degrees(np.arctan2(by - ay, bx - ax)) + 45) % 90 - 45))
                rooms.append(q.buffer(-.05))
            gone += [a.intersection(b).area for i, a in enumerate(rooms) for b in rooms[:i]]
        good &= check(max(bent) < .06 and max(tilt) < 3, f"rules: no room bends by a quarter block, all stand square (quarter {quarter})")
        good &= check(max(gone) < .05, "rules: and none on top of another")
        # The plan's wing leaves the hall eastward; a quarter more and it goes north or south.
        a, b = m.on("1").forward(np.array([[*turned(sh.Point(1, 5)).coords[0]], [*turned(sh.Point(19, 5)).coords[0]]]))
        good &= check((abs(b[0] - a[0]) > abs(b[1] - a[1])) == (quarter == 0), f"rules: the wing goes {'round a corner' if quarter else 'straight on'}")
    try:
        correct.straighten(plan, rules=[dict(name="wing", area=area, parallel_to="nothing")])
        return check(False, "rules: a wrong name is told")
    except SystemExit:
        return good


def plan_amended(tmp):
    """campus/straight.json: what is missing gets a floor, a screen in a hall is glass, and nothing else changes."""
    storey = dict(storey="1", levels=[0], glass=[], doors=[], slabs=[(0, "floor", sh.box(0, 0, 10, 10)), (0, "floor", sh.box(14, 0, 24, 10))],
                  walls=[(0, sh.box(4, 2, 4.1, 6)), (0, sh.box(6, 2, 6.4, 6)), (0, sh.box(15, 2, 15.1, 6))])
    plan, rules = dict(storeys={"1": storey}), tmp / "straight.json"
    square = lambda *b: [list(p) for p in sh.box(*b).exterior.coords]            # noqa: E731
    rules.write_text(json.dumps(dict(floor=[dict(storey="1", area=[[10, 0], [14, 0], [14, 10], [10, 10]])],
                                     screens=[dict(storeys=["1"], area=square(0, 0, 10, 10))], clear=[dict(area=square(14, 0, 24, 10))])))
    new = correct.amended(plan, rules)["storeys"]["1"]
    whole = sh.union_all([p for *_, p in new["slabs"]])
    good = check(abs(whole.area - 240) < .01 and whole.geom_type == "Polygon", "rules: `floor` joins two floors, and lies under neither")
    good &= check([round(p.area, 1) for _, p in new["glass"]] == [.4] and len(new["walls"]) == 1, "rules: `screens` turns the thin wall to glass, `clear` takes one away")
    return good & check(len(storey["walls"]) == 3 and len(storey["slabs"]) == 2, "rules: the plan as read stays as it was")


def corner_squared():
    """campus/straight.json: a slanting hallway gets square corners, and the room beside it grows to its wall."""
    room, slant = sh.box(6, 0, 16, 20), sh.Polygon([(0, 0), (3, 0), (6, 20), (3, 20)])
    room = room.union(sh.Polygon([(3.2, 0), (6, 0), (6, 18.5)]))
    parts = dict(walls=[sh.LineString([(3.1, 0), (6.1, 20)]).buffer(.1), sh.LineString([(0, 0), (3, 20)]).buffer(.1)], glass=[], doors=[sh.box(4.1, 9, 5.1, 10)])

    class Still:                                      # a map that moves nothing
        pieces = [(sh.box(-50, -50, 50, 50), 0, 0, 0, 0)]
        exactly = staticmethod(lambda k, pts: np.array(pts, float))
        shape = staticmethod(lambda p: p)
    rule = dict(of=[5, 5], wide=2, hall=[[1, 0], [1, 20]], area=[[-.3, -.2], [3.5, -.2], [6.4, 20.2], [2.6, 20.2]])
    slabs = build.square_off(rule, Still, parts, [(0, "office", room), (0, "floor", slant)], [])
    office = sh.union_all([p for _, use, p in slabs if use == "office"])
    good = check(abs(office.bounds[0] - 2) < .4 and office.area > room.area + 10, "rules: `corners` lets the room grow to the straight hallway")
    x = parts["doors"][0].centroid.x
    slope = [p for p in parts["walls"] if min(p.bounds[2] - p.bounds[0], p.bounds[3] - p.bounds[1]) > 1.2 and sh.area(p) > .7 * sh.area(sh.box(*p.bounds))]
    return good & check(abs(x - 2) < .4 and not slope, f"rules: its door goes along, to x {x:.1f}")


def detours_seen():
    """A door that leads nowhere is noticed, though everything is still reached the long way."""
    good = True
    for gap, name in ((3, "open"), (38, "shut")):
        K = np.zeros((9, 5, 40), np.uint8)
        K[:, 0] = checks.SOLID
        K[4, :4] = checks.SOLID
        K[4, 1:4, gap] = checks.AIR
        label, links, number = checks.flood(K, np.zeros_like(K), graph=True)
        around, legs = checks.detours(dict(nodes=[[2, 1, 3], [6, 1, 3]], edges=[[0, 1, 0, 4000]]), number, links)
        good &= check(label.max() == 0 or (label == label[2, 1, 3]).sum() > 600, f"detours: all of it is joined, {name}")
        good &= check(legs == 1 and len(around) == (name == "shut"), f"detours: the way is {name}")
    return good


def joints_close():
    """A wall and a floor that lie across the joint of two pieces are still one when the pieces part."""
    m = correct.Map(0, 0, 1.0, *np.meshgrid(np.arange(41.), np.arange(21.)), np.zeros((21, 41)), np.ones((21, 41), bool))
    m.X[:, 20:] += 4
    m.pieces = [(sh.box(-1, -1, 19.8, 21), 0, 0, 0, None), (sh.box(20.2, -1, 41, 21), 0, 4, 1, None)]
    wall, floor = m.shape(sh.box(5, 5, 35, 5.2), solid=True), m.shape(sh.box(5, 5, 35, 15))
    good = check(wall.geom_type == "Polygon" and floor.geom_type == "Polygon" and floor.area > 335, "joints: a wall and a floor across one stay whole")
    m.openings = [(sh.box(19, -1, 25, 21), None, None)]
    return good & check(m.shape(sh.box(5, 5, 35, 5.2), solid=True).geom_type == "MultiPolygon", "joints: but no wall crosses a hall let open")


def walls_square():
    """A slanted wall with a door between two rooms: straight arms, the same two rooms, and the door still between them."""
    H, W = 24, 30
    walls = np.zeros((H, W), bool)
    walls[[2, 21]] = walls[:, [2, 27]] = True
    walls[:2] = walls[22:] = walls[:, :2] = walls[:, 28:] = False
    for r in range(3, 21):                                   # one block over for every two down
        walls[r, 11 + min(max((r - 6) // 2, 0), 5)] = True
    inside = np.zeros((H, W), bool)
    inside[3:21, 3:27] = True
    floor = inside & ~walls
    layer = types.SimpleNamespace(walls=walls, mass=np.zeros((H, W), bool), names=["deck", "other"], use=np.ones((H, W), int), level=np.where(floor, 0, -99),
                                  near=np.zeros((H, W), int), wall={(int(r), int(c)): False for r, c in np.argwhere(walls)}, seats={}, swaps=[])
    none, cross = np.zeros((H, W), bool), next(q for q in np.argwhere(walls) if q[0] == 11 and 2 < q[1] < 27)
    doors = [(0, cross[0] + .5, cross[1] + .5, 1, (0.0, 1.0))]
    slanted = square.crooked(walls)
    what = [square.one(layer, m, none, none, none, doors, np.zeros((H, W), bool), none, 4) for m, _ in slanted]
    two, n = square.ndimage.label(~layer.walls & inside)
    good = check(what == ["done"] and not square.crooked(layer.walls) and n == 2 and min(np.bincount(two.ravel())[1:]) > 100,
                 "walls: a slanted one between two rooms gets square corners")
    axis, cells = layer.seats.get(0, (0, []))
    r, c = cells[0] if cells else (0, 0)
    sides = {int(two[r, c - 1]), int(two[r, c + 1])} if axis == 0 else {int(two[r - 1, c]), int(two[r + 1, c])}
    return check(layer.walls[r, c] and sides == {1, 2}, "walls: and its door still joins the two") and good


def rooms_shut():
    """A doorway without a door gets one, a wide mouth a glass front, a lost wall is wall again, a big opening stays."""
    H, W = 24, 60
    w = build.World((H, W), -2, 8)
    walls = np.zeros((H, W), bool)
    walls[[2, 12, 20]] = walls[:, [2, 15, 30, 44, 57]] = True
    walls[13:20] = False
    walls[13:20, [2, 57]] = True
    walls[12, 8], walls[12, 20:24], walls[12, 34:38], walls[12, 46:56] = False, False, False, False
    for r, c in np.argwhere(np.ones((H, W), bool)):
        w.put(r, c, -1, "minecraft:stone", "floor")
        for y in range(3 * walls[r, c]):
            w.put(r, c, y, "minecraft:stone", "wall")
    rooms = {n: (0, sh.box(a, 3, b, 12)) for n, a, b in (("one", 3, 15), ("shop", 16, 30), ("lost", 31, 44), ("cafe", 45, 57))}
    drawn = [sh.box(2, 12, 8, 13), sh.box(9, 12, 20, 13), sh.box(24, 12, 46, 13), sh.box(2, 2, 58, 3), *(sh.box(c, 2, c + 1, 13) for c in (2, 15, 30, 44, 57))]
    layer = types.SimpleNamespace(walls=walls, names=["floor", "other"], use=np.ones((H, W), int), ceiling=np.full((H, W), 3), swaps=[])
    same = types.SimpleNamespace(shape=lambda g: g)
    b = types.SimpleNamespace(world=w, shape=(H, W), table={0: 0}, layer_at=lambda h: layer, map=types.SimpleNamespace(on=lambda s: same), door_cells=[], hung=set(),
                              report={}, plan=dict(storeys={"1": dict(storey="1", rooms=rooms, slabs=[], walls=[(0, g) for g in drawn], doors=[], glass=[])}))
    b.hang = lambda cells, y, axis: [w.put(*q, y + k, "minecraft:oak_door[facing=south]", "door") for q in cells for k in (0, 1)]
    fronts.close(b, build.cover, lambda layer, g: g, build.WALL_IN)
    row = "".join({"air": ".", "wall": "#", "door": "D", "glass": "G"}[w.KINDS[k]] for k in w.use[2, 12])
    want = "#" * 8 + "D" + "#" * 11 + "GDDG" + "#" * 10
    good = check(row[:34] == want and row[46:56] == "." * 10, "rooms shut: a door, a shop front, and the cafe stays open")
    return good & check("." not in row[34:38] and "G" not in row[34:38], f"rooms shut: a lost wall is wall again {row[34:38]}")


def grounds_hold():
    """The slope rule, a tree stored as one line, and a thing outdoors that goes with the slope."""
    rng = np.random.default_rng(1)
    hill = np.cumsum(rng.integers(-2, 4, (30, 40)), 1)
    open_ = np.ones(hill.shape, bool)
    open_[10:20, 15:18] = False
    fixed = np.zeros(hill.shape, bool)
    fixed[2, 5] = fixed[25, 35] = True
    flat, missed = grounds.settle(hill, open_, 1, fixed, hill)

    def worst(v, where):
        return max(np.abs(np.diff(v, axis=a))[np.logical_and(where.take(range(1, where.shape[a]), a),
                                                             where.take(range(where.shape[a] - 1), a))].max() for a in (0, 1))
    good = check(worst(hill, open_) > 1 >= worst(flat, open_), "no step on the graded slope is higher than allowed")
    good &= check(missed == 0 and (flat[fixed] == hill[fixed]).all(), "and it still meets the doors")
    good &= check(all(trees.blocks(0, 0, 0, h, leafy) and
                      {p[1] for p, _ in trees.blocks(0, 0, 0, h, leafy)} == set(range(h + 1))
                      for h in range(4, 30) for leafy in (True, False)), "trees of every height have no gap")
    good &= check(pieces.grow([(9, 5, 7, 12, False)]) == dict(trees.blocks(9, 5, 7, 12, False)), "a tree grows back from its one line")
    return good


def bricked_up(out):
    """An audit of the same world with one door blocked must fail, and name the door."""
    was = (out / "blocks.csv").read_text()
    x, y, z = json.loads((out / "places.json").read_text())["doors"][0][0]
    world = pieces.read_blocks(out / "blocks.csv")
    for a, b in ((1, 0), (0, 1)):
        for k in (0, 1):
            world[x + a, y + k, z + b] = "minecraft:stone"
    pieces.write_blocks(out / "blocks.csv", world)
    code, found = audit(out)
    (out / "blocks.csv").write_text(was)
    return code != 0 and [x, y, z] in found["doors"]["blind"]


def hole_seen(out):
    """An audit of the same world with one block out of an outside wall must fail, and name the room."""
    was = (out / "blocks.csv").read_text()
    world = pieces.read_blocks(out / "blocks.csv")
    room = json.loads((out / "places.json").read_text())["inside"][0]
    x, y, z = room["cells"][0]
    x = min(q[0] for q in world if q[1:] == (y + 1, z))      # the outermost wall in this row
    while (x, y + 1, z) in world:
        del world[x, y + 1, z]
        x += 1
    pieces.write_blocks(out / "blocks.csv", world)
    code, found = audit(out)
    (out / "blocks.csv").write_text(was)
    return code != 0 and len(found["drafts"]) > 0


def earth_seen(out):
    """Grass for the floor of a room must fail the audit, and be named."""
    was = (out / "blocks.csv").read_text()
    world = pieces.read_blocks(out / "blocks.csv")
    x, y, z = json.loads((out / "places.json").read_text())["inside"][0]["cells"][0]
    world[x, y - 1, z] = "minecraft:grass_block[snowy=false]"
    pieces.write_blocks(out / "blocks.csv", world)
    code, found = audit(out)
    (out / "blocks.csv").write_text(was)
    return code != 0 and found["earth"] == [[x, y - 1, z]]


def corner_seen(out):
    """A wall that cuts a corner off a room must be counted by the audit."""
    was = (out / "blocks.csv").read_text()
    world = pieces.read_blocks(out / "blocks.csv")
    before = audit(out)[1]
    cells = {tuple(c) for c in max(json.loads((out / "places.json").read_text())["inside"], key=lambda r: len(r["cells"]))["cells"]}
    x, y, z = min(cells)
    kept = {(x + a, y, z + b) for a in (0, 1) for b in (0, 1)}
    for a, _, b in kept:
        for q in [(a + 1, b), (a - 1, b), (a, b + 1), (a, b - 1)]:
            if (q[0], y, q[1]) not in kept:
                world[q[0], y, q[1]] = world[q[0], y + 1, q[1]] = "minecraft:stone"
    pieces.write_blocks(out / "blocks.csv", world)
    found = audit(out)[1]
    (out / "blocks.csv").write_text(was)
    return kept <= cells and before["corners"] == [] and [x, y, z] in [c[2] for c in found["corners"]]


def footing_laid():
    """A lawn two blocks under a building's lowest block: the wall goes on down to one block under the grass."""
    u = under.Under.__new__(under.Under)
    low = np.full((6, 6), 10)
    low[:3] = 6                                       # a lawn two blocks thick: one stands on it at 8
    u.feet = np.where(low == 6, 8, 11).T
    y = np.arange(0, 10)
    vol = np.where(y < low[..., None], under.ID["dirt"], 0).astype(np.uint8)
    u.footings(vol, low, y)
    wall = vol == under.ID["light_gray_concrete"]
    return wall[3, :, 7:].all() and wall.sum() == wall[3, :, 7:].sum() and (vol[:3, :, 6:] == 0).all()


def gap_floored(tmp):
    """A hole in the drawn floor of the ground storey, under the storey above, is floor and not lawn."""
    plan = make_plan()
    hole, s = sh.box(13, 3, 16, 6), plan["storeys"]["1"]
    s["slabs"] = [(h, use, q) for h, use, p in s["slabs"] for q in sh.get_parts(p.difference(hole)) if q.area > .01]
    b = build.Builder(plan)
    b.lay_out()
    b.build(tmp)
    code, found = audit(tmp)
    return b.report["gaps_floored"] >= 6 and code == 0 and found["earth"] == []


def outdoors_stand():
    """Every kind of shelter, a ramp and a light on a flat lawn: each on one level, each open to a walker where it
    should be, the ramp by half blocks, and the lamp as high as its kind says."""
    n, low = 80, 20
    def lawn():
        g = types.SimpleNamespace(root=Path("/nowhere"), shape=(n, n), level1=low, lamps=[], report={}, names=[""], ids={"": 0})
        for k, v in dict(want=float(low), kind=0, touch=False, hard=False, soft=True, keep_clear=False, bridge=False, valid=True,
                         roof_over=outdoors.BIG, pin=-outdoors.BIG, meet=-outdoors.BIG, other=0, paint=0, feet=low, true=low).items():
            setattr(g, k, np.full((n, n), v))
        g.block, g.air = np.zeros((60, n, n), int), np.zeros((60, n, n), bool)
        g.id = types.MethodType(grounds.Grounds.id, g)
        g.standing = lambda r, c: low
        g.half = np.full((n, n), 2 * low)
        o = outdoors.Outdoors(g)
        o.spot = lambda q: np.array(q, float)                    # on this lawn a place is a cell already
        o.heading = lambda at, bearing: (1, 0)
        return g, o
    good = True
    size = dict(at=[40.5, 40.5], toward=90, corners=[4.7, 3.4, 4.8, 3.2])
    for kind, long, wide in (("bus", 11.6, 7.2), ("bike", 6.8, 2.4), ("shed", 3.9, 2.7), ("trailer", 12.3, 3.15), ("pavilion", 6.5, 4.5),
                             ("gazebo", 6.2, 6.2), ("rotary", 8.7, 9.7), ("arbour", 1.6, 4), ("sculpture", .8, .8)):
        g, o = lawn()
        o.pieces = dict(shelters=[dict(size, id=kind, kind=kind, length=long, width=wide)])
        o.prepare(); o.build()
        z, x = np.nonzero(g.kind == outdoors.PATH)
        head = g.block[low + 1:low + 2 + (kind != "bike"), z, x]
        names = np.array([checks.kind_of(b)[0] if b else 0 for b in g.names])
        good &= o.report["shelters"] == [kind] and (names[head] == checks.AIR).all() and (len(z) > 0) == (kind not in ("shed", "trailer", "rotary", "sculpture"))
        good &= not (g.soft & g.hard).any()
    g, o = lawn()
    g.want = np.clip(low + (np.arange(n) - 30) * .16, low, low + 1.5) * np.ones((n, 1))
    g.true, g.kind[36:45, 24:28], g.kind[36:45, 43:47] = g.want, 2, 2
    o.pieces = dict(ramps=[dict(id="up", foot=[30.5, 40], head=[40.5, 41], width=2, rise=1.6, rail="teal")],
                    lights=[dict(kind="road", at=[60.5, 60.5], toward=90)])
    o.prepare(); o.build()
    # Steps up a bank of three blocks, half a block at a time, with a rail on both sides, and a bridge with a hump.
    h, p = lawn()
    h.kind[36:45, [27, 28, 39, 40, 41]] = 2                 # the walks that its steps join
    h.want = np.clip(low + (np.arange(n) - 30) / 2, low, low + 3) * np.ones((n, 1))
    p.pieces = dict(stairs=[dict(id="bank", foot=[31, 40.5], head=[36, 40.5], width=2, steps=18, rail="grey")],
                    bridges=[dict(id="hump", **{"from": [30.5, 60.5], "to": [38.5, 60.5]}, width=2, rise=1)])
    p.prepare(); p.build()
    for z in (40, 60):
        up = h.pin[z][h.pin[z] > -outdoors.BIG]
        good &= len(up) > 6 and np.abs(np.diff(up)).max() <= 1
    good &= p.report["flights"] == ["bank"] and p.report["bridges"] == ["hump"] and h.pin[40].max() == 2 * low + 6
    good &= flights_find_room(lawn, low)
    # A yard with a fence: no gap but its gate, and none on a road through it.
    y, q = lawn()
    y.kind[:, 40:43] = 1
    q.things = dict.fromkeys(q.things) | dict(closed=dict(areas=[dict(floor="outdoors", ring=[[20, 20], [50, 20], [50, 50], [20, 50]],
                                                                       fence=dict(kind="mesh", height=2, gates=[dict(at=[20, 35], width=3)]))]))
    q.fences()
    around = np.array([[b.startswith("minecraft:iron_bars") for b in y.names][k] for k in y.block[low].ravel()]).reshape(n, n)
    walk = ndimage.label(~around & (np.arange(n)[:, None] >= 0), np.ones((3, 3)))[0]
    good &= not around[y.kind > 0].any() and walk[35, 35] == walk[0, 0] and around.sum() > 100 and not around[34:36, 19:21].any()
    way = [int(g.pin[z, x]) for x, z in ((x, z) for z in [o.ramps[0]["cells"][0][2]] for x in range(o.ramps[0]["cells"][0][0], o.ramps[0]["cells"][-1][0] + 1))]
    lamp = np.argwhere(g.block == g.ids["minecraft:sea_lantern"])
    good &= way[0] == 2 * low and way[-1] == 2 * low + 3 and set(np.diff(way)) <= {0, 1} and "warped_fence" in "".join(g.names)
    return bool(good and len(lamp) == 1 and lamp[0][0] == low + 10 and lamp[0][2] == 61)


def flights_find_room(lawn, low):
    """Steps with a wall in their way stand beside it; those at a building that was turned turn with it; the next flight goes on
    where the last one ended; ground that shows no climb still gets the steps that were counted; and none where no walk leads."""
    good, run = True, lambda o, name: np.array(next(r["cells"] for r in o.ramps if r["name"] == name))                              # noqa: E731
    def slope(wall=None):
        g, o = lawn()
        g.want = np.clip(low + (np.arange(80) - 30) / 2, low, low + 3) * np.ones((80, 1))
        g.true, g.kind[30:55, 24:28], g.kind[30:55, 39:43] = g.want, 2, 2
        if wall:
            g.soft[wall] = False
        return g, o
    bank = dict(id="bank", foot=[31, 40.5], head=[37, 40.5], width=2, steps=18, rail="grey")
    g, o = slope(np.s_[38:42, 33:36])
    o.pieces = dict(stairs=[bank])
    o.prepare()
    way = run(o, "bank")
    up = [int(g.pin[z, x]) for x, _, z in way]
    good &= o.report["flights"] == ["bank"] and 2 <= o.report["flights_moved"]["bank"] <= 4 and all(g.soft[z, x] for x, _, z in way)
    good &= up[0] == 2 * low and up[-1] == 2 * low + 6 and set(np.diff(up)) <= {0, 1} and len(o.closed) > 8 and not (o.closed & o.lanes)
    g, o = slope(np.s_[25:60, 29:38])                       # a wall right across the whole bank: no steps, and nothing half done
    o.pieces = dict(stairs=[bank])
    o.prepare()
    good &= list(o.report["flights_without_a_place"]) == ["bank"] and (g.pin == -outdoors.BIG).all() and not o.closed
    g, o = slope()                                          # the survey has the building askew, the flight at its front too
    a = np.radians(12)
    g.survey = types.SimpleNamespace(local=lambda x, z: (x, z))
    o.shells = [(sh.box(37, 36, 45, 45), lambda p: np.array([41, 40.5]) + (np.asarray(p) - (41, 40.5)) @ np.array([[np.cos(a), -np.sin(a)], [np.sin(a), np.cos(a)]]))]
    o.fronts = lambda: o.shells
    askew = lambda x, z: (np.array([41, 40.5]) + (np.array([x, z]) - (41, 40.5)) @ np.array([[np.cos(a), np.sin(a)], [-np.sin(a), np.cos(a)]])).tolist()      # noqa: E731
    o.pieces = dict(stairs=[dict(bank, foot=askew(31, 40.5), head=askew(37, 40.5))])
    o.prepare()
    way = run(o, "bank")
    good &= {z for _, z in o.lanes} == {40, 41} and way[0, 0] < 31 and "flights_moved" not in o.report
    g, o = lawn()                                           # flat by the survey, but there are six steps, and four more after a landing
    g.kind[36:45, 26:30], g.kind[36:45, 41:46] = 2, 2
    o.pieces = dict(stairs=[dict(id="two", foot=[36.5, 40.5], head=[39, 40.5], width=2, steps=4),
                            dict(id="one", foot=[32, 40.5], head=[35, 40.5], width=2, steps=6)])
    o.prepare()
    one, two = ([int(g.pin[z, x]) for x, _, z in run(o, k)] for k in ("one", "two"))
    good &= one[-1] - one[0] == 2 and two[-1] - two[0] == 1 and abs(two[0] - one[-1]) <= 1 and o.report["flights"] == ["one", "two"]
    x, z = max(o.lanes, key=lambda q: (q[1], -q[0]))        # and where the ground beside a step was dug away, its edge is closed
    g.feet[z + 1, x] = low - 3
    o.edges()
    good &= o.report["edges_of_steps"] == 1 and sum("iron_trapdoor[facing=north" in b and q[::2] == (x, z) for q, b in o.blocks.items()) == 1
    return bool(good)


def edges_closed():
    """A strip of floor a block under the seats on every side gets half a block, and one walks out of it again. And an edge over
    a drop where no rail had room is closed on the edge itself, the way along it as wide as it was."""
    def house():
        w = build.World((12, 12), -8, 8)
        b = types.SimpleNamespace(world=w, report={}, rows=set(), open_edges=[], flights=[], grand=[])
        for name in ("low_rows", "open_sides", "rims", "rim_sides"):
            setattr(b, name, types.MethodType(getattr(build.Builder, name), b))
        return w, b
    main = lambda w: (lambda label: label == np.bincount(label[label >= 0]).argmax())(checks.flood(*w.codes()).transpose(1, 2, 0))      # noqa: E731
    w, b = house()
    for r, c in np.ndindex(12, 12):
        w.put(r, c, -1, "minecraft:tuff", "floor")
        if not (r == 5 and 3 <= c <= 8):
            w.put(r, c, 0, "minecraft:oak_planks", "floor")
            b.rows.add((r, c))
    good = not main(w)[8, 5, 5]
    b.low_rows()
    good &= b.report["low_rows"] == 1 and main(w)[8, 5, 3:9].all()
    w, b = house()
    for r, c in np.ndindex(12, 12):
        if r == 5 or c > 8:
            w.put(r, c, -1, "minecraft:tuff", "floor")
    b.open_edges = [(5, 4, 0)]
    before = main(w)[8].sum()
    b.rims()
    shut = {(r, c): w.names[w.block[8, r, c]] for r, c in np.argwhere(w.block[8]).tolist()}
    good &= b.report["rails"]["left open"] == 0 and before == main(w)[8].sum() == 45
    good &= all(sum("trapdoor" in shut.get(q, "") for q in ((5, c), (4, c), (6, c))) == 2 for c in range(1, 9))      # both sides of the bridge
    good &= all((8, c) not in shut for c in (10, 11)) and "facing=east" in shut[8, 9]
    return bool(good)


def entrance_opened(deep=0):
    """An outside wall a block in front of the doors one is led in by: it gets doors two wide, one walks out, and a second go does nothing.
    With the lawn `deep` blocks lower, a landing and steps lead down to it."""
    w = build.World((40, 20), -4, 8)
    b = types.SimpleNamespace(world=w, report={}, door_cells=[], hung=set(), shape=(40, 20), ground=np.where((np.arange(40) < 30)[:, None], -deep, 0) * np.ones((40, 20), int),
                              entrances=lambda: [("front", 0, (6, 3), (6, 9)), ("back", 0, (0, 1), (-9, 1))])
    b.indoors = lambda: np.broadcast_to((np.arange(12) - 4 < 3)[:, None, None] & (np.arange(20) < 9), w.block.shape)
    for name in ("ways_out", "hang", "drafts"):
        setattr(b, name, types.MethodType(getattr(build.Builder, name), b))
    for r, c in np.ndindex(40, 20):
        w.put(r, c, -1 if c < 9 else int(b.ground[r, c]) - 1, "minecraft:dirt", "floor")
        if c < 9:
            w.put(r, c, 3, "minecraft:stone", "roof")
            for y in range(3) if r in (0, 39) or c in (0, 6, 8) else ():
                w.put(r, c, y, "minecraft:stone", "wall")
    for k, c in np.ndindex(deep, 11):                      # and steps from the low lawn up to the rest
        w.put(30 - deep + k, 9 + c, k - deep, build.STEP.format("south"), "floor")
    b.hang([(6, 6), (7, 6)], 0, 0)
    for c, y in ((6, 0), (6, 1), (8, 0), (8, 1)):          # there is another way in, far away
        w.drop(37, c, y)
    good = w.kind(6, 8, 0) == "wall"
    b.ways_out()
    good &= b.report["entrances"] == {"front": "doors, 2 wide", "back": "no way"} and b.door_cells[0][3] == ([(6, 8), (7, 8)], 0)
    steps = [w.names[w.block[4 - max(n, 1), 6, 9 + n]] for n in range(deep and deep + 1)]
    good &= not deep or steps[0] == build.LANDING and all("_stairs[facing=west" in s for s in steps[1:])
    was = w.block.copy()
    b.ways_out()
    return bool(good) and b.report["entrances"]["front"] == "open" and (w.block == was).all()


def shell_closed():
    """A house that PGMaps measured only from outside: closed all round, hollow, a window in it, and square to the grid."""
    a = np.radians(9)
    group = dict(id="house", name="", building="99", on="site", origin=[40, 40], along=[np.cos(a), np.sin(a)], parts=[
        dict(shape="block", what="walls", ring=[[-9, -5], [9, -5], [9, 5], [-9, 5]], material="wall", **{"from": 0, "to": 6}),
        dict(shape="face", what="roof", material="grey-shingles", faces=[[[-9.5, -5.5, 5.8], [9.5, -5.5, 5.8], [9.5, 0, 9], [-9.5, 0, 9]],
                                                                        [[-9.5, 5.5, 5.8], [9.5, 5.5, 5.8], [9.5, 0, 9], [-9.5, 0, 9]]]),
        dict(shape="face", what="gable", material="wall", faces=[[[s, -5, 6], [s, 5, 6], [s, 0, 9]] for s in (-9, 9)]),
        dict(shape="panes", what="window", line=[[9, 5], [-9, 5]], material="window-glass", panes=[[4, 6, 1, 3]], out=0)])
    blocks = {"wall": "minecraft:diorite", "grey-shingles": "minecraft:stone_bricks", "window-glass": "minecraft:glass"}
    s = shells.Shell([group], lambda p: np.asarray(p, float), blocks, 0).lay()
    _, v, slabs = s.volume()
    ground = v[1] > 0
    r, c = np.nonzero(ground)
    v = np.where(ndimage.binary_erosion(v > 0, np.ones((3, 3, 3))), 0, v)
    v = np.concatenate([np.where(ground, 1, 0)[None], v, np.zeros_like(v[:1])])      # what it stands on, and the sky
    open_ = ndimage.label(v == 0)[0]
    glass = v == s.names.index("window-glass")
    return ground.sum() == (np.ptp(r) + 1) * (np.ptp(c) + 1) == 180 and open_[4][s.d // 2, s.w // 2] not in (0, open_[-1][0, 0]) \
        and glass.sum() == 4 and slabs.any()


def canopied():
    """A house on a lawn, with a door. A canopy goes over the door with three clear blocks under it, a lower one is
    left out; plant stands on the roof, hollow, a thin bar nowhere; a column stands, but not at the door."""
    n, low = 44, 20
    g = types.SimpleNamespace(shape=(n, n), names=[""], ids={"": 0}, report={}, block=np.zeros((60, n, n), int), air=np.zeros((60, n, n), bool),
                              other=np.zeros((n, n), int), roof_over=np.full((n, n), 99),
                              **{k: np.zeros((n, n), bool) for k in ("keep_clear", "touch", "lanes")})
    g.id = types.MethodType(grounds.Grounds.id, g)
    g.hard = np.zeros((n, n), bool)
    g.hard[12:28, 12:28] = True
    g.soft = ~g.hard
    g.block[:low] = g.id("minecraft:dirt")
    g.block[low:low + 5, 12:28, 12:28] = g.id("minecraft:stone")
    g.block[low:low + 4, 13:27, 13:27] = 0
    g.block[low:low + 2, 27, 20] = [g.id(f"minecraft:oak_door[facing=south,half={h}]") for h in ("lower", "upper")]
    was = g.block.copy()
    root = HERE.parents[1] / "campus"
    c = canopies.Canopies(g, root / "source" / source.PAGE, root / "main")
    c.heights, c.carried = lambda on: lambda h: low + h, lambda group, items: lambda q: np.asarray(q, float)[..., :2]
    box = lambda what, *q: dict(shape="box", what=what, material="concrete", boxes=[q])                                  # noqa: E731
    c.take(dict(id="house", building="99", on="main", parts=[
        box("canopy", 17, 24, 28, 32, 3.4, 3.7), box("low canopy", 26, 32, 28, 31, 1, 1.3), box("plant", 15, 18, 15, 18, 5, 7),
        box("post", 17.4, 17.6, 31.4, 31.6, 0, 3.4), box("post", 20.4, 20.6, 28.4, 28.6, 0, 3.4),
        dict(shape="beam", what="bar", material="concrete", size=[.1, .1], lines=[[[20, 13, 5.5], [26, 13, 5.5]]])]))
    cells = c.write()
    new, posts = (g.block != was), np.array([(x, z) for x, _, z in c.posts])
    lawn = new.copy()
    lawn[:, posts[:, 1], posts[:, 0]] = False
    plate = lawn[low + 3, 28:32, 17:24]
    return len(cells) == new.sum() and plate.sum() == 28 - len({tuple(p) for p in posts.tolist()} & {(x, z) for x in range(17, 24) for z in range(28, 32)}) \
        and lawn[:, g.soft].sum() == plate.sum() and new[low + 6, 15:18, 15:18].all() and new[:, g.hard].sum() == 17 \
        and [17, 31] in posts.tolist() and (np.abs(posts - (20, 27)).max(1) > 2).all() and (was[new] == 0).all()


def inside_its_own():
    """An outside wall is the room's own material where earth or another wall is behind it, and only there."""
    w = finish.World.__new__(finish.World)
    w.names, w.ids = ["", "minecraft:light_gray_concrete", "minecraft:dirt"], {"": 0, "minecraft:light_gray_concrete": 1, "minecraft:dirt": 2}
    w.block = np.zeros((9, 6, 9), int)
    w.block[2:7, 1:5, 2:7] = 1
    w.block[:2, 1:5] = 2                                  # a bank on the west side as high as the house
    rooms = finish.Finish.__new__(finish.Finish)
    rooms.w, rooms.here, rooms.hall, rooms.want = w, np.zeros(w.block.shape, int), np.zeros(2, bool), [{}, dict(wall="minecraft:smooth_quartz")]
    w.block[3:6, 2:4, 3:6], rooms.here[3:6, 2:4, 3:6] = 0, 1
    finish.inner(w, rooms)
    now = np.array(w.names)[w.block] == "minecraft:smooth_quartz"
    return now[2, 2:4, 3:6].all() and now.sum() == 6


def shell_entered(tmp):
    """Houses measured only from outside. A door that is drawn, two wide, opens on a level sill, and three rows of windows
    make three storeys with a corridor, rooms and stairs. Without a drawn door the one that is made is on the side of the
    path. Their outsides keep their look but for the doors, and the audit walks all of it, and fails for a door bricked up."""
    n, low, good = 80, 12, True
    blocks = {"wall": "minecraft:bricks", "window-glass": "minecraft:glass"}

    def house(storeys, door):
        rows = [[s, s + 1.4, 3 * k + 1, 3 * k + 2.4] for k in range(storeys) for s in range(3, 40, 5)]
        parts = [dict(shape="block", what="walls", ring=[[-22, -8], [22, -8], [22, 8], [-22, 8]], material="wall", **{"from": -3, "to": 3 * storeys + 2}),
                 dict(shape="panes", what="windows", look="glass", line=[[22, 8], [-22, 8]], material="window-glass", panes=rows, out=0),
                 dict(shape="panes", what="windows", look="glass", line=[[-22, -8], [22, -8]], material="window-glass", panes=rows, out=0)]
        if door:
            parts.append(dict(shape="panes", what="Doors at the front", look="door", line=[[22, -8], [22, 8]], material="wall", panes=[[7, 9, 0, 2.2]], out=0))
        s = shells.Shell([dict(id="house", name="", building="99", on="site", origin=[40, 40], along=[1, 0], parts=parts)],
                         lambda p: np.asarray(p, float), blocks, 0).lay()
        y0, v, _ = s.volume()
        y0 += low
        full = np.zeros((60, *v.shape[1:]), bool)
        full[y0:y0 + len(v)] = v > 0
        g = types.SimpleNamespace(shape=(n, n), level1=low, names=["", "minecraft:bricks", "minecraft:grass_block"],
                                  ids={"": 0, "minecraft:bricks": 1, "minecraft:grass_block": 2})
        for k, w in dict(want=float(low), soft=True, touch=False, meet=-outdoors.BIG, ring=0, roof_over=outdoors.BIG, other=0).items():
            setattr(g, k, np.full((n, n), w))
        base = full.any(0)
        here = np.s_[s.z0:s.z0 + base.shape[0], s.x0:s.x0 + base.shape[1]]
        g.block, g.air = np.zeros((60, n, n), int), np.zeros((60, n, n), bool)
        g.block[1:low] = 2
        g.block[(slice(None), *here)] = np.where(full & ~ndimage.binary_erosion(full, np.ones((3, 3, 3))), 1, g.block[(slice(None), *here)])
        g.soft[here], g.other[here] = ~base, base
        g.id = types.MethodType(grounds.Grounds.id, g)
        g.near_path = lambda x, z: abs(z - 10)                     # a path along the north
        before = g.block.copy()
        made = insides.Inside(g, s, full, base, full.argmax(0), low, "99").build()
        g.hidden = np.zeros_like(g.air)
        g.hidden[(slice(None), *here)] = ndimage.binary_erosion(full, np.ones((3, 3, 3)))
        return g, made, before

    def seen(g, made, shut=()):
        """What the audit says of it."""
        y, z, x = np.nonzero(g.block)
        k = np.array([checks.kind_of(b) if b else (0, 0) for b in g.names])
        rows = {(a, b, c): g.names[g.block[b, c, a]] for a, b, c in zip(x.tolist(), y.tolist(), z.tolist())}
        rows.update({tuple(q): "minecraft:bricks" for q in shut})
        lines = [f'{a},{b},{c},"{q}"' for (a, b, c), q in rows.items()]
        (tmp / "blocks.csv").write_text("x,y,z,block\n" + "\n".join(lines) + "\n")
        start = [2, low, 2]
        empty = dict(nodes=[start], edges=[], rooms=[], inside=[], spaces=[], ramps=[], doors=[], origin=start, levels={}, paths=[])
        (tmp / "places.json").write_text(json.dumps(dict(empty, shells=[dict(made, id="house")])))
        (tmp / "stairs.json").write_text(json.dumps(dict(stairs=made["stairs"], lifts=[], unsolved=[])))
        return audit(tmp)
    for storeys, door in ((1, True), (3, True), (1, False)):
        g, made, before = house(storeys, door)
        report = made["report"]
        first = report["doors"][0]
        good &= report["storeys"] == storeys and first.get("assumed", False) != door and first["at"][1] == low and first["wide"] == 2
        good &= first["at"][0] >= 60 if door else first["at"][2] < 40
        good &= len(made["stairs"]) == storeys - 1 and (report["inner_doors"] > 10 if storeys == 3 else report["inner_doors"] == 0)
        changed = (g.block != before) & ~g.hidden
        changed[:low] = False
        good &= all("_door" in g.names[k] for k in np.unique(g.block[changed])) and changed.sum() == 4
        code, found = seen(g, made)
        good &= code == 0 and not found["shells"]["lost"] and not found["stairs"]["broken"] + found["stairs"]["cut_off"]
        code, found = seen(g, made, [q for q in made["doors"][0]])
        good &= code != 0 and bool(found["shells"]["lost"])
    return bool(good)


def ground_traced(tmp):
    """Areas as PGMaps traces them: a lot with its lines, a walk that ends at the road, a crossing, a bed beside a walk."""
    box = lambda x0, z0, x1, z1: dict(type="Polygon", coordinates=[[[x0, z0], [x1, z0], [x1, z1], [x0, z1], [x0, z0]]])          # noqa: E731
    (tmp / "campus-roads.json").write_text(json.dumps(dict(features=[dict(geometry=box(*q), properties=dict(kind=k)) for k, q in (
        ("walk", (0, 28, 60, 30)), ("road", (20, 0, 28, 60)), ("parking", (32, 0, 56, 20)), ("bed", (0, 26, 12, 29)), ("crossing", (20, 40, 28, 43)))])))
    (tmp / "campus-site.json").write_text(json.dumps(dict(origin=[0, 0], unit=1, metres=[1, 1], stalls=[
        dict(lot="A", lines=[[x, 2, x + .4, 8] for x in range(34, 54, 3)] + [[33, 9, 33, 12]], unpainted=[7])])))
    d = drawn.Drawn(tmp, lambda lng, lat: np.c_[lng, lat], lambda p: np.asarray(p, float), (60, 60))
    stripes = d.paint[41, 20:28] == drawn.STRIPE
    return d.kind[29, 24] == drawn.ROAD and d.kind[29, 5] == drawn.PATH and d.paint[27, 5] == drawn.BED and d.kind[27, 5] == 0 \
        and stripes.sum() == 4 and (d.paint == drawn.LINE).sum() == 7 * 6 and d.kind[50, 50] == 0


def ramp_read():
    """8 m of slope drawn as two triangles: a quarter low floor, half of it half blocks, a quarter high floor."""
    a, b, c, d = (0, 25, 0), (8000, 1025, 0), (8000, 1025, 2000), (0, 25, 2000)
    tri = np.array([[(*p, source.RAMP[0]) for p in t] for t in ((a, b, c), (a, c, d))], float)
    found = source.read_ramps(tri, [-2200, 0, 1000, 4400])
    return len(found) == 1 and (found[0]["low"], found[0]["high"]) == (0, 1000) \
        and np.allclose([sum(p.area for p in k) for k in found[0]["parts"]], (4, 8, 4), atol=.1)


def ramp_built(tmp):
    """A floor one block lower, with a ramp for the only way down: walked without a jump, no stair block on it."""
    plan = make_plan()
    s, low, whole = plan["storeys"]["1"], sh.box(20, 3.4, 23, 5.4), sh.box(12, 3.4, 23, 5.4)
    plan["table"][-1000] = -.25
    s["levels"], s["rooms"]["LOW"] = [-1000, 0], (-1000, low)
    s["slabs"] = [(h, use, q) for h, use, p in s["slabs"] for q in sh.get_parts(p.difference(whole))] + [(-1000, "other", low)]
    s["ramps"] = [dict(low=-1000, high=0, parts=[[sh.box(18, 3.4, 20, 5.4)], [sh.box(14, 3.4, 18, 5.4)], [sh.box(12, 3.4, 14, 5.4)]])]
    b = build.Builder(plan)
    b.lay_out()
    b.build(tmp)
    code, found = audit(tmp)
    world, room = pieces.read_blocks(tmp / "blocks.csv"), next(r for r in json.loads((tmp / "places.json").read_text())["inside"] if r["number"] == "LOW")
    depth = {y for _, y, _ in room["cells"]} == {json.loads((tmp / "places.json").read_text())["levels"]["0"] - 1}
    slabs = sum(b.startswith("minecraft:stone_brick_slab") for b in world.values())
    way = json.loads((tmp / "places.json").read_text())["ramps"][0]["cells"]
    x, y, z = way[len(way) // 2]                          # and with a block on it the audit says so
    pieces.write_blocks(tmp / "blocks.csv", world | {(x, y, z): "minecraft:stone"})
    return code == 0 and depth and 6 <= slabs <= 10 and len(found["ramps"]["broken"]) == 0 and len(audit(tmp)[1]["ramps"]["broken"]) == 1


def finished(out, tmp):
    """Other materials, the same shapes: every block still stops, carries and turns a walker as before."""
    places, plain = json.loads((out / "places.json").read_text()), pieces.read_blocks(out / "blocks.csv")
    for r in places["inside"]:
        r["number"] = "07-" + r["number"]
    world = finish.World(out / "blocks.csv", places)
    tally = finish.Finish(world, places, dict(rules=[
        dict(name="all", door="birch_door", lintel="stripped_oak_wood", stairs="oak_stairs", rail="mangrove_fence", wall="smooth_quartz", ceiling="oak_planks"),
        dict(name="halls", use=["hall"], floor="smooth_stone", band=["tuff", 5]),
        dict(name="one room", rooms=["07-A01"], floor="gray_wool")])).run()
    world.write(tmp / "finished.csv")
    now = pieces.read_blocks(tmp / "finished.csv")
    x, y, z = next(r for r in places["inside"] if r["number"] == "07-A01")["cells"][0]
    return min(tally.get(k, 0) for k in ("door", "stairs", "wall", "ceiling", "floor")) > 0 and now[x, y - 1, z] == "minecraft:gray_wool" \
        and now.keys() == plain.keys() and all(finish.audit.kind_of(now[k]) == finish.audit.kind_of(b) for k, b in plain.items()) \
        and not any("oak_door" in b for b in now.values())


def measured(out, tmp):
    """What PGMaps measured indoors lands where its room was carried to: a carpet, a blue wall, a pane in the wall, a door's
    colour, lockers and a column; and a column before a door is left out."""
    places = json.loads((out / "places.json").read_text())
    for r in places["inside"]:
        r["number"] = "07-" + r["number"]
    hall = dict(id="wing", origin=[0, 0], along=[1, 0], across=[0, 1], extent=[0, 26, 2, 12], floors={"1": 0}, parts=[
        dict(shape="floor", material="hall-carpet", height=.03, areas=[[11, 23, 2.8, 7]]),
        dict(shape="wall", material="blue-wall", line=[[14.6, 7.1], [16, 7.1]], **{"from": 0, "to": 2.8}),
        dict(shape="box", material="red-glulam", boxes=[[13.8, 14.2, 4.8, 5.2, 0, 3.4], [9.8, 10.2, 6.4, 6.8, 0, 3.4]])])
    source = {"indoor-halls": dict(halls=[hall]), "door-leaves": [dict(floor="1", at=[2, 7.1], look="blue")],
              "locker-banks": [dict(floor="1", a=[10.8, 6.85], b=[12, 6.85])],
              "room-windows": dict(styles=dict(timber=dict(low=.1, high=2.1, frame="timber-rail")), floors={"1": [[6.7, 7.1, 7.9, 7.1, "timber"]]}, lids={})}
    maps = dict(main=pickle.loads((out / "settle.pkl").read_bytes()))
    (tmp / "halls.pkl").write_bytes(pickle.dumps(dict(source=source, maps=maps)))
    stairs = json.loads((out / "stairs.json").read_text())["stairs"]
    world, rules = finish.World(out / "blocks.csv", places), json.loads(finish.RULES.read_text())
    was = world.block.copy()
    done = halls.dress(world, finish.Finish(world, places, dict(rules=[])), was, places, stairs, tmp, rules["measured"])
    for f in ("places.json", "stairs.json"):
        shutil.copy(out / f, tmp / f)
    world.write(tmp / "blocks.csv")
    now, at = pieces.read_blocks(tmp / "blocks.csv"), halls.Carry(maps, places["origin"])
    y = places["levels"]["0"]

    def there(x, z, up, name):
        """Is this block within one of where the plan has it?"""
        a, b = np.floor(at("1", [x, z])[0]).astype(int).tolist()
        return any(name in now.get((a + i, y + up, b + k), "") for i in (-1, 0, 1) for k in (-1, 0, 1))
    door = [c for c, b in now.items() if "_door" in b]
    missing = [k for k in ("floor", "wall", "glass", "door", "lockers", "column") if not done.get(f"measured {k}")]
    return check(not missing and there(20, 5, -1, "light_gray_wool") and there(15.3, 7.1, 1, "light_blue_concrete") and there(7.3, 7.1, 1, ":glass")
                 and there(2, 7.1, 1, "warped_door") and there(11.4, 6.85, 1, "iron_trapdoor") and there(14, 5, 1, "stripped_jungle_log"),
                 f"what was measured indoors lies where its room is {missing or ''}") \
        & check(not any("stripped_jungle" in now.get((x + a, y + 1, z + b), "") for x, _, z in door for a, b in halls.SIDES), "no column stands before a door") \
        & check(audit(tmp)[0] == 0, "and everything is still reached")


def offices_read():
    """A room is the office with the fewest rooms, and no person is copied. A name of the map's own goes first."""
    found = json.loads(fetch.offices(json.dumps(dict(people=[dict(name="Someone", rooms=["1"])], groups=[
        dict(name="Faculty", rooms=[dict(room="1"), dict(room="2")]), dict(name="Desk", rooms=[dict(room="1")])]))))
    return found == {"1": "Desk", "2": "Faculty"}


def check(ok, what):
    print(("ok    " if ok else "FAIL  ") + what)
    return ok


def audit(out):
    run = subprocess.run([sys.executable, HERE / "audit.py", out], capture_output=True, text=True)
    return run.returncode, json.loads((out / "audit.json").read_text()) if not run.stderr else run.stderr


def ladder_works():
    """A shaft with room for nothing else must end in a ladder."""
    w = build.World((7, 7), -2, 9)
    for y in range(-1, 6):
        for r in range(7):
            for c in range(7):
                if y in (-1, 3):
                    w.put(r, c, y, "minecraft:stone", "floor")
                elif (r, c) in ((2, 3), (4, 3), (3, 2)):
                    w.put(r, c, y, "minecraft:stone", "wall")
    w.drop(3, 3, 3)
    f = st.Flight("shaft", 0, 4000, [], cells={(3, 3): 2.0})

    def near(cells, y, reach):
        return [(r, c, y) for r, c in ((3, 4),) if w.kind(r, c, y - 1) == "floor" and w.kind(r, c, y) == "air"]
    return st.ladder(w, f, 0, 4, near, [(3, 3)]) and f.option == "ladder"


def main():
    good = check(ladder_works(), "a shaft too tight for stairs gets a ladder") & grounds_hold() & rules_hold() & corner_squared() & detours_seen() & joints_close() & walls_square() & rooms_shut()
    with tempfile.TemporaryDirectory() as tmp:
        good &= plan_amended(Path(tmp)) & edits_survive(Path(tmp)) & earth_kept(Path(tmp)) & other_game(Path(tmp)) & either_game(Path(tmp))
    good &= check(outdoors_stand(), "shelters, a ramp, steps, a bridge, a fence and a light stand level and open")
    good &= check(canopied(), "a canopy leaves three clear blocks, a column leaves the door, plant stands on the roof")
    good &= check(inside_its_own(), "a wall with earth behind it is the room's own material, an outside face is not")
    good &= check(entrance_opened() and entrance_opened(3), "a main way in that ends before the outside wall gets doors in it")
    good &= check(edges_closed(), "a low strip between seats is raised, and an edge without room for a rail is closed")
    good &= check(shell_closed(), "a building known only from outside is closed, hollow and square")
    with tempfile.TemporaryDirectory() as tmp:
        good &= check(shell_entered(Path(tmp)), "one can go into it, up its stairs and into its rooms, and a door bricked up is noticed")
    with tempfile.TemporaryDirectory() as tmp:
        good &= check(ground_traced(Path(tmp)), "traced roads, stalls, crossings and beds lie where they were traced")
    good &= check(offices_read(), "whose office a room is comes without the people in it")
    good &= check(footing_laid(), "a wall over a lower lawn goes on down into it")
    good &= check(ramp_read(), "a sloping floor in the plan is read as a ramp")
    with tempfile.TemporaryDirectory() as tmp:
        good &= check(ramp_built(Path(tmp)), "a ramp is built of half blocks and walked without a jump")
    with tempfile.TemporaryDirectory() as tmp:
        good &= check(gap_floored(Path(tmp)), "a hole in the drawn floor becomes floor, not lawn")
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp)
        b = build.Builder(make_plan())
        b.lay_out()
        b.build(out)
        good &= check(sum(len(l.lean) for l in b.layers) == 0, "every wall of the turned wing lies on the grid")
        good &= check(sum(r["squeezed"] for r in b.report["snap"].values()) == 0, "no room lost its width")
        good &= check(len(b.flights) == 3 and all(f.option for f in b.flights),
                      f"three stairs solved: {[(f.id, f.option) for f in b.flights]}")
        code, found = audit(out)
        good &= check(code == 0, f"everything is reached by stairs alone {'' if code == 0 else found}")
        good &= check(b.report["reconciled"].get("opened: shut room", 0)
                      + b.report["reconciled"].get("opened: walking network", 0) >= 1, "a room drawn without a door got one")
        good &= check(bricked_up(out), "a door with a wall behind it is noticed")
        good &= check(hole_seen(out), "a hole in the outside is noticed")
        good &= check(earth_seen(out), "earth inside a building is noticed")
        good &= check(corner_seen(out), "a sealed corner of a room is noticed")
        with tempfile.TemporaryDirectory() as other:
            good &= check(finished(out, Path(other)), "other materials, the same shapes")
            good &= measured(out, Path(other))
        walker = HERE.parents[1] / "walker"
        if (walker / "node_modules").is_dir():
            for extra in ([], ["--tour", out / "tours.json"]):
                run = subprocess.run(["node", walker / "walk_stairs.mjs", out, *extra], capture_output=True, text=True)
                good &= check(run.returncode == 0, "real physics: " + (run.stdout.strip().splitlines() or [run.stderr])[-1])
        else:
            print("skip  real physics (cd walker && npm ci)")

        # An audit that cannot fail proves nothing: break each stair both ways.
        rows = (out / "blocks.csv").read_text().splitlines()
        for s in json.loads((out / "stairs.json").read_text())["stairs"]:
            x, y, z = s["path"][len(s["path"]) // 2]
            step = f"{x},{y - 1},{z},"
            (out / "blocks.csv").write_text("\n".join(r for r in rows if not r.startswith(step)) + "\n")
            _, found = audit(out)
            good &= check(found["stairs"]["broken"] == [s["id"]] and walk_one(walker, out, s["id"]) is not True,
                          f"a step taken out of '{s['id']}' is noticed")
        (out / "blocks.csv").write_text("\n".join(rows) + "\n")
    print("campus self-test " + ("passed" if good else "FAILED"))
    return not good


def walk_one(walker, out, name):
    """True/False from the physics walker, None when it is not installed."""
    if not (walker / "node_modules").is_dir():
        return None
    run = subprocess.run(["node", walker / "walk_stairs.mjs", out, "--only", name], capture_output=True, text=True)
    return run.returncode == 0


if __name__ == "__main__":
    sys.exit(main())
