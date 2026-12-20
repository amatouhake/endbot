// Copyright 2026 amatouhake and Endbot contributors
// SPDX-License-Identifier: Apache-2.0

import { EventEmitter } from 'node:events'

import { ControllerLease, InputState } from './actions.js'
import { checkVisit } from './containers.js'
import { checkCraft } from './crafting.js'
import { botChunkRadius } from './config.js'
import { ProfileError, validateBotName } from './profile-store.js'

const ACTIVE_STATES = new Set(['connecting', 'online', 'reconnecting'])
// The most one `entities ... limit <n>` may ask for.
const ENTITY_LIST_MAX = 64
// Slack on top of Endstone's connection-throttle: BDS sees the transport when
// ICE finishes, not when the attempt starts, and ICE takes a variable 0.5-2+ s.
// Anchoring on the previous transport-up (not the previous start) plus this
// margin keeps refused attempts — each of which would reset BDS's timer — rare.
const LOGIN_GATE_MARGIN_MS = 1000

function entitySelector ({ runtimeId, type } = {}) {
  if (runtimeId !== undefined && !(typeof runtimeId === 'string' && /^\d{1,19}$/.test(runtimeId))) {
    throw new Error('Invalid entity ID')
  }
  if (type !== undefined && !(typeof type === 'string' && /^(?:minecraft:)?[a-z0-9_./-]+$/.test(type))) {
    throw new Error('Invalid entity type')
  }
  if (runtimeId !== undefined && type !== undefined) throw new Error('Choose an entity ID or a type, not both')
  return { runtimeId, type }
}

// The runtime IDs a controller found in a Bot's line of sight (#306 B3).
const SIGHT_LIST_MAX = 1024
function sightList (visible) {
  if (visible === undefined) return undefined
  if (!Array.isArray(visible) || visible.length > SIGHT_LIST_MAX ||
      visible.some(id => !(typeof id === 'string' && /^\d{1,19}$/.test(id)))) {
    throw new Error('Invalid sight list')
  }
  return visible
}

// A target the controller resolves per click; the label is only what status shows.
function suppliedTarget ({ label } = {}) {
  if (typeof label !== 'string' || label.length < 1 || label.length > 96 || /[\x00-\x1f]/.test(label)) {
    throw new Error('Invalid supplied target label')
  }
  return { supplied: true, label }
}

export class BotLifecycle extends EventEmitter {
  constructor ({ store, sessionFactory, chunkRadius, reconnect = {}, timers = globalThis,
    connectionThrottleMs = 0, clock = () => Date.now() }) {
    super()
    this.store = store
    this.sessionFactory = sessionFactory
    this.timers = timers
    if (!Number.isSafeInteger(connectionThrottleMs) || connectionThrottleMs < 0) {
      throw new Error('connectionThrottleMs must be a non-negative integer of milliseconds')
    }
    this.connectionThrottleMs = connectionThrottleMs
    this.clock = clock
    // The login gate: every Bot appears to BDS under this PC's LAN address, so
    // Endstone's per-address throttle sees them as one source. Attempts pass
    // one at a time from "started" to "transport up or attempt ended", and the
    // next may start only at anchor + throttle + margin. `loginAnchorAt` is
    // the previous attempt's transport-up time, or its end time when the
    // transport never came up (a refusal can still reset BDS's timer).
    this.loginAnchorAt = Number.NEGATIVE_INFINITY
    this.loginInFlight = undefined
    this.loginQueue = []
    this.loginGateTimer = undefined
    this.defaultChunkRadius = botChunkRadius(chunkRadius)
    this.reconnect = {
      initialDelayMs: reconnect.initialDelayMs ?? 1000,
      maximumDelayMs: reconnect.maximumDelayMs ?? 30_000,
      maximumAttempts: reconnect.maximumAttempts ?? 8,
      // The attempts start again only after a Bot has stayed online this long (#306 Q-B3j). Counted from the
      // login, a Bot that fell out a moment after each one joined and left without end.
      stableAfterMs: reconnect.stableAfterMs ?? 30_000,
      sessionReplacementDelayMs: reconnect.sessionReplacementDelayMs ?? 1000,
      // BDS is starting: on loopback a try costs next to nothing, and every second here is a second the Bot is away.
      notReadyDelayMs: reconnect.notReadyDelayMs ?? 2000,
      // A BDS that is taking this long has a problem: the ordinary attempts then decide.
      notReadyLimitMs: reconnect.notReadyLimitMs ?? 300_000
    }
    this.sessions = new Map()
    this.generations = new Map()
    this.transitions = new Map()
    this.controllerLease = new ControllerLease()
    this.closing = false
  }

  async start () {
    for (const profile of this.store.list()) {
      if (!profile.desiredOnline) continue
      const generation = this.#invalidate(profile.identityId)
      this.#resetRetryBudget(profile.identityId)
      void this.#connect(profile, true, generation)
    }
  }

  async close () {
    this.closing = true
    if (this.loginGateTimer !== undefined) {
      this.timers.clearTimeout(this.loginGateTimer)
      this.loginGateTimer = undefined
    }
    for (const profile of this.store.list()) this.#invalidate(profile.identityId)
    // Whatever is still queued resolved as invalid during the invalidations,
    // except behind an in-flight attempt; that attempt's own end flushes them.
    await Promise.allSettled(this.transitions.values())
    const pending = []
    for (const state of this.sessions.values()) {
      if (state.timer) this.timers.clearTimeout(state.timer)
      if (state.session) pending.push(Promise.resolve(state.session.disconnect('runtime shutdown')))
    }
    this.sessions.clear()
    await Promise.allSettled(pending)
  }

  list () { return this.store.list().map(profile => this.#status(profile)) }

  // Names and states only: what Group, list and menu callers need, a fraction of the size of `list`.
  profiles () {
    return this.store.list().map(profile => ({
      identityId: profile.identityId,
      name: profile.name,
      desiredState: profile.desiredOnline ? 'online' : 'offline',
      connectionState: (this.sessions.get(profile.identityId) ?? { state: 'offline' }).state
    }))
  }

  status (name) {
    const profile = this.store.getByName(name)
    if (!profile) throw new ProfileError('not_found', `Bot ${name} does not exist`)
    return this.#status(profile)
  }

  identityOf (name) {
    const profile = this.store.getByName(name)
    if (!profile) throw new ProfileError('not_found', `Bot ${name} does not exist`)
    return profile.identityId
  }

  heartbeat () {
    return this.controllerLease.heartbeat()
  }

  async spawn (name) {
    let profile = this.store.getByName(name)
    let created = false
    if (!profile) {
      profile = this.store.create(name)
      created = true
    }
    const current = this.sessions.get(profile.identityId)
    if (profile.desiredOnline && current && ACTIVE_STATES.has(current.state)) {
      return { ...this.#status(profile), created, alreadyOnline: true }
    }
    profile = this.store.update(profile.identityId, { desiredOnline: true })
    const generation = this.#invalidate(profile.identityId)
    return this.#serialize(profile.identityId, async () => {
      const currentProfile = this.store.getById(profile.identityId)
      if (!this.#mayConnect(currentProfile, generation)) {
        return { ...this.#status(currentProfile), created, alreadyOnline: false }
      }
      if (!await this.#prepareConnect(currentProfile, generation, 'spawn session replacement')) {
        return { ...this.#status(this.store.getById(profile.identityId)), created, alreadyOnline: false }
      }
      this.#resetRetryBudget(profile.identityId)
      const readyProfile = this.store.getById(profile.identityId)
      void this.#connect(readyProfile, false, generation)
      return { ...this.#status(readyProfile), created, alreadyOnline: false }
    })
  }

  async resume (name) {
    let profile = this.#require(name)
    const current = this.sessions.get(profile.identityId)
    if (profile.desiredOnline && current && ACTIVE_STATES.has(current.state)) return { ...this.#status(profile), alreadyOnline: true }
    profile = this.store.update(profile.identityId, { desiredOnline: true })
    const generation = this.#invalidate(profile.identityId)
    return this.#serialize(profile.identityId, async () => {
      const currentProfile = this.store.getById(profile.identityId)
      if (!this.#mayConnect(currentProfile, generation)) {
        return { ...this.#status(currentProfile), alreadyOnline: false }
      }
      if (!await this.#prepareConnect(currentProfile, generation, 'resume session replacement')) {
        return { ...this.#status(this.store.getById(profile.identityId)), alreadyOnline: false }
      }
      this.#resetRetryBudget(profile.identityId)
      const readyProfile = this.store.getById(profile.identityId)
      void this.#connect(readyProfile, false, generation)
      return { ...this.#status(readyProfile), alreadyOnline: false }
    })
  }

  async reconnectBot (name) {
    const profile = this.#require(name)
    if (!profile.desiredOnline) throw new ProfileError('offline', `Bot ${profile.name} is intentionally offline`)
    const generation = this.#invalidate(profile.identityId)
    return this.#serialize(profile.identityId, async () => {
      const currentProfile = this.store.getById(profile.identityId)
      if (!this.#mayConnect(currentProfile, generation)) return this.#status(currentProfile)
      this.#resetRetryBudget(profile.identityId)
      await this.#endCurrent(profile.identityId, 'explicit reconnect', generation)
      if (!this.#mayConnect(this.store.getById(profile.identityId), generation)) {
        return this.#status(this.store.getById(profile.identityId))
      }
      await this.#replacementDelay()
      const replacementProfile = this.store.getById(profile.identityId)
      if (this.#mayConnect(replacementProfile, generation)) {
        void this.#connect(replacementProfile, true, generation)
      }
      return this.#status(replacementProfile)
    })
  }

  async despawn (name) {
    let profile = this.#require(name)
    profile = this.store.update(profile.identityId, { desiredOnline: false })
    const generation = this.#invalidate(profile.identityId)
    return this.#serialize(profile.identityId, async () => {
      await this.#endCurrent(profile.identityId, 'intentional despawn', generation)
      const currentProfile = this.store.getById(profile.identityId)
      if (this.generations.get(profile.identityId) === generation && currentProfile && !currentProfile.desiredOnline) {
        this.sessions.set(profile.identityId, this.#newState('offline', this.sessions.get(profile.identityId)))
      }
      return this.#status(currentProfile)
    })
  }

  async forget (name) {
    const profile = this.#require(name)
    return this.#serialize(profile.identityId, async () => {
      const currentProfile = this.store.getById(profile.identityId)
      const state = this.sessions.get(profile.identityId)
      if (!currentProfile) throw new ProfileError('not_found', `Bot ${name} does not exist`)
      if (currentProfile.desiredOnline || state?.session || state?.timer || (state && ACTIVE_STATES.has(state.state))) {
        throw new ProfileError('online', `Despawn ${currentProfile.name} before forgetting it`)
      }
      this.#invalidate(profile.identityId)
      this.sessions.delete(profile.identityId)
      this.store.remove(profile.identityId)
      return { name: currentProfile.name, identityId: currentProfile.identityId, forgotten: true }
    })
  }

  async rename (name, newName) {
    const profile = this.#require(name)
    validateBotName(newName)
    const collision = this.store.getByName(newName)
    if (collision && collision.identityId !== profile.identityId) {
      throw new ProfileError('name_conflict', `A Bot named ${newName} already exists`)
    }
    const wasOnline = profile.desiredOnline
    const generation = this.#invalidate(profile.identityId)
    return this.#serialize(profile.identityId, async () => {
      if (wasOnline) {
        await this.#endCurrent(profile.identityId, 'rename reconnect', generation)
        if (this.#mayConnect(this.store.getById(profile.identityId), generation)) {
          await this.#replacementDelay()
        }
      }
      let renamed
      try {
        renamed = this.store.update(profile.identityId, { name: newName })
      } catch (error) {
        // An online rename closes the old transport before committing the new
        // login name. If persistence loses a race or fails, keep the persisted
        // desired-online intent operational under whichever profile remains.
        const persisted = this.store.getById(profile.identityId)
        if (wasOnline && this.#mayConnect(persisted, generation) && !this.sessions.get(profile.identityId)?.session) {
          this.#resetRetryBudget(profile.identityId)
          void this.#connect(persisted, true, generation)
        }
        throw error
      }
      if (wasOnline && this.#mayConnect(renamed, generation)) {
        this.#resetRetryBudget(profile.identityId)
        void this.#connect(renamed, true, generation)
      }
      return this.#status(renamed)
    })
  }

  move (name, direction, durationTicks, job) {
    const { profile, state } = direction === 'stop' ? this.#requireOnline(name) : this.#requireIdle(name)
    if (state.inputs.setMovement(direction, durationTicks, 'stopped', job) !== false) {
      state.session.applyInputs(state.inputs)
    }
    return this.#status(profile)
  }

  navigate (name, parameters = {}) {
    const { profile, state } = this.#requireOnline(name)
    if (parameters.mode === 'prepare') {
      if (state.session.usingContainer || state.session.hasOpenWindow()) {
        throw Object.assign(new Error('Bot is using a container'), { code: 'busy' })
      }
      if (state.session.vehicleStatus?.()) throw new Error('Bot is riding a vehicle; navigation requires walking')
    }
    const current = state.inputs.navigate(parameters)
    state.session.applyInputs(state.inputs)
    return { ...this.#status(profile), current }
  }

  look (name, yaw, pitch) {
    const { profile, state } = this.#requireOnline(name)
    state.inputs.setLook(yaw, pitch)
    state.session.applyInputs(state.inputs)
    return this.#status(profile)
  }

  // `visible` starts an entity repeat, or an attack without a target, as a sighted one, with its first sight list.
  action (name, action, mode, intervalTicks, durationTicks, holdTicks, target = undefined, count = undefined,
    visible = undefined) {
    const selector = target === undefined ? undefined : target?.supplied === true ? suppliedTarget(target) : entitySelector(target)
    const sight = sightList(visible)
    const { profile, state } = mode === 'stop' ? this.#requireOnline(name) : this.#requireIdle(name)
    state.inputs.setAction(action, mode, intervalTicks, durationTicks, holdTicks,
      selector && Object.fromEntries(Object.entries(selector).filter(([, value]) => value !== undefined)), count,
      undefined, sight)
    state.session.applyInputs(state.inputs)
    return this.#status(profile)
  }

  flag (name, flag, value) {
    const { profile, state } = this.#requireOnline(name)
    state.inputs.setFlag(flag, value)
    state.session.applyInputs(state.inputs)
    return this.#status(profile)
  }

  hotbar (name, slot) {
    const { profile, state } = slot === undefined ? this.#requireOnline(name) : this.#requireIdle(name)
    if (slot !== undefined) state.session.selectHotbar(slot - 1)
    return { ...this.#status(profile), selectedHotbarSlot: state.session.selectedHotbarSlot() + 1 }
  }

  async radius (name, value) {
    const profile = this.#require(name)
    if (value === undefined) return this.#status(profile)
    const override = value === 'default' ? undefined : botChunkRadius(value)
    return this.#serialize(profile.identityId, () => {
      // Persist first: failed storage must not silently change the live Bot.
      const updated = this.store.update(profile.identityId, { chunkRadius: override })
      const state = this.sessions.get(profile.identityId)
      state?.session?.setChunkRadius(override ?? this.defaultChunkRadius)
      return this.#status(updated)
    })
  }

  interact (name, interaction) {
    const { profile, state } = this.#requireIdle(name)
    state.session.interactBlock(interaction)
    return this.#status(profile)
  }

  // The controller of a supplied-target interact job renews its lease here on
  // every poll and passes the click the job waits for: a resolved block, or an
  // entity under the crosshair. `current` is false once that job has ended.
  supply (name, { job, block, entity } = {}) {
    if (!Number.isSafeInteger(job)) throw new Error('Invalid job')
    if (block !== undefined && entity !== undefined) throw new Error('Supply a block or an entity, not both')
    const { profile, state } = this.#requireOnline(name)
    const current = state.inputs.renewSupplied('interact', job)
    if (current && block !== undefined) state.session.interactBlock({ ...block, job })
    if (current && entity !== undefined) {
      state.session.interactEntity({ ...entitySelector({ runtimeId: entity.runtimeId }), job })
    }
    if (current && (block !== undefined || entity !== undefined)) state.session.applyInputs(state.inputs)
    return { ...this.#status(profile), current }
  }

  // The controller of a sighted entity repeat reports here, on every poll, the
  // entities in the Bot's line of sight now. `current` is false once that job
  // has ended.
  sight (name, { action, job, visible } = {}) {
    if (action !== 'attack' && action !== 'interact') throw new Error('Invalid action')
    if (!Number.isSafeInteger(job)) throw new Error('Invalid job')
    const list = sightList(visible)
    if (list === undefined) throw new Error('Invalid sight list')
    const { profile, state } = this.#requireOnline(name)
    const current = state.inputs.renewSight(action, job, list)
    return { ...this.#status(profile), current }
  }

  // `limit` is how many to list, nearest first; without it the session's own default applies.
  entities (name, selector = {}, limit) {
    const filter = entitySelector(selector)
    if (limit !== undefined && !(Number.isInteger(limit) && limit >= 1 && limit <= ENTITY_LIST_MAX)) {
      throw new Error(`Entity list limit must be from 1 to ${ENTITY_LIST_MAX}`)
    }
    const { profile, state } = this.#requireOnline(name)
    const entities = state.session.nearbyEntities(limit === undefined ? filter : { ...filter, limit })
    return { ...this.#status(profile), entities }
  }

  // `visible` is the controller's sight list: with it an entity behind a block is refused as `blocked`.
  interactEntity (name, selector = {}, visible = undefined) {
    const { runtimeId, type } = entitySelector(selector)
    const sight = sightList(visible)
    const { profile, state } = this.#requireIdle(name)
    return { ...this.#status(profile),
      entity: state.session.interactEntity({ runtimeId, type, ...(sight && { visible: new Set(sight) }) }) }
  }

  attackEntity (name, selector = {}, visible = undefined) {
    const { runtimeId, type } = entitySelector(selector)
    const sight = sightList(visible)
    const { profile, state } = this.#requireIdle(name)
    return { ...this.#status(profile),
      entity: state.session.attackEntity({ runtimeId, type, ...(sight && { visible: new Set(sight) }) }) }
  }

  dismount (name, exit = undefined) {
    if (exit !== undefined && !(exit && typeof exit === 'object' && ['x', 'y', 'z'].every(axis => Number.isFinite(exit[axis])))) {
      throw new Error('Invalid dismount exit')
    }
    const { profile, state } = this.#requireIdle(name)
    const position = exit && { x: exit.x, y: exit.y, z: exit.z }
    return { ...this.#status(profile), vehicle: state.session.dismount(position) }
  }

  mine (name, parameters) {
    const { profile, state } = parameters.mode === 'stop' ? this.#requireOnline(name) : this.#requireIdle(name)
    if (parameters.mode === 'stop') {
      if (parameters.loopId === undefined || state.session.miningStatus()?.loopId === parameters.loopId) state.session.stopMining()
    } else if (parameters.mode === 'continue') {
      // A canceled/replaced session cannot be restarted by a delayed target.
      // Sight loops keep their direction; a block-type loop turns to each block.
      const { turn, ...target } = parameters
      if (turn && target.blockPosition !== undefined && Number.isFinite(target.yaw) && Number.isFinite(target.pitch)) {
        state.inputs.setLook(target.yaw, target.pitch)
        state.session.applyInputs(state.inputs)
      }
      state.session.continueMining(target)
    } else {
      if (parameters.mode !== undefined && parameters.mode !== 'start') throw new Error('Invalid destroy mode')
      if ((parameters.yaw !== undefined || parameters.pitch !== undefined) &&
          (!Number.isFinite(parameters.yaw) || !Number.isFinite(parameters.pitch) || Math.abs(parameters.pitch) > 90)) {
        throw new Error('Invalid destroy look direction')
      }
      if (parameters.mode === 'start') state.session.startMiningLoop(parameters.durationTicks, parameters.blockCount)
      else state.session.startMining(parameters)
      state.inputs.setAction('attack', 'stop', undefined, undefined, undefined, undefined, undefined, 'mining started')
      state.inputs.setAction('use', 'stop', undefined, undefined, undefined, undefined, undefined, 'mining started')
      // A repeating interact turns the Bot and uses its hand, like attack and use.
      state.inputs.setAction('interact', 'stop', undefined, undefined, undefined, undefined, undefined, 'mining started')
      state.inputs.setMovement('stop', undefined, 'mining started')
      if (parameters.yaw !== undefined && parameters.pitch !== undefined) state.inputs.setLook(parameters.yaw, parameters.pitch)
      state.session.applyInputs(state.inputs)
    }
    return this.#status(profile)
  }

  // Open a container, move items when `move` asks for it, and close it. A player can do nothing else meanwhile,
  // so whatever the Bot was doing stops, as it does for `destroy`.
  async container (name, { blockPosition, blockRuntimeId, face, blockName, move } = {}) {
    const { profile, state } = this.#requireIdle(name)
    // A sneaking player places a block against the container instead of opening it.
    if (state.inputs.sneak) throw new Error('Bot is sneaking; sneak off opens containers')
    // A refused request must leave what the Bot is doing alone.
    checkVisit(blockName, move)
    this.#stopForWindow(state)
    const container = await state.session.visitContainer({ blockPosition, blockRuntimeId, face, blockName, move })
    return { ...this.#status(profile), container }
  }

  // A read-only recipe lookup: even a Bot with a window open can answer it, since nothing in the world is used.
  recipe (name, item) {
    const { profile, state } = this.#requireOnline(name)
    return { ...this.#status(profile), recipe: state.session.recipe(item) }
  }

  // Without a block the Bot crafts in its own 2x2 grid; with one, at that crafting table.
  async craft (name, { item, count, with: ingredient, blockPosition, blockRuntimeId, face, blockName } = {}) {
    const { profile, state } = this.#requireIdle(name)
    if (blockName !== undefined && state.inputs.sneak) throw new Error('Bot is sneaking; sneak off opens containers')
    checkCraft({ item, count, with: ingredient }, blockName)
    this.#stopForWindow(state)
    const craft = await state.session.craft({ item, count, with: ingredient, blockPosition, blockRuntimeId, face, blockName })
    return { ...this.#status(profile), craft }
  }

  // A player with a window open neither walks nor uses items.
  #stopForWindow (state) {
    const reason = 'container opened'
    for (const action of ['jump', 'attack', 'use', 'interact']) {
      state.inputs.setAction(action, 'stop', undefined, undefined, undefined, undefined, undefined, reason)
    }
    state.inputs.setMovement('stop', undefined, reason)
    state.session.stopMining(reason)
    state.session.applyInputs(state.inputs)
  }


  swap (name, a, b) {
    if (![a, b].every(slot => Number.isSafeInteger(slot) && slot >= 1 && slot <= 36)) throw new Error('Inventory slots must be from 1 to 36')
    const { profile, state } = this.#requireIdle(name)
    return { ...this.#status(profile), ...state.session.swap(a, b) }
  }

  hold (name, item) {
    if (typeof item !== 'string' || !/^(?:minecraft:)?[a-z0-9_./-]+$/.test(item)) throw new Error('Invalid hold item identifier')
    const { profile, state } = this.#requireIdle(name)
    return { ...this.#status(profile), ...state.session.hold(item) }
  }

  drop (name, options = {}) {
    const { profile, state } = this.#requireIdle(name)
    const result = state.session.drop(typeof options === 'boolean' ? { stack: options } : options)
    return { ...this.#status(profile), ...result }
  }

  stop (name) {
    const profile = this.#require(name)
    const state = this.sessions.get(profile.identityId)
    if (!state) throw new ProfileError('not_online', `Bot ${profile.name} has no active session`)
    state.inputs.stopAll()
    state.session?.stopMining?.()
    state.session?.cancelContainer?.('stopped')
    state.session?.applyInputs(state.inputs)
    return this.#status(profile)
  }

  #require (name) {
    const profile = this.store.getByName(name)
    if (!profile) throw new ProfileError('not_found', `Bot ${name} does not exist`)
    return profile
  }

  #requireOnline (name) {
    const profile = this.#require(name)
    const state = this.sessions.get(profile.identityId)
    if (!state || state.state !== 'online') throw new ProfileError('not_online', `Bot ${profile.name} is not online`)
    return { profile, state }
  }

  // While a container is open the Bot's hands are in it: another action would renumber the stacks being moved.
  #requireIdle (name) {
    const online = this.#requireOnline(name)
    if (online.state.session.usingContainer) {
      throw Object.assign(new Error('Bot is using a container'), { code: 'busy' })
    }
    return online
  }

  #newState (state, previous = {}) {
    return {
      state,
      session: previous.session,
      inputs: previous.inputs ?? new InputState(this.controllerLease),
      reconnectAttempt: previous.reconnectAttempt ?? 0,
      waitingForBdsSince: previous.waitingForBdsSince,
      nextReconnectAt: previous.nextReconnectAt ?? null,
      lastError: previous.lastError ?? null,
      timer: previous.timer,
      handledGeneration: previous.handledGeneration
    }
  }

  #serialize (identityId, operation) {
    const previous = this.transitions.get(identityId) ?? Promise.resolve()
    const result = previous.then(operation)
    const tail = result.catch(() => {}).finally(() => {
      if (this.transitions.get(identityId) === tail) this.transitions.delete(identityId)
    })
    this.transitions.set(identityId, tail)
    return result
  }

  #invalidate (identityId) {
    const generation = (this.generations.get(identityId) ?? 0) + 1
    this.generations.set(identityId, generation)
    const state = this.sessions.get(identityId)
    if (state?.timer) {
      this.timers.clearTimeout(state.timer)
      state.timer = undefined
      state.nextReconnectAt = null
    }
    // A queued login attempt for the old generation is now invalid: drop it
    // from the head of the gate instead of letting it wait out the spacing.
    this.#pumpLoginGate()
    return generation
  }

  #mayConnect (profile, generation) {
    return !this.closing && profile !== undefined && profile.desiredOnline && this.generations.get(profile.identityId) === generation
  }

  #resetRetryBudget (identityId) {
    const state = this.sessions.get(identityId)
    if (!state) return
    state.reconnectAttempt = 0
    state.nextReconnectAt = null
    state.lastError = null
  }

  async #prepareConnect (profile, generation, reason) {
    if (!this.sessions.get(profile.identityId)?.session) return true
    await this.#endCurrent(profile.identityId, reason, generation)
    if (!this.#mayConnect(this.store.getById(profile.identityId), generation)) return false
    await this.#replacementDelay()
    return this.#mayConnect(this.store.getById(profile.identityId), generation)
  }

  #status (profile) {
    const state = this.sessions.get(profile.identityId) ?? this.#newState('offline')
    return {
      identityId: profile.identityId,
      name: profile.name,
      desiredState: profile.desiredOnline ? 'online' : 'offline',
      connectionState: state.state,
      selectedHotbarSlot: state.state === 'online' && state.session?.selectedHotbarSlot ? state.session.selectedHotbarSlot() + 1 : null,
      reconnectAttempt: this.#attempts(state),
      nextReconnectAt: state.nextReconnectAt,
      queuedForLogin: state.queuedForLogin === true,
      lastError: state.lastError,
      chunkRadius: profile.chunkRadius ?? this.defaultChunkRadius,
      chunkRadiusSource: profile.chunkRadius === undefined ? 'default' : 'bot',
      serverChunkRadius: state.state === 'online' ? state.session?.serverChunkRadius ?? null : null,
      inputs: state.inputs.snapshot(),
      mining: state.session?.miningStatus?.() ?? null,
      vehicle: state.state === 'online' ? state.session?.vehicleStatus?.() ?? null : null,
      vitals: state.state === 'online' ? state.session?.vitals?.() ?? null : null
    }
  }

  async #connect (profile, reconnecting, generation) {
    if (!this.#mayConnect(profile, generation)) return
    const previous = this.sessions.get(profile.identityId)
    if (previous?.session) {
      previous.state = 'failed'
      previous.lastError = 'Refusing to open a replacement before the previous session closes'
      this.sessions.set(profile.identityId, previous)
      this.emit('state', this.#status(profile))
      return
    }
    const state = this.#newState(reconnecting ? 'reconnecting' : 'connecting', previous ?? {})
    state.timer = undefined
    state.nextReconnectAt = null
    state.handledGeneration = undefined
    this.sessions.set(profile.identityId, state)
    // With the gate on, the attempt waits its turn in the ordinary
    // connecting/reconnecting state; queuedForLogin only marks why it waits.
    state.queuedForLogin = this.connectionThrottleMs > 0
    this.emit('state', this.#status(profile))
    let loginTurn
    if (this.connectionThrottleMs > 0) {
      loginTurn = await this.#acquireLoginTurn(profile.identityId, generation)
      state.queuedForLogin = false
      const currentProfile = this.store.getById(profile.identityId)
      if (loginTurn === null || !this.#mayConnect(currentProfile, generation)) {
        // Invalidated while queued, or between grant and connect. A granted
        // turn ends here and anchors the next attempt on its end.
        if (loginTurn) this.#releaseLoginTurn(loginTurn)
        return
      }
      // The profile may have changed while queued (a rename or radius
      // change); the attempt logs in with what the store says now.
      profile = currentProfile
    }
    let loggedIn = false
    try {
      const session = this.sessionFactory(profile)
      state.session = session
      if (loginTurn) session.once('transportUp', () => this.#noteTransportUp(loginTurn))
      session.once('close', error => this.#disconnected(profile.identityId, generation, session, error))
      await session.connect()
      loggedIn = true
      const currentProfile = this.store.getById(profile.identityId)
      if (!this.#mayConnect(currentProfile, generation) || this.sessions.get(profile.identityId)?.session !== session) {
        try { await session.disconnect('superseded session') } catch {}
        return
      }
      // Before the attempt counts as a success: a login that fails here every time must use up the attempts.
      session.applyInputs(state.inputs)
      state.state = 'online'
      state.onlineSince = Date.now()
      state.waitingForBdsSince = undefined
      state.lastError = null
      this.emit('state', this.#status(currentProfile))
    } catch (error) {
      // A connect that fails has closed its transport. An error after the login has not: the session is closed
      // first, or the next attempt would join beside it under a second name.
      if (loggedIn && state.session && this.sessions.get(profile.identityId) === state) {
        try {
          await state.session.disconnect('Endbot session error')
        } catch (closeError) {
          state.state = 'failed'
          state.lastError = `Failed to close session: ${String(closeError.message ?? closeError)}`
          this.emit('state', this.#status(profile))
          return
        }
      }
      this.#disconnected(profile.identityId, generation, state.session, error)
    } finally {
      // Ends the turn if transport-up did not end it already: the anchor is
      // then the attempt's end — a refused transport may still have reset
      // BDS's per-address timer.
      if (loginTurn) this.#releaseLoginTurn(loginTurn)
    }
  }

  // FIFO single-file wait for a login attempt's turn. Resolves the turn
  // object, or null when the attempt went stale in the queue (the Bot was
  // set offline, forgotten or renamed, the generation changed, or the
  // runtime is closing); queue time is never a failed attempt.
  #acquireLoginTurn (identityId, generation) {
    return new Promise(resolve => {
      this.loginQueue.push({
        resolve,
        valid: () => this.#mayConnect(this.store.getById(identityId), generation)
      })
      this.#pumpLoginGate()
    })
  }

  // Grants the queue head when no attempt is between "started" and
  // "transport up or attempt ended" and the anchor spacing has elapsed.
  // Invalid heads leave without connecting; a valid head too early waits on
  // one shared timer (later arrivals simply queue behind it).
  #pumpLoginGate () {
    if (this.loginInFlight !== undefined) return
    while (this.loginQueue.length > 0) {
      const next = this.loginQueue[0]
      if (!next.valid()) {
        this.loginQueue.shift()
        next.resolve(null)
        continue
      }
      const waitMs = this.loginAnchorAt + this.connectionThrottleMs + LOGIN_GATE_MARGIN_MS - this.clock()
      if (waitMs > 0) {
        if (this.loginGateTimer === undefined) {
          this.loginGateTimer = this.timers.setTimeout(() => {
            this.loginGateTimer = undefined
            this.#pumpLoginGate()
          }, waitMs)
        }
        return
      }
      this.loginQueue.shift()
      const turn = { released: false, transportUpAt: undefined }
      this.loginInFlight = turn
      next.resolve(turn)
      return
    }
  }

  // The session reports its NetherNet transport up (status Connecting, before
  // the login packet): this is when BDS recorded the connection, so it anchors
  // the spacing the next attempt waits out.
  #noteTransportUp (turn) {
    if (turn.released) return
    turn.transportUpAt = this.clock()
    this.#releaseLoginTurn(turn)
  }

  #releaseLoginTurn (turn) {
    if (!turn || turn.released || this.loginInFlight !== turn) return
    turn.released = true
    this.loginInFlight = undefined
    this.loginAnchorAt = turn.transportUpAt ?? this.clock()
    this.#pumpLoginGate()
  }

  #disconnected (identityId, generation, session, error) {
    if (this.generations.get(identityId) !== generation) return
    const profile = this.store.getById(identityId)
    if (!profile) return
    const state = this.sessions.get(identityId) ?? this.#newState('offline')
    if (state.session && state.session !== session) return
    if (state.handledGeneration === generation) return
    state.handledGeneration = generation
    state.session = undefined
    // A stay that was long enough starts the attempts again; this loss then counts as the first.
    state.reconnectAttempt = this.#attempts(state)
    state.onlineSince = undefined
    // Replaying held input after transport loss is surprising and can trap a
    // malformed interaction in a reconnect loop. Lifecycle desire survives;
    // transient input does not.
    state.inputs.reset()
    state.lastError = error ? String(error.message ?? error) : 'Connection closed unexpectedly'
    if (!profile.desiredOnline) {
      state.state = 'offline'
      this.sessions.set(identityId, state)
      this.emit('state', this.#status(profile))
      return
    }
    if (error?.code === 'bds_not_ready') {
      state.waitingForBdsSince ??= Date.now()
      if (Date.now() - state.waitingForBdsSince < this.reconnect.notReadyLimitMs) {
        this.#retryAfter(this.reconnect.notReadyDelayMs, profile, identityId, generation, state)
        return
      }
    }
    state.reconnectAttempt += 1
    if (state.reconnectAttempt > this.reconnect.maximumAttempts) {
      state.state = 'failed'
      state.nextReconnectAt = null
      this.sessions.set(identityId, state)
      this.emit('state', this.#status(profile))
      return
    }
    const delay = Math.min(this.reconnect.maximumDelayMs, this.reconnect.initialDelayMs * (2 ** (state.reconnectAttempt - 1)))
    this.#retryAfter(delay, profile, identityId, generation, state)
  }

  // The attempts already used: none once the Bot has stayed online long enough.
  #attempts (state) {
    const stable = state.onlineSince !== undefined && Date.now() - state.onlineSince >= this.reconnect.stableAfterMs
    return stable ? 0 : state.reconnectAttempt
  }

  #retryAfter (delay, profile, identityId, generation, state) {
    state.state = 'reconnecting'
    state.nextReconnectAt = new Date(Date.now() + delay).toISOString()
    state.timer = this.timers.setTimeout(() => {
      state.timer = undefined
      void this.#serialize(identityId, async () => {
        const currentProfile = this.store.getById(identityId)
        if (this.#mayConnect(currentProfile, generation)) void this.#connect(currentProfile, true, generation)
      })
    }, delay)
    this.sessions.set(identityId, state)
    this.emit('state', this.#status(profile))
  }

  async #endCurrent (identityId, reason, generation) {
    const state = this.sessions.get(identityId)
    if (!state) return
    if (state.timer) this.timers.clearTimeout(state.timer)
    state.timer = undefined
    state.nextReconnectAt = null
    state.inputs.reset()
    const session = state.session
    if (!session) return
    try {
      await session.disconnect(reason)
    } catch (error) {
      state.state = 'failed'
      state.lastError = `Failed to close session: ${String(error.message ?? error)}`
      this.sessions.set(identityId, state)
      const profile = this.store.getById(identityId)
      if (profile) this.emit('state', this.#status(profile))
      throw new ProfileError('disconnect_failed', state.lastError)
    }
    if (state.session === session) state.session = undefined
    state.state = 'offline'
    state.lastError = null
    state.handledGeneration = generation
  }

  #replacementDelay () {
    if (this.reconnect.sessionReplacementDelayMs === 0) return Promise.resolve()
    return new Promise(resolve => this.timers.setTimeout(resolve, this.reconnect.sessionReplacementDelayMs))
  }
}
