// Copyright 2026 amatouhake and Endbot contributors
// SPDX-License-Identifier: Apache-2.0

import { EventEmitter } from 'node:events'
import { randomUUID } from 'node:crypto'

import { botChunkRadius, LOOPBACK_HOSTS, nethernetSignalling, serverTransport } from './config.js'
import { attachDirectSignalling, DIRECT_SERVER_NETWORK_ID, directSignallingBase, BdsNotReadyError } from './direct-signalling.js'
import { discoverServer } from './discovery.js'
import { InventoryObservation, INVENTORY_EVENT, sameItem } from './inventory-sync.js'
import { dropPlan } from './inventory-drops.js'
import { checkVisit, ContainerVisit, itemFacts } from './containers.js'
import {
  checkCraft, fits, GRIDS, readRecipes, readSmeltingOutputs, readSmeltingRecipes, recipeAnswer, recipesWith
} from './crafting.js'
import { loadBedrockProtocol } from './bedrock-protocol-loader.js'
import { createLocalBotAuth } from './local-identity.js'
import {
  addJumpInputFlags,
  addToggleInputFlags,
  createAttackTransaction,
  createBlockInteractionAction,
  createBlockInteractionInput,
  createDropTransaction,
  createSwapTransaction,
  createEntityMouseOver,
  createLeaveVehicle,
  createMiningAction,
  createReleaseTransaction,
  createResyncTransaction,
  createUseInput,
  EMPTY_ITEM,
  hasUsableHeldItem,
  serverRotation
} from './packets.js'

function vector (value) { return { x: value.x, y: value.y, z: value.z } }

// Survival interaction reach from the eyes (the runtime position); BDS still validates each request.
export const ENTITY_REACH = 6
// Survival melee reach, as for the crosshair attack target.
export const ATTACK_REACH = 4.5
// Block reach from the eyes for destroy, the same distance the plugin targets blocks within (BOT-028).
export const BLOCK_REACH = 6
// Nearby listings stay short and exclude players: they are interaction targets.
export const ENTITY_LIST_RADIUS = 16
export const ENTITY_LIST_LIMIT = 10
// Sent by the plugin when the Bot stands on nothing (see inventory_sync.py).
const GROUND_EVENT = 'endbot:unsupported-v1'
const VITALS = { 'minecraft:player.hunger': 'hunger', 'minecraft:player.saturation': 'saturation' }
// Bedrock reports player positions at eye height.
const EYE_HEIGHT = 1.62
// An exit is a neighbouring block, possibly one level up or down.
const MAX_EXIT_DISTANCE = 3
const EXIT_LEAD_TICKS = 2
// A repeated entity click waits for BDS to report the held item it changed
// (wheat eaten, sword worn); a stale held item makes BDS reject the click.
// No change within this many ticks (a mob's hurt cooldown) means none is coming.
const CLICK_SETTLE_TICKS = 10n
// A sent leave-vehicle that BDS never confirms (no unlink) stops counting as riding after this.
const LEAVE_TIMEOUT_TICKS = 40n
// `@nearest` skips what nobody clicks on purpose: drops, orbs, projectiles and effects.
const NON_TARGETS = new Set(['minecraft:item', 'minecraft:xp_orb', 'minecraft:arrow', 'minecraft:thrown_trident',
  'minecraft:snowball', 'minecraft:egg', 'minecraft:ender_pearl', 'minecraft:fireball', 'minecraft:small_fireball',
  'minecraft:wither_skull', 'minecraft:dragon_fireball', 'minecraft:shulker_bullet', 'minecraft:llama_spit',
  'minecraft:splash_potion', 'minecraft:lingering_potion', 'minecraft:xp_bottle', 'minecraft:fishing_hook',
  'minecraft:falling_block', 'minecraft:lightning_bolt', 'minecraft:area_effect_cloud', 'minecraft:evocation_fang',
  'minecraft:wind_charge_projectile', 'minecraft:breeze_wind_charge_projectile', 'minecraft:tnt'])

export class BedrockSession extends EventEmitter {
  constructor (profile, options) {
    super()
    this.profile = profile
    this.options = options
    this.tickTimers = options.tickTimers ?? globalThis
    this.position = undefined
    this.entities = new Map()
    // Dropped items, kept apart so they never become a target; only an `@item` listing reads them.
    this.itemDrops = new Map()
    this.tick = 1n
    this.inputs = undefined
    this.disconnecting = false
    this.heldItem = EMPTY_ITEM
    this.announcedEquipment = undefined
    this.hotbarSlot = 0
    this.inventory = []
    this.equipment = []
    this.inventoryObservation = new InventoryObservation()
    this.itemPalette = new Map()
    this.closeEmitted = false
    this.transportClosed = false
    this.transportUpEmitted = false
    this.spawned = false
    this.respawnPending = false
    this.respawnReadySent = false
    this.disconnectPromise = undefined
    this.connectPromise = undefined
    this.terminalError = undefined
    this.failureCloseRequested = false
    this.authoritativeLook = undefined
    this.activeItemUse = undefined
    this.releaseItemUseNextTick = false
    this.onGround = true
    this.pendingHandledTeleport = false
    this.pendingInteraction = undefined
    this.interactionStopNextTick = undefined
    this.horizontalVelocity = { x: 0, z: 0 }
    this.mining = undefined
    this.pendingBlockActions = []
    this.uniqueId = undefined
    this.vehicle = undefined
    this.pendingEntityInteraction = undefined
    this.attributes = {}
    this.openWindow = undefined
    this.containerVisit = undefined
    // Crafting and smelting recipes by the item they make, plus smelting inputs by furnace block.
    this.recipes = undefined
    this.smeltingRecipes = undefined
    this.smeltingOutputs = undefined
    this.stackRequestId = -1
  }

  connect () {
    if (!this.connectPromise) this.connectPromise = this.#connect()
    return this.connectPromise
  }

  async #connect () {
    if (this.disconnecting) throw new Error('Bedrock session connection was canceled')
    // BDS regenerates its NetherNet DTLS identity on every start and upstream
    // bedrock-protocol has no identity hook, so trust rests on the loopback
    // path plus the owner-signed, cpk-bound, single-use Bot token
    // (docs/SECURITY.md). Recheck here for sessions built without loadConfig.
    if (!LOOPBACK_HOSTS.has(this.options.serverHost)) {
      throw new Error('Endbot connects to loopback BDS servers only')
    }
    const transport = serverTransport(this.options.transport)
    const direct = transport === 'nethernet' && nethernetSignalling(this.options.nethernetSignalling) === 'direct'
    const directBase = direct ? directSignallingBase(this.options.serverHost, this.options.serverPort) : undefined
    this.chunkRadius = botChunkRadius(this.profile.chunkRadius ?? this.options.chunkRadius)
    const protocolModule = await (this.options.protocolLoader?.() ?? loadBedrockProtocol())
    // Dynamic module loading cannot be aborted. Recheck ownership immediately
    // after it settles so a concurrent disconnect cannot create a late client.
    if (this.disconnecting) throw new Error('Bedrock session connection was canceled')
    const protocol = protocolModule.default ?? protocolModule
    // With expected server identity configured, connect only to the BDS that
    // advertises it; otherwise keep upstream first-reply discovery. Direct
    // signalling already names the BDS by its port and skips discovery.
    let target
    if (transport === 'nethernet' && !direct && this.options.serverName !== undefined && this.options.levelName !== undefined) {
      target = await (this.options.discover ?? discoverServer)({
        host: this.options.serverHost,
        serverName: this.options.serverName,
        levelName: this.options.levelName,
        timeoutMs: this.options.discoveryTimeoutMs
      })
      if (this.disconnecting) throw new Error('Bedrock session connection was canceled')
    }
    const auth = createLocalBotAuth({
      username: this.profile.name,
      identityId: this.profile.identityId,
      privateKeyPath: this.options.ownerPrivateKeyPath,
      publicKeyPath: this.options.ownerPublicKeyPath,
      issuer: this.options.localAuthIssuer,
      audience: this.options.localAuthAudience
    })
    this.client = protocol.createClient({
      host: this.options.serverHost,
      port: this.options.serverPort,
      username: this.profile.name,
      version: this.options.gameVersion,
      offline: false,
      authflow: auth.authflow,
      skinData: { SelfSignedId: this.profile.identityId },
      transport,
      ...(transport === 'nethernet'
        ? { nethernet: { signalling: 'lan', ...(direct ? { networkId: DIRECT_SERVER_NETWORK_ID } : target ? { networkId: target.networkId } : {}) } }
        : { raknetBackend: 'raknet-native', followPort: false }),
      // RakNet must dial the configured loopback port directly. Do not discover
      // another server or follow an advertised port; the locked version is explicit.
      skipPing: transport === 'raknet' || direct || Boolean(target),
      connectTimeout: this.options.connectTimeoutMs
    })
    // The NetherNet client exists once upstream allows the connection, before
    // authentication finishes and the offer is signalled. Without a ping,
    // upstream createClient emits connect_allowed before it returns, so the
    // connection is usually there already.
    if (direct) {
      const attach = () => attachDirectSignalling(this.client.connection.nethernet, {
        base: directBase,
        timeoutMs: this.options.connectTimeoutMs
      })
      if (this.client.connection?.nethernet) attach()
      else {
        this.client.once('connect_allowed', () => {
          try {
            attach()
          } catch (error) {
            // Inside the client's emit: thrown on, it would end the runtime (see #onPacket).
            this.#fail(error)
          }
        })
      }
    }
    // Upstream's initial chunk request reads this property, not an option.
    this.client.viewDistance = this.chunkRadius
    this.#wireClient()
    // BDS records a new connection for this address the moment the NetherNet
    // RTC pair finishes ICE. Upstream marks that instant itself: onConnected
    // moves the client to Connecting (status 1) right before the login goes
    // out. The lifecycle's login gate anchors its connection-throttle spacing
    // on this emit; nothing earlier is visible to BDS.
    const CLIENT_STATUS_CONNECTING = 1
    const markTransportUp = () => {
      if (!this.transportUpEmitted) {
        this.transportUpEmitted = true
        this.emit('transportUp')
      }
    }
    const onStatus = status => {
      if (status >= CLIENT_STATUS_CONNECTING) {
        this.client.off('status', onStatus)
        markTransportUp()
      }
    }
    if (this.client.status >= CLIENT_STATUS_CONNECTING) markTransportUp()
    else this.client.on('status', onStatus)
    return await new Promise((resolve, reject) => {
      let settled = false
      // Upstream's connect timeout covers only the transport handshake. Once it
      // is up, a BDS that never finishes the login would leave this attempt
      // waiting forever and the Bot stuck in reconnecting.
      const spawnTimeoutMs = this.options.spawnTimeoutMs ?? 60_000
      const spawnTimer = setTimeout(() => {
        this.#fail(new Error(`BDS did not finish the login within ${spawnTimeoutMs} ms`))
      }, spawnTimeoutMs)
      // A BDS still starting opens its port several seconds before it answers anyone, and then never answers this
      // attempt (BOT-033). Its first reply is quick when it is up, so the long wait above is only for a real login.
      const firstReplyMs = this.options.firstReplyTimeoutMs ?? 8_000
      const firstReplyTimer = direct
        ? setTimeout(() => {
          this.#fail(new BdsNotReadyError(`BDS did not answer the login within ${firstReplyMs} ms; it may still be starting`))
        }, firstReplyMs)
        : undefined
      this.client.once('network_settings', () => clearTimeout(firstReplyTimer))
      const closed = reason => fail(this.terminalError ?? new Error(`Connection closed: ${reason || 'unknown reason'}`))
      const fail = error => {
        clearTimeout(spawnTimer)
        clearTimeout(firstReplyTimer)
        if (!settled) {
          settled = true
          reject(error)
        }
      }
      this.client.once('close', closed)
      this.client.once('spawn', () => {
        clearTimeout(spawnTimer)
        clearTimeout(firstReplyTimer)
        if (settled) return
        settled = true
        this.client.off('close', closed)
        try {
          this.spawned = true
          this.#announceHeldItem()
          this.#requestChunks()
          this.client.queue('serverbound_loading_screen', { type: 2 })
        } catch (error) {
          // As for any packet handler: this attempt fails, the runtime goes on.
          reject(this.#failPacket('spawn', error))
          return
        }
        this.timer = this.tickTimers.setInterval(() => {
          try {
            this.#sendTick()
          } catch (error) {
            this.#fail(error)
          }
        }, 50)
        resolve()
      })
    })
  }

  applyInputs (inputs) {
    const firstAttachment = this.inputs !== inputs
    this.inputs = inputs
    if (firstAttachment && this.authoritativeLook) {
      inputs.setLook(this.authoritativeLook.yaw, this.authoritativeLook.pitch)
    }
    if (this.activeItemUse) {
      const changed = inputs.actionRevision('use') !== this.activeItemUse.revision
      if (inputs.actionMode('use') !== this.activeItemUse.mode ||
          (changed && (this.activeItemUse.timed || this.activeItemUse.holdTicks !== undefined ||
            inputs.hasTimedUse()))) this.#releaseItemUse()
      else this.activeItemUse.revision = inputs.actionRevision('use')
    }
  }

  selectedHotbarSlot () { return this.hotbarSlot }

  miningStatus () {
    const current = this.mining ? { ...this.mining, blockPosition: [...this.mining.blockPosition] } : null
    if (!this.miningLoop) return current
    return { ...current, job: this.miningLoop.job,
      state: current?.state === 'active' ? 'active' : 'waiting',
      reason: current?.state === 'active' ? current.reason : 'waiting for a reachable block',
      continuous: true, loopId: this.miningLoop.id, blocksBroken: this.miningLoop.blocksBroken,
      ...(this.miningLoop.remainingTicks === undefined ? {} : { remainingTicks: this.miningLoop.remainingTicks }),
      ...(this.miningLoop.blockCount === undefined ? {} : { blockCount: this.miningLoop.blockCount }) }
  }

  startMiningLoop (durationTicks = undefined, blockCount = undefined) {
    if (durationTicks !== undefined && (!Number.isSafeInteger(durationTicks) || durationTicks < 1 || durationTicks > 72_000)) {
      throw new Error('Destroy duration must be an integer from 1 to 72000 ticks')
    }
    if (blockCount !== undefined && (!Number.isSafeInteger(blockCount) || blockCount < 1 || blockCount > 72_000)) {
      throw new Error('Destroy block count must be an integer from 1 to 72000 blocks')
    }
    this.#assertMiningAvailable()
    this.stopMining('continuous mining restarted')
    this.mining = undefined
    // `blocksBroken` counts completed targets for `status`. A `count` budget
    // ends the loop as soon as that many blocks are gone: waiting for the next
    // target costs nothing, unlike the wall-clock `for` tick budget.
    this.miningLoop = { id: randomUUID(), job: this.inputs.startMiningJob(), leaseTicks: 0, blocksBroken: 0,
      ...(durationTicks === undefined ? {} : { remainingTicks: durationTicks }),
      ...(blockCount === undefined ? {} : { blockCount }) }
  }

  continueMining ({ loopId, ...target }) {
    if (!this.miningLoop || this.miningLoop.id !== loopId) return false
    if (target.blockPosition !== undefined) this.startMining({ ...target, loopId })
    this.miningLoop.leaseTicks = 0
    return true
  }

  #assertMiningAvailable () {
    if (!this.client || this.transportClosed || this.client.status !== 4 || !this.position || !this.inputs) {
      throw new Error('Bot is not online')
    }
    if (!this.serverAuthoritativeMining) throw new Error('Destroy requires server-authoritative block breaking')
  }

  startMining ({ blockPosition, blockRuntimeId, blockName, face = 1, dimension, loopId }) {
    if (loopId !== undefined && this.miningLoop?.id !== loopId) return
    this.#assertMiningAvailable()
    if (!Array.isArray(blockPosition) || blockPosition.length !== 3 ||
        !blockPosition.every(value => Number.isSafeInteger(value) && Math.abs(value) <= 30_000_000)) {
      throw new Error('Destroy requires integer block coordinates within world bounds')
    }
    if (!Number.isSafeInteger(face) || face < 0 || face > 5) throw new Error('Invalid block face')
    if (!Number.isSafeInteger(blockRuntimeId) || blockRuntimeId < 0) throw new Error('Invalid block runtime ID')
    const dimensions = { Overworld: 0, overworld: 0, 'minecraft:overworld': 0,
      Nether: 1, nether: 1, 'minecraft:nether': 1, TheEnd: 2, end: 2, 'minecraft:the_end': 2, 'minecraft:end': 2 }
    if (dimension !== undefined && (dimensions[dimension] ?? dimension) !== (dimensions[this.dimension] ?? this.dimension)) {
      throw new Error('The Bot changed dimension; retry the command')
    }
    if (!this.#miningInReach(blockPosition)) throw new Error('Target block is out of reach')
    if (this.mining?.state === 'active' && this.mining.blockRuntimeId === blockRuntimeId &&
        this.mining.blockPosition.every((value, index) => value === blockPosition[index])) {
      if (loopId !== undefined) return
      this.inputs.endMiningJob(this.mining.job, 'target changed', 'canceled')
      this.miningLoop = undefined
      this.mining.job = this.inputs.startMiningJob()
      return
    }
    this.stopMining('target changed', 'canceled', false, loopId !== undefined)
    this.#releaseItemUse()
    this.pendingInteraction = undefined
    const job = loopId === undefined ? this.inputs.startMiningJob() : this.miningLoop.job
    this.mining = { job, state: 'active', reason: 'waiting for BDS', blockPosition: [...blockPosition], blockRuntimeId,
      blockName: typeof blockName === 'string' ? blockName : 'unknown', face, ticks: 0 }
    this.pendingBlockActions.push(createMiningAction('start_break', blockPosition, face))
  }

  stopMining (reason = 'stopped', state = 'canceled', discard = false, preserveLoop = false) {
    const looping = this.miningLoop !== undefined
    const terminal = !looping || !preserveLoop
    const activeJob = this.mining?.state === 'active' ? this.mining.job : undefined
    const endedJob = terminal ? (activeJob ?? this.miningLoop?.job) : undefined
    // A loop that ends keeps its completed-block count (and its count limit)
    // on the finished job so `status` can report what it broke.
    const carried = looping && !preserveLoop ? {
      blocksBroken: this.miningLoop.blocksBroken,
      ...(this.miningLoop.blockCount === undefined ? {} : { blockCount: this.miningLoop.blockCount })
    } : undefined
    if (!preserveLoop) this.miningLoop = undefined
    if (this.mining?.state === 'active') {
      const job = this.mining
      if (discard) this.pendingBlockActions = []
      else if (job.ticks > 0) this.pendingBlockActions.push(createMiningAction('abort_break', job.blockPosition, job.face))
      else this.pendingBlockActions = this.pendingBlockActions.filter(action => action.action !== 'start_break')
      job.state = state
      job.reason = reason
      if (carried !== undefined) Object.assign(job, carried)
    }
    if (looping && !preserveLoop && this.mining?.state !== 'active') {
      this.mining = { ...this.mining, blockPosition: this.mining?.blockPosition ?? [], state, reason,
        ...(endedJob === undefined ? {} : { job: endedJob }), ...(carried ?? {}) }
    }
    if (endedJob !== undefined) this.inputs?.endMiningJob(endedJob, reason, state)
    if (discard) this.pendingBlockActions = []
  }

  #restartMining () {
    const job = this.mining
    if (job?.state !== 'active') return
    if (job.ticks > 0) this.pendingBlockActions.push(createMiningAction('abort_break', job.blockPosition, job.face))
    else this.pendingBlockActions = this.pendingBlockActions.filter(action => action.action !== 'start_break')
    this.pendingBlockActions.push(createMiningAction('start_break', job.blockPosition, job.face))
    job.ticks = 0
  }

  // The watched target changed, so BDS completed (or another actor changed)
  // the block. Continuous loops count the completion for `status`; a `count`
  // budget ends the loop as soon as it is reached instead of retargeting, so
  // the stop lands on an already-finished block and aborts nothing.
  #completeMining () {
    this.stopMining('BDS changed target block', 'completed', false, true)
    const loop = this.miningLoop
    if (loop === undefined) return
    loop.blocksBroken += 1
    if (loop.blockCount !== undefined && loop.blocksBroken >= loop.blockCount) {
      this.stopMining('block count reached', 'completed')
    }
  }

  #miningInReach (blockPosition) {
    return Math.hypot(...blockPosition.map((value, axis) => {
      const coordinate = this.position[['x', 'y', 'z'][axis]]
      return coordinate - Math.max(value, Math.min(coordinate, value + 1))
    })) <= BLOCK_REACH
  }

  #miningTick (inputData) {
    // The plugin renews this lease while resolving targets. Losing the plugin
    // or its command worker must stop even an already active break attempt.
    if (this.miningLoop && ++this.miningLoop.leaseTicks >= 200) this.stopMining('mining controller timed out', 'failed')
    // `destroy continuous for <ticks>` ends the loop and any block in progress.
    if (this.miningLoop?.remainingTicks !== undefined && this.miningLoop.remainingTicks-- <= 0) {
      this.stopMining('duration elapsed', 'completed')
    }
    if (this.mining?.state === 'active') {
      const job = this.mining
      // A failed block ends single-block mining; a continuous loop retargets.
      if (!this.#miningInReach(job.blockPosition)) this.stopMining('target moved out of reach', 'failed', false, true)
      else if (job.ticks >= 12_000) this.stopMining('timed out waiting for BDS to change target', 'failed', false, true)
      else {
        // With server-authoritative breaking BDS tracks progress itself after
        // start_break. A per-tick continue_break on the same block makes BDS
        // stop and restart the crack, so other players see it flicker.
        job.ticks += 1
        if (job.ticks % 5 === 1) this.client.queue('animate', {
          action_id: 'swing_arm', runtime_entity_id: this.client.entityId, data: 0, has_swing_source: false
        })
      }
    }
    if (!this.pendingBlockActions.length) return undefined
    inputData.push('block_action')
    return this.pendingBlockActions.splice(0)
  }

  setChunkRadius (value) {
    this.chunkRadius = botChunkRadius(value)
    this.serverChunkRadius = undefined
    if (!this.client) return
    this.client.viewDistance = this.chunkRadius
    if (this.spawned && !this.disconnecting && !this.transportClosed && this.client.status === 4) this.#requestChunks()
  }

  selectHotbar (slot) {
    if (!Number.isSafeInteger(slot) || slot < 0 || slot > 8) throw new Error('Hotbar slot must be from 1 to 9')
    if (!this.client || this.transportClosed || this.client.status !== 4) throw new Error('Bot is not online')
    this.#restartMining()
    this.inputs?.cancelTimedUse()
    this.#releaseItemUse()
    this.hotbarSlot = slot
    this.#selectHeldItem()
    this.#announceHeldItem(true)
  }

  // `job` is the supplied-target interact job this click belongs to: it is
  // sent only while that job waits for a click, and counts toward its count.
  interactBlock ({ blockPosition, blockRuntimeId, face, job }) {
    if (!this.position) throw new Error('Bot position is not initialized')
    if (!this.client || this.transportClosed || this.client.status !== 4) throw new Error('Bot is not online')
    if (!Array.isArray(blockPosition) || blockPosition.length !== 3 || !blockPosition.every(Number.isSafeInteger)) {
      throw new Error('Block interaction requires integer block coordinates')
    }
    if (!Number.isSafeInteger(face) || face < 0 || face > 5) throw new Error('Invalid block face')
    if (!Number.isSafeInteger(blockRuntimeId) || blockRuntimeId < 0) throw new Error('Invalid block runtime ID')
    if (this.pendingInteraction) throw new Error('A block interaction is already pending')
    if (job !== undefined && !this.inputs?.takeDue('interact', job)) throw new Error('No interaction is due for that job')
    const action = operation => createBlockInteractionAction({
      runtimeEntityId: this.client.entityId,
      blockPosition,
      face,
      action: operation
    })
    this.client.queue('player_action', action('start_item_use_on'))
    this.pendingInteraction = {
      transaction: createBlockInteractionInput({
        hotbarSlot: this.hotbarSlot,
        heldItem: this.heldItem,
        position: this.position,
        blockPosition,
        blockRuntimeId,
        face
      }),
      stopAction: action('stop_item_use_on'),
      job
    }
  }

  nearbyEntities ({ runtimeId, type, limit = ENTITY_LIST_LIMIT } = {}) {
    if (!this.position) return []
    const wanted = type === undefined ? undefined : (String(type).includes(':') ? String(type) : `minecraft:${type}`)
    const listed = wanted === 'minecraft:item'
      ? [...this.entities.values(), ...this.itemDrops.values()] : [...this.entities.values()]
    return listed
      .filter(entity => entity.type !== 'minecraft:player')
      .filter(entity => (runtimeId === undefined || String(entity.runtimeId) === String(runtimeId)) &&
        (wanted === undefined || entity.type === wanted))
      .map(entity => ({ entity, distance: this.#eyeDistance(entity) }))
      .filter(({ distance }) => distance <= ENTITY_LIST_RADIUS)
      .sort((a, b) => a.distance - b.distance)
      .slice(0, limit)
      .map(({ entity, distance }) => this.#describeEntity(entity, distance))
  }

  vitals () {
    return { hunger: this.attributes.hunger ?? null, saturation: this.attributes.saturation ?? null }
  }

  vehicleStatus () {
    if (!this.vehicle) return null
    const entity = this.#entityByUniqueId(this.vehicle.uniqueId)
    return { type: entity ? entity.type : null, runtimeId: entity ? String(entity.runtimeId) : null }
  }

  // Turn toward the entity now; the right-click goes out on the next tick
  // with that rotation, like a player aiming before clicking.
  // `visible` (a Set of runtime IDs) is what the controller found in the Bot's
  // line of sight; with it an entity outside the set is refused as blocked.
  interactEntity ({ runtimeId, type, job, visible } = {}) {
    return this.#aimAtEntity({ runtimeId, type }, 'interact', ENTITY_REACH, job, visible)
  }

  // Left-click a chosen entity: turn toward it and attack on the next tick.
  attackEntity ({ runtimeId, type, visible } = {}) {
    return this.#aimAtEntity({ runtimeId, type }, 'attack', ATTACK_REACH, undefined, visible)
  }

  // A repeated targeted action: re-aim at the nearest match each trigger.
  // Interact prefers entities this run has not clicked yet, then the one
  // clicked longest ago, so `interact @cow count 3` feeds three cows.
  // Returns false only without a target; a targeted action never falls back
  // to the crosshair (which may be a player). A sighted repeat chooses among
  // the IDs its controller last reported in sight, and waits when none is.
  #aimRepeated (action, inputs) {
    const target = inputs.actionTarget(action)
    if (!target) return false
    if (this.clickSettling && this.tick < this.clickSettling.until) return true
    this.clickSettling = undefined
    const revision = inputs.actionRevision(action)
    if (action === 'interact' && this.interacted?.revision !== revision) this.interacted = { revision, order: [] }
    const reach = action === 'attack' ? ATTACK_REACH : ENTITY_REACH
    let chosen
    try {
      chosen = this.#entityTarget(target, reach, action === 'interact' ? this.interacted.order : undefined,
        inputs.actionSight(action))
    } catch {
      inputs.missed(action, revision)
      return true  // nothing in reach this time; keep trying while the action lasts
    }
    this.#aimAt(chosen, action === 'attack' ? 'attack' : 'interact', revision, action)
    return true
  }

  #aimAt (target, actionType, revision = undefined, action = undefined) {
    const center = { x: target.position.x, y: target.position.y + 0.5, z: target.position.z }
    const eye = this.position
    const yaw = Math.atan2(-(center.x - eye.x), center.z - eye.z) * 180 / Math.PI
    const pitch = -Math.atan2(center.y - eye.y, Math.hypot(center.x - eye.x, center.z - eye.z)) * 180 / Math.PI
    this.inputs?.setLook(yaw, pitch)
    this.pendingEntityInteraction = { runtimeId: String(target.runtimeId), actionType, revision, action }
  }

  #aimAtEntity ({ runtimeId, type }, actionType, reach, job = undefined, visible = undefined) {
    if (!this.position) throw new Error('Bot position is not initialized')
    if (!this.client || this.transportClosed || this.client.status !== 4) throw new Error('Bot is not online')
    if (this.pendingEntityInteraction) throw new Error('An entity interaction is already pending')
    const target = this.#entityTarget({ runtimeId, type }, reach, undefined, visible)
    const distance = this.#eyeDistance(target)
    if (job !== undefined && !this.inputs?.takeDue('interact', job)) throw new Error('No interaction is due for that job')
    // The runtime position is already at eye height (Bedrock player positions are).
    if (job === undefined) this.#aimAt(target, actionType)
    else this.#aimAt(target, actionType, job, 'interact')
    return this.#describeEntity(target, distance)
  }

  // `exit` is the feet position beside the vehicle chosen by the plugin. BDS
  // ignores a rider's reported position but corrects a jump right after the
  // link ends, so the Bot reports the exit spot for EXIT_LEAD_TICKS while still
  // riding and leaves afterwards; its first free input then does not move.
  dismount (exit = undefined) {
    if (!this.client || this.transportClosed || this.client.status !== 4) throw new Error('Bot is not online')
    if (!this.vehicle) throw new Error('Bot is not riding')
    const entity = this.#entityByUniqueId(this.vehicle.uniqueId)
    if (!entity) throw new Error('The vehicle is not in view')
    if (this.vehicle.exit || this.vehicle.leaving) throw new Error('A dismount is already pending')
    if (exit && this.position && Math.hypot(exit.x - this.position.x, exit.z - this.position.z) > MAX_EXIT_DISTANCE) {
      throw new Error('The dismount exit is too far from the vehicle')
    }
    if (exit) this.vehicle.exit = { position: { x: exit.x, y: exit.y + EYE_HEIGHT, z: exit.z }, ticks: EXIT_LEAD_TICKS }
    else this.#sendLeave(entity)
    return { type: entity.type, runtimeId: String(entity.runtimeId) }
  }

  #sendLeave (entity) {
    this.client.queue('interact', createLeaveVehicle(entity.runtimeId))
    this.vehicle.leaving = this.tick + LEAVE_TIMEOUT_TICKS
  }

  // `used` lists runtime ids already clicked, oldest first; fresh entities win.
  // `visible`, when given, holds the runtime IDs in the Bot's line of sight:
  // an entity in reach that is not among them is behind a block (#306 B3).
  #entityTarget ({ runtimeId, type }, reach = ENTITY_REACH, used = [], visible = undefined) {
    const blocked = () => Object.assign(new Error('Target is blocked by another block'), { code: 'blocked' })
    if (runtimeId !== undefined) {
      const entity = this.entities.get(String(runtimeId))
      if (!entity || entity.type === 'minecraft:player') throw new Error('No entity with that ID is in view')
      if (this.#eyeDistance(entity) > reach) throw new Error('That entity is out of reach')
      if (visible && !visible.has(String(entity.runtimeId))) throw blocked()
      return entity
    }
    const wanted = type === undefined ? undefined : (String(type).includes(':') ? String(type) : `minecraft:${type}`)
    let best
    let hidden = false
    for (const entity of this.entities.values()) {
      if (entity.type === 'minecraft:player' || (wanted && entity.type !== wanted)) continue
      if (!wanted && NON_TARGETS.has(entity.type)) continue
      // A rider does not pick its own vehicle as the nearest target.
      if (this.vehicle && String(entity.uniqueId) === this.vehicle.uniqueId) continue
      const distance = this.#eyeDistance(entity)
      if (distance > reach) continue
      if (visible && !visible.has(String(entity.runtimeId))) {
        hidden = true
        continue
      }
      const rank = used.indexOf(String(entity.runtimeId))  // -1: not clicked yet
      if (!best || rank < best.rank || (rank === best.rank && distance < best.distance)) best = { entity, distance, rank }
    }
    if (!best && hidden) throw blocked()
    if (!best) throw new Error(wanted ? 'No matching entity within reach' : 'No entity within reach')
    return best.entity
  }

  #entityByUniqueId (uniqueId) {
    for (const entity of this.entities.values()) {
      if (String(entity.uniqueId) === String(uniqueId)) return entity
    }
    return undefined
  }

  #eyeDistance (entity) {
    return Math.hypot(entity.position.x - this.position.x, entity.position.y + 0.5 - this.position.y,
      entity.position.z - this.position.z)
  }

  #describeEntity (entity, distance) {
    return { runtimeId: String(entity.runtimeId), type: entity.type, distance: Math.round(distance * 10) / 10 }
  }

  // The plugin saw no block under the Bot's feet. Without world collision the
  // runtime only falls on BDS corrections, which BDS skips near a boat; start
  // falling and let BDS correct the landing (or put us back if we were wrong).
  #acceptUnsupported (data) {
    let identityId
    try { identityId = JSON.parse(data).identityId } catch { return }
    if (identityId !== this.profile.identityId || this.vehicle || !this.onGround) return
    this.onGround = false
    this.jumpedFrom = undefined
    this.verticalVelocity = 0
  }

  #leaveVehicle () {
    if (this.vehicle?.exit) this.position = { ...this.vehicle.exit.position }
    this.vehicle = undefined
    // Fall onto whatever BDS placed us on; its corrections settle the height.
    this.onGround = false
    this.jumpedFrom = undefined
    this.verticalVelocity = 0
  }

  #sendEntityInteraction () {
    const pending = this.pendingEntityInteraction
    this.pendingEntityInteraction = undefined
    const target = pending && this.entities.get(pending.runtimeId)
    if (!target) return
    if (pending.action === 'interact' && this.interacted?.revision === pending.revision) {
      const order = this.interacted.order.filter(id => id !== pending.runtimeId)
      order.push(pending.runtimeId)
      this.interacted.order = order.slice(-ENTITY_LIST_LIMIT * 4)
    }
    if (pending.action !== undefined) {
      this.inputs?.countHit(pending.action, pending.revision)
      this.clickSettling = { until: this.tick + CLICK_SETTLE_TICKS, item: this.heldItem }
    }
    this.client.queue('interact', createEntityMouseOver(target.runtimeId))
    this.client.queue('inventory_transaction', createAttackTransaction({
      runtimeId: target.runtimeId,
      hotbarSlot: this.hotbarSlot,
      heldItem: this.heldItem,
      position: this.position,
      clickPosition: { x: 0, y: 0.5, z: 0 },
      actionType: pending.actionType
    }))
    this.client.queue('animate', { action_id: 'swing_arm', runtime_entity_id: this.client.entityId, data: 0, has_swing_source: false })
  }

  swap (a, b) {
    if (![a, b].every(slot => Number.isSafeInteger(slot) && slot >= 1 && slot <= 36)) throw new Error('Inventory slots must be from 1 to 36')
    if (!this.client || this.transportClosed || this.client.status !== 4) throw new Error('Bot is not online')
    // Public control uses the same one-based labels as inventory.
    const packet = createSwapTransaction({ a: a - 1, b: b - 1, itemA: this.inventory[a - 1], itemB: this.inventory[b - 1] })
    this.inputs?.cancelTimedUse()
    this.#releaseItemUse()
    this.client.queue('inventory_transaction', packet)
    for (const action of packet.transaction.actions) this.inventory[action.slot] = action.new_item
    this.#selectHeldItem()
    this.#announceHeldItem()
    return { slotA: a, slotB: b }
  }

  hold (item) {
    if (!this.client || this.transportClosed || this.client.status !== 4) throw new Error('Bot is not online')
    if (typeof item !== 'string' || !/^(?:minecraft:)?[a-z0-9_./-]+$/.test(item)) throw new Error('Invalid hold item identifier')
    const identifier = item.startsWith('minecraft:') ? item : `minecraft:${item}`
    const id = this.itemPalette.get(identifier)
    const source = this.inventory.findIndex((stack, index) => index < 36 && id !== undefined && stack?.network_id === id && stack.count > 0)
    if (source < 0) return { found: false }
    if (source < 9) this.selectHotbar(source)
    else this.swap(source + 1, this.hotbarSlot + 1)
    return { found: true, sourceSlot: source + 1, selectedHotbarSlot: this.hotbarSlot + 1 }
  }

  get usingContainer () { return this.containerVisit !== undefined }

  hasOpenWindow () { return this.openWindow !== undefined }

  // Open a container, move items when `move` asks for it, and close it: one visit, like a player's.
  async visitContainer ({ blockPosition, blockRuntimeId, face, blockName, move }) {
    if (this.containerVisit) throw Object.assign(new Error('Bot is using a container'), { code: 'busy' })
    const slots = checkVisit(blockName, move)
    const center = { x: blockPosition[0] + 0.5, y: blockPosition[1] + 0.5, z: blockPosition[2] + 0.5 }
    return this.#visit({
      slots,
      smelting: this.smeltingRecipes,
      click: () => this.interactBlock({ blockPosition, blockRuntimeId, face }),
      // BDS keeps a window open however far its player is moved, so the reach is kept here.
      near: () => Math.hypot(center.x - this.position.x, center.y - this.position.y, center.z - this.position.z) <=
        BLOCK_REACH + 1
    }, move)
  }

  // How `item` can be made, from the recipes BDS sent. This reads the books only: no window, input or movement.
  recipe (item) {
    if (typeof item !== 'string' || !/^(?:minecraft:)?[a-z0-9_./-]+$/.test(item)) {
      throw new Error('Invalid recipe item identifier')
    }
    const identifier = item.startsWith('minecraft:') ? item : `minecraft:${item}`
    if (!this.recipes || !this.smeltingOutputs) {
      throw Object.assign(new Error('The server has not sent its recipes'), { code: 'blocked' })
    }
    return recipeAnswer(identifier, this.recipes, this.smeltingOutputs, [...this.itemPalette.keys()])
  }

  // Craft `count` of `item` in the Bot's own 2x2 grid, or at the crafting table when a block is given. `with` names
  // one ingredient the craft must use.
  async craft ({ item, count = 1, with: ingredient, blockPosition, blockRuntimeId, face, blockName }) {
    if (this.containerVisit) throw Object.assign(new Error('Bot is using a container'), { code: 'busy' })
    const station = checkCraft({ item, count, with: ingredient }, blockName)
    if (!this.recipes) throw Object.assign(new Error('The server has not sent its recipes'), { code: 'blocked' })
    const grid = GRIDS[station]
    // What no visit can make is answered without opening anything.
    const known = this.recipes.get(item) ?? []
    // The tag rules go by name, so a mistyped `brich_planks` would pass for planks.
    const recipes = ingredient && !this.itemPalette.has(ingredient) ? [] : recipesWith(known, ingredient)
    const nothing = reason => ({ item, wanted: count, made: 0, crafts: 0, reason })
    if (!known.length) return nothing('no_recipe')
    if (!recipes.length) return nothing('not_an_ingredient')
    if (!recipes.some(recipe => fits(recipe, grid))) return nothing('needs_crafting_table')
    const center = blockPosition && { x: blockPosition[0] + 0.5, y: blockPosition[1] + 0.5, z: blockPosition[2] + 0.5 }
    return this.#visit({
      slots: 'crafting_input',
      craft: { book: this.recipes, grid, item, count, ingredient },
      resync: () => this.client.queue('inventory_transaction', createResyncTransaction()),
      click: () => (center
        ? this.interactBlock({ blockPosition, blockRuntimeId, face })
        // Players open their own inventory, and its 2x2 grid, this way.
        : this.client.queue('interact', { action_id: 'open_inventory', target_entity_id: this.client.entityId,
          has_position: false })),
      near: () => !center ||
        Math.hypot(center.x - this.position.x, center.y - this.position.y, center.z - this.position.z) <= BLOCK_REACH + 1
    })
  }

  async #visit (options, move) {
    this.inputs?.cancelTimedUse()
    this.#releaseItemUse()
    this.facts ??= itemFacts(this.options.gameVersion)
    const names = new Map([...this.itemPalette].map(([name, id]) => [id, name]))
    const visit = new ContainerVisit({
      ...options,
      openWindow: this.openWindow,
      facts: this.facts,
      itemName: id => names.get(id),
      send: (name, packet) => {
        if (this.client.status === 4 && !this.transportClosed) this.client.queue(name, packet)
      },
      nextRequestId: () => { this.stackRequestId -= 2; return this.stackRequestId },
      onInventory: (slot, item) => {
        this.inventory[slot] = item
        if (slot !== this.hotbarSlot) return
        this.#selectHeldItem()
        this.#announceHeldItem()
      }
    })
    this.containerVisit = visit
    try {
      return await visit.run(move)
    } finally {
      this.openWindow = undefined
      this.containerVisit = undefined
    }
  }

  cancelContainer (message, code) { this.containerVisit?.cancel(message, code) }

  dropSelected (stack) {
    return this.drop({ stack })
  }

  drop (options = {}) {
    if (!this.client || this.transportClosed || this.client.status !== 4) throw new Error('Bot is not online')
    if (!this.inventoryKnown && (options.selector ?? 'selected') !== 'selected') {
      // Before BDS sent the inventory, an empty cache would report "dropped 0" as success.
      throw new Error('Bot inventory is not synchronized yet; try again')
    }
    const plan = dropPlan(options, this.inventory, this.equipment, this.hotbarSlot, this.itemPalette)
    if (!plan.length && (options.selector ?? 'selected') === 'selected') throw new Error('Selected hotbar slot is empty')
    // Build every packet first: a rejected entry must not leave earlier ones already sent.
    const packets = plan.map(entry => [entry, createDropTransaction({ ...entry, heldItem: entry.item })])
    this.inputs?.cancelTimedUse()
    this.#releaseItemUse()
    for (const [entry, packet] of packets) {
      this.client.queue('inventory_transaction', packet)
      const cache = entry.windowId === 0 ? this.inventory : this.equipment
      const index = entry.windowId === 120 ? entry.slot + 1 : entry.slot
      cache[index] = packet.transaction.actions[0].new_item
    }
    this.#selectHeldItem()
    this.#announceHeldItem()
    return { drops: plan.map(({ label, itemId, count }) => ({ slot: label, item: itemId, count })),
      droppedCount: plan.reduce((total, entry) => total + entry.count, 0), droppedSlots: plan.length }
  }

  disconnect (reason = 'Endbot disconnect') {
    this.inputs?.cancelTimedUse()
    if (this.disconnectPromise) return this.disconnectPromise
    this.stopMining('disconnected')
    if (this.pendingBlockActions.length && this.client?.status === 4 && !this.transportClosed) this.#sendTick()
    this.disconnecting = true
    this.tickTimers.clearInterval(this.timer)
    this.disconnectPromise = this.#disconnect(reason).finally(() => { this.disconnectPromise = undefined })
    return this.disconnectPromise
  }

  async #disconnect (reason) {
    // A disconnect issued while connect() is loading its protocol dependency
    // owns that initialization until it observes cancellation. Do not report a
    // closed session while initialization can still create a transport.
    if (!this.client && this.connectPromise) {
      try { await this.connectPromise } catch {}
    }
    if (!this.client || this.transportClosed) return
    await new Promise((resolve, reject) => {
      let settled = false
      const finish = error => {
        if (settled) return
        settled = true
        clearTimeout(timeout)
        this.client.off('close', closed)
        if (error) reject(error)
        else resolve()
      }
      const closed = () => finish()
      const timeout = setTimeout(() => {
        this.client.close('Endbot disconnect timeout')
        finish(new Error('Timed out waiting for the Bedrock session to close'))
      }, 5000)
      timeout.unref?.()
      this.client.once('close', closed)
      try {
        this.client.disconnect(reason)
      } catch (error) {
        finish(error)
      }
    })
  }

  #wireClient () {
    this.#onPacket('item_registry', packet => {
      this.itemPalette = new Map(packet.itemstates.map(item => [item.name, item.runtime_id]))
    })
    // BDS sends its recipes once after login; their network IDs name them in craft requests.
    this.#onPacket('crafting_data', packet => {
      const names = new Map([...this.itemPalette].map(([name, id]) => [id, name]))
      this.recipes = readRecipes(packet, id => names.get(id))
      this.smeltingRecipes = readSmeltingRecipes(packet)
      this.smeltingOutputs = readSmeltingOutputs(packet, id => names.get(id))
    })
    this.#onPacket('script_custom_event', packet => {
      if (packet.event_name === GROUND_EVENT) return this.#acceptUnsupported(packet.event_data)
      if (packet.event_name !== INVENTORY_EVENT || !this.spawned || this.disconnecting || this.transportClosed) return
      try {
        const snapshot = this.inventoryObservation.accept(packet.event_data, this.profile.identityId, this.itemPalette)
        if (!snapshot) return
        const { slots, equipment } = snapshot
        this.inventoryKnown = true
        for (let slot = 0; slot < slots.length; slot++) {
          const native = this.inventory[slot]
          if (sameItem(native, slots[slot])) continue
          // A count change keeps the wire's block runtime ID for the same item.
          this.inventory[slot] = native && native.network_id === slots[slot].network_id &&
            native.metadata === slots[slot].metadata
            ? { ...slots[slot], block_runtime_id: native.block_runtime_id }
            : slots[slot]
        }
        for (let slot = 0; slot < equipment.length; slot++) {
          if (!sameItem(this.equipment[slot], equipment[slot])) this.equipment[slot] = equipment[slot]
        }
        this.#selectHeldItem()
        this.#announceHeldItem()
      } catch {
        // Partial/unknown observations never replace a good native cache.
      }
    })
    this.#onPacket('chunk_radius_update', packet => {
      if (Number.isSafeInteger(packet.chunk_radius) && packet.chunk_radius > 0) {
        this.serverChunkRadius = packet.chunk_radius
      }
    })
    this.#onPacket('packet_violation_warning', packet => {
      this.#fail(new Error(`BDS rejected a malformed protocol packet: ${packet.reason}`))
    })
    this.#onPacket('start_game', packet => {
      this.uniqueId = String(packet.entity_id)
      this.position = vector(packet.player_position)
      this.dimension = packet.dimension
      this.serverAuthoritativeMining = packet.server_authoritative_block_breaking === true
      this.onGround = true
      this.verticalVelocity = 0
      this.#setAuthoritativeLook(packet)
      this.client.queue('serverbound_loading_screen', { type: 1 })
    })
    this.#onPacket('change_dimension', packet => {
      this.inputs?.endNavigation('dimension changed')
      this.cancelContainer('The dimension changed')
      this.inputs?.cancelTimedUse()
      this.stopMining('dimension changed', 'canceled', true, true)
      // Discard all old-dimension prediction/targets before acknowledging the
      // transition. Otherwise BDS keeps waiting while we send the old position.
      this.activeItemUse = undefined
      this.releaseItemUseNextTick = false
      this.pendingInteraction = undefined
      this.interactionStopNextTick = undefined
      this.pendingEntityInteraction = undefined
      // Entity targets name old-dimension entities; `@type` must not start clicking there.
      this.inputs?.stopTargeted()
      this.vehicle = undefined
      this.entities.clear()
      this.itemDrops.clear()
      this.dimension = packet.dimension
      this.position = vector(packet.position)
      this.horizontalVelocity = { x: 0, z: 0 }
      this.verticalVelocity = -0.08
      this.onGround = false
      this.jumpedFrom = undefined
      this.pendingHandledTeleport = true
      const loading = { loading_screen_id: packet.loading_screen_id }
      this.client.queue('serverbound_loading_screen', { type: 1, ...loading })
      this.#requestChunks()
      this.client.queue('player_action', {
        runtime_entity_id: this.client.entityId,
        action: 'dimension_change_ack',
        position: { x: 0, y: 0, z: 0 },
        result_position: { x: 0, y: 0, z: 0 },
        face: -1
      })
      this.client.queue('serverbound_loading_screen', { type: 2, ...loading })
    })
    this.#onPacket('set_entity_motion', packet => {
      if (String(packet.runtime_entity_id) !== String(this.client.entityId)) return
      this.horizontalVelocity = { x: packet.velocity.x, z: packet.velocity.z }
      this.verticalVelocity = packet.velocity.y
      this.jumpedFrom = undefined
      if (packet.velocity.y !== 0) this.onGround = false
    })
    this.#onPacket('correct_player_move_prediction', packet => {
      if (packet.prediction_type !== 'player') return
      this.position = vector(packet.position)
      this.onGround = Boolean(packet.on_ground)
      this.jumpedFrom = undefined
      this.verticalVelocity = this.onGround ? 0 : Number(packet.delta?.y ?? this.verticalVelocity ?? 0)
      // A correction replaces the prediction; its delta includes commanded
      // movement and must not be added again as a fresh knockback impulse.
      this.horizontalVelocity = { x: 0, z: 0 }
      const next = BigInt(packet.tick) + 1n
      if (next > this.tick) this.tick = next
    })
    this.#onPacket('move_player', packet => {
      if (String(packet.runtime_id) === String(this.client.entityId)) {
        this.position = vector(packet.position)
        this.onGround = Boolean(packet.on_ground)
        this.jumpedFrom = undefined
        if (packet.mode === 'teleport') {
          this.inputs?.endNavigation('replaced')
          this.cancelContainer('The Bot was teleported')
          this.stopMining('teleported', 'canceled', false, true)
          this.horizontalVelocity = { x: 0, z: 0 }
          this.pendingHandledTeleport = true
          this.verticalVelocity = this.onGround ? 0 : -0.08
        } else if (this.onGround) {
          this.verticalVelocity = 0
        }
        this.#setAuthoritativeLook(packet)
        const next = BigInt(packet.tick) + 1n
        if (next > this.tick) this.tick = next
      } else {
        // Another player. This packet gives its eyes, add_player its feet (read on BDS 1.26.65.1, #306
        // Q-B3g); entities are kept by their feet, so an attack aims at a player as at any other.
        const entity = this.entities.get(String(packet.runtime_id))
        if (entity) {
          const eyes = vector(packet.position)
          entity.position = { x: eyes.x, y: eyes.y - EYE_HEIGHT, z: eyes.z }
        }
      }
    })
    this.#onPacket('update_block', packet => {
      if (packet.layer !== 0 || this.mining?.state !== 'active') return
      const job = this.mining
      if (job.blockPosition.every((value, index) => value === packet.position[['x', 'y', 'z'][index]]) &&
          packet.block_runtime_id !== job.blockRuntimeId) this.#completeMining()
    })
    for (const event of ['add_player', 'add_entity']) {
      this.#onPacket(event, packet => this.entities.set(String(packet.runtime_id), {
        runtimeId: packet.runtime_id,
        uniqueId: packet.unique_id,
        position: vector(packet.position),
        type: packet.entity_type ?? 'minecraft:player'
      }))
    }
    this.#onPacket('add_item_entity', packet => this.itemDrops.set(String(packet.runtime_entity_id), {
      runtimeId: packet.runtime_entity_id,
      uniqueId: packet.entity_id_self,
      position: vector(packet.position),
      type: 'minecraft:item'
    }))
    this.#onPacket('move_entity', packet => {
      const id = String(packet.runtime_entity_id)
      const entity = this.entities.get(id) ?? this.itemDrops.get(id)
      if (entity) entity.position = vector(packet.position)
    })
    this.#onPacket('move_entity_delta', packet => {
      const id = String(packet.runtime_entity_id)
      const entity = this.entities.get(id) ?? this.itemDrops.get(id)
      if (!entity) return
      // The packet's name is historical: its optional coordinates are absolute
      // in the current schema. Preserve omitted axes from the last update.
      for (const axis of ['x', 'y', 'z']) {
        if (Number.isFinite(packet[axis])) entity.position[axis] = packet[axis]
      }
    })
    this.#onPacket('update_attributes', packet => {
      // Hunger and saturation exist only in the client view; the SDK exposes health alone.
      if (String(packet.runtime_entity_id) !== String(this.client.entityId)) return
      for (const attribute of packet.attributes ?? []) {
        if (VITALS[attribute.name]) this.attributes[VITALS[attribute.name]] = Number(attribute.current)
      }
    })
    this.#onPacket('set_entity_link', packet => {
      const link = packet.link
      if (String(link.rider_entity_id) !== this.uniqueId) return
      if (link.type === 0) {
        if (this.vehicle?.uniqueId === String(link.ridden_entity_id)) this.#leaveVehicle()
        return
      }
      // BDS can repeat the link for the vehicle already ridden; keep its seat
      // offset and any requested exit instead of treating it as a new ride.
      if (this.vehicle?.uniqueId === String(link.ridden_entity_id)) return
      const entity = this.#entityByUniqueId(link.ridden_entity_id)
      // Report the rider's eyes as if standing on the block the vehicle is in,
      // as when boarding from the same level. Using the boarding height made a
      // Bot that boarded from below report a seat inside the boat, and BDS
      // kept pushing the boat up and down. BDS sends the vehicle's movement.
      this.vehicle = { uniqueId: String(link.ridden_entity_id),
        offsetY: entity ? EYE_HEIGHT - (entity.position.y - Math.floor(entity.position.y)) : EYE_HEIGHT }
      this.inputs?.setMovement('stop', undefined, 'mounted a vehicle')
      this.horizontalVelocity = { x: 0, z: 0 }
      this.jumpedFrom = undefined
      this.verticalVelocity = 0
    })
    this.#onPacket('remove_entity', packet => {
      const uniqueId = String(packet.entity_id_self)
      if (this.vehicle?.uniqueId === uniqueId) this.#leaveVehicle()
      for (const known of [this.entities, this.itemDrops]) {
        for (const [runtimeId, entity] of known) {
          if (String(entity.uniqueId) === uniqueId) known.delete(runtimeId)
        }
      }
    })
    this.#onPacket('inventory_content', packet => {
      if (!this.#isPlayerInventory(packet.window_id)) return
      this.inventory = packet.input
      this.inventoryKnown = true
      this.#selectHeldItem()
      this.#announceHeldItem()
    })
    this.#onPacket('inventory_slot', packet => {
      if (!this.#isPlayerInventory(packet.window_id)) return
      this.inventory[packet.slot] = packet.item
      if (packet.slot === this.hotbarSlot) {
        this.#selectHeldItem()
        this.#announceHeldItem()
      }
    })
    // After the handlers above, so that a visit and the inventory cache see the same packets.
    this.#onPacket('container_open', packet => {
      this.openWindow = packet
      this.inputs?.endNavigation('container opened')
    })
    this.#onPacket('container_close', packet => {
      if (this.openWindow?.window_id === packet.window_id) this.openWindow = undefined
    })
    for (const name of ['container_open', 'container_close', 'inventory_content', 'inventory_slot',
      'inventory_transaction', 'item_stack_response']) {
      this.#onPacket(name, packet => this.containerVisit?.handle(name, packet))
    }
    this.#onPacket('player_hotbar', packet => {
      if (!this.#isPlayerInventory(packet.window_id)) return
      this.hotbarSlot = packet.selected_slot
      this.#selectHeldItem()
      this.#announceHeldItem()
    })
    this.#onPacket('mob_equipment', packet => {
      if (String(packet.runtime_entity_id) !== String(this.client.entityId) || !this.#isPlayerInventory(packet.window_id)) return
      this.hotbarSlot = packet.selected_slot
      this.inventory[this.hotbarSlot] = packet.item
      this.#setHeldItem(packet.item)
      this.#announceHeldItem()
    })
    this.#onPacket('set_health', packet => {
      if (Number(packet.health) <= 0) this.#requestRespawn()
      else {
        this.respawnPending = false
        this.respawnReadySent = false
      }
    })
    this.#onPacket('death_info', () => this.#requestRespawn())
    this.#onPacket('respawn', packet => this.#handleRespawn(packet))
    this.client.on('error', error => {
      this.#fail(error)
    })
    this.client.on('kick', packet => {
      this.#fail(new Error(`Kicked: ${packet.message}`))
    })
    this.client.on('close', reason => {
      try {
        this.stopMining('connection closed', 'canceled', true)
      } catch (error) {
        // The close must still be reported, or the Bot would never reconnect.
        this.terminalError ??= error
      }
      this.tickTimers.clearInterval(this.timer)
      this.transportClosed = true
      this.cancelContainer('Bot is not online', 'not_online')
      this.#emitClose(this.terminalError ?? new Error(`Connection closed: ${reason || 'unknown reason'}`))
    })
  }

  // A handler that throws would be an uncaught error inside the client's emit
  // and end the whole runtime process, with every Bot in it (#306 Q-B3i: a
  // teleport with a pitch of 180 did). This Bot's session fails instead: it
  // closes with the error, and the lifecycle reconnects it by its usual rules.
  #onPacket (name, handler) {
    this.client.on(name, packet => {
      try {
        handler(packet)
      } catch (error) {
        this.#failPacket(name, error)
      }
    })
  }

  #failPacket (name, error) {
    const failure = new Error(`Could not handle the ${name} packet: ${error?.message ?? error}`, { cause: error })
    // The one place the cause is kept: the status carries only the message. Only the first failure of a session is
    // written: until the transport closes, a packet that comes every tick would write a line each time.
    if (!this.failureCloseRequested && !this.transportClosed) {
      process.stderr.write(`${JSON.stringify({
        event: 'endbot_session_error', bot: this.profile.name, packet: name, error: failure.message,
        stack: String(error?.stack ?? error)
      })}\n`)
    }
    this.#fail(failure)
    return failure
  }

  #emitClose (error) {
    if (this.disconnecting || this.closeEmitted) return
    this.closeEmitted = true
    this.emit('close', error)
  }

  #fail (error) {
    if (this.transportClosed) return
    this.terminalError ??= error
    this.tickTimers.clearInterval(this.timer)
    if (this.failureCloseRequested) return
    this.failureCloseRequested = true
    this.client?.close('Endbot protocol error')
  }

  #requestRespawn () {
    if (this.respawnPending || !this.client || this.client.status !== 4) return
    this.respawnPending = true
    this.respawnReadySent = false
    this.inputs?.stopAll('died')
    this.cancelContainer('The Bot died')
    this.stopMining('respawning', 'canceled', true)
    this.activeItemUse = undefined
    this.releaseItemUseNextTick = false
    this.pendingInteraction = undefined
    this.interactionStopNextTick = undefined
    this.pendingEntityInteraction = undefined
    this.vehicle = undefined
    this.#sendRespawnAction()
  }

  #sendRespawnAction () {
    this.client.queue('player_action', {
      runtime_entity_id: this.client.entityId,
      action: 'respawn',
      position: { x: 0, y: 0, z: 0 },
      result_position: { x: 0, y: 0, z: 0 },
      face: -1
    })
  }

  #handleRespawn (packet) {
    if (packet.state === 0 && !this.respawnReadySent) {
      this.respawnReadySent = true
      this.client.queue('respawn', {
        position: { x: 0, y: 0, z: 0 },
        state: 2,
        runtime_entity_id: this.client.entityId
      })
      return
    }
    if (packet.state !== 1) return
    this.position = vector(packet.position)
    this.verticalVelocity = 0
    this.horizontalVelocity = { x: 0, z: 0 }
    this.jumpedFrom = undefined
    this.onGround = true
    if (this.respawnPending && this.spawned) this.#sendRespawnAction()
    this.respawnPending = false
  }

  #sendTick () {
    if (!this.position || !this.inputs || this.client.status !== 4) return
    if (this.interactionStopNextTick) {
      this.client.queue('player_action', this.interactionStopNextTick)
      this.interactionStopNextTick = undefined
    }
    if (this.activeItemUse && this.releaseItemUseNextTick) this.#releaseItemUse()
    // A hold releases after holdTicks use transactions, like a timed use.
    if (this.activeItemUse?.holdTicks !== undefined &&
        this.activeItemUse.heldTicks >= this.activeItemUse.holdTicks) this.#releaseItemUse()
    const feet = { x: this.position.x, y: this.position.y - EYE_HEIGHT, z: this.position.z }
    const state = this.inputs.step({ feet, onGround: this.onGround })
    if ((this.activeItemUse?.mode === 'continuous' || this.activeItemUse?.holdTicks !== undefined) &&
        this.inputs.actionRevision('use') !== this.activeItemUse.revision) this.#releaseItemUse()
    if (this.inputs.controllerLeaseExpired() && this.miningLoop) this.stopMining('controller timed out', 'failed')
    const previous = vector(this.position)
    const move = { x: 0, z: 0 }
    if (state.movement === 'forward') move.z = 1
    if (state.movement === 'backward') move.z = -1
    if (state.movement === 'left') move.x = 1
    if (state.movement === 'right') move.x = -1
    const radians = state.yaw * Math.PI / 180
    let speed = state.sprint ? 0.28 : state.sneak ? 0.065 : 0.215
    if (!state.movement) speed = 0
    // A rider follows its vehicle instead of integrating its own movement.
    const vehicle = this.vehicle && this.#entityByUniqueId(this.vehicle.uniqueId)
    if (vehicle) {
      this.position = this.vehicle.exit
        ? { ...this.vehicle.exit.position }
        : { x: vehicle.position.x, y: vehicle.position.y + this.vehicle.offsetY, z: vehicle.position.z }
      speed = 0
    }
    this.position.x += (-Math.sin(radians) * move.z + Math.cos(radians) * move.x) * speed
    this.position.z += (Math.cos(radians) * move.z + Math.sin(radians) * move.x) * speed
    if (!vehicle) {
      this.position.x += this.horizontalVelocity.x
      this.position.z += this.horizontalVelocity.z
    }
    const drag = this.onGround ? 0.6 : 0.91
    this.horizontalVelocity.x *= drag
    this.horizontalVelocity.z *= drag
    const inputData = []
    if (move.z > 0) inputData.push('up')
    if (move.z < 0) inputData.push('down')
    // Key-state flags follow the commanded direction (vanilla key semantics),
    // not the move-vector sign: the vector carries the facing-relative
    // displacement while the flags report which strafe key is held.
    if (state.movement === 'left') inputData.push('left')
    if (state.movement === 'right') inputData.push('right')
    addToggleInputFlags(inputData, state)
    // Jump is a tap, not a hold: only the trigger tick presses the key and
    // later ticks release it, even while predicted airborne. Holding the
    // `jumping` flag for the whole predicted flight makes BDS bunny-hop on
    // every landing, and a consumed `once` action then leaves `jump stop`
    // with nothing to clear. Continuous mode re-triggers every tick, so it
    // keeps holding by re-pressing instead of by predicted state.
    const startedJump = state.triggered.includes('jump') || state.navigationJump === true
    // With the key still down BDS jumps again on the landing tick and never reports a landing, so the
    // prediction would fall on and a held jump would count once. While nothing from BDS has moved the Bot
    // since it left the ground, it lands where it took off, as it does on level ground; BDS corrects the rest.
    if (startedJump && !this.onGround && this.jumpedFrom !== undefined && this.verticalVelocity < 0 &&
        this.position.y <= this.jumpedFrom) {
      this.position.y = this.jumpedFrom
      this.verticalVelocity = 0
      this.onGround = true
    }
    if (startedJump && this.onGround) {
      this.verticalVelocity = 0.42
      this.onGround = false
      this.jumpedFrom = this.position.y
      this.inputs.countHit('jump', this.inputs.actionRevision('jump'))
    }
    if (!this.onGround && !vehicle) {
      this.position.y += this.verticalVelocity
      this.verticalVelocity = (this.verticalVelocity - 0.08) * 0.98
    }
    addJumpInputFlags(inputData, { started: startedJump, airborne: startedJump })
    if (this.pendingHandledTeleport) {
      inputData.push('handled_teleport')
      this.pendingHandledTeleport = false
      this.inputs?.teleported()
    }
    if (this.onGround) inputData.push('vertical_collision')
    let transaction
    const blockActions = this.#miningTick(inputData)
    if (this.pendingInteraction) {
      const interaction = this.pendingInteraction
      this.pendingInteraction = undefined
      inputData.push('item_interact')
      transaction = interaction.transaction
      this.interactionStopNextTick = interaction.stopAction
      if (interaction.job !== undefined) this.inputs.countHit('interact', interaction.job)
    }
    if (state.triggered.includes('attack') && !this.#aimRepeated('attack', this.inputs)) this.#attack(inputData, state)
    if (state.triggered.includes('interact')) this.#aimRepeated('interact', this.inputs)
    // A repeated aim turned the Bot this tick; the click below must carry that look.
    if (this.pendingEntityInteraction) Object.assign(state, this.inputs.look())
    if (state.triggered.includes('use') && !this.activeItemUse && hasUsableHeldItem(this.heldItem)) {
      const mode = this.inputs.actionMode('use') ?? 'once'
      // Block interaction and air use share one packed transaction per tick.
      this.activeItemUse = { hotbarSlot: this.hotbarSlot, heldItem: this.heldItem, mode,
        revision: this.inputs.actionRevision('use'), timed: this.inputs.hasTimedUse(), starting: true,
        holdTicks: this.inputs.holdTicks('use'), heldTicks: 0 }
    }
    if (state.triggered.includes('use') && !hasUsableHeldItem(this.heldItem) &&
        this.inputs.actionMode('use') !== 'interval') this.inputs.cancelTimedUse()
    if (this.activeItemUse && !transaction) {
      if (this.activeItemUse.starting) {
        inputData.push('start_using_item')
        this.inputs.startTimedUse(this.activeItemUse.revision)
      }
      inputData.push('item_interact')
      transaction = createUseInput({
        hotbarSlot: this.hotbarSlot,
        heldItem: this.heldItem,
        position: this.position,
        triggerType: this.activeItemUse.starting ? 'player_input' : 'simulation_tick'
      })
      this.activeItemUse.starting = false
      this.activeItemUse.heldTicks += 1
      this.releaseItemUseNextTick = this.activeItemUse.mode !== 'continuous' &&
        this.activeItemUse.holdTicks === undefined
    }
    this.client.queue('player_auth_input', {
      pitch: state.pitch,
      yaw: state.yaw,
      position: vector(this.position),
      move_vector: move,
      head_yaw: state.yaw,
      input_data: inputData,
      input_mode: 'mouse',
      play_mode: 'normal',
      interaction_model: 'crosshair',
      interact_rotation: { x: state.pitch, z: state.yaw },
      tick: this.tick,
      delta: { x: this.position.x - previous.x, y: this.position.y - previous.y, z: this.position.z - previous.z },
      transaction,
      item_stack_request: undefined,
      block_action: blockActions,
      vehicle_rotation: undefined,
      predicted_vehicle: undefined,
      analogue_move_vector: move,
      camera_orientation: this.#lookVector(state),
      raw_move_vector: move
    })
    if (this.pendingEntityInteraction) this.#sendEntityInteraction()
    if (vehicle && this.vehicle.exit && !this.vehicle.leaving && --this.vehicle.exit.ticks === 0) this.#sendLeave(vehicle)
    else if (this.vehicle?.leaving !== undefined && this.tick >= this.vehicle.leaving) this.#leaveVehicle()
    this.tick += 1n
  }

  #lookVector ({ yaw, pitch }) {
    const y = -Math.sin(pitch * Math.PI / 180)
    const horizontal = Math.cos(pitch * Math.PI / 180)
    return { x: -Math.sin(yaw * Math.PI / 180) * horizontal, y, z: Math.cos(yaw * Math.PI / 180) * horizontal }
  }

  #requestChunks () {
    this.client.queue('request_chunk_radius', { chunk_radius: this.chunkRadius, max_radius: this.chunkRadius })
  }

  #setAuthoritativeLook (packet) {
    const rotation = serverRotation(packet)
    if (!rotation) return
    this.authoritativeLook = rotation
    this.inputs?.setLook(rotation.yaw, rotation.pitch)
  }

  #releaseItemUse () {
    if (!this.activeItemUse) return
    const use = this.activeItemUse
    this.activeItemUse = undefined
    this.releaseItemUseNextTick = false
    if (use.holdTicks !== undefined) this.inputs?.finishHold(use.revision)
    if (use.starting) return // A deferred use has not pressed the button yet.
    // A press counts when it ends, so the last counted hold is not cut short.
    this.inputs?.countHit('use', use.revision)
    if (!this.client || this.transportClosed || this.client.status !== 4 || !this.position) return
    this.client.queue('inventory_transaction', createReleaseTransaction({
      hotbarSlot: use.hotbarSlot,
      heldItem: use.heldItem,
      position: this.position
    }))
  }

  // With a sight list (#306 B3) only an entity on it is picked: one behind a
  // block is swung at like empty air.
  #attack (inputData, state) {
    const target = this.#target(state, state.sights?.attack)
    if (!target) {
      inputData.push('missed_swing')
      this.client.queue('animate', { action_id: 'swing_arm', runtime_entity_id: this.client.entityId, data: 0, has_swing_source: false })
      return
    }
    // A counted crosshair attack counts the swings that reached an entity.
    this.inputs.countHit('attack', this.inputs.actionRevision('attack'))
    this.client.queue('interact', createEntityMouseOver(target.runtimeId))
    this.client.queue('inventory_transaction', createAttackTransaction({
      runtimeId: target.runtimeId,
      hotbarSlot: this.hotbarSlot,
      heldItem: this.heldItem,
      position: this.position
    }))
    this.client.queue('animate', {
      action_id: 'swing_arm',
      runtime_entity_id: this.client.entityId,
      data: 0,
      has_swing_source: false
    })
  }

  #isPlayerInventory (windowId) {
    return windowId === 0 || windowId === 'inventory'
  }

  #selectHeldItem () {
    this.#setHeldItem(this.inventory[this.hotbarSlot] ?? EMPTY_ITEM)
  }

  #announceHeldItem (force = false) {
    if (!this.spawned || this.disconnecting || this.transportClosed || this.client?.status !== 4) return
    const previous = this.announcedEquipment
    const offhand = this.equipment[0] ?? EMPTY_ITEM
    if (!sameItem(previous?.offhand, offhand)) {
      this.client.queue('mob_equipment', { runtime_entity_id: this.client.entityId,
        item: offhand, slot: 0, selected_slot: 0, window_id: 'offhand' })
    }
    if (!force && previous?.slot === this.hotbarSlot && sameItem(previous.item, this.heldItem) && sameItem(previous.offhand, offhand)) return
    // Track what observers were told separately from the inventory cache.
    // Native deltas can arrive before an identical plugin observation.
    this.client.queue('mob_equipment', { runtime_entity_id: this.client.entityId,
      item: this.heldItem, slot: this.hotbarSlot, selected_slot: this.hotbarSlot, window_id: 'inventory' })
    this.announcedEquipment = { slot: this.hotbarSlot, item: structuredClone(this.heldItem), offhand: structuredClone(offhand) }
  }

  #setHeldItem (item) {
    // Pickups into an empty selected slot and broken tools change the held item;
    // BDS restarts break progress for a new tool, so the runtime does too.
    if (Number(this.heldItem.network_id) !== Number(item.network_id)) this.#restartMining()
    if (this.clickSettling && !sameItem(this.clickSettling.item, item)) this.clickSettling = undefined
    this.heldItem = item
    if (!this.activeItemUse) return
    const use = this.activeItemUse
    if (use.hotbarSlot !== this.hotbarSlot || !hasUsableHeldItem(item) ||
        ['network_id', 'metadata', 'stack_id'].some(key => use.heldItem[key] !== item[key])) {
      // The server consumed/replaced the item. Do not release or keep using
      // the stale stack; continuous mode may start the current item next tick.
      this.activeItemUse = undefined
      this.releaseItemUseNextTick = false
      if (use.holdTicks !== undefined) this.inputs?.finishHold(use.revision)
      if (!use.starting) this.inputs?.countHit('use', use.revision)
      // An interval action is a repeating command, not one press for this stack:
      // it keeps its schedule and uses whatever is held at the next trigger.
      if (this.inputs?.actionMode('use') !== 'interval' &&
          (use.hotbarSlot !== this.hotbarSlot || !hasUsableHeldItem(item) ||
            use.heldItem.network_id !== item.network_id)) this.inputs?.cancelTimedUse()
    } else {
      use.heldItem = item
    }
  }

  // The entity nearest the crosshair, within 20 degrees of the look and 4.5 blocks.
  // this.position is already the eye (see EYE_HEIGHT); an entity's is its feet, another player's too.
  // `visible`, when given, holds the runtime IDs in the Bot's line of sight.
  #target (state, visible = undefined) {
    const look = this.#lookVector(state)
    let best
    for (const entity of this.entities.values()) {
      if (visible && !visible.has(String(entity.runtimeId))) continue
      const delta = { x: entity.position.x - this.position.x, y: entity.position.y + 1 - this.position.y, z: entity.position.z - this.position.z }
      const distance = Math.hypot(delta.x, delta.y, delta.z)
      if (distance > 4.5 || distance < 0.01) continue
      const alignment = (delta.x * look.x + delta.y * look.y + delta.z * look.z) / distance
      if (alignment < 0.94) continue
      if (!best || alignment > best.alignment) best = { ...entity, alignment }
    }
    return best
  }
}

export function createSessionFactory (options) {
  return profile => new BedrockSession(profile, options)
}
