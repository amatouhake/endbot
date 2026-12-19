// Copyright 2026 amatouhake and Endbot contributors
// SPDX-License-Identifier: Apache-2.0

const MAX_WAYPOINTS = 256
const COORDINATE_LIMIT = 30_000_000
// Bedrock's widest current build envelope. Endbotd clips more closely to the
// dimension before sending a route.
const MIN_Y = -64
const MAX_Y = 320
const TURN_CENTER_TOLERANCE = 0.15
const VERTICAL_TOLERANCE = 0.25
const STEP_JUMP_DISTANCE = 0.85
const STEP_BOUNDARY_DISTANCE = 0.35
const PROGRESS_EPSILON = 0.02

export const DEFAULT_WAYPOINT_TOLERANCE = 0.35
export const DEFAULT_STALL_TICKS = 30
export const DEFAULT_NAVIGATION_TIMEOUT_TICKS = 3600
export const MAX_NAVIGATION_TIMEOUT_TICKS = 3600
export const NAVIGATION_FINISH_REASONS = new Set(['arrived', 'no_path', 'too_far', 'stuck'])

export function validNavigationTimeout (timeoutTicks) {
  return Number.isSafeInteger(timeoutTicks) && timeoutTicks >= 1 && timeoutTicks <= MAX_NAVIGATION_TIMEOUT_TICKS
}

export function validateNavigationRoute (waypoints) {
  if (!Array.isArray(waypoints) || waypoints.length < 1 || waypoints.length > MAX_WAYPOINTS) {
    throw new Error(`Navigation route requires 1 to ${MAX_WAYPOINTS} waypoints`)
  }
  const cells = waypoints.map(waypoint => {
    if (!Array.isArray(waypoint) || waypoint.length !== 3) {
      throw new Error('Navigation waypoints require integer [x, y, z] coordinates')
    }
    const [x, y, z] = waypoint
    if (![x, y, z].every(Number.isSafeInteger)) {
      throw new Error('Navigation waypoints require integer [x, y, z] coordinates')
    }
    if (Math.abs(x) > COORDINATE_LIMIT || Math.abs(z) > COORDINATE_LIMIT) {
      throw new Error('Navigation waypoint x/z coordinates are outside world bounds')
    }
    if (y < MIN_Y || y > MAX_Y) throw new Error(`Navigation waypoint y must be from ${MIN_Y} to ${MAX_Y}`)
    return [x, y, z]
  })
  for (let index = 1; index < cells.length; index++) {
    const dx = cells[index][0] - cells[index - 1][0]
    const dz = cells[index][2] - cells[index - 1][2]
    if ((dx === 0 && dz === 0) || (dx !== 0 && dz !== 0)) {
      throw new Error('Navigation route segments must be cardinal')
    }
  }
  return cells
}

function horizontalDirection (before, after) {
  return [Math.sign(after[0] - before[0]), Math.sign(after[2] - before[2])]
}

function normalizeYaw (yaw) {
  return ((yaw % 360) + 360) % 360
}

// One public goto job. It owns no terrain or collision knowledge: endbotd
// supplies standable cell waypoints, and the session supplies corrected positions.
export class NavigationJob {
  constructor (job, tick, timeoutTicks) {
    this.job = job
    this.createdTick = tick
    this.timeoutTicks = timeoutTicks
    this.phase = 'preparing'
    this.waypoint = 0
    this.waypoints = []
    this.waypointTolerance = DEFAULT_WAYPOINT_TOLERANCE
    this.stallTicks = DEFAULT_STALL_TICKS
    this.held = false
    this.oriented = false
    this.bestDistance = Infinity
    this.ticksWithoutProgress = 0
  }

  expired (tick) {
    return tick - this.createdTick >= this.timeoutTicks
  }

  route (waypoints, { waypointTolerance = DEFAULT_WAYPOINT_TOLERANCE, stallTicks = DEFAULT_STALL_TICKS } = {}) {
    if (!Number.isFinite(waypointTolerance) || waypointTolerance <= 0 || waypointTolerance > 1) {
      throw new Error('Navigation waypoint tolerance must be finite and from 0 to 1')
    }
    if (!Number.isSafeInteger(stallTicks) || stallTicks < 1 || stallTicks > 72_000) {
      throw new Error('Navigation stall ticks must be an integer from 1 to 72000')
    }
    this.waypoints = validateNavigationRoute(waypoints)
    this.waypointTolerance = waypointTolerance
    this.stallTicks = stallTicks
    this.phase = 'walking'
    this.waypoint = 0
    this.held = false
    this.oriented = false
    this.#resetProgress()
  }

  hold () {
    this.held = true
  }

  snapshot () {
    return {
      job: this.job,
      phase: this.phase,
      waypoint: this.waypoint,
      waypoints: this.waypoints.length
    }
  }

  // `feet` is the corrected/predicted standing position before this tick's
  // movement is integrated. The result is an input intent, never a packet.
  step ({ feet, onGround } = {}) {
    if (this.phase !== 'walking' || this.held || !feet) return {}
    if (!this.oriented) this.#orient(feet)

    while (this.#reached(feet)) {
      if (this.waypoint === this.waypoints.length - 1) {
        this.phase = 'confirming'
        return {}
      }
      this.waypoint += 1
      this.#resetProgress()
    }

    const target = this.waypoints[this.waypoint]
    const center = { x: target[0] + 0.5, z: target[2] + 0.5 }
    const dx = center.x - feet.x
    const dz = center.z - feet.z
    const distance = Math.hypot(dx, dz)
    // Horizontal advancement is the steering goal, but a climb or drop is
    // still local progress while its vertical gap closes.
    this.#noteProgress(Math.hypot(distance, target[1] - feet.y))
    if (this.phase !== 'walking') return {}
    return {
      yaw: normalizeYaw(Math.atan2(-dx, dz) * 180 / Math.PI),
      forward: true,
      jump: this.#shouldJump(feet, onGround === true, distance)
    }
  }

  #orient (feet) {
    this.oriented = true
    // Endbotd can send the A* start cell as the first entry. When it does,
    // that cell anchors the first segment but is not a target to walk back to;
    // a stripped route's first entry is in another cell and remains a target.
    if (this.waypoints.length > 1 &&
        Math.floor(feet.x) === this.waypoints[0][0] && Math.floor(feet.z) === this.waypoints[0][2]) {
      this.waypoint = 1
    }
  }

  #resetProgress () {
    this.bestDistance = Infinity
    this.ticksWithoutProgress = 0
  }

  #noteProgress (distance) {
    if (distance < this.bestDistance - PROGRESS_EPSILON) {
      this.bestDistance = distance
      this.ticksWithoutProgress = 0
      return
    }
    this.ticksWithoutProgress += 1
    if (this.ticksWithoutProgress >= this.stallTicks) this.phase = 'stalled'
  }

  #isTurn (index) {
    if (index <= 0 || index >= this.waypoints.length - 1) return false
    const incoming = horizontalDirection(this.waypoints[index - 1], this.waypoints[index])
    const outgoing = horizontalDirection(this.waypoints[index], this.waypoints[index + 1])
    return incoming[0] !== outgoing[0] || incoming[1] !== outgoing[1]
  }

  #reached (feet) {
    const target = this.waypoints[this.waypoint]
    if (!target) return false
    // Waypoints are standing cells. Horizontal closeness alone is not enough
    // on a climb or drop; use the same small vertical tolerance as final
    // authoritative confirmation, so exact block-top floating error is harmless.
    if (Math.abs(feet.y - target[1]) > VERTICAL_TOLERANCE) return false
    const dx = target[0] + 0.5 - feet.x
    const dz = target[2] + 0.5 - feet.z
    if (Math.hypot(dx, dz) > this.waypointTolerance) return false
    if (!this.#isTurn(this.waypoint)) return true
    const outgoing = horizontalDirection(target, this.waypoints[this.waypoint + 1])
    const along = outgoing[0] === 0 ? Math.abs(dz) : Math.abs(dx)
    const lateral = outgoing[0] === 0 ? Math.abs(dx) : Math.abs(dz)
    return along <= this.waypointTolerance && lateral <= Math.min(TURN_CENTER_TOLERANCE, this.waypointTolerance)
  }

  #shouldJump (feet, onGround, distance) {
    if (!onGround) return false
    const before = this.waypoint === 0 ? undefined : this.waypoints[this.waypoint - 1]
    const target = this.waypoints[this.waypoint]
    const rise = target[1] - (before ? before[1] : Math.floor(feet.y))
    if (rise <= 0 || feet.y >= target[1] - VERTICAL_TOLERANCE) return false
    const horizontal = before ? Math.abs(target[0] - before[0]) + Math.abs(target[2] - before[2]) : 0
    // A compressed staircase rises once per horizontal cell. Jump at the next
    // cell boundary rather than only near the far endpoint.
    if (before && rise === horizontal && horizontal > 1) {
      const coordinate = target[0] === before[0] ? 2 : 0
      const axis = coordinate === 0 ? 'x' : 'z'
      const sign = Math.sign(target[coordinate] - before[coordinate])
      const start = before[coordinate] + 0.5
      const traveled = (feet[axis] - start) * sign
      const modulo = ((traveled - 0.5) % 1 + 1) % 1
      return (1 - modulo) % 1 <= STEP_BOUNDARY_DISTANCE
    }
    return distance <= STEP_JUMP_DISTANCE
  }
}
