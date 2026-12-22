# The campus, in pieces

`main/` is the main campus, `14/` the Sport Centre, `11/` the Forestry
Laboratory. In each:

- `world/07/2.csv` is building 07, floor 2. `world/ground/` is the open ground.
- `world/rooms.csv` lists every room and where it is.
- `edits/` is what people added. **Change this one.** The rest is generated.
- `layout/` remembers where each wall went, so an update leaves the others alone.

`things/` holds small things to place in rooms. `source/` is the part of
[PGMaps](https://github.com/ahzs645/PGMaps) (MIT) the campus is built from. Its
`visitor.zip` comes from OpenIndoorMaps (Apache 2.0, see NOTICE.txt inside).

How to use all this: [CAMPUS.md](../CAMPUS.md#updating-the-map-without-losing-your-work).
