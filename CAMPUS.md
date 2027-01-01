# CAMPUS: from the PGMaps floor plans to a campus you can walk

[PGMaps](https://github.com/ahzs645/PGMaps) holds the UNBC campus as clean
vector floor plans: every room, wall, door and tread, plus the walking network
its directions run on. This compiler turns those plans into Minecraft blocks.
It needs no IFC, no RVT and no Revit.

```sh
make campus-load        # schematics from the stored pieces, nothing to build
make campus             # build all of it: -> out/campus, then walks every stair and path
make campus-materials   # after a change of campus/materials.json: new materials, nothing built again
make campus-world       # a world save to open in Minecraft
make campus-rustcraft   # the same campus for Rustcraft, another game
make campus-keep SAVE=world.zip     # keep what you built in the game
make campus-update      # newest PGMaps, with everything you kept put back
make campus-page        # the web page: map, slopes, downloads
make campus SCALE=1.25 CAMPUS=out/campus-1.25     # roomier, a world of its own
```

Everything the build needs is in this repository. See
[Updating the map without losing your work](#updating-the-map-without-losing-your-work).

The campus is drawn on three axis systems, up to 58 degrees apart. Voxelising
that directly gives saw-tooth walls. So nothing is voxelised here: the plan is
corrected first, and the blocks are laid out from the corrected plan.

## The stages

| | File | What it does |
|---|---|---|
| 1 | `source.py`, `facility.py` | Reads the plans. Colours are semantic in PGMaps, so use, walls, treads and seats separate exactly. Outdoor stairs, decks, windows and the LiDAR ground come from the shell. |
| 2 | `correct.py`, `campus/straight.json` | **Straightens by rules** ([below](#straight-by-rules-not-by-warping)). Every named part of the campus is a solid piece: it turns square and moves, and never bends. Only the hallway ground between two pieces gives. |
| 3 | `snap.py` | **Puts walls on whole blocks.** Each wall run gets one integer. All storeys are solved together, so walls stay stacked, and no room or corridor may close. |
| 4 | `stairs.py` | **Re-plans every stair** (below). |
| 5 | `build.py`, `square.py`, `fronts.py`, `garden.py` | Squares what is still slanted ([below](#no-warp-snap-to-straight)), then floors, walls, doors, stairs, lifts, rails, windows, seating, lamps, ground. Writes `blocks.csv` like the rest of this repo. |
| 6 | `grounds.py`, `drawn.py`, `shells.py`, `outdoors.py`, `canopies.py`, `trees.py` | **Lays the whole site** on the LiDAR ground ([below](#the-ground-the-slopes-and-everything-between-the-buildings)). |
| 7 | `finish.py`, `campus/materials.json`, `campus/outside.json` | **Says what the rooms are made of** ([below](#materials)), and the [outside walls](#the-outside-of-the-buildings). |
| 8 | `under.py` | **Fills the ground** down to bedrock, fences the edge, and digs the tunnel and the dungeon ([below](#under-the-campus)). |
| 9 | `audit.py`, `walker/` | Proves you can walk it (below). |

A storey is 4 blocks: 1 of slab, 3 of air. Real storeys here are 3 m, but three
blocks cannot work: a stair block needs 3 clear blocks above the step before it.

### Straight by rules, not by warping

`campus/straight.json` names the parts that stay straight. Each is one solid piece.

```json
{"name": "Street by 07-172", "area": [[-24, -54], [-2, -60], ...]}
{"name": "10 east", "area": [...], "parallel_to": "Street by 07-172"}
{"name": "Skywalk 04-08", "line": [[-34, -69], [-6, -77]], "wide": 6, "parallel_to": "Street by 07-172"}
{"name": "06 east", "area": [...], "quarter": 1}
```

| Field | Meaning |
|---|---|
| `area`, or `line` and `wide` | the part, in PGMaps metres (x, z) |
| `parallel_to` | parallel to the part of that name, which stands above it in the file. Every part ends up square to the grid; this settles by whose walls, when its own are drawn a little off or do not agree |
| `quarter` | that many quarter turns more. This makes 06 a square corner in place of a curve |
| `move` | blocks to shift it by, `[x, z]`, where the best fit is not what you want |

The same file has seven short lists for what the pieces alone do not settle. All areas are
in PGMaps metres, on the plan as drawn.

| List | What it does | Used for |
|---|---|---|
| `open` | lets the plan part between two pieces, along a `line` whose first point is the hinge. The wedge that opens becomes hallway | between 07 and 05 |
| `clear` | leaves out walls, glass and doors | the glass front, which folds up where the bridge beside it turns square |
| `corners` | draws a slanting hallway again with square corners. `hall` is its new middle line, `wide` its width, `area` the old one. The rooms beside it grow or give way to the new wall, and their doors move along | the west service corridor of 07, the offices along the garden |
| `floor` | adds floor the plan forgot, at the height of the floor at its first point | nothing at present: its last holes were ramps, which are read from the plan now |
| `rails` | puts a rail along a `line`, on the higher of the two floors beside it | between the two halves of the ramp up to 08-106 |
| `screens` | makes thin walls in an open hall glass | the 09 atrium |
| `gardens` | makes a winter garden of an opening (`garden.py`). `at` is a point in it, `rise` how far the glass stands above the old roof | between 07 and 05 |

**The winter garden is not on the plan.** 05 stands at an angle to 07 in life. Turning both
square opens a wedge between them, and a bare hall of that size is dull. So it has a high
glass roof, two beds with trees and flowers, a fountain and benches. Two clear blocks stay
free all round, so every way across it is still a way.

`open`, `corners` and `gardens` work at one block per metre only. At another `SCALE` they are left out.

What happens with them, in `settle()` and `square_rooms()`:

1. Each piece is taken **from the plan as drawn** and turned square.
2. The pieces are placed so that the points where they meet stay together as well as
   they can. Pieces that touch and face the same way move as one.
3. No two may stand on the same ground. A pair that does parts by the least it takes.
4. A room is never in two pieces. One that lies between pieces becomes a piece of its
   own: it turns square, moves up to 3 blocks to stand clear, and is trimmed where it still overlaps.
5. The hallway *ground* between them is stretched to connect. With `"between": "straight"` in
   `campus/straight.json`, as it is now, no wall there is bent: see
   [below](#no-warp-snap-to-straight). Without that line the walls stretch with the ground.
6. A wall or floor that is one in the plan and lies across a joint is joined again straight
   across it (`joined()`), up to five blocks. Without that the front of the bookstore had two holes.

The round stair of the Agora is part of the bookstore's piece as a whole, with both walls it
passes between. Before, only its lower half was, and the upper half was pulled askew.

The floors of 21 rooms of the main campus are still bent by more than 25 cm, because they lie across
a joint. Their walls are not.

#### No warp, snap to straight

The stretched ground between the pieces decides only *where* a wall goes, never what shape it has:

* **A wall runs along the axis it is nearest to**, both its faces as far apart as drawn. Where
  it comes out of a piece it goes on in line with that piece, and where its two ends do not
  line up it turns one square corner (`squared()` in `correct.py`).
* **A stair is never bent.** One that would be is a small piece of its own, the same on every
  storey (`whole_stairs()`). Before, 261 treads were bent by more than 10 cm, now 8 are.
* **What is still slanted on the grid is squared there** (`square.py`), after the floors are laid
  and before anything is built. A slanted stretch is taken out and its ends are joined by an L,
  or by a Z with one step. A line counts only if every room keeps its neighbours, two
  clear blocks and at least three quarters of its floor, if stairs and the walking network stay
  on their side, and if every door on it finds a new place between the same two rooms. If
  none does, the wall stays slanted.

Measured on the walls of the main campus: 346 blocks in 43 places stood in slanted or jagged stretches,
now 189 in 23. Of the 14 that `square.py` found and left, 11 are round and three are kept slanted because
every square line would cost a room or a door: beside 04 on the third floor, and two on the first
floor, by the Agora and south of the bookstore.

What is drawn round stays round: the theatre in 06, the stair towers, the Agora stairs.

To keep another hallway straight, draw round it on PGMaps' map, add its corners as an
`area`, and run `make campus`. The layout is solved anew when the rules change.
Kept edits are stored by room, so they move along.

Three things keep people moving once walls sit on whole blocks (`snap.py`):

* **A hallway that is 1.45 m or wider gets two clear blocks.** None of them is one wide.
* A wall that a door or a column interrupts stays in one line.
* **Washroom stalls are left out** where they stand closer than 1.8 m. Each needs a block
  of wall and a block of room, and together they pushed the east side of 10 three blocks
  along, away from the bridge that ends there.

### Open spaces and floors

* A roof deck of the shell is not laid through a hall that has a higher roof and no
  floor there: the 07 atrium is open from the ground to its glass (`open_decks`).
* A lecture theatre is drawn on both its storeys. The upper one gets a floor only behind
  the last row (`under_rakes`).
* A wall ends under the next floor, or goes on as wall only where that floor has one too.
  A small room in a tall hall gets a lid of its own.
* The colours PGMaps gives rooms are for maps. In the world, offices and classrooms have
  grey carpet and everything else stone, unless [its materials](#materials) say more. The plan pictures and the web page keep the colours.

**The ground stays outside.** Where the plan has a hole in a floor that stands on the ground,
the grass used to come up inside the building. Now a hole with the building over it and floor
beside it is floor (`no_earth_indoors`). `audit.py` fails if grass can be seen in any room or
hallway with the doors shut.

### Ramps

PGMaps draws its ramps as sloping floor, in two colours of their own: `D5EEF6`, and `D3D6D4` for
the side aisles of lecture theatres. For a long time only level floor was read here, so each ramp
was a hole or a flat floor. `read_ramps` in `source.py` reads them now, twelve in all:

| Ramp | Rise in life | Length |
|---|---|---|
| 04-123, straight, in front of the vestibule | 1 m | 9.9 m |
| 04-126, curved, round the rotunda | 1 m | 13.3 m |
| Up to 08-106, two halves and a turn | 1 m | 14.3 m |
| 09, beside the six west steps | 1 m | 12 m |
| Both side aisles of the theatres 07-150, 07-152 and 07-158 | 1 m | 7 m each |
| Two into the round room 07-239 under the wide stairs of the Agora | 0.3 m | 2.8 m each |

`audit.py` goes down each one from cell to cell, and the walker walks it both ways. Squared walls
may land on a ramp, as in 04; `clear_ramps` in `build.py` then takes away the wall that stands on it.

A metre is one block. So a ramp is a quarter low floor, half of it half blocks, and a quarter high
floor, and no stair block. That makes it steeper in the middle than in life, and still a walk
without a jump. The three theatres used to be flat: PGMaps colours them twice, over the low floor and
level with the door, and now the low floor counts. The round room lies 0.3 m down in life and a
whole block here, which gives it headroom under the stairs.

Two more stand out of doors: at the west door of Neyoh and at the loading dock of 03. The plans do not
have them, but PGMaps has since placed both from photos ([below](#lights-shelters-and-small-things)).

### Materials

The build makes every wall and floor of one plain block. `finish.py` then swaps blocks for others
of the same shape, by the rules in `campus/materials.json`. All it adds is glass over
some rails, branches high under a roof and [what PGMaps measured indoors](#measured-indoors), so what was
proved about walking mostly still holds. The audit and the walkers run after it all the same.

A rule says where (`building`, `storey`, `use`, `rooms`; `hall` is every hallway) and what:

| Key | What it sets |
|---|---|
| `floor`, `wall`, `ceiling`, `door`, `lintel`, `frame` | that surface. `frame` is the posts in glass between two rooms |
| `stairs`, `landing`, `slab`, `rail` | stairs and their rails |
| `band`, `runner`, `border` | `[block, every]`: strips across a hallway floor, down the middle of its ceiling, along its walls |
| `pier`, `column`, `tree` | a bit of wall between two windows, a pillar that stands free, one that branches out under a high roof |
| `screen` | glass over a rail, up to the ceiling |
| `between`, `across` | instead of `wall` everywhere: only between a hallway and these rooms, or on the other side of that hallway. With `window` and `low` (lockers) |

The last rule that fits wins, surface by surface. `seen` says how we know.

* **06 and 07** follow photos taken inside: pale concrete with slate bands, granite piers and
  maple ceilings in 07; dark steps up to 06; there cream walls, a maple strip in the ceiling, red
  rails, the salmon landing 06-202, glass round both stairs of storey 3, and the blue wall with
  its framed windows across from teal lockers. The photos are not in this repository.
* **03, 05, 08, 09, 10 and 14** follow pictures on public web pages, mostly of the atrium alone:
  teal rails and timber columns in 03, wine-red steel in 10, the birch court and the green field
  in 14. Their other halls and rooms are a guess, or left plain.
* **04 and 11**: nothing was found. They have only the doors of the rest.

A floor block is also the ceiling of the storey below, so a wooden ceiling shows only where
nobody walks above it.

### Measured indoors

PGMaps has measured thirty-odd halls, windows, lockers and doors from photos. `halls.py`, called by `finish.py` after
the rules above, puts them on our rooms. A point of the plan is carried to its block with the same map and the same
nudge as the walls of its room (`settle.pkl` of each part, `halls.pkl` of the site), so it lands in the room it was
measured in. Which block stands for which material is the table `measured` in `campus/materials.json`.

| From | What it becomes |
|---|---|
| Floors, slate bands, carpets, linoleum | Floor blocks. A cell takes what covers most of it; a strip narrower than a block is one block wide. Between measured bands the guessed ones of `materials.json` go |
| Walls, panels, piers, the blue wall | Wall blocks, where a wall of ours is within one block of the line. An outside wall keeps its outside |
| Glass and the windows between rooms | Glass in the wall that is there, if one can look through it: a room on both sides, or the sky. Never an opening |
| Glass screens round the stairs 06-309 and 06-318 | The drawing has them as rows of doors. Those become glass, but for a door that is the only way to a strip of floor behind it, or a junction of the walking network |
| Columns | The pillar that stands there takes the material. Where there is none, a new one, if there is room |
| Hung ceilings | A layer of blocks or top slabs, never less than three blocks over the floor, and none near a stair |
| Lockers of storey 1 | Open iron trapdoors on the wall, two high: three sixteenths of a block, so a way two wide stays two wide. The map does not know their colour, and neither do we: steel is a guess. In Rustcraft they are wooden |
| Teal lockers and the black rack of 06, storey 3 | Blocks, two high. Where there is no room the wall itself takes the colour, and shows it on its other side too |
| Benches and tables | Half blocks |
| The rows of the Canfor Theatre | A cell under a seat is light, an aisle dark. There is no seat to sit on: a row is one block deep, and a seat would shut it |
| Doors that a photo shows | Birch; `acacia_door` for a glazed one, as it has the most glass of those a hand can open; `warped_door` for blue; `spruce_door` for brown |
| No floor over a stair (07-236, storey 3) | The hole is open again, with a rail at its edge |

What is new in the way must pass `Room` first: around it, every place that was reached is still reached, ways two
blocks wide still hang together, and no door, step, ramp or junction is beside or under it. What does not pass is left out, and
`finish.py out/campus -v` counts it.

**Names.** The rooms take PGMaps' own names (`room-names.json`), and a plain "Office" the name of the office, service or
club that is in it. `fetch.py` takes only that from the campus directory, into `room-offices.json`, and none of the people.

**Not built:** windows beside a door that are narrower than the block the door stands in; the sloping timber struts, lamps, signs
and rails thinner than a block; railings in the colours measured (the rules above have them already).

### Stairs: a solution for every case

Real treads rise 150 mm over 280 mm. A stair block rises one over one. So each
flight is searched again as a path from the landing below to the landing above.

A first version kept every stair one block wide and let it turn on a step. The
walker climbed all of them and a person at the keyboard did not: one step off
the line and you are against a wall. So a stair is now built the way players
build them for people to use:

* **Two blocks wide**, in straight flights.
* **It turns only on a flat landing**, 2 by 2. To double back, the landing is two
  deep and as wide as both flights.
* **Three clear blocks** over every step that has a higher one after it. 2.5 fails.
* A step up is a stair block **facing the way it is entered**. From the side at
  the bottom, a player is stuck. `shape=straight` is written explicitly, so the
  game does not bend corners.
* **A rail on every open side** ([below](#rails-guards-and-pits)).

The big stairs outdoors are not routed but laid as they are drawn (`grand_stairs()`
in `build.py`): the fan of the Agora, the straight one beside it, the one up to 05 and
the double one by 04. Each drawn tread becomes whole and half blocks at its own height
over its full width, so they keep their shape. Where the drawing is steeper
than a person can walk, a lane up the middle is made that is not. The
walls beside them are cut down to step height, with a rail on top.

A stairwell needs four blocks across for that, and the walls around it are moved
to give it (`flanks` in `snap.py`). The first option that works is kept:

| Option | What it may do | Main | 14 | 11 |
|---|---|---|---|---|
| `as drawn` | outdoors: every tread at its own height, over its full width | 4 | | |
| `wide` | two blocks wide, inside the well, near the drawn heights | 43 | 4 | 1 |
| `wide, moved` | heights free, up to a block of floor beside the well | 12 | 5 | |
| `wide, cut in` | also cut partitions beside the well | 22 | | |
| `faithful`, `adapted` | one block wide, inside the well | 1 | | |
| `opened`, `widened`, `carved` | one block wide, cutting or using floor beside the well | 1 | | |
| `ladder` | a ladder shaft | | | |
The one-block options are what is left for wells that hold no more. There,
turning on a step costs as much as four more steps. Two flights are
still one block wide: the spiral on top of 07-S204, and a short one by the 07 atrium.

Stairs whose drawing stops at the cutting plane are continued up their own well.
One, 07-S204, passes its last floor and climbs on to the top of a tower.
Its well gets a block more each way, because it turns more often than the others.
A stair whose own steps would shut its landing in is planned again.
Each end of a flight aims for the side of the well where the drawn flight comes in or out.
Flights over each other are solved as one well, from the bottom, from the top and from
the floors between, until each starts where the last one ends. `audit.py` fails if one
does not. Hallway floor beside a well is the last thing a stair may use.
Flights that cut off each other's landings are re-ordered and solved again.
Level changes of one block inside a floor get a stair block. All ten lifts
become ladder shafts, placed where they do not block a passage.

### Rails, guards and pits

The plans are cut at 610 mm, so the kerb under a handrail looks like a wall that
goes on up. `low_walls` in `source.py` tells the two apart: a guard has a rail
drawn along it, no floor behind it and a roof over that void. They are the sides
of the 03 bridges, the 10 atrium and the theatre galleries, 263 m in all, and
were solid walls before.

`guards()` in `build.py` then goes along **every edge a person can walk off**,
whether drawn or not: bridges, terraces, roofs, wells and the open sides of
flights. The rail stands on the last block of floor if two clear blocks are left
to walk on, else on a block of its own over the drop. Outside corners get a post,
because two rails that touch only at their tips let a player through. A rail that
would block a door or part one place from another is taken away again.
A landing one block up from the floor gets one too: step off it, and the only way
back is a jump.
The campus has about 2,200 blocks of rail in its main part, about 260 of them corner posts. In 17 places no rail
fits: it would stand in the headroom of a stair or in the way. There, too, `rims()` closes the edge itself, so the way along
it stays as wide as it was. No edge over a drop of two blocks or more is left open, but for the edge of a lawn.
Where a landing has another flight close under its edge, `rims()` stands an open iron trapdoor on
the landing's own rim: three sixteenths thick, waist high, out of the way of the heads below, and no hand can
shut it. It is two high where a step leads down onto it, and goes on beside the last step of the flight below. The search for a stairwell also prefers a layout that has no such edge (`unguarded()`), and a well that
ends up with one is searched again, shy of any landing that would hang over the next flight (`hangs()` in `stairs.py`).

Slots between a landing and a wall are floored over, and holes beside a flight
that one could step into and not leave are filled. A strip of floor a whole block under the seats on every side,
as in 07-212, gets half a block (`low_rows()`): one could step down to it, but only a jump led out.

### A closed outside

A plan has no gaps in its outside walls, but blocks made from it do: where a wall was
moved to its line and the one it met was not, where a roof stops a block short, where a wall
is drawn as high as its own storey and the room beside it is two storeys tall. `drafts()`
in `build.py` lets the open air in from above and follows it with every door shut. Whatever
room it gets into has a hole somewhere, and `seal()` closes it:

* A wall goes on up to the roof, in its own colour.
* A gap in a corner becomes wall. Where someone would look out, it is glass.
* A stair whose headroom sticks out of the building gets a glass bay round it, with a door
  if the stair comes out there.
* Nothing is put in front of a door.

The open middle of a theatre is not outside: it has a roof over it.

`audit.py` does the same with its own code on the finished world and fails if a room
is open to the air. In the version before this, it was 184 rooms.

Windows are read from the panes of the shell, in both shades of glass it uses, and stand at
their real height, on the courtyard side as well.

### Rooms that can be shut

The drawings also leave openings *inside*: a doorway whose door is not drawn, or the folding
gate of the bookstore. `fronts.py` closes them once everything else stands:

* A doorway of one or two blocks gets a door, or a pair. So do those of rooms the plan gives no
  number.
* A wider mouth, up to 9 blocks, of a room that has walls on at least 80 % of its edge gets a
  glass front with a double door. The bookstore has one.
* Where the plan has a wall and the blocks do not, it is wall again.
* Halls, stairwells, the cafeteria, the round theatre, the open floors of building 14 and
  niches beside a hallway stay as open as they are drawn.

`audit.py` counts what is left on the line `closed`. On the campus 1,670
rooms have walls and doors all round. In 31 a doorway is left where no
door fits, and 19 are open to the hall, as drawn.

### Glass roofs

The pitched roofs and skylights of the shell, the triangles over the Agora, the
atria and the gyms, are drawn from its mesh (`slopes` in `source.py`,
`pitched()` in `build.py`): light blue glass where the shell has glass, stone
and slabs elsewhere, closed at the ends. The flat ridge of a rounded roof belongs to it. A flat lid under glass is removed, so
the light comes in.

### Closing the gap to the source

Some rooms and stairwells are drawn with no door. PGMaps' walking network says
where people do walk, so it is used as a witness: where it passes and the blocks
do not, the wall is opened at the cheapest place. This runs before the lifts
exist, so stairs alone have to reach everything.

Being reached is not enough. The bridge of 10 was reached from one side, and to get
across one walked down to the ground floor and up again. So each step of the source's network
is also measured here (`detours` in `audit.py`). One that takes more than one and a half
times its length and 14 steps is opened as well, and the audit lists what is left.

And a door that is reached may still lead nowhere. PGMaps keeps a list of the main ways into the buildings
(`approaches.json`), each with a point inside, the doors and a point outside. In our world nine of them ended
at a blank wall: straightened, the outside wall stood a block or more in front of the doors that belong to it, and every
check passed, since one came to those doors from inside. `ways_out()` in `build.py` walks each one from inside. If the open air is not
reached in about the length of the way, the wall ahead gets doors, two wide where there is room. The ground
comes up to meet them, or a landing and steps lead down to it. `audit.py` walks them all again on the finished world, on the line `entrances`.

## The ground, the slopes and everything between the buildings

`grounds.py` puts the three buildings PGMaps has floors for on one site of
905 × 1050 blocks and builds what lies between them. Everything outdoors comes
from the 1 m LiDAR survey, or from PGMaps' and OpenStreetMap's lines laid on it.

| What | From | How sure |
|---|---|---|
| Height of the ground | LidarBC bare-earth model, 1 m, July 2024 | measured |
| 125 walking paths | PGMaps' revised network | drawn, checked by PGMaps |
| Roads, car parks, stall lines, crossings, beds, ponds | PGMaps' traced areas; OpenStreetMap where nothing is traced ([below](#the-ground-as-it-was-traced)) | drawn from air photos by PGMaps |
| About 6,400 trees | tops of the LiDAR canopy | place and height measured, **kind guessed from the height** |
| Eight buildings without plans (residences, childcare, bioenergy, maintenance and others) | PGMaps' `outside/` ([below](#the-outside-of-the-buildings)) | walls, roofs, windows and doors measured, turned square, **everything inside is made up** ([below](#inside-the-buildings-nobody-drew)) |
| The bridge | LiDAR surface over the bare earth | deck measured, parapet assumed |
| Street lights, shelters, steps, ramps, fences, the loading bay of 03 and small things | PGMaps' `outdoor-pieces.json`, `loading-bay.json` and others ([below](#lights-shelters-and-small-things)) | place and size from PGMaps, which has them from photos and the survey; the blocks are ours |
| Fire circle | PGMaps' courtyard: its place, and the two ways in between the benches | laid level with the path beside it; the slope runs round it |

`lidar.py` reads the survey once and keeps what the campus needs in
`campus/source/lidar.npz` (0.7 MB). `make campus-lidar` repeats it if a new
survey comes out. The build itself never needs the network.

### The ground as it was traced

PGMaps has traced every road, car park, walk, crossing, flower bed and pond as an area. `drawn.py` lays those
areas down cell by cell. An older centre line is only used where nothing was traced near it, such as in the woods.

| What | Built as |
|---|---|
| Roads and car parks | polished deepslate, at their true width |
| About 1,700 stall lines | one block of polished diorite wide, square to the grid if they are within 20 degrees of it. Lines that nobody painted are left out |
| Crossings | white stripes, every other block |
| Walks, plazas, gravel | andesite, polished andesite, diorite |
| Flower beds and garden plots | podzol with ferns, poppies and dandelions |
| Ponds | water, level, one block deep, with level banks |

### The outside of the buildings

PGMaps measured the outsides from the LiDAR survey and from photos. It comes in two parts.

**Buildings without floor plans** (`shells.py`): both residences, childcare, the power plant, bioenergy, facilities
management, maintenance and the lab shed. They used to be plain boxes. Each is now turned square to the grid about its
own middle, filled up to its real roofs, hollowed out, and given its windows and doors. That order leaves no hole,
however the measured parts meet. Wings at an odd angle keep it. Their insides are
[made up](#inside-the-buildings-nobody-drew), since nobody drew them. The dome north of the campus stands off our map. Were PGMaps to know nothing of a
building, the LiDAR box would still come.

**Buildings with floor plans** (`finish.py`, last step): the outside walls are brick, panels, siding or stone, by
building, place and height. `campus/outside.json` says which block stands for which of PGMaps' 101 materials. Change
it and run `make campus-materials`. Flat roofs stay as they are, since the same block is the ceiling below.

A block is one material all round, so an outside wall one block thick shows its brick or panels in the room too. Of
the 25,500 wall faces that the rooms have on outside walls, 39 % belong to blocks that nobody sees from outside:
earth, a second wall or a floor stands behind them. Those are now the room's own material (`inner` in `finish.py`),
at no cost. The other 61 % stay, because every way out takes floor. A lining one block thick would have to stand
in the room. It could go only where the room is four blocks deep there and has no window or door near: 16 % of the
faces, for 1,190 m2 of floor, 3.5 % of all rooms. 27 % of the faces are in hallways, which would get narrower. We
did not do that, nor give an outside wall a colour that PGMaps does not have, to please the room behind it.

**What stands out of those buildings** (`canopies.py`): canopies, porches, deep roof edges, sunshades, raised roofs,
plant rooms, ducts and stacks, from the same measured parts. One rule for all:

* Parts that touch are one thing. It goes with the spot of its building that it is nearest to, turned square with
  it, and its heights go with the storeys. Where ours are lower than in life, it comes down onto our roof.
* It is filled in half blocks. Only what is half a block or more in two directions counts. A flat roof becomes a
  slab at the nearest half block. Open frames and pergolas, railings, letters and thin pipes are left out.
* Over a roof we build what rises from it, over open ground what hangs there. A long bare wall on a roof is one block
  high, as the storey it belongs to in life is not in the plans. If less than half of a part would come out, none does.
* At least three clear blocks stay over all ground, paths and terraces, and nothing goes before a window or on a door.
  A canopy may move two blocks aside or one up for that. What is still in the way is left out. A flat roof with a door
  onto it is a roof: things stand on it, but not within two blocks of the door.
* A column stands only on lawn or paving under something we built, off the paths and away from doors, where the
  way beside it stays two wide. Thin ones are fence or wall posts.
* What touches nothing is left out. What is thick is hollow and has no way in, like the set-back top of 03, which
  has no plan here.

This gives 11,598 blocks, about half of them half blocks: 03's set-back top and teal eaves, 10's curved and V-shaped
roofs, 14's lobby, two canopies and plant, 04's towers and stacks, 05's vault and glazed walk, 06's three canopies
and roof edges, 08's piers and 09's sunshade. 21 columns and 30 stacks stand. In life there are many more columns:
most hold an open frame that is too thin to build, or stand where our wall is.
The porch by the patio of 05 (mostly) and the small canopy at the office door of 11 lie within our walls, which stand a
little further out than in life. The only lettering on these buildings, the words on the glass gable of 07, is too
fine for blocks. `campus/outside.json` names the materials here too, but these pieces take a new one only with the
next `make campus`.

### Inside the buildings nobody drew

One can go into all eight. **Everything inside is made up**, by rule, and kept plain (`insides.py`). `report.json`
says so for each, under `undrawn`. Only the places of the doors and the heights of the windows come from PGMaps.

| What | Rule |
|---|---|
| Doors | where PGMaps draws one, at most three blocks along the wall. Two leaves if the drawn one is 1.5 m or wider, on a level sill, with a path to it. The rest of a wide overhead door keeps its look |
| A house without a door | gets one on the side nearest a path, not in a window. Only the north wing of residence 2 needed that: its door is **assumed** |
| Floors | one at each door, and one under each row of windows: three or more windows on two sides, or one along half the house. Any other high window lights a hall. At least three blocks from floor to floor |
| Stairs | two wide, three clear blocks over each step. Several flights turn back over each other in a well of their own |
| Houses of three storeys or more | a corridor two wide down each straight wing, and rooms of three to seven blocks along it, each with a door. The walls between them avoid the windows. What is left over is open |
| All others | open floors |
| Light | a lantern every five blocks, on a bar under a high ceiling. Where a storey is only two blocks clear, a lit panel in the ceiling or the floor |

| Building | Doors outside | Storeys | Rooms and halls | Flights |
|---|---|---|---|---|
| Residence 1 | 5 | 4 | 162 | 5 |
| Residence 2 | 3, one assumed | 4 | 151 | 5 |
| Bioenergy | 1 | 2 | 2 | 1 |
| Facilities management | 2 | 2 | 2 | 1 |
| Power plant | 2 | 1 | 1 | |
| Maintenance | 5 | 1 | 1 | |
| Lab shed | 2 | 1 | 1 | |
| Childcare | 1 | 1 | 1 | |

A residence is really about 2.9 m from floor to floor. That is a slab and two clear blocks here, so its rooms are low.
Its two straight wings have the corridors; in residence 2 no way through leads from one wing to the other.
Silos, containers and small sheds beside a building stay shut.

These rooms are a list of their own in `places.json` (`shells`), not mixed with the rooms of the plans. `audit.py` goes
through each leaf of each of their doors, level, and to every cell of their floors, and fails if one cannot be
reached. The stairs are in `stairs.json` with the others, so both walkers climb them. Their routes also go to every
storey, and through every door.

### Lights, shelters and small things

`outdoors.py` builds what PGMaps has placed between the buildings. Each thing takes whole blocks, stands
square to the grid, and goes to the nearest free place. The ground under it is one level, and a path
leads to every floor one can walk on. New pieces of the same kinds come in with the next `make campus-update`.

| What | How it is built |
|---|---|
| 167 street lights, of fourteen kinds | iron poles with sea lanterns, 4 to 18 blocks high as measured; those in car parks on a stone foot. Nine more stand off our map or have no room |
| Outdoor steps | All of PGMaps' 21 flights and the ramp at Neyoh: 19 flights and the ramp by `outdoors.py`, two with the building they belong to ([below](#steps-out-of-doors)) |
| Two garden bridges | spruce planks with a hump and rails; the ground goes on beside them |
| Bus shelter | timber and glass, a bench, and a twisted roof made of half blocks between its four measured corners |
| Two bike shelters, by the bus loop and by 08 | green posts under smoked glass; lockers at the bus loop |
| Garden entrance, shed, gazebo, office trailer | the entrance has its deck and the gazebo is open; the huts are closed and **empty inside** |
| Rotary pavilion, arbour, sculpture | the garden's walks go on under the first two |
| Loading bay of 03 | a yard two blocks under floor 1, a ramp and steps up to it, and closed dock gates. The door between the docks opens |
| Yard fences | iron bars or boards on the lawn only, open at each gate and wherever a road or a walk goes through |
| Small things | 23 hydrants, 17 benches, 12 stop signs, 6 help phones, 5 flag poles, 5 power poles, 4 entrance signs, boulders, bushes, hedges, low garden walls, and 14 raised beds. They stand on the lawn, never on a way; the raised beds also on gravel |

### Steps out of doors

PGMaps gives each flight a foot, a head, a width and the number of its steps, which it counted on photos. It takes 0.15 m
a step, and so do we: **the height of a flight is assumed, not measured**. The survey's ground is smoothed, and shows many a
short flight as nearly flat. A flight rises by its steps, or by what the ground climbs if that is more: half a block for
every 0.5 m, so no jump is needed. Like the ramp, it is two blocks wide or wider, has a level landing at both ends, and gets its rail.

* **With its building.** Residences, childcare and maintenance were turned square to the grid (`shells.py`). A flight
  at such a front turns and moves with it.
* **The smallest shift.** If a wall, a door, a roof, water or another thing is in the way there, the whole flight moves to
  the nearest free place, eight blocks at most. The ground must climb there too, and a walk, a door or a front must
  be near both ends. It may be only as long as its climb needs, or two wide if it was wider.
* **One after another.** A flight that starts where another ends goes on from where that one ended here.
* **Joined.** An end that meets no walk gets one, round the rails and not over the steps.
* **Closed at a drop.** Where PGMaps has no rail and the ground beside a step lies more than a block lower, an open iron trapdoor
  closes the edge of the step, as indoors. That is three blocks.
* **With the building's own steps.** The steps of the dock of 03 are part of its loading bay, and those west of 08 are a stair of `build.py`.

`flights_moved` in `report.json` lists how many blocks each one moved. The furthest are the
childcare front (4.2) and the ramp at Neyoh (3.6), where the steps and the ramp share a small court. `make campus-check` walks each
of them both ways, as it does the ramps indoors.

Other steep stretches stay steep paths. PGMaps counts no steps there, and most are trails in the woods or lie
beside a wall, where the survey smears the ground.

### How a slope becomes blocks

1. **One map for the site.** The map that straightens the buildings is continued
   over the grounds by the same least squares. Buildings stay rigid and the open
   ground takes up the strain. The two detached buildings are placed by whole
   quarter turns and whole blocks, so their walls stay straight.
2. **Heights.** Storeys here are 4 blocks for 3 metres, so a building's doors do
   not sit at their true heights. The ground meets every door where it is, and
   eases to its true height over 40 blocks.
3. **Grading.** Paths and roads change by at most half a block from one block to
   the next, and grass by at most one, cutting and filling in equal parts. The
   doors are fixed points. So every path can be walked without a jump.
4. **Surface.** Paths are andesite, roads deepslate. Steps, and stretches as steep as steps,
   are stone brick.
5. **Doors.** Each outside door and outdoor stair gets the easiest walk to the
   nearest path. All 89 are joined.

### How steep the paths really are

Measured along each path on the LiDAR ground, over 8 metres at a time. Up to 5%
is easy going. Up to 8.3% (1 in 12) is as steep as a ramp may be. 82 of the 125
paths never go beyond that.

**An estimate, not an access survey.** The ground's height cannot show a kerb, a
handrail or a single step, and beside a retaining wall or an outdoor stair it is
smeared. Values over 20% are mostly such places. Do not plan a step-free route
from this table.

<details><summary>All 125 paths</summary>

| Path | Metres | Lowest to highest, m | Up to 5%, % of length | Up to 8.3% | Steeper | Steepest, % |
|---|---|---|---|---|---|---|
| Trail 08 | 1815 | 40.4 | 68 | 24 | 7 | over 20 |
| UNBC Connector · from Lot C | 693 | 13.4 | 79 | 6 | 15 | over 20 |
| Trail 04 | 507 | 5.4 | 94 | 6 | 0 | 7 |
| Trail 02 | 338 | 6.9 | 98 | 2 | 0 | 5 |
| Trail 10 | 314 | 1.6 | 100 | 0 | 0 | 3 |
| building 8 to busloop 2nd floor | 219 | 1.8 | 97 | 3 | 0 | 7 |
| Pond · south trail | 202 | 2.7 | 85 | 4 | 11 | over 20 |
| Trail 15 | 185 | 1.4 | 100 | 0 | 0 | 4 |
| University Way · creek trail | 180 | 2.4 | 92 | 8 | 0 | 7 |
| Keyoh Residence · lane | 174 | 8.1 | 59 | 6 | 35 | 15 |
| Campus Ring Road · west approach | 161 | 6.8 | 31 | 62 | 6 | 9 |
| Pond · north trail | 154 | 4.7 | 74 | 9 | 16 | over 20 |
| Trail 05 | 152 | 9.0 | 47 | 35 | 18 | over 20 |
| Botanical garden · labyrinth | 144 | 2.1 | 100 | 0 | 0 | 4 |
| Botanical garden · labyrinth loop | 132 | 0.8 | 100 | 0 | 0 | 3 |
| Sport Centre · south sidewalk | 126 | 3.5 | 93 | 7 | 0 | 7 |
| Pond · east trail | 124 | 3.9 | 34 | 61 | 5 | 9 |
| Trail 01 | 121 | 4.9 | 56 | 16 | 28 | 13 |
| Trail 03 | 118 | 5.3 | 60 | 29 | 11 | over 20 |
| Trail 18 | 115 | 0.3 | 100 | 0 | 0 | 2 |
| Campus Ring Road · north drive | 114 | 5.3 | 62 | 19 | 19 | 12 |
| Botanical garden · entrance path | 113 | 3.8 | 81 | 15 | 4 | 8 |
| Community garden · road edge | 109 | 4.8 | 59 | 27 | 14 | 9 |
| Trail 09 | 105 | 3.6 | 76 | 14 | 10 | 18 |
| Trail 07 | 94 | 5.2 | 43 | 23 | 34 | 12 |
| Trail 14 | 94 | 2.1 | 100 | 0 | 0 | 4 |
| Neyoh Residence · worn track to the crossing | 93 | 3.0 | 86 | 9 | 5 | 10 |
| Library · north walk | 91 | 6.5 | 98 | 0 | 2 | over 20 |
| Pond · trail to University Way | 91 | 8.1 | 7 | 31 | 62 | 15 |
| Agora · cafeteria walk | 82 | 0.8 | 100 | 0 | 0 | 2 |
| Compost garden · parking path | 76 | 1.7 | 94 | 6 | 0 | 6 |
| Teaching Lab · west sidewalk | 68 | 1.3 | 87 | 0 | 13 | 12 |
| efl to building 4 | 65 | 9.5 | 45 | 7 | 48 | over 20 |
| David Douglas garden · west walk | 64 | 0.7 | 93 | 7 | 0 | 5 |
| Botanical garden · pond path | 61 | 1.2 | 100 | 0 | 0 | 5 |
| Trail 17 | 60 | 1.6 | 100 | 0 | 0 | 4 |
| Bioenergy Plant · steps | 60 | 4.0 | 85 | 4 | 12 | over 20 |
| Teaching Lab · round drive | 58 | 0.6 | 100 | 0 | 0 | 2 |
| Residence Court · north gravel path | 53 | 5.1 | 0 | 52 | 48 | 18 |
| Botanical garden · east path | 53 | 1.1 | 91 | 9 | 0 | 7 |
| Library · court walk | 51 | 0.1 | 100 | 0 | 0 | 1 |
| David Douglas garden · ramp | 49 | 2.7 | 24 | 62 | 14 | 10 |
| UNBC Connector · into the tree farm | 49 | 2.1 | 71 | 14 | 14 | 15 |
| Bioenergy · east sidewalk | 48 | 2.3 | 67 | 10 | 24 | 15 |
| David Douglas garden · pond walk | 48 | 0.3 | 100 | 0 | 0 | 3 |
| Northern Medical · east approach | 47 | 0.9 | 100 | 0 | 0 | 3 |
| University Way · south crossing | 46 | 0.2 | 100 | 0 | 0 | 2 |
| Agora · courtyard walk | 45 | 5.3 | 89 | 0 | 11 | over 20 |
| Sport Centre · southwest sidewalk | 43 | 0.7 | 100 | 0 | 0 | 4 |
| East parking sidewalk | 42 | 1.6 | 100 | 0 | 0 | 5 |
| Lot A · north sidewalk | 42 | 1.1 | 100 | 0 | 0 | 4 |
| Agora · round outdoor stairs | 41 | 5.5 | 35 | 6 | 59 | over 20 |
| Agora · east plaza | 40 | 1.6 | 100 | 0 | 0 | 4 |
| Sport Centre · east door | 39 | 0.7 | 100 | 0 | 0 | 4 |
| East parking connector | 34 | 2.0 | 7 | 93 | 0 | 7 |
| Research Laboratory · north entrance | 34 | 0.4 | 100 | 0 | 0 | 4 |
| Multi Purpose Lounge · north entrance | 33 | 0.5 | 100 | 0 | 0 | 3 |
| Bus loop · south path | 33 | 1.4 | 69 | 31 | 0 | 6 |
| Research Laboratory · plaza ramp | 33 | 0.5 | 92 | 8 | 0 | 5 |
| Agora · plaza to south walk | 32 | 0.7 | 100 | 0 | 0 | 4 |
| Library · court stairs | 32 | 5.3 | 15 | 0 | 85 | over 20 |
| Northern Medical · south approach | 30 | 0.4 | 100 | 0 | 0 | 3 |
| Northern Medical · east corner | 30 | 2.0 | 25 | 25 | 50 | 12 |
| McCaffray Hall · west entrance | 30 | 0.8 | 100 | 0 | 0 | 3 |
| Sport Centre · south door | 30 | 0.5 | 100 | 0 | 0 | 4 |
| David Douglas garden · entrance walk | 30 | 0.5 | 100 | 0 | 0 | 4 |
| Sport Centre · parking approach | 28 | 0.7 | 100 | 0 | 0 | 4 |
| Trail 06 | 27 | 0.9 | 60 | 40 | 0 | 6 |
| Pond · south trail to University Way | 27 | 2.3 | 0 | 10 | 90 | 10 |
| Library · southeast entrance | 26 | 0.9 | 89 | 11 | 0 | 6 |
| Conference Centre · bus loop path | 26 | 1.1 | 60 | 40 | 0 | 7 |
| Sport Centre · south lot crossing | 26 | 0.2 | 100 | 0 | 0 | 2 |
| Teaching Lab · court walk | 25 | 0.3 | 100 | 0 | 0 | 3 |
| Neyoh Residence · south approach | 24 | 0.4 | 100 | 0 | 0 | 3 |
| Agora · south walk | 23 | 0.9 | 88 | 12 | 0 | 5 |
| Botanical garden · west entrance | 23 | 0.8 | 100 | 0 | 0 | 5 |
| Teaching Laboratory · steps by Building 10 | 23 | 5.2 | 38 | 0 | 62 | over 20 |
| Student Centre · upper west walk | 22 | 0.5 | 100 | 0 | 0 | 3 |
| Teaching and Learning · basement entrance | 22 | 1.2 | 38 | 62 | 0 | 8 |
| Agora · straight outdoor stairs | 22 | 5.1 | 0 | 0 | 100 | over 20 |
| Neyoh Residence · north walk | 21 | 1.0 | 29 | 71 | 0 | 7 |
| Agora · north vestibule | 20 | 4.5 | 14 | 71 | 14 | over 20 |
| Keyoh Residence · back door | 19 | 0.1 | 100 | 0 | 0 | 1 |
| Multi Purpose Lounge · south entrance | 18 | 0.4 | 100 | 0 | 0 | 4 |
| Geoffrey R. Weller Library · northwest door | 18 | 2.5 | 17 | 0 | 83 | over 20 |
| Research Laboratory · Rotunda ramp | 18 | 0.4 | 100 | 0 | 0 | 5 |
| pathway to distribution parking lot | 17 | 0.8 | 40 | 60 | 0 | 6 |
| David Douglas garden · alpine path | 17 | 0.6 | 60 | 40 | 0 | 7 |
| Sport Centre · southeast door | 17 | 0.6 | 100 | 0 | 0 | 4 |
| Teaching Lab · court to the plaza | 17 | 0.1 | 100 | 0 | 0 | 1 |
| Sport Centre · southeast exit | 16 | 0.3 | 100 | 0 | 0 | 2 |
| Keyoh Residence · east approach | 15 | 2.8 | 0 | 0 | 100 | over 20 |
| Lot A · north crossing | 15 | 0.5 | 100 | 0 | 0 | 4 |
| Campus Ring Road · residence crossing | 15 | 0.4 | 100 | 0 | 0 | 3 |
| Library · east entrance | 14 | 1.1 | 25 | 25 | 50 | 10 |
| Teaching and Learning · west stair tower | 14 | 0.1 | 100 | 0 | 0 | 1 |
| Lot A · east sidewalk | 13 | 1.0 | 0 | 33 | 67 | 10 |
| Lot A · middle crossing | 13 | 0.3 | 100 | 0 | 0 | 3 |
| Neyoh Residence · office door | 13 | 1.6 | 33 | 33 | 33 | 16 |
| to parking lot c | 12 | 0.3 | 100 | 0 | 0 | 1 |
| Library · north entrance | 12 | 1.5 | 0 | 0 | 100 | 17 |
| Ceremonial Road · north crossing | 12 | 0.1 | 100 | 0 | 0 | 1 |
| Neyoh Residence · east walk | 12 | 0.1 | 100 | 0 | 0 | 0 |
| Trail 19 | 11 | 1.6 | 0 | 0 | 100 | 19 |
| Maintenance · east stairs | 11 | 1.5 | 50 | 0 | 50 | 16 |
| Teaching Lab · east entrance | 11 | 0.0 | 100 | 0 | 0 | 1 |
| Teaching and Learning · south entrance | 11 | 0.1 | 100 | 0 | 0 | 0 |
| Facilities Management · front door | 11 | 0.0 | 100 | 0 | 0 | 0 |
| Childcare Centre · main approach | 10 | 1.0 | 0 | 0 | 100 | 11 |
| Lot A · middle path | 10 | 0.3 | 100 | 0 | 0 | 2 |
| Lot A · south path | 10 | 0.3 | 100 | 0 | 0 | 2 |
| Lot B · west path | 10 | 0.6 | 100 | 0 | 0 | 3 |
| Pond · bench | 10 | 0.2 | 100 | 0 | 0 | 2 |
| Conference Centre · north door | 10 | 0.2 | 100 | 0 | 0 | 2 |
| Childcare Centre · southeast sidewalk | 9 | 0.6 | 0 | 100 | 0 | 6 |
| Research Laboratory · Rotunda steps | 9 | 0.4 | 0 | 100 | 0 | 5 |
| Teaching and Learning · east stair tower | 8 | 0.0 | 100 | 0 | 0 | 0 |
| Lot B · north entrance | 8 | 0.2 | 100 | 0 | 0 | 2 |
| University Way · gravel pullout | 8 | 0.4 | 100 | 0 | 0 | 5 |
| Keyoh Residence · steps by the bins | 8 | 0.8 | 0 | 0 | 100 | 9 |
| Rotary Pavilion | 7 | 0.1 | 100 | 0 | 0 | 1 |
| Conference Centre · south door | 6 | 0.0 | 100 | 0 | 0 | 1 |
| Residence Parking Lot · way in on foot | 5 | 0.1 | 100 | 0 | 0 | 1 |
| Lab Parking · accessible stalls | 4 | 0.1 | 100 | 0 | 0 | 2 |
| Teaching Lab · west door | 3 | 0.1 | 100 | 0 | 0 | 2 |

</details>

The same numbers are in `out/campus/paths.json` after a build, and drawn on the
[web page](https://ahzs645.github.io/bimmer/).

## Under the campus

The ground used to be two blocks thick, over nothing: one block dug too many, and you fell out of
the world. The edge of the map was open too. `under.py` closes both.

**Earth.** Every column goes on down from its lowest block to bedrock: topsoil, then what the ice
left on this hill (coarse dirt, gravel, clay), rock with ore in it, deepslate. That is 20.6 million blocks,
eight times the campus itself. They are not in `blocks.csv`, which would grow from 125 MB to over a gigabyte.
They are in `out/campus/earth.gz` (1.1 MB), a byte a block, and only the export reads it. The save grew from
2.2 to 2.9 MB. Earth only goes *below* the lowest block of a column, so it can close no room.
Where the lawn beside a building lies lower than its walls, bare earth would show under them. There the wall
goes on down through it, to a block under the grass (`footings()`).

**The edge.** A rim one block outside the survey carries a fence, two blocks high, and three beside a road.
Bedrock stands behind it, so nobody digs out sideways either. In creative mode you can still fly over it.

**The heat main.** In life the [Bioenergy Plant](https://www2.unbc.ca/node/254) sends hot water to the buildings of
the campus loop. We found no published course for its pipes, and nothing that says one could walk along them.
**So the tunnel here is made up.** It runs from a boiler room under the plant to the three real basements,
with stairs down in rooms 05-012, 09-110 and 10-B512. Copper pipes hang from its ceiling.

**The dungeon** is made up as well. Its stair leaves the tunnel under building 08. Nine rooms:
a gate hall, a crossing, a crypt, the deep stacks, a cistern, an old mine, a hoard, a crystal cave and a mushroom grove.
The chests are filled by the original game when they are first opened, and the two spawners work there; the browser game does neither.

On the web page, search for "below" to get a `/tp` command to each room. Everything built down there is in
`blocks.csv` like the rest, so the audit and all walkers walk it too. If a change of the map puts something in the
way of the tunnel, the build stops and says where.

**What it costs to run.** Measured in the browser game with the old world and the new one in turn, on a computer without a
graphics card: 9 to 14 frames a second before, 8 to 18 after, 3 to 4 seconds until you stand on the lawn either way. The spread between
two runs of the same world is larger than the difference between the worlds. Blocks nobody can see are not drawn.

`make campus-keep` knows the earth: only what you dug out or built in it is kept. The one thing it cannot keep
is what lies below the lowest block of the map (`y` 0 in `blocks.csv`). That matters only in the low south-east, and it says so.

## The web page

<https://ahzs645.github.io/bimmer/> has a map of every floor with room search,
the slopes and paths, the downloads, and the world itself to walk in. GitHub
builds it from this repository on every push to `main` that touches the campus,
and publishes nothing if a stair or a room cannot be reached.

```sh
make campus && make campus-world && make campus-page   # -> out/page
```

Add `CLIENT=folder` with an unpacked
[minecraft-web-client](https://github.com/zardoy/minecraft-web-client) release
to have the playable world too. Rooms carry the `/tp` command that takes you
there in the downloaded world.

**In the original game.** Until this was looked at with Mojang's own 1.20.4 server, the download
did not open there: `level.dat` lacked the settings that say how the world is generated, which the
browser client does not ask for. They are in it now, as the format is documented, and
`renderers/mcweb/verify_save.js` stops the build if they are missing. Around the campus, behind the fence, there is
nothing but air. The biome is forest; it used to be the badlands, where grass is brown.
The new save has not been opened in the original game yet.

## What is proved

`audit.py` reads only `blocks.csv` and floods the world with no jumps, no drops
and **no lifts**. It starts on the lawn of the main campus, so the two detached
buildings count only if you can walk to them. Then `walker/` drives Minecraft's movement physics
(prismarine-physics) along each stair, up and down, and along one continuous
route from the lawn to each stair, to every eighth room and along each path.

That walker steers perfectly, which is how the narrow stairs of the first version
passed. So each wide stair is also climbed 24 more times by one who does not
(`stroll` in `walker/walk.mjs`): walk key held, aim up to 12 degrees out and
corrected twice a second, along either side or the middle, walking and running,
up and down. It may bump into a corner and step back, and then keeps a little nearer to
the middle. It may not jump.

| | Whole site |
|---|---|
| Stairs walked up and down | 109 of 109 |
| The same, both lanes, steering badly | 2544 of 2544 walks, on the 106 wide ones |
| Rooms the open air gets into with every door shut | none |
| Holes to fall into and not get out of | none |
| Ramps and sloping flights outdoors, walked from end to end | 33 of 33 |
| Main entrances of PGMaps that lead straight out of doors | 26 of 26 |
| Outside doors and rooms of the buildings nobody drew | 337 leaves, 321 rooms, all of them |
| Blocks of ground to be seen inside a building | none |
| Lift ladders climbed | 29 of 29 |
| Routes from the lawn, ramps and entrances, both ways | 1089 of 1089 |
| Paths joined to each other and walkable, 11 of them under the campus | 136 of 136 |
| Places along the edge where one could get past the fence | none of 3907 |
| Room stops of the source reached | 1020 of 1020 |
| Doors one can get to | 2585 of 2585 |
| Parts of rooms, of three blocks or more, that nobody can get to | none |
| Rooms entered, those without a number included | 1865 of 1871 |
| Doorways with a wall, earth or a drop on one side | none |
| Junctions of the walking network | 4803 of 4803 |
| Steps of that network that go as straight here as in the source | 3634 of 3634 |

Every stair PGMaps names (87 stops in the three buildings) has a built flight.
Another `SCALE` is built and walked by the same command, and stops if it fails.

**A second opinion.** `make campus-second` walks all of it again with `walker/second`, a small Rust
program on [ghast-physics](https://github.com/Crefax/Ghast). That is other code than
prismarine's, for the newest version of the game (26.4 instead of 1.20.4), and its authors compare
it with recordings of the real game. In it every door starts shut, and the visitor clicks the one
in the way. Result: all 109 stairs, 29 ladders and 1,089 routes, both ways, and all 2,544 careless walks.
With a block put across 12 stairs picked at random, it names those 12 and no other. It needs
`cargo` and is not part of `make campus`.

`selftest.py` runs it all on a made-up building with a wing at 30 degrees. It
also takes a step out of each stair and a block out of an outside wall and checks that
the audit notices. It walks a ramp, blocks one, and checks that other materials keep every shape. And it
builds in that world, moves a wall in its source, renumbers a room, and checks
where everything went.

### Doors

Once walls sit on whole blocks, a door can end up facing the side of another
wall. So when all else is built, every doorway is checked again. A door with a
wall or a drop on one side slides along its own wall to where both sides are
open. If there is no such place, the wall behind it is opened. If that leads
nowhere either, the doorway is walled up, since no one could use it. The build fails if one such door is left.

## The same campus in two games

```sh
python3 play.py minecraft           # in the browser, nothing to install
python3 play.py minecraft --save    # into the saves of Minecraft Java
python3 play.py rustcraft           # into the saves of Rustcraft, and starts the game
python3 play.py rustcraft --save    # only into its saves, if you have the game already
```

There is one campus, `blocks.csv` with the earth under it, and two writers: `make campus-world` for Minecraft and
`make campus-rustcraft` for Rustcraft. After a change of the map, run both. `play.py` takes the worlds you built, and says so
if one is older than the campus. If you built none, it takes those of the web page, which come out of one build as well.
A campus you played in is never overwritten: it stays beside the new one, as `unbc-campus until 2026-12-24`.

[Rustcraft](https://github.com/rustcraft-dev/rustcraft) is a game of its own, not a Minecraft client: it opens no
Minecraft worlds and joins no Minecraft servers. It runs on Windows, on Linux, and on Macs with Apple silicon. `play.py` fetches its newest
release from the makers' own server (about 200 MB, once), compares it with the checksum they publish, and unpacks it in
`out/games`. In the game: Singleplayer, then `unbc-campus`.

By hand: unzip `unbc-campus.zip` into the `saves` folder of the game (`~/.local/share/rustcraft` on Linux, `%APPDATA%\rustcraft` on Windows,
`~/Library/Application Support/rustcraft` on a Mac) and pick `unbc-campus`. To play it together:
`rustcraft-server --world unbc-campus`. The web page has the zip too.

* Rustcraft has other blocks. `rustcraft.py` names the nearest one in shape and colour for each of ours (99 are listed) and stops
  if a block has none. Stairs stay stairs, doors doors. Chests are empty and spawners are missing there.
  Its trapdoors are of wood, so lockers and the thin rims at the stairs are too, and there a hand can fold them away.
* A player there is 0.8 blocks wide, not 0.6, and does not get past a thin rim in a way one block wide. `tight()` leaves those
  out, 12 in all: there one can step off that edge. In a wider way, keep off the plate.
* **It does not run on our web page.** Rustcraft has a browser version, but that one only joins a running
  server. A page on GitHub Pages is files and nothing else. The Minecraft version does play in the browser, as before.
* `make campus-keep` reads Minecraft saves only. What you build in Rustcraft stays in that world.
* The game is young and its files change often. This was written for world format 11 (version 0.31.0, December 2026).

Checked with the game's own code: its loader reads all 23,147,081 blocks as meant, 141 million cells compared and none different;
its server opens the world; and its own movement code walks all 109 stairs and 1,089 routes, both ways, without a jump and
with the doors open. With 12 stairs blocked, it fails on those 12. The released game (0.31.0) was started with `play.py` on Linux and the campus opened from its menu and was looked at on screen.
Nobody has tried it on Windows or a Mac yet.

## Updating the map without losing your work

Three things are kept apart in [`campus/`](campus/), so that each can change
without the others:

| Folder | What it is | Who writes it |
|---|---|---|
| `campus/source/` | The PGMaps files the build reads, with the commit they came from, and what the LiDAR gave | `make campus-update` |
| `campus/main/layout/` | Where every wall and building went last time | the build |
| `campus/main/edits/` | **What people added.** | you, or `make campus-keep` |
| `campus/main/world/` | The finished campus in pieces: one file per building and storey, and tiles of ground and trees | the build |
| `campus/things/` | Small things to place again and again: desk, table, shelf, bench, plant | you |

### Build in the game, then keep it

1. `make campus && make campus-world`, and open `out/campus/world.zip`.
2. Build. Furniture, signs, repainted walls, holes, trees outside.
3. `make campus-keep SAVE=your_world.zip`

The save is compared with the build, and every difference becomes a *thing* in
`edits/in-game.json`. Doors left open and other changes the game makes by itself
are ignored. A `.schem` or `.litematic` of part of the campus works too, if a
few stairs are in it to tell where it belongs.

**Keep first, update second.** A world remembers which build it was exported
from, and `campus-keep` refuses one from another build. Otherwise every change
in the map would look like something you built.

### Or write it down

```json
{"things": [
  {"thing": "desk", "room": "07-212", "storey": "1", "corner": "nw", "at": [1, 0, 1], "turn": 90}
]}
```

Put that in any file in `edits/`. `campus/main/world/rooms.csv` lists the rooms.
`at` counts blocks east, up and south from that corner of the room. A new thing
for the library is one small file in `campus/things/`.

### What happens on an update

A thing is tied to its room and the nearest corner, not to coordinates. If a
wall moves, what stood by it moves along. Outdoors a thing is tied to
its place on the ground, and `"level": "ground"` keeps it on the slope if the
slope changes.
Then each block is merged: it goes in only if the map still has there what it had
when you placed it.

What does not fit is **reported and stays in the file**, never thrown away: a
wall now stands there, the room is gone, or the block would block a stair. After
that every stair is walked again, and the pieces are only written if that passes.

The layout's memory is what makes this work. Without it, one new room in PGMaps
nudged 378 of 1,206 rooms by a block. On the update of 22 December 2026:

| | Without memory | With it |
|---|---|---|
| Blocks that changed | 25,629 | 179 |
| Pieces that changed | nearly all | 10 of 65 |

The update of 29 December 2026, to PGMaps `301f8e200`, brought the outsides of the buildings, traced ground, outdoor steps
and small things (see [above](#the-ground-as-it-was-traced)), and a new format for the floors of 14 and 11. A ramp that the build finds no way down now fails
the check; before, it only left the list.

The update of 24 December 2026, to PGMaps `0939e2a6`, was a big one: PGMaps now takes its roofs from the LiDAR
survey and puts the windows at their measured heights. 90 of 157 pieces changed. It brought new walks east
of the loop road and south of the residences, and it took the skylights of 05 and 09 away, as PGMaps did.

Adding all of building 10 to a campus without it moved 5 of 6,292 older walls.
To have the campus laid out afresh, delete `campus/main/layout`. Things indoors
follow their rooms even then.

### Limits

* A room is known by its number and floor. If it is renumbered, its things are
  placed by position and reported.
* Only blocks are kept: not what is in a chest, written on a sign, or standing
  around as an entity (paintings, item frames, armour stands).
* A thing keeps its size. If its room becomes too small, it is reported.
* A new storey, or a new kind of drawing in PGMaps, needs work in `source.py`.
  A new floor height does not.

## What it costs

* **Rooms are smaller inside.** Walls are 150 mm in life and one block here. At
  1 block per metre a room keeps a median of 0.56 blocks of floor per square
  metre. Relative sizes hold (correlation 0.995). `SCALE=1.25` helps,
  but has not been built since the stairs were made wide.
* **Distances between buildings shift.** Rooms are not stretched. The hallway ground
  and the lawns between the pieces take all of it.
* **Curves stay curved, in steps,** where no rule makes a corner of them: the 04 rotunda,
  the round theatre of 06 and the Agora arc.
* **Stairs are shorter than life**, since they climb at 45 degrees. The rest of
  the well becomes landing.
* Six of the 1,871 rooms keep no floor of their own. All are slivers of the drawing,
  under one square metre. Small rooms that had lost theirs to a stair or a wall get a cell or
  two and a door back (`cupboards()`).
* The winter garden between 07 and 05 stands where the plan has nothing. That is the price
  of turning 05 square. Rooms keep their size: of all above 6 m², only two stairwells
  are over 30 % larger than drawn.
* The physics are prismarine's copy of the game's, not the game itself. Nobody
  has yet walked this world in Minecraft itself. In the browser game of the web
  page, all 109 stairs were climbed and come down again in first person, with the
  walk key and a hand that wavers, and nobody got stuck. 30 doors
  picked at random were opened by hand and walked through, four of them at the
  second try. In the game,
  placing or breaking a block beside a stair can bend it into a corner.
* Walls outside are one block thick, so three in five of their faces show the outside material indoors.
* What PGMaps draws and this does not build: the lettering of signs, thin frames and pergolas, most free-standing
  columns, and the glass of 111 of 310 windows inside, where our wall stands elsewhere.
* The insides of the eight buildings nobody drew are made up. Their outsides and most of their doors are measured.
* Of 2,544 careless walks, four
  of the first walker's and five of the second's went over an edge, onto the stair or floor below, and still arrived.
* The sports hall has no windows: the source draws none. Both detached buildings stand
  about 15 degrees off their true angle, so that their walls are straight.
* Outdoor distances are stretched like the rest of the plan, and near a building
  the ground is not at its true height (see above).
* Lift ladders are for climbing. Routes that step on and off them mid-way are
  not covered by the no-jump guarantee.

`out/` is not committed. `campus/` is.

## Sources

* Floor plans, paths, place names: [PGMaps](https://github.com/ahzs645/PGMaps),
  MIT. Its `visitor.zip` comes from OpenIndoorMaps, Apache 2.0.
* Ground, trees, undrawn buildings: contains information licensed under the
  [Open Government Licence – British Columbia](https://www2.gov.bc.ca/gov/content/data/policy-standards/open-data/open-government-licence-bc)
  (LidarBC, tile 093G086 4.4.4, 13 July 2024).
* Roads: © [OpenStreetMap contributors](https://www.openstreetmap.org/copyright),
  ODbL 1.0.
