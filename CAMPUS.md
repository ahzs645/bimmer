# CAMPUS: from the PGMaps floor plans to a campus you can walk

[PGMaps](https://github.com/ahzs645/PGMaps) holds the UNBC campus as clean
vector floor plans: every room, wall, door and tread, plus the walking network
its directions run on. This compiler turns those plans into Minecraft blocks.
It needs no IFC, no RVT and no Revit.

```sh
git clone https://github.com/ahzs645/PGMaps ../PGMaps
make campus             # -> out/campus, then walks every stair
make campus-facilities  # the Sport Centre (14) and the Forestry Laboratory (11)
make campus-world       # a world save to open in Minecraft
make campus SCALE=1.25 CAMPUS=out/campus-1.25     # roomier
```

The campus is drawn on three axis systems, up to 58 degrees apart. Voxelising
that directly gives saw-tooth walls. So nothing is voxelised here: the plan is
corrected first, and the blocks are laid out from the corrected plan.

## The stages

| | File | What it does |
|---|---|---|
| 1 | `source.py`, `facility.py` | Reads the plans. Colours are semantic in PGMaps, so use, walls, treads and seats separate exactly. Outdoor stairs, decks, windows and the LiDAR ground come from the shell. |
| 2 | `correct.py` | **Flattens and straightens.** Finds the axis systems, gives every place the turn that squares it, and solves one continuous map for all storeys. Rooms stay rigid; corridors and outdoors take up the strain. |
| 3 | `snap.py` | **Puts walls on whole blocks.** Each wall run gets one integer. All storeys are solved together, so walls stay stacked, and no room or corridor may close. |
| 4 | `stairs.py` | **Re-plans every stair** (below). |
| 5 | `build.py` | Floors, walls, doors, stairs, lifts, rails, windows, seating, lamps, ground. Writes `blocks.csv` like the rest of this repo. |
| 6 | `audit.py`, `walker/` | Proves you can walk it (below). |

A storey is 4 blocks: 1 of slab, 3 of air. Real storeys here are 3 m, but three
blocks cannot work: a stair block needs 3 clear blocks above the step before it.

### Stairs: a solution for every case

Real treads rise 150 mm over 280 mm. A stair block rises one over one. So each
flight is searched again as a path from the landing below to the landing above,
using only moves that need no jump. The first option that works is kept:

| Option | What it may do | Campus | 14 | 11 |
|---|---|---|---|---|
| `faithful` | stay on the drawn treads, near the drawn heights | 64 | 6 | 1 |
| `adapted` | stay in the well, heights free | 2 | | |
| `opened` | also cut a wall standing under the drawn treads | 10 | 3 | |
| `widened` | also use up to a block or two of floor beside the well | 7 | | |
| `carved` | also cut partitions beside the well | | | |
| `ladder` | a ladder shaft | | | |

No stair needed the last two at 1:1. At 1.25 two flights are `carved`. The
self-test covers the ladder.

Rules the search obeys, measured with real movement physics in `walker/`:

* A step up is a stair block **facing the way it is entered**. From the side at
  the bottom, a player is stuck.
* Three clear blocks over every step that has a higher one after it. 2.5 fails.
* Turning 90 degrees on the stairs works. Doubling back needs one flat block.
* `shape=straight` is written explicitly, so the game does not bend corners.

Stairs whose drawing stops at the cutting plane are continued up their own well.
One, 07-S204, passes its last floor and climbs on to the top of a tower.
A stair whose own steps would shut its landing in is planned again.
Flights that cut off each other's landings are re-ordered and solved again.
Level changes of one block inside a floor get a stair block. All ten lifts
become ladder shafts, placed where they do not block a passage.

### Closing the gap to the source

Some rooms and stairwells are drawn with no door. PGMaps' walking network says
where people do walk, so it is used as a witness: where it passes and the blocks
do not, the wall is opened at the cheapest place. This runs before the lifts
exist, so stairs alone have to reach everything.

## What is proved

`audit.py` reads only `blocks.csv` and floods the world with no jumps, no drops
and **no lifts**. Then `walker/` drives Minecraft's movement physics
(prismarine-physics) along each stair, up and down, and along one continuous
route from the lawn to each stair and to every eighth room.

| | Campus | 14 | 11 |
|---|---|---|---|
| Stairs walked up and down | 83 of 83 | 9 of 9 | 1 of 1 |
| Lift ladders climbed | 27 of 27 | 2 of 2 | |
| Routes from the lawn, both ways | 316 of 316 | 25 of 25 | 6 of 6 |
| Room stops of the source reached | 999 of 999 | 16 of 16 | 5 of 5 |
| Rooms entered | 1195 of 1206 | 53 of 53 | 28 of 29 |
| Junctions of the walking network | 4726 of 4726 | 56 of 56 | 19 of 19 |

Every stair PGMaps names (87 stops in the three buildings) has a built flight.
The campus also passes at 1.25 blocks per metre with no change.

`selftest.py` runs it all on a made-up building with a wing at 30 degrees. It
also takes a step out of each stair and checks that the audit notices.

## What it costs

* **Rooms are smaller inside.** Walls are 150 mm in life and one block here. At
  1 block per metre a room keeps a median of 0.56 blocks of floor per square
  metre. Relative sizes hold (correlation 0.995). `SCALE=1.25` helps.
* **Distances shift a little.** The middle 90% of the plan is stretched by 0.86
  to 1.14. Outdoor space between the wings takes most of it.
* **Curves stay curved, in steps.** The 04 rotunda, 06 and the Agora arc have no
  axis to be squared to.
* **Stairs are shorter than life**, since they climb at 45 degrees. The rest of
  the well becomes landing.
* Eleven of the 1,206 rooms cannot be entered on foot. Seven are too small to
  keep any floor. Three are the library lift shaft, which has its ladder. One is
  a real room: 06-219, a narrow crescent behind the raked seats of the lecture
  theatre, which the seating closes off.
* The physics are prismarine's copy of the game's, not the game itself. Nobody
  has yet walked this world in a Minecraft client. In the client, placing or
  breaking a block beside a stair can bend it into a corner.
* The two detached buildings are worlds of their own. They have no windows: the
  source draws none.
* Lift ladders are for climbing. Routes that step on and off them mid-way are
  not covered by the no-jump guarantee.

`out/` is not committed.
