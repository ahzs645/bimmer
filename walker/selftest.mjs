// In-memory worlds with known answers, plus the measured walkability facts.
import { World, readBlocks, blockFromString } from './world.mjs'
import { walkPath } from './walk.mjs'

const D = { east: [1, 0], west: [-1, 0], south: [0, 1], north: [0, -1] }
const STONE = 'minecraft:stone_bricks'
const stair = (facing, half = 'bottom') => `minecraft:stone_brick_stairs[facing=${facing},half=${half},shape=straight]`

/** Fluent little world: `cells` holds the feet path. */
class Scene {
  constructor (opts) { this.opts = opts; this.w = new World(opts); this.path = []; this.cells = [] }
  put (x, y, z, b = STONE) { this.w.set(x, y, z, b); this.cells.push([x, y, z, b]); return this }
  box (x0, y0, z0, x1, y1, z1, b = STONE) {
    for (let y = y0; y <= y1; y++) for (let z = z0; z <= z1; z++) for (let x = x0; x <= x1; x++) this.put(x, y, z, b)
    return this
  }
  /** Path cell with a block under the feet. */
  on (x, y, z, b = STONE) { this.put(x, y - 1, z, b); this.path.push([x, y, z]); return this }
  go (...cells) { this.path.push(...cells); return this }
  /** Fill everything in the box that is neither path headroom nor already built: a tight well. */
  enclose (x0, y0, z0, x1, y1, z1, air = 3) {
    const open = new Set()
    for (const [x, y, z] of this.path) for (let d = 0; d < air; d++) open.add(`${x},${y + d},${z}`)
    for (let y = y0; y <= y1; y++) for (let z = z0; z <= z1; z++) for (let x = x0; x <= x1; x++) {
      if (!open.has(`${x},${y},${z}`) && this.w.idAt(x, y, z) === 0) this.put(x, y, z)
    }
    return this
  }
  /** The same scene turned by k quarter turns: the answers must not change. */
  rotated (k) {
    if (!k) return this
    const s = new Scene(this.opts); const next = { east: 'south', south: 'west', west: 'north', north: 'east' }
    for (const [x, y, z, b] of this.cells) s.put(-z, y, x, b.replace(/\b(east|south|west|north)\b/g, d => next[d]))
    s.path = this.path.map(([x, y, z]) => [-z, y, x])
    return s.rotated(k - 1)
  }

  walk (opts) { return walkPath(this.w, this.path, opts) }
}

/** Straight flight going east: two floor cells, n treads, two landing cells. */
function flight (n, { tread = () => stair('east'), skip = -1, opts } = {}) {
  const s = new Scene(opts)
  s.on(-1, 0, 0).on(0, 0, 0)
  for (let i = 1; i <= n; i++) i === skip ? s.go([i, i, 0]) : s.on(i, i, 0, tread(i))
  return s.on(n + 1, n, 0).on(n + 2, n, 0)
}
/** Flight whose ceiling leaves `air` clear blocks above every tread (and the foot/landing cells). */
function ceiling (air, { foot = air, top = air, block = STONE } = {}) {
  const s = flight(5)
  for (const x of [-1, 0]) s.put(x, foot, 0)
  for (let i = 1; i <= 5; i++) s.put(i, i + air, 0, block)
  for (const x of [6, 7]) s.put(x, 5 + top, 0)
  return s
}
/** Flight of 3 east, then `turn` steps built by the callback. */
const head = () => new Scene().on(-1, 0, 0).on(0, 0, 0).on(1, 1, 0, stair('east')).on(2, 2, 0, stair('east'))

const RING = [[1, -1], [1, 0], [1, 1], [0, 1], [-1, 1], [-1, 0], [-1, -1], [0, -1]]
const dirOf = (a, b) => Object.keys(D).find(k => D[k][0] === b[0] - a[0] && D[k][1] === b[1] - a[1])
/** Ring of radius 1 round a pole. mode: how the corner cells are built. */
function spiral (mode, n, walled = true) {
  const s = new Scene()
  s.on(0, 0, -1).on(1, 0, -1)
  let y = 0
  for (let i = 1; i <= n; i++) {
    const [x, z] = RING[i % 8]
    const enter = dirOf(RING[(i + 7) % 8], RING[i % 8]); const leave = dirOf(RING[i % 8], RING[(i + 1) % 8])
    const corner = x && z
    if (corner && mode === 'landing') s.on(x, y, z)
    else { y++; s.on(x, y, z, stair(corner && mode === 'exit' ? leave : enter)) }
  }
  const next = RING[(n + 1) % 8]
  s.on(next[0], y, next[1])
  s.box(0, -1, 0, 0, y + 3, 0)
  if (walled) s.enclose(-2, -1, -2, 2, y + 3, 2, 3)
  return s
}
/** Four treads per turn, moving diagonally between the N/E/S/W cells of the ring. */
function diagonalSpiral (n) {
  const s = new Scene(); const P = [[0, -1], [1, 0], [0, 1], [-1, 0]]; const F = ['east', 'south', 'west', 'north']
  s.on(-1, 0, -1).on(0, 0, -1)
  for (let i = 1; i <= n; i++) s.on(P[i % 4][0], i, P[i % 4][1], stair(F[i % 4]))
  return s.box(0, -1, 0, 0, n + 3, 0)
}
/** Diagonal step onto a tread; `blocked` = how many of the two orthogonal cells are walls. */
function diagonal (blocked, rise = 1, facing = 'east') {
  const s = new Scene().on(-1, 0, 0).on(0, 0, 0)
  if (rise) s.on(1, 1, 1, stair(facing)).on(2, 1, 1).on(3, 1, 1)
  else s.on(1, 0, 1).on(2, 0, 1)
  s.put(1, -1, 0).put(0, -1, 1)
  if (blocked >= 1) s.box(1, 0, 0, 1, 3, 0)
  if (blocked >= 2) s.box(0, 0, 1, 0, 3, 1)
  return s
}
function ladder ({ hatch, gap, opts, exit = 'west', doors } = {}) {
  // Shaft at (0,*,0); the ladder hangs on the east wall, floor at y=5.
  const s = new Scene(opts || { doors })
  s.box(-2, -1, -1, 1, -1, 1).box(1, 0, -1, 1, 4, 1).box(-2, 4, -1, 1, 4, 1)
  for (let y = 0; y <= 4; y++) s.put(0, y, 0, y === gap ? 'minecraft:air' : 'minecraft:ladder[facing=west]')
  if (hatch) s.put(0, 5, 0, hatch)
  s.go([-1, 0, 0]); for (let y = 0; y <= 5; y++) s.go([0, y, 0])
  return exit === 'west' ? s.go([-1, 5, 0], [-2, 5, 0]) : s.go([1, 5, 0])
}

const pass = { up: true, down: true }
const CASES = [
  ['straight flight of 4 stairs', () => flight(4), pass],
  ['same flight in full cubes', () => flight(4, { tread: () => STONE }), { up: 'stuck', down: true, jump: true }],
  ['same flight in full cubes, --allow-jump', () => flight(4, { tread: () => STONE }), pass, { allowJump: true }],
  ['rise of 2 cubes (jump cannot help)', () => new Scene().on(-1, 0, 0).on(0, 0, 0).on(1, 2, 0).put(1, 0, 0).on(2, 2, 0), { up: 'stuck', down: true, jump: false }],
  ['switchback with landing', () => {
    const s = head().on(3, 2, 0).on(3, 2, 1).on(3, 2, 2)
    s.on(2, 3, 2, stair('west')).on(1, 4, 2, stair('west')).on(0, 4, 2).on(-1, 4, 2)
    return s.enclose(-2, 0, -1, 4, 7, 3)
  }, pass],
  ['one stair block the wrong way round', () => flight(4, { tread: i => stair(i === 3 ? 'west' : 'east') }), { up: 'stuck', down: true, jump: true }],
  ['whole flight the wrong way round', () => flight(4, { tread: () => stair('west') }), { up: 'stuck', down: true, jump: true }],
  ['slab staircase, half steps', () => new Scene().on(-1, 0, 0).on(0, 0, 0)
    .put(1, 0, 0, 'stone_slab[type=bottom]').go([1, 0, 0]).put(2, 0, 0, 'stone_slab[type=double]').go([2, 1, 0])
    .put(3, 1, 0, 'stone_slab[type=bottom]').go([3, 1, 0]).put(4, 1, 0, 'stone_slab[type=top]').go([4, 2, 0]).on(5, 2, 0), pass],
  ['missing tread over a drop', () => flight(5, { skip: 3 }).box(3, -1, 0, 3, -1, 0), { up: 'fell', down: null }],
  ['missing tread, 1 deep', () => flight(4, { skip: 3 }).put(3, 1, 0), { up: 'stuck', down: true, jump: false }],
  ['1-wide hole in the landing', () => { const s = flight(3); s.cells = s.cells.filter(c => c[0] !== 4); s.w.set(4, 2, 0, 'air'); return s.on(6, 3, 0) }, { up: 'fell', down: 'fell', jump: true }],
  ['path given as the stair blocks\' own cells', () => { const s = flight(4); s.path = s.path.map(([x, y, z]) => x >= 1 && x <= 4 ? [x, y - 1, z] : [x, y, z]); return s }, pass],
  ['1-wide enclosed stairwell', () => flight(6).enclose(-2, -1, -1, 9, 10, 1), pass],
  ['ceiling too low over the flight', () => ceiling(2), { up: 'head bump', down: 'head bump', jump: false }],
  ['ceiling high enough', () => ceiling(3), pass],
  ['landing with 1 air', () => ceiling(3, { foot: 3, top: 1 }), { up: 'head bump', down: 'spawn suffocates' }],
  ['bottom cell walled in', () => flight(3).put(-1, 1, 0), { up: 'spawn suffocates', down: 'head bump' }],
  ['wall across the landing', () => flight(3).put(4, 3, 0).put(4, 4, 0), { up: 'stuck', down: null, jump: false }],
  ['ladder column, open floor hole', () => ladder(), pass],
  ['ladder, exit behind the ladder', () => ladder({ exit: 'east' }), pass],
  ['ladder under a closed oak hatch', () => ladder({ hatch: 'oak_trapdoor[facing=west,half=bottom,open=false]' }), pass],
  ['ladder under a closed iron hatch', () => ladder({ hatch: 'iron_trapdoor[facing=west,half=bottom,open=false]' }), { up: 'head bump', down: null }],
  ['ladder with a missing rung', () => ladder({ gap: 2 }), { up: 'stuck', down: true }],
  ['ladder shaft capped by a full block', () => ladder({ hatch: STONE }), { up: 'head bump', down: null }],
  ['closed door on the landing (default: passes)', () => flight(3).put(4, 3, 0, 'oak_door[facing=east,half=lower,open=false]').put(4, 4, 0, 'oak_door[facing=east,half=upper,open=false]'), pass],
  ['closed door with --doors closed', () => flight(3, { opts: { doors: 'closed' } }).put(4, 3, 0, 'oak_door[facing=east,half=lower,open=false]').put(4, 4, 0, 'oak_door[facing=east,half=upper,open=false]'), { up: 'stuck', down: null }],
  ['carpeted landing', () => flight(3).put(4, 3, 0, 'white_carpet').put(5, 3, 0, 'white_carpet'), pass],
  ['fence across the path', () => flight(3).put(4, 3, 0, 'oak_fence[north=true,south=true,east=false,west=false]'), { up: 'stuck', down: null, jump: false }],
  ['path with a plan gap', () => { const s = flight(3); s.path.splice(2, 1); return s }, { up: 'bad path', down: 'bad path' }]
]

// Measured, then pinned: a change in the physics package shows up as a failure.
const FACTS = [
  ['headroom: 3 air above treads + foot cell, 2 above top landing', () => ceiling(3, { top: 2 }), pass],
  ['headroom: only 2 air above the last tread', () => { const s = ceiling(3, { top: 2 }); return s.put(5, 7, 0) }, pass],
  ['headroom: only 2 air above the foot cell', () => ceiling(3, { foot: 2 }), { up: 'head bump', down: 'head bump' }],
  ['headroom: 2 air above treads, 3 at both ends', () => ceiling(2, { foot: 3, top: 3 }), { up: 'head bump', down: 'head bump' }],
  ['headroom: 2.5 (soffit of upside-down stairs, facing opposite)', () => ceiling(2, { foot: 3, block: stair('west', 'top') }), { up: 'head bump', down: 'head bump' }],
  ['headroom: 2.5 (soffit of upside-down stairs, same facing)', () => ceiling(2, { foot: 3, block: stair('east', 'top') }), { up: 'head bump', down: 'head bump' }],
  ['headroom: 2.5 (soffit of top slabs)', () => ceiling(2, { foot: 3, block: 'stone_slab[type=top]' }), { up: 'head bump', down: 'head bump' }],
  ['90° turn on treads, next stair faces new direction', () => head().on(2, 3, 1, stair('south')).on(2, 4, 2, stair('south')).on(2, 4, 3), pass],
  ['  same, in a 1-wide walled well', () => head().on(2, 3, 1, stair('south')).on(2, 4, 2, stair('south')).on(2, 4, 3).enclose(-2, -1, -1, 3, 8, 4), pass],
  ['90° turn, next stair still faces old direction', () => head().on(2, 3, 1, stair('east')).on(2, 3, 2).enclose(-2, -1, -1, 3, 8, 4), { up: 'stuck', down: true, jump: true }],
  ['90° turn, corner tread already faces exit direction', () => new Scene().on(-1, 0, 0).on(0, 0, 0).on(1, 1, 0, stair('south')).on(1, 2, 1, stair('south')).on(1, 2, 2).enclose(-2, -1, -1, 2, 6, 3), { up: 'stuck', down: true, jump: true }],
  ['two 90° turns on consecutive treads (U in 1-wide well)', () => head().on(2, 3, 1, stair('south')).on(1, 4, 1, stair('west')).on(0, 5, 1, stair('west')).on(-1, 5, 1).enclose(-2, -1, -1, 3, 9, 2), pass],
  ['180° U-turn onto the adjacent stair, no landing', () => head().on(2, 3, 1, stair('west')).on(1, 4, 1, stair('west')).on(0, 4, 1).enclose(-2, -1, -1, 3, 8, 2), { up: 'stuck', down: true, jump: true }],
  ['sideways into a stair from its bottom level, walled', () => new Scene().on(0, 0, -2).on(0, 0, -1).on(0, 1, 0, stair('east')).on(1, 1, 0).enclose(-1, -1, -3, 2, 5, 1), { up: 'stuck', down: true, jump: true }],
  ['sideways into a stair from its bottom level, open', () => new Scene().box(-3, -1, -3, 3, -1, 3).go([0, 0, -2], [0, 0, -1]).on(0, 1, 0, stair('east')).on(1, 1, 0), { up: 'stuck', down: true, jump: true }],
  ['sideways into a stair from its top level', () => new Scene().on(0, 1, -2).on(0, 1, -1).on(0, 1, 0, stair('east')).on(1, 1, 0).enclose(-1, -1, -3, 2, 5, 1), pass],
  ['sideways into a stair from half height (slab)', () => new Scene().on(0, 0, -2, STONE).put(0, 0, -1, 'stone_slab[type=bottom]').go([0, 0, -1]).on(0, 1, 0, stair('east')).on(1, 1, 0).enclose(-1, -1, -3, 2, 5, 1), pass],
  ['diagonal on the flat, both corner cells open', () => diagonal(0, 0), pass],
  ['diagonal on the flat, one corner walled', () => diagonal(1, 0), pass],
  ['diagonal on the flat, both corners walled', () => diagonal(2, 0), { up: 'stuck', down: 'stuck', jump: false }],
  ['diagonal up onto a stair, both corners open', () => diagonal(0), pass],
  ['diagonal up onto a stair facing back at you', () => diagonal(0, 1, 'west'), { up: 'stuck', down: true, jump: true }],
  ['diagonal up onto a stair, one corner walled', () => diagonal(1), pass],
  ['diagonal up onto a stair, both corners walled', () => diagonal(2), { up: 'stuck', down: 'stuck', jump: false }],
  ['spiral r=1, 8 treads/turn, stairs face travel (enter) dir, walled', () => spiral('enter', 16), pass],
  ['spiral r=1, 8 treads/turn, corners face exit dir, walled', () => spiral('exit', 16), { up: 'stuck', down: true, jump: true }],
  ['spiral r=1, 4 stairs + 4 corner landings/turn, walled', () => spiral('landing', 16), pass],
  ['spiral r=1, 4 treads/turn, diagonal moves, corners open', () => diagonalSpiral(8), pass]
]

function shapeChecks () {
  const S = str => JSON.stringify(blockFromString(str).shapes)
  const J = JSON.stringify
  const lower = [0, 0, 0, 1, 0.5, 1]
  /** Point-sample the shape at the centre of each upper quadrant: NW NE SW SE. */
  const quads = str => [[0.25, 0.25], [0.75, 0.25], [0.25, 0.75], [0.75, 0.75]].map(([x, z]) =>
    blockFromString(str).shapes.some(s => s[0] < x && s[3] > x && s[2] < z && s[5] > z && s[1] < 0.75 && s[4] > 0.75) ? 1 : 0).join('')
  const st = (f, sh) => `stone_brick_stairs[facing=${f},half=bottom,shape=${sh}]`
  return [
    ['stairs straight east', S(st('east', 'straight')), J([lower, [0.5, 0.5, 0, 1, 1, 1]])],
    ['stairs north upper quadrants', quads(st('north', 'straight')), '1100'],
    ['stairs west upper quadrants', quads(st('west', 'straight')), '1010'],
    ['stairs outer_left north', quads(st('north', 'outer_left')), '1000'],
    ['stairs outer_right north', quads(st('north', 'outer_right')), '0100'],
    ['stairs inner_left north', quads(st('north', 'inner_left')), '1110'],
    ['stairs inner_right north', quads(st('north', 'inner_right')), '1101'],
    ['stairs outer_left east', quads(st('east', 'outer_left')), '0100'],
    ['slab bottom', S('stone_slab[type=bottom]'), J([lower])],
    ['slab top', S('stone_slab[type=top]'), J([[0, 0.5, 0, 1, 1, 1]])],
    ['slab double', S('stone_slab[type=double]'), J([[0, 0, 0, 1, 1, 1]])],
    ['door closed facing east', S('oak_door[facing=east,open=false,hinge=left]'), J([[0, 0, 0, 0.1875, 1, 1]])],
    ['door open facing east', S('oak_door[facing=east,open=true,hinge=left]'), J([[0, 0, 0, 1, 1, 0.1875]])],
    ['fence post (no connections given)', S('oak_fence'), J([[0.375, 0, 0.375, 0.625, 1.5, 0.625]])],
    ['fence east-west', S('oak_fence[east=true,west=true]'), J([[0, 0, 0.375, 1, 1.5, 0.625]])],
    ['ladder facing north', S('ladder[facing=north]'), J([[0, 0, 0.8125, 1, 1, 1]])],
    ['carpet', S('white_carpet'), J([[0, 0, 0, 1, 0.0625, 1]])],
    ['glass pane east-west', S('glass_pane[east=true,west=true]'), J([[0, 0, 0.4375, 1, 1, 0.5625]])],
    ['glass pane post', S('glass_pane'), J([[0.4375, 0, 0.4375, 0.5625, 1, 0.5625]])],
    ['omitted waterlogged is false', String(blockFromString(st('east', 'straight')).isWaterlogged), 'false'],
    ['omitted half is bottom', blockFromString('oak_stairs[facing=east]').getProperties().half, 'bottom']
  ]
}

async function csvChecks () {
  const text = 'x,y,z,block\n-17,-3,5,minecraft:stone\r\n1,2,3,"minecraft:oak_stairs[facing=west,half=top,shape=straight]"\n1,2,4,minecraft:oak_stairs[facing=west,half=top,shape=straight]\n5000,300,-5000,minecraft:oak_planks'
  const chunks = async function * () { const b = Buffer.from(text); for (let i = 0; i < b.length; i += 7) yield b.subarray(i, i + 7) }
  const w = new World(); const n = await readBlocks(chunks(), w)
  const rejected = async csv => { try { await readBlocks([csv], new World()); return 'accepted' } catch { return 'rejected' } }
  return [
    ['csv rows', n, 4],
    ['csv negative cell', w.at(-17, -3, 5).name, 'stone'],
    ['csv quoted state', w.at(1, 2, 3).label, 'oak_stairs[facing=west,half=top,shape=straight]'],
    ['csv bare state', w.idAt(1, 2, 4), w.idAt(1, 2, 3)],
    ['csv last line, far cell', w.at(5000, 300, -5000).name, 'oak_planks'],
    ['csv neighbour is air', w.at(-17, -2, 5).name, 'air'],
    ['csv unknown block', await rejected('x,y,z,block\n0,0,0,minecraft:nonsense\n'), 'rejected'],
    ['csv bad state value', await rejected('x,y,z,block\n0,0,0,minecraft:oak_stairs[facing=up]\n'), 'rejected'],
    ['csv bad header', await rejected('a,b\n0,0,0,minecraft:stone\n'), 'rejected']
  ]
}

const show = r => r.ok ? 'pass' : r.reason + (r.passes_with_jump ? ' (passes with jump)' : '')
const matches = (r, want) => want === null || (want === true ? r.ok : !r.ok && r.reason === want)

export async function selfTest ({ verbose = false } = {}) {
  let bad = 0
  const report = (ok, name, text) => { if (!ok) bad++; console.log(`${ok ? 'ok  ' : 'FAIL'} ${name.padEnd(66)} ${text}`) }

  console.log('# shapes and input')
  for (const [name, got, want] of [...shapeChecks(), ...await csvChecks()]) report(got === want, name, got === want ? '' : `got ${got}, want ${want}`)

  for (const [title, list] of [['cases', CASES], ['measured facts (up / down)', FACTS]]) {
    console.log(`\n# ${title}`)
    for (const [name, build, want, opts] of list) {
      const good = r => matches(r.up, want.up) && matches(r.down, want.down) && (want.jump === undefined || r.up.passes_with_jump === want.jump)
      let r = build().walk(opts); let ok = good(r); let turned = ''
      // prismarine resolves x before z; a verdict must not hinge on the compass.
      for (let k = 1; ok && k < 4; k++) {
        r = build().rotated(k).walk(opts); ok = good(r)
        if (!ok) turned = `[rotated ${90 * k}°] `
      }
      report(ok, name, turned + `${show(r.up)} / ${show(r.down)}`)
      if (verbose || !ok) for (const k of ['up', 'down']) if (!r[k].ok) console.log(`       ${k}: ${r[k].detail} | at ${r[k].at} | ${(r[k].blocks || []).join('; ')}`)
    }
  }
  console.log(bad ? `\n${bad} self-test check(s) FAILED` : '\nself-test passed')
  return bad === 0
}
