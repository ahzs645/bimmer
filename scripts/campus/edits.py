#!/usr/bin/env python3
"""What people add by hand, kept apart from the map and put back after every update.

    edits.py apply   out/campus campus/main                # base.csv + edits -> blocks.csv
    edits.py capture out/campus campus/main my_world.zip   # keep what was built in the game

An edit is a *thing*: a few blocks that belong together. It is tied to a room
and to the corner of that room it stands nearest to, never to coordinates, so
when the source moves a wall the thing goes with it. Things live in
campus/<world>/edits/*.json, applied in the order of their file names:

    {"things": [
      {"thing": "desk", "room": "07-212", "storey": "2", "corner": "nw", "at": [1, 0, 1], "turn": 90},
      {"name": "sign", "room": "05-120", "storey": "1", "corner": "se", "blocks": [
        [0, 1, 0, "minecraft:gold_block", "minecraft:white_concrete"]]}
    ]}

`thing` names a file in campus/things. `blocks` are [east, up, south, new block,
block it replaced]; the last is left out for air. Outdoors, and where no room is
near, a thing is tied to the ground: "ground": [x, z] in PGMaps metres, with
"level": "ground" to stand on whatever height the slope has there.

Re-applying is a three-way merge. A block goes in only if the map still has
there what the edit was made against; anything else is reported, kept in the
file and left out of the world. Nothing may block a stair.
"""
from __future__ import annotations

import argparse
import collections
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import audit  # noqa: E402
from correct import Map  # noqa: E402
from layout import Layout  # noqa: E402
import pieces  # noqa: E402
from pieces import read_blocks, write_blocks  # noqa: E402
from under import Earth  # noqa: E402

AIR = "minecraft:air"
CAPTURED = "in-game.json"
CORNERS = {"nw": (0, 0), "ne": (1, 0), "sw": (0, 1), "se": (1, 1)}
NEAR = 6            # blocks from a room within which a thing is tied to it
DEEP = 6            # that far below the grass, a thing no longer follows the slope
TURNS = ["north", "east", "south", "west"]
# States the game sets by itself. They do not make a block a different block.
NOISE = {"waterlogged", "powered", "open", "snowy", "distance", "persistent", "shape", "up",
         "north", "south", "east", "west", "lit", "occupied"}


def parse(b):
    body, _, rest = b.partition("[")
    return body, dict(kv.split("=") for kv in rest.rstrip("]").split(",") if kv)


def plain(b):
    """A block without what the game changes on its own."""
    body, props = parse(b)
    if body in ("minecraft:grass_block", "minecraft:dirt"):
        return "minecraft:dirt"
    if body in ("minecraft:air", "minecraft:cave_air", "minecraft:void_air"):
        return AIR
    keep = sorted(f"{k}={v}" for k, v in props.items() if k not in NOISE)
    return body + (f"[{','.join(keep)}]" if keep else "")


def alike(a, b, memo={}):
    for v in (a, b):
        if v not in memo:
            memo[v] = plain(v)
    a, b = memo[a], memo[b]
    if a == b:
        return True
    # A hand-written edit may leave states out; those it gives must agree.
    (na, pa), (nb, pb) = parse(a), parse(b)
    return na == nb and all(pa[k] == pb[k] for k in pa.keys() & pb.keys())


def same_kind(a, b):
    """The map may repaint a wall: one plain full block for another is no conflict."""
    ka, kb = audit.kind_of(a)[0], audit.kind_of(b)[0]
    return ka == kb == audit.SOLID and AIR not in (a, b)


def turned(b, turn):
    k = turn // 90 % 4
    if not k:
        return b
    body, props = parse(b)
    out = {}
    for key, v in props.items():
        if key in TURNS:
            out[TURNS[(TURNS.index(key) + k) % 4]] = v
        elif key == "facing" and v in TURNS:
            out[key] = TURNS[(TURNS.index(v) + k) % 4]
        elif key == "axis" and v in "xz" and k % 2:
            out[key] = "z" if v == "x" else "x"
        elif key == "rotation":
            out[key] = str((int(v) + 4 * k) % 16)
        else:
            out[key] = v
    return body + (f"[{','.join(f'{k}={v}' for k, v in sorted(out.items()))}]" if out else "")


def turned_at(x, z, turn):
    for _ in range(turn // 90 % 4):
        x, z = -z, x
    return x, z


class Place:
    """Where the rooms and the ground are in one build."""

    def __init__(self, out, folder):
        self.out = Path(out)
        self.places = json.loads((self.out / "places.json").read_text())
        self.origin, self.levels = self.places["origin"], self.places["levels"]
        self.map, self.surface = Layout.load(Path(folder) / "layout").map, None
        site = Path(folder) / "layout" / "site.npz"
        if (Path(out) / "ground.npz").exists() and site.exists():      # the whole site: grounds.py
            with np.load(site) as z:
                self.map = Map(float(z["x0"]), float(z["z0"]), float(z["step"]), z["X"].astype(float),
                               z["Z"].astype(float), None, None)
            self.surface = np.load(Path(out) / "ground.npz")["feet"]
        self.rooms = {}
        for r in self.places["inside"]:
            if r["cells"]:
                c = np.array(r["cells"])
                self.rooms[r["number"], r["storey"]] = (*c.min(0).tolist(), *c.max(0).tolist())
        self.grid = None

    def corner(self, room, corner):
        x0, y, z0, x1, _, z1 = self.rooms[room]
        i, j = CORNERS[corner]
        return (x1 if i else x0), y, (z1 if j else z0)

    def ground(self, at, mm):
        x, z = self.map.forward(np.array([at], float))[0]
        if mm is None:                         # on the ground, whatever its height is now
            x, z = int(np.floor(x)) - self.origin[0], int(np.floor(z)) - self.origin[2]
            return x, self.height(x, z), z
        y = self.levels.get(str(mm))
        if y is None:
            y = self.levels[min(self.levels, key=lambda h: abs(int(h) - mm))]
        return int(np.floor(x)) - self.origin[0], y, int(np.floor(z)) - self.origin[2]

    def height(self, x, z):
        """Where a player stands on open ground there, or None."""
        if self.surface is None or not (0 <= z < self.surface.shape[0] and 0 <= x < self.surface.shape[1]):
            return None
        y = int(self.surface[z, x])
        return y if y >= 0 else None

    def metres(self, x, z):
        if self.grid is None:
            from scipy.interpolate import LinearNDInterpolator
            m = self.map
            r, c = np.indices(m.X.shape)
            self.grid = LinearNDInterpolator(np.c_[m.X.ravel(), m.Z.ravel()],
                                             np.c_[m.x0 + c.ravel() * m.step, m.z0 + r.ravel() * m.step])
        return [round(float(v), 3) for v in self.grid([[x + self.origin[0] + .5, z + self.origin[2] + .5]])[0]]

    def room_grid(self, near=NEAR):
        """[(floor y, {(x, z): room})] from the top down, each room grown by `near`."""
        from scipy import ndimage
        by = collections.defaultdict(dict)
        for r in self.places["inside"]:
            for x, y, z in r["cells"]:
                by[y][x, z] = r["number"], r["storey"]
        out = []
        for y, cells in sorted(by.items(), reverse=True):
            names = sorted(set(cells.values()))
            number = {n: i for i, n in enumerate(names)}
            at = np.array(list(cells))
            lo = at.min(0) - near
            grid = np.full(at.max(0) + near - lo + 1, -1)
            grid[tuple((at - lo).T)] = [number[n] for n in cells.values()]
            dist, idx = ndimage.distance_transform_edt(grid < 0, return_indices=True)
            grown = np.where(dist <= near, grid[idx[0], idx[1]], -1)
            out.append((y, lo, grown, dist, names))
        return out


def files(folder):
    return sorted((Path(folder) / "edits").glob("*.json"), key=lambda p: (p.name == CAPTURED, p.name))


def library(folder):
    return {p.stem: json.loads(p.read_text())["blocks"] for p in (Path(folder).parent / "things").glob("*.json")}


def where(thing, place):
    """(origin of the thing, note) or (None, why not)"""
    note = None
    if "room" in thing:
        room = thing["room"], str(thing["storey"])
        if room in place.rooms:
            return place.corner(room, thing.get("corner", "nw")), None
        note = f"room {room[0]} is no longer on floor {room[1]}"
        if "ground" not in thing:
            return None, note
    if "ground" not in thing:
        return None, "has neither a room nor a ground position"
    spot = place.ground(thing["ground"], None if thing.get("level") == "ground" else thing.get("level", 0))
    return (None, "there is no open ground there any more") if spot[1] is None else (spot, note)


def cells_of(thing, origin, things):
    """[(position, block, was)] in the world"""
    ax, ay, az = thing.get("at", (0, 0, 0))
    turn = thing.get("turn", 0)
    rows = thing.get("blocks")
    if rows is None:
        if thing["thing"] not in things:
            raise SystemExit(f"no such thing: {thing['thing']}. There are: {', '.join(sorted(things))}")
        rows = things[thing["thing"]]
    out = []
    for x, y, z, block, *was in rows:
        x, z = turned_at(x, z, turn)
        out.append(((origin[0] + ax + x, origin[1] + ay + y, origin[2] + az + z), turned(block, turn),
                    was[0] if was else AIR))
    return out


def partners(p, block):
    """The other half of a door or bed, or of a tall plant."""
    body, props = parse(block)
    if props.get("half") in ("lower", "upper"):
        yield p[0], p[1] + (1 if props["half"] == "lower" else -1), p[2]
    if props.get("part") in ("head", "foot"):
        dx, dz = audit.DIRS[props["facing"]]
        k = 1 if props["part"] == "foot" else -1
        yield p[0] + k * dx, p[1], p[2] + k * dz


class Stairs:
    """What has to stay as it is for every stair to be climbed."""

    def __init__(self, out):
        self.free, self.tread = {}, {}
        for s in json.loads((Path(out) / "stairs.json").read_text())["stairs"]:
            for x, y, z in s["path"] + (s.get("second") or []):
                self.tread[x, y - 1, z] = s["id"]
                for k in range(3):
                    self.free[x, y + k, z] = s["id"]

    def minds(self, p, block, base):
        """The stair this block would spoil, or None."""
        kind, was = audit.kind_of(block), audit.kind_of(base)
        block, base = plain(block), plain(base)
        if p in self.free and base == AIR and kind[0] not in (audit.AIR, audit.DOOR):
            return self.free[p]
        if (p in self.free or p in self.tread) and base != AIR and (block == AIR or kind != was):
            if was[0] not in (audit.AIR, audit.DOOR):
                return self.free.get(p) or self.tread.get(p)
        return None


def compose(base, place, stairs, folder, skip=(), earth=None):
    """Put every thing into the world. Returns world, report rows, {position: (file, thing, row)}.
    Where something dug into the earth, the world says air."""
    world, rows, owner = dict(base), [], {}
    earth = earth or Earth(place.out)
    things = library(folder)
    for path in files(folder):
        if path.name in skip:
            continue
        for i, thing in enumerate(json.loads(path.read_text())["things"]):
            label = thing.get("name") or thing.get("thing") or f"thing {i + 1}"
            spot = f"{thing['room']} floor {thing['storey']}" if "room" in thing else "the grounds"
            row = dict(file=path.name, n=i, what=f"{label} in {spot}", put=0, already=0, left=0, why=[])
            rows.append(row)
            origin, note = where(thing, place)
            if note:
                row["why"].append(note)
            if origin is None:
                row["left"] = len(thing.get("blocks", ())) or 1
                continue
            plan, bad = [], {}
            for j, (p, block, was) in enumerate(cells_of(thing, origin, things)):
                now = world.get(p) or earth.at(p)
                stair = stairs.minds(p, block, now)
                if p[1] < 0:
                    bad[p] = "below the world"
                elif stair:
                    bad[p] = f"would block stair {stair}"
                elif alike(now, block):
                    row["already"] += 1
                    owner[p] = path.name, i, j
                    continue
                elif not (alike(now, was) or same_kind(now, was)):
                    bad[p] = f"the map now has {now.removeprefix('minecraft:').split('[')[0]} there"
                plan.append((p, block, j))
            for p, block, j in plan:             # half a door is no door
                if any(q in bad for q in partners(p, block)):
                    bad.setdefault(p, "its other half does not fit")
            if len(bad) * 4 > len(plan):         # better none of it than a ruin of it
                for p, block, j in plan:
                    bad.setdefault(p, "most of it no longer fits")
            for p, block, j in plan:
                if p in bad:
                    row["left"] += 1
                    continue
                row["put"] += 1
                owner[p] = path.name, i, j
                if plain(block) == AIR and earth.at(p) == AIR:
                    world.pop(p, None)
                else:
                    world[p] = block
            row["why"] += [f"{n} blocks: {w}" for w, n in collections.Counter(bad.values()).most_common(3)]
    return world, rows, owner


def tell(rows):
    put, left = sum(r["put"] + r["already"] for r in rows), [r for r in rows if r["left"] or r["why"]]
    print(f"{len(rows)} things: {put} blocks in place, {len(left)} things need a look")
    for r in left:
        print(f"  {r['file']} #{r['n'] + 1} {r['what']}: {r['put'] + r['already']} in, {r['left']} left out"
              + (f" ({'; '.join(r['why'])})" if r["why"] else ""))


def apply(out, folder):
    out = Path(out)
    base = read_blocks(out / "base.csv")
    world, rows, _ = compose(base, Place(out, folder), Stairs(out), folder)
    write_blocks(out / "blocks.csv", {p: b for p, b in world.items() if plain(b) != AIR})
    write_blocks(out / "dug.csv", {p: b for p, b in world.items() if plain(b) == AIR})
    (out / "edits.json").write_text(json.dumps(rows, indent=1))
    tell(rows)
    return rows


# -- keeping what was built in the game -------------------------------------
def find_offset(world, theirs):
    """Where our world stands in theirs, by where the stairs and doors are."""
    pick = lambda w: {p: b for p, b in w.items() if b.split("[")[0].endswith(("_stairs", "ladder", "_bars"))}  # noqa: E731
    ours, them = pick(world), pick(theirs)
    a, b = np.array(sorted(ours)), np.array(sorted(them))
    if not len(a) or not len(b):
        raise SystemExit("no stairs in that world: is it the campus?")
    a = a[:: max(1, len(a) // 400)]
    d = (b[None] - a[:, None]).reshape(-1, 3)
    u, n = np.unique(d, axis=0, return_counts=True)
    if n.max() < 0.5 * len(a):
        raise SystemExit(f"the campus is not in that world (best match {n.max()} of {len(a)} stair blocks). "
                         "Was it exported from this build? See CAMPUS.md.")
    return u[n.argmax()]


def stamp(out):
    """The name of a build: the map it holds, without the edits."""
    return pieces.stamp(out)


def read_any(path, tmp, build=None):
    path = Path(path)
    if path.suffix == ".csv":
        return read_blocks(path)
    if path.suffix in (".litematic", ".schem", ".nbt"):
        import litemapy
        if path.suffix == ".litematic":
            regions = litemapy.Schematic.load(str(path)).regions.values()
        else:
            regions = [read_sponge(path)] if path.suffix == ".schem" else [litemapy.Region.from_structure_nbt(path)]
        out = {}
        for r in regions:
            if isinstance(r, dict):
                out.update(r)
                continue
            for x, y, z in r.block_positions():
                b = r[x, y, z].to_block_state_identifier()
                if b != AIR:
                    out[r.x + x, r.y + y, r.z + z] = b
        return out
    mc = HERE.parent.parent / "renderers" / "mcweb"
    if not (mc / "node_modules").is_dir():
        subprocess.run(["npm", "ci", "--prefix", str(mc)], check=True)
    earth = ["--earth", str(tmp.with_name("earth.gz")), "--dug", str(tmp.with_name("captured_dug.csv"))]
    said = subprocess.run(["node", str(mc / "read_save.js"), str(path), "--out", str(tmp), *earth], stdout=subprocess.PIPE,
                          text=True, check=True).stdout
    print(said, end="")
    came = re.search(r"campus build ([0-9a-f]{8})", said)
    if build and came and came[1] != build:
        raise SystemExit(f"That world was exported from build {came[1]}, and this is build {build}: every place where "
                         "the map has changed since would look like your work. Check out the commit whose "
                         f"world/index.json says {came[1]}, run make campus there, keep the world, then update.")
    return read_blocks(tmp)


def read_sponge(path):
    import nbtlib
    root = nbtlib.load(str(path))
    s = root.get("Schematic", root)
    s = s if "Width" in s else root[""]
    w, h, l_ = (int(s[k]) & 0xFFFF for k in ("Width", "Height", "Length"))
    holder = s["Blocks"] if "Blocks" in s else s
    names = {int(v): str(k) for k, v in holder["Palette"].items()}
    data = bytes(np.asarray(holder["Data" if "Blocks" in s else "BlockData"], np.int8).tobytes())
    out, i, n = {}, 0, 0
    while i < len(data):
        v = k = 0
        while True:
            b = data[i]
            i += 1
            v |= (b & 127) << k
            k += 7
            if b < 128:
                break
        if names[v] != AIR:
            out[n % w, n // (w * l_), n // w % l_] = names[v]
        n += 1
    return out


def things_from(changed, place):
    """Group changed cells {position: (block, was)} into things tied to rooms."""
    grids = place.room_grid()

    def room(p):
        x, y, z = p
        far = None
        for floor, lo, grown, dist, names in grids:
            if y < floor - 1:
                continue
            i, j = x - lo[0], z - lo[1]
            if 0 <= i < grown.shape[0] and 0 <= j < grown.shape[1] and grown[i, j] >= 0:
                if dist[i, j] <= 2:
                    return names[grown[i, j]]
                far = far or names[grown[i, j]]
        return far
    home = {p: room(p) for p in changed}
    left, out = set(changed), []
    for start in sorted(changed):
        if start not in left:
            continue
        left.discard(start)
        group, queue = [], [start]
        while queue:
            p = queue.pop()
            group.append(p)
            for dx in (-1, 0, 1):
                for dy in (-1, 0, 1):
                    for dz in (-1, 0, 1):
                        q = p[0] + dx, p[1] + dy, p[2] + dz
                        if q in left and home[q] == home[p]:
                            left.discard(q)
                            queue.append(q)
        group.sort(key=lambda p: (p[1], p[2], p[0]))
        mid = np.mean(group, 0)
        if home[start]:
            number, storey = home[start]
            x0, _, z0, x1, _, z1 = place.rooms[home[start]]
            corner = ("s" if mid[2] - z0 > z1 - mid[2] else "n") + ("e" if mid[0] - x0 > x1 - mid[0] else "w")
            o = place.corner(home[start], corner)
            thing = dict(room=number, storey=storey, corner=corner)
            floor = o[1]
        else:
            o, thing, floor = None, {}, group[0][1] + 1
        # The same spot on the ground, in case the room is ever renumbered.
        level = max((h for h, y in place.levels.items() if y <= floor), key=lambda h: place.levels[h],
                    default=min(place.levels, key=int))
        thing.update(ground=place.metres(*((o[0], o[2]) if o else (group[0][0], group[0][2]))), level=int(level))
        top = place.height(group[0][0], group[0][2])
        if not o and top is not None and group[-1][1] > top - DEEP:
            thing["level"] = "ground"          # outdoors it goes up and down with the slope
        o = o or place.ground(thing["ground"], None if thing["level"] == "ground" else int(level))
        thing["blocks"] = [[p[0] - o[0], p[1] - o[1], p[2] - o[2], changed[p][0],
                            *([changed[p][1]] if changed[p][1] != AIR else [])] for p in group]
        out.append(thing)
    return out


def dump(things):
    """JSON with one block a line, so that a diff can be read."""
    out = []
    for t in things:
        head = json.dumps({k: v for k, v in t.items() if k != "blocks"})[:-1]
        if "blocks" in t:
            head += (", " if len(head) > 1 else "") + '"blocks": [\n    ' \
                + ",\n    ".join(json.dumps(b) for b in t["blocks"]) + "\n  ]"
        out.append("  " + head + "}")
    return '{"things": [\n' + ",\n".join(out) + "\n]}\n"


def capture(out, folder, source):
    out, folder = Path(out), Path(folder)
    if not (out / "base.csv").exists():
        raise SystemExit(f"{out} has not been built here yet: run make campus first")
    base, place, stairs = read_blocks(out / "base.csv"), Place(out, folder), Stairs(out)
    earth, holes = Earth(out), out / "captured_dug.csv"
    under, _, _ = compose(base, place, stairs, folder, (CAPTURED,), earth)
    now, rows, owner = compose(base, place, stairs, folder, (), earth)
    holes.unlink(missing_ok=True)
    theirs = read_any(source, out / "captured.csv", stamp(out))
    dx, dy, dz = (int(v) for v in find_offset(now, theirs))
    theirs = {(x - dx, y - dy, z - dz): b for (x, y, z), b in theirs.items()}
    # Earth as it was made is not in that list, only where it is gone or something else.
    seen = holes.exists()
    dug = {(x - dx, y - dy, z - dz) for x, y, z in read_blocks(holes)} if seen else set()
    was = lambda p: under.get(p) or earth.at(p)                                                 # noqa: E731
    got = lambda p: theirs.get(p) or (AIR if p in dug or not seen else earth.at(p))             # noqa: E731
    # Compare only where the export wrote chunks; beyond is the game's own land.
    at = np.array(list(now))
    lo, hi = at.min(0), at.max(0)
    x0, x1 = ((int(lo[0]) + dx - 4) >> 4 << 4) - dx, ((int(hi[0]) + dx + 4) >> 4 << 4) + 15 - dx
    z0, z1 = ((int(lo[2]) + dz - 4) >> 4 << 4) - dz, ((int(hi[2]) + dz + 4) >> 4 << 4) + 15 - dz
    if Path(source).suffix in (".litematic", ".schem"):       # only what the file covers
        t = np.array(list(theirs))
        (x0, _, z0), (x1, _, z1) = np.maximum(t.min(0), (x0, 0, z0)), np.minimum(t.max(0), (x1, 0, z1))
    inside = lambda p: x0 <= p[0] <= x1 and z0 <= p[2] <= z1 and p[1] >= 0     # noqa: E731
    differ = [p for p in under.keys() | theirs.keys() | dug if inside(p) and not alike(was(p), got(p))]
    lost = sum(p[1] < 0 and not alike(was(p), got(p)) for p in dug)
    if lost:
        print(f"{lost} blocks were dug out or built below the lowest block of the map: those are not kept")
    if len(differ) > 0.25 * len(under):
        raise SystemExit(f"{len(differ)} blocks differ from this build. The world was exported from another one: "
                         "capture it with the build it came from, then update.")
    path = folder / "edits" / CAPTURED
    old = json.loads(path.read_text())["things"] if path.exists() else []
    # A captured block that still stands stays in its thing; one that was taken
    # away again goes; one that could not be placed is kept for later.
    placed = collections.defaultdict(dict)
    for p, (name, i, j) in owner.items():
        if name == CAPTURED:
            placed[i][j] = p
    want = {p: (got(p), was(p)) for p in differ}
    keep, dropped, things = [], 0, library(folder)
    for i, thing in enumerate(old):
        rows_, origin = [], where(thing, place)[0]
        at_ = [q for q, *_ in cells_of(thing, origin, things)] if origin else [None] * len(thing["blocks"])
        for j, b in enumerate(thing["blocks"]):
            p = placed[i].get(j)
            if p is None:
                rows_.append(b)
                if at_[j] in want and alike(want[at_[j]][0], b[3]):     # still there, still refused
                    del want[at_[j]]
            elif p in want and alike(want[p][0], b[3]):
                rows_.append(b)
                del want[p]
            else:
                dropped += 1
        if rows_:
            keep.append({**thing, "blocks": rows_})
    new = things_from(want, place)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dump(keep + new))
    print(f"found the campus at {dx},{dy},{dz} in that world")
    print(f"{len(want)} new blocks in {len(new)} things, {dropped} earlier ones taken away, "
          f"{len(keep)} things kept -> {path}")
    for t in new[:20]:
        spot = f"{t['room']} floor {t['storey']}" if "room" in t else f"the grounds at {t['ground']}"
        n = collections.Counter(re.sub(r"minecraft:|\[.*", "", b[3]) for b in t["blocks"])
        print(f"  {spot}: " + ", ".join(f"{v} {k}" for k, v in n.most_common(4)))
    apply(out, folder)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("do", choices=("apply", "capture", "stamp"))
    ap.add_argument("out", help="a finished build, e.g. out/campus")
    ap.add_argument("folder", nargs="?", help="where it is kept, e.g. campus/main")
    ap.add_argument("world", nargs="?", help="capture: a world folder or .zip, .schem, .litematic or blocks.csv")
    a = ap.parse_args()
    if a.do == "stamp":
        print(stamp(a.out))
    elif not a.folder:
        ap.error("where are the edits kept? e.g. campus/main")
    elif a.do == "apply":
        apply(a.out, a.folder)
    elif a.world:
        capture(a.out, a.folder, a.world)
    else:
        ap.error("capture needs the world to read")


if __name__ == "__main__":
    main()
