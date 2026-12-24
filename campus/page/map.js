// The campus map: pictures at one pixel a block, with rooms and paths on top.
{
  const $ = id => document.getElementById(id)
  const el = (tag, props, ...kids) => { const e = Object.assign(document.createElement(tag), props); e.append(...kids); return e }
  const canvas = $('map'), pen = canvas.getContext('2d')
  const still = matchMedia('(prefers-reduced-motion: reduce)').matches
  const css = name => { const s = el('span', {}); s.style.color = `var(${name})`; document.body.append(s); const c = getComputedStyle(s).color; s.remove(); return c }
  const GRADES = ['--easy', '--ramp', '--steep'], WORDS = ['up to 5%', 'up to 8.3%', 'steeper']
  const TINT = ['#e7ecde', '#c9dbb6', '#f0cd78', '#e28a42', '#a33426'], CLASS = ['0–5%', '5–8.3%', '8.3–20%', '20–35%', 'over 35%']
  const pics = {}
  let D, floor = '', slope = false, paths = false, room = -1, path = null, view = { x: 0, y: 0, k: 1 }, queued = false

  const pic = name => {
    if (!pics[name]) { pics[name] = new Image(); pics[name].onload = draw; pics[name].src = `img/${name}.png` }
    return pics[name]
  }
  function draw () { if (!queued) { queued = true; requestAnimationFrame(paint) } }
  function paint () {
    queued = false
    if (!D) return
    const r = devicePixelRatio || 1, w = canvas.clientWidth, h = canvas.clientHeight
    if (canvas.width !== Math.round(w * r) || canvas.height !== Math.round(h * r)) { canvas.width = Math.round(w * r); canvas.height = Math.round(h * r) }
    pen.setTransform(1, 0, 0, 1, 0, 0)
    pen.clearRect(0, 0, canvas.width, canvas.height)
    const k = view.k * r
    pen.setTransform(k, 0, 0, k, Math.round(view.x * r), Math.round(view.y * r))
    pen.imageSmoothingEnabled = k < 1
    const show = (name, alpha = 1) => { const p = pic(name); if (p.complete && p.naturalWidth) { pen.globalAlpha = alpha; pen.drawImage(p, 0, 0); pen.globalAlpha = 1 } }
    show('site', floor && !slope ? 0.38 : 1)
    if (slope) show('slope')
    if (floor) show('floor-' + floor)
    if (room >= 0 && D.rooms[room][2] === floor) {
      pen.fillStyle = 'rgba(224,107,0,.72)'
      for (const [i, x, z, n] of D.spots[floor]) if (i === room) pen.fillRect(x, z, n, 1)
    }
    pen.lineCap = pen.lineJoin = 'round'
    const line = (p, wide, colour) => {
      pen.lineWidth = wide / view.k
      for (let g = 0; g < 3; g++) {
        pen.strokeStyle = colour || css(GRADES[g]); pen.beginPath()
        for (let i = 1; i < p.line.length; i++) {
          const a = p.line[i - 1], b = p.line[i]
          if (!b[3] && (colour || Math.max(a[2], b[2]) === g)) { pen.moveTo(a[0] + .5, a[1] + .5); pen.lineTo(b[0] + .5, b[1] + .5) }
        }
        pen.stroke()
        if (colour) break
      }
    }
    if (paths) for (const p of D.paths) line(p, 6, '#fff')
    if (paths) for (const p of D.paths) line(p, 3.5)
    if (path) { line(path, 11, '#111'); line(path, 8, '#fff'); line(path, 5) }
    if (room >= 0) {
      const [, , , x, , z] = D.rooms[room], s = 1 / view.k
      pen.fillStyle = '#e07b12'; pen.strokeStyle = '#fff'; pen.lineWidth = 2.5 * s
      pen.beginPath(); pen.moveTo(x + .5, z + .5); pen.lineTo(x + .5 - 9 * s, z + .5 - 17 * s)
      pen.arc(x + .5, z + .5 - 22 * s, 10.5 * s, Math.PI * .8, Math.PI * 2.2); pen.closePath(); pen.fill(); pen.stroke()
    }
  }

  const limit = k => Math.min(16, Math.max(0.25, k))
  function zoom (by, x = canvas.clientWidth / 2, y = canvas.clientHeight / 2) {
    const k = limit(view.k * by), f = k / view.k
    view = { k, x: x - (x - view.x) * f, y: y - (y - view.y) * f }
    draw()
  }
  function fly (x0, z0, x1, z1, most = 5) {
    const w = canvas.clientWidth, h = canvas.clientHeight
    const k = limit(Math.min(most, w / (x1 - x0), h / (z1 - z0)))
    const to = { k, x: w / 2 - k * (x0 + x1) / 2, y: h / 2 - k * (z0 + z1) / 2 }, from = { ...view }, t0 = performance.now()
    if (still) { view = to; return draw() }
    const step = t => {
      const p = Math.min(1, (t - t0) / 450), e = 1 - (1 - p) ** 3
      for (const v of ['k', 'x', 'y']) view[v] = from[v] + (to[v] - from[v]) * e
      paint()
      if (p < 1) requestAnimationFrame(step)
    }
    requestAnimationFrame(step)
  }
  const home = () => fly(370, 120, 640, 600, 3)

  function key () {
    const items = slope ? CLASS.map((c, i) => [TINT[i], c]) : []
    if (paths || path) items.push(...WORDS.map((w, i) => [css(GRADES[i]), 'path ' + w]))
    $('key').replaceChildren(...items.map(([c, w]) => { const i = el('i', {}); i.style.background = c; return el('span', {}, i, w) }))
  }
  function setFloor (f) {
    floor = f
    if (room >= 0 && D.rooms[room][2] !== f) room = -1
    for (const b of $('floors').children) b.setAttribute('aria-pressed', b.value === f)
    draw()
  }
  function tell (title, text, at) {
    const out = [el('b', { textContent: title }), el('p', { textContent: text })]
    if (at) out.push(el('code', { textContent: `/tp @s ${at.map((v, i) => v + D.shift[i]).join(' ')}` }))
    $('pick').replaceChildren(...out)
  }
  function showRoom (i, move) {
    const [number, name, f, x, y, z, n] = D.rooms[i]
    path = null; setFloor(f); room = i
    tell(`${number} ${name}`.trim(), (number === 'Below' ? 'Under the campus, and made up.' : `${D.buildings[number.slice(0, 2)] || 'Campus'}, ${f === 'B' ? 'basement' : 'floor ' + f}. ${n ? n + ' blocks of floor' : 'The plans show only its door'}.`) + ' In the downloaded world, go there with:', [x, y, z])
    if (move) fly(x - 60, z - 60, x + 60, z + 60)
    key(); draw()
  }
  function showPath (p) {
    room = -1; setFloor(''); path = p
    const xs = p.line.map(q => q[0]), zs = p.line.map(q => q[1])
    tell(p.name, `${p.metres} m long, ${p.climb} m between its lowest and highest point, ${p.steepest > 20 ? 'more than 20% at the steepest, so steps or a bank' : p.steepest + '% at the steepest'}.`)
    fly(Math.min(...xs) - 30, Math.min(...zs) - 30, Math.max(...xs) + 30, Math.max(...zs) + 30, 4)
    key()
  }

  function search () {
    const words = $('q').value.toLowerCase().trim().split(/\s+/).filter(Boolean)
    const hits = []
    if (words.length) {
      const fits = s => { s = s.toLowerCase(); return words.every(w => s.includes(w)) }
      D.paths.forEach(p => fits(p.name + ' path') && hits.push([p.name, `Path, ${p.metres} m`, () => showPath(p)]))
      D.rooms.forEach((r, i) => fits(`${r[0]} ${r[1]} ${D.buildings[r[0].slice(0, 2)] || ''}`) && hits.push([`${r[0]} ${r[1]}`, r[0] === 'Below' ? 'Under the campus' : `${D.buildings[r[0].slice(0, 2)] || ''}, ${r[2] === 'B' ? 'basement' : 'floor ' + r[2]}`, () => showRoom(i, true), r[0].toLowerCase().startsWith(words[0])]))
      hits.sort((a, b) => !!b[3] - !!a[3])
    }
    const list = hits.slice(0, 6).map(([a, b, go]) => el('li', {}, el('button', { onclick: go }, a, el('small', { textContent: b }))))
    if (words.length && !hits.length) list.push(el('li', { textContent: 'Nothing by that name. Try a number such as 07-212.' }))
    if (hits.length > 6) list.push(el('li', { textContent: `and ${hits.length - 6} more` }))
    $('hits').replaceChildren(...list)
  }

  // -- hands on the map
  const down = new Map()
  let moved = 0, gap = 0
  canvas.addEventListener('pointerdown', e => { canvas.setPointerCapture(e.pointerId); down.set(e.pointerId, [e.offsetX, e.offsetY]); if (down.size === 1) moved = 0; gap = 0 })
  canvas.addEventListener('pointermove', e => {
    const was = down.get(e.pointerId)
    if (!was) return
    down.set(e.pointerId, [e.offsetX, e.offsetY])
    if (down.size === 1) { view.x += e.offsetX - was[0]; view.y += e.offsetY - was[1]; moved += Math.abs(e.offsetX - was[0]) + Math.abs(e.offsetY - was[1]); draw() } else {
      const [a, b] = [...down.values()], d = Math.hypot(a[0] - b[0], a[1] - b[1])
      if (gap) zoom(d / gap, (a[0] + b[0]) / 2, (a[1] + b[1]) / 2)
      gap = d; moved = 99
    }
  })
  const up = e => {
    if (down.delete(e.pointerId) && e.type === 'pointerup' && moved < 6 && D) {
      const x = Math.floor((e.offsetX - view.x) / view.k), z = Math.floor((e.offsetY - view.y) / view.k)
      const hit = floor && D.spots[floor].find(s => s[2] === z && s[1] <= x && x < s[1] + s[3])
      if (hit) return showRoom(hit[0])
      let best = null, near = 9 / view.k
      if (paths) for (const p of D.paths) for (const q of p.line) { const d = Math.hypot(q[0] - x, q[1] - z); if (d < near) { near = d; best = p } }
      if (best) showPath(best)
    }
    gap = 0
  }
  canvas.addEventListener('pointerup', up); canvas.addEventListener('pointercancel', up)
  canvas.addEventListener('wheel', e => { e.preventDefault(); zoom(Math.exp(-e.deltaY * (e.ctrlKey ? .01 : .0016)), e.offsetX, e.offsetY) }, { passive: false })
  canvas.addEventListener('keydown', e => {
    const m = { ArrowLeft: [60, 0], ArrowRight: [-60, 0], ArrowUp: [0, 60], ArrowDown: [0, -60] }[e.key]
    if (m) { view.x += m[0]; view.y += m[1]; draw(); e.preventDefault() } else if (e.key === '+' || e.key === '=') zoom(1.4); else if (e.key === '-') zoom(1 / 1.4)
  })
  $('in').onclick = () => zoom(1.5); $('out').onclick = () => zoom(1 / 1.5)
  $('slope').onclick = e => { slope = !slope; e.currentTarget.setAttribute('aria-pressed', slope); key(); draw() }
  $('paths').onclick = e => { paths = !paths; if (!paths) path = null; e.currentTarget.setAttribute('aria-pressed', paths); key(); draw() }
  $('q').oninput = () => D && search()
  const watch = new ResizeObserver(draw); watch.observe(canvas)

  fetch('data/campus.json').then(r => { if (!r.ok) throw Error(r.status); return r.json() }).then(d => {
    D = d
    $('floors').append(...['', ...D.floors].map(f => el('button', { value: f, textContent: f || 'Outside', onclick: () => { path = null; key(); setFloor(f) } })))
    setFloor('')
    const n = v => v.toLocaleString('en-CA')
    $('facts').append(...[[n(D.count.rooms), 'numbered rooms, all reached on foot'], [n(D.count.stairs), 'stairs, each one climbed and descended'], [n(D.count.trees), 'trees at their measured place and height'], [n(D.count.blocks), 'blocks']]
      .map(([v, t]) => el('div', {}, el('dt', { textContent: t }), el('dd', { textContent: v }))))
    $('hills').append(...[...D.paths].filter(p => p.metres >= 25).sort((a, b) => b.steep - a.steep || b.ramp - a.ramp).slice(0, 14).map(p => {
      const bar = el('span', { className: 'b' })
      ;['easy', 'ramp', 'steep'].forEach(k => { if (p[k]) { const s = el('span', { title: `${p[k]}% of it ${WORDS[['easy', 'ramp', 'steep'].indexOf(k)]}` }); s.style.cssText = `width:${p[k]}%;background:var(--${k})`; bar.append(s) } })
      return el('button', { onclick: () => { document.querySelector('.map').scrollIntoView({ behavior: still ? 'auto' : 'smooth', block: 'center' }); showPath(p) } }, el('span', { textContent: p.name }), bar, el('em', { textContent: p.steepest > 20 ? '>20%' : p.steepest + '%', title: 'steepest 8 metres' }))
    }))
    $('files').append(...D.downloads.map(f => el('li', {}, el('a', { href: 'downloads/' + f.file, download: '' }, f.what, el('span', { textContent: f.mb >= 0.1 ? f.mb + ' MB' : f.kb + ' KB' })))))
    home()
  }).catch(e => tell('The map did not load', 'Reload the page to try again. (' + e.message + ')'))
}
