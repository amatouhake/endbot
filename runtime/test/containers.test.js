// Copyright 2026 amatouhake and Endbot contributors
// SPDX-License-Identifier: Apache-2.0

import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import test from 'node:test'

import { checkMove, containerSlots, ContainerVisit, itemFacts } from '../src/containers.js'
import { EMPTY_ITEM } from '../src/packets.js'

const require = createRequire(import.meta.url)
const { createSerializer, createDeserializer } = require('bedrock-protocol/src/transforms/serializer')
const serializer = createSerializer('1.26.70')
const deserializer = createDeserializer('1.26.70')
const NAMES = new Map([[1, 'minecraft:stone'], [2, 'minecraft:iron_pickaxe'], [3, 'minecraft:ender_pearl']])
const facts = itemFacts('1.26.70')

// A stand-in for BDS: its own slots and stack IDs, which a request must name.
function world ({ chest = {}, player = {}, size = 27, slots = 'container', opens = true, refuse = () => false } = {}) {
  let stack = 100
  const item = ([id, count, extra]) => ({ ...EMPTY_ITEM, network_id: id, count, has_stack_id: true, stack_id: ++stack,
    extra: extra ?? { has_nbt: 0, can_place_on: [], can_destroy: [] } })
  const fill = (length, given) => Array.from({ length }, (_, slot) => (given[slot] ? item(given[slot]) : EMPTY_ITEM))
  const server = { chest: fill(size, chest), player: fill(36, player), sent: [], mirrored: [], clicks: 0, near: true, answer: true }
  let id = -1
  const later = (name, packet) => queueMicrotask(() => visit.handle(name, packet))
  const open = () => {
    server.clicks += 1
    if (!opens) return
    later('container_open', { window_id: 2, window_type: 'container' })
    later('inventory_content', { window_id: 2, input: structuredClone(server.chest) })
    later('inventory_content', { window_id: 'inventory', input: structuredClone(server.player) })
  }
  const send = (name, params) => {
    const packet = deserializer.parsePacketBuffer(serializer.createPacketBuffer({ name, params })).data.params
    server.sent.push([name, packet])
    if (name === 'container_close') return later('container_close', { window_id: packet.window_id, window_type: 'none' })
    const request = packet.requests[0]
    server.onRequest?.(request)
    if (!server.answer) return
    const [action] = request.actions
    const list = where => (where.slot_type.container_id === slots ? server.chest : server.player)
    const from = list(action.source)[action.source.slot]; const to = list(action.destination)[action.destination.slot]
    const bad = from.stack_id !== action.source.stack_id || (to.count ? to.stack_id : 0) !== action.destination.stack_id ||
      refuse(action)
    if (bad) return later('item_stack_response', { responses: [{ status: 49, request_id: request.request_id }] })
    const total = Number(to.count ?? 0) + action.count
    assert.ok(total <= facts(NAMES.get(from.network_id)).stackSize, 'a move overfilled a stack')
    list(action.destination)[action.destination.slot] = { ...from, count: total, stack_id: to.count ? to.stack_id : ++stack }
    const left = from.count - action.count
    list(action.source)[action.source.slot] = left ? { ...from, count: left } : EMPTY_ITEM
    later('item_stack_response', { responses: [{ status: 'ok', request_id: request.request_id,
      containers: [action.source, action.destination].map(where => {
        const now = list(where)[where.slot]
        return { slot_type: where.slot_type, slots: [{ slot: where.slot, count: now.count, item_stack_id: now.stack_id ?? 0 }] }
      }) }] })
  }
  const visit = new ContainerVisit({ slots, send, click: open, near: () => server.near, facts,
    itemName: value => NAMES.get(value), nextRequestId: () => (id -= 2),
    onInventory: (slot, value) => server.mirrored.push([slot, value.count]) })
  server.visit = visit
  server.counts = list => Object.fromEntries(list.flatMap((value, slot) => (value.count ? [[slot, value.count]] : [])))
  return server
}

test('looking lists the contents and closes the window', async () => {
  const server = world({ chest: { 0: [1, 5], 26: [2, 1, { has_nbt: 1, nbt: { version: 1, nbt: { type: 'compound', name: '',
    value: { Damage: { type: 'int', value: 40 } } } }, can_place_on: [], can_destroy: [] }] } })
  const result = await server.visit.run()
  assert.equal(result.size, 27)
  assert.deepEqual(result.slots, [{ slot: '1', name: 'minecraft:stone', count: 5 },
    { slot: '27', name: 'minecraft:iron_pickaxe', count: 1, durability: { remaining: 210, max: 250 } }])
  assert.deepEqual(server.sent.map(([name]) => name), ['container_close'])
})

test('take fills matching stacks, then empty slots, and stops at the count', async () => {
  const server = world({ chest: { 0: [1, 64], 3: [2, 1], 5: [1, 64] }, player: { 4: [1, 60], 0: [2, 1] } })
  const result = await server.visit.run({ direction: 'take', selector: 'minecraft:stone', count: 70 })
  assert.deepEqual([result.movedCount, result.available, result.reason], [70, 128, undefined])
  assert.deepEqual(server.counts(server.player), { 0: 1, 1: 64, 2: 2, 4: 64 })
  assert.deepEqual(server.mirrored.at(-1), [2, 2])
  assert.ok(server.sent.slice(0, -1).every(([, { requests }]) => requests[0].request_id % 2 !== 0))
})

test('put all moves every main slot and names the player slots the way BDS does', async () => {
  const server = world({ player: { 8: [1, 5], 9: [1, 6], 35: [3, 16] }, slots: 'barrel' })
  const result = await server.visit.run({ direction: 'put', selector: 'all' })
  assert.deepEqual(result.moved, [{ item: 'minecraft:stone', count: 11 }, { item: 'minecraft:ender_pearl', count: 16 }])
  assert.deepEqual(server.counts(server.player), {})
  assert.deepEqual(server.sent.slice(0, -1).map(([, { requests: [{ actions: [action] }] }]) =>
    [action.source.slot_type.container_id, action.source.slot]), [['hotbar', 8], ['inventory', 9], ['inventory', 35]])
})

test('contents BDS sends again while items move replace the first ones', async () => {
  const server = world({ chest: { 0: [1, 8] } })
  server.onRequest = () => queueMicrotask(() =>
    server.visit.handle('inventory_content', { window_id: 2, input: structuredClone(server.before) }))
  server.before = structuredClone(server.chest)
  const result = await server.visit.run({ direction: 'take', selector: 'all' })
  assert.deepEqual([result.movedCount, result.reason], [8, undefined])
  assert.equal(server.sent.length, 2)
})

test('a full destination moves what fits and says so', async () => {
  const chest = Object.fromEntries(Array.from({ length: 27 }, (_, slot) => [slot, [1, slot === 7 ? 60 : 64]]))
  const server = world({ chest, player: { 0: [1, 10] } })
  const result = await server.visit.run({ direction: 'put', selector: '1' })
  assert.deepEqual([result.movedCount, result.available, result.reason], [4, 10, 'full'])
  assert.deepEqual(server.counts(server.player), { 0: 6 })
})

test('items with their own data are never merged', async () => {
  const named = { has_nbt: 1, nbt: { version: 1, nbt: { type: 'compound', name: '', value: {} } }, can_place_on: [], can_destroy: [] }
  const server = world({ chest: { 0: [1, 5, named] }, player: { 0: [1, 5, named] } })
  await server.visit.run({ direction: 'take', selector: 'all' })
  assert.deepEqual(server.counts(server.player), { 0: 5, 1: 5 })
})

test('a refused stack is given up after a few slots and the rest still moves', async () => {
  const server = world({ player: { 0: [3, 1], 1: [1, 5] }, refuse: action => action.source.slot === 0 })
  const result = await server.visit.run({ direction: 'put', selector: 'all' })
  assert.deepEqual([result.movedCount, result.reason], [5, 'refused'])
  assert.equal(server.sent.length, 5)
})

test('a stack that stayed is no reason once others made up the count', async () => {
  const server = world({ player: { 0: [1, 5], 1: [1, 5] }, refuse: action => action.source.slot === 0 })
  const result = await server.visit.run({ direction: 'put', selector: 'minecraft:stone', count: 5 })
  assert.deepEqual([result.movedCount, result.reason], [5, undefined])
})

test('a chest that does not open is reported and nothing is sent', async t => {
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const server = world({ opens: false })
  const visiting = assert.rejects(server.visit.run(), { code: 'blocked' })
  t.mock.timers.tick(2000)
  await visiting
  assert.deepEqual(server.sent, [])
})

test('a visit that ends early closes the window and reports what moved', async t => {
  for (const prepare of [server => { server.near = false }, server => server.visit.cancel('The Bot died'),
    server => { server.answer = false }]) {
    const server = world({ chest: { 0: [1, 5], 1: [3, 2] } })
    server.onRequest = request => {
      if (request.request_id !== -5) { queueMicrotask(() => queueMicrotask(() => prepare(server))); return }
      server.answer = false
    }
    const started = Date.now()
    const result = await server.visit.run({ direction: 'take', selector: 'all' })
    assert.deepEqual([result.movedCount, result.reason], [5, 'interrupted'])
    assert.ok(Date.now() - started < 3000)
    assert.equal(server.sent.at(-1)[0], 'container_close')
  }
})

test('a visit that ends before anything moved is an error', async () => {
  const server = world({ chest: { 0: [1, 5] } })
  server.near = false
  await assert.rejects(server.visit.run({ direction: 'take', selector: 'all' }), { code: 'out_of_reach' })
  assert.equal(server.sent.at(-1)[0], 'container_close')
})

test('a window BDS closes, such as a broken chest, ends the visit without another close', async () => {
  const server = world({ chest: { 0: [1, 5] } })
  server.answer = false
  server.onRequest = () => queueMicrotask(() => server.visit.handle('container_close', { window_id: 2 }))
  await assert.rejects(server.visit.run({ direction: 'take', selector: 'all' }), { code: 'canceled', message: /closed/ })
  assert.equal(server.sent.length, 1)
})

test('a window left open by a right-click is closed before the container is clicked', async () => {
  const server = world({ chest: { 0: [1, 5] } })
  server.visit.window = { window_id: 1, window_type: 'container' }
  const { slots } = await server.visit.run()
  assert.equal(slots.length, 1)
  assert.deepEqual(server.sent.map(([, packet]) => packet.window_id), ['first', 2])
})

test('container names and moves are checked before anything is clicked', () => {
  assert.deepEqual(['minecraft:chest', 'ender_chest', 'barrel', 'undyed_shulker_box', 'red_shulker_box', 'stone', 'furnace', 'crafter']
    .map(containerSlots), ['container', 'container', 'barrel', 'shulker', 'shulker', undefined, undefined, undefined])
  for (const move of [null, {}, { direction: 'take' }, { direction: 'take', selector: '0' }, { direction: 'put', selector: 'stone' },
    { direction: 'take', selector: 'all', count: 1 }, { direction: 'take', selector: '1', count: 0 }]) {
    assert.throws(() => checkMove(move))
  }
  checkMove({ direction: 'take', selector: '54', count: 5 })
})
