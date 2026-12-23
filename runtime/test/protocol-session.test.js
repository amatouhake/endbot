// Copyright 2026 amatouhake and Endbot contributors
// SPDX-License-Identifier: Apache-2.0

import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'

import { ControllerLease, InputState } from '../src/actions.js'
import { EMPTY_ITEM } from '../src/packets.js'
import { BedrockSession } from '../src/protocol-session.js'

const turn = () => new Promise(resolve => setImmediate(resolve))

function fakeLiveClient () {
  const client = new EventEmitter()
  client.status = 4
  client.entityId = 7n
  client.queue = () => {}
  client.close = () => queueMicrotask(() => client.emit('close'))
  client.disconnect = () => queueMicrotask(() => client.emit('close'))
  return client
}

function connectedSession (directory, client, extraOptions = {}) {
  const session = new BedrockSession(
    { name: 'Alice', identityId: '00000000-0000-4000-8000-000000000001' },
    {
      protocolLoader: async () => ({ createClient: () => client }),
      ownerPrivateKeyPath: path.join(directory, 'owner-private.pem'),
      ownerPublicKeyPath: path.join(directory, 'owner-public.pem'),
      localAuthIssuer: 'endbot-test',
      localAuthAudience: 'endstone-test',
      serverHost: 'localhost',
      serverPort: 19132,
      gameVersion: '1.26.70',
      connectTimeoutMs: 1000,
      ...extraOptions
    }
  )
  return { session, connecting: session.connect() }
}

for (const transport of [undefined, 'raknet']) {
  test(`${transport ?? 'default NetherNet'} preserves local auth and selects only its own connection path`, async t => {
    const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'endbot-transport-'))
    t.after(() => fs.rmSync(directory, { recursive: true, force: true }))
    const client = fakeLiveClient()
    let options
    let discoveries = 0
    const session = new BedrockSession(
      { name: 'Alice', identityId: '00000000-0000-4000-8000-000000000001' },
      {
        transport,
        serverHost: '127.0.0.1',
        serverPort: 29432,
        serverName: 'Selected BDS',
        levelName: 'World',
        gameVersion: '1.26.70',
        ownerPrivateKeyPath: path.join(directory, 'owner-private.pem'),
        ownerPublicKeyPath: path.join(directory, 'owner-public.pem'),
        protocolLoader: async () => ({ createClient: value => { options = value; return client } }),
        discover: async () => { discoveries++; return { networkId: 123n } }
      }
    )
    t.after(() => session.disconnect('test cleanup'))
    const connecting = session.connect()
    await turn()
    client.emit('spawn')
    await connecting
    assert.equal(options.transport, transport ?? 'nethernet')
    assert.equal(options.host, '127.0.0.1')
    assert.equal(options.port, 29432)
    assert.equal(options.version, '1.26.70')
    assert.equal(options.offline, false)
    assert.equal(typeof options.authflow.getMinecraftBedrockToken, 'function')
    assert.equal(options.skinData.SelfSignedId, session.profile.identityId)
    assert.equal(options.skipPing, true)
    if (transport === 'raknet') {
      assert.equal(discoveries, 0)
      assert.equal('nethernet' in options, false)
      assert.equal(options.followPort, false)
      assert.equal(options.raknetBackend, 'raknet-native')
    } else {
      assert.equal(discoveries, 1)
      assert.deepEqual(options.nethernet, { signalling: 'lan', networkId: 123n })
    }
  })
}

test('direct NetherNet signalling skips discovery and signals the configured port', async t => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'endbot-transport-'))
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }))
  const client = fakeLiveClient()
  const nethernet = { networkId: 9n }
  let options
  const session = new BedrockSession(
    { name: 'Alice', identityId: '00000000-0000-4000-8000-000000000001' },
    {
      nethernetSignalling: 'direct',
      serverHost: '127.0.0.1',
      serverPort: 19134,
      serverName: 'Selected BDS',
      levelName: 'World',
      gameVersion: '1.26.70',
      ownerPrivateKeyPath: path.join(directory, 'owner-private.pem'),
      ownerPublicKeyPath: path.join(directory, 'owner-public.pem'),
      // Like upstream with skipPing: the connection exists and connect_allowed
      // has already fired by the time createClient returns.
      protocolLoader: async () => ({
        createClient: value => {
          options = value
          client.connection = { nethernet }
          client.emit('connect_allowed')
          return client
        }
      }),
      discover: async () => { throw new Error('direct signalling must not discover') }
    }
  )
  t.after(() => session.disconnect('test cleanup'))
  const connecting = session.connect()
  await turn()
  assert.equal(options.transport, 'nethernet')
  assert.equal(options.skipPing, true)
  assert.equal(options.nethernet.signalling, 'lan')
  assert.equal(typeof options.nethernet.networkId, 'bigint')
  assert.equal(typeof nethernet.signalHandler, 'function')
  client.emit('spawn')
  await connecting
})

test('a login that never reaches spawn fails the attempt instead of waiting forever', async t => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'endbot-spawn-timeout-'))
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }))
  const client = fakeLiveClient()
  let closes = 0
  client.close = () => { closes += 1; queueMicrotask(() => client.emit('close')) }
  const session = new BedrockSession(
    { name: 'Alice', identityId: '00000000-0000-4000-8000-000000000001' },
    {
      protocolLoader: async () => ({ createClient: () => client }),
      ownerPrivateKeyPath: path.join(directory, 'owner-private.pem'),
      ownerPublicKeyPath: path.join(directory, 'owner-public.pem'),
      serverHost: '127.0.0.1',
      serverPort: 19132,
      gameVersion: '1.26.70',
      spawnTimeoutMs: 20
    }
  )
  await assert.rejects(session.connect(), /did not finish the login within 20 ms/)
  assert.equal(closes, 1)
})

function startingBds (t, client) {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'endbot-first-reply-'))
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }))
  client.connection = { nethernet: {} }
  client.close = () => queueMicrotask(() => client.emit('close'))
  return new BedrockSession(
    { name: 'Alice', identityId: '00000000-0000-4000-8000-000000000001' },
    {
      protocolLoader: async () => ({ createClient: () => client }),
      ownerPrivateKeyPath: path.join(directory, 'owner-private.pem'),
      ownerPublicKeyPath: path.join(directory, 'owner-public.pem'),
      serverHost: '127.0.0.1',
      serverPort: 19132,
      gameVersion: '1.26.70',
      transport: 'nethernet',
      nethernetSignalling: 'direct',
      firstReplyTimeoutMs: 20,
      spawnTimeoutMs: 60
    }
  )
}

test('a BDS that accepts the transport and does not answer is not ready yet (BOT-033)', async t => {
  await assert.rejects(startingBds(t, fakeLiveClient()).connect(),
    error => error.code === 'bds_not_ready' && /did not answer the login within 20 ms/.test(error.message))
})

test('once BDS has answered, a slow login has the whole login timeout and is an ordinary failure', async t => {
  const client = fakeLiveClient()
  const session = startingBds(t, client)
  const connecting = session.connect()
  setTimeout(() => client.emit('network_settings', {}), 5)
  await assert.rejects(connecting, error => error.code === undefined && /did not finish the login within 60 ms/.test(error.message))
})

test('sessions reject an unknown NetherNet signalling mode before loading protocol code', async () => {
  const session = new BedrockSession({}, {
    nethernetSignalling: 'services',
    serverHost: '127.0.0.1',
    protocolLoader: () => { throw new Error('must not load') }
  })
  await assert.rejects(session.connect(), /nethernetSignalling must/)
})

test('sessions reject an unknown transport before loading protocol code', async () => {
  const session = new BedrockSession({}, {
    transport: 'auto',
    serverHost: '127.0.0.1',
    protocolLoader: () => { throw new Error('must not load') }
  })
  await assert.rejects(session.connect(), /transport must/)
})

test('disconnect waits for paused initialization and prevents late client creation', async () => {
  let releaseProtocol
  let createClientCalls = 0
  const protocolLoaded = new Promise(resolve => { releaseProtocol = resolve })
  const session = new BedrockSession(
    { name: 'Alice', identityId: '00000000-0000-4000-8000-000000000001' },
    {
      protocolLoader: () => protocolLoaded,
      serverHost: '127.0.0.1'
    }
  )

  const connecting = session.connect()
  await turn()
  const disconnecting = session.disconnect('superseded before client creation')
  let disconnectSettled = false
  void disconnecting.then(() => { disconnectSettled = true })
  await turn()
  assert.equal(disconnectSettled, false)

  releaseProtocol({
    createClient: () => {
      createClientCalls += 1
      return new EventEmitter()
    }
  })

  await assert.rejects(connecting, /connection was canceled/)
  await disconnecting
  assert.equal(createClientCalls, 0)
  assert.equal(session.client, undefined)
})

test('radius changed during initialization controls the first upstream request', async t => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'endbot-radius-connect-'))
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }))
  let release
  const loading = new Promise(resolve => { release = resolve })
  const client = fakeLiveClient()
  const session = new BedrockSession(
    { name: 'Alice', identityId: '00000000-0000-4000-8000-000000000001' },
    { serverHost: 'localhost', chunkRadius: 5, protocolLoader: () => loading,
      ownerPrivateKeyPath: path.join(directory, 'owner-private.pem'), ownerPublicKeyPath: path.join(directory, 'owner-public.pem') }
  )
  t.after(() => session.disconnect('cleanup'))
  const connecting = session.connect()
  session.setChunkRadius(12)
  release({ createClient: () => client })
  await turn()
  assert.equal(client.viewDistance, 12)
  client.emit('spawn')
  await connecting
})

test('a rejected disconnect can be retried without reusing the rejected promise', async () => {
  const client = new EventEmitter()
  let attempts = 0
  client.disconnect = () => {
    attempts += 1
    if (attempts === 1) throw new Error('first close failed')
    queueMicrotask(() => client.emit('close'))
  }
  client.close = () => {}
  const session = new BedrockSession({ name: 'Alice', identityId: '00000000-0000-4000-8000-000000000001' }, {})
  session.client = client

  await assert.rejects(session.disconnect('first'), /first close failed/)
  await session.disconnect('retry')
  assert.equal(attempts, 2)
})

test('a terminal transport close after disconnect failure makes retry idempotent', async t => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'endbot-protocol-session-'))
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }))
  const client = new EventEmitter()
  let attempts = 0
  client.queue = () => {}
  client.disconnect = () => {
    attempts += 1
    throw new Error('first close failed')
  }
  client.close = () => {}
  const { session, connecting } = connectedSession(directory, client)
  await turn()
  client.emit('spawn')
  await connecting

  await assert.rejects(session.disconnect('first'), /first close failed/)
  client.emit('close', 'transport completed closure')
  await session.disconnect('retry after close')

  assert.equal(attempts, 1)
})

test('client errors retain session ownership until transport closure', async t => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'endbot-protocol-session-'))
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }))
  const client = new EventEmitter()
  const closeRequests = []
  client.queue = () => {}
  client.disconnect = () => {}
  client.close = reason => closeRequests.push(reason)
  const { session, connecting } = connectedSession(directory, client)
  await turn()
  client.emit('spawn')
  await connecting

  const closures = []
  session.on('close', error => closures.push(error))
  client.emit('error', new Error('recoverable parser failure'))

  assert.deepEqual(closeRequests, ['Endbot protocol error'])
  assert.equal(closures.length, 0)
  client.emit('error', new Error('duplicate parser failure'))
  assert.deepEqual(closeRequests, ['Endbot protocol error'])

  client.emit('close', 'protocol failure shutdown')
  assert.equal(closures.length, 1)
  assert.match(closures[0].message, /recoverable parser failure/)
})

// What the runtime wrote to stderr while `run` ran, parsed: its session errors.
async function sessionErrors (run) {
  const written = []
  const write = process.stderr.write
  process.stderr.write = chunk => { written.push(String(chunk)); return true }
  try {
    await run()
  } finally {
    process.stderr.write = write
  }
  return written.join('').split('\n').filter(Boolean).map(line => JSON.parse(line))
}

test('a packet handler that throws fails its own session and not the process', async t => {
  // #306 Q-B3i: a throw inside the client's emit was an uncaught error, and ended the runtime with every Bot.
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'endbot-protocol-session-'))
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }))
  const client = new EventEmitter()
  const closeRequests = []
  client.queue = () => {}
  client.disconnect = () => {}
  client.close = reason => closeRequests.push(reason)
  const { session, connecting } = connectedSession(directory, client)
  await turn()
  client.emit('spawn')
  await connecting
  const closures = []
  session.on('close', error => closures.push(error))

  // An item registry without its list: the handler reads a property of undefined.
  const errors = await sessionErrors(() => assert.doesNotThrow(() => client.emit('item_registry', {})))
  assert.deepEqual(closeRequests, ['Endbot protocol error'])
  assert.equal(errors.length, 1)
  assert.deepEqual([errors[0].event, errors[0].bot, errors[0].packet], ['endbot_session_error', 'Alice', 'item_registry'])
  assert.match(errors[0].error, /^Could not handle the item_registry packet: /)
  assert.match(errors[0].stack, /TypeError/)
  // A second bad packet before the transport closes asks for no second close and writes no second line:
  // a packet that comes every tick must not fill the log.
  const later = await sessionErrors(() => assert.doesNotThrow(() => client.emit('inventory_slot', null)))
  assert.deepEqual(later, [])
  assert.deepEqual(closeRequests, ['Endbot protocol error'])

  // The session reports its end with the first cause, which the lifecycle shows and reconnects after.
  client.emit('close', 'protocol failure shutdown')
  assert.equal(closures.length, 1)
  assert.match(closures[0].message, /^Could not handle the item_registry packet: /)
  assert.ok(closures[0].cause instanceof TypeError)
})

test('a spawn that cannot be handled fails the connection attempt', async t => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'endbot-protocol-session-'))
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }))
  const client = new EventEmitter()
  const closeRequests = []
  client.queue = name => { if (name === 'request_chunk_radius') throw new Error('the transport refused the packet') }
  client.disconnect = () => {}
  client.close = reason => closeRequests.push(reason)
  const { connecting } = connectedSession(directory, client)
  await turn()
  const errors = await sessionErrors(async () => {
    assert.doesNotThrow(() => client.emit('spawn'))
    await assert.rejects(connecting, /^Error: Could not handle the spawn packet: the transport refused the packet$/)
  })
  assert.deepEqual(errors.map(error => error.packet), ['spawn'])
  assert.deepEqual(closeRequests, ['Endbot protocol error'])
})

test('non-loopback servers are refused before client creation', async t => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'endbot-protocol-session-'))
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }))
  for (const serverHost of ['192.0.2.10', 'example.com', '0.0.0.0']) {
    let createClientCalls = 0
    const session = new BedrockSession(
      { name: 'Alice', identityId: '00000000-0000-4000-8000-000000000001' },
      {
        protocolLoader: async () => ({ createClient: () => { createClientCalls += 1 } }),
        ownerPrivateKeyPath: path.join(directory, 'owner-private.pem'),
        ownerPublicKeyPath: path.join(directory, 'owner-public.pem'),
        serverHost,
        localAuthIssuer: 'endbot-test',
        localAuthAudience: 'endstone-test'
      }
    )

    await assert.rejects(session.connect(), /loopback/)
    assert.equal(createClientCalls, 0)
  }
})

test('start-game rotation seeds the first serialized auth-input tick', async t => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'endbot-protocol-session-'))
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }))
  const client = fakeLiveClient()
  let resolveAuthInput
  const authInput = new Promise(resolve => { resolveAuthInput = resolve })
  client.queue = (name, packet) => {
    if (name === 'player_auth_input') resolveAuthInput(packet)
  }
  const { session, connecting } = connectedSession(directory, client)
  await turn()
  client.emit('start_game', {
    player_position: { x: 4, y: 70, z: -3 },
    rotation: { x: -17, z: 231 }
  })
  const inputs = new InputState()
  inputs.setLook(42, 8)
  session.applyInputs(inputs)
  client.emit('spawn')
  await connecting

  const packet = await authInput
  assert.equal(packet.yaw, 231)
  assert.equal(packet.head_yaw, 231)
  assert.equal(packet.pitch, -17)
  assert.deepEqual(inputs.snapshot().look, { yaw: 231, pitch: -17 })
  await session.disconnect('test complete')
})

test('a teleport with a pitch outside the range a client can hold does not end the session', async t => {
  // #306 B3 (Q-B3f): a plugin teleported a Bot with pitch 180, and the throw in the packet handler ended the
  // runtime process with every Bot in it.
  const queued = []
  const { client, inputs } = await entitySession(t, queued)
  for (const [pitch, held] of [[180, 90], [-123, -90], [45, 45]]) {
    assert.doesNotThrow(() => client.emit('move_player', {
      runtime_id: client.entityId, position: { x: 0, y: 64, z: 0 }, pitch, yaw: 200, mode: 'teleport',
      on_ground: true, tick: 20n
    }))
    assert.deepEqual(inputs.snapshot().look, { yaw: 200, pitch: held })
  }
  const before = queued.length
  await until(() => queued.slice(before).some(entry => entry.name === 'player_auth_input'))
  assert.equal(queued.slice(before).find(entry => entry.name === 'player_auth_input').packet.pitch, 45)
  // The start of a game with such a look is taken the same way.
  assert.doesNotThrow(() => client.emit('start_game', {
    entity_id: -5n, player_position: { x: 0, y: 64, z: 0 }, rotation: { x: 400, z: 10 }
  }))
  assert.deepEqual(inputs.snapshot().look, { yaw: 10, pitch: 90 })
})

test('use once releases on the following tick', async t => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'endbot-protocol-session-'))
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }))
  const client = fakeLiveClient()
  const transactions = []
  let resolveRelease
  const released = new Promise(resolve => { resolveRelease = resolve })
  client.queue = (name, packet) => {
    if (name === 'player_auth_input' && packet.transaction) transactions.push('item_use')
    if (name !== 'inventory_transaction') return
    transactions.push(packet.transaction.transaction_type)
    if (packet.transaction.transaction_type === 'item_release') resolveRelease()
  }
  const { session, connecting } = connectedSession(directory, client)
  await turn()
  client.emit('start_game', { player_position: { x: 0, y: 64, z: 0 }, rotation: { x: 0, z: 0 } })
  client.emit('inventory_content', { window_id: 'inventory', input: [usableHeldItem()] })
  const inputs = new InputState()
  inputs.setAction('use', 'once')
  session.applyInputs(inputs)
  client.emit('spawn')
  await connecting

  await released
  assert.deepEqual(transactions, ['item_use', 'item_release'])
  await session.disconnect('test complete')
})

test('a counted use ends after that many presses, and the last hold runs its full length', async t => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'endbot-protocol-session-'))
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }))
  const client = fakeLiveClient()
  const transactions = []
  let releases = 0
  let resolveDone
  const done = new Promise(resolve => { resolveDone = resolve })
  client.queue = (name, packet) => {
    if (name === 'player_auth_input' && packet.transaction) transactions.push('item_use')
    if (name !== 'inventory_transaction') return
    transactions.push(packet.transaction.transaction_type)
    if (packet.transaction.transaction_type === 'item_release' && ++releases === 2) resolveDone()
  }
  const { session, connecting } = connectedSession(directory, client)
  await turn()
  client.emit('start_game', { player_position: { x: 0, y: 64, z: 0 }, rotation: { x: 0, z: 0 } })
  client.emit('inventory_content', { window_id: 'inventory', input: [usableHeldItem()] })
  const inputs = new InputState()
  inputs.setAction('use', 'continuous', undefined, undefined, 2, undefined, 2)
  const job = inputs.actionRevision('use')
  session.applyInputs(inputs)
  client.emit('spawn')
  await connecting

  await done
  assert.deepEqual(transactions, ['item_use', 'item_use', 'item_release', 'item_use', 'item_use', 'item_release'])
  assert.deepEqual(inputs.snapshot().ended.use, { job, reason: 'count reached' })
  assert.equal(inputs.snapshot().actions.use, undefined)
  await session.disconnect('test complete')
})

test('use stop and global stop release an active continuous use immediately', async t => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'endbot-protocol-session-'))
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }))
  const client = fakeLiveClient()
  const transactions = []
  const waiters = []
  client.queue = (name, packet) => {
    if (name === 'player_auth_input' && packet.transaction?.data.trigger_type === 'player_input') {
      transactions.push('item_use')
    } else if (name === 'inventory_transaction') {
      transactions.push(packet.transaction.transaction_type)
    } else return
    waiters.splice(0).forEach(resolve => resolve())
  }
  const nextTransaction = () => new Promise(resolve => waiters.push(resolve))
  const { session, connecting } = connectedSession(directory, client)
  await turn()
  client.emit('start_game', { player_position: { x: 0, y: 64, z: 0 }, rotation: { x: 0, z: 0 } })
  client.emit('inventory_content', { window_id: 'inventory', input: [usableHeldItem()] })
  const inputs = new InputState()
  inputs.setAction('use', 'continuous')
  session.applyInputs(inputs)
  client.emit('spawn')
  await connecting

  await nextTransaction()
  inputs.setAction('use', 'stop')
  session.applyInputs(inputs)
  assert.deepEqual(transactions, ['item_use', 'item_release'])

  inputs.setAction('use', 'continuous')
  await nextTransaction()
  inputs.stopAll()
  session.applyInputs(inputs)
  assert.deepEqual(transactions, ['item_use', 'item_release', 'item_use', 'item_release'])
  await session.disconnect('test complete')
})

test('server teleport acknowledgement starts gravity until authoritative landing', async t => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'endbot-protocol-session-'))
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }))
  const client = fakeLiveClient()
  const authInputs = []
  const waiters = []
  client.queue = (name, packet) => {
    if (name !== 'player_auth_input') return
    authInputs.push(packet)
    waiters.splice(0).forEach(resolve => resolve())
  }
  const nextTick = () => new Promise(resolve => waiters.push(resolve))
  const { session, connecting } = connectedSession(directory, client)
  await turn()
  client.emit('start_game', { player_position: { x: 0, y: 64, z: 0 }, rotation: { x: 0, z: 0 } })
  session.applyInputs(new InputState())
  client.emit('spawn')
  await connecting
  await nextTick()
  authInputs.length = 0

  client.emit('move_player', {
    runtime_id: 7n,
    position: { x: 0, y: 90, z: 0 },
    pitch: 0,
    yaw: 0,
    mode: 'teleport',
    on_ground: false,
    tick: 20n
  })
  await nextTick()
  assert.ok(authInputs[0].position.y < 90)
  assert.ok(authInputs[0].input_data.includes('handled_teleport'))
  await nextTick()
  assert.ok(authInputs[1].position.y < authInputs[0].position.y)
  assert.equal(authInputs[1].input_data.includes('handled_teleport'), false)

  client.emit('correct_player_move_prediction', {
    prediction_type: 'player',
    position: { x: 0, y: 64, z: 0 },
    delta: { x: 0, y: 0, z: 0 },
    on_ground: true,
    tick: 30n
  })
  await nextTick()
  assert.equal(authInputs.at(-1).position.y, 64)
  assert.ok(authInputs.at(-1).input_data.includes('vertical_collision'))
  await session.disconnect('test complete')
})

test('hotbar selection interaction and drop use player protocol paths', async t => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'endbot-protocol-session-'))
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }))
  const client = fakeLiveClient()
  const queued = []
  const waiters = []
  client.queue = (name, packet) => {
    queued.push({ name, packet })
    waiters.splice(0).forEach(resolve => resolve())
  }
  const nextPacket = () => new Promise(resolve => waiters.push(resolve))
  const { session, connecting } = connectedSession(directory, client)
  t.after(() => session.disconnect('test cleanup'))
  await turn()
  client.emit('start_game', { player_position: { x: 1, y: 64, z: 2 }, rotation: { x: 0, z: 0 } })
  const items = Array(9).fill(undefined).map(() => ({ ...EMPTY_ITEM }))
  items[2] = usableHeldItem()
  client.emit('inventory_content', { window_id: 'inventory', input: items })
  session.applyInputs(new InputState())
  client.emit('spawn')
  await connecting

  session.selectHotbar(2)
  assert.equal(session.selectedHotbarSlot(), 2)
  const equipment = queued.findLast(entry => entry.name === 'mob_equipment')?.packet
  assert.equal(equipment.selected_slot, 2)
  assert.equal(equipment.item.stack_id, 34)

  session.interactBlock({ blockPosition: [3, 63, 4], blockRuntimeId: 987, face: 1 })
  const startInteraction = queued.filter(entry => entry.name === 'player_action').at(-1).packet
  assert.equal(startInteraction.action, 'start_item_use_on')
  assert.deepEqual(startInteraction.position, { x: 3, y: 63, z: 4 })
  assert.equal(startInteraction.face, 1)
  while (!queued.some(entry => entry.name === 'player_auth_input' && entry.packet.transaction)) await nextPacket()
  const interaction = queued.filter(entry => entry.name === 'player_auth_input' && entry.packet.transaction).at(-1).packet
  assert.ok(interaction.input_data.includes('item_interact'))
  assert.equal(interaction.transaction.data.block_runtime_id, 987)
  assert.equal(interaction.block_action, undefined)
  while (queued.filter(entry => entry.name === 'player_action').length < 2) await nextPacket()
  const interactionActions = queued.filter(entry => entry.name === 'player_action').slice(-2)
  assert.deepEqual(interactionActions.map(entry => entry.packet.action), ['start_item_use_on', 'stop_item_use_on'])

  session.itemPalette.set('minecraft:test_item', session.heldItem.network_id)
  session.dropSelected(false)
  const drop = queued.filter(entry => entry.name === 'inventory_transaction').at(-1).packet
  assert.equal(drop.transaction.transaction_type, 'normal')
  assert.equal(drop.transaction.actions[0].new_item.count, 0)
  assert.equal(drop.transaction.actions[1].new_item.count, 1)
  await session.disconnect('test complete')
})

test('move-entity delta coordinates update the target used by attack', async t => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'endbot-protocol-session-'))
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }))
  const client = fakeLiveClient()
  let resolveAttack
  const attacked = new Promise(resolve => { resolveAttack = resolve })
  client.queue = (name, packet) => {
    if (name === 'inventory_transaction' && packet.transaction.transaction_type === 'item_use_on_entity') {
      resolveAttack(packet.transaction.transaction_data.entity_runtime_id)
    }
  }
  const { session, connecting } = connectedSession(directory, client)
  await turn()
  client.emit('start_game', { player_position: { x: 0, y: 64, z: 0 }, rotation: { x: 0, z: 0 } })
  client.emit('add_entity', {
    runtime_id: 99n,
    unique_id: 100n,
    entity_type: 'minecraft:zombie',
    // On the Bot's floor: the Bot's position is its eye, a mob's is its feet.
    position: { x: 0, y: 62.38, z: 20 }
  })
  client.emit('move_entity_delta', {
    runtime_entity_id: 99n,
    z: 2,
    on_ground: true,
    force_move: false,
    force_move_local_entity: false,
    force_completion: false,
    ticks: 1n
  })
  const inputs = new InputState()
  inputs.setAction('attack', 'once')
  session.applyInputs(inputs)
  client.emit('spawn')
  await connecting

  assert.equal(await attacked, 99n)
  await session.disconnect('test complete')
})

test('a crosshair attack measures from the eye, so a mob on the same floor is hit and one overhead is not', async t => {
  const queued = []
  const { session, inputs, add } = await entitySession(t, queued)
  // Overhead: its feet two blocks above the Bot's eye, where the old double eye offset looked.
  add(80n, 'minecraft:zombie', { x: 0, y: 66, z: 2 })
  inputs.setAction('attack', 'interval', 2)
  session.applyInputs(inputs)
  await until(() => queued.filter(entry => entry.name === 'animate').length >= 2)
  assert.deepEqual(entityClicks(queued), [])
  add(81n, 'minecraft:zombie', { x: 0, y: 62.38, z: 2 })
  await until(() => entityClicks(queued).length >= 1)
  assert.equal(entityClicks(queued)[0], '81')
})

test('jump once taps and releases instead of holding through the flight', async t => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'endbot-protocol-session-'))
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }))
  const client = fakeLiveClient()
  const authInputs = []
  const waiters = []
  client.queue = (name, packet) => {
    if (name !== 'player_auth_input') return
    authInputs.push(packet)
    waiters.splice(0).forEach(resolve => resolve())
  }
  const nextTick = () => new Promise(resolve => waiters.push(resolve))
  const { session, connecting } = connectedSession(directory, client)
  await turn()
  client.emit('start_game', { player_position: { x: 0, y: 64, z: 0 }, rotation: { x: 0, z: 0 } })
  const inputs = new InputState()
  inputs.setAction('jump', 'once')
  session.applyInputs(inputs)
  client.emit('spawn')
  await connecting
  for (let tick = 0; tick < 6; tick += 1) await nextTick()

  // The trigger tick presses the key; later airborne ticks must release it so
  // BDS sees a tap. Holding `jumping` through the predicted flight made the
  // server bunny-hop on every landing with no action left for `jump stop`.
  assert.ok(authInputs[0].input_data.includes('jump_down'))
  assert.ok(authInputs[0].input_data.includes('start_jumping'))
  assert.ok(authInputs[0].input_data.includes('jumping'))
  for (const packet of authInputs.slice(1, 6)) {
    assert.equal(packet.input_data.includes('jumping'), false)
    assert.equal(packet.input_data.includes('jump_down'), false)
    assert.equal(packet.input_data.includes('start_jumping'), false)
  }
  // Single ballistic launch: every predicted tick stays above takeoff.
  for (const packet of authInputs.slice(0, 6)) assert.ok(packet.position.y > 64)

  // Authoritative landing must not produce a second jump.
  client.emit('correct_player_move_prediction', {
    prediction_type: 'player',
    position: { x: 0, y: 64, z: 0 },
    delta: { x: 0, y: 0, z: 0 },
    on_ground: true,
    tick: 50n
  })
  for (let tick = 0; tick < 3; tick += 1) await nextTick()
  for (const packet of authInputs.slice(-3)) {
    assert.equal(packet.input_data.includes('jumping'), false)
    assert.equal(packet.input_data.includes('jump_down'), false)
    assert.equal(packet.input_data.includes('start_jumping'), false)
  }
  assert.equal(authInputs.at(-1).position.y, 64)
  assert.ok(authInputs.at(-1).input_data.includes('vertical_collision'))
  await session.disconnect('test complete')
})

test('jump stop clears a continuous hold', async t => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'endbot-protocol-session-'))
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }))
  const client = fakeLiveClient()
  const authInputs = []
  const waiters = []
  client.queue = (name, packet) => {
    if (name !== 'player_auth_input') return
    authInputs.push(packet)
    waiters.splice(0).forEach(resolve => resolve())
  }
  const nextTick = () => new Promise(resolve => waiters.push(resolve))
  const { session, connecting } = connectedSession(directory, client)
  await turn()
  client.emit('start_game', { player_position: { x: 0, y: 64, z: 0 }, rotation: { x: 0, z: 0 } })
  const inputs = new InputState()
  inputs.setAction('jump', 'continuous')
  session.applyInputs(inputs)
  client.emit('spawn')
  await connecting
  for (let tick = 0; tick < 3; tick += 1) await nextTick()
  for (const packet of authInputs.slice(0, 3)) {
    assert.ok(packet.input_data.includes('jumping'))
  }

  inputs.setAction('jump', 'stop')
  session.applyInputs(inputs)
  for (let tick = 0; tick < 3; tick += 1) await nextTick()
  for (const packet of authInputs.slice(-3)) {
    assert.equal(packet.input_data.includes('jumping'), false)
    assert.equal(packet.input_data.includes('jump_down'), false)
    assert.equal(packet.input_data.includes('start_jumping'), false)
  }
  await session.disconnect('test complete')
})

test('drop predicts selected-slot inventory and re-announces equipment', async t => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'endbot-protocol-session-'))
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }))
  const client = fakeLiveClient()
  const queued = []
  client.queue = (name, packet) => queued.push({ name, packet })
  const { session, connecting } = connectedSession(directory, client)
  await turn()
  client.emit('start_game', { player_position: { x: 0, y: 64, z: 0 }, rotation: { x: 0, z: 0 } })
  const items = Array(9).fill(undefined).map(() => ({ ...EMPTY_ITEM }))
  items[0] = { ...usableHeldItem(), count: 5 }
  client.emit('inventory_content', { window_id: 'inventory', input: items })
  client.emit('player_hotbar', { window_id: 'inventory', selected_slot: 0 })
  client.emit('spawn')
  await connecting
  queued.length = 0

  // BDS applies our drop silently, so the session predicts the selected
  // slot exactly like the queued transaction and announces the new held
  // item for observers; otherwise the cache keeps the dropped item and
  // the hand rendering goes stale.
  session.itemPalette.set('minecraft:test_item', session.heldItem.network_id)
  session.dropSelected(false)
  const drop = queued.filter(entry => entry.name === 'inventory_transaction').at(-1).packet
  assert.equal(drop.transaction.transaction_type, 'normal')
  assert.equal(drop.transaction.actions[0].new_item.count, 4)
  assert.equal(drop.transaction.actions[1].new_item.count, 1)
  assert.equal(session.inventory[0].count, 4)
  const announced = queued.filter(entry => entry.name === 'mob_equipment').at(-1).packet
  assert.equal(announced.selected_slot, 0)
  assert.equal(announced.item.count, 4)

  session.itemPalette.set('minecraft:test_item', session.heldItem.network_id)
  session.dropSelected(true)
  const dropStack = queued.filter(entry => entry.name === 'inventory_transaction').at(-1).packet
  assert.equal(dropStack.transaction.actions[0].new_item.count, 0)
  assert.equal(dropStack.transaction.actions[1].new_item.count, 4)
  assert.equal(session.inventory[0].network_id, 0)
  const announcedEmpty = queued.filter(entry => entry.name === 'mob_equipment').at(-1).packet
  assert.equal(announcedEmpty.item.network_id, 0)
  await session.disconnect('test complete')
})

test('drop on an empty selected slot fails before sending', async t => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'endbot-protocol-session-'))
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }))
  const client = fakeLiveClient()
  const queued = []
  client.queue = (name, packet) => queued.push({ name, packet })
  const { session, connecting } = connectedSession(directory, client)
  await turn()
  client.emit('start_game', { player_position: { x: 0, y: 64, z: 0 }, rotation: { x: 0, z: 0 } })
  session.applyInputs(new InputState())
  client.emit('spawn')
  await connecting
  queued.length = 0

  assert.throws(() => session.dropSelected(false), /Selected hotbar slot is empty/)
  assert.throws(() => session.dropSelected(true), /Selected hotbar slot is empty/)
  assert.equal(queued.filter(entry => entry.name === 'inventory_transaction').length, 0)
  await session.disconnect('test complete')
})

test('strafe left and right follow the facing instead of its mirror', async t => {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'endbot-protocol-session-'))
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }))
  const client = fakeLiveClient()
  const queued = []
  const waiters = []
  client.queue = (name, packet) => {
    queued.push({ name, packet })
    waiters.splice(0).forEach(resolve => resolve())
  }
  const nextPacket = () => new Promise(resolve => waiters.push(resolve))
  const { session, connecting } = connectedSession(directory, client)
  await turn()
  // Yaw 0 faces +Z (south). East (+X) is to the left of a south-facing
  // player, so strafing left must move toward +X in both the serialized
  // move vector and the predicted displacement. The key-state flags keep
  // vanilla key semantics: the strafe-left key reports 'left'.
  client.emit('start_game', { player_position: { x: 0, y: 64, z: 0 }, rotation: { x: 0, z: 0 } })
  const inputs = new InputState()
  inputs.setLook(0, 0)
  inputs.setMovement('left')
  session.applyInputs(inputs)
  client.emit('spawn')
  await connecting
  let tick
  while (!queued.some(entry => entry.name === 'player_auth_input' &&
    (entry.packet.move_vector.x !== 0 || entry.packet.move_vector.z !== 0))) await nextPacket()
  tick = queued.filter(entry => entry.name === 'player_auth_input' &&
    (entry.packet.move_vector.x !== 0 || entry.packet.move_vector.z !== 0)).at(-1).packet
  assert.deepEqual(tick.move_vector, { x: 1, z: 0 })
  assert.ok(tick.delta.x > 0)
  assert.equal(tick.delta.z, 0)
  assert.ok(tick.input_data.includes('left'))
  assert.ok(!tick.input_data.includes('right'))

  queued.length = 0
  inputs.setMovement('right')
  while (!queued.some(entry => entry.name === 'player_auth_input' &&
    (entry.packet.move_vector.x !== 0 || entry.packet.move_vector.z !== 0))) await nextPacket()
  tick = queued.filter(entry => entry.name === 'player_auth_input' &&
    (entry.packet.move_vector.x !== 0 || entry.packet.move_vector.z !== 0)).at(-1).packet
  assert.deepEqual(tick.move_vector, { x: -1, z: 0 })
  assert.ok(tick.delta.x < 0)
  assert.equal(tick.delta.z, 0)
  assert.ok(tick.input_data.includes('right'))
  assert.ok(!tick.input_data.includes('left'))
  await session.disconnect('test complete')
})

function usableHeldItem () {
  return {
    network_id: 882,
    count: 1,
    metadata: 0,
    has_stack_id: true,
    stack_id: 34,
    block_runtime_id: 0,
    extra: { has_nbt: 0, nbt: undefined, can_place_on: [], can_destroy: [] }
  }
}

async function entitySession (t, queued) {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'endbot-protocol-session-'))
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }))
  const client = fakeLiveClient()
  client.queue = (name, packet) => queued.push({ name, packet })
  const { session, connecting } = connectedSession(directory, client)
  await turn()
  client.emit('start_game', { entity_id: -5n, player_position: { x: 0, y: 64, z: 0 }, rotation: { x: 0, z: 0 } })
  const inputs = new InputState()
  session.applyInputs(inputs)
  client.emit('spawn')
  await connecting
  t.after(() => session.disconnect('test complete'))
  const add = (runtimeId, type, position) => client.emit('add_entity', {
    runtime_id: runtimeId, unique_id: -runtimeId, entity_type: type, position
  })
  return { session, client, inputs, add }
}

const nextTick = () => new Promise(resolve => setTimeout(resolve, 80))
// Ticks run on real timers and slow down when other test files are busy: wait for the result, not for a guess at the time.
const until = async (condition, seconds = 10) => {
  const deadline = Date.now() + seconds * 1000
  while (!condition() && Date.now() < deadline) await new Promise(resolve => setTimeout(resolve, 20))
}
const entityClicks = queued => queued.filter(entry => entry.name === 'inventory_transaction' &&
  entry.packet.transaction.transaction_type === 'item_use_on_entity')
  .map(entry => String(entry.packet.transaction.transaction_data.entity_runtime_id))

test('nearby entities exclude players and stay sorted and bounded', async t => {
  const { session, client, add } = await entitySession(t, [])
  add(20n, 'minecraft:cow', { x: 0, y: 64, z: 5 })
  add(21n, 'minecraft:sheep', { x: 0, y: 64, z: 2 })
  add(22n, 'minecraft:zombie', { x: 0, y: 64, z: 40 })
  client.emit('add_player', { runtime_id: 23n, unique_id: -23n, position: { x: 0, y: 64, z: 1 } })
  const entities = session.nearbyEntities()
  assert.deepEqual(entities.map(entity => [entity.runtimeId, entity.type]),
    [['21', 'minecraft:sheep'], ['20', 'minecraft:cow']])
})

test('interact entity turns toward the nearest match and right-clicks it on the next tick', async t => {
  const queued = []
  const { session, inputs, add } = await entitySession(t, queued)
  add(20n, 'minecraft:cow', { x: 3, y: 64, z: 0 })
  add(21n, 'minecraft:cow', { x: 0, y: 64, z: 5 })
  add(22n, 'minecraft:sheep', { x: 0, y: 64, z: 1 })
  const target = session.interactEntity({ type: 'cow' })
  assert.equal(target.runtimeId, '20')
  assert.ok(Math.abs(inputs.snapshot().look.yaw - 270) < 0.01)
  await nextTick()
  const transaction = queued.find(entry => entry.name === 'inventory_transaction')
  assert.equal(transaction.packet.transaction.transaction_type, 'item_use_on_entity')
  assert.equal(transaction.packet.transaction.transaction_data.action_type, 'interact')
  assert.equal(transaction.packet.transaction.transaction_data.entity_runtime_id, 20n)
  const order = queued.map(entry => entry.name)
  assert.ok(order.indexOf('player_auth_input') < order.indexOf('inventory_transaction'))
  assert.equal(session.pendingEntityInteraction, undefined)
})

test('interact entity rejects players, unknown IDs and targets out of reach', async t => {
  const { session, client, add } = await entitySession(t, [])
  add(20n, 'minecraft:cow', { x: 0, y: 64, z: 12 })
  client.emit('add_player', { runtime_id: 23n, unique_id: -23n, position: { x: 0, y: 64, z: 1 } })
  assert.throws(() => session.interactEntity({ type: 'cow' }), /No matching entity within reach/)
  assert.throws(() => session.interactEntity({}), /No entity within reach/)
  assert.throws(() => session.interactEntity({ runtimeId: '23' }), /No entity with that ID/)
  assert.throws(() => session.interactEntity({ runtimeId: '20' }), /out of reach/)
})

test('riding follows the vehicle until BDS removes the link, and dismount leaves it', async t => {
  const queued = []
  const { session, client, add } = await entitySession(t, queued)
  add(30n, 'minecraft:minecart', { x: 0, y: 64, z: 2 })
  client.emit('set_entity_link', { link: { ridden_entity_id: -30n, rider_entity_id: -5n, type: 1 } })
  assert.deepEqual(session.vehicleStatus(), { type: 'minecraft:minecart', runtimeId: '30' })
  client.emit('move_entity', { runtime_entity_id: 30n, position: { x: 0, y: 64, z: 12 } })
  await nextTick()
  const last = queued.filter(entry => entry.name === 'player_auth_input').at(-1)
  assert.equal(last.packet.position.z, 12)
  // Eyes as if standing on the block the vehicle is in, not the boarding height.
  assert.equal(last.packet.position.y, 64 + 1.62)
  assert.deepEqual(session.dismount(), { type: 'minecraft:minecart', runtimeId: '30' })
  const leave = queued.find(entry => entry.name === 'interact' && entry.packet.action_id === 'leave_vehicle')
  assert.equal(leave.packet.target_entity_id, 30n)
  client.emit('set_entity_link', { link: { ridden_entity_id: -30n, rider_entity_id: -5n, type: 0 } })
  assert.equal(session.vehicleStatus(), null)
  assert.throws(() => session.dismount(), /not riding/)
})

test('links for other riders and a removed vehicle do not leave stale riding state', async t => {
  const { session, client, add } = await entitySession(t, [])
  add(30n, 'minecraft:minecart', { x: 0, y: 64, z: 2 })
  client.emit('set_entity_link', { link: { ridden_entity_id: -30n, rider_entity_id: -99n, type: 1 } })
  assert.equal(session.vehicleStatus(), null)
  client.emit('set_entity_link', { link: { ridden_entity_id: -30n, rider_entity_id: -5n, type: 1 } })
  client.emit('remove_entity', { entity_id_self: -30n })
  assert.equal(session.vehicleStatus(), null)
})

test('a rider can switch vehicles and keeps a repeated link', async t => {
  const { session, client, add } = await entitySession(t, [])
  add(30n, 'minecraft:minecart', { x: 0, y: 64, z: 2 })
  add(31n, 'minecraft:boat', { x: 3, y: 64, z: 2 })
  client.emit('set_entity_link', { link: { ridden_entity_id: -30n, rider_entity_id: -5n, type: 1 } })
  client.emit('move_entity', { runtime_entity_id: 30n, position: { x: 0, y: 64, z: 3 } })
  // The nearest target skips the vehicle the Bot is riding.
  assert.equal(session.interactEntity({}).runtimeId, '31')
  client.emit('set_entity_link', { link: { ridden_entity_id: -31n, rider_entity_id: -5n, type: 1 } })
  client.emit('set_entity_link', { link: { ridden_entity_id: -30n, rider_entity_id: -5n, type: 0 } })
  assert.deepEqual(session.vehicleStatus(), { type: 'minecraft:boat', runtimeId: '31' })
  const seat = session.vehicle
  client.emit('set_entity_link', { link: { ridden_entity_id: -31n, rider_entity_id: -5n, type: 1 } })
  assert.equal(session.vehicle, seat)
})

test('dismount reports the exit spot while riding, then leaves and stays there', async t => {
  const queued = []
  const { session, client, add } = await entitySession(t, queued)
  add(31n, 'minecraft:boat', { x: 0, y: 64, z: 2 })
  client.emit('set_entity_link', { link: { ridden_entity_id: -31n, rider_entity_id: -5n, type: 1 } })
  assert.throws(() => session.dismount({ x: 9, y: 64, z: 2 }), /too far/)
  session.dismount({ x: 1.5, y: 64, z: 2.5 })
  assert.throws(() => session.dismount(), /already pending/)
  assert.equal(queued.some(entry => entry.packet?.action_id === 'leave_vehicle'), false)
  await nextTick()
  await nextTick()
  const inputs = queued.filter(entry => entry.name === 'player_auth_input')
  const leave = queued.findIndex(entry => entry.packet?.action_id === 'leave_vehicle')
  assert.ok(leave > 0)
  assert.equal(queued[leave].packet.target_entity_id, 31n)
  const before = queued.slice(0, leave).filter(entry => entry.name === 'player_auth_input').at(-1)
  assert.deepEqual(before.packet.position, { x: 1.5, y: 65.62, z: 2.5 })
  assert.ok(inputs.length >= 2)
  client.emit('set_entity_link', { link: { ridden_entity_id: -31n, rider_entity_id: -5n, type: 0 } })
  assert.equal(session.vehicleStatus(), null)
  assert.deepEqual(session.position, { x: 1.5, y: 65.62, z: 2.5 })
})

test('own hunger and saturation come from update_attributes; other entities are ignored', async t => {
  const { session, client } = await entitySession(t, [])
  assert.deepEqual(session.vitals(), { hunger: null, saturation: null })
  client.emit('update_attributes', { runtime_entity_id: 99n, attributes: [{ name: 'minecraft:player.hunger', current: 3 }] })
  client.emit('update_attributes', { runtime_entity_id: 7n, attributes: [
    { name: 'minecraft:player.hunger', current: 17 }, { name: 'minecraft:player.saturation', current: 4.5 },
    { name: 'minecraft:health', current: 20 }] })
  assert.deepEqual(session.vitals(), { hunger: 17, saturation: 4.5 })
})

test('nearby entities filter by id or type before the list limit', async t => {
  const { session, add } = await entitySession(t, [])
  for (let index = 0; index < 12; index++) add(BigInt(40 + index), 'minecraft:sheep', { x: index, y: 64, z: 1 })
  add(60n, 'minecraft:cow', { x: 0, y: 64, z: 15 })
  assert.equal(session.nearbyEntities().length, 10)
  assert.deepEqual(session.nearbyEntities({ type: 'cow' }).map(entity => entity.runtimeId), ['60'])
  assert.deepEqual(session.nearbyEntities({ runtimeId: '51' }).map(entity => entity.type), ['minecraft:sheep'])
})

test('dropped items are listed only as @item, follow moves and leave when picked up', async t => {
  const { session, client, add } = await entitySession(t, [])
  add(20n, 'minecraft:cow', { x: 0, y: 64, z: 2 })
  const drop = (id, z) => client.emit('add_item_entity', {
    runtime_entity_id: id, entity_id_self: -id, position: { x: 0, y: 64, z } })
  drop(70n, 3)
  drop(71n, 40)
  assert.deepEqual(session.nearbyEntities().map(entity => entity.runtimeId), ['20'])
  assert.deepEqual(session.nearbyEntities({ type: 'item' }).map(entity => [entity.runtimeId, entity.type]),
    [['70', 'minecraft:item']])
  assert.throws(() => session.interactEntity({ type: 'item' }))
  client.emit('move_entity_delta', { runtime_entity_id: 71n, z: 1 })
  client.emit('move_entity', { runtime_entity_id: 70n, position: { x: 0, y: 64, z: 5 } })
  assert.deepEqual(session.nearbyEntities({ type: 'item' }).map(entity => entity.runtimeId), ['71', '70'])
  client.emit('remove_entity', { entity_id_self: -71n })
  assert.deepEqual(session.nearbyEntities({ type: 'item' }).map(entity => entity.runtimeId), ['70'])
  client.emit('change_dimension', { dimension: 1, position: { x: 0, y: 64, z: 0 }, respawn: false })
  assert.deepEqual(session.nearbyEntities({ type: 'item' }), [])
})

test('nearby entities list up to a given limit, nearest first, after the type filter', async t => {
  const { session, add } = await entitySession(t, [])
  for (let index = 0; index < 12; index++) add(BigInt(40 + index), 'minecraft:sheep', { x: index, y: 64, z: 1 })
  add(60n, 'minecraft:cow', { x: 0, y: 64, z: 15 })
  assert.equal(session.nearbyEntities({ limit: 64 }).length, 13)
  assert.deepEqual(session.nearbyEntities({ limit: 3 }).map(entity => entity.runtimeId), ['40', '41', '42'])
  assert.equal(session.nearbyEntities({ type: 'sheep', limit: 64 }).length, 12)
  assert.deepEqual(session.nearbyEntities({ type: 'cow', limit: 1 }).map(entity => entity.runtimeId), ['60'])
  // Without a limit the list is the ten it has always been.
  assert.equal(session.nearbyEntities({ type: 'sheep' }).length, 10)
})

test('a plugin unsupported notice starts a fall only for this Bot on the ground and not riding', async t => {
  const { session, client, add } = await entitySession(t, [])
  const notice = identityId => client.emit('script_custom_event', {
    event_name: 'endbot:unsupported-v1', event_data: JSON.stringify({ identityId })
  })
  session.onGround = true
  notice('00000000-0000-4000-8000-000000000099')
  assert.equal(session.onGround, true)
  notice(session.profile.identityId)
  assert.equal(session.onGround, false)
  session.onGround = true
  add(31n, 'minecraft:boat', { x: 0, y: 64, z: 2 })
  client.emit('set_entity_link', { link: { ridden_entity_id: -31n, rider_entity_id: -5n, type: 1 } })
  notice(session.profile.identityId)
  assert.equal(session.onGround, true)
})

test('attack @selector turns to the entity and left-clicks it within melee reach', async t => {
  const queued = []
  const { session, add } = await entitySession(t, queued)
  add(70n, 'minecraft:zombie', { x: 0, y: 64, z: 3 })
  add(71n, 'minecraft:zombie', { x: 0, y: 64, z: 5.5 })
  assert.throws(() => session.attackEntity({ runtimeId: '71' }), /out of reach/)
  assert.equal(session.attackEntity({ type: 'zombie' }).runtimeId, '70')
  await nextTick()
  const transaction = queued.find(entry => entry.name === 'inventory_transaction')
  assert.equal(transaction.packet.transaction.transaction_data.action_type, 'attack')
  assert.equal(transaction.packet.transaction.transaction_data.entity_runtime_id, 70n)
})

const attackClicks = queued => queued.filter(entry => entry.name === 'inventory_transaction' &&
  entry.packet.transaction.transaction_data?.action_type === 'attack')
  .map(entry => String(entry.packet.transaction.transaction_data.entity_runtime_id))

test('an entity in reach that the sight list leaves out is refused as blocked', async t => {
  // #306 B3: the controller reports what the Bot sees; the runtime still applies the reach.
  const queued = []
  const { session, add } = await entitySession(t, queued)
  add(70n, 'minecraft:zombie', { x: 0, y: 64, z: 2 })
  add(71n, 'minecraft:zombie', { x: 0, y: 64, z: 3 })
  add(72n, 'minecraft:zombie', { x: 0, y: 64, z: 5.5 })
  const blocked = error => error.code === 'blocked' && /Target is blocked by another block/.test(error.message)
  assert.throws(() => session.attackEntity({ runtimeId: '70', visible: new Set(['71']) }), blocked)
  assert.throws(() => session.attackEntity({ type: 'zombie', visible: new Set() }), blocked)
  assert.throws(() => session.interactEntity({ type: 'zombie', visible: new Set(['99']) }), blocked)
  // Reach and a missing match keep their own answers.
  assert.throws(() => session.attackEntity({ runtimeId: '72', visible: new Set(['72']) }), /out of reach/)
  assert.throws(() => session.attackEntity({ type: 'cow', visible: new Set(['70']) }), /No matching entity within reach/)
  // The nearest one in sight is chosen, past a nearer hidden one.
  assert.equal(session.attackEntity({ type: 'zombie', visible: new Set(['71']) }).runtimeId, '71')
  await until(() => attackClicks(queued).length === 1)
  assert.deepEqual(attackClicks(queued), ['71'])
})

test('a sighted repeat strikes only what is reported in sight, as fast as an unsighted one', async t => {
  const queued = []
  const { session, inputs, add } = await entitySession(t, queued)
  add(70n, 'minecraft:zombie', { x: 0, y: 64, z: 2 })
  add(71n, 'minecraft:zombie', { x: 0, y: 64, z: 3 })
  const start = visible => {
    inputs.setAction('attack', 'continuous', undefined, undefined, undefined, { type: 'minecraft:zombie' },
      undefined, undefined, visible)
    session.applyInputs(inputs)
    return inputs.actionRevision('attack')
  }
  // Swings in 40 ticks; the controller renews the list as its poll would. With nothing in the hand to
  // change, a repeated click settles for CLICK_SETTLE_TICKS, so this is about four swings either way.
  const pace = async job => {
    const from = { tick: inputs.tick, clicks: attackClicks(queued).length }
    await until(() => {
      if (job !== undefined) inputs.renewSight('attack', job, ['71'])
      return inputs.tick >= from.tick + 40
    })
    return attackClicks(queued).length - from.clicks
  }
  const job = start(['71'])
  await until(() => attackClicks(queued).length >= 1)
  const sighted = await pace(job)
  assert.ok(attackClicks(queued).every(id => id === '71'))

  // Nothing in sight: the repeat keeps running and swings at nothing.
  inputs.renewSight('attack', job, [])
  const tick = inputs.tick
  await until(() => inputs.tick >= tick + 3)
  const held = attackClicks(queued).length
  await until(() => inputs.tick >= tick + 13)
  assert.equal(attackClicks(queued).length, held)
  assert.equal(inputs.actionRevision('attack'), job)
  inputs.renewSight('attack', job, ['70'])
  await until(() => attackClicks(queued).at(-1) === '70')
  assert.equal(attackClicks(queued).at(-1), '70')

  // The same repeat without a sight list: the pace is the same.
  start(undefined)
  await until(() => attackClicks(queued).at(-1) === '70' && inputs.tick > tick + 20)
  const plain = await pace()
  assert.ok(sighted >= 3 && Math.abs(sighted - plain) <= 1, `sighted ${sighted}, plain ${plain}`)
})

test('an attack without a target picks only what its sight list holds, players too', async t => {
  // #306 B3: an entity behind a block is swung at like empty air.
  const queued = []
  const { session, client, inputs, add } = await entitySession(t, queued)
  add(71n, 'minecraft:zombie', { x: 0, y: 62.38, z: 2 })
  const swings = () => queued.filter(entry => entry.name === 'animate').length
  const once = async visible => {
    const before = { swings: swings(), hits: attackClicks(queued).length }
    inputs.setAction('attack', 'once', undefined, undefined, undefined, undefined, undefined, undefined, visible)
    session.applyInputs(inputs)
    await until(() => swings() > before.swings)
    assert.equal(swings(), before.swings + 1)
    return attackClicks(queued).slice(before.hits)
  }
  assert.deepEqual(await once([]), [])
  assert.deepEqual(await once(['99']), [])
  assert.deepEqual(await once(['71']), ['71'])
  assert.deepEqual(await once(undefined), ['71'])
  // A player farther along the look is nearer the crosshair than the zombie at the Bot's feet.
  client.emit('add_player', { runtime_id: 23n, unique_id: -23n, position: { x: 0, y: 62.38, z: 3 } })
  assert.deepEqual(await once(undefined), ['23'])
  assert.deepEqual(await once(['23', '71']), ['23'])
  assert.deepEqual(await once(['71']), ['71'])
  assert.deepEqual(await once([]), [])
})

test('an attack without a target aims at the body of a player that has moved', async t => {
  // #306 Q-B3g: add_player gives a player's feet and move_player its eyes. Taken as feet, the eyes put the
  // aim a block over the head, and a look at a player two blocks ahead picked nothing.
  const queued = []
  const { session, client, inputs } = await entitySession(t, queued)
  const feet = 64 - 1.62  // on the Bot's floor: the Bot's own position is its eyes
  client.emit('add_player', { runtime_id: 23n, unique_id: -23n, position: { x: 0, y: feet, z: 4 } })
  const moved = z => client.emit('move_player', {
    runtime_id: 23n, position: { x: 0, y: 64, z }, pitch: 0, yaw: 180, mode: 'normal', on_ground: true, tick: 30n
  })
  const once = async () => {
    const swings = () => queued.filter(entry => entry.name === 'animate').length
    const before = { swings: swings(), hits: attackClicks(queued).length }
    inputs.setAction('attack', 'once')
    session.applyInputs(inputs)
    await until(() => swings() > before.swings)
    return attackClicks(queued).slice(before.hits)
  }
  moved(2)
  // The Bot looks straight ahead, at the player's head; the aim is a block above its feet.
  assert.deepEqual(await once(), ['23'])
  // A look over the head, where the aim was before, picks nothing at this distance.
  inputs.setLook(0, -27)
  assert.deepEqual(await once(), [])
  // A teleport of the player is taken the same way.
  inputs.setLook(0, 0)
  moved(30)
  assert.deepEqual(await once(), [])
  client.emit('move_player', {
    runtime_id: 23n, position: { x: 0, y: 64, z: 2 }, pitch: 0, yaw: 180, mode: 'teleport', on_ground: true, tick: 31n
  })
  assert.deepEqual(await once(), ['23'])
})

test('a sighted attack without a target swings every tick, as an unsighted one does', async t => {
  const queued = []
  const { session, inputs, add } = await entitySession(t, queued)
  add(71n, 'minecraft:zombie', { x: 0, y: 62.38, z: 2 })
  const pace = async visible => {
    const before = attackClicks(queued).length
    inputs.setAction('attack', 'continuous', undefined, undefined, undefined, undefined, undefined, undefined, visible)
    session.applyInputs(inputs)
    const job = inputs.actionRevision('attack')
    await until(() => attackClicks(queued).length > before)
    const from = { tick: inputs.tick, hits: attackClicks(queued).length }
    await until(() => {
      if (visible) inputs.renewSight('attack', job, visible)
      return inputs.tick >= from.tick + 40
    })
    return attackClicks(queued).length - from.hits
  }
  const sighted = await pace(['71'])
  const plain = await pace(undefined)
  assert.ok(sighted >= 38 && Math.abs(sighted - plain) <= 2, `sighted ${sighted}, plain ${plain}`)
  // Its list emptied, it goes on swinging and hits nothing.
  inputs.setAction('attack', 'continuous', undefined, undefined, undefined, undefined, undefined, undefined, [])
  session.applyInputs(inputs)
  const swings = () => queued.filter(entry => entry.name === 'animate').length
  const before = { swings: swings(), hits: attackClicks(queued).length }
  await until(() => swings() >= before.swings + 5)
  assert.equal(attackClicks(queued).length, before.hits)
})

test('a sighted repeat keeps its pace when every click changes the held item', async t => {
  // With a weapon BDS reports the worn item after each hit, which ends the wait for it: the repeat then
  // clicks far more often than the 10-tick settle allows, and a sight list must not slow that either.
  const queued = []
  const { session, inputs, client, add } = await entitySession(t, queued)
  add(70n, 'minecraft:zombie', { x: 0, y: 64, z: 2 })
  let seen = 0
  let wear = 0
  const pace = async visible => {
    inputs.setAction('attack', 'continuous', undefined, undefined, undefined, { type: 'minecraft:zombie' },
      undefined, undefined, visible)
    session.applyInputs(inputs)
    const job = inputs.actionRevision('attack')
    await until(() => attackClicks(queued).length > seen)
    const from = { tick: inputs.tick, clicks: attackClicks(queued).length }
    await until(() => {
      if (attackClicks(queued).length > seen) {
        seen = attackClicks(queued).length
        client.emit('inventory_slot', { window_id: 'inventory', slot: 0,
          item: { network_id: 7, count: 1, metadata: ++wear } })
      }
      if (visible) inputs.renewSight('attack', job, visible)
      return inputs.tick >= from.tick + 40
    })
    return attackClicks(queued).length - from.clicks
  }
  const sighted = await pace(['70'])
  const plain = await pace(undefined)
  assert.ok(sighted >= 8 && Math.abs(sighted - plain) <= 2, `sighted ${sighted}, plain ${plain}`)
})

test('a counted targeted interact alternates between matches and stops after the count', async t => {
  const queued = []
  const { session, inputs, add } = await entitySession(t, queued)
  add(80n, 'minecraft:cow', { x: 0, y: 64, z: 2 })
  add(81n, 'minecraft:cow', { x: 0, y: 64, z: 3 })
  inputs.setAction('interact', 'interval', 2, undefined, undefined, { type: 'minecraft:cow' }, 3)
  session.applyInputs(inputs)
  await until(() => inputs.snapshot().actions.interact === undefined)
  assert.deepEqual(entityClicks(queued), ['80', '81', '80'])
  assert.equal(inputs.snapshot().actions.interact, undefined)
})

test('a counted targeted interact clicks a different entity each time while fresh ones are in reach', async t => {
  const queued = []
  const { session, inputs, add } = await entitySession(t, queued)
  add(80n, 'minecraft:cow', { x: 0, y: 64, z: 2 })
  add(81n, 'minecraft:cow', { x: 0, y: 64, z: 3 })
  add(82n, 'minecraft:cow', { x: 0, y: 64, z: 4 })
  inputs.setAction('interact', 'continuous', undefined, undefined, undefined, { type: 'minecraft:cow' }, 3)
  session.applyInputs(inputs)
  await until(() => inputs.snapshot().actions.interact === undefined)
  assert.deepEqual(entityClicks(queued), ['80', '81', '82'])
})

test('a repeated entity click waits for BDS to report the held item it changed', async t => {
  const queued = []
  const { session, inputs, client, add } = await entitySession(t, queued)
  const clicks = () => queued.filter(entry => entry.packet?.transaction?.transaction_type === 'item_use_on_entity').length
  add(80n, 'minecraft:cow', { x: 0, y: 64, z: 2 })
  add(81n, 'minecraft:cow', { x: 0, y: 64, z: 3 })
  inputs.setAction('interact', 'continuous', undefined, undefined, undefined, { type: 'minecraft:cow' }, 2)
  session.applyInputs(inputs)
  await new Promise(resolve => setTimeout(resolve, 200))
  assert.equal(clicks(), 1)  // the stale held item would make BDS reject a second click now
  client.emit('inventory_slot', { window_id: 'inventory', slot: 0, item: { network_id: 7, count: 4, metadata: 0 } })
  await until(() => clicks() === 2)
  assert.equal(clicks(), 2)
})

test('a repeated targeted click carries its own aim in the same tick input', async t => {
  const queued = []
  const { session, inputs, add } = await entitySession(t, queued)
  add(80n, 'minecraft:cow', { x: 2, y: 64, z: 0 })
  inputs.setAction('interact', 'continuous', undefined, undefined, undefined, { type: 'minecraft:cow' }, 1)
  session.applyInputs(inputs)
  await until(() => entityClicks(queued).length > 0)
  const click = queued.findIndex(entry => entry.packet?.transaction?.transaction_type === 'item_use_on_entity')
  const input = queued.slice(0, click).findLast(entry => entry.name === 'player_auth_input')
  assert.ok(Math.abs(((input.packet.yaw % 360) + 360) % 360 - 270) < 1, `yaw ${input.packet.yaw}`)
})

test('a targeted attack with nothing in reach never falls back to the crosshair', async t => {
  const queued = []
  const { session, client, inputs } = await entitySession(t, queued)
  client.emit('add_player', { runtime_id: 23n, unique_id: -23n, position: { x: 0, y: 64, z: 1.5 } })
  client.emit('add_entity', { runtime_id: 24n, unique_id: -24n, entity_type: 'minecraft:cow', position: { x: 0, y: 64, z: 2.5 } })
  inputs.setAction('attack', 'continuous', undefined, undefined, undefined, { type: 'minecraft:zombie' })
  session.applyInputs(inputs)
  await new Promise(resolve => setTimeout(resolve, 300))
  assert.equal(queued.some(entry => entry.name === 'inventory_transaction'), false)
  assert.equal(queued.some(entry => entry.name === 'animate'), false)
})

test('a dimension change ends targeted actions but keeps untargeted ones', async t => {
  const { session, client, inputs } = await entitySession(t, [])
  inputs.setAction('attack', 'continuous', undefined, undefined, undefined, { type: 'minecraft:zombie' })
  inputs.setAction('jump', 'continuous')
  session.applyInputs(inputs)
  client.emit('change_dimension', { dimension: 1, position: { x: 0, y: 64, z: 0 }, respawn: false })
  assert.equal(inputs.snapshot().actions.attack, undefined)
  assert.equal(inputs.snapshot().actions.jump.mode, 'continuous')
})

test('targeted attack continuous re-aims and skips triggers with nothing in reach', async t => {
  const queued = []
  const { session, inputs, client, add } = await entitySession(t, queued)
  inputs.setAction('attack', 'interval', 2, 10, undefined, { type: 'minecraft:zombie' })
  session.applyInputs(inputs)
  await new Promise(resolve => setTimeout(resolve, 200))
  assert.equal(queued.some(entry => entry.packet?.transaction?.transaction_type === 'item_use_on_entity'), false)
  add(90n, 'minecraft:zombie', { x: 0, y: 64, z: 2 })
  await until(() => entityClicks(queued).length > 0)
  const attack = queued.find(entry => entry.packet?.transaction?.transaction_type === 'item_use_on_entity')
  assert.equal(attack.packet.transaction.transaction_data.action_type, 'attack')
  assert.throws(() => inputs.setAction('interact', 'continuous'), /needs a target/)
  assert.throws(() => inputs.setAction('jump', 'continuous', undefined, undefined, undefined, { type: 'cow' }), /attack and interact/)
  assert.throws(() => inputs.setAction('attack', 'once', undefined, undefined, undefined, { type: 'cow' }, 2), /Count/)
  client.emit('remove_entity', { entity_id_self: -90n })
})

test('a dismount BDS never confirms stops counting as riding, and @nearest skips drops', async t => {
  const queued = []
  const { session, client, add } = await entitySession(t, queued)
  add(60n, 'minecraft:boat', { x: 0, y: 64, z: 1 })
  add(61n, 'minecraft:item', { x: 0, y: 64, z: 0.5 })
  add(62n, 'minecraft:cow', { x: 0, y: 64, z: 3 })
  assert.equal(session.nearbyEntities()[0].type, 'minecraft:item')  // listed, but never the nearest target
  assert.equal(session.interactEntity({}).type, 'minecraft:boat')
  await nextTick()
  client.emit('set_entity_link', { link: { type: 1, ridden_entity_id: -60n, rider_entity_id: -5n } })
  assert.equal(session.vehicleStatus().type, 'minecraft:boat')
  session.dismount()
  assert.throws(() => session.dismount(), /already pending/)
  assert.equal(queued.filter(entry => entry.name === 'interact' && entry.packet.action_id === 'leave_vehicle').length, 1)
  await until(() => session.vehicleStatus() === null, 20)
  assert.equal(session.vehicleStatus(), null)
})

test('drop all before BDS sent the inventory is an error, not an empty success', async t => {
  const { session } = await entitySession(t, [])
  assert.throws(() => session.drop({ selector: 'all' }), /not synchronized/)
})

test('mining job ids survive continuous retargets and record only the job end', async t => {
  const { client, session, inputs } = await entitySession(t, [])
  const target = { blockPosition: [0, 64, 2], blockRuntimeId: 42, blockName: 'minecraft:stone', face: 2 }
  session.serverAuthoritativeMining = true
  inputs.setMovement('forward')
  session.startMining(target)
  const single = session.miningStatus().job
  assert.equal(single, 2)
  session.startMining(target)
  const repeated = session.miningStatus().job
  assert.equal(repeated, 3)
  assert.deepEqual(inputs.snapshot().ended.mining, { job: single, reason: 'target changed', state: 'canceled' })
  session.startMining({ ...target, blockPosition: [0, 64, 3] })
  const replacement = session.miningStatus().job
  assert.equal(replacement, 4)
  assert.deepEqual(inputs.snapshot().ended.mining, { job: repeated, reason: 'target changed', state: 'canceled' })
  session.stopMining()
  assert.deepEqual(inputs.snapshot().ended.mining, { job: replacement, reason: 'stopped', state: 'canceled' })

  session.startMiningLoop()
  const loopJob = session.miningStatus().job
  const loopId = session.miningStatus().loopId
  session.continueMining({ loopId, ...target })
  assert.equal(session.miningStatus().job, loopJob)
  client.emit('update_block', { position: { x: 0, y: 64, z: 2 }, block_runtime_id: 0, layer: 0 })
  assert.equal(session.miningStatus().state, 'waiting')
  assert.equal(session.miningStatus().job, loopJob)
  assert.equal(inputs.snapshot().ended.mining.job, replacement)
  session.continueMining({ loopId, ...target, blockPosition: [0, 64, 3] })
  assert.equal(session.miningStatus().job, loopJob)
  client.emit('update_block', { position: { x: 0, y: 64, z: 3 }, block_runtime_id: 0, layer: 0 })
  assert.equal(session.miningStatus().state, 'waiting')
  session.stopMining()
  assert.equal(session.miningStatus().job, loopJob)
  assert.deepEqual(inputs.snapshot().ended.mining, { job: loopJob, reason: 'stopped', state: 'canceled' })

  session.startMiningLoop()
  const waitingJob = session.miningStatus().job
  session.stopMining()
  assert.equal(session.miningStatus().job, waitingJob)
  assert.deepEqual(inputs.snapshot().ended.mining, { job: waitingJob, reason: 'stopped', state: 'canceled' })

  session.startMiningLoop()
  const replacedLoop = session.miningStatus().job
  session.startMiningLoop()
  assert.notEqual(session.miningStatus().job, replacedLoop)
  assert.deepEqual(inputs.snapshot().ended.mining, { job: replacedLoop, reason: 'continuous mining restarted', state: 'canceled' })
})

test('an expired controller lease stops a continuous mining loop as failed', async t => {
  const { session, inputs } = await entitySession(t, [])
  const lease = new ControllerLease()
  lease.heartbeat()
  inputs.controllerLease = lease
  inputs.controllerLeaseRevision = lease.revision
  inputs.controllerLeaseTicks = 199
  session.serverAuthoritativeMining = true
  session.startMiningLoop()
  assert.equal(session.miningStatus().state, 'waiting')
  await until(() => session.miningStatus()?.state === 'failed')
  assert.equal(session.miningStatus().reason, 'controller timed out')
})

test('mining accepts a block up to six blocks from the eyes, the reach the plugin targets within', async t => {
  const { session } = await entitySession(t, [])
  session.serverAuthoritativeMining = true
  session.startMining({ blockPosition: [0, 64, 6], blockRuntimeId: 1, blockName: 'minecraft:stone', face: 2 })
  assert.equal(session.miningStatus().state, 'active')
  assert.throws(() => session.startMining({ blockPosition: [0, 64, 7], blockRuntimeId: 1, face: 2 }), /out of reach/)
})

test('a supplied block click is sent only for the job that waits for it and counts toward its count', async t => {
  const queued = []
  const { session, inputs } = await entitySession(t, queued)
  inputs.setAction('interact', 'interval', 2, undefined, undefined, { supplied: true, label: 'chest' }, 1)
  session.applyInputs(inputs)
  const job = inputs.actionRevision('interact')
  await until(() => inputs.snapshot().actions.interact?.due)
  assert.equal(inputs.snapshot().actions.interact.due, true)
  const click = { blockPosition: [0, 63, 1], blockRuntimeId: 5, face: 1 }
  assert.throws(() => session.interactBlock({ ...click, job: job + 1 }), /No interaction is due/)
  session.interactBlock({ ...click, job })
  await until(() => inputs.snapshot().ended.interact?.reason === 'count reached')
  assert.deepEqual(inputs.snapshot().ended.interact, { job, reason: 'count reached' })
  const sent = queued.filter(entry => entry.name === 'player_auth_input' && entry.packet.transaction?.data?.block_runtime_id === 5)
  assert.equal(sent.length, 1)
  // The job is over: a late click for it is refused, and a plain one-shot click still works.
  assert.throws(() => session.interactBlock({ ...click, job }), /No interaction is due/)
  session.interactBlock(click)
})

test('a supplied entity click belongs to its job, and a trigger without a click only marks one due', async t => {
  const queued = []
  const { session, inputs, add } = await entitySession(t, queued)
  add(70n, 'minecraft:cow', { x: 0, y: 64, z: 2 })
  inputs.setAction('interact', 'continuous', undefined, undefined, undefined, { supplied: true, label: 'crosshair' }, 1)
  session.applyInputs(inputs)
  const job = inputs.actionRevision('interact')
  await until(() => inputs.snapshot().actions.interact?.due)
  assert.deepEqual(entityClicks(queued), [])
  assert.throws(() => session.interactEntity({ runtimeId: '70', job: job + 1 }), /No interaction is due/)
  assert.equal(session.interactEntity({ runtimeId: '70', job }).type, 'minecraft:cow')
  await until(() => inputs.snapshot().ended.interact?.reason === 'count reached')
  assert.deepEqual(inputs.snapshot().ended.interact, { job, reason: 'count reached' })
  assert.deepEqual(entityClicks(queued), ['70'])
})

test('count ends a jump after that many jumps', async t => {
  const { session, inputs } = await entitySession(t, [])
  inputs.setAction('jump', 'continuous', undefined, undefined, undefined, undefined, 1)
  session.applyInputs(inputs)
  const jump = inputs.actionRevision('jump')
  await until(() => inputs.snapshot().ended.jump?.reason === 'count reached')
  assert.deepEqual(inputs.snapshot().ended.jump, { job: jump, reason: 'count reached' })
})

test('a held jump counts every jump, though BDS reports no landing while the key is down', async t => {
  const { session, inputs } = await entitySession(t, [])
  inputs.setAction('jump', 'continuous', undefined, undefined, undefined, undefined, 3)
  session.applyInputs(inputs)
  const jump = inputs.actionRevision('jump')
  // Nothing arrives from BDS: the Bot lands where it took off, one 12-tick hop after another.
  await until(() => inputs.snapshot().ended.jump?.reason === 'count reached', 20)
  assert.deepEqual(inputs.snapshot().ended.jump, { job: jump, reason: 'count reached' })
})

test('a held jump does not land by itself once BDS has moved the Bot in the air', async t => {
  const { session, client, inputs } = await entitySession(t, [])
  inputs.setAction('jump', 'continuous', undefined, undefined, undefined, undefined, 2)
  session.applyInputs(inputs)
  await until(() => inputs.snapshot().actions.jump?.remainingCount === 1)
  // Knocked off a ledge, say: where it took off no longer says where it lands.
  client.emit('correct_player_move_prediction', {
    prediction_type: 'player', position: { x: 3, y: 64.5, z: 0 }, delta: { x: 0, y: -0.2, z: 0 }, on_ground: false,
    tick: 1000n
  })
  await new Promise(resolve => setTimeout(resolve, 1500))
  assert.equal(inputs.snapshot().actions.jump?.remainingCount, 1)
  assert.ok(session.position.y < 64)
  // BDS reports the landing, and the next jump counts.
  client.emit('correct_player_move_prediction', {
    prediction_type: 'player', position: { x: 3, y: 60, z: 0 }, delta: { x: 0, y: 0, z: 0 }, on_ground: true,
    tick: 2000n
  })
  await until(() => inputs.snapshot().ended.jump?.reason === 'count reached')
  assert.equal(inputs.snapshot().ended.jump.reason, 'count reached')
})

test('count ends a crosshair attack after that many hits', async t => {
  const queued = []
  const { session, inputs, add } = await entitySession(t, queued)
  inputs.setAction('attack', 'interval', 2, undefined, undefined, undefined, 2)
  session.applyInputs(inputs)
  const attack = inputs.actionRevision('attack')
  // Swings at nothing do not count.
  await until(() => queued.filter(entry => entry.name === 'animate').length >= 2)
  assert.equal(inputs.snapshot().actions.attack.remainingCount, 2)
  add(71n, 'minecraft:zombie', { x: 0, y: 62.38, z: 2 })
  await until(() => inputs.snapshot().ended.attack?.reason === 'count reached')
  assert.deepEqual(inputs.snapshot().ended.attack, { job: attack, reason: 'count reached' })
  assert.deepEqual(entityClicks(queued), ['71', '71'])
})

test('a targeted repeat that finds nothing reports itself as waiting until it hits', async t => {
  const queued = []
  const { session, inputs, add } = await entitySession(t, queued)
  inputs.setAction('attack', 'continuous', undefined, undefined, undefined, { runtimeId: '72' })
  session.applyInputs(inputs)
  await until(() => inputs.snapshot().actions.attack?.waiting)
  assert.equal(inputs.snapshot().actions.attack.waiting, true)
  add(72n, 'minecraft:zombie', { x: 0, y: 64, z: 2 })
  await until(() => !inputs.snapshot().actions.attack?.waiting)
  assert.equal(inputs.snapshot().actions.attack.waiting, undefined)
  assert.equal(entityClicks(queued)[0], '72')
})

function manualTickTimers () {
  const timer = { callback: undefined, cleared: false }
  return {
    timer,
    tickTimers: {
      setInterval: callback => { timer.callback = callback; return 1 },
      clearInterval: () => { timer.cleared = true }
    },
    tick: () => timer.callback()
  }
}

async function navigationSession (t) {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'endbot-navigation-session-'))
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }))
  const client = fakeLiveClient()
  const authInputs = []
  client.queue = (name, packet) => { if (name === 'player_auth_input') authInputs.push(packet) }
  const ticks = manualTickTimers()
  const { session, connecting } = connectedSession(directory, client, { tickTimers: ticks.tickTimers })
  await turn()
  client.emit('start_game', {
    entity_id: -5n,
    player_position: { x: 0.5, y: 65.62, z: 0.5 },
    rotation: { x: 0, z: 0 }
  })
  const inputs = new InputState()
  session.applyInputs(inputs)
  client.emit('spawn')
  await connecting
  t.after(() => session.disconnect('test complete'))
  return { session, client, inputs, authInputs, tick: ticks.tick }
}

function startNavigation (inputs, waypoints = [[0, 64, 0], [3, 64, 0]]) {
  inputs.navigate({ mode: 'prepare', timeoutTicks: 300 })
  const job = inputs.snapshot().navigation.job
  inputs.navigate({ mode: 'route', job, waypoints })
  return job
}

test('navigation drives the ordinary movement vector and a one-tick step-up jump', async t => {
  const { client, inputs, authInputs, tick } = await navigationSession(t)
  const job = startNavigation(inputs)
  tick()
  let packet = authInputs.at(-1)
  assert.deepEqual(packet.move_vector, { x: 0, z: 1 })
  assert.deepEqual(packet.raw_move_vector, { x: 0, z: 1 })
  assert.equal(packet.yaw, 270)
  assert.ok(packet.input_data.includes('up'))
  assert.ok(packet.delta.x > 0)
  assert.ok(Math.abs(packet.delta.z) < 1e-12)

  inputs.navigate({ mode: 'route', job, waypoints: [[0, 64, 0], [1, 65, 0]] })
  client.emit('correct_player_move_prediction', {
    prediction_type: 'player',
    position: { x: 0.8, y: 65.62, z: 0.5 },
    delta: { x: 0, y: 0, z: 0 },
    on_ground: true,
    tick: 10n
  })
  tick()
  packet = authInputs.at(-1)
  assert.ok(packet.input_data.includes('jump_down'))
  assert.ok(packet.input_data.includes('start_jumping'))
  assert.ok(packet.input_data.includes('jumping'))
  tick()
  packet = authInputs.at(-1)
  assert.equal(packet.input_data.includes('jump_down'), false)
  assert.equal(packet.input_data.includes('start_jumping'), false)
  assert.deepEqual(inputs.snapshot().actions, {})
})

test('a movement correction replaces the position navigation steers from', async t => {
  const { client, inputs, authInputs, tick } = await navigationSession(t)
  startNavigation(inputs, [[0, 64, 0], [4, 64, 0]])
  tick()
  assert.equal(authInputs.at(-1).yaw, 270)

  client.emit('correct_player_move_prediction', {
    prediction_type: 'player',
    position: { x: 5, y: 65.62, z: 0.5 },
    delta: { x: 0, y: 0, z: 0 },
    on_ground: true,
    tick: 10n
  })
  tick()
  const packet = authInputs.at(-1)
  assert.equal(packet.yaw, 90)
  assert.deepEqual(packet.move_vector, { x: 0, z: 1 })
  assert.ok(packet.delta.x < 0)
})

test('authoritative teleport, dimension change and death end navigation with runtime causes', async t => {
  const { client, inputs } = await navigationSession(t)

  let job = startNavigation(inputs)
  client.emit('move_player', {
    runtime_id: client.entityId,
    position: { x: 10.5, y: 65.62, z: 0.5 },
    pitch: 0,
    yaw: 0,
    mode: 'teleport',
    on_ground: true,
    tick: 20n
  })
  assert.deepEqual(inputs.snapshot().ended.goto, { job, reason: 'replaced' })

  job = startNavigation(inputs)
  client.emit('change_dimension', {
    dimension: 1,
    position: { x: 0.5, y: 65.62, z: 0.5 },
    loading_screen_id: 1
  })
  assert.deepEqual(inputs.snapshot().ended.goto, { job, reason: 'dimension changed' })

  job = startNavigation(inputs)
  client.emit('set_health', { health: 0 })
  assert.deepEqual(inputs.snapshot().ended.goto, { job, reason: 'died' })
})

test('a container window opening mid-walk ends navigation', async t => {
  const { session, client, inputs } = await navigationSession(t)
  const job = startNavigation(inputs)
  assert.equal(inputs.snapshot().navigation.phase, 'walking')

  client.emit('container_open', { window_id: 4, window_type: 'container' })
  assert.equal(session.hasOpenWindow(), true)
  assert.equal(inputs.snapshot().navigation, undefined)
  assert.deepEqual(inputs.snapshot().ended.goto, { job, reason: 'container opened' })

  client.emit('container_close', { window_id: 4 })
  assert.equal(session.hasOpenWindow(), false)
})
