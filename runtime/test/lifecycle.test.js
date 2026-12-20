// Copyright 2026 amatouhake and Endbot contributors
// SPDX-License-Identifier: Apache-2.0

import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'

import { BotLifecycle } from '../src/lifecycle.js'
import { BedrockSession } from '../src/protocol-session.js'
import { ProfileStore } from '../src/profile-store.js'

class FakeSession extends EventEmitter {
  constructor (profile) { super(); this.profile = profile; this.disconnects = []; this.inputSnapshots = []; this.slot = 0; this.interactions = []; this.drops = [] }
  async connect () {}
  async disconnect (reason) { this.disconnects.push(reason) }
  applyInputs (inputs) { this.inputSnapshots.push(inputs.snapshot()) }
  selectedHotbarSlot () { return this.slot }
  selectHotbar (slot) { this.slot = slot }
  swap (a, b) { this.exchange = [a, b]; return { slotA: a, slotB: b } }
  hold (item) { this.requestedItem = item; return { found: true, sourceSlot: 14, selectedHotbarSlot: 1 } }
  interactBlock (interaction) { this.interactions.push(interaction) }
  hasOpenWindow () { return this.openWindow !== undefined }
  drop (options) { this.drops.push(options); return { droppedSlots: 1, droppedCount: 5, drops: [{ slot: '12', item: 'minecraft:stone', count: 5 }] } }
  setChunkRadius (radius) { this.radius = radius; this.serverChunkRadius = undefined }
  startMining (target) { this.mining = { state: 'active', ...target } }
  startMiningLoop (durationTicks, blockCount) {
    this.mining = { state: 'waiting', continuous: true, loopId: 'test-loop', blocksBroken: 0,
      ...(durationTicks === undefined ? {} : { remainingTicks: durationTicks }),
      ...(blockCount === undefined ? {} : { blockCount }) }
  }
  continueMining ({ loopId, ...target }) {
    if (loopId === this.mining?.loopId) this.mining = { ...this.mining, ...target, state: 'active' }
  }
  stopMining (reason = 'stopped') { if (this.mining) this.mining = { ...this.mining, state: 'canceled', reason } }
  miningStatus () { return this.mining ?? null }
  nearbyEntities (filter) {
    this.entityFilter = filter
    return [{ runtimeId: '20', type: 'minecraft:cow', distance: 2 }]
  }
  recipe (item) {
    this.recipeItem = item
    return { item, crafting: [], smelting: [] }
  }
  interactEntity (target) { this.entityTarget = target; return { runtimeId: '20', type: 'minecraft:cow', distance: 2 } }
  attackEntity (target) { this.entityTarget = target; return { runtimeId: '20', type: 'minecraft:cow', distance: 2 } }
  vehicleStatus () { return this.vehicle ?? null }
  dismount (exit) { this.exit = exit; return { runtimeId: '30', type: 'minecraft:minecart' } }
}

function fixture (options = {}) {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'endbot-lifecycle-'))
  test.after(() => fs.rmSync(directory, { recursive: true }))
  const sessions = []
  const lifecycle = new BotLifecycle({
    store: new ProfileStore(directory),
    sessionFactory: profile => {
      const session = new FakeSession(profile)
      sessions.push(session)
      return session
    },
    reconnect: { initialDelayMs: 5, maximumDelayMs: 10, maximumAttempts: 2, sessionReplacementDelayMs: 0 },
    ...options
  })
  return { lifecycle, sessions }
}

function protocolFixture (t) {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'endbot-lifecycle-protocol-'))
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }))
  const client = new EventEmitter()
  client.status = 4
  client.entityId = 7n
  client.queue = () => {}
  client.close = () => queueMicrotask(() => client.emit('close'))
  client.disconnect = () => queueMicrotask(() => client.emit('close'))
  let session
  const lifecycle = new BotLifecycle({
    store: new ProfileStore(directory),
    sessionFactory: profile => {
      session = new BedrockSession(profile, {
        protocolLoader: async () => ({ createClient: () => client }),
        ownerPrivateKeyPath: path.join(directory, 'owner-private.pem'),
        ownerPublicKeyPath: path.join(directory, 'owner-public.pem'),
        localAuthIssuer: 'endbot-test',
        localAuthAudience: 'endstone-test',
        serverHost: 'localhost',
        serverPort: 19132,
        gameVersion: '1.26.70',
        connectTimeoutMs: 1000
      })
      return session
    },
    reconnect: { initialDelayMs: 5, maximumDelayMs: 10, maximumAttempts: 2, sessionReplacementDelayMs: 0 }
  })
  t.after(() => lifecycle.close())
  return { lifecycle, client, session: () => session }
}

const turn = () => new Promise(resolve => setImmediate(resolve))
const wait = milliseconds => new Promise(resolve => setTimeout(resolve, milliseconds))
// Timers run about every 15 ms on Windows, so a fixed wait for short delays is a race: wait for the state instead.
const until = async (condition, seconds = 5) => {
  const deadline = Date.now() + seconds * 1000
  while (!condition() && Date.now() < deadline) await wait(2)
  assert.ok(condition(), 'the expected state did not come')
}

test('a Bot waits for a starting BDS without using up its attempts, and only for so long (BOT-033)', async () => {
  const notReady = Object.assign(new Error('still starting'), { code: 'bds_not_ready' })
  const failing = (limit) => {
    const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'endbot-lifecycle-'))
    test.after(() => fs.rmSync(directory, { recursive: true }))
    const tries = []
    const lifecycle = new BotLifecycle({
      store: new ProfileStore(directory),
      sessionFactory: profile => {
        const session = new FakeSession(profile)
        session.connect = async () => {
          tries.push(Date.now())
          if (tries.length <= 6) throw notReady
        }
        return session
      },
      reconnect: { initialDelayMs: 1, maximumDelayMs: 1, maximumAttempts: 2, sessionReplacementDelayMs: 0, notReadyDelayMs: 2, notReadyLimitMs: limit }
    })
    return { lifecycle, tries }
  }

  // Six tries against BDS with room for two attempts: it still gets there, and starts with its attempts unspent.
  const patient = failing(60_000)
  await patient.lifecycle.spawn('Alice')
  for (let i = 0; i < 200 && patient.lifecycle.status('Alice').connectionState !== 'online'; i += 1) await wait(2)
  assert.equal(patient.lifecycle.status('Alice').connectionState, 'online')
  assert.equal(patient.tries.length, 7)
  assert.equal(patient.lifecycle.status('Alice').reconnectAttempt, 0)

  // Past the limit the ordinary attempts decide.
  const limited = failing(0)
  await limited.lifecycle.spawn('Alice')
  for (let i = 0; i < 200 && limited.lifecycle.status('Alice').connectionState !== 'failed'; i += 1) await wait(2)
  assert.equal(limited.lifecycle.status('Alice').connectionState, 'failed')
  assert.equal(limited.tries.length, 3)
})

test('swap and hold require online sessions and validated control parameters', async () => {
  const { lifecycle, sessions } = fixture()
  await lifecycle.spawn('Alice')
  await turn()
  assert.equal(lifecycle.swap('Alice', 10, 2).slotA, 10)
  assert.deepEqual(sessions[0].exchange, [10, 2])
  assert.equal(lifecycle.hold('Alice', 'minecraft:stone').sourceSlot, 14)
  assert.equal(sessions[0].requestedItem, 'minecraft:stone')
  for (const slot of [0, 37, 1.5, '1', true, undefined]) assert.throws(() => lifecycle.swap('Alice', slot, 2))
  for (const item of [undefined, 1, 'Stone', 'custom:stone']) assert.throws(() => lifecycle.hold('Alice', item))
  await lifecycle.despawn('Alice')
  assert.throws(() => lifecycle.swap('Alice', 1, 2))
  assert.throws(() => lifecycle.hold('Alice', 'stone'))
  await lifecycle.close()
})

test('a recipe query reads an online session without needing it to be idle', async () => {
  const { lifecycle, sessions } = fixture()
  await lifecycle.spawn('Alice')
  await turn()
  const answer = lifecycle.recipe('Alice', 'minecraft:stick')
  assert.equal(sessions[0].recipeItem, 'minecraft:stick')
  assert.deepEqual(answer.recipe, { item: 'minecraft:stick', crafting: [], smelting: [] })
  assert.equal(answer.connectionState, 'online')
  await lifecycle.despawn('Alice')
  assert.throws(() => lifecycle.recipe('Alice', 'minecraft:stick'), /not online/)
  await lifecycle.close()
})

test('entity operations validate selectors and report the vehicle in status', async () => {
  const { lifecycle, sessions } = fixture()
  await lifecycle.spawn('Alice')
  await turn()
  assert.equal(lifecycle.entities('Alice').entities[0].type, 'minecraft:cow')
  // No limit leaves the session's own default; a limit of 1 to 64 goes with the selector.
  assert.deepEqual(sessions[0].entityFilter, { runtimeId: undefined, type: undefined })
  lifecycle.entities('Alice', { type: 'cow' }, 64)
  assert.deepEqual(sessions[0].entityFilter, { runtimeId: undefined, type: 'cow', limit: 64 })
  lifecycle.entities('Alice', {}, 1)
  assert.equal(sessions[0].entityFilter.limit, 1)
  for (const limit of [0, 65, 2.5, '10', null, NaN, -1]) {
    assert.throws(() => lifecycle.entities('Alice', {}, limit), /Entity list limit must be from 1 to 64/)
  }
  assert.equal(lifecycle.interactEntity('Alice', { type: 'cow' }).entity.runtimeId, '20')
  assert.deepEqual(sessions[0].entityTarget, { runtimeId: undefined, type: 'cow' })
  lifecycle.interactEntity('Alice', { runtimeId: '20' })
  assert.deepEqual(sessions[0].entityTarget, { runtimeId: '20', type: undefined })
  for (const selector of [{ runtimeId: 20 }, { runtimeId: '-1' }, { type: 'Cow' }, { type: 'a b' },
    { runtimeId: '20', type: 'cow' }]) {
    assert.throws(() => lifecycle.interactEntity('Alice', selector))
  }
  // #306 B3: a sight list goes to the session as a set, and only a list of runtime IDs is one.
  lifecycle.interactEntity('Alice', { type: 'cow' }, ['20', '21'])
  assert.deepEqual(sessions[0].entityTarget, { runtimeId: undefined, type: 'cow', visible: new Set(['20', '21']) })
  lifecycle.attackEntity('Alice', { runtimeId: '20' }, [])
  assert.deepEqual(sessions[0].entityTarget, { runtimeId: '20', type: undefined, visible: new Set() })
  lifecycle.attackEntity('Alice', { runtimeId: '20' })
  assert.deepEqual(sessions[0].entityTarget, { runtimeId: '20', type: undefined })
  for (const visible of ['20', [20], ['-1'], ['a'], Array(1025).fill('1'), null]) {
    assert.throws(() => lifecycle.attackEntity('Alice', { type: 'cow' }, visible), /Invalid sight list/)
    assert.throws(() => lifecycle.action('Alice', 'attack', 'continuous', undefined, undefined, undefined,
      { type: 'cow' }, undefined, visible), /Invalid sight list/)
  }
  const started = lifecycle.action('Alice', 'attack', 'continuous', undefined, undefined, undefined, { type: 'cow' },
    undefined, ['20'])
  const job = started.inputs.actions.attack.job
  // Status does not show the list.
  assert.deepEqual(started.inputs.actions.attack.target, { type: 'cow' })
  assert.equal(lifecycle.sight('Alice', { action: 'attack', job, visible: [] }).current, true)
  assert.equal(lifecycle.sight('Alice', { action: 'attack', job: job + 1, visible: [] }).current, false)
  assert.throws(() => lifecycle.sight('Alice', { action: 'jump', job, visible: [] }), /Invalid action/)
  assert.throws(() => lifecycle.sight('Alice', { action: 'attack', job: '1', visible: [] }), /Invalid job/)
  assert.throws(() => lifecycle.sight('Alice', { action: 'attack', job }), /Invalid sight list/)
  lifecycle.action('Alice', 'attack', 'stop')
  assert.equal(lifecycle.sight('Alice', { action: 'attack', job, visible: [] }).current, false)
  // An attack without a target takes a list and reports of it; a jump takes none.
  const plain = lifecycle.action('Alice', 'attack', 'continuous', undefined, undefined, undefined, undefined,
    undefined, ['20']).inputs.actions.attack
  assert.equal(plain.target, undefined)
  assert.equal(lifecycle.sight('Alice', { action: 'attack', job: plain.job, visible: ['21'] }).current, true)
  assert.throws(() => lifecycle.action('Alice', 'jump', 'continuous', undefined, undefined, undefined, undefined,
    undefined, ['20']), /sight list/)
  lifecycle.action('Alice', 'attack', 'stop')
  assert.equal(lifecycle.status('Alice').vehicle, null)
  sessions[0].vehicle = { type: 'minecraft:minecart', runtimeId: '30' }
  assert.equal(lifecycle.status('Alice').vehicle.type, 'minecraft:minecart')
  assert.equal(lifecycle.dismount('Alice').vehicle.runtimeId, '30')
  lifecycle.dismount('Alice', { x: 1.5, y: 64, z: 0.5, extra: true })
  assert.deepEqual(sessions[0].exit, { x: 1.5, y: 64, z: 0.5 })
  for (const exit of [{ x: 1, y: 0 }, { x: '1', y: 0, z: 0 }, { x: Infinity, y: 0, z: 0 }, 3, null]) {
    assert.throws(() => lifecycle.dismount('Alice', exit), /dismount exit/)
  }
  await lifecycle.despawn('Alice')
  assert.throws(() => lifecycle.entities('Alice'))
  assert.equal(lifecycle.status('Alice').vehicle, null)
  await lifecycle.close()
})

test('continuous mining routes start/continue, survives movement and ignores a stale stop', async () => {
  const { lifecycle } = fixture()
  await lifecycle.spawn('Alice')
  await turn()
  const { loopId } = lifecycle.mine('Alice', { mode: 'start' }).mining
  const target = { blockPosition: [0, 64, 2], blockRuntimeId: 42, face: 2, yaw: 40, pitch: 20 }
  lifecycle.mine('Alice', { mode: 'continue', loopId, ...target })
  assert.deepEqual(lifecycle.status('Alice').inputs.look, { yaw: 0, pitch: 0 })
  lifecycle.mine('Alice', { mode: 'stop', loopId: 'old-loop' })
  assert.equal(lifecycle.status('Alice').mining.state, 'active')
  lifecycle.move('Alice', 'forward')
  assert.equal(lifecycle.status('Alice').mining.state, 'active')
  await lifecycle.close()
})

test('mining clears conflicting inputs, continues through other operations, and is canceled only by stops', async () => {
  const { lifecycle, sessions } = fixture()
  await lifecycle.spawn('Alice')
  await turn()
  lifecycle.move('Alice', 'forward')
  lifecycle.action('Alice', 'attack', 'continuous')
  const target = { blockPosition: [0, 64, 2], blockRuntimeId: 42, face: 2, yaw: 20, pitch: 5 }
  const started = lifecycle.mine('Alice', target)
  assert.equal(started.mining.state, 'active')
  assert.equal(started.inputs.movement, null)
  assert.deepEqual(started.inputs.actions, {})
  assert.deepEqual(started.inputs.look, { yaw: 20, pitch: 5 })
  assert.throws(() => lifecycle.mine('Alice', { ...target, pitch: 100 }), /Invalid/)
  for (const operation of [() => lifecycle.look('Alice', 0, 0), () => lifecycle.move('Alice', 'left'),
    () => lifecycle.action('Alice', 'use', 'once'), () => lifecycle.action('Alice', 'attack', 'continuous')]) {
    lifecycle.mine('Alice', target)
    operation()
    assert.equal(lifecycle.status('Alice').mining.state, 'active')
  }
  for (const cancel of [() => lifecycle.stop('Alice'), () => lifecycle.mine('Alice', { mode: 'stop' })]) {
    lifecycle.mine('Alice', target)
    cancel()
    assert.equal(lifecycle.status('Alice').mining.state, 'canceled')
  }
  await lifecycle.despawn('Alice')
  assert.throws(() => lifecycle.mine('Alice', target), /not online/)
  await lifecycle.resume('Alice')
  await turn()
  assert.equal(lifecycle.status('Alice').mining, null)
  assert.equal(sessions.length, 2)
  await lifecycle.close()
})

test('Bot radius overrides apply live in isolation and default restores shared configuration', async () => {
  const { lifecycle, sessions } = fixture({ chunkRadius: 6 })
  await lifecycle.spawn('Alice')
  await lifecycle.spawn('Bob')
  await turn()
  assert.equal((await lifecycle.radius('Alice')).chunkRadius, 6)
  const updated = await lifecycle.radius('Alice', 12)
  assert.equal(updated.chunkRadiusSource, 'bot')
  assert.equal(updated.chunkRadius, 12)
  assert.equal(sessions[0].radius, 12)
  assert.equal(lifecycle.status('Bob').chunkRadius, 6)
  assert.equal(sessions[1].radius, undefined)
  assert.equal(sessions.length, 2)
  sessions[0].serverChunkRadius = 10
  assert.equal((await lifecycle.radius('Alice')).serverChunkRadius, 10)
  const reset = await lifecycle.radius('Alice', 'default')
  assert.equal(reset.chunkRadius, 6)
  assert.equal(reset.chunkRadiusSource, 'default')
  assert.equal(sessions[0].radius, 6)
  assert.equal(reset.serverChunkRadius, null)
})

test('offline radius survives reconnect, rename and runtime restart with a different default', async () => {
  const { lifecycle, sessions } = fixture({ chunkRadius: 6 })
  const spawned = await lifecycle.spawn('Alice')
  await turn()
  await lifecycle.despawn('Alice')
  await lifecycle.radius('Alice', 16)
  assert.equal(sessions.length, 1)
  await lifecycle.resume('Alice')
  await turn()
  assert.equal(sessions[1].profile.chunkRadius, 16)
  await lifecycle.rename('Alice', 'Builder')
  await turn()
  assert.equal(sessions[2].profile.chunkRadius, 16)
  await lifecycle.close()
  const store = new ProfileStore(lifecycle.store.directory)
  const restarted = new BotLifecycle({ store, chunkRadius: 8, sessionFactory: profile => new FakeSession(profile) })
  assert.equal(restarted.status('Builder').identityId, spawned.identityId)
  assert.equal(restarted.status('Builder').chunkRadius, 16)
  await restarted.radius('Builder', 'default')
  assert.equal(restarted.status('Builder').chunkRadius, 8)
  await restarted.close()
})

test('radius storage failure and invalid values leave the live Bot unchanged', async () => {
  const { lifecycle, sessions } = fixture()
  await lifecycle.spawn('Alice')
  await turn()
  for (const value of [null, true, '12', 'auto', 1, 33, 2.5]) {
    await assert.rejects(lifecycle.radius('Alice', value), /chunkRadius/)
  }
  const update = lifecycle.store.update.bind(lifecycle.store)
  lifecycle.store.update = () => { throw new Error('disk full') }
  await assert.rejects(lifecycle.radius('Alice', 12), /disk full/)
  lifecycle.store.update = update
  assert.equal(lifecycle.status('Alice').chunkRadius, 5)
  assert.equal(sessions[0].radius, undefined)
  await assert.rejects(lifecycle.radius('Missing', 12), error => error.code === 'not_found')
  assert.equal(lifecycle.store.list().length, 1)
})

test('implicit spawn creates once, isolates multiple bots, and despawn disables reconnect', async () => {
  const { lifecycle, sessions } = fixture()
  const alice = await lifecycle.spawn('Alice')
  const bob = await lifecycle.spawn('Bob')
  await turn()
  assert.notEqual(alice.identityId, bob.identityId)
  assert.equal(lifecycle.status('Alice').connectionState, 'online')
  lifecycle.move('Alice', 'forward')
  assert.equal(lifecycle.status('Alice').inputs.movement, 'forward')
  assert.equal(lifecycle.status('Bob').inputs.movement, null)
  await lifecycle.despawn('Alice')
  sessions[0].emit('close', new Error('late close'))
  assert.equal(lifecycle.status('Alice').desiredState, 'offline')
  assert.equal(lifecycle.status('Alice').connectionState, 'offline')
})

test('hotbar interaction and drop target only the named live session', async () => {
  const { lifecycle, sessions } = fixture()
  await lifecycle.spawn('Alice')
  await lifecycle.spawn('Bob')
  await turn()

  assert.equal(lifecycle.hotbar('Alice', 4).selectedHotbarSlot, 4)
  lifecycle.interact('Alice', { blockPosition: [1, 64, 2], blockRuntimeId: 42, face: 1 })
  const result = lifecycle.drop('Alice', true)
  assert.equal(result.droppedCount, 5)
  assert.equal(result.drops[0].slot, '12')
  lifecycle.drop('Alice', { selector: 'minecraft:stone', count: 7 })

  assert.equal(sessions[0].slot, 3)
  assert.deepEqual(sessions[0].interactions, [{ blockPosition: [1, 64, 2], blockRuntimeId: 42, face: 1 }])
  assert.deepEqual(sessions[0].drops, [{ stack: true }, { selector: 'minecraft:stone', count: 7 }])
  assert.equal(sessions[1].slot, 0)
  assert.deepEqual(sessions[1].interactions, [])
  assert.deepEqual(sessions[1].drops, [])
})

test('a container visit stops the running inputs and refuses other actions until it closes', async () => {
  const { lifecycle, sessions } = fixture()
  await lifecycle.spawn('Alice')
  const [session] = sessions
  let finish
  session.visitContainer = options => {
    session.visited = options
    session.usingContainer = true
    return new Promise((resolve, reject) => { finish = { resolve, reject } }).finally(() => { session.usingContainer = false })
  }
  session.cancelContainer = reason => finish.reject(new Error(reason))
  const visit = { blockPosition: [1, 64, 2], blockRuntimeId: 5, face: 2, blockName: 'minecraft:chest' }

  lifecycle.flag('Alice', 'sneak', true)
  await assert.rejects(lifecycle.container('Alice', visit), /sneaking/)
  assert.equal(session.visited, undefined)
  lifecycle.flag('Alice', 'sneak', false)

  lifecycle.move('Alice', 'forward')
  lifecycle.action('Alice', 'attack', 'continuous')
  session.mining = { state: 'active' }
  await assert.rejects(lifecycle.container('Alice', { ...visit, blockName: 'minecraft:stone' }), /Not a container/)
  await assert.rejects(lifecycle.container('Alice', { ...visit, move: { direction: 'take', selector: 'all', count: 1 } }))
  await assert.rejects(lifecycle.container('Alice',
    { ...visit, blockName: 'minecraft:furnace', move: { direction: 'put', selector: 'all' } }), /put all/)
  await assert.rejects(lifecycle.container('Alice',
    { ...visit, move: { direction: 'put', selector: 'minecraft:coal', fuel: true } }), /no fuel slot/)
  await assert.rejects(lifecycle.container('Alice',
    { ...visit, move: { direction: 'put', selector: 'minecraft:raw_iron', input: true } }), /no input slot/)
  assert.equal(session.mining.state, 'active')
  assert.equal(lifecycle.status('Alice').inputs.movement, 'forward')
  const opened = lifecycle.container('Alice', visit)
  const inputs = session.inputSnapshots.at(-1)
  assert.equal(session.mining.reason, 'container opened')
  assert.equal(inputs.movement, null)
  assert.ok([undefined, 'stop'].includes(inputs.actions.attack?.mode))
  const busy = { code: 'busy' }
  assert.throws(() => lifecycle.move('Alice', 'forward'), busy)
  assert.throws(() => lifecycle.drop('Alice'), busy)
  assert.throws(() => lifecycle.swap('Alice', 1, 2), busy)
  await assert.rejects(lifecycle.container('Alice', visit), busy)
  lifecycle.move('Alice', 'stop')
  finish.resolve({ available: 0, moved: [], movedCount: 0, size: 27, slots: [] })
  assert.equal((await opened).container.size, 27)

  lifecycle.move('Alice', 'forward')
  const second = lifecycle.container('Alice', visit)
  lifecycle.stop('Alice')
  await assert.rejects(second, /stopped/)
})

test('crafting stops the running inputs, checks the request first and passes the table on', async () => {
  const { lifecycle, sessions } = fixture()
  await lifecycle.spawn('Alice')
  const [session] = sessions
  session.craft = async options => { session.crafted = options; return { item: options.item, made: 4, crafts: 1 } }
  const table = { blockPosition: [1, 64, 2], blockRuntimeId: 5, face: 1, blockName: 'minecraft:crafting_table' }

  lifecycle.move('Alice', 'forward')
  await assert.rejects(lifecycle.craft('Alice', { item: 'stick' }), /Invalid item/)
  await assert.rejects(lifecycle.craft('Alice', { item: 'minecraft:stick', count: 0 }), /Craft count/)
  await assert.rejects(lifecycle.craft('Alice', { item: 'minecraft:stick', ...table, blockName: 'minecraft:chest' }),
    /Not a crafting table/)
  assert.equal(lifecycle.status('Alice').inputs.movement, 'forward')
  lifecycle.flag('Alice', 'sneak', true)
  await assert.rejects(lifecycle.craft('Alice', { item: 'minecraft:stick', ...table }), /sneaking/)
  // The Bot's own grid opens whether it sneaks or not.
  const own = await lifecycle.craft('Alice', { item: 'minecraft:stick', count: 4 })
  assert.equal(own.craft.made, 4)
  assert.equal(session.crafted.blockName, undefined)
  assert.equal(session.inputSnapshots.at(-1).movement, null)
  lifecycle.flag('Alice', 'sneak', false)
  await lifecycle.craft('Alice', { item: 'minecraft:stick', ...table })
  assert.deepEqual(session.crafted, { item: 'minecraft:stick', count: undefined, with: undefined, ...table })
})

test('an error after the login closes that session before the Bot connects again', async () => {
  // #306 Q-B3i: the session was dropped while still open, and the retry joined beside it as "Alice(2)".
  const events = []
  class Failing extends FakeSession {
    async connect () { events.push('connect') }
    async disconnect (reason) { events.push(`disconnect: ${reason}`) }
    applyInputs (inputs) {
      if (events.filter(event => event === 'connect').length === 1) throw new Error('inputs could not be attached')
      super.applyInputs(inputs)
    }
  }
  const sessions = []
  const { lifecycle } = fixture({
    sessionFactory: profile => { const session = new Failing(profile); sessions.push(session); return session }
  })
  lifecycle.spawn('Alice')
  await until(() => lifecycle.status('Alice').connectionState === 'reconnecting')
  assert.equal(lifecycle.status('Alice').lastError, 'inputs could not be attached')
  await until(() => lifecycle.status('Alice').connectionState === 'online')
  assert.deepEqual(events, ['connect', 'disconnect: Endbot session error', 'connect'])
  assert.equal(sessions.length, 2)
  await lifecycle.close()
})

test('an error after every login uses up the attempts and closes each session', async () => {
  class Failing extends FakeSession {
    applyInputs () { throw new Error('inputs could not be attached') }
  }
  const sessions = []
  const { lifecycle } = fixture({
    sessionFactory: profile => { const session = new Failing(profile); sessions.push(session); return session }
  })
  await lifecycle.spawn('Alice')
  await until(() => lifecycle.status('Alice').connectionState === 'failed')
  // The first attempt and the two retries the fixture allows.
  assert.equal(sessions.length, 3)
  assert.deepEqual(sessions.map(session => session.disconnects), Array(3).fill(['Endbot session error']))
  assert.equal(lifecycle.status('Alice').lastError, 'inputs could not be attached')
})

test('an error after the login whose session does not close leaves the Bot failed, not doubled', async () => {
  class Stuck extends FakeSession {
    async disconnect () { throw new Error('the transport did not close') }
    applyInputs () { throw new Error('inputs could not be attached') }
  }
  const sessions = []
  const { lifecycle } = fixture({
    sessionFactory: profile => { const session = new Stuck(profile); sessions.push(session); return session }
  })
  lifecycle.spawn('Alice')
  await until(() => lifecycle.status('Alice').connectionState === 'failed')
  assert.match(lifecycle.status('Alice').lastError, /^Failed to close session: the transport did not close/)
  await wait(40)
  assert.equal(sessions.length, 1)
})

test('unexpected disconnect reconnects with the same identity', async () => {
  const { lifecycle, sessions } = fixture()
  const spawned = await lifecycle.spawn('Alice')
  await turn()
  sessions[0].emit('close', new Error('network gone'))
  sessions[0].emit('close', new Error('duplicate transport close'))
  assert.equal(lifecycle.status('Alice').connectionState, 'reconnecting')
  assert.equal(lifecycle.status('Alice').inputs.movement, null)
  assert.doesNotThrow(() => lifecycle.stop('Alice'))
  await new Promise(resolve => setTimeout(resolve, 15))
  assert.equal(sessions.length, 2)
  assert.equal(sessions[1].profile.identityId, spawned.identityId)
  assert.equal(lifecycle.status('Alice').connectionState, 'online')
})

test('rename preserves identity, updates lookup, and reconnects an online bot', async () => {
  const { lifecycle, sessions } = fixture()
  const spawned = await lifecycle.spawn('Alice')
  await turn()
  const renamed = await lifecycle.rename('Alice', 'Builder')
  await turn()
  assert.equal(renamed.identityId, spawned.identityId)
  assert.throws(() => lifecycle.status('Alice'), error => error.code === 'not_found')
  assert.equal(lifecycle.status('Builder').connectionState, 'online')
  assert.equal(sessions[0].disconnects[0], 'rename reconnect')
  assert.equal(sessions[1].profile.name, 'Builder')
})

test('rename validates profile-name conflicts before disconnecting', async () => {
  const { lifecycle, sessions } = fixture()
  await lifecycle.spawn('Alice')
  await lifecycle.spawn('Bob')
  await turn()
  await assert.rejects(lifecycle.rename('Alice', 'Bob'), error => error.code === 'name_conflict')
  await assert.rejects(lifecycle.rename('Alice', 'bad-name'), error => error.code === 'invalid_name')
  assert.deepEqual(sessions[0].disconnects, [])
  assert.equal(lifecycle.status('Alice').connectionState, 'online')
})

test('rename persistence failure reconnects the desired-online persisted profile', async () => {
  const { lifecycle, sessions } = fixture()
  await lifecycle.spawn('Alice')
  await turn()
  const update = lifecycle.store.update.bind(lifecycle.store)
  lifecycle.store.update = (identityId, changes) => {
    if (changes.name !== undefined) throw new Error('profile persistence unavailable')
    return update(identityId, changes)
  }

  await assert.rejects(lifecycle.rename('Alice', 'Builder'), /profile persistence unavailable/)
  await turn()

  assert.equal(sessions[0].disconnects[0], 'rename reconnect')
  assert.equal(sessions.length, 2)
  assert.equal(sessions[1].profile.name, 'Alice')
  assert.equal(lifecycle.status('Alice').desiredState, 'online')
  assert.equal(lifecycle.status('Alice').connectionState, 'online')
  assert.throws(() => lifecycle.status('Builder'), error => error.code === 'not_found')
})

test('session replacement waits for the old transport to close', async () => {
  let releaseDisconnect
  class DelayedDisconnectSession extends FakeSession {
    async disconnect (reason) {
      this.disconnects.push(reason)
      await new Promise(resolve => { releaseDisconnect = resolve })
    }
  }
  const { lifecycle, sessions } = fixture({
    sessionFactory: profile => {
      const session = new DelayedDisconnectSession(profile)
      sessions.push(session)
      return session
    }
  })
  await lifecycle.spawn('Alice')
  await turn()

  const reconnect = lifecycle.reconnectBot('Alice')
  await turn()
  assert.equal(sessions.length, 1)
  releaseDisconnect()
  await reconnect
  await turn()
  assert.equal(sessions.length, 2)
})

test('forget fails safe for live bots and releases an offline name', async () => {
  const { lifecycle } = fixture()
  await lifecycle.spawn('Alice')
  await turn()
  await assert.rejects(lifecycle.forget('Alice'), error => error.code === 'online')
  await lifecycle.despawn('Alice')
  const result = await lifecycle.forget('Alice')
  assert.equal(result.forgotten, true)
  assert.equal((await lifecycle.spawn('Alice')).created, true)
})

test('despawn during replacement delay cancels reconnect and permits forget', async () => {
  const { lifecycle, sessions } = fixture({
    reconnect: { initialDelayMs: 5, maximumDelayMs: 10, maximumAttempts: 2, sessionReplacementDelayMs: 30 }
  })
  await lifecycle.spawn('Alice')
  await turn()

  const reconnect = lifecycle.reconnectBot('Alice')
  await turn()
  const despawn = lifecycle.despawn('Alice')
  await Promise.all([reconnect, despawn])
  await wait(40)

  assert.equal(sessions.length, 1)
  assert.equal(lifecycle.status('Alice').desiredState, 'offline')
  assert.equal(lifecycle.status('Alice').connectionState, 'offline')
  assert.equal((await lifecycle.forget('Alice')).forgotten, true)
  await wait(40)
  assert.equal(sessions.length, 1)
  assert.throws(() => lifecycle.status('Alice'), error => error.code === 'not_found')
})

test('rename racing a despawn still renames the stored profile without reconnecting', async () => {
  let releaseDisconnect
  class DelayedDisconnectSession extends FakeSession {
    async disconnect (reason) {
      this.disconnects.push(reason)
      await new Promise(resolve => { releaseDisconnect = resolve })
    }
  }
  const { lifecycle, sessions } = fixture({
    sessionFactory: profile => {
      const session = new DelayedDisconnectSession(profile)
      sessions.push(session)
      return session
    }
  })
  await lifecycle.spawn('Alice')
  await turn()

  const rename = lifecycle.rename('Alice', 'Builder')
  await until(() => sessions[0].disconnects.includes('rename reconnect'))
  const despawn = lifecycle.despawn('Alice')
  releaseDisconnect()
  const [renamed] = await Promise.all([rename, despawn])

  assert.equal(renamed.name, 'Builder')
  assert.equal(renamed.desiredState, 'offline')
  assert.equal(lifecycle.status('Builder').connectionState, 'offline')
  assert.throws(() => lifecycle.status('Alice'), error => error.code === 'not_found')
  assert.equal(sessions.length, 1)
  assert.deepEqual(sessions[0].disconnects, ['rename reconnect'])
  await lifecycle.close()
})

test('disconnect failure is observable, retryable, and does not start a replacement', async () => {
  let failures = 1
  class RetryableDisconnectSession extends FakeSession {
    async disconnect (reason) {
      this.disconnects.push(reason)
      if (failures-- > 0) throw new Error('transport close timed out')
    }
  }
  const { lifecycle, sessions } = fixture({
    sessionFactory: profile => {
      const session = new RetryableDisconnectSession(profile)
      sessions.push(session)
      return session
    }
  })
  await lifecycle.spawn('Alice')
  await turn()

  await assert.rejects(lifecycle.rename('Alice', 'Builder'), error => error.code === 'disconnect_failed')
  assert.equal(sessions.length, 1)
  assert.equal(lifecycle.status('Alice').connectionState, 'failed')
  assert.match(lifecycle.status('Alice').lastError, /transport close timed out/)
  assert.throws(() => lifecycle.status('Builder'), error => error.code === 'not_found')

  const renamed = await lifecycle.rename('Alice', 'Builder')
  await turn()
  assert.equal(renamed.identityId, lifecycle.status('Builder').identityId)
  assert.equal(lifecycle.status('Builder').connectionState, 'online')
  assert.equal(sessions.length, 2)
})

test('despawn disconnect failure remains forget-safe and can be retried', async () => {
  let failures = 1
  class RetryableDisconnectSession extends FakeSession {
    async disconnect (reason) {
      this.disconnects.push(reason)
      if (failures-- > 0) throw new Error('close rejected')
    }
  }
  const { lifecycle, sessions } = fixture({
    sessionFactory: profile => {
      const session = new RetryableDisconnectSession(profile)
      sessions.push(session)
      return session
    }
  })
  await lifecycle.spawn('Alice')
  await turn()

  await assert.rejects(lifecycle.despawn('Alice'), error => error.code === 'disconnect_failed')
  assert.equal(lifecycle.status('Alice').desiredState, 'offline')
  assert.equal(lifecycle.status('Alice').connectionState, 'failed')
  await assert.rejects(lifecycle.forget('Alice'), error => error.code === 'online')

  await lifecycle.despawn('Alice')
  assert.equal(lifecycle.status('Alice').connectionState, 'offline')
  assert.equal((await lifecycle.forget('Alice')).forgotten, true)
})

test('resume after failed despawn closes the retained session before replacing it', async () => {
  let failures = 1
  class RetryableDisconnectSession extends FakeSession {
    async disconnect (reason) {
      this.disconnects.push(reason)
      if (failures-- > 0) throw new Error('close rejected')
    }
  }
  const { lifecycle, sessions } = fixture({
    sessionFactory: profile => {
      const session = new RetryableDisconnectSession(profile)
      sessions.push(session)
      return session
    }
  })
  await lifecycle.spawn('Alice')
  await turn()
  await assert.rejects(lifecycle.despawn('Alice'), error => error.code === 'disconnect_failed')

  await lifecycle.resume('Alice')
  await turn()
  assert.equal(sessions.length, 2)
  assert.equal(sessions[0].disconnects.length, 2)
  assert.equal(lifecycle.status('Alice').connectionState, 'online')
})

test('operator resume resets an exhausted automatic reconnect budget', async () => {
  let connectAttempts = 0
  class FailingSession extends FakeSession {
    async connect () {
      connectAttempts += 1
      if (connectAttempts <= 4) throw new Error(`connect failure ${connectAttempts}`)
    }
  }
  const { lifecycle } = fixture({
    sessionFactory: profile => new FailingSession(profile),
    reconnect: { initialDelayMs: 3, maximumDelayMs: 3, maximumAttempts: 2, sessionReplacementDelayMs: 0 }
  })
  await lifecycle.spawn('Alice')
  await until(() => lifecycle.status('Alice').connectionState === 'failed')
  assert.equal(lifecycle.status('Alice').reconnectAttempt, 3)

  const seen = []
  lifecycle.on('state', status => seen.push([status.connectionState, status.reconnectAttempt]))
  await lifecycle.resume('Alice')
  await until(() => lifecycle.status('Alice').connectionState === 'online')
  assert.deepEqual(seen.find(([state]) => state === 'reconnecting'), ['reconnecting', 1])
  // The attempt it took stays counted until the Bot has stayed online long enough (#306 Q-B3j).
  assert.equal(lifecycle.status('Alice').reconnectAttempt, 1)
})

test('a Bot that falls out a moment after each login uses up its attempts', async () => {
  // #306 Q-B3j: the attempts started again at each login, so such a Bot joined and left without end.
  const { lifecycle, sessions } = fixture()
  await lifecycle.spawn('Alice')
  for (let stay = 1; stay <= 3; stay++) {
    await until(() => sessions.length === stay && lifecycle.status('Alice').connectionState === 'online')
    assert.equal(lifecycle.status('Alice').reconnectAttempt, stay - 1)
    sessions[stay - 1].emit('close', new Error(`lost after login ${stay}`))
  }
  // The first login and the two retries the fixture allows.
  assert.equal(lifecycle.status('Alice').connectionState, 'failed')
  assert.equal(lifecycle.status('Alice').lastError, 'lost after login 3')
  await wait(40)
  assert.equal(sessions.length, 3)

  // An operator's resume starts them again.
  await lifecycle.resume('Alice')
  await until(() => lifecycle.status('Alice').connectionState === 'online')
  assert.equal(lifecycle.status('Alice').reconnectAttempt, 0)
  await lifecycle.close()
})

test('the attempts start again once a Bot has stayed online long enough', async () => {
  const { lifecycle, sessions } = fixture({
    reconnect: { initialDelayMs: 2, maximumDelayMs: 2, maximumAttempts: 2, sessionReplacementDelayMs: 0, stableAfterMs: 40 }
  })
  await lifecycle.spawn('Alice')
  // More losses than there are attempts, each after a long enough stay: every one is the first again.
  for (let stay = 1; stay <= 5; stay++) {
    await until(() => sessions.length === stay && lifecycle.status('Alice').connectionState === 'online')
    assert.equal(lifecycle.status('Alice').reconnectAttempt, stay === 1 ? 0 : 1)
    await until(() => lifecycle.status('Alice').reconnectAttempt === 0)
    const seen = []
    const listen = status => seen.push([status.connectionState, status.reconnectAttempt])
    lifecycle.on('state', listen)
    sessions[stay - 1].emit('close', new Error('lost after a long stay'))
    lifecycle.off('state', listen)
    assert.deepEqual(seen[0], ['reconnecting', 1])
  }
  await lifecycle.close()
})

test('a failed attempt after a long stay is not taken for another long stay', async () => {
  let connects = 0
  class Flaky extends FakeSession {
    async connect () { if (++connects > 1) throw new Error(`connect failure ${connects}`) }
  }
  const sessions = []
  const { lifecycle } = fixture({
    sessionFactory: profile => { const session = new Flaky(profile); sessions.push(session); return session },
    reconnect: { initialDelayMs: 30, maximumDelayMs: 30, maximumAttempts: 2, sessionReplacementDelayMs: 0, stableAfterMs: 20 }
  })
  await lifecycle.spawn('Alice')
  await until(() => lifecycle.status('Alice').connectionState === 'online')
  await wait(30)
  sessions[0].emit('close', new Error('lost after a long stay'))
  // Each failed attempt comes later than the stay was long: the time of that stay must not count again.
  await until(() => lifecycle.status('Alice').connectionState === 'failed')
  assert.equal(sessions.length, 3)
  assert.equal(lifecycle.status('Alice').reconnectAttempt, 3)
})

test('spawn and resume report the current connection state with alreadyOnline', async () => {
  let releaseConnect
  const gate = new Promise(resolve => { releaseConnect = resolve })
  class BlockingSession extends FakeSession {
    async connect () { await gate }
  }
  const { lifecycle } = fixture({
    sessionFactory: profile => new BlockingSession(profile)
  })
  const first = lifecycle.spawn('Alice')
  await turn()
  assert.equal(lifecycle.status('Alice').connectionState, 'connecting')

  const second = await lifecycle.spawn('Alice')
  assert.equal(second.alreadyOnline, true)
  assert.equal(second.connectionState, 'connecting')

  const resumed = await lifecycle.resume('Alice')
  assert.equal(resumed.alreadyOnline, true)
  assert.equal(resumed.connectionState, 'connecting')

  releaseConnect()
  await first
  await turn()
  assert.equal(lifecycle.status('Alice').connectionState, 'online')
  const third = await lifecycle.spawn('Alice')
  assert.equal(third.alreadyOnline, true)
  assert.equal(third.connectionState, 'online')
})

test('move, action and destroy forward durations and hold to the online Bot', async () => {
  const { lifecycle } = fixture()
  await lifecycle.spawn('Alice')
  await turn()
  assert.equal(lifecycle.move('Alice', 'forward', 40).inputs.movementRemainingTicks, 40)
  assert.equal(lifecycle.action('Alice', 'jump', 'interval', 20, 100).inputs.actions.jump.remainingTicks, 100)
  const use = lifecycle.action('Alice', 'use', 'interval', 40, 200, 30).inputs.actions.use
  assert.deepEqual([use.intervalTicks, use.holdTicks, use.remainingTicks], [40, 30, 200])
  assert.equal(lifecycle.mine('Alice', { mode: 'start', durationTicks: 200 }).mining.remainingTicks, 200)
  const counted = lifecycle.mine('Alice', { mode: 'start', durationTicks: 200, blockCount: 3 }).mining
  assert.deepEqual([counted.remainingTicks, counted.blockCount, counted.blocksBroken], [200, 3, 0])
  assert.throws(() => lifecycle.action('Alice', 'jump', 'once', undefined, 20), /Duration/)
  await lifecycle.close()
})

test('supply renews a supplied interact job and passes its click, and starting to mine ends the job', async () => {
  const { lifecycle, sessions } = fixture()
  await lifecycle.spawn('Alice')
  await turn()
  const target = { supplied: true, label: 'chest' }
  const started = lifecycle.action('Alice', 'interact', 'continuous', undefined, undefined, undefined, target)
  const job = started.inputs.actions.interact.job
  assert.deepEqual(started.inputs.actions.interact.target, target)
  assert.equal(lifecycle.supply('Alice', { job }).current, true)
  assert.equal(sessions[0].interactions.length, 0)
  const block = { blockPosition: [1, 64, 2], blockRuntimeId: 42, face: 1 }
  lifecycle.supply('Alice', { job, block })
  assert.deepEqual(sessions[0].interactions, [{ ...block, job }])
  lifecycle.supply('Alice', { job, entity: { runtimeId: '20' } })
  assert.deepEqual(sessions[0].entityTarget, { runtimeId: '20', type: undefined, job })
  // A click for a job that is no longer running is dropped, not sent.
  assert.equal(lifecycle.supply('Alice', { job: job + 1, block }).current, false)
  assert.equal(sessions[0].interactions.length, 1)
  assert.throws(() => lifecycle.supply('Alice', { job: 'x' }), /Invalid job/)
  assert.throws(() => lifecycle.supply('Alice', { job, block, entity: { runtimeId: '20' } }), /not both/)
  assert.throws(() => lifecycle.supply('Alice', { job, entity: { runtimeId: 'cow' } }), /entity ID/)
  for (const label of ['', 'x'.repeat(97), 'a\nb', 7]) {
    assert.throws(() => lifecycle.action('Alice', 'interact', 'continuous', undefined, undefined, undefined,
      { supplied: true, label }), /label/)
  }
  lifecycle.action('Alice', 'jump', 'continuous')
  lifecycle.mine('Alice', { blockPosition: [0, 64, 2], blockRuntimeId: 42, face: 2, yaw: 20, pitch: 5 })
  const inputs = lifecycle.status('Alice').inputs
  assert.deepEqual(inputs.ended.interact, { job, reason: 'mining started' })
  assert.deepEqual(Object.keys(inputs.actions), ['jump'])
  await lifecycle.close()
})

// The login gate's clock and timers are injectable so the spacing checks run
// on a fake clock: `advance` moves time and fires every due timer (gate,
// reconnect and replacement timers all go through the same fake), letting the
// resolved waits continue through their microtasks.
function gateFixture (overrides = {}) {
  let now = 0
  const scheduled = []
  const timers = {
    setTimeout (fn, delay) {
      const entry = { at: now + delay, fn, cleared: false }
      scheduled.push(entry)
      return entry
    },
    clearTimeout (entry) { if (entry) entry.cleared = true }
  }
  const fireDue = () => {
    for (;;) {
      const due = scheduled.filter(entry => !entry.cleared && entry.at <= now)
      if (due.length === 0) return
      for (const entry of due) { entry.cleared = true; entry.fn() }
    }
  }
  const advance = async ms => {
    now += ms
    fireDue()
    await turn()
    fireDue()
    await turn()
  }
  const sessions = []
  const { lifecycle } = fixture({
    connectionThrottleMs: 4000,
    timers,
    clock: () => now,
    sessionFactory: profile => {
      const session = new FakeSession(profile)
      session.connect = async () => {
        session.startedAt = now
        await new Promise((resolve, reject) => {
          session.finishConnect = resolve
          session.failConnect = reject
        })
      }
      sessions.push(session)
      return session
    },
    ...overrides
  })
  return { lifecycle, sessions, advance }
}

test('the login gate serializes attempts, each at transport-up plus throttle and margin', async () => {
  const { lifecycle, sessions, advance } = gateFixture()
  await lifecycle.spawn('Alice')
  await lifecycle.spawn('Bob')
  await lifecycle.spawn('Carol')
  await turn()

  // The first attempt starts at once; the others queue in the ordinary
  // connecting state, spending no reconnect budget while they wait.
  assert.equal(sessions.length, 1)
  assert.equal(sessions[0].startedAt, 0)
  assert.equal(lifecycle.status('Bob').connectionState, 'connecting')
  assert.equal(lifecycle.status('Bob').queuedForLogin, true)
  assert.equal(lifecycle.status('Bob').reconnectAttempt, 0)
  assert.equal(lifecycle.status('Carol').queuedForLogin, true)

  // Alice's transport comes up at 1000: Bob's attempt may start at 6000.
  await advance(1000)
  sessions[0].emit('transportUp')
  sessions[0].finishConnect()
  await turn()
  assert.equal(lifecycle.status('Alice').connectionState, 'online')

  await advance(4999) // 5999
  assert.equal(sessions.length, 1)
  await advance(1) // 6000
  assert.equal(sessions.length, 2)
  assert.equal(sessions[1].startedAt, 6000)
  assert.equal(lifecycle.status('Bob').queuedForLogin, false)

  // Bob's transport up at 6000: Carol's attempt may start at 11000.
  sessions[1].emit('transportUp')
  sessions[1].finishConnect()
  await advance(4999) // 10999
  assert.equal(sessions.length, 2)
  await advance(1) // 11000
  assert.equal(sessions.length, 3)
  assert.equal(sessions[2].startedAt, 11000)

  sessions[2].emit('transportUp')
  sessions[2].finishConnect()
  await turn()
  assert.equal(lifecycle.status('Carol').connectionState, 'online')
  for (const name of ['Alice', 'Bob', 'Carol']) {
    assert.equal(lifecycle.status(name).reconnectAttempt, 0)
  }
  await lifecycle.close()
})

test('an attempt that ends before transport-up anchors the next on its end', async () => {
  const { lifecycle, sessions, advance } = gateFixture({
    reconnect: { initialDelayMs: 5, maximumDelayMs: 10, maximumAttempts: 0, sessionReplacementDelayMs: 0 }
  })
  await lifecycle.spawn('Alice')
  await lifecycle.spawn('Bob')
  await turn()
  assert.equal(sessions.length, 1)

  // Alice's attempt is refused at 2000 having never come up: the refusal may
  // have reset BDS's timer, so Bob's attempt may start at 7000.
  await advance(2000)
  sessions[0].failConnect(new Error('Connection closed: unknown reason'))
  await turn(); await turn()
  assert.equal(lifecycle.status('Alice').connectionState, 'failed')
  assert.equal(lifecycle.status('Alice').reconnectAttempt, 1)

  await advance(4999) // 6999
  assert.equal(sessions.length, 1)
  await advance(1) // 7000
  assert.equal(sessions.length, 2)
  assert.equal(sessions[1].startedAt, 7000)
  await lifecycle.close()
})

test('throttle 0 connects every Bot at once, exactly as before', async () => {
  const { lifecycle, sessions } = fixture({ connectionThrottleMs: 0 })
  await lifecycle.spawn('Alice')
  await lifecycle.spawn('Bob')
  await lifecycle.spawn('Carol')
  await turn()
  assert.equal(sessions.length, 3)
  for (const name of ['Alice', 'Bob', 'Carol']) {
    assert.equal(lifecycle.status(name).connectionState, 'online')
    assert.equal(lifecycle.status(name).queuedForLogin, false)
  }
  await lifecycle.close()
})

test('a Bot set offline while queued leaves the gate without connecting', async () => {
  const { lifecycle, sessions, advance } = gateFixture()
  await lifecycle.spawn('Alice')
  await lifecycle.spawn('Bob')
  await turn()
  assert.equal(sessions.length, 1)
  assert.equal(lifecycle.status('Bob').queuedForLogin, true)

  await lifecycle.despawn('Bob')
  sessions[0].emit('transportUp')
  sessions[0].finishConnect()
  await advance(20_000)
  assert.equal(sessions.length, 1)
  assert.equal(lifecycle.status('Bob').connectionState, 'offline')
  assert.equal(lifecycle.status('Bob').desiredState, 'offline')
  await lifecycle.close()
})

test('close does not hang while attempts are queued or in flight', async () => {
  const { lifecycle, sessions } = gateFixture()
  await lifecycle.spawn('Alice')
  await lifecycle.spawn('Bob')
  await turn()
  assert.equal(sessions.length, 1)
  // Alice's connect is still pending and Bob is queued behind the in-flight
  // turn; close returns without waiting on either.
  await lifecycle.close()
})

test('a Bot queued for login connects with the profile as it is at its turn', async () => {
  const { lifecycle, sessions, advance } = gateFixture()
  await lifecycle.spawn('Alice')
  await lifecycle.spawn('Bob')
  await turn()
  assert.equal(sessions.length, 1)
  assert.equal(lifecycle.status('Bob').queuedForLogin, true)

  // The queue can sit long; whatever changed for the Bot in the meantime
  // applies to the attempt that actually starts, not to the queued snapshot.
  await lifecycle.radius('Bob', 16)
  sessions[0].emit('transportUp')
  sessions[0].finishConnect()
  await advance(5000)
  assert.equal(sessions.length, 2)
  assert.equal(sessions[1].profile.chunkRadius, 16)
  await lifecycle.close()
})

test('an interact-opened window blocks navigation prepare until it closes', async t => {
  const { lifecycle, client, session } = protocolFixture(t)
  await lifecycle.spawn('Alice')
  await until(() => session()?.client === client)
  client.emit('start_game', {
    entity_id: -5n,
    player_position: { x: 0.5, y: 65.62, z: 0.5 },
    rotation: { x: 0, z: 0 }
  })
  client.emit('spawn')
  await until(() => lifecycle.status('Alice').connectionState === 'online')

  lifecycle.interact('Alice', { blockPosition: [1, 64, 2], blockRuntimeId: 5, face: 2 })
  client.emit('container_open', { window_id: 3, window_type: 'container' })
  assert.equal(session().hasOpenWindow(), true)
  assert.throws(() => lifecycle.navigate('Alice', { mode: 'prepare', timeoutTicks: 100 }), error => error.code === 'busy')

  client.emit('container_close', { window_id: 3 })
  assert.equal(session().hasOpenWindow(), false)
  const prepared = lifecycle.navigate('Alice', { mode: 'prepare', timeoutTicks: 100 })
  assert.equal(prepared.current, true)
})

test('navigation control allocates a job, routes it and rejects unsafe preparation', async () => {
  const { lifecycle, sessions } = fixture()
  await lifecycle.spawn('Alice')
  await turn()
  const [session] = sessions

  session.vehicle = { type: 'minecraft:minecart', runtimeId: '30' }
  assert.throws(() => lifecycle.navigate('Alice', { mode: 'prepare', timeoutTicks: 100 }), /riding a vehicle/)
  session.vehicle = undefined
  lifecycle.flag('Alice', 'sneak', true)
  assert.throws(() => lifecycle.navigate('Alice', { mode: 'prepare', timeoutTicks: 100 }), /sneaking/)
  lifecycle.flag('Alice', 'sneak', false)
  session.usingContainer = true
  assert.throws(() => lifecycle.navigate('Alice', { mode: 'prepare', timeoutTicks: 100 }), error => error.code === 'busy')
  session.usingContainer = false

  const prepared = lifecycle.navigate('Alice', { mode: 'prepare', timeoutTicks: 100 })
  assert.equal(prepared.current, true)
  const job = prepared.inputs.navigation.job
  assert.deepEqual(prepared.inputs.navigation, { job, phase: 'preparing', waypoint: 0, waypoints: 0 })
  assert.equal(session.inputSnapshots.at(-1).navigation.job, job)

  const routed = lifecycle.navigate('Alice', {
    mode: 'route', job, waypoints: [[0, 64, 0], [3, 64, 0]], waypointTolerance: 0.35, stallTicks: 30
  })
  assert.equal(routed.current, true)
  assert.deepEqual(routed.inputs.navigation, { job, phase: 'walking', waypoint: 0, waypoints: 2 })
  const stale = lifecycle.navigate('Alice', { mode: 'finish', job: job + 1, reason: 'stuck' })
  assert.equal(stale.current, false)
  assert.equal(stale.inputs.navigation.job, job)
  assert.equal(lifecycle.navigate('Alice', { mode: 'finish', job, reason: 'stuck' }).current, true)
  assert.deepEqual(lifecycle.status('Alice').inputs.ended.goto, { job, reason: 'stuck' })
  await lifecycle.close()
})

test('movement mining containers and disconnect end navigation with the interaction cause', async () => {
  const { lifecycle, sessions } = fixture()
  await lifecycle.spawn('Alice')
  await turn()
  const [session] = sessions
  const prepare = () => {
    const result = lifecycle.navigate('Alice', { mode: 'prepare', timeoutTicks: 300 })
    return result.inputs.navigation.job
  }

  let job = prepare()
  lifecycle.move('Alice', 'forward')
  assert.deepEqual(lifecycle.status('Alice').inputs.ended.goto, { job, reason: 'replaced' })

  job = prepare()
  assert.equal(lifecycle.status('Alice').inputs.movement, null)
  assert.deepEqual(lifecycle.status('Alice').inputs.ended.move, { job: 2, reason: 'replaced' })
  lifecycle.move('Alice', 'stop', undefined, 2)
  assert.equal(lifecycle.status('Alice').inputs.navigation.job, job)
  lifecycle.move('Alice', 'stop')
  assert.deepEqual(lifecycle.status('Alice').inputs.ended.goto, { job, reason: 'stopped' })

  job = prepare()
  lifecycle.mine('Alice', { mode: 'start' })
  assert.deepEqual(lifecycle.status('Alice').inputs.ended.goto, { job, reason: 'mining started' })

  session.visitContainer = async () => ({ available: 0, moved: [], movedCount: 0, size: 27, slots: [] })
  job = prepare()
  await lifecycle.container('Alice', { blockPosition: [1, 64, 2], blockRuntimeId: 5, face: 2, blockName: 'minecraft:chest' })
  assert.deepEqual(lifecycle.status('Alice').inputs.ended.goto, { job, reason: 'container opened' })

  session.craft = async () => ({ crafted: 1, item: 'minecraft:stick' })
  job = prepare()
  await lifecycle.craft('Alice', { item: 'minecraft:stick', count: 1 })
  assert.deepEqual(lifecycle.status('Alice').inputs.ended.goto, { job, reason: 'container opened' })

  job = prepare()
  await lifecycle.despawn('Alice')
  assert.deepEqual(lifecycle.status('Alice').inputs.ended.goto, { job, reason: 'disconnected' })
  await lifecycle.close()
})
