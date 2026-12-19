// Small force-directed layout for at most 100 nodes / 200 edges: repulsion
// between all nodes, springs along edges and a weak pull to the centre.
export type LayoutPoint = { x: number; y: number; vx: number; vy: number; pinned: boolean }
export type LayoutBox = { width: number; height: number }

const REPULSION = 5200, SPRING = 0.05, SPRING_LENGTH = 80, GRAVITY = 0.012, DAMPING = 0.82, MAX_SPEED = 24

// Deterministic first position, so the same graph opens the same way.
export function seedPoint(id: number, box: LayoutBox, near?: LayoutPoint): LayoutPoint {
  const angle = ((id % 997) * 137.507764) % 360 * Math.PI / 180
  const radius = near ? 40 : 60 + (id % 7) * 30
  const x = (near?.x ?? box.width / 2) + Math.cos(angle) * radius
  const y = (near?.y ?? box.height / 2) + Math.sin(angle) * radius
  return { x, y, vx: 0, vy: 0, pinned: false }
}

// One integration step; returns the kinetic energy so callers can stop when settled.
export function stepLayout(points: Map<number, LayoutPoint>, edges: Array<[number, number]>, box: LayoutBox) {
  const ids = [...points.keys()]
  const force = new Map(ids.map(id => [id, { x: 0, y: 0 }]))
  for (let i = 0; i < ids.length; i++) {
    const a = points.get(ids[i]!)!
    for (let j = i + 1; j < ids.length; j++) {
      const b = points.get(ids[j]!)!
      let dx = a.x - b.x, dy = a.y - b.y
      let distance = Math.hypot(dx, dy)
      if (distance < 0.01) { dx = (ids[i]! - ids[j]!) || 1; dy = 1; distance = Math.hypot(dx, dy) }
      const push = REPULSION / (distance * distance)
      const fx = dx / distance * push, fy = dy / distance * push
      force.get(ids[i]!)!.x += fx; force.get(ids[i]!)!.y += fy
      force.get(ids[j]!)!.x -= fx; force.get(ids[j]!)!.y -= fy
    }
  }
  for (const [from, to] of edges) {
    const a = points.get(from), b = points.get(to)
    if (!a || !b || from === to) continue
    const dx = b.x - a.x, dy = b.y - a.y, distance = Math.hypot(dx, dy) || 0.01
    const pull = SPRING * (distance - SPRING_LENGTH)
    const fx = dx / distance * pull, fy = dy / distance * pull
    force.get(from)!.x += fx; force.get(from)!.y += fy
    force.get(to)!.x -= fx; force.get(to)!.y -= fy
  }
  let energy = 0
  for (const id of ids) {
    const point = points.get(id)!, f = force.get(id)!
    if (point.pinned) { point.vx = 0; point.vy = 0; continue }
    f.x += (box.width / 2 - point.x) * GRAVITY
    f.y += (box.height / 2 - point.y) * GRAVITY
    point.vx = (point.vx + f.x) * DAMPING
    point.vy = (point.vy + f.y) * DAMPING
    const speed = Math.hypot(point.vx, point.vy)
    if (speed > MAX_SPEED) { point.vx *= MAX_SPEED / speed; point.vy *= MAX_SPEED / speed }
    point.x = Math.min(box.width - 30, Math.max(30, point.x + point.vx))
    point.y = Math.min(box.height - 30, Math.max(30, point.y + point.vy))
    energy += point.vx * point.vx + point.vy * point.vy
  }
  return energy
}

// Reduced motion: compute the resting layout at once and show it still.
export function settleLayout(points: Map<number, LayoutPoint>, edges: Array<[number, number]>, box: LayoutBox, steps = 300) {
  for (let step = 0; step < steps; step++) {
    if (stepLayout(points, edges, box) < 0.05) break
  }
  for (const point of points.values()) { point.vx = 0; point.vy = 0 }
}
