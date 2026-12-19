// Copyright 2026 amatouhake and Endbot contributors
// SPDX-License-Identifier: Apache-2.0

import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import test from 'node:test'

import { checkMove, checkVisit, containerLayout, ContainerVisit, FUEL_ITEMS, isFuel, itemFacts, putRoute } from '../src/containers.js'
import { EMPTY_ITEM } from '../src/packets.js'

const require = createRequire(import.meta.url)
const { createSerializer, createDeserializer } = require('bedrock-protocol/src/transforms/serializer')
const serializer = createSerializer('1.26.70')
const deserializer = createDeserializer('1.26.70')
const NAMES = new Map([[1, 'minecraft:stone'], [2, 'minecraft:iron_pickaxe'], [3, 'minecraft:ender_pearl'],
  [4, 'minecraft:oak_log'], [5, 'minecraft:coal'], [6, 'minecraft:blaze_powder'], [7, 'minecraft:glass_bottle'],
  [8, 'minecraft:nether_wart'], [9, 'minecraft:potion'], [10, 'minecraft:iron_ore'], [11, 'minecraft:iron_ingot']])
const facts = itemFacts('1.26.70')
const SMELTING = new Map([
  ['furnace', [{ name: 'minecraft:oak_log', metadata: 32767, count: 1 },
    { name: 'minecraft:iron_ore', metadata: 0, count: 1 }]],
  ['blast_furnace', [{ name: 'minecraft:iron_ore', metadata: 0, count: 1 }]],
  ['smoker', []]
])

// A stand-in for BDS: its own slots and stack IDs, which a request must name.
function world ({ chest = {}, player = {}, size, slots = 'container', opens = true, refuse = () => false,
  smelting = SMELTING, windowType = undefined } = {}) {
  const layout = typeof slots === 'string' ? { kind: 'flat', container: slots } : slots
  const length = layout.size ?? size ?? 27
  let stack = 100
  const item = ([id, count, extra]) => ({ ...EMPTY_ITEM, network_id: id, count, has_stack_id: true, stack_id: ++stack,
    extra: extra ?? { has_nbt: 0, can_place_on: [], can_destroy: [] } })
  const fill = (count, given) => Array.from({ length: count }, (_, slot) => (given[slot] ? item(given[slot]) : EMPTY_ITEM))
  const server = { chest: fill(length, chest), player: fill(36, player), sent: [], mirrored: [], clicks: 0, near: true,
    answer: true, layout }
  let id = -1
  const later = (name, packet) => queueMicrotask(() => visit.handle(name, packet))
  const groups = new Map()
  for (const part of layout.parts ?? []) groups.set(part.container, [...(groups.get(part.container) ?? []), part])
  const open = () => {
    server.clicks += 1
    if (!opens) return
    later('container_open', { window_id: 2, window_type: windowType ?? layout.windowType ?? 'container' })
    const type = groups.size ? [...groups.keys()][0] : undefined
    later('inventory_content', { window_id: 2, input: structuredClone(server.chest),
      ...(type && { container: { container_id: type } }) })
    later('inventory_content', { window_id: 'inventory', input: structuredClone(server.player) })
  }
  const playerSlot = where => ['hotbar', 'inventory', 'hotbar_and_inventory'].includes(where.slot_type.container_id)
  const index = where => {
    if (playerSlot(where) || layout.kind === 'flat') return where.slot
    return layout.parts.find(part => part.container === where.slot_type.container_id && part.slot === where.slot)?.logical
  }
  const side = where => (playerSlot(where) ? server.player : server.chest)
  const send = (name, params) => {
    const packet = deserializer.parsePacketBuffer(serializer.createPacketBuffer({ name, params })).data.params
    server.sent.push([name, packet])
    if (name === 'container_close') return later('container_close', { window_id: packet.window_id, window_type: 'none' })
    const request = packet.requests[0]
    server.onRequest?.(request)
    if (!server.answer) return
    const [action] = request.actions
    const from = side(action.source)[index(action.source)]
    const to = side(action.destination)[index(action.destination)]
    const bad = from.stack_id !== action.source.stack_id || (to.count ? to.stack_id : 0) !== action.destination.stack_id ||
      refuse(action)
    if (bad) return later('item_stack_response', { responses: [{ status: 49, request_id: request.request_id }] })
    const total = Number(to.count ?? 0) + action.count
    assert.ok(total <= facts(NAMES.get(from.network_id)).stackSize, 'a move overfilled a stack')
    side(action.destination)[index(action.destination)] = { ...from, count: total, stack_id: to.count ? to.stack_id : ++stack }
    const left = from.count - action.count
    side(action.source)[index(action.source)] = left ? { ...from, count: left } : EMPTY_ITEM
    later('item_stack_response', { responses: [{ status: 'ok', request_id: request.request_id,
      containers: [action.source, action.destination].map(where => {
        const now = side(where)[index(where)]
        return { slot_type: where.slot_type, slots: [{ slot: where.slot, count: now.count, item_stack_id: now.stack_id ?? 0 }] }
      }) }] })
  }
  const visit = new ContainerVisit({ slots: layout, send, click: open, near: () => server.near, facts, smelting,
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

test('furnaces list input, fuel and output slots by name', async () => {
  const server = world({ chest: { 0: [4, 3], 1: [5, 2] }, slots: containerLayout('minecraft:furnace') })
  const result = await server.visit.run()
  assert.deepEqual(result.slots, [
    { slot: '1', label: 'input', name: 'minecraft:oak_log', count: 3 },
    { slot: '2', label: 'fuel', name: 'minecraft:coal', count: 2 },
    { slot: '3', label: 'output' }
  ])
  assert.equal(result.windowType, 'furnace')
  assert.equal(result.size, 3)
})

test('furnace slot updates use the whole-window slot index', () => {
  const server = world({ chest: { 1: [5, 2] }, slots: containerLayout('furnace') })
  server.visit.window = { window_id: 2, window_type: 'furnace' }
  server.visit.container = structuredClone(server.chest)
  const item = { ...server.chest[1], count: 1 }
  server.visit.handle('inventory_slot', { window_id: 2, slot: 1, item, container: { container_id: 'furnace_fuel' } })
  assert.equal(server.visit.container[1].count, 1)
  server.visit.handle('inventory_slot', { window_id: 2, slot: 1, item: server.chest[1] })
  assert.equal(server.visit.container[1].count, 2)
})

test('furnace put routes smeltable items, fuel and both to their slots', async () => {
  for (const [id, selector, logical, container] of [
    [4, 'minecraft:oak_log', 0, 'furnace_ingredient'],
    [5, 'minecraft:coal', 1, 'furnace_fuel']
  ]) {
    const server = world({ player: { 0: [id, 8] }, slots: containerLayout('furnace') })
    const result = await server.visit.run({ direction: 'put', selector, count: 5 })
    assert.equal(result.movedCount, 5)
    assert.equal(server.chest[logical].count, 5)
    const [, packet] = server.sent[0]
    const [action] = packet.requests[0].actions
    assert.deepEqual([action.destination.slot_type.container_id, action.destination.slot], [container, logical])
  }
  // Oak logs both smelt into charcoal and burn; the input wins unless fuel is forced.
  const forced = world({ player: { 0: [4, 8] }, slots: containerLayout('lit_furnace') })
  await forced.visit.run({ direction: 'put', selector: 'minecraft:oak_log', count: 5, fuel: true })
  assert.equal(forced.chest[1].count, 5)
  assert.equal(forced.chest[0].count, 0)
  const input = world({ player: { 0: [4, 8] }, slots: containerLayout('lit_furnace') })
  await input.visit.run({ direction: 'put', selector: 'minecraft:oak_log', count: 5, input: true })
  assert.equal(input.chest[0].count, 5)
  assert.equal(input.chest[1].count, 0)
})

test('putting an inventory slot routes the item it holds', async () => {
  const coal = world({ player: { 2: [5, 8] }, slots: containerLayout('furnace') })
  const result = await coal.visit.run({ direction: 'put', selector: '3', count: 4 })
  assert.equal(result.movedCount, 4)
  assert.equal(coal.chest[1].count, 4)
  assert.equal(coal.chest[0].count, 0)

  const log = world({ player: { 2: [4, 8] }, slots: containerLayout('furnace') })
  await log.visit.run({ direction: 'put', selector: '3', count: 4, fuel: true })
  assert.equal(log.chest[1].count, 4)
  assert.equal(log.chest[0].count, 0)
})

test('furnace put refuses what neither smelts nor burns before clicking', async () => {
  for (const move of [
    { direction: 'put', selector: 'minecraft:stone' },
    { direction: 'put', selector: 'minecraft:stone', fuel: true }
  ]) {
    const server = world({ player: { 0: [1, 8] }, slots: containerLayout('furnace') })
    await assert.rejects(server.visit.run(move), { code: 'invalid_argument' })
    assert.equal(server.clicks, 0)
    assert.deepEqual(server.sent, [])
  }
})

test('forced input refuses what only burns in a blast furnace or smoker before clicking', async () => {
  for (const kind of ['blast_furnace', 'smoker']) {
    const server = world({ player: { 0: [4, 8] }, slots: containerLayout(kind) })
    const moved = await server.visit.run({ direction: 'put', selector: 'minecraft:oak_log', count: 5 })
    assert.equal(moved.movedCount, 5)
    assert.equal(server.chest[1].count, 5, `${kind} routes a log that only burns to fuel`)

    const forced = world({ player: { 0: [4, 8] }, slots: containerLayout(kind) })
    await assert.rejects(forced.visit.run({ direction: 'put', selector: 'minecraft:oak_log', count: 5, input: true }),
      { code: 'invalid_argument', message: 'The item does not smelt in this block' })
    assert.equal(forced.clicks, 0)
    assert.deepEqual(forced.sent, [])
  }
  const coal = world({ player: { 0: [5, 8] }, slots: containerLayout('furnace') })
  await assert.rejects(coal.visit.run({ direction: 'put', selector: 'minecraft:coal', count: 5, input: true }),
    { code: 'invalid_argument', message: 'The item does not smelt in this block' })
  assert.equal(coal.clicks, 0)
})

test('a furnace slot holding another item is not overwritten and a part that fits moves', async () => {
  const occupied = world({ chest: { 0: [1, 5] }, player: { 0: [4, 8] }, slots: containerLayout('furnace') })
  const nothing = await occupied.visit.run({ direction: 'put', selector: 'minecraft:oak_log' })
  assert.deepEqual([nothing.movedCount, nothing.reason], [0, 'slot'])
  assert.equal(occupied.chest[0].network_id, 1)

  const partial = world({ chest: { 0: [4, 63] }, player: { 0: [4, 8] }, slots: containerLayout('furnace') })
  const result = await partial.visit.run({ direction: 'put', selector: 'minecraft:oak_log' })
  assert.deepEqual([result.movedCount, result.reason], [1, 'slot'])
  assert.equal(partial.chest[0].count, 64)
  assert.equal(partial.player[0].count, 7)
})

test('take all leaves furnace input and fuel, while items and numbered slots use their names', async () => {
  const server = world({ chest: { 0: [4, 5], 1: [5, 2], 2: [11, 7] }, slots: containerLayout('furnace') })
  const result = await server.visit.run({ direction: 'take', selector: 'all' })
  assert.deepEqual(result.moved, [{ item: 'minecraft:iron_ingot', count: 7 }])
  assert.deepEqual(server.counts(server.chest), { 0: 5, 1: 2 })

  const fuel = world({ chest: { 1: [5, 2], 2: [5, 1] }, slots: containerLayout('furnace') })
  const coal = await fuel.visit.run({ direction: 'take', selector: 'minecraft:coal' })
  assert.equal(coal.movedCount, 3)

  const numbered = world({ chest: { 1: [5, 2] }, slots: containerLayout('furnace') })
  const taken = await numbered.visit.run({ direction: 'take', selector: '2' })
  assert.equal(taken.movedCount, 2)
  await assert.rejects(world({ slots: containerLayout('furnace') }).visit.run({ direction: 'take', selector: '4' }),
    { code: 'invalid_argument', message: /1 to 3/ })
})

test('brewing stands list ingredient, bottles and fuel by name', async () => {
  const server = world({ chest: { 0: [8, 3], 4: [6, 1] }, slots: containerLayout('brewing_stand') })
  const result = await server.visit.run()
  assert.deepEqual(result.slots.map(entry => [entry.slot, entry.label]), [
    ['1', 'ingredient'], ['2', 'bottle 1'], ['3', 'bottle 2'], ['4', 'bottle 3'], ['5', 'fuel']
  ])
  assert.deepEqual(result.slots[0], { slot: '1', label: 'ingredient', name: 'minecraft:nether_wart', count: 3 })
  assert.equal(result.windowType, 'brewing_stand')
})

test('brewing put routes blaze powder, bottles and ingredients', async () => {
  for (const [id, selector, logical, container] of [
    [6, 'minecraft:blaze_powder', 4, 'brewing_fuel'],
    [8, 'minecraft:nether_wart', 0, 'brewing_input']
  ]) {
    const server = world({ player: { 0: [id, 4] }, slots: containerLayout('brewing_stand') })
    await server.visit.run({ direction: 'put', selector, count: 2 })
    assert.equal(server.chest[logical].count, 2)
    const [, packet] = server.sent[0]
    assert.equal(packet.requests[0].actions[0].destination.slot_type.container_id, container)
  }

  const bottles = world({ player: { 0: [7, 3] }, slots: containerLayout('brewing_stand') })
  const result = await bottles.visit.run({ direction: 'put', selector: 'minecraft:glass_bottle' })
  assert.equal(result.movedCount, 3)
  assert.deepEqual(bottles.counts(bottles.chest), { 1: 1, 2: 1, 3: 1 })
  const destinations = bottles.sent.slice(0, -1).map(([, packet]) => {
    const action = packet.requests[0].actions[0]
    return [action.destination.slot_type.container_id, action.destination.slot, action.count]
  })
  assert.deepEqual(destinations, [['brewing_result', 1, 1], ['brewing_result', 2, 1], ['brewing_result', 3, 1]])
})

test('brewing forced fuel accepts only blaze powder and take all takes only bottles', async () => {
  const forced = world({ player: { 0: [6, 4] }, slots: containerLayout('brewing_stand') })
  await forced.visit.run({ direction: 'put', selector: 'minecraft:blaze_powder', count: 2, fuel: true })
  assert.equal(forced.chest[4].count, 2)

  const wrong = world({ player: { 0: [8, 4] }, slots: containerLayout('brewing_stand') })
  await assert.rejects(wrong.visit.run({ direction: 'put', selector: 'minecraft:nether_wart', fuel: true }),
    { code: 'invalid_argument', message: /blaze_powder/ })
  assert.equal(wrong.clicks, 0)

  const server = world({ chest: { 0: [8, 4], 1: [9, 1], 2: [9, 1], 3: [9, 1], 4: [6, 2] },
    slots: containerLayout('brewing_stand') })
  const result = await server.visit.run({ direction: 'take', selector: 'all' })
  assert.equal(result.movedCount, 3)
  assert.deepEqual(server.counts(server.chest), { 0: 4, 4: 2 })
})

test('fuel data and routing cover the decided cases', () => {
  assert.equal(FUEL_ITEMS.size, 268)
  const items = require('minecraft-data')('bedrock_1.26.70').itemsByName
  for (const name of FUEL_ITEMS) assert.ok(items[name.replace(/^minecraft:/, '')], name)
  for (const name of ['coal', 'charcoal', 'oak_log', 'mangrove_propagule', 'bamboo', 'lava_bucket', 'blaze_rod']) {
    assert.ok(isFuel(name), name)
  }
  for (const name of ['crimson_planks', 'warped_stem', 'blaze_powder', 'stone', 'dried_kelp']) {
    assert.ok(!isFuel(name), name)
  }
  const furnace = containerLayout('furnace')
  const blast = containerLayout('blast_furnace')
  assert.deepEqual(putRoute(furnace, 'minecraft:oak_log', 0, SMELTING), { slots: [0] })
  assert.deepEqual(putRoute(furnace, 'minecraft:coal', 0, SMELTING), { slots: [1] })
  assert.deepEqual(putRoute(furnace, 'minecraft:oak_log', 0, SMELTING, true), { slots: [1] })
  assert.deepEqual(putRoute(furnace, 'minecraft:oak_log', 0, SMELTING, false, true), { slots: [0] })
  assert.equal(putRoute(furnace, 'minecraft:coal', 0, SMELTING, false, true).error,
    'The item does not smelt in this block')
  assert.equal(putRoute(furnace, 'minecraft:stone', 0, SMELTING).error,
    'The item neither smelts in this block nor burns as fuel')
  assert.deepEqual(putRoute(blast, 'minecraft:iron_ore', 0, SMELTING), { slots: [0] })
  assert.deepEqual(putRoute(blast, 'minecraft:oak_log', 0, SMELTING), { slots: [1] })
  const brewing = containerLayout('brewing_stand')
  assert.deepEqual(putRoute(brewing, 'minecraft:glass_bottle', 0), { slots: [1, 2, 3], merge: false, space: 1 })
  assert.deepEqual(putRoute(brewing, 'minecraft:nether_wart', 0), { slots: [0] })
})

test('container layouts and moves are checked before anything is clicked', () => {
  assert.deepEqual(['minecraft:chest', 'ender_chest', 'barrel', 'undyed_shulker_box', 'red_shulker_box']
    .map(name => containerLayout(name)?.container), ['container', 'container', 'barrel', 'shulker', 'shulker'])
  for (const [name, kind, family] of [['furnace', 'furnace', 'furnace'], ['lit_furnace', 'furnace', 'furnace'],
    ['blast_furnace', 'furnace', 'blast_furnace'], ['lit_blast_furnace', 'furnace', 'blast_furnace'],
    ['smoker', 'furnace', 'smoker'], ['lit_smoker', 'furnace', 'smoker'], ['brewing_stand', 'brewing', undefined]]) {
    const layout = containerLayout(name)
    assert.equal(layout.kind, kind, name)
    assert.equal(layout.family, family, name)
  }
  for (const name of ['stone', 'crafter']) assert.equal(containerLayout(name), undefined)
  for (const move of [null, {}, { direction: 'take' }, { direction: 'take', selector: '0' },
    { direction: 'put', selector: 'stone' }, { direction: 'take', selector: 'all', count: 1 },
    { direction: 'take', selector: '1', count: 0 }, { direction: 'take', selector: 'all', fuel: true },
    { direction: 'take', selector: 'all', input: true }, { direction: 'put', selector: 'minecraft:coal', input: false },
    { direction: 'put', selector: 'minecraft:coal', fuel: true, input: true }]) {
    assert.throws(() => checkMove(move))
  }
  checkMove({ direction: 'take', selector: '54', count: 5 })
  checkMove({ direction: 'put', selector: 'minecraft:coal', fuel: true })
  checkMove({ direction: 'put', selector: 'minecraft:raw_iron', input: true })
  assert.throws(() => checkVisit('minecraft:furnace', { direction: 'put', selector: 'all' }), /put all/)
  assert.throws(() => checkVisit('minecraft:chest', { direction: 'put', selector: 'minecraft:coal', fuel: true }), /no fuel slot/)
  assert.throws(() => checkVisit('minecraft:chest', { direction: 'put', selector: 'minecraft:raw_iron', input: true }),
    /no input slot/)
  assert.throws(() => checkVisit('minecraft:brewing_stand',
    { direction: 'put', selector: 'minecraft:nether_wart', input: true }), /no input slot/)
  assert.throws(() => checkVisit('minecraft:furnace', { direction: 'put', selector: 'minecraft:stone', fuel: true }),
    /not a fuel/)
  assert.throws(() => checkVisit('minecraft:brewing_stand',
    { direction: 'put', selector: 'minecraft:nether_wart', fuel: true }), /blaze_powder/)
})
