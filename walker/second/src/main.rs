//! A second opinion on ../walk.mjs: the same walks, on ghast-physics, whose authors compare it
//! bit for bit with the real game. Newest Java Edition (26.4) instead of 1.20.4, and other code.
//!
//!   cargo run --release -- <build_dir> [--tour] [--doors hand|pass|open|closed] [--only TEXT]
//!
//! `hand`, the default: every door starts closed, and one that is in the way is clicked, open or
//! shut, as a player does. `pass`: doors are not there at all, as in ../walk.mjs.
//!
//! exit: 0 all walk, 1 some fail, 2 bad input. No walk may jump.
use ghast_data::v26_4::{BlockState, Property};
use ghast_physics::modern::{self, PlayerState, V26_4};
use ghast_physics::{BlockView, Keys, Packets, TickInput};
use serde_json::Value;
use std::cell::RefCell;
use std::collections::{HashMap, HashSet};
use std::sync::Mutex;
use std::sync::atomic::{AtomicUsize, Ordering};

type World = modern::MemoryWorld264;
type Cell = [i32; 3];
type Spot = [f64; 3];
const STUCK: u32 = 40;

struct Map {
    world: World,
    at: HashMap<Cell, BlockState>,
    by_hand: bool,
}

/// The world as one visitor leaves it: with the doors they have clicked.
struct Visit<'a> {
    map: &'a Map,
    clicked: RefCell<HashSet<Cell>>,
}

impl BlockView for Visit<'_> {
    type State = BlockState;
    fn block(&self, x: i32, y: i32, z: i32) -> BlockState {
        let s = self.map.world.block(x, y, z);
        let clicked = self.clicked.borrow();
        if !clicked.is_empty() && clicked.contains(&[x, y, z]) { turned(s) } else { s }
    }
    fn is_chunk_loaded(&self, x: i32, z: i32) -> bool {
        self.map.world.is_chunk_loaded(x, z)
    }
}

fn is_door(s: BlockState) -> bool {
    s.block().name().ends_with("_door")
}

fn turned(s: BlockState) -> BlockState {
    let open = Property::from_name("open").unwrap();
    let now = if s.get(open) == Some("true") { "false" } else { "true" };
    s.with(open, now).unwrap()
}

impl Visit<'_> {
    /// Click the door in this cell, both halves. False if there is none.
    fn click(&self, [x, y, z]: Cell) -> bool {
        let Some(y) = [y, y + 1, y - 1].into_iter().find(|&y| is_door(self.map.state([x, y, z]))) else { return false };
        let mut clicked = self.clicked.borrow_mut();
        for y in [y - 1, y, y + 1] {
            if is_door(self.map.state([x, y, z])) && !clicked.remove(&[x, y, z]) {
                clicked.insert([x, y, z]);
            }
        }
        true
    }
}

impl Map {
    fn state(&self, c: Cell) -> BlockState {
        self.at.get(&c).copied().unwrap_or(BlockState::AIR)
    }

    /// Height of what a player in the middle of a feet cell stands on.
    fn surface(&self, [x, y, z]: Cell) -> f64 {
        let mut top = f64::NEG_INFINITY;
        for by in [y - 1, y] {
            for b in self.state([x, by, z]).voxel_shape().boxes {
                if b.min_x < 0.8 && b.max_x > 0.2 && b.min_z < 0.8 && b.max_z > 0.2 {
                    top = top.max(f64::from(by) + b.max_y);
                }
            }
        }
        if top.is_finite() { top } else { f64::from(y) }
    }

    /// From the cell of a ladder towards the wall it hangs on.
    fn ladder(&self, c: Cell) -> Option<[f64; 2]> {
        let s = self.state(c);
        let name = s.block().name();
        let below = self.state([c[0], c[1] - 1, c[2]]).block().name();
        if name == "ladder" || name.ends_with("_trapdoor") && below == "ladder" {
            return match s.get(Property::from_name("facing")?)? {
                "north" => Some([0., 1.]),
                "south" => Some([0., -1.]),
                "west" => Some([1., 0.]),
                _ => Some([-1., 0.]),
            };
        }
        None
    }
}

fn block(text: &str, doors: &str) -> Result<BlockState, String> {
    let s = BlockState::parse(text).ok_or_else(|| format!("unknown block {text}"))?;
    let name = s.block().name();
    if name.ends_with("_door") {
        return Ok(match doors {
            "pass" => BlockState::AIR,
            "open" => s.with(Property::from_name("open").unwrap(), "true").unwrap(),
            _ => s,
        });
    }
    // The hatches over the lift ladders are opened by hand.
    if name.ends_with("_trapdoor") && name != "iron_trapdoor" {
        return Ok(s.with(Property::from_name("open").unwrap(), "true").unwrap());
    }
    Ok(s)
}

fn load(file: &str, doors: &str) -> Result<Map, String> {
    let text = std::fs::read_to_string(file).map_err(|e| format!("{file}: {e}"))?;
    let mut map = Map { world: modern::memory_world_26_4(), at: HashMap::new(), by_hand: doors == "hand" };
    let (mut seen, mut bad, mut chunks) = (HashMap::new(), HashSet::new(), HashSet::new());
    for line in text.lines().skip(1) {
        let mut it = line.splitn(4, ',');
        let mut n = || it.next().and_then(|v| v.parse::<i32>().ok()).ok_or_else(|| format!("bad line {line}"));
        let c = [n()?, n()?, n()?];
        let name = it.next().ok_or("no block")?.trim_matches('"');
        let s = *seen.entry(name.to_string()).or_insert_with(|| {
            block(name, doors).unwrap_or_else(|e| {
                bad.insert(e);
                BlockState::AIR
            })
        });
        map.world.set_raw(c[0], c[1], c[2], s.id());
        map.at.insert(c, s);
        chunks.insert((c[0] >> 4, c[2] >> 4));
    }
    if !bad.is_empty() {
        return Err(format!("{bad:?}"));
    }
    let (x0, x1) = (chunks.iter().map(|c| c.0).min().unwrap(), chunks.iter().map(|c| c.0).max().unwrap());
    let (z0, z1) = (chunks.iter().map(|c| c.1).min().unwrap(), chunks.iter().map(|c| c.1).max().unwrap());
    map.world.load_chunks(x0 - 2, z0 - 2, x1 + 2, z1 + 2);
    Ok(map)
}

fn yaw(dx: f64, dz: f64) -> f32 {
    (-dx).atan2(dz).to_degrees() as f32
}

fn step(map: &Visit, p: &mut PlayerState, forward: bool, sprint: bool, yaw: f32, out: &mut Packets) {
    out.clear();
    let keys = Keys { forward, sprint, ..Keys::NONE };
    modern::tick::<V26_4, _>(p, &TickInput { keys, yaw, pitch: 0.0, using_item: false }, map, out);
}

/// Along the cells of a path, looking straight at each. `tol`: how near is near enough.
fn walk(at: &Visit, from: &PlayerState, path: &[Cell], tol: f64, precise: bool) -> Result<PlayerState, (usize, String)> {
    let map = at.map;
    let (mut p, mut out) = (*from, Packets::new());
    let (mut ticks, mut peak) = (0, p.pos[1]);
    for i in 1..path.len() {
        let (prev, cell, last) = (path[i - 1], path[i], i + 1 == path.len());
        let (tx, tz) = (f64::from(cell[0]) + 0.5, f64::from(cell[2]) + 0.5);
        let (cy, py) = (f64::from(cell[1]), f64::from(prev[1]));
        let surf = map.surface(cell);
        let (lo, hi) = (cy.min(surf), cy.max(surf));
        let floor = py.min(map.surface(prev)).min(lo);
        let climb = if prev[0] == cell[0] && prev[2] == cell[2] && prev[1] != cell[1] {
            map.ladder(cell).or(map.ladder(prev)).or(map.ladder([cell[0], cell[1] - 1, cell[2]]))
        } else {
            None
        };
        let up = cell[1] > prev[1];
        let (mut best, mut since, mut clicks) = (f64::INFINITY, 0, 0);
        loop {
            let [x, y, z] = p.pos;
            let far = (tx - x).hypot(tz - z);
            let here = [x.floor() as i32, y.floor() as i32, z.floor() as i32];
            let hung = map.ladder(here).is_some();
            let mut done = if climb.is_some() {
                if up { y >= cy && far < 0.5 } else { y < cy + 0.5 }
            } else if last {
                far <= tol.max(0.1) && ((y - cy).abs() < 0.6 || (y - surf).abs() < 0.6) && (p.on_ground || hung)
            } else {
                far <= tol && y >= lo - 0.75 && y <= hi + 1.6
            };
            if done && last && climb.is_some() && !up && !p.on_ground && !hung {
                done = false; // let the last drop land
            }
            if done {
                break;
            }
            let fail = |why: String| Err((i, format!("{why} at {x:.2},{y:.2},{z:.2} towards {cell:?}")));
            if y < floor - 1.5 {
                return fail("fell off".into());
            }
            if p.on_ground || hung {
                if peak - y > 3.0 {
                    return fail(format!("fell {:.1}", peak - y));
                }
                peak = y;
            } else {
                peak = peak.max(y);
            }
            let left = if climb.is_some() {
                (y - cy).abs()
            } else {
                far + if y < lo { lo - y } else if y > hi { y - hi } else { 0.0 }
            };
            if left < best - 0.01 {
                (best, since) = (left, 0);
            } else {
                since += 1;
                // The door ahead, then the one we stand in, then the one ahead again: every way they can be.
                while map.by_hand && since > 8 && clicks < 3 {
                    clicks += 1;
                    if at.click(if clicks == 2 { prev } else { cell }) {
                        since = 0;
                    }
                }
                if since > STUCK {
                    return fail("stuck".into());
                }
            }
            ticks += 1;
            if ticks > 200 + 60 * path.len() {
                return fail("timed out".into());
            }
            let (forward, look) = if let Some(way) = climb {
                let d = map.ladder(here).unwrap_or(way);
                (up, yaw(d[0], d[1]))
            } else {
                let mut f = far > if last { tol.min(0.3) } else { 0.02 };
                if precise {
                    // Let go of the key once momentum alone gets there, as a careful player does.
                    let coast = if p.on_ground { 1.0 / (1.0 - 0.546) } else { 3.0 };
                    f &= (tx - x - p.vel[0] * coast).hypot(tz - z - p.vel[2] * coast) >= 0.06;
                }
                (f, if far > 1e-3 { yaw(tx - x, tz - z) } else { p.yaw })
            };
            step(at, &mut p, forward, false, look, &mut out);
        }
    }
    Ok(p)
}

fn settle(map: &Visit, at: Spot) -> PlayerState {
    let (mut p, mut out) = (PlayerState::new(at, 0.0, 0.0), Packets::new());
    for _ in 0..20 {
        step(map, &mut p, false, false, 0.0, &mut out);
    }
    p
}

/// There and back. The way back starts where the way there ended.
fn both_ways(at: &Visit, path: &[Cell]) -> Vec<String> {
    let map = at.map;
    let mut path = path.to_vec();
    path.dedup();
    let foot = path[0];
    let start = |c: Cell| settle(at, [f64::from(c[0]) + 0.5, map.surface(c).max(f64::from(c[1])) + 0.01, f64::from(c[2]) + 0.5]);
    let mut bad = vec![];
    let mut here = start(foot);
    for way in ["there", "back"] {
        let mut worst: Option<(usize, String)> = None;
        let mut end = None;
        for (tol, precise) in [(0.35, false), (0.2, true), (0.1, true)] {
            match walk(at, &here, &path, tol, precise) {
                Ok(p) => {
                    end = Some(p);
                    break;
                }
                Err(e) => {
                    if worst.as_ref().is_none_or(|w| e.0 > w.0) {
                        worst = Some(e);
                    }
                }
            }
        }
        path.reverse();
        here = end.unwrap_or_else(|| {
            bad.push(format!("{way}: {}", worst.unwrap().1));
            start(path[0])
        });
    }
    bad
}

/// `stroll` of ../walk.mjs: along a wide stair with a hand that wavers.
/// Ok(caught on something?, fell more than two blocks?)
fn stroll(map: &Visit, line: &[Spot], mut side: f64, sprint: bool, mut phase: f64) -> Result<(bool, bool), String> {
    let sign = |v: f64| if v == 0.0 { 0.0 } else { v.signum() };
    let marks: Vec<usize> = (0..line.len())
        .filter(|&i| {
            i == 0 || i + 1 == line.len() || [0, 2].iter().any(|&k| sign(line[i][k] - line[i - 1][k]) != sign(line[i + 1][k] - line[i][k]))
        })
        .collect();
    let begin = |q: Spot| settle(map, [q[0], q[1] + 0.01, q[2]]);
    let (mut p, mut out) = (begin(line[0]), Packets::new());
    let end = line[line.len() - 1];
    let (mut i, mut ticks, mut nudges, mut slips, mut since) = (1, 0u32, 0, 0, 0);
    let (mut best, mut aside, mut look) = (f64::INFINITY, None::<Spot>, 0f32);
    let (mut ground, mut fell) = (None::<f64>, false);
    while i < marks.len() {
        let (a, b, last) = (line[marks[i - 1]], line[marks[i]], i + 1 == marks.len());
        let n = (b[0] - a[0]).hypot(b[2] - a[2]).max(1e-9);
        let off = if last { 0.0 } else { side };
        let [tx, _, tz] = aside.unwrap_or([b[0] - (b[2] - a[2]) / n * off, 0.0, b[2] + (b[0] - a[0]) / n * off]);
        let far = (tx - p.pos[0]).hypot(tz - p.pos[2]);
        let mut again = false;
        if far < if aside.is_some() { 0.3 } else if last { 0.35 } else { 0.6 } {
            if aside.is_none() {
                i += 1;
            }
            (aside, best, since) = (None, f64::INFINITY, 0);
            if !(i == marks.len() && (p.pos[1] - end[1]).abs() >= 1.1) {
                continue;
            }
            again = true;
        } else if far < best - 0.02 {
            (best, since) = (far, 0);
        } else {
            since += 1;
            if since > 20 {
                nudges += 1;
                if nudges > 6 {
                    return Err(format!("stuck at {:.1?} towards {b:?}", p.pos));
                }
                let gap = |q: &Spot| (q[0] - p.pos[0]).hypot(q[2] - p.pos[2]) + 2.0 * (q[1] - p.pos[1]).abs();
                let k = (0..line.len()).min_by(|&u, &v| gap(&line[u]).total_cmp(&gap(&line[v]))).unwrap();
                if (line[k][1] - p.pos[1]).abs() > 0.7 {
                    again = true;
                } else {
                    aside = Some(line[k]);
                    side *= 0.7;
                    i = marks.iter().position(|&m| m > k).unwrap_or(marks.len() - 1).max(1);
                    (best, since) = (f64::INFINITY, 0);
                    continue;
                }
            }
        }
        if again {
            slips += 1;
            if slips > 2 {
                return Err(format!("wrong floor at {:.1?}", p.pos));
            }
            p = begin(line[0]);
            (i, aside, best, since, ground) = (1, None, f64::INFINITY, 0, None);
            phase += 1.0;
            side /= 2.0;
            continue;
        }
        if ticks % 8 == 0 || since == 0 && aside.is_some() {
            let waver = if aside.is_some() { 0.0 } else { 0.21 * (f64::from(ticks) / 9.0 + phase).sin() };
            look = yaw(tx - p.pos[0], tz - p.pos[2]) + waver.to_degrees() as f32;
        }
        step(map, &mut p, true, sprint && aside.is_none(), look, &mut out);
        if p.on_ground {
            fell |= ground.is_some_and(|g| g - p.pos[1] > 2.05);
            ground = Some(p.pos[1]);
        }
        ticks += 1;
        if ticks > 1500 {
            return Err(format!("timed out at {:.1?}", p.pos));
        }
    }
    Ok((nudges > 0, fell))
}

#[derive(Default)]
struct Found {
    bad: Vec<String>,
    walks: usize,
    caught: usize,
    fell: usize,
}

fn check(map: &Map, item: &Value) -> Found {
    let map = &Visit { map, clicked: RefCell::default() };
    let cells = |k: &str| -> Vec<Cell> { serde_json::from_value(item[k].clone()).unwrap_or_default() };
    let mut f = Found { bad: both_ways(map, &cells("path")), ..Found::default() };
    if cells("second").len() > 1 {
        f.bad.extend(both_ways(map, &cells("second")).into_iter().map(|v| format!("other lane {v}")));
    }
    let mut line: Vec<Spot> = serde_json::from_value(item["middle"].clone()).unwrap_or_default();
    for way in ["up", "down"] {
        for side in if line.len() > 1 { &[-0.6, 0.0, 0.6][..] } else { &[] } {
            for (sprint, phase) in [(false, 0.0), (false, 2.0), (false, 4.0), (true, 0.0)] {
                f.walks += 1;
                match stroll(map, &line, *side, sprint, phase) {
                    Ok((caught, fell)) => {
                        f.caught += usize::from(caught);
                        f.fell += usize::from(fell);
                    }
                    Err(e) => f.bad.push(format!("careless {way}, side {side}{}: {e}", if sprint { ", running" } else { "" })),
                }
            }
        }
        line.reverse();
    }
    f
}

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();
    let after = |k: &str| args.iter().position(|a| a == k).and_then(|i| args.get(i + 1)).cloned();
    let quit = |e: String| -> ! {
        eprintln!("error: {e}");
        std::process::exit(2)
    };
    let Some(dir) = args.first().filter(|a| !a.starts_with("--")) else { quit("usage: <build_dir> [--tour] [--doors hand|pass|open|closed] [--only TEXT]".into()) };
    let kind = if args.iter().any(|a| a == "--tour") { "tours" } else { "stairs" };
    let doors = after("--doors").unwrap_or("hand".into());
    let only = after("--only").unwrap_or_default();
    let map = load(&format!("{dir}/blocks.csv"), &doors).unwrap_or_else(|e| quit(e));
    let text = std::fs::read_to_string(format!("{dir}/{kind}.json")).unwrap_or_else(|e| quit(e.to_string()));
    let all: Value = serde_json::from_str(&text).unwrap_or_else(|e| quit(e.to_string()));
    let items: Vec<&Value> = all[kind].as_array().map(|v| v.iter().filter(|s| s["id"].as_str().unwrap_or("").contains(&only)).collect()).unwrap_or_default();
    if items.is_empty() {
        quit("nothing to walk".into());
    }
    let (next, found) = (AtomicUsize::new(0), Mutex::new(Vec::new()));
    std::thread::scope(|s| {
        for _ in 0..std::thread::available_parallelism().map_or(2, usize::from).min(4) {
            s.spawn(|| {
                while let Some(item) = items.get(next.fetch_add(1, Ordering::Relaxed)) {
                    let f = check(&map, item);
                    found.lock().unwrap().push((item["id"].as_str().unwrap_or("?").to_string(), f));
                }
            });
        }
    });
    let mut found = found.into_inner().unwrap();
    found.sort_by(|a, b| a.0.cmp(&b.0));
    for (id, f) in found.iter().filter(|(_, f)| !f.bad.is_empty()) {
        println!("  {id}: {}", f.bad.join("; "));
    }
    let sum = |g: fn(&Found) -> usize| found.iter().map(|(_, f)| g(f)).sum::<usize>();
    let good = found.iter().filter(|(_, f)| f.bad.is_empty()).count();
    if sum(|f| f.walks) > 0 {
        println!("{} careless walks, {} caught a corner on the way, {} fell more than two blocks", sum(|f| f.walks), sum(|f| f.caught), sum(|f| f.fell));
    }
    println!("{good}/{} {kind} walkable both ways, no jump, doors: {doors} (Minecraft 26.4 movement, ghast-physics)", found.len());
    std::process::exit(i32::from(good != found.len()));
}
