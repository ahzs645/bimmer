#!/usr/bin/env node
// Walk every stair of a build with vanilla player physics. See README.md.
import fs from 'node:fs'
import path from 'node:path'
import { parseArgs } from 'node:util'
import { loadWorld, VERSION } from './world.mjs'
import { walkPath, strolls } from './walk.mjs'

const USAGE = `usage: node walk_stairs.mjs <build_dir> [options]
       node walk_stairs.mjs --self-test [--verbose]

  --tour FILE     walk the tours in FILE instead of <build_dir>/stairs.json
  --allow-jump    let the player jump
  --doors MODE    pass (default: no collision) | open (open panel) | closed
  --only TEXT     only ids containing TEXT
  --verbose       print block columns around each failure
exit: 0 all walk, 1 some fail, 2 bad input`

function cell (r) {
  if (r.ok) return `ok ${r.ticks}t${r.attempt > 1 ? ` (try ${r.attempt})` : ''}`
  return `FAIL ${r.reason}${r.passes_with_jump ? ' [ok with jump]' : ''}`
}

async function main () {
  const { values: o, positionals } = parseArgs({
    allowPositionals: true,
    options: {
      tour: { type: 'string' },
      only: { type: 'string' },
      doors: { type: 'string', default: 'pass' },
      'allow-jump': { type: 'boolean', default: false },
      'self-test': { type: 'boolean', default: false },
      verbose: { type: 'boolean', default: false },
      help: { type: 'boolean', short: 'h', default: false }
    }
  })
  if (o.help) { console.log(USAGE); return 0 }
  if (o['self-test']) return await (await import('./selftest.mjs')).selfTest({ verbose: o.verbose }) ? 0 : 1
  if (positionals.length !== 1 || !['pass', 'open', 'closed'].includes(o.doors)) { console.error(USAGE); return 2 }

  const dir = positionals[0]
  const kind = o.tour ? 'tours' : 'stairs'
  let input = path.join(dir, 'stairs.json')
  if (o.tour) input = fs.existsSync(o.tour) ? o.tour : path.join(dir, o.tour)
  let items = JSON.parse(fs.readFileSync(input, 'utf8'))[kind]
  if (!Array.isArray(items)) throw new Error(`${input}: no "${kind}" array`)
  if (o.only) items = items.filter(s => String(s.id).includes(o.only))
  if (!items.length) throw new Error(`${input}: nothing to walk`)

  const t0 = Date.now()
  const world = await loadWorld(path.join(dir, 'blocks.csv'), { doors: o.doors })
  console.log(`${world.rows} blocks, ${world.palette.length} states, loaded in ${((Date.now() - t0) / 1000).toFixed(1)}s`)

  const results = items.map(s => {
    const r = walkPath(world, s.path, { allowJump: o['allow-jump'] })
    return { id: s.id, ...(s.option !== undefined && { option: s.option }), ok: r.ok, cells: s.path?.length ?? 0, up: r.up, down: r.down, ...(r.opened.length && { hatches_opened: r.opened }) }
  })
  // Two abreast: the other lane, and people who do not steer like a machine.
  let abreast = 0; let walks = 0; let nudges = 0; let slips = 0
  for (const [i, s] of items.entries()) {
    if (!s.middle?.length) continue
    abreast++
    const r = results[i]
    const other = walkPath(world, s.second)
    const loose = strolls(world, s.middle)
    walks += loose.length
    for (const v of loose) { nudges += v.nudges > 0; slips += v.fell?.length > 0; if (v.fell?.length) (r.fell ??= []).push(...v.fell) }
    const bad = loose.filter(v => !v.ok)
    if (!other.ok) Object.assign(r, { ok: false, up: other.up, down: other.down })
    if (bad.length) { r.ok = false; r.strolls_failed = bad }
  }
  const failed = results.filter(r => !r.ok)

  const [A, B] = o.tour ? ['forward', 'back'] : ['up', 'down']
  const rows = [['id', 'option', 'cells', A, B], ...results.map(r => [String(r.id), r.option ?? '', String(r.cells), cell(r.up), cell(r.down)])]
  const width = rows[0].map((_, i) => Math.max(...rows.map(r => r[i].length)))
  for (const r of rows) console.log(r.map((c, i) => c.padEnd(width[i])).join('  ').trimEnd())

  if (abreast) console.log(`\n${abreast} are two blocks wide or more: ${walks} loose walks, at ${walks - results.reduce((n, r) => n + (r.strolls_failed?.length ?? 0), 0)} the walker arrived (${nudges} caught a corner on the way, ${slips} fell more than two blocks off an open side)`)
  for (const r of results) if (r.fell) console.log(`  off ${r.id}: ${[...new Set(r.fell.map(f => `${Math.floor(f[0])},${Math.floor(f[1])},${Math.floor(f[2])} to ${f[3]}`))].join('; ')}`)
  if (failed.length) console.log('\nfailures:')
  for (const r of failed) for (const b of r.strolls_failed ?? []) console.log(`  ${r.id} ${b.way}, ${b.side} off the middle${b.sprint ? ', sprinting' : ''}: ${b.reason} at ${b.at} towards ${b.towards}${b.blocks?.length ? ' against ' + b.blocks.slice(0, 3).join('; ') : ''}`)
  for (const r of failed) {
    for (const [name, d] of [[A, r.up], [B, r.down]]) {
      if (d.ok) continue
      console.log(`  ${r.id} ${name}: ${d.reason}: ${d.detail}${d.at ? `; at ${d.at.join(', ')} heading for path cell ${d.waypoint} [${d.target}]` : ''}`)
      if (d.blocks?.length) console.log(`      against ${d.blocks.join('; ')}`)
      if (o.verbose && d.columns) for (const k of ['from', 'to']) console.log(`      ${k}: ${d.columns[k].join('  ')}`)
    }
  }

  const out = path.join(dir, `${kind}_walk.json`)
  fs.writeFileSync(out, JSON.stringify({
    version: VERSION,
    allow_jump: o['allow-jump'],
    doors: o.doors,
    ...(o.only && { only: o.only }),
    summary: { total: results.length, passed: results.length - failed.length, failed: failed.length },
    [kind]: results
  }, null, 1) + '\n')
  console.log(`\n${results.length - failed.length}/${results.length} ${kind} walkable both ways -> ${out}`)
  return failed.length ? 1 : 0
}

main().then(code => { process.exitCode = code }, e => { console.error(`error: ${e.message}`); process.exitCode = 2 })
