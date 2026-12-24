#!/usr/bin/env node
/*
 * read_save.js — an Anvil save (or its .zip) back to blocks.csv: the inverse of
 * export_anvil.js, so that what was built by hand in the game can be kept.
 *
 * Usage:  node read_save.js <world-dir|world.zip> --out blocks.csv [--y0 -64] [--y1 200]
 *         [--earth earth.gz --dug dug.csv]
 *
 * With --earth, the millions of blocks of earth that are as they were made stay out of
 * blocks.csv. Where one is gone or is something else now, dug.csv says what was there.
 *
 * World coordinates are written as they are; scripts/campus/edits.py finds out
 * where the campus stands in them.
 */
'use strict'
const fs = require('fs')
const os = require('os')
const path = require('path')
const zlib = require('zlib')
const { execFileSync } = require('child_process')
const { readEarth } = require('./export_anvil')

function findWorld(dir, depth = 3) {
  if (fs.existsSync(path.join(dir, 'region'))) return dir
  if (!depth) return null
  for (const e of fs.readdirSync(dir, { withFileTypes: true })) {
    const found = e.isDirectory() && findWorld(path.join(dir, e.name), depth - 1)
    if (found) return found
  }
  return null
}

async function worldVersion(dir) {
  try {
    const nbt = require('prismarine-nbt')
    const { parsed } = await nbt.parse(zlib.gunzipSync(fs.readFileSync(path.join(dir, 'level.dat'))))
    const { Version, LevelName } = nbt.simplify(parsed).Data
    return { version: Version.Name, name: LevelName }
  } catch { return { version: '1.20.4' } }
}

// Is this our earth, where we put it? A thousand blocks of it say so.
async function stands(earth, anvil) {
  const [nx, nz, ny] = earth.size
  const found = new Map()
  let same = 0, asked = 0
  earth.full = earth.names.slice()
  for (let i = 0; i < earth.cells.length && asked < 1000; i += 98317) {
    const k = earth.cells[i]
    if (!k) continue
    const y = i % ny, z = Math.floor(i / ny) % nz, x = Math.floor(i / ny / nz)
    const [wx, wy, wz] = [x + earth.shift[0], y + earth.y0 + earth.shift[1], z + earth.shift[2]]
    const key = `${wx >> 4},${wz >> 4}`
    if (!found.has(key)) found.set(key, await anvil.load(wx >> 4, wz >> 4))
    const chunk = found.get(key)
    asked++
    if (chunk && 'minecraft:' + chunk.getBlock({ x: wx & 15, y: wy, z: wz & 15 }).name === earth.names[k].split('[')[0]) same++
  }
  return asked > 0 && same > 0.8 * asked
}

async function main() {
  const a = { y0: -64, y1: 200 }
  const rest = []
  const argv = process.argv.slice(2)
  for (let i = 0; i < argv.length; i++) {
    if (argv[i].startsWith('--')) a[argv[i].slice(2)] = argv[++i]
    else rest.push(argv[i])
  }
  if (!rest[0] || !a.out) throw new Error('usage: read_save.js <world-dir|world.zip> --out blocks.csv')
  let dir = path.resolve(rest[0]), tmp = null
  if (fs.statSync(dir).isFile()) {
    tmp = fs.mkdtempSync(path.join(os.tmpdir(), 'save-'))
    execFileSync('unzip', ['-q', dir, '-d', tmp])
    dir = tmp
  }
  const world = findWorld(dir)
  if (!world) throw new Error('no region folder in ' + rest[0])
  const level = await worldVersion(world)
  const version = a.version || level.version
  let Anvil
  try { Anvil = require('prismarine-provider-anvil').Anvil(version) } catch (e) {
    throw new Error(`cannot read a Minecraft ${version} world (${e.message}). Save it with 1.20.4, or export the area as .schem`)
  }
  const anvil = new Anvil(path.join(world, 'region'))
  const out = fs.createWriteStream(a.out)
  out.write('x,y,z,block\n')
  let chunks = 0, blocks = 0
  let earth = a.earth && a.dug && fs.existsSync(a.earth) ? readEarth(a.earth) : null
  if (earth && !(await stands(earth, anvil))) earth = null          // some other world, or some other build
  const dug = []
  const names = new Map()
  for (const f of fs.readdirSync(path.join(world, 'region'))) {
    const m = f.match(/^r\.(-?\d+)\.(-?\d+)\.mca$/)
    if (!m || !fs.statSync(path.join(world, 'region', f)).size) continue
    for (let i = 0; i < 1024; i++) {
      const cx = +m[1] * 32 + (i & 31), cz = +m[2] * 32 + (i >> 5)
      const chunk = await anvil.load(cx, cz)
      if (!chunk) continue
      chunks++
      const lines = []
      const p = { x: 0, y: 0, z: 0 }
      for (p.y = Math.max(+a.y0, chunk.minY || 0); p.y <= +a.y1; p.y++) {
        for (p.z = 0; p.z < 16; p.z++) for (p.x = 0; p.x < 16; p.x++) {
          const id = chunk.getBlockStateId(p)
          const k = earth ? earth.cells[earth.index(cx * 16 + p.x - earth.shift[0], p.y - earth.shift[1], cz * 16 + p.z - earth.shift[2])] : 0
          if (!id && !k) continue
          let name = names.get(id)
          if (name === undefined) {
            const b = id ? chunk.getBlock(p) : { name: 'air', getProperties: () => ({}) }
            const props = Object.entries(b.getProperties()).map(([k, v]) => `${k}=${v}`).sort().join(',')
            name = /^(air|cave_air|void_air)$/.test(b.name) ? '' : `minecraft:${b.name}${props ? `[${props}]` : ''}`
            names.set(id, name)
          }
          if (k) {
            if (name === earth.full[k]) continue
            dug.push(`${cx * 16 + p.x},${p.y},${cz * 16 + p.z},${earth.names[k]}\n`)
          }
          if (name) lines.push(`${cx * 16 + p.x},${p.y},${cz * 16 + p.z},${name.includes(',') ? `"${name}"` : name}\n`)
        }
      }
      blocks += lines.length
      if (lines.length) out.write(lines.join(''))
    }
  }
  if (anvil.close) await anvil.close()
  await new Promise((resolve) => out.end(resolve))
  if (a.dug) fs.writeFileSync(a.dug, 'x,y,z,block\n' + dug.join(''))
  if (tmp) fs.rmSync(tmp, { recursive: true })
  console.log(`"${level.name || 'unnamed'}", Minecraft ${version}: ${chunks} chunks, ${blocks} blocks -> ${a.out}`)
}
main().catch((e) => { console.error(e.message || String(e)); process.exit(1) })
