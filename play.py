#!/usr/bin/env python3
"""Play the campus: the same one, in either of two games.

    python3 play.py minecraft           # in the browser, nothing to install
    python3 play.py minecraft --save    # put it into the saves of Minecraft Java
    python3 play.py rustcraft           # put it into the saves of Rustcraft, and start the game
    python3 play.py rustcraft --save    # only put it there

Both worlds are made from the same blocks.csv, by `make campus-world` and `make campus-rustcraft`.
If you built them here, those are taken; if not, the ones of the web page, which are built
together too. Needs Python 3.9 and nothing else.

Rustcraft (github.com/rustcraft-dev/rustcraft, MIT) is a program for your computer. The first time,
its newest release is fetched from its own server, dl.rustcraft.dev (about 200 MB), compared with
the checksum given there, and unpacked in out/games. If you have the game already, use --save.

A campus you have played in is never overwritten: when there is a newer one, the old one stays
beside it under another name.
"""
import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
import webbrowser
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SITE = "https://projects.ahmadjalil.com/bimmer"
FORGE = "https://dl.rustcraft.dev/v1"
FORMAT = 11                              # of the world's files, as scripts/campus/rustcraft.py writes them
MARK = "campus-build.txt"                # in the world's folder: which build it is
GAMES = {
    # the world built here, the published one, its folder in saves/
    "minecraft": ("world.zip", "play/world.zip", "UNBC campus"),
    "rustcraft": ("rustcraft/unbc-campus.zip", "downloads/unbc-campus-rustcraft.zip", "unbc-campus"),
}


def saves(game):
    """Where that game looks for worlds on this computer."""
    system, home = platform.system(), Path.home()
    if system == "Windows":
        return Path(os.environ.get("APPDATA", home / "AppData/Roaming")) / (".minecraft" if game == "minecraft" else "rustcraft") / "saves"
    if system == "Darwin":
        return home / "Library/Application Support" / game / "saves"
    if game == "minecraft":
        return home / ".minecraft/saves"
    return Path(os.environ.get("XDG_DATA_HOME") or home / ".local/share") / "rustcraft/saves"


def ask(url, timeout=60):
    """A request that says what it is: the game's server refuses the name Python gives by itself."""
    return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "campus-play/1.0"}), timeout=timeout)


def fetch(url, to, sha=None):
    """A file of the web, whole or not at all."""
    part, sums = Path(f"{to}.part"), hashlib.sha256()
    part.parent.mkdir(parents=True, exist_ok=True)
    with ask(url) as r, open(part, "wb") as f:
        size, got = int(r.headers.get("Content-Length") or 0), 0
        while data := r.read(1 << 20):
            f.write(data)
            sums.update(data)
            got += len(data)
            if size > 5e7 and sys.stdout.isatty():
                print(f"\r  {got / 1e6:.0f} of {size / 1e6:.0f} MB", end="", flush=True)
    if size > 5e7 and sys.stdout.isatty():
        print()
    if sha and sums.hexdigest() != sha:
        part.unlink()
        sys.exit(f"{url} is not the file its makers list (other checksum). Nothing was installed.")
    part.replace(to)
    return Path(to)


def world_of(game, build, folder):
    """The zip of the campus for this game: built here, or else the published one."""
    here, there, _ = GAMES[game]
    mine, blocks = build / here, build / "blocks.csv"
    if mine.exists():
        if blocks.exists() and blocks.stat().st_mtime > mine.stat().st_mtime:
            sys.exit(f"{mine} is older than the campus you built. First: make campus-{'world' if game == 'minecraft' else 'rustcraft'}")
        print(f"the campus built here: {mine}")
        return mine
    print(f"the campus of {SITE}")
    return fetch(f"{SITE}/{there}", folder / "world.zip")


def put(archive, name, into):
    """Unpack a world as saves/<name>, unless that very build is there. What was there is kept."""
    with zipfile.ZipFile(archive) as z:
        files = [i for i in z.infolist() if not i.is_dir()]
        build = hashlib.sha256("".join(sorted(f"{i.filename} {i.CRC:08x}\n" for i in files)).encode()).hexdigest()
        at = into / name
        if at.exists():
            mark = at / MARK
            if mark.exists() and mark.read_text().strip() == build:
                print(f"it is there already, with whatever you did in it: {at}")
                return at
            kept, n = into / f"{name} until {time.strftime('%Y-%m-%d')}", 2
            while kept.exists():
                kept, n = into / f"{name} until {time.strftime('%Y-%m-%d')} ({n})", n + 1
            at.rename(kept)
            print(f"the campus that was there is now called: {kept.name}")
        into.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=into, prefix=".campus-") as tmp:
            z.extractall(tmp)
            inside = Path(tmp, files[0].filename.split("/")[0])          # each has one folder, with the world in it
            (inside / MARK).write_text(build + "\n")
            inside.rename(at)
    print(f"put into {at}")
    return at


def rustcraft(games):
    """The folder of the game itself: the newest release, fetched unless it is here."""
    system = {"Linux": "linux", "Darwin": "macos", "Windows": "windows"}.get(platform.system(), "?")
    machine = {"amd64": "x86_64", "arm64": "aarch64"}.get(platform.machine().lower(), platform.machine().lower())
    try:
        with ask(f"{FORGE}/channels/stable.json", 30) as r:
            releases = json.load(r)["releases"]
    except OSError as e:
        here = sorted(games.glob("rustcraft-*/bin"), key=lambda p: p.stat().st_mtime)
        if here:
            return here[-1].parent
        sys.exit(f"dl.rustcraft.dev does not answer ({e}).")
    for release in releases:
        file = release["archives"].get(f"{system}-{machine}")
        if file and (release.get("world_format") or 0) >= FORMAT:
            break
    else:
        sys.exit(f"Rustcraft has no release for this computer ({system}, {machine}). The campus is in its saves folder all the same.")
    at = games / f"rustcraft-{release['version']}"
    if at.exists():
        return at
    print(f"Rustcraft {release['version']} from dl.rustcraft.dev, {file['size'] / 1e6:.0f} MB:")
    archive = fetch(f"{FORGE}/blobs/{file['sha256']}", games / file["name"].replace("/", "_"), file["sha256"])
    half = games / f".{at.name}"
    shutil.rmtree(half, ignore_errors=True)
    if archive.suffix == ".zip":
        with zipfile.ZipFile(archive) as z:
            z.extractall(half)
    else:
        with tarfile.open(archive) as t:
            t.extractall(half, **({"filter": "data"} if hasattr(tarfile, "data_filter") else {}))
    archive.unlink()
    inside = half if (half / "bin").is_dir() else next(half.glob("*/bin")).parent
    inside.rename(at)
    shutil.rmtree(half, ignore_errors=True)
    return at


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("game", nargs="?", choices=GAMES)
    ap.add_argument("--save", action="store_true", help="only put the world into the game's saves folder")
    ap.add_argument("--saves", type=Path, help="that folder, if it is not where the game usually has it")
    ap.add_argument("--build", type=Path, default=HERE / "out/campus", help="where `make campus` built")
    a = ap.parse_args()
    if not a.game:
        try:
            answer = input("1  Minecraft, in your browser\n2  Rustcraft, a game for your computer (200 MB the first time)\nWhich one? ").strip()
        except EOFError:
            answer = ""
        a.game = {"1": "minecraft", "2": "rustcraft"}.get(answer) or sys.exit("python3 play.py minecraft, or python3 play.py rustcraft")
    if a.game == "minecraft" and not a.save:
        print(f"{SITE}/play/")
        webbrowser.open(f"{SITE}/play/")
        return
    into = a.saves or saves(a.game)
    with tempfile.TemporaryDirectory() as tmp:
        try:
            put(world_of(a.game, a.build, Path(tmp)), GAMES[a.game][2], into)
        except PermissionError as e:
            sys.exit(f"{e}\nIs the game still running? Close it and try again.")
    if a.save:
        print(f"In the game: Singleplayer, then {GAMES[a.game][2]}")
        return
    game = rustcraft(HERE / "out/games")
    print("Starting Rustcraft. In the game: Singleplayer, then unbc-campus")
    exe = game / "bin" / ("rustcraft.exe" if platform.system() == "Windows" else "rustcraft")
    sys.exit(subprocess.call([str(exe), "--game-folder-path", str(into.parent), "--assets-folder-path", str(game / "data")]))


if __name__ == "__main__":
    main()
