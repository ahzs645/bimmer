#!/usr/bin/env node
/*
 * read_save.js — an Anvil save (or its .zip) back to blocks.csv: the inverse of
 * export_anvil.js, so that what was built by hand in the game can be kept.
 *
 * Usage:  node read_save.js <world-dir|world.zip> --out blocks.csv [--y0 -64] [--y1 200]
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
          if (!id) continue
          let name = names.get(id)
          if (name === undefined) {
            const b = chunk.getBlock(p)
            const props = Object.entries(b.getProperties()).map(([k, v]) => `${k}=${v}`).sort().join(',')
            name = /^(air|cave_air|void_air)$/.test(b.name) ? '' : `minecraft:${b.name}${props ? `[${props}]` : ''}`
            names.set(id, name)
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
  if (tmp) fs.rmSync(tmp, { recursive: true })
  console.log(`"${level.name || 'unnamed'}", Minecraft ${version}: ${chunks} chunks, ${blocks} blocks -> ${a.out}`)
}
main().catch((e) => { console.error(e.message || String(e)); process.exit(1) })
