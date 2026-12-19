// Copyright 2026 amatouhake and Endbot contributors
// SPDX-License-Identifier: Apache-2.0

import {
  DEFAULT_NAVIGATION_TIMEOUT_TICKS,
  NAVIGATION_FINISH_REASONS,
  NavigationJob,
  validNavigationTimeout
} from './navigation.js'

const ACTIONS = new Set(['jump', 'attack', 'use', 'interact'])
// Actions that can aim at a chosen entity instead of the crosshair.
const TARGETED_ACTIONS = new Set(['attack', 'interact'])
const DIRECTIONS = new Set(['forward', 'backward', 'left', 'right'])
// Every continuing-input channel, in the order core/src/endbot_core/operations.json lists them.
export const INPUT_CHANNELS = ['goto', 'move', 'jump', 'attack', 'use', 'interact', 'sprint', 'sneak', 'mine']
export const CONTROLLER_LEASE_TICKS = 200

// One controller lease for the whole runtime. Heartbeats arm and renew it
// together. Each online Bot counts the time since the last renewal in its own
// input ticks, the tick source InputState already has; the first Bot to reach
// the limit expires the shared lease for every Bot.
export class ControllerLease {
  constructor () {
    this.armed = false
    this.revision = 0
    this.expired = false
  }

  heartbeat () {
    this.armed = true
    this.revision += 1
    this.expired = false
    return { leaseTicks: CONTROLLER_LEASE_TICKS }
  }
}

// A supplied-target job ends unless its controller renews it this often, so
// losing the controller cannot leave the Bot waiting for clicks forever.
const SUPPLIED_LEASE_TICKS = 200
// An attack or an entity repeat whose controller checks the line of sight is
// given the IDs in sight (#306 B3). A list this old is no longer trusted, so
// nothing is picked; without a new one for SUPPLIED_LEASE_TICKS the job ends
// like a supplied one.
const SIGHT_FRESH_TICKS = 20
// A repeat that found no target for this long reports itself as waiting.
const WAITING_TICKS = 40

function validTicks (value) {
  return Number.isSafeInteger(value) && value >= 1 && value <= 72_000
}

export class InputState {
  constructor (controllerLease = undefined) {
    this.tick = 0
    this.controllerLease = controllerLease
    this.controllerLeaseRevision = controllerLease?.revision ?? 0
    this.controllerLeaseTicks = 0
    this.controllerLeaseTimedOut = controllerLease?.expired ?? false
    this.actions = new Map()
    this.actionSequence = 0
    this.movement = undefined
    this.movementEndTick = undefined
    this.navigation = undefined
    // Movement, navigation, each action and mining are jobs: they get ids from
    // actionSequence when they start, and the last end of each kind (`move`,
    // `goto`, an action name or `mining`) is kept with its reason so a script can wait for it.
    this.movementJob = undefined
    this.ended = new Map()
    // Server teleports the Bot has acknowledged (handled_teleport). It survives
    // reconnects, so a teleport job waits for the count to reach its number.
    this.teleports = 0
    this.sprint = false
    this.sneak = false
    this.transitions = []
    this.yaw = 0
    this.pitch = 0
  }

  startMiningJob () {
    return ++this.actionSequence
  }

  // A mining end also keeps its state, so a wait can tell a failure from a completion.
  endMiningJob (job, reason, state) {
    if (Number.isSafeInteger(job)) this.ended.set('mining', { job, reason, state })
  }

  // Runtime navigation is a composite input job. `prepare` allocates its
  // public id; job-bearing later modes name that id so a stale planner cannot
  // affect its replacement.
  navigate ({ mode, timeoutTicks, job, waypoints, waypointTolerance, stallTicks, reason } = {}) {
    if (!['prepare', 'route', 'hold', 'finish', 'stop'].includes(mode)) throw new Error(`Unsupported navigation mode: ${mode}`)
    if (mode === 'prepare') return this.#prepareNavigation(timeoutTicks)
    if (mode === 'stop' && job === undefined) return this.endNavigation('stopped')
    if (!Number.isSafeInteger(job)) throw new Error('Navigation job must be an integer')
    if (!this.navigation || this.navigation.job !== job) return false
    switch (mode) {
      case 'route':
        this.navigation.route(waypoints, { waypointTolerance, stallTicks })
        return true
      case 'hold':
        this.navigation.hold()
        return true
      case 'finish':
        if (!NAVIGATION_FINISH_REASONS.has(reason)) throw new Error('Invalid navigation finish reason')
        this.endNavigation(reason)
        return true
      case 'stop':
        this.endNavigation('stopped')
        return true
    }
  }

  #prepareNavigation (timeoutTicks = DEFAULT_NAVIGATION_TIMEOUT_TICKS) {
    if (!validNavigationTimeout(timeoutTicks)) {
      throw new Error(`Navigation timeout must be an integer from 1 to ${DEFAULT_NAVIGATION_TIMEOUT_TICKS} ticks`)
    }
    if (this.sneak) throw new Error('Bot is sneaking; navigation requires walking')
    this.endNavigation('replaced')
    // Preparing is nonmoving: navigation replaces a held directional input
    // instead of layering its own steering over it.
    if (this.movementJob !== undefined) this.#ended('move', this.movementJob, 'replaced')
    this.movement = undefined
    this.movementJob = undefined
    this.movementEndTick = undefined
    const job = ++this.actionSequence
    this.navigation = new NavigationJob(job, this.tick, timeoutTicks)
    return true
  }

  endNavigation (reason) {
    if (!this.navigation) return false
    const job = this.navigation.job
    this.navigation = undefined
    this.#ended('goto', job, reason)
    return true
  }

  // durationTicks (`for`) runs from command acceptance, except a plain held
  // `use continuous`: that legacy timed use starts at its first air use so a
  // deferred press cannot eat the charge. holdTicks presses use for that many
  // transactions per trigger; the session releases it and calls finishHold.
  // `target` ({runtimeId} or {type}) re-aims every trigger at the nearest match.
  // A `{supplied, label}` target is chosen outside the runtime: each trigger
  // marks a click due, and the controller supplies it (a block or an entity)
  // and renews the job's lease while it runs.
  // `count` ends the action after that many triggers took effect: a jump that
  // left the ground, an attack or interaction that reached its target, or a
  // use press that was released. A plain held use is one press with nothing
  // to count, so use takes a count only with interval or hold.
  // `reason` is why a running job of this action ends when this call stops it.
  // `visible` (runtime IDs) makes an entity target, or an attack without a
  // target, a sighted one: each trigger chooses among the IDs its controller
  // last reported as in sight.
  setAction (action, mode = 'once', intervalTicks = undefined, durationTicks = undefined, holdTicks = undefined,
    target = undefined, count = undefined, reason = 'stopped', visible = undefined) {
    if (!ACTIONS.has(action)) throw new Error(`Unsupported action: ${action}`)
    if (action === 'interact' && mode !== 'stop' && target === undefined) {
      throw new Error('Repeated interact needs a target')
    }
    if (target !== undefined && !TARGETED_ACTIONS.has(action)) throw new Error('Only attack and interact take a target')
    if (target?.supplied && (action !== 'interact' || mode === 'once')) {
      throw new Error('A supplied target needs interact with continuous or interval')
    }
    if (visible !== undefined && (mode === 'stop' || target?.supplied ||
        (target === undefined && action !== 'attack'))) {
      throw new Error('Only an entity target or an attack takes a sight list')
    }
    if (count !== undefined && (mode === 'once' || mode === 'stop' ||
        (action === 'use' && mode !== 'interval' && holdTicks === undefined) ||
        !Number.isSafeInteger(count) || count < 1 || count > 72_000)) {
      throw new Error('Count requires continuous or interval (use: interval or hold) and an integer from 1 to 72000')
    }
    if (!['once', 'continuous', 'interval', 'stop'].includes(mode)) throw new Error(`Unsupported action mode: ${mode}`)
    if (durationTicks !== undefined && (mode === 'once' || mode === 'stop' || !validTicks(durationTicks))) {
      throw new Error('Duration requires continuous or interval and an integer from 1 to 72000 ticks')
    }
    if (holdTicks !== undefined && (action !== 'use' || mode === 'stop' || !validTicks(holdTicks))) {
      throw new Error('Hold requires use and an integer from 1 to 72000 ticks')
    }
    if (mode === 'stop') {
      this.#endAction(action, reason)
      return
    }
    let interval = mode === 'continuous' ? 1 : mode === 'once' ? 0 : Number(intervalTicks)
    if (!Number.isSafeInteger(interval) || interval < 0 || interval > 72_000) {
      throw new Error('Action interval must be between 1 and 72000 ticks')
    }
    if (mode === 'interval' && interval < 1) throw new Error('Action interval must be at least one tick')
    if (holdTicks !== undefined) {
      // A release needs its own tick before the next press.
      if (mode === 'continuous') interval = holdTicks + 1
      else if (mode === 'interval' && interval <= holdTicks) throw new Error('Use interval must be longer than hold')
    }
    const legacyTimedUse = durationTicks !== undefined && action === 'use' && mode === 'continuous' &&
      holdTicks === undefined
    this.#endAction(action, 'replaced')
    this.actions.set(action, { mode, interval, nextTick: this.tick + 1, revision: ++this.actionSequence,
      ...(legacyTimedUse ? { durationTicks } : {}),
      ...(durationTicks !== undefined && !legacyTimedUse ? { endTick: this.tick + 1 + durationTicks } : {}),
      ...(holdTicks === undefined ? {} : { holdTicks }),
      ...(target === undefined ? {} : { target: { ...target } }),
      ...(target?.supplied ? { leaseTicks: 0 } : {}),
      ...(visible === undefined ? {} : { sight: { visible: new Set(visible), age: 0 } }),
      ...(count === undefined ? {} : { remaining: count }) })
  }

  // The controller of a sighted entity repeat calls this on every poll with
  // the IDs in sight now; false means that job is no longer the running one.
  renewSight (action, revision, visible) {
    const state = this.actions.get(action)
    if (!state || state.revision !== revision) return false
    if (state.sight) state.sight = { visible: new Set(visible), age: 0 }
    return true
  }

  // The IDs a sighted repeat may choose among now: none once the list is
  // stale. Undefined for a job nobody checks the sight of.
  actionSight (action) {
    return InputState.#sightNow(this.actions.get(action))
  }

  static #sightNow (state) {
    if (!state?.sight) return undefined
    return state.sight.age < SIGHT_FRESH_TICKS ? state.sight.visible : new Set()
  }

  // The controller of a supplied-target job calls this on every poll; false
  // means that job is no longer the running one.
  renewSupplied (action, revision) {
    const state = this.actions.get(action)
    if (!state?.target?.supplied || state.revision !== revision) return false
    state.leaseTicks = 0
    return true
  }

  // Claim the click a supplied-target job is waiting for; false when none is due.
  takeDue (action, revision) {
    const state = this.actions.get(action)
    if (!state?.due || state.revision !== revision) return false
    state.due = false
    return true
  }

  // One trigger found nothing to act on; a later hit clears it.
  missed (action, revision) {
    const state = this.actions.get(action)
    if (state && state.revision === revision && state.missedAt === undefined) state.missedAt = this.tick
  }

  actionTarget (action) { return this.actions.get(action)?.target }

  teleported () { this.teleports += 1 }

  controllerLeaseExpired () { return this.controllerLeaseTimedOut }

  #advanceControllerLease () {
    const lease = this.controllerLease
    if (!lease?.armed) return false
    if (lease.expired) {
      this.controllerLeaseTimedOut = true
      return true
    }
    if (this.controllerLeaseRevision !== lease.revision) {
      this.controllerLeaseRevision = lease.revision
      this.controllerLeaseTicks = 0
      this.controllerLeaseTimedOut = false
    }
    this.controllerLeaseTicks += 1
    if (this.controllerLeaseTicks >= CONTROLLER_LEASE_TICKS) {
      lease.expired = true
      this.controllerLeaseTimedOut = true
    }
    return this.controllerLeaseTimedOut
  }

  #ended (channel, job, reason) { this.ended.set(channel, { job, reason }) }

  #endAction (action, reason) {
    const state = this.actions.get(action)
    if (!state) return
    this.actions.delete(action)
    this.#ended(action, state.revision, reason)
  }

  look () { return { yaw: this.yaw, pitch: this.pitch } }

  stopTargeted (reason = 'dimension changed') {
    for (const [action, state] of this.actions) if (state.target !== undefined) this.#endAction(action, reason)
  }

  // One trigger took effect; a counted action ends at zero.
  countHit (action, revision) {
    const state = this.actions.get(action)
    if (!state || state.revision !== revision) return
    state.missedAt = undefined
    if (state.remaining === undefined) return
    state.remaining -= 1
    if (state.remaining <= 0) this.#endAction(action, 'count reached')
  }

  actionMode (action) {
    return this.actions.get(action)?.mode
  }

  actionRevision (action) { return this.actions.get(action)?.revision }

  holdTicks (action) { return this.actions.get(action)?.holdTicks }

  // Timed uses end with their held item: a legacy timed hold or any hold mode.
  hasTimedUse () {
    const state = this.actions.get('use')
    return state?.durationTicks !== undefined || state?.holdTicks !== undefined
  }

  startTimedUse (revision) {
    const state = this.actions.get('use')
    if (state && state.revision === revision && state.durationTicks !== undefined && state.endTick === undefined) {
      // Called on the first air-use transaction, after step() selected this
      // tick's inputs. Waiting for another transaction must not eat the hold.
      state.endTick = this.tick + state.durationTicks
    }
  }

  // A one-shot hold stays scheduled (but untriggerable) until released, so
  // its revision keeps identifying the press. Repeating holds keep running.
  finishHold (revision) {
    const state = this.actions.get('use')
    if (state?.revision === revision && state.holdTicks !== undefined && state.mode === 'once') {
      this.#endAction('use', 'completed')
    }
  }

  cancelTimedUse (reason = 'canceled') {
    if (this.hasTimedUse()) this.#endAction('use', reason)
  }

  // `reason` is why a running movement job ends when this call stops it.
  setMovement (direction, durationTicks = undefined, reason = 'stopped', expectedJob = undefined) {
    if (durationTicks !== undefined && (direction === 'stop' || !validTicks(durationTicks))) {
      throw new Error('Movement duration requires a direction and an integer from 1 to 72000 ticks')
    }
    if (direction !== 'stop' && !DIRECTIONS.has(direction)) throw new Error(`Unsupported movement direction: ${direction}`)
    if (expectedJob !== undefined && (direction !== 'stop' || !Number.isSafeInteger(expectedJob))) {
      throw new Error('A movement job stop needs direction stop and an integer job')
    }
    if (expectedJob !== undefined && this.movementJob !== expectedJob) return false
    this.endNavigation(direction === 'stop' ? reason : 'replaced')
    if (this.movementJob !== undefined) this.#ended('move', this.movementJob, direction === 'stop' ? reason : 'replaced')
    this.movement = direction === 'stop' ? undefined : direction
    this.movementJob = this.movement ? ++this.actionSequence : undefined
    this.movementEndTick = this.movement && durationTicks !== undefined ? this.tick + 1 + durationTicks : undefined
    return true
  }

  setLook (yaw, pitch) {
    yaw = Number(yaw)
    pitch = Number(pitch)
    if (!Number.isFinite(yaw) || !Number.isFinite(pitch) || pitch < -90 || pitch > 90) {
      throw new Error('Look requires a finite yaw and pitch between -90 and 90')
    }
    this.yaw = ((yaw % 360) + 360) % 360
    this.pitch = pitch
  }

  setFlag (flag, value) {
    if (!['sprint', 'sneak'].includes(flag) || typeof value !== 'boolean') throw new Error('Invalid input flag')
    if (this[flag] === value) return
    this[flag] = value
    this.transitions.push(`${value ? 'start' : 'stop'}_${flag}`)
  }

  stopAll (reason = 'stopped') {
    this.endNavigation(reason)
    for (const action of [...this.actions.keys()]) this.#endAction(action, reason)
    this.setMovement('stop', undefined, reason)
    this.setFlag('sprint', false)
    this.setFlag('sneak', false)
  }

  reset (reason = 'disconnected') {
    this.endNavigation(reason)
    for (const action of [...this.actions.keys()]) this.#endAction(action, reason)
    this.setMovement('stop', undefined, reason)
    this.sprint = false
    this.sneak = false
    this.transitions = []
  }

  #stepNavigation (context) {
    if (!this.navigation) return {}
    if (this.navigation.expired(this.tick)) {
      this.endNavigation('timeout')
      return {}
    }
    const control = this.navigation.step(context)
    if (Number.isFinite(control.yaw)) this.yaw = control.yaw
    return {
      movement: control.forward ? 'forward' : undefined,
      jump: control.jump === true
    }
  }

  step (context) {
    this.tick += 1
    if (this.#advanceControllerLease()) this.stopAll('controller timed out')
    const triggered = []
    // The sight list of each sighted action triggered this tick: a `once`
    // action is over by the time its click is made, so the list goes with it.
    const sights = {}
    if (this.movementEndTick !== undefined && this.tick >= this.movementEndTick) {
      this.setMovement('stop', undefined, 'duration elapsed')
    }
    for (const [action, state] of this.actions) {
      if (state.endTick !== undefined && this.tick >= state.endTick) {
        this.#endAction(action, 'duration elapsed')
        continue
      }
      if (state.target?.supplied && ++state.leaseTicks >= SUPPLIED_LEASE_TICKS) {
        this.#endAction(action, 'controller timed out')
        continue
      }
      if (state.sight && ++state.sight.age >= SUPPLIED_LEASE_TICKS) {
        this.#endAction(action, 'controller timed out')
        continue
      }
      if (this.tick < state.nextTick) continue
      // A supplied target is clicked when its controller answers, not this tick.
      if (state.target?.supplied) state.due = true
      else {
        triggered.push(action)
        if (state.sight) sights[action] = InputState.#sightNow(state)
      }
      if (state.mode === 'once' && state.holdTicks !== undefined) state.nextTick = Infinity
      else if (state.mode === 'once') this.#endAction(action, 'completed')
      else state.nextTick = this.tick + state.interval
    }
    const navigation = this.#stepNavigation(context)
    return {
      tick: this.tick,
      triggered,
      ...(Object.keys(sights).length ? { sights } : {}),
      transitions: this.transitions.splice(0),
      movement: navigation.movement ?? this.movement,
      ...(navigation.jump ? { navigationJump: true } : {}),
      sprint: this.sprint,
      sneak: this.sneak,
      yaw: this.yaw,
      pitch: this.pitch
    }
  }

  snapshot () {
    return {
      movement: this.movement ?? null,
      ...(this.movementJob === undefined ? {} : { movementJob: this.movementJob }),
      ...(this.navigation === undefined ? {} : { navigation: this.navigation.snapshot() }),
      teleports: this.teleports,
      ...(this.movementEndTick === undefined ? {} : { movementRemainingTicks: this.movementEndTick - this.tick - 1 }),
      sprint: this.sprint,
      sneak: this.sneak,
      look: { yaw: this.yaw, pitch: this.pitch },
      ended: Object.fromEntries(this.ended),
      actions: Object.fromEntries([...this.actions].map(([name, state]) => [name, {
        mode: state.mode, job: state.revision, intervalTicks: state.interval || null,
        ...(state.holdTicks === undefined ? {} : { holdTicks: state.holdTicks }),
        ...(state.target === undefined ? {} : { target: state.target }),
        ...(state.remaining === undefined ? {} : { remainingCount: state.remaining }),
        ...(state.due ? { due: true } : {}),
        ...(state.missedAt !== undefined && this.tick - state.missedAt >= WAITING_TICKS ? { waiting: true } : {}),
        ...(state.durationTicks === undefined && state.endTick === undefined ? {} : {
          remainingTicks: state.endTick === undefined ? state.durationTicks : state.endTick - this.tick - 1
        })
      }]))
    }
  }
}
