// Copyright 2026 amatouhake and Endbot contributors
// SPDX-License-Identifier: Apache-2.0

import assert from 'node:assert/strict'
import net from 'node:net'
import test from 'node:test'

import { ControlServer } from '../src/control-server.js'

function request (port, body) {
  return new Promise((resolve, reject) => {
    const socket = net.createConnection({ host: '127.0.0.1', port })
    let response = ''
    socket.on('connect', () => socket.write(`${JSON.stringify(body)}\n`))
    socket.on('data', chunk => { response += chunk })
    socket.on('end', () => resolve(JSON.parse(response)))
    socket.on('error', reject)
  })
}

test('loopback control protocol authenticates and dispatches without exposing tokens', async () => {
  const calls = []
  const lifecycle = { spawn: name => { calls.push(name); return { name } } }
  const token = 'a'.repeat(43)
  const server = new ControlServer({ host: '127.0.0.1', port: 0, token, lifecycle })
  await server.listen()
  test.after(() => server.close())
  const unauthorized = await request(server.port, { version: 1, id: '1', token: 'wrong', method: 'spawn', params: { name: 'Alice' } })
  assert.equal(unauthorized.error.code, 'unauthorized')
  assert.deepEqual(calls, [])
  const accepted = await request(server.port, { version: 1, id: '2', token, method: 'spawn', params: { name: 'Alice' } })
  assert.deepEqual(accepted.result, { name: 'Alice' })
  assert.deepEqual(calls, ['Alice'])
})

test('a client that resets its connection ends that connection, not the process', async () => {
  // #306 Q-B3k: the reset was an error event with no listener, thrown as an uncaught exception.
  let release
  const lifecycle = { status: () => new Promise(resolve => { release = resolve }), spawn: name => ({ name }) }
  const token = 'a'.repeat(43)
  const server = new ControlServer({ host: '127.0.0.1', port: 0, token, lifecycle })
  await server.listen()
  test.after(() => server.close())
  const reset = async (text, sent) => {
    const socket = net.createConnection({ host: '127.0.0.1', port: server.port })
    socket.on('error', () => {})
    await new Promise(resolve => socket.on('connect', resolve))
    socket.write(text)
    await sent()
    const connections = server.sockets.size
    socket.resetAndDestroy()
    const deadline = Date.now() + 5000
    while (server.sockets.size >= connections && Date.now() < deadline) await new Promise(resolve => setTimeout(resolve, 5))
    assert.ok(server.sockets.size < connections, 'the server did not see the connection end')
  }
  const until = async condition => {
    const deadline = Date.now() + 5000
    while (!condition() && Date.now() < deadline) await new Promise(resolve => setTimeout(resolve, 5))
    assert.ok(condition())
  }
  // While its request is being answered: the answer then has nowhere to go.
  const line = JSON.stringify({ version: 1, id: '1', token, method: 'status', params: { name: 'Alice' } })
  await reset(`${line}\n`, () => until(() => release !== undefined))
  release({ name: 'Alice' })
  // Before a whole request has arrived, with no token sent.
  await reset(line.slice(0, 20), () => until(() => server.sockets.size === 1))

  const next = await request(server.port, { version: 1, id: '2', token, method: 'spawn', params: { name: 'Alice' } })
  assert.deepEqual(next.result, { name: 'Alice' })
})

test('control server refuses non-loopback binds', () => {
  assert.throws(() => new ControlServer({ host: '0.0.0.0', token: 'a'.repeat(43), lifecycle: {} }), /loopback/)
})

test('drop control forwards selectors and batch replies project bounded request details', async t => {
  const calls = []
  const token = 'd'.repeat(43)
  const server = new ControlServer({ token, port: 0, lifecycle: {
    identityOf: name => name,
    drop: (name, options) => {
      calls.push(options)
      const drops = options.selector === 'all' ? Array(41).fill({ slot: 'head', item: 'minecraft:stone', count: 5 })
        : [{ slot: '12', item: 'minecraft:stone', count: 5 }]
      return { name, connectionState: 'online', droppedSlots: drops.length, droppedCount: drops.length * 5,
        drops, inventory: 'x'.repeat(65000) }
    }
  } })
  await server.listen(); t.after(() => server.close())
  const send = (method, params) => request(server.port, { version: 1, id: 'drop', token, method, params })
  const direct = await send('drop', { name: 'Alice', selector: 'minecraft:stone', count: 7 })
  assert.equal(direct.ok, true)
  assert.deepEqual(calls[0], { selector: 'minecraft:stone', count: 7, stack: undefined })
  const response = await send('groupInputBatch', { requests: ['12', 'all', 'minecraft:stone'].map(selector => ({
    method: 'drop', params: { name: 'Alice', expectedIdentityId: 'Alice', selector }
  })) })
  assert.equal(response.ok, true)
  const results = response.result.results.map(row => row.result)
  assert.deepEqual(results[0].drops, [{ slot: '12', item: 'minecraft:stone', count: 5 }])
  assert.equal(results[1].drops, undefined)
  assert.equal(results[1].droppedSlots, 41)
  assert.equal(results[2].droppedCount, 5)
  assert.ok(JSON.stringify(response).length < 1000)
  assert.equal(results.some(result => 'inventory' in result), false)
})

test('UUID-pinned group requests cannot mutate a replacement profile or create a missing one', async t => {
  const calls = []
  const lifecycle = {
    identityOf: name => {
      if (name === 'Missing') throw Object.assign(new Error('Bot does not exist'), { code: 'not_found' })
      return 'current-uuid'
    },
    spawn: name => { calls.push(['spawn', name]); return { name } },
    stop: name => { calls.push(['stop', name]); return { name } }
  }
  const token = 'g'.repeat(43)
  const server = new ControlServer({ token, port: 0, lifecycle })
  await server.listen()
  t.after(() => server.close())
  const capabilities = await request(server.port, { version: 1, id: 'caps', token, method: 'capabilities' })
  assert.equal(capabilities.result.identityPinnedRequests, true)
  assert.equal(capabilities.result.controllerLease, true)
  for (const method of ['stop', 'spawn']) {
    const response = await request(server.port, { version: 1, id: method, token, method,
      params: { name: 'Alice', expectedIdentityId: 'old-uuid' } })
    assert.equal(response.error.code, 'identity_changed')
  }
  const missing = await request(server.port, { version: 1, id: 'missing', token, method: 'spawn',
    params: { name: 'Missing', expectedIdentityId: 'old-uuid' } })
  assert.equal(missing.error.code, 'not_found')
  assert.deepEqual(calls, [])
  const accepted = await request(server.port, { version: 1, id: 'valid', token, method: 'stop',
    params: { name: 'Alice', expectedIdentityId: 'current-uuid' } })
  assert.equal(accepted.ok, true)
  assert.deepEqual(calls, [['stop', 'Alice']])
})

test('heartbeat renews the controller lease through authenticated control', async t => {
  const calls = []
  const token = 'h'.repeat(43)
  const server = new ControlServer({ token, port: 0, lifecycle: {
    heartbeat: () => { calls.push('heartbeat'); return { leaseTicks: 200 } }
  } })
  await server.listen()
  t.after(() => server.close())
  const denied = await request(server.port, { version: 1, id: 'denied', token: 'wrong', method: 'heartbeat' })
  assert.equal(denied.ok, false)
  const response = await request(server.port, { version: 1, id: 'heartbeat', token, method: 'heartbeat' })
  assert.equal(response.ok, true)
  assert.deepEqual(response.result, { leaseTicks: 200 })
  assert.deepEqual(calls, ['heartbeat'])
})

test('mining requests require the control token for both start and stop', async t => {
  const calls = []
  const token = 'a'.repeat(43)
  const server = new ControlServer({ token, port: 0, lifecycle: {
    mine: (name, params) => { calls.push(params); return { name, mining: { state: params.mode === 'stop' ? 'canceled' : 'active' } } }
  } })
  await server.listen()
  t.after(() => server.close())
  const params = { name: 'Alice', blockPosition: [0, 64, 2], blockRuntimeId: 42, face: 2 }
  const denied = await request(server.port, { version: 1, id: 'no', token: 'wrong', method: 'mine', params })
  assert.equal(denied.ok, false)
  assert.deepEqual(calls, [])
  for (const command of [params, { name: 'Alice', mode: 'stop' }]) {
    const response = await request(server.port, { version: 1, id: 'mine', token, method: 'mine', params: command })
    assert.equal(response.ok, true)
  }
  assert.equal(calls.length, 2)
})

test('group inputs apply in one dispatch turn, preserving partial failures and UUID checks', async t => {
  const calls = []
  let interleaved = false
  const token = 'b'.repeat(43)
  const server = new ControlServer({ token, port: 0, lifecycle: {
    identityOf: name => name,
    action: name => {
      assert.equal(interleaved, false, 'members must not wait on separate IPC or event-loop turns')
      calls.push(name)
      queueMicrotask(() => { interleaved = true })
      if (name === 'Offline') throw Object.assign(new Error('Bot is not online'), { code: 'not_online' })
      return { name, connectionState: 'online', unnecessaryLargeStatus: 'x'.repeat(65_000),
        ...(name === 'Bob' ? { inputs: { actions: { jump: { job: 7, mode: 'once' } }, ended: { move: {} } } } : {}) }
    }
  } })
  await server.listen()
  t.after(() => server.close())
  const entries = ['Alice', 'Offline', 'Replaced', 'Bob'].map(name => ({ method: 'action', params: {
    name, expectedIdentityId: name === 'Replaced' ? 'old-uuid' : name, action: 'jump', mode: 'once'
  } }))
  const envelope = { version: 1, id: 'batch', token, method: 'groupInputBatch', params: { requests: entries } }
  const denied = await request(server.port, { ...envelope, token: 'wrong' })
  assert.equal(denied.error.code, 'unauthorized')
  assert.deepEqual(calls, [])
  for (const invalid of [[], [...entries, { method: 'spawn', params: { name: 'New', expectedIdentityId: 'new' } }],
    [{ method: 'action', params: { name: 'Alice' } }]]) {
    assert.equal((await request(server.port, { ...envelope, params: { requests: invalid } })).ok, false)
    assert.deepEqual(calls, [])
  }
  const response = await request(server.port, envelope)
  assert.equal(response.ok, true)
  assert.deepEqual(calls, ['Alice', 'Offline', 'Bob'])
  assert.deepEqual(response.result.results.map(row => row.ok), [true, false, false, true])
  assert.equal(response.result.results[1].error.code, 'not_online')
  assert.equal(response.result.results[2].error.code, 'identity_changed')
  assert.deepEqual(response.result.results[0].result, { name: 'Alice', connectionState: 'online' })
  // A started job's id is the only input state a batch reply carries.
  assert.deepEqual(response.result.results[3].result,
    { name: 'Bob', connectionState: 'online', inputs: { actions: { jump: { job: 7 } } } })
})

test('swap and hold use authenticated control and project bounded batch replies', async t => {
  const calls = []
  const token = 'a'.repeat(43)
  const server = new ControlServer({ token, port: 0, lifecycle: {
    identityOf: name => name,
    swap: (name, a, b) => { calls.push({ name, a, b }); return { name, connectionState: 'online', slotA: a, slotB: b, inventory: 'omit' } },
    hold: (name, item) => { calls.push({ name, item }); return { name, connectionState: 'online', found: true, sourceSlot: 14, selectedHotbarSlot: 1, inventory: 'omit' } }
  } })
  await server.listen()
  t.after(() => server.close())
  const entries = [{ method: 'swap', params: { name: 'Alice', expectedIdentityId: 'Alice', a: 10, b: 2 } },
    { method: 'hold', params: { name: 'Alice', expectedIdentityId: 'Alice', item: 'stone' } }]
  for (const entry of entries) {
    assert.equal((await request(server.port, { version: 1, id: 'denied', token: 'wrong', ...entry })).ok, false)
  }
  assert.deepEqual(calls, [])
  for (const entry of entries) assert.equal((await request(server.port, { version: 1, id: 'single', token, ...entry })).ok, true)
  const response = await request(server.port, { version: 1, id: 'batch', token, method: 'groupInputBatch', params: { requests: entries } })
  assert.deepEqual(response.result.results.map(row => row.result), [
    { name: 'Alice', connectionState: 'online' },
    { name: 'Alice', connectionState: 'online', found: true, sourceSlot: 14, selectedHotbarSlot: 1 }
  ])
  assert.deepEqual(calls.slice(-2), [{ name: 'Alice', a: 10, b: 2 }, { name: 'Alice', item: 'stone' }])
})

test('recipe queries use authenticated control and pass the item through', async t => {
  const calls = []
  const token = 'r'.repeat(43)
  const server = new ControlServer({ host: '127.0.0.1', port: 0, token,
    lifecycle: {
      recipe: (name, item) => {
        calls.push([name, item])
        return { name, recipe: { item, crafting: [], smelting: [] } }
      }
    } })
  await server.listen()
  t.after(() => server.close())
  const body = { version: 1, id: 'recipe', token, method: 'recipe',
    params: { name: 'Alice', item: 'minecraft:stick' } }
  assert.equal((await request(server.port, { ...body, token: 'wrong' })).ok, false)
  const response = await request(server.port, body)
  assert.equal(response.ok, true)
  assert.equal(response.result.recipe.item, 'minecraft:stick')
  assert.deepEqual(calls, [['Alice', 'minecraft:stick']])
})

test('radius query, override and reset use the authenticated control surface', async t => {
  const calls = []
  const token = 'a'.repeat(43)
  const server = new ControlServer({ host: '127.0.0.1', port: 0, token,
    lifecycle: { radius: (name, value) => { calls.push({ name, value }); return { name } } } })
  await server.listen()
  t.after(() => server.close())
  const denied = await request(server.port, { version: 1, id: 'denied', token: 'wrong', method: 'radius', params: { name: 'Alice', value: 12 } })
  assert.equal(denied.ok, false)
  assert.deepEqual(calls, [])
  for (const value of [undefined, 12, 'default']) {
    const response = await request(server.port, { version: 1, id: 'radius', token, method: 'radius', params: { name: 'Alice', value } })
    assert.equal(response.ok, true)
  }
  assert.deepEqual(calls, [{ name: 'Alice', value: undefined }, { name: 'Alice', value: 12 }, { name: 'Alice', value: 'default' }])
})

test('default control deadline permits a normal replacement operation', async () => {
  const token = 'a'.repeat(43)
  const lifecycle = {
    reconnectBot: async name => {
      await new Promise(resolve => setTimeout(resolve, 1100))
      return { name, connectionState: 'reconnecting' }
    }
  }
  const server = new ControlServer({ host: '127.0.0.1', port: 0, token, lifecycle })
  await server.listen()
  test.after(() => server.close())
  const response = await request(server.port, {
    version: 1,
    id: 'replacement',
    token,
    method: 'reconnect',
    params: { name: 'Alice' }
  })
  assert.equal(response.ok, true)
  assert.equal(response.result.connectionState, 'reconnecting')
})

test('shutdown answers { stopping: true } then runs the shutdown hook', async () => {
  const token = 'a'.repeat(43)
  const calls = []
  let notifyHooked
  const hooked = new Promise(resolve => { notifyHooked = resolve })
  const lifecycle = { close: async () => { calls.push('close') } }
  const server = new ControlServer({
    host: '127.0.0.1',
    port: 0,
    token,
    lifecycle,
    onShutdown: () => {
      calls.push('shutdown')
      return lifecycle.close().then(notifyHooked)
    }
  })
  await server.listen()
  test.after(() => server.close())
  const response = await request(server.port, { version: 1, id: 'stop-1', token, method: 'shutdown' })
  assert.equal(response.ok, true)
  assert.deepEqual(response.result, { stopping: true })
  await hooked
  assert.deepEqual(calls, ['shutdown', 'close'])
  const second = new ControlServer({ host: '127.0.0.1', port: 0, token, lifecycle })
  await second.listen()
  test.after(() => second.close())
  const withoutHook = await request(second.port, { version: 1, id: 'stop-2', token, method: 'shutdown' })
  assert.equal(withoutHook.ok, true)
  assert.deepEqual(withoutHook.result, { stopping: true })
})

test('unauthorized shutdown never runs the shutdown hook', async () => {
  const token = 'a'.repeat(43)
  let hookCalls = 0
  const server = new ControlServer({
    host: '127.0.0.1',
    port: 0,
    token,
    lifecycle: {},
    onShutdown: () => { hookCalls++ }
  })
  await server.listen()
  test.after(() => server.close())
  const response = await request(server.port, { version: 1, id: 'stop-3', token: 'wrong', method: 'shutdown' })
  assert.equal(response.error.code, 'unauthorized')
  await new Promise(resolve => setTimeout(resolve, 50))
  assert.equal(hookCalls, 0)
})

test('light profiles and large group batches fit the control protocol', async t => {
  const profiles = Array.from({ length: 600 }, (_, i) => ({
    identityId: `00000000-0000-4000-8000-${String(i).padStart(12, '0')}`, name: `Bot${i}`,
    desiredState: 'online', connectionState: 'online'
  }))
  const lifecycle = {
    profiles: () => profiles,
    identityOf: name => profiles.find(profile => profile.name === name).identityId,
    stop: name => ({ name, identityId: profiles.find(profile => profile.name === name).identityId, connectionState: 'online' })
  }
  const token = 'p'.repeat(43)
  const server = new ControlServer({ token, port: 0, lifecycle })
  await server.listen()
  t.after(() => server.close())
  const capabilities = await request(server.port, { version: 1, id: 'caps', token, method: 'capabilities' })
  assert.equal(capabilities.result.profiles, true)
  const listed = await request(server.port, { version: 1, id: 'profiles', token, method: 'profiles' })
  assert.equal(listed.result.length, 600)
  // About 100 KiB of requests: beyond the old 64 KiB request bound.
  const requests = profiles.map(({ name, identityId }) => ({ method: 'stop', params: { name, expectedIdentityId: identityId } }))
  const batch = await request(server.port, { version: 1, id: 'batch', token, method: 'groupInputBatch', params: { requests } })
  assert.equal(batch.result.results.length, 600)
  assert.equal(batch.result.results[5].result.identityId, profiles[5].identityId)
})

test('sight lists travel with an entity action, a one-shot and the sight request', async () => {
  const token = 'a'.repeat(43)
  const calls = []
  const lifecycle = {
    sight: (name, report) => { calls.push(['sight', name, report]); return { name, current: true } },
    action: (...args) => { calls.push(['action', ...args]); return { name: args[0] } },
    attackEntity: (...args) => { calls.push(['attackEntity', ...args]); return { name: args[0] } },
    interactEntity: (...args) => { calls.push(['interactEntity', ...args]); return { name: args[0] } }
  }
  const server = new ControlServer({ host: '127.0.0.1', port: 0, token, lifecycle })
  await server.listen()
  test.after(() => server.close())
  const call = (method, params) => request(server.port, { version: 1, id: method, token, method, params })
  assert.equal((await call('sight', { name: 'Alice', action: 'attack', job: 7, visible: ['20'] })).result.current, true)
  await call('action', { name: 'Alice', action: 'attack', mode: 'continuous', target: { type: 'cow' }, visible: ['20'] })
  await call('attackEntity', { name: 'Alice', type: 'cow', visible: [] })
  await call('interactEntity', { name: 'Alice', runtimeId: '20' })
  assert.deepEqual(calls, [
    ['sight', 'Alice', { action: 'attack', job: 7, visible: ['20'] }],
    ['action', 'Alice', 'attack', 'continuous', undefined, undefined, undefined, { type: 'cow' }, undefined, ['20']],
    ['attackEntity', 'Alice', { runtimeId: undefined, type: 'cow' }, []],
    ['interactEntity', 'Alice', { runtimeId: '20', type: undefined }, undefined]
  ])
})

test('supply passes a job and its one click to the lifecycle', async () => {
  const token = 'a'.repeat(43)
  const calls = []
  const lifecycle = { supply: (name, click) => { calls.push([name, click]); return { name, current: true } } }
  const server = new ControlServer({ host: '127.0.0.1', port: 0, token, lifecycle })
  await server.listen()
  test.after(() => server.close())
  const block = { blockPosition: [1, 64, 2], blockRuntimeId: 42, face: 1 }
  const response = await request(server.port, {
    version: 1, id: 'supply', token, method: 'supply', params: { name: 'Alice', job: 7, block, unrelated: true }
  })
  assert.equal(response.result.current, true)
  assert.deepEqual(calls, [['Alice', { job: 7, block, entity: undefined }]])
})

test('a movement stop passes its conditional job to the lifecycle', async t => {
  const calls = []
  const token = 'm'.repeat(43)
  const lifecycle = {
    move: (name, direction, durationTicks, job) => {
      calls.push([name, direction, durationTicks, job])
      return { name, connectionState: 'online' }
    }
  }
  const server = new ControlServer({ token, port: 0, lifecycle })
  await server.listen()
  t.after(() => server.close())

  const response = await request(server.port, {
    version: 1, id: 'move', token, method: 'move', params: { name: 'Alice', direction: 'stop', job: 7 }
  })
  assert.equal(response.ok, true)
  assert.deepEqual(calls, [['Alice', 'stop', undefined, 7]])
})

test('navigation capability and control dispatch reach the lifecycle without joining group input batches', async t => {
  const calls = []
  const token = 'n'.repeat(43)
  const lifecycle = {
    identityOf: name => name,
    navigate: (name, params) => { calls.push([name, params]); return { name, current: true } },
    stop: name => ({ name, connectionState: 'online' })
  }
  const server = new ControlServer({ token, port: 0, lifecycle })
  await server.listen()
  t.after(() => server.close())

  const capabilities = await request(server.port, { version: 1, id: 'caps', token, method: 'capabilities' })
  assert.equal(capabilities.result.navigation, true)
  const params = { name: 'Alice', expectedIdentityId: 'Alice', mode: 'prepare', timeoutTicks: 3600 }
  const staleIdentity = await request(server.port, { version: 1, id: 'stale-nav', token, method: 'navigate', params: {
    ...params, expectedIdentityId: 'replacement'
  } })
  assert.equal(staleIdentity.ok, false)
  assert.equal(staleIdentity.error.code, 'identity_changed')
  assert.equal(calls.length, 0)
  const response = await request(server.port, { version: 1, id: 'nav', token, method: 'navigate', params })
  assert.equal(response.ok, true)
  assert.equal(response.result.current, true)
  assert.deepEqual(calls, [['Alice', params]])

  const batch = await request(server.port, { version: 1, id: 'batch', token, method: 'groupInputBatch', params: {
    requests: [{ method: 'navigate', params }]
  } })
  assert.equal(batch.ok, false)
  assert.equal(calls.length, 1)
})
