# The campus, in pieces

`main/` is the whole site: the main campus, the Sport Centre (14), the Forestry
Laboratory (11), and the ground between them.

- `world/07/2.csv` is building 07, floor 2. `world/ground/`
  is the open ground in tiles, `world/trees/` one line per tree, and
  `world/undrawn/` the buildings nobody has plans for (their insides are made up).
- `world/rooms.csv` lists every room and where it is.
- `edits/` is what people added. **Change this one.** The rest is generated.
- `layout/` remembers where each wall went, so an update leaves the others alone.

`page/` is the web page. `things/` holds small things to place in rooms. `source/` is the part of
[PGMaps](https://github.com/ahzs645/PGMaps) (MIT) the campus is built from. Its
`visitor.zip` comes from OpenIndoorMaps (Apache 2.0, see NOTICE.txt inside).
`source/lidar.npz` is made from LidarBC (Open Government Licence – British
Columbia), and `unbc-roads.geojson` is © OpenStreetMap contributors (ODbL).

How to use all this: [CAMPUS.md](../CAMPUS.md#updating-the-map-without-losing-your-work).
