"""A tree from its height. grounds.py plants them; pieces.py stores one line for each."""
from __future__ import annotations

import functools

import numpy as np

TREE = {True: ("minecraft:birch_log[axis=y]", "minecraft:birch_leaves[distance=1,persistent=true,waterlogged=false]"),
        False: ("minecraft:spruce_log[axis=y]", "minecraft:spruce_leaves[distance=1,persistent=true,waterlogged=false]")}


@functools.lru_cache(None)
def crown(h, leafy):
    """[(up, south, east)] of the leaves of a tree h blocks tall."""
    out = []
    if leafy:
        r = min(1.4 + h * 0.13, 3.0)
        low, mid = max(2, int(h * 0.35)), h * 0.68
        for y in range(low, h + 1):
            w = r * np.sqrt(max(0.0, 1 - ((y - mid) / (h - mid + .6)) ** 2)) if y >= mid else r * (0.6 + 0.4 * (y - low + 1) / (mid - low + 1))
            out += [(y, a, b) for a in range(-3, 4) for b in range(-3, 4) if a * a + b * b <= w * w + .3]
    else:
        r, low = min(1.3 + h * 0.085, 3.3), max(1, int(h * 0.22))
        for y in range(low, h + 1):
            w = r * (h + .6 - y) / (h + .6 - low) * (1 if (h - y) % 2 else 0.68)
            w = max(w, 1.0) if y < h else w          # no bare trunk between the branches
            out += [(y, a, b) for a in range(-3, 4) for b in range(-3, 4) if a * a + b * b <= w * w + .2]
    return out


def blocks(x, y, z, tall, leafy):
    """[(position, state)] of one tree, trunk first."""
    wood, leaf = TREE[bool(leafy)]
    trunk = [((x, y + k, z), wood) for k in range(tall - 1)]
    return trunk + [((x + c, y + k, z + r), leaf) for k, r, c in crown(tall, bool(leafy)) if not (r == c == 0 and k < tall - 1)]
