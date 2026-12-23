# walker: walk every stair

Simulates a survival player (0.6 x 1.8, step height 0.6, walking, never jumping)
tick by tick with [`prismarine-physics`](https://github.com/PrismarineJS/prismarine-physics)
and 1.20.4 collision shapes. No server or client.

```sh
cd walker && npm ci
node walk_stairs.mjs --self-test            # add --verbose for the reasons
node walk_stairs.mjs <build_dir>            # blocks.csv + stairs.json -> stairs_walk.json
node walk_stairs.mjs <build_dir> --tour tour.json   # -> tours_walk.json
```

Options: `--allow-jump`, `--doors pass|open|closed`, `--only TEXT`, `--verbose`.
Exit code: 0 all walk both ways, 1 some fail, 2 bad input.

**Input.** `blocks.csv` is `x,y,z,block` (y up; states may be quoted). `stairs.json` is
`{"stairs":[{"id","option","path":[[x,y,z],...]}]}`, `path` being feet cells from bottom to
top, adjacent in plan. Tours are `{"tours":[{"id","path"}]}`. Unknown keys are ignored;
unknown blocks or state values are an error.

**What a pass means.** The player spawned at the first cell, touched every path cell in
order (within 0.35 block; retries use 0.2 and 0.1), arrived, then walked back from there.
A fresh spawn at the top happens only if the climb failed. Failures give a reason (`stuck`,
`fell`, `head bump`, `timed out`, `spawn suffocates`, `bad path`), position and blocks.
`passes_with_jump` says whether jumping would rescue it. In tours `up`/`down` mean out/back.

**Assumptions**
- Doors and fence gates have no collision by default, iron ones included.
- Closed non-iron trapdoors on a ladder segment of the path are opened (`hatches_opened`).
- States are used as stored: panes, fences and stair corners are not reconnected.

## Measured walkability rules

Pinned by the self-test, each in all four compass directions, up / down.

| Situation | Result |
|---|---|
| 3 air above the foot cell and every tread with a higher tread after it | pass / pass |
| Same, but 2 or 2.5 air (top slabs, upside-down stairs) | head bump / head bump |
| 2 air above the last tread and the top landing | pass / pass |
| 90° turn on treads, no landing, each stair facing the way it is *entered* | pass / pass, also in a 1-wide well |
| 90° turn where the next stair keeps the old facing, or the corner stair already faces the exit | stuck / pass |
| 180° turn onto the adjacent stair without a landing | stuck / pass |
| Stair entered sideways from its bottom level | stuck / pass |
| Stair entered sideways from half height or its top level | pass / pass |
| Diagonal step, flat or onto a stair, 0 or 1 of the two corner cells walled | pass / pass |
| Diagonal step, both corner cells walled | stuck / stuck |
| Spiral of radius 1 in a 3x3 shaft: 8 treads per turn, or 4 stairs + 4 flat corners | pass / pass |
| Spiral of radius 1, 4 treads per turn by diagonal moves, corner cells open | pass / pass |

Why 3 air: the player is wider (0.6) than half a tread (0.5), so it still overlaps the
previous column by 0.1 while already a full block higher. That column needs 2.8 clear.

## Library quirks handled here

- `Block.fromString` gives omitted properties value index 0, so a stair without
  `waterlogged` becomes waterlogged and the player swims. `world.mjs` fills in defaults.
- The physics reads `block.position` and reuses its cursor: `getBlock` returns a fresh view.
- Its step-up needs the full 0.6 of headroom where vanilla may use less. This is stricter,
  and only matters for ceilings between 2.3 and 2.4 above the feet.
- It resolves x before z; vanilla starts with the larger component. The self-test therefore
  runs every scene in four rotations.

## second/: the same walks on other physics

A small Rust program on [`ghast-physics`](https://github.com/Crefax/Ghast) (MIT or Apache-2.0),
Minecraft 26.4. No server or client, and nothing of Mojang's is downloaded.

```sh
make campus-second      # from the top folder; or:
cargo run --release --manifest-path walker/second/Cargo.toml -- <build_dir> [--tour] [--doors hand|pass|open|closed] [--only TEXT]
```

It reads the same `blocks.csv`, `stairs.json` and `tours.json`. `--doors hand`, the default, starts
with every door shut and clicks the one in the way. With `open`, every door stands open all
the time, and some then block the way past: that is so in the game as well.
Exit code: 0 all walk both ways, 1 some fail, 2 bad input.
