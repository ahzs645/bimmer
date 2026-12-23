// Tick-by-tick survival player on top of prismarine-physics.
import { createRequire } from 'node:module'
import { registry } from './world.mjs'
const require = createRequire(import.meta.url)
const { Physics } = require('prismarine-physics')
const { Vec3 } = require('vec3')

const HALF = 0.3; const HEIGHT = 1.8; const STEP = 0.6; const JUMP = 1.25
const EPS = 1e-4
const STUCK_TICKS = 40
const r2 = n => Math.round(n * 100) / 100

const physics = Physics(registry, null)
if (physics.stepHeight !== STEP || physics.playerHeight !== HEIGHT || physics.playerHalfWidth !== HALF) {
  throw new Error('prismarine-physics player constants changed')
}

const newPlayer = (x, y, z) => ({
  pos: new Vec3(x, y, z),
  vel: new Vec3(0, 0, 0),
  onGround: false,
  isInWater: false,
  isInLava: false,
  isInWeb: false,
  isCollidedHorizontally: false,
  isCollidedVertically: false,
  elytraFlying: false,
  elytraEquipped: false,
  fireworkRocketDuration: 0,
  jumpTicks: 0,
  jumpQueued: false,
  jumpBoost: 0,
  speed: 0,
  slowness: 0,
  dolphinsGrace: 0,
  slowFalling: 0,
  levitation: 0,
  depthStrider: 0,
  yaw: 0,
  pitch: 0,
  control: { forward: false, back: false, left: false, right: false, jump: false, sprint: false, sneak: false }
})
const clone = p => ({ ...p, pos: p.pos.clone(), vel: p.vel.clone(), control: { ...p.control } })

/** Collision boxes overlapping the player box at (x,y,z), swept by (dx,dz) and shrunk by EPS. */
function hits (world, x, y, z, dx = 0, dz = 0) {
  const lo = [x - HALF + Math.min(dx, 0) + EPS, y + EPS, z - HALF + Math.min(dz, 0) + EPS]
  const hi = [x + HALF + Math.max(dx, 0) - EPS, y + HEIGHT - EPS, z + HALF + Math.max(dz, 0) - EPS]
  const out = []
  for (let by = Math.floor(lo[1]) - 1; by <= Math.floor(hi[1]); by++) {
    for (let bz = Math.floor(lo[2]); bz <= Math.floor(hi[2]); bz++) {
      for (let bx = Math.floor(lo[0]); bx <= Math.floor(hi[0]); bx++) {
        const b = world.at(bx, by, bz)
        for (const s of b.shapes) {
          if (bx + s[0] < hi[0] && bx + s[3] > lo[0] && by + s[1] < hi[1] && by + s[4] > lo[1] && bz + s[2] < hi[2] && bz + s[5] > lo[2]) {
            out.push({ name: `${b.label} @ ${bx},${by},${bz}`, min: by + s[1], max: by + s[4] })
          }
        }
      }
    }
  }
  return out
}
const names = list => [...new Set(list.map(h => h.name))]

/** Height of the surface a player standing in the centre of a feet cell rests on. */
function surface (world, [x, y, z]) {
  let top = -Infinity
  for (const by of [y - 1, y]) {
    for (const s of world.at(x, by, z).shapes) {
      if (s[0] < 0.5 + HALF && s[3] > 0.5 - HALF && s[2] < 0.5 + HALF && s[5] > 0.5 - HALF) top = Math.max(top, by + s[4])
    }
  }
  return top === -Infinity ? y : top
}

/** Unit direction from a climbable's cell towards its supporting wall, else null. */
function climbDir (world, x, y, z) {
  const b = world.at(x, y, z); const p = b.getProperties()
  const dirs = { north: [0, -1], south: [0, 1], west: [-1, 0], east: [1, 0] }
  if (b.name === 'ladder' || (b.name.endsWith('_trapdoor') && p.open && world.at(x, y - 1, z).name === 'ladder')) {
    const [dx, dz] = dirs[p.facing]
    return [-dx, -dz]
  }
  if (b.name === 'vine') for (const d in dirs) if (p[d]) return dirs[d]
  return null
}

/** What stands in the column of a cell, feet-1 .. feet+2, for the failure report. */
const column = (world, [x, y, z]) => [-1, 0, 1, 2].map(d => `${x},${y + d},${z}=${world.at(x, y + d, z).label}`)

/** Explain why pushing from `p` towards (tx,tz) goes nowhere. */
function diagnose (world, p, tx, tz) {
  const { x, y, z } = p.pos
  const d = Math.hypot(tx - x, tz - z) || 1
  const reach = Math.min(0.15, d)
  const dx = (tx - x) / d * reach; const dz = (tz - z) / d * reach
  const front = hits(world, x, y, z, dx, dz)
  if (!front.length) return null
  // A blocker starting above step height leaves the legs free: it is the head/torso that hits.
  const low = front.filter(h => h.min < y + STEP)
  if (!low.length) {
    return { reason: 'head bump', detail: `overhang ${r2(Math.min(...front.map(h => h.min)) - y)} above the feet, player needs ${HEIGHT}`, blocks: names(front) }
  }
  const rise = Math.max(...low.map(h => h.max)) - y
  if (rise <= STEP + EPS) {
    const above = hits(world, x, y + rise, z, dx, dz)
    if (above.length) {
      const room = Math.min(...above.map(h => h.min)) - y
      return { reason: 'head bump', detail: `stepping up ${r2(rise)} needs ${r2(rise + HEIGHT)} of clearance here, only ${r2(room)} available`, blocks: names(above) }
    }
    return { reason: 'stuck', detail: `cannot take a ${r2(rise)} step (not grounded?)`, blocks: names(front) }
  }
  const over = rise <= JUMP ? hits(world, x, y + rise, z, dx, dz) : []
  if (rise > JUMP || over.length) return { reason: 'stuck', detail: `blocked: ${r2(rise)} high${over.length ? ' with no room above it' : ''}`, blocks: names([...low, ...over]) }
  return { reason: 'stuck', detail: `rise of ${r2(rise)} exceeds the ${STEP} step height (would need a jump)`, blocks: names(low) }
}

/**
 * Walk one direction. tol: horizontal waypoint tolerance. jump: null, or
 * 'collide' (jump when pushing against something) / 'gap' (also at edges).
 */
function run (world, start, path, { tol, jump, precise }) {
  const p = clone(start)
  const fail = (i, reason, detail, blocks) => {
    const cur = path[i]; const prev = path[Math.max(0, i - 1)]
    const pos = [r2(p.pos.x), r2(p.pos.y), r2(p.pos.z)]
    return {
      ok: false,
      reason,
      detail,
      at: pos,
      cell: pos.map(Math.floor),
      waypoint: i,
      target: cur,
      blocks: blocks || [],
      columns: { from: column(world, prev), to: column(world, cur) },
      ticks
    }
  }
  let ticks = 0
  let peak = p.pos.y // height the current fall started from
  const limit = 200 + 60 * path.length

  for (let i = 1; i < path.length; i++) {
    const cell = path[i]; const prev = path[i - 1]; const last = i === path.length - 1
    const tx = cell[0] + 0.5; const tz = cell[2] + 0.5
    const surf = surface(world, cell)
    const lo = Math.min(cell[1], surf); const hi = Math.max(cell[1], surf)
    const floorY = Math.min(prev[1], surface(world, prev), lo)
    const sameColumn = prev[0] === cell[0] && prev[2] === cell[2]
    const climb = sameColumn && prev[1] !== cell[1] &&
      (climbDir(world, ...cell) || climbDir(world, ...prev) || climbDir(world, cell[0], cell[1] - 1, cell[2]))
    const up = cell[1] > prev[1]
    let best = Infinity; let since = 0

    for (;;) {
      const { x, y, z } = p.pos
      const hd = Math.hypot(tx - x, tz - z)
      const onLadder = !!climbDir(world, Math.floor(x), Math.floor(y), Math.floor(z))
      const vertical = y < lo ? lo - y : y > hi ? y - hi : 0
      let done
      if (climb) done = up ? y >= cell[1] && hd < 0.5 : y < cell[1] + 0.5
      else if (last) done = hd <= Math.max(tol, 0.1) && (Math.abs(y - cell[1]) < 0.6 || Math.abs(y - surf) < 0.6) && (p.onGround || onLadder)
      else done = hd <= tol && y >= lo - 0.75 && y <= hi + 1.6
      if (done && last && climb && !up && !p.onGround && !onLadder) done = false // let the last drop land
      if (done) break

      if (y < floorY - 1.5) return fail(i, 'fell', `dropped ${r2(floorY - y)} below the path`)
      if (p.onGround || onLadder || p.isInWater) {
        if (peak - y > 3) return fail(i, 'fell', `fell ${r2(peak - y)} blocks (fall damage)`)
        peak = y
      } else peak = Math.max(peak, y)
      if (ticks >= limit) return fail(i, 'timed out', `${ticks} ticks`)

      const metric = climb ? Math.abs(y - cell[1]) : hd + vertical
      if (metric < best - 0.01) { best = metric; since = 0 } else if (++since > STUCK_TICKS) {
        if (climb && up) {
          const over = hits(world, x, y + 0.15, z)
          if (over.length) return fail(i, 'head bump', 'ceiling over the ladder', names(over))
          return fail(i, 'stuck', 'ladder does not carry on to here')
        }
        if (y < floorY - 0.9) return fail(i, 'fell', `dropped ${r2(floorY - y)} below the path and cannot get back up`, diagnose(world, p, tx, tz)?.blocks)
        const why = diagnose(world, p, tx, tz)
        if (why) return fail(i, why.reason, why.detail, why.blocks)
        return fail(i, 'stuck', hd <= 0.5 ? `reached the column but at height ${r2(y)}, path expects ${lo === hi ? lo : `${lo}..${r2(hi)}`}` : 'no progress towards the waypoint')
      }

      // --- controls ---
      const c = p.control
      c.jump = false
      if (climb) {
        const d = climbDir(world, Math.floor(x), Math.floor(y), Math.floor(z)) || climb
        p.yaw = Math.atan2(-d[0], -d[1])
        c.forward = up
      } else {
        if (hd > 1e-3) p.yaw = Math.atan2(-(tx - x), -(tz - z))
        c.forward = hd > (last ? Math.min(tol, 0.3) : 0.02)
        if (precise) {
          // Let go of the key once momentum alone reaches the waypoint, as a careful player does.
          const coast = p.onGround ? 1 / (1 - 0.546) : 3
          if (Math.hypot(tx - x - p.vel.x * coast, tz - z - p.vel.z * coast) < 0.06) c.forward = false
        }
        if (jump && p.onGround) {
          const dx = -Math.sin(p.yaw); const dz = -Math.cos(p.yaw)
          const edge = () => cell[1] >= prev[1] && !hits(world, x + dx * 0.25, y - 0.7, z + dz * 0.25).some(h => h.max <= y + EPS)
          c.jump = p.isCollidedHorizontally || (jump === 'gap' && edge())
        }
      }
      physics.simulatePlayer(p, world)
      ticks++
    }
  }
  p.control.forward = false; p.control.jump = false
  return { ok: true, ticks, player: p }
}

/** Stand a player in the centre of a feet cell and let gravity settle it. */
function spawn (world, path) {
  const [x, y, z] = path[0]
  const ys = [y]
  for (const by of [y - 1, y]) for (const s of world.at(x, by, z).shapes) if (by + s[4] > y && by + s[4] <= y + 1) ys.push(by + s[4])
  ys.sort((a, b) => a - b)
  const free = ys.find(h => !hits(world, x + 0.5, h, z + 0.5).length)
  const bad = (reason, detail, blocks) => ({ fail: { ok: false, reason, detail, at: [x + 0.5, y, z + 0.5], cell: path[0], waypoint: 0, target: path[0], blocks, columns: { from: column(world, path[0]), to: column(world, path[0]) }, ticks: 0 } })
  if (free === undefined) return bad('spawn suffocates', `no free ${HEIGHT}-high space in the first cell`, names(hits(world, x + 0.5, y, z + 0.5)))
  const p = newPlayer(x + 0.5, free, z + 0.5)
  for (let t = 0; t < 40; t++) {
    physics.simulatePlayer(p, world)
    if (p.onGround || climbDir(world, x, Math.floor(p.pos.y), z)) return { player: p }
    if (p.pos.y < y - 1.2) break
  }
  return bad('fell', 'nothing to stand on at the first cell', [])
}

// Retries only make the steering tidier; the physics is the same each time.
const TRIES = [{ tol: 0.35 }, { tol: 0.2, precise: true }, { tol: 0.1, precise: true }]

function attempt (world, start, path, jump) {
  let first
  for (let i = 0; i < TRIES.length; i++) {
    const res = run(world, start, path, { ...TRIES[i], jump })
    res.attempt = i + 1
    if (res.ok) return res
    // Report the attempt that got furthest.
    if (!first || res.waypoint > first.waypoint) first = res
  }
  return first
}

function direction (world, path, from, allowJump) {
  let start = from
  if (!start) {
    const s = spawn(world, path)
    if (s.fail) return s.fail
    start = s.player
  }
  const jumping = () => {
    const a = attempt(world, start, path, 'collide')
    return a.ok ? a : attempt(world, start, path, 'gap')
  }
  const res = allowJump ? jumping() : attempt(world, start, path, null)
  if (!res.ok && !allowJump) res.passes_with_jump = jumping().ok
  return res
}

function checkPath (path) {
  if (!Array.isArray(path) || path.length < 2) return 'path needs at least two cells'
  for (let i = 0; i < path.length; i++) {
    const c = path[i]
    if (!Array.isArray(c) || c.length < 3 || !c.slice(0, 3).every(Number.isInteger)) return `path[${i}] is not an integer [x,y,z]`
    if (i && (Math.abs(c[0] - path[i - 1][0]) > 1 || Math.abs(c[2] - path[i - 1][2]) > 1)) return `path[${i - 1}] -> path[${i}] are not adjacent in plan`
  }
}

/** Wooden hatches on a ladder path are opened, as the player would by hand. */
function openHatches (world, path) {
  const opened = []
  for (let i = 1; i < path.length; i++) {
    const [a, b] = [path[i - 1], path[i]]
    if (a[0] !== b[0] || a[2] !== b[2] || a[1] === b[1]) continue
    for (let y = Math.min(a[1], b[1]) - 1; y <= Math.max(a[1], b[1]) + 1; y++) {
      const blk = world.at(a[0], y, a[2])
      if (!blk.name.endsWith('_trapdoor') || blk.name === 'iron_trapdoor' || blk.getProperties().open) continue
      const props = Object.entries({ ...blk.getProperties(), open: true }).map(e => e.join('=')).join(',')
      world.overrides.set(`${a[0]},${y},${a[2]}`, world.id(`${blk.name}[${props}]`))
      opened.push([a[0], y, a[2]])
    }
  }
  return opened
}

/**
 * Climb a wide stair the way people do: hold the walk key, look at the next
 * landing, and never quite straight. `middle` is the line up its middle, as
 * points. `side` keeps the player that far off it; the aim is up to 12 degrees
 * out and only corrected every 8 ticks (0.4 s). Caught on a corner, they step
 * back to the middle and go on, as anyone would, a little nearer to it. No jumping.
 */
export function stroll (world, middle, { side = 0, sprint = false, phase = 0 } = {}) {
  const turn = i => i === 0 || i === middle.length - 1 ||
    Math.sign(middle[i][0] - middle[i - 1][0]) !== Math.sign(middle[i + 1][0] - middle[i][0]) ||
    Math.sign(middle[i][2] - middle[i - 1][2]) !== Math.sign(middle[i + 1][2] - middle[i][2])
  const marks = middle.filter((_, i) => turn(i))
  const p = newPlayer(middle[0][0], middle[0][1] + 0.01, middle[0][2])
  for (let t = 0; t < 20; t++) physics.simulatePlayer(p, world)
  const end = middle[middle.length - 1]
  const level = middle.map((_, i) => i)
  let ticks = 0; let nudges = 0; let slips = 0; let i = 1
  const fell = []; let ground = null // where a foot last stood before each drop of more than two blocks (running down, one skips a step)
  // Where the player has got to: the nearest point of the line at their own height.
  const nearest = () => level.reduce((a, k) => {
    const d = Math.hypot(middle[k][0] - p.pos.x, middle[k][2] - p.pos.z) + 2 * Math.abs(middle[k][1] - p.pos.y)
    return d < a[0] ? [d, k] : a
  }, [Infinity, 0])[1]
  const fail = reason => ({ ok: false, reason, fell, at: [r2(p.pos.x), r2(p.pos.y), r2(p.pos.z)], towards: marks[i] ?? end })
  let since = 0; let best = Infinity; let aside = null
  // Slipped off an open side on to another flight or floor. The audit has made sure
  // that one can walk back from everywhere: so start this stair over.
  const again = () => {
    if (++slips > 2) return false
    p.pos.x = middle[0][0]; p.pos.y = middle[0][1] + 0.01; p.pos.z = middle[0][2]
    p.vel.x = p.vel.y = p.vel.z = 0
    i = 1; aside = null; best = Infinity; since = 0; phase += 1; side /= 2
    return true
  }
  while (i < marks.length) {
    const [ax, , az] = marks[i - 1]; const [bx, , bz] = marks[i]
    const n = Math.hypot(bx - ax, bz - az) || 1
    const last = i === marks.length - 1
    const off = last ? 0 : side
    const goal = [bx - (bz - az) / n * off, bz + (bx - ax) / n * off]
    const [tx, tz] = aside ? [aside[0], aside[2]] : goal
    const d = Math.hypot(tx - p.pos.x, tz - p.pos.z)
    if (aside ? d < 0.3 : d < (last ? 0.35 : 0.6)) {
      if (!aside) i++
      aside = null; best = Infinity; since = 0
      if (i === marks.length && Math.abs(p.pos.y - end[1]) >= 1.1) {
        if (!again()) return fail('wrong floor')
      }
      continue
    }
    if (d < best - 0.02) { best = d; since = 0 } else if (++since > 20) {
      // Caught on something: step back to the middle and look again.
      if (++nudges > 6) return { ...fail('stuck'), blocks: diagnose(world, p, tx, tz)?.blocks }
      const k = nearest()
      if (Math.abs(middle[k][1] - p.pos.y) > 0.7) {
        if (!again()) return fail('wrong floor')
        continue
      }
      aside = middle[k]
      side *= 0.7
      i = Math.max(1, marks.findIndex(m => middle.indexOf(m) > k))
      if (k === middle.length - 1) i = marks.length - 1
      best = Infinity; since = 0
      continue
    }
    if (ticks % 8 === 0 || since === 0 && aside) p.yaw = Math.atan2(-(tx - p.pos.x), -(tz - p.pos.z)) + (aside ? 0 : 0.21 * Math.sin(ticks / 9 + phase))
    p.control.forward = true
    p.control.sprint = sprint && !aside
    physics.simulatePlayer(p, world)
    if (p.onGround) {
      if (ground && ground[1] - p.pos.y > 2.05) fell.push([...ground, r2(p.pos.y)])
      ground = [r2(p.pos.x), r2(p.pos.y), r2(p.pos.z)]
    }
    if (++ticks > 1500) return fail('timed out')
  }
  return { ok: true, ticks, nudges, slips, fell }
}

/** Every way a visitor might take one wide stair: along both sides and the middle, both ways. */
export function strolls (world, middle) {
  const out = []
  const back = [...middle].reverse()
  for (const [way, line] of [['up', middle], ['down', back]]) {
    for (const side of [-0.6, 0, 0.6]) {
      for (const phase of [0, 2, 4]) out.push({ way, side, phase, ...stroll(world, line, { side, phase }) })
      out.push({ way, side, sprint: true, ...stroll(world, line, { side, sprint: true }) })
    }
  }
  return out
}

/** Walk a path forward and back. */
export function walkPath (world, rawPath, { allowJump = false } = {}) {
  const bad = checkPath(rawPath)
  if (bad) {
    const f = { ok: false, reason: 'bad path', detail: bad, ticks: 0, blocks: [] }
    return { ok: false, up: f, down: f, opened: [] }
  }
  // Repeated cells carry no movement.
  const path = rawPath.map(c => c.slice(0, 3)).filter((c, i, a) => !i || c.some((v, k) => v !== a[i - 1][k]))
  const opened = openHatches(world, path)
  try {
    const up = direction(world, path, null, allowJump)
    // Turn round where the climb ended; only a failed climb needs a fresh spawn at the top.
    const down = direction(world, [...path].reverse(), up.ok ? up.player : null, allowJump)
    delete up.player; delete down.player
    return { ok: up.ok && down.ok, up, down, opened }
  } finally {
    world.overrides.clear()
  }
}
