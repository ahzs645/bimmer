// blocks.csv -> a compact voxel world that prismarine-physics can walk in.
import fs from 'node:fs'
import { createRequire } from 'node:module'
const require = createRequire(import.meta.url)

export const VERSION = '1.20.4'
export const registry = require('prismarine-registry')(VERSION)
export const Block = require('prismarine-block')(registry)

const isDoor = name => name.endsWith('_door') || name.endsWith('_fence_gate')

/**
 * Block-state string -> prismarine Block, with the state validated.
 *
 * Block.fromString() is not usable directly: a property left out of the string
 * gets value index 0, not Minecraft's default. For the usual exporter output
 * `stone_brick_stairs[facing=..,half=..,shape=..]` that means waterlogged=TRUE,
 * and the physics then *swims* up the stairs. Omitted properties are filled from
 * the block's default state here, and unknown names/values throw.
 */
export function blockFromString (str) {
  const m = /^(?:minecraft:)?([a-z0-9_]+)(?:\[(.*)\])?$/.exec(str.trim())
  if (!m) throw new Error(`unparseable block "${str}"`)
  const def = registry.blocksByName[m[1]]
  if (!def) throw new Error(`unknown block "${m[1]}" in ${VERSION}`)
  const props = { ...Block.fromStateId(def.defaultState, 0).getProperties() }
  for (const kv of (m[2] || '').split(',').filter(Boolean)) {
    const [key, value] = kv.split('=').map(s => s.trim())
    const state = (def.states || []).find(s => s.name === key)
    if (!state) throw new Error(`${m[1]} has no property "${key}"`)
    const allowed = state.values ? state.values.map(String) : state.type === 'bool' ? ['true', 'false'] : null
    if (allowed && !allowed.includes(value)) throw new Error(`${m[1]}: bad value ${key}=${value}`)
    props[key] = value
  }
  return Block.fromProperties(def.id, props, 0)
}

const AIR = 0
const OFF = 1 << 17 // supports |x|,|z| < 131072 and |y| < 8192

export class World {
  /** doors: 'pass' (default, no collision) | 'open' (open panel) | 'closed' */
  constructor ({ doors = 'pass' } = {}) {
    this.doors = doors
    this.palette = []
    this.ids = new Map()
    this.errors = new Map()
    this.sections = new Map() // section key -> Int32Array(4096) of palette ids
    this.count = 0
    this.overrides = new Map() // "x,y,z" -> palette id, used for hatches
    this.id('minecraft:air')
  }

  id (str) {
    let id = this.ids.get(str)
    if (id !== undefined) return id
    let block
    try {
      block = blockFromString(str)
      if (isDoor(block.name) && this.doors !== 'closed') {
        if (this.doors === 'open') block = Block.fromProperties(block.type, { ...block.getProperties(), open: 'true' }, 0)
        else block.shapes = []
      }
    } catch (e) {
      this.errors.set(str, e.message)
      block = Block.fromStateId(0, 0)
    }
    block.label = str.replace('minecraft:', '')
    // Air and other shapeless dry blocks can be shared; anything the physics
    // reads .position from gets a per-cell view in getBlock().
    block.shared = block.shapes.length === 0 && !block.isWaterlogged && block.name !== 'water' && block.name !== 'lava'
    id = this.palette.push(block) - 1
    this.ids.set(str, id)
    return id
  }

  sectionKey (x, y, z) {
    return (((x + OFF) >> 4) * 16384 + ((z + OFF) >> 4)) * 1024 + ((y + 8192) >> 4)
  }

  set (x, y, z, block) {
    const id = typeof block === 'number' ? block : this.id(block)
    const key = this.sectionKey(x, y, z)
    let s = key === this._wk ? this._ws : this.sections.get(key)
    if (!s) this.sections.set(key, s = new Int32Array(4096))
    this._wk = key; this._ws = s
    const i = (y & 15) << 8 | (z & 15) << 4 | (x & 15)
    if (s[i] === AIR && id !== AIR) this.count++
    s[i] = id
  }

  idAt (x, y, z) {
    if (this.overrides.size) {
      const o = this.overrides.get(`${x},${y},${z}`)
      if (o !== undefined) return o
    }
    const s = this.sections.get(this.sectionKey(x, y, z))
    return s ? s[(y & 15) << 8 | (z & 15) << 4 | (x & 15)] : AIR
  }

  at (x, y, z) { return this.palette[this.idAt(x, y, z)] }

  /** The prismarine-world interface. `pos` may be fractional and is reused by the caller. */
  getBlock (pos) {
    const x = Math.floor(pos.x); const y = Math.floor(pos.y); const z = Math.floor(pos.z)
    const b = this.at(x, y, z)
    if (b.shared) return b
    const view = Object.create(b)
    // Physics offsets every shape by block.position, and keeps water blocks
    // after moving its cursor, so this must be a fresh vector per call.
    view.position = pos.clone()
    view.position.x = x; view.position.y = y; view.position.z = z
    return view
  }

  assertValid () {
    if (!this.errors.size) return
    const list = [...this.errors].slice(0, 20).map(([s, e]) => `  ${s}: ${e}`).join('\n')
    throw new Error(`${this.errors.size} invalid block state(s):\n${list}`)
  }
}

/** Stream CSV bytes (any async iterable of Buffers/strings) into a World. */
export async function readBlocks (chunks, world) {
  let tail = ''; let header = true; let n = 0
  const decoder = new TextDecoder()
  const line = l => {
    if (l.endsWith('\r')) l = l.slice(0, -1)
    if (!l) return
    if (header) {
      if (!/^\uFEFF?x,y,z,block(,|$)/.test(l)) throw new Error(`blocks.csv: expected header x,y,z,block, got "${l.slice(0, 80)}"`)
      header = false
      return
    }
    const a = l.indexOf(','); const b = l.indexOf(',', a + 1); const c = l.indexOf(',', b + 1)
    const x = Number(l.slice(0, a)); const y = Number(l.slice(a + 1, b)); const z = Number(l.slice(b + 1, c))
    let block = l.slice(c + 1)
    // States hold commas, quoted (csv.writer) or bare; later columns are ignored.
    if (block[0] === '"') block = block.slice(1, block.indexOf('"', 1))
    else {
      const open = block.indexOf('['); const comma = block.indexOf(',')
      if (comma >= 0) block = block.slice(0, open >= 0 && open < comma ? block.indexOf(']') + 1 : comma)
    }
    if (c < 0 || !Number.isInteger(x) || !Number.isInteger(y) || !Number.isInteger(z) || !block) {
      throw new Error(`blocks.csv: bad row ${n + 2}: "${l.slice(0, 120)}"`)
    }
    world.set(x, y, z, block)
    n++
  }
  for await (const chunk of chunks) {
    const text = tail + (typeof chunk === 'string' ? chunk : decoder.decode(chunk, { stream: true }))
    let from = 0; let nl
    while ((nl = text.indexOf('\n', from)) >= 0) { line(text.slice(from, nl)); from = nl + 1 }
    tail = text.slice(from)
  }
  line(tail)
  if (header) throw new Error('blocks.csv is empty')
  world.assertValid()
  return n
}

export async function loadWorld (file, opts) {
  const world = new World(opts)
  world.rows = await readBlocks(fs.createReadStream(file, { highWaterMark: 1 << 20 }), world)
  return world
}
