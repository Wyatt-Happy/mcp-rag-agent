export type Vec3 = { x: number; y: number; z: number }
export type Quat = { w: number; x: number; y: number; z: number }

export type SphereNodeState = {
  id: number
  /** Unit-sphere anchor direction */
  bx: number
  by: number
  bz: number
  /** Spring displacement offset relative to anchor (local sphere coords) */
  ox: number
  oy: number
  oz: number
  /** Spring velocity */
  vx: number
  vy: number
  vz: number
  /** Connected edge count */
  degree: number
  /** Visual radius multiplier based on degree */
  radiusScale: number
}

export type ProjectedPoint = {
  sx: number
  sy: number
  z: number
  scale: number
  /** Normalized depth in [0, 1], 1 is closest to viewer (z = +1) */
  depth: number
}

const GOLDEN_ANGLE = Math.PI * (3 - Math.sqrt(5))

export function normalizeVec(v: Vec3): Vec3 {
  const len = Math.hypot(v.x, v.y, v.z)
  if (len < 1e-8) return { x: 0, y: 0, z: 1 }
  return { x: v.x / len, y: v.y / len, z: v.z / len }
}

export function identityQuat(): Quat {
  return { w: 1, x: 0, y: 0, z: 0 }
}

export function normalizeQuat(q: Quat): Quat {
  const len = Math.hypot(q.w, q.x, q.y, q.z)
  if (len < 1e-8) return identityQuat()
  return { w: q.w / len, x: q.x / len, y: q.y / len, z: q.z / len }
}

export function quatFromAxisAngle(ax: number, ay: number, az: number, angle: number): Quat {
  const len = Math.hypot(ax, ay, az)
  if (len < 1e-8 || Math.abs(angle) < 1e-10) return identityQuat()
  const half = angle * 0.5
  const s = Math.sin(half) / len
  return normalizeQuat({ w: Math.cos(half), x: ax * s, y: ay * s, z: az * s })
}

export function multiplyQuat(a: Quat, b: Quat): Quat {
  return normalizeQuat({
    w: a.w * b.w - a.x * b.x - a.y * b.y - a.z * b.z,
    x: a.w * b.x + a.x * b.w + a.y * b.z - a.z * b.y,
    y: a.w * b.y - a.x * b.z + a.y * b.w + a.z * b.x,
    z: a.w * b.z + a.x * b.y - a.y * b.x + a.z * b.w,
  })
}

export function conjugateQuat(q: Quat): Quat {
  return { w: q.w, x: -q.x, y: -q.y, z: -q.z }
}

export function rotateVecByQuat(v: Vec3, q: Quat): Vec3 {
  const qx = q.x, qy = q.y, qz = q.z, qw = q.w
  const ix = qw * v.x + qy * v.z - qz * v.y
  const iy = qw * v.y + qz * v.x - qx * v.z
  const iz = qw * v.z + qx * v.y - qy * v.x
  const iw = -qx * v.x - qy * v.y - qz * v.z
  return {
    x: ix * qw + iw * -qx + iy * -qz - iz * -qy,
    y: iy * qw + iw * -qy + iz * -qx - ix * -qz,
    z: iz * qw + iw * -qz + ix * -qy - iy * -qx,
  }
}

export function slerpQuat(a: Quat, b: Quat, t: number): Quat {
  const clamped = Math.max(0, Math.min(1, t))
  let bx = b.x, by = b.y, bz = b.z, bw = b.w
  let cos = a.w * bw + a.x * bx + a.y * by + a.z * bz
  if (cos < 0) {
    cos = -cos
    bx = -bx
    by = -by
    bz = -bz
    bw = -bw
  }
  if (cos > 0.9995) {
    return normalizeQuat({
      w: a.w + (bw - a.w) * clamped,
      x: a.x + (bx - a.x) * clamped,
      y: a.y + (by - a.y) * clamped,
      z: a.z + (bz - a.z) * clamped,
    })
  }
  const theta0 = Math.acos(Math.max(-1, Math.min(1, cos)))
  const theta = theta0 * clamped
  const sin0 = Math.sin(theta0)
  const wA = Math.sin(theta0 - theta) / sin0
  const wB = Math.sin(theta) / sin0
  return normalizeQuat({
    w: a.w * wA + bw * wB,
    x: a.x * wA + bx * wB,
    y: a.y * wA + by * wB,
    z: a.z * wA + bz * wB,
  })
}

/**
 * Returns the orientation quaternion that rotates `unitVec` (local sphere coords)
 * directly to the viewer-facing front axis `(0, 0, 1)`.
 */
export function quatAlignToFront(unitVec: Vec3): Quat {
  const v = normalizeVec(unitVec)
  const dot = Math.max(-1, Math.min(1, v.z))
  if (dot > 0.9999) return identityQuat()
  if (dot < -0.9999) return quatFromAxisAngle(0, 1, 0, Math.PI)
  // cross(v, (0, 0, 1)) = (v.y, -v.x, 0)
  const angle = Math.acos(dot)
  return quatFromAxisAngle(v.y, -v.x, 0, angle)
}

function initialSpherePoint(index: number, count: number): Vec3 {
  if (count <= 1) return { x: 0, y: 0, z: 1 }
  if (count === 2) return index === 0 ? normalizeVec({ x: 0.55, y: 0.35, z: 0.76 }) : normalizeVec({ x: -0.55, y: -0.35, z: -0.76 })
  if (count === 3) {
    const preset: Vec3[] = [
      { x: 0, y: 0.74, z: 0.67 },
      { x: -0.78, y: -0.35, z: 0.52 },
      { x: 0.78, y: -0.35, z: -0.52 },
    ]
    return normalizeVec(preset[index]!)
  }
  if (count === 4) {
    const tet: Vec3[] = [
      { x: 1, y: 1, z: 1 },
      { x: -1, y: -1, z: 1 },
      { x: -1, y: 1, z: -1 },
      { x: 1, y: -1, z: -1 },
    ]
    return normalizeVec(tet[index]!)
  }
  const y = 1 - ((2 * index + 1) / count)
  const radius = Math.sqrt(Math.max(0, 1 - y * y))
  const theta = index * GOLDEN_ANGLE
  return normalizeVec({ x: Math.cos(theta) * radius, y, z: Math.sin(theta) * radius })
}

/**
 * Distributes graph nodes onto a true 3D unit sphere using Fibonacci Sphere seeding,
 * preserves previous coordinates on updates, and runs gentle spherical force relaxation.
 */
export function buildSphereNodes(
  ids: number[],
  edges: Array<[number, number]>,
  prev?: Map<number, SphereNodeState>,
): Map<number, SphereNodeState> {
  const uniqueIds = [...new Set(ids)]
  const degreeMap = new Map<number, number>()
  for (const id of uniqueIds) degreeMap.set(id, 0)
  for (const [a, b] of edges) {
    if (a === b) continue
    if (degreeMap.has(a)) degreeMap.set(a, (degreeMap.get(a) || 0) + 1)
    if (degreeMap.has(b)) degreeMap.set(b, (degreeMap.get(b) || 0) + 1)
  }
  const maxDegree = Math.max(1, ...degreeMap.values())

  const out = new Map<number, SphereNodeState>()
  const count = uniqueIds.length
  const freshIndices: number[] = []
  for (let i = 0; i < count; i++) {
    const id = uniqueIds[i]!
    const degree = degreeMap.get(id) || 0
    const radiusScale = 0.92 + Math.min(1, Math.sqrt(degree / maxDegree)) * 0.5
    const old = prev?.get(id)
    if (old) {
      const anchor = normalizeVec({ x: old.bx, y: old.by, z: old.bz })
      out.set(id, {
        id,
        bx: anchor.x,
        by: anchor.y,
        bz: anchor.z,
        ox: old.ox,
        oy: old.oy,
        oz: old.oz,
        vx: old.vx,
        vy: old.vy,
        vz: old.vz,
        degree,
        radiusScale,
      })
    } else {
      const p = initialSpherePoint(i, count)
      out.set(id, {
        id,
        bx: p.x,
        by: p.y,
        bz: p.z,
        ox: 0,
        oy: 0,
        oz: 0,
        vx: 0,
        vy: 0,
        vz: 0,
        degree,
        radiusScale,
      })
      freshIndices.push(i)
    }
  }

  // Run lightweight 3D spherical relaxation so linked nodes cluster on nearby hemispheres
  if (count >= 2 && (freshIndices.length > 0 || !prev || prev.size === 0)) {
    const nodes = uniqueIds.map(id => out.get(id)!)
    const idIndex = new Map<number, number>()
    for (let i = 0; i < nodes.length; i++) idIndex.set(nodes[i]!.id, i)
    const fx = new Float64Array(count)
    const fy = new Float64Array(count)
    const fz = new Float64Array(count)
    const minRepel = Math.max(0.28, Math.min(1.05, Math.sqrt((4 * Math.PI) / count) * 0.72))

    for (let iter = 0; iter < 18; iter++) {
      fx.fill(0)
      fy.fill(0)
      fz.fill(0)

      // Pairwise repulsion on sphere surface
      for (let i = 0; i < count; i++) {
        const a = nodes[i]!
        for (let j = i + 1; j < count; j++) {
          const b = nodes[j]!
          const dx = a.bx - b.bx
          const dy = a.by - b.by
          const dz = a.bz - b.bz
          const distSq = dx * dx + dy * dy + dz * dz + 0.008
          const dist = Math.sqrt(distSq)
          const push = dist < minRepel ? 0.036 / distSq : 0.007 / distSq
          const ux = (dx / dist) * push
          const uy = (dy / dist) * push
          const uz = (dz / dist) * push
          fx[i] += ux; fy[i] += uy; fz[i] += uz
          fx[j] -= ux; fy[j] -= uy; fz[j] -= uz
        }
      }

      // Edge attraction along chord (projected onto tangent plane when re-normalized)
      for (const [sa, sb] of edges) {
        const i = idIndex.get(sa)
        const j = idIndex.get(sb)
        if (i === undefined || j === undefined || i === j) continue
        const a = nodes[i]!, b = nodes[j]!
        const dx = b.bx - a.bx
        const dy = b.by - a.by
        const dz = b.bz - a.bz
        const dist = Math.hypot(dx, dy, dz)
        if (dist > 0.35) {
          const pull = (dist - 0.35) * 0.042
          const ux = (dx / dist) * pull
          const uy = (dy / dist) * pull
          const uz = (dz / dist) * pull
          fx[i] += ux; fy[i] += uy; fz[i] += uz
          fx[j] -= ux; fy[j] -= uy; fz[j] -= uz
        }
      }

      const damping = 0.72 * (1 - iter / 24)
      for (let i = 0; i < count; i++) {
        const n = nodes[i]!
        // Keep existing nodes anchored tightly if only incremental nodes arrived
        const scale = prev && prev.has(n.id) && freshIndices.length < count ? damping * 0.16 : damping
        const nx = n.bx + Math.max(-0.18, Math.min(0.18, fx[i]! * scale))
        const ny = n.by + Math.max(-0.18, Math.min(0.18, fy[i]! * scale))
        const nz = n.bz + Math.max(-0.18, Math.min(0.18, fz[i]! * scale))
        const unit = normalizeVec({ x: nx, y: ny, z: nz })
        n.bx = unit.x
        n.by = unit.y
        n.bz = unit.z
      }
    }
  }

  return out
}

export function nodeLocalPosition(state: SphereNodeState): Vec3 {
  return {
    x: state.bx + state.ox,
    y: state.by + state.oy,
    z: state.bz + state.oz,
  }
}

export function project3D(
  v: Vec3,
  radiusPx: number,
  cx: number,
  cy: number,
  fovFactor = 3.15,
): ProjectedPoint {
  const denom = Math.max(0.65, fovFactor - v.z)
  const scale = fovFactor / denom
  return {
    sx: cx + v.x * radiusPx * scale,
    sy: cy - v.y * radiusPx * scale,
    z: v.z,
    scale,
    depth: Math.max(0, Math.min(1, (v.z + 1.05) / 2.1)),
  }
}

/**
 * Generates a curved 3D arc wrapping cleanly over the sphere between points a and b.
 * Introduces an orthogonal fallback when points are nearly antipodal so curves never collapse.
 */
export function sampleSphereArc(a: Vec3, b: Vec3, segments = 14, lift = 1.045): Vec3[] {
  const la = Math.hypot(a.x, a.y, a.z) || 1
  const lb = Math.hypot(b.x, b.y, b.z) || 1
  const ua: Vec3 = { x: a.x / la, y: a.y / la, z: a.z / la }
  const ub: Vec3 = { x: b.x / lb, y: b.y / lb, z: b.z / lb }
  const dot = Math.max(-1, Math.min(1, ua.x * ub.x + ua.y * ub.y + ua.z * ub.z))
  const angle = Math.acos(dot)
  const baseRadius = (la + lb) * 0.5
  const archBoost = baseRadius * (lift - 1) * Math.min(1.45, Math.max(0.4, angle / 1.45))

  let perp: Vec3 = { x: 0, y: 1, z: 0 }
  if (angle > 2.85) {
    // Nearly antipodal: choose stable orthogonal axis
    const seed = Math.abs(ua.y) < 0.8 ? { x: 0, y: 1, z: 0 } : { x: 1, y: 0, z: 0 }
    perp = normalizeVec({
      x: ua.y * seed.z - ua.z * seed.y,
      y: ua.z * seed.x - ua.x * seed.z,
      z: ua.x * seed.y - ua.y * seed.x,
    })
  }

  const pts: Vec3[] = []
  const sinAngle = Math.sin(angle)
  for (let i = 0; i <= segments; i++) {
    const t = i / segments
    let dir: Vec3
    if (angle < 0.001) {
      dir = ua
    } else if (angle > 2.85) {
      const m = Math.sin(Math.PI * t)
      const c = Math.cos(Math.PI * t)
      dir = normalizeVec({
        x: ua.x * c + perp.x * m,
        y: ua.y * c + perp.y * m,
        z: ua.z * c + perp.z * m,
      })
    } else {
      const wA = Math.sin((1 - t) * angle) / sinAngle
      const wB = Math.sin(t * angle) / sinAngle
      dir = normalizeVec({
        x: ua.x * wA + ub.x * wB,
        y: ua.y * wA + ub.y * wB,
        z: ua.z * wA + ub.z * wB,
      })
    }
    const r = la * (1 - t) + lb * t + Math.sin(Math.PI * t) * archBoost
    pts.push({ x: dir.x * r, y: dir.y * r, z: dir.z * r })
  }
  return pts
}

/**
 * Converts a 2D screen pointer delta into a local 3D sphere displacement vector
 * parallel to the viewer plane.
 */
export function screenDeltaToLocal3D(dx: number, dy: number, radiusPx: number, q: Quat): Vec3 {
  const safeR = Math.max(40, radiusPx)
  const worldDelta: Vec3 = { x: dx / safeR, y: -dy / safeR, z: 0 }
  return rotateVecByQuat(worldDelta, conjugateQuat(q))
}

/**
 * Damped spring relaxation returning pulled nodes smoothly onto the unit sphere surface.
 * Returns true while any node still has noticeable offset or velocity.
 */
export function stepNodeSprings(
  states: Iterable<SphereNodeState>,
  draggingId: number | null,
  dt: number,
): boolean {
  const h = Math.min(0.05, Math.max(0.001, dt))
  const stiffness = 135
  const damping = 14.5
  let moving = false
  for (const s of states) {
    if (s.id === draggingId) continue
    const ax = -stiffness * s.ox - damping * s.vx
    const ay = -stiffness * s.oy - damping * s.vy
    const az = -stiffness * s.oz - damping * s.vz
    s.vx += ax * h
    s.vy += ay * h
    s.vz += az * h
    s.ox += s.vx * h
    s.oy += s.vy * h
    s.oz += s.vz * h
    if (Math.abs(s.ox) + Math.abs(s.oy) + Math.abs(s.oz) + Math.abs(s.vx) + Math.abs(s.vy) + Math.abs(s.vz) < 0.0007) {
      s.ox = 0; s.oy = 0; s.oz = 0
      s.vx = 0; s.vy = 0; s.vz = 0
    } else {
      moving = true
    }
  }
  return moving
}
