// Copyright 2026 amatouhake and Endbot contributors
// SPDX-License-Identifier: Apache-2.0

import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import test from 'node:test'

import {
  batchPlan, checkCraft, chooseRecipe, craftActions, craftsFor, GRIDS, layout, needs, possibleCrafts, readRecipes,
  readSmeltingOutputs, readSmeltingRecipes, recipeAnswer, recipesWith, smeltsIn, TAG_ITEM_LIMIT, tagHas
} from '../src/crafting.js'
import { ContainerVisit, itemFacts } from '../src/containers.js'
import { createStackRequest } from '../src/stack-requests.js'
import { createResyncTransaction, EMPTY_ITEM } from '../src/packets.js'

const require = createRequire(import.meta.url)
const { createSerializer, createDeserializer } = require('bedrock-protocol/src/transforms/serializer')
const serializer = createSerializer('1.26.70')
const deserializer = createDeserializer('1.26.70')
const roundTrip = (name, params) =>
  deserializer.parsePacketBuffer(serializer.createPacketBuffer({ name, params })).data.params

const IDS = {
  'minecraft:oak_planks': 1, 'minecraft:birch_planks': 2, 'minecraft:stick': 3, 'minecraft:oak_log': 4,
  'minecraft:iron_ingot': 5, 'minecraft:iron_pickaxe': 6, 'minecraft:crafting_table': 7, 'minecraft:cobblestone': 8,
  'minecraft:stone_pickaxe': 9, 'minecraft:torch': 10, 'minecraft:coal': 11, 'minecraft:cake': 12,
  'minecraft:milk_bucket': 13, 'minecraft:bucket': 14
}
const NAMES = new Map(Object.entries(IDS).map(([name, id]) => [id, name]))
const itemName = id => NAMES.get(id)
const facts = itemFacts('1.26.70')
const stackSize = name => facts(name).stackSize

const extra = { has_nbt: 0, can_place_on: [], can_destroy: [] }
const output = (name, count) => ({ network_id: IDS[name], count, metadata: 0, block_runtime_id: 0, extra })
const byName = (name, count = 1, metadata = 0) =>
  ({ type: 'valid', descriptor_type: 'name', name, metadata, count })
const byTag = (tag, count = 1) => ({ type: 'valid', descriptor_type: 'item_tag', tag, count })
const empty = { type: 'invalid' }
const shaped = (id, networkId, width, height, input, made, extraFields = {}) => ({
  recipe_id: id, width, height, input, output: [made], uuid: '00000000-0000-0000-0000-000000000000',
  block: 'crafting_table', priority: 0, assume_symmetry: true, unlocking_requirement: { context: 'always_unlocked' },
  network_id: networkId, ...extraFields
})
const shapeless = (id, networkId, input, made) => ({
  recipe_id: id, input, output: [made], uuid: '00000000-0000-0000-0000-000000000000', block: 'crafting_table',
  priority: 0, unlocking_requirement: { context: 'always_unlocked' }, network_id: networkId
})

// The recipes as bedrock-protocol hands them over after a round trip through the locked protocol.
const PACKET = roundTrip('crafting_data', {
  shaped_recipes: [
    shaped('minecraft:stick', 11, 1, 2, [byTag('minecraft:planks'), byTag('minecraft:planks')],
      output('minecraft:stick', 4)),
    shaped('minecraft:crafting_table', 12, 2, 2, Array(4).fill(byTag('minecraft:planks')),
      output('minecraft:crafting_table', 1)),
    shaped('minecraft:iron_pickaxe', 13, 3, 3, [
      byName('minecraft:iron_ingot'), byName('minecraft:iron_ingot'), byName('minecraft:iron_ingot'),
      empty, byName('minecraft:stick', 1, 32767), empty,
      empty, byName('minecraft:stick', 1, 32767), empty], output('minecraft:iron_pickaxe', 1)),
    shaped('minecraft:stone_pickaxe', 14, 3, 3, [
      byTag('minecraft:stone_tool_materials'), byTag('minecraft:stone_tool_materials'),
      byTag('minecraft:stone_tool_materials'),
      empty, byName('minecraft:stick'), empty, empty, byName('minecraft:stick'), empty],
    output('minecraft:stone_pickaxe', 1)),
    shaped('minecraft:torch', 15, 1, 2, [byTag('minecraft:coals'), byName('minecraft:stick')],
      output('minecraft:torch', 4)),
    // A cake hands its buckets back, so it is left out.
    { ...shaped('minecraft:cake', 16, 1, 1, [byName('minecraft:milk_bucket')], output('minecraft:cake', 1)),
      output: [output('minecraft:cake', 1), output('minecraft:bucket', 3)] },
    // A recipe made on another block is not a crafting-table recipe.
    { ...shaped('minecraft:stonecutter_stick', 17, 1, 1, [byName('minecraft:oak_log')], output('minecraft:stick', 1)),
      block: 'stonecutter' }
  ],
  shapeless_recipes: [
    shapeless('minecraft:oak_planks', 21, [byName('minecraft:oak_log')], output('minecraft:oak_planks', 4))
  ],
  multi_recipes: [],
  shulker_box_recipes: [],
  shapeless_chemistry_recipes: [],
  shaped_chemistry_recipes: [],
  smithing_transform_recipes: [],
  smithing_trim_recipes: [],
  potion_type_recipes: [],
  potion_container_recipes: [],
  material_reducers: [],
  clear_recipes: true
})
const BOOK = readRecipes(PACKET, itemName)

// Thirty-six inventory slots from `{ slot: [name, count] }`.
const inventory = given => Array.from({ length: 36 }, (_, slot) => (given[slot]
  ? { ...EMPTY_ITEM, network_id: IDS[given[slot][0]], count: given[slot][1], has_stack_id: true, stack_id: 500 + slot,
      extra }
  : EMPTY_ITEM))

test('crafting_data is read into crafting-table recipes by the item they make', () => {
  assert.deepEqual([...BOOK.keys()].sort(), ['minecraft:crafting_table', 'minecraft:iron_pickaxe', 'minecraft:oak_planks',
    'minecraft:stick', 'minecraft:stone_pickaxe', 'minecraft:torch'])
  const [stick] = BOOK.get('minecraft:stick')
  assert.equal(stick.networkId, 11)
  assert.deepEqual(stick.output, { name: 'minecraft:stick', networkId: 3, count: 4, metadata: 0, blockRuntimeId: 0 })
  assert.deepEqual(stick.cells, [{ tag: 'minecraft:planks', count: 1 }, { tag: 'minecraft:planks', count: 1 }])
  const [pickaxe] = BOOK.get('minecraft:iron_pickaxe')
  assert.equal(pickaxe.cells.filter(Boolean).length, 5)
  assert.equal(BOOK.get('minecraft:oak_planks')[0].shaped, false)
})

test('furnace recipes are read by their furnace block tag', () => {
  const book = readSmeltingRecipes({
    shaped_recipes: [
      { ...shaped('minecraft:iron_ore_smelting', 41, 1, 1, [byName('minecraft:iron_ore')],
        output('minecraft:iron_ingot', 1)), block: 'blast_furnace' },
      { ...shaped('minecraft:too_much', 42, 1, 2, [byName('minecraft:iron_ore'), byName('minecraft:coal')],
        output('minecraft:iron_ingot', 1)), block: 'blast_furnace' }
    ],
    shapeless_recipes: [
      { ...shapeless('minecraft:charcoal', 43, [byTag('minecraft:logs_that_burn')], output('minecraft:coal', 1)),
        block: 'furnace' },
      { ...shapeless('minecraft:stone_smelting', 44, [byName('minecraft:cobblestone', 1, 3)],
        output('minecraft:stone_pickaxe', 1)), block: 'furnace' },
      { ...shapeless('minecraft:not_furnace', 45, [byName('minecraft:oak_log')], output('minecraft:oak_planks', 1)),
        block: 'crafting_table' }
    ]
  })
  assert.ok(smeltsIn(book, 'furnace', 'minecraft:oak_log'))
  assert.ok(smeltsIn(book, 'furnace', 'minecraft:cobblestone', 3))
  assert.ok(!smeltsIn(book, 'furnace', 'minecraft:cobblestone', 0))
  assert.ok(smeltsIn(book, 'blast_furnace', 'minecraft:iron_ore'))
  assert.ok(!smeltsIn(book, 'blast_furnace', 'minecraft:oak_log'))
  assert.ok(!smeltsIn(book, 'smoker', 'minecraft:oak_log'))
  assert.ok(!smeltsIn(undefined, 'furnace', 'minecraft:oak_log'))
})

test('a recipe answer groups ingredients, marks the grid and lists every way to make one item', () => {
  const anotherStick = shapeless('minecraft:stick_from_log', 22, [byName('minecraft:oak_log')],
    output('minecraft:stick', 2))
  const book = readRecipes({
    shaped_recipes: PACKET.shaped_recipes,
    shapeless_recipes: [...PACKET.shapeless_recipes, anotherStick]
  }, itemName)
  const names = ['minecraft:oak_planks', 'minecraft:birch_planks', 'minecraft:oak_log', 'minecraft:stick']
  const stick = recipeAnswer('minecraft:stick', book, new Map(), names)
  assert.equal(stick.item, 'minecraft:stick')
  assert.equal(stick.crafting.length, 2)
  assert.deepEqual(stick.crafting[0], {
    makes: 4,
    table: false,
    ingredients: [{
      tag: 'minecraft:planks', count: 2, items: ['minecraft:oak_planks', 'minecraft:birch_planks'], more: 0
    }]
  })
  assert.deepEqual(stick.crafting[1], {
    makes: 2,
    table: false,
    ingredients: [{ item: 'minecraft:oak_log', count: 1 }]
  })
  const pickaxe = recipeAnswer('minecraft:iron_pickaxe', book, new Map(), names).crafting[0]
  assert.equal(pickaxe.table, true)
  assert.deepEqual(pickaxe.ingredients, [
    { item: 'minecraft:iron_ingot', count: 3 },
    { item: 'minecraft:stick', count: 2 }
  ])
  const unknown = recipeAnswer('minecraft:diamond', book, new Map(), names)
  assert.deepEqual(unknown, { item: 'minecraft:diamond', crafting: [], smelting: [] })
})

test('tag item examples come from the known item names and are capped', () => {
  const woods = ['acacia', 'bamboo', 'birch', 'cherry', 'crimson', 'dark_oak', 'jungle', 'mangrove', 'oak', 'pale_oak']
  const names = woods.flatMap(wood => ['log', 'wood', 'stem', 'hyphae'].map(kind => `minecraft:${wood}_${kind}`))
    .slice(0, TAG_ITEM_LIMIT + 8)
  const book = new Map([['minecraft:stick', [{
    output: { count: 1 }, shaped: false, cells: [{ tag: 'minecraft:logs', count: 1 }]
  }]]])
  const [ingredient] = recipeAnswer('minecraft:stick', book, new Map(), names).crafting[0].ingredients
  assert.equal(ingredient.items.length, TAG_ITEM_LIMIT)
  assert.equal(ingredient.more, 8)
  assert.deepEqual(ingredient.items.slice(0, 2), ['minecraft:acacia_log', 'minecraft:acacia_wood'])
})

test('a recipe with a tag no known item satisfies is left out, and the other ways stay', () => {
  const book = new Map([['minecraft:gold_nugget', [
    { output: { count: 1 }, shaped: false, cells: [{ tag: 'minecraft:is_pickaxe', count: 1 }] },
    { output: { count: 9 }, shaped: false, cells: [{ name: 'minecraft:gold_ingot', count: 1 }] }
  ]], ['minecraft:flint', [
    { output: { count: 1 }, shaped: false, cells: [{ tag: 'minecraft:is_pickaxe', count: 1 }] }
  ]]])
  const smelting = new Map([['minecraft:gold_nugget', [
    { block: 'furnace', input: { tag: 'minecraft:is_pickaxe', count: 1 }, output: { count: 1 } }
  ]]])
  const names = ['minecraft:gold_ingot', 'minecraft:iron_pickaxe']
  const nugget = recipeAnswer('minecraft:gold_nugget', book, smelting, names)
  assert.deepEqual(nugget.crafting, [{ makes: 9, table: false, ingredients: [{ item: 'minecraft:gold_ingot', count: 1 }] }])
  assert.deepEqual(nugget.smelting, [])
  assert.deepEqual(recipeAnswer('minecraft:flint', book, new Map(), names),
    { item: 'minecraft:flint', crafting: [], smelting: [] })
})

test('smelting recipes are read by output item with their block, input and count', () => {
  const packet = {
    shaped_recipes: [
      { ...shaped('minecraft:blast_iron', 41, 1, 1, [byName('minecraft:raw_iron')],
        output('minecraft:iron_ingot', 1)), block: 'blast_furnace' }
    ],
    shapeless_recipes: [
      { ...shapeless('minecraft:iron', 42, [byName('minecraft:raw_iron')], output('minecraft:iron_ingot', 1)),
        block: 'furnace' },
      { ...shapeless('minecraft:charcoal', 43, [byTag('minecraft:logs_that_burn')], output('minecraft:coal', 1)),
        block: 'furnace' }
    ]
  }
  const book = readSmeltingOutputs(packet, itemName)
  const names = ['minecraft:oak_log', 'minecraft:birch_log', 'minecraft:crimson_stem']
  const iron = recipeAnswer('minecraft:iron_ingot', new Map(), book, names)
  assert.deepEqual(iron.smelting, [
    { block: 'furnace', input: { item: 'minecraft:raw_iron' }, makes: 1 },
    { block: 'blast_furnace', input: { item: 'minecraft:raw_iron' }, makes: 1 }
  ])
  const coal = recipeAnswer('minecraft:coal', new Map(), book, names)
  assert.deepEqual(coal.smelting, [{
    block: 'furnace',
    input: { tag: 'minecraft:logs_that_burn', items: ['minecraft:oak_log', 'minecraft:birch_log'], more: 0 },
    makes: 1
  }])
  // The legacy input routing book is unchanged: it still carries input cells only.
  assert.deepEqual(readSmeltingRecipes(packet).get('furnace')[0],
    { name: 'minecraft:raw_iron', metadata: 0, count: 1 })
})

test('recipes with MoLang ingredients, odd sizes or no network ID are left out', () => {
  const book = readRecipes({
    shaped_recipes: [
      shaped('a', 1, 1, 1, [{ type: 'valid', descriptor_type: 'molang', expression: 'q.any_tag', version: 1, count: 1 }],
        output('minecraft:stick', 1)),
      shaped('b', 2, 4, 1, Array(4).fill(byName('minecraft:oak_log')), output('minecraft:stick', 1)),
      shaped('c', 0, 1, 1, [byName('minecraft:oak_log')], output('minecraft:stick', 1)),
      shaped('d', 3, 1, 1, [empty], output('minecraft:stick', 1))
    ]
  }, itemName)
  assert.equal(book.size, 0)
})

test('an ingredient written with its data value is the same item', () => {
  const book = readRecipes({ shapeless_recipes: [
    shapeless('ButtonOak', 31, [byName('minecraft:oak_planks:0')], output('minecraft:stick', 1)),
    shapeless('other', 32, [byName('other:thing:0')], output('minecraft:stick', 1))] }, itemName)
  assert.deepEqual(book.get('minecraft:stick').map(recipe => recipe.cells),
    [[{ name: 'minecraft:oak_planks', metadata: 0, count: 1 }]])
})

test('tags crafting recipes use are read from item names', () => {
  for (const [tag, yes, no] of [
    ['minecraft:planks', ['oak_planks', 'pale_oak_planks', 'crimson_planks'], ['oak_log', 'oak_slab']],
    ['minecraft:logs', ['oak_log', 'stripped_birch_wood', 'warped_stem', 'crimson_hyphae'], ['oak_planks', 'mushroom_stem', 'pumpkin_stem']],
    ['minecraft:logs_that_burn', ['oak_log', 'cherry_wood'], ['crimson_stem', 'stripped_warped_hyphae']],
    ['minecraft:wooden_slabs', ['oak_slab', 'bamboo_slab'], ['stone_slab', 'bamboo_mosaic_slab']],
    ['minecraft:stone_tool_materials', ['cobblestone', 'cobbled_deepslate', 'blackstone'], ['stone', 'deepslate']],
    ['minecraft:coals', ['coal', 'charcoal'], ['coal_block']],
    ['minecraft:wool', ['white_wool', 'light_blue_wool'], ['white_carpet']],
    ['minecraft:soul_fire_base_blocks', ['soul_sand', 'soul_soil'], ['sand']],
    ['minecraft:oak_logs', ['oak_log', 'stripped_oak_wood'], ['dark_oak_log', 'birch_log']],
    ['minecraft:crimson_stems', ['crimson_stem', 'stripped_crimson_hyphae'], ['warped_stem']],
    ['minecraft:egg', ['egg', 'brown_egg'], ['turtle_egg']],
    ['minecraft:metal_nuggets', ['copper_nugget'], ['iron_ingot']],
    ['minecraft:mushrooms_for_stew', ['red_mushroom'], ['red_mushroom_block']],
    ['minecraft:unknown_tag', [], ['oak_planks']]
  ]) {
    for (const name of yes) assert.ok(tagHas(tag, `minecraft:${name}`), `${tag} has ${name}`)
    for (const name of no) assert.ok(!tagHas(tag, `minecraft:${name}`), `${tag} lacks ${name}`)
  }
})

test('every planks, log and wool item of the locked game matches its tag', () => {
  const items = require('minecraft-data')('bedrock_1.26.70').itemsArray.map(item => item.name)
  const planks = items.filter(name => name.endsWith('_planks'))
  assert.ok(planks.length >= 12)
  for (const name of planks) assert.ok(tagHas('minecraft:planks', name), name)
  const plants = ['mushroom_stem', 'pumpkin_stem', 'melon_stem']
  for (const name of items.filter(name => /_(?:log|stem)$/.test(name) && !plants.includes(name))) assert.ok(tagHas('minecraft:logs', name), name)
  for (const name of items.filter(name => name.endsWith('_wool'))) assert.ok(tagHas('minecraft:wool', name), name)
})

test('shaped recipes keep their shape from the top-left of the grid', () => {
  const [stick] = BOOK.get('minecraft:stick')
  assert.deepEqual(layout(stick, GRIDS.inventory).map(entry => entry.slot), [28, 30])
  assert.deepEqual(layout(stick, GRIDS.crafting_table).map(entry => entry.slot), [32, 35])
  const [pickaxe] = BOOK.get('minecraft:iron_pickaxe')
  assert.deepEqual(layout(pickaxe, GRIDS.crafting_table).map(entry => entry.slot), [32, 33, 34, 36, 39])
  const [planks] = BOOK.get('minecraft:oak_planks')
  assert.deepEqual(layout(planks, GRIDS.inventory).map(entry => entry.slot), [28])
})

test('a batch keeps one kind of planks and is capped by what the inventory holds', () => {
  const [stick] = BOOK.get('minecraft:stick')
  const held = inventory({ 0: ['minecraft:oak_planks', 1], 1: ['minecraft:birch_planks', 6], 2: ['minecraft:oak_planks', 2] })
  const plan = batchPlan(stick, GRIDS.inventory, held, itemName, stackSize, 5)
  assert.equal(plan.batch, 3)
  assert.deepEqual(plan.cells.map(cell => [cell.slot, cell.item.network_id, cell.sources]), [
    [28, 2, [{ index: 1, count: 3 }]], [30, 2, [{ index: 1, count: 3 }]]
  ])
  const mixed = batchPlan(stick, GRIDS.inventory, inventory({ 0: ['minecraft:oak_planks', 1],
    1: ['minecraft:birch_planks', 1] }), itemName, stackSize, 1)
  assert.equal(mixed.batch, 1)
  assert.deepEqual(mixed.cells.map(cell => cell.sources[0].index).sort(), [0, 1])
  assert.equal(batchPlan(stick, GRIDS.inventory, inventory({ 0: ['minecraft:oak_planks', 1] }), itemName, stackSize, 1),
    undefined)
})

test('the recipe choice explains why nothing can be crafted', () => {
  const none = inventory({})
  assert.deepEqual(chooseRecipe(BOOK, 'minecraft:bucket', GRIDS.inventory, none, itemName, stackSize, 1),
    { reason: 'no_recipe' })
  assert.deepEqual(chooseRecipe(BOOK, 'minecraft:iron_pickaxe', GRIDS.inventory, none, itemName, stackSize, 1),
    { reason: 'needs_crafting_table' })
  assert.deepEqual(chooseRecipe(BOOK, 'minecraft:iron_pickaxe', GRIDS.crafting_table, none, itemName, stackSize, 1),
    { reason: 'missing', needs: [{ item: 'iron_ingot', count: 3 }, { item: 'stick', count: 2 }] })
  assert.deepEqual(needs(BOOK.get('minecraft:stick')[0]), [{ item: 'any planks', count: 2 }])
  const [stick] = BOOK.get('minecraft:stick')
  assert.equal(chooseRecipe(BOOK, 'minecraft:stick', GRIDS.inventory,
    inventory({ 3: ['minecraft:oak_planks', 2] }), itemName, stackSize, 4).recipe, stick)
  assert.deepEqual([craftsFor(stick, 1), craftsFor(stick, 4), craftsFor(stick, 9)], [1, 1, 3])
  assert.throws(() => checkCraft({ item: 'stick' }), /Invalid item/)
  assert.throws(() => checkCraft({ item: 'minecraft:stick', count: 0 }), /Craft count/)
  assert.throws(() => checkCraft({ item: 'minecraft:stick' }, 'minecraft:furnace'), /Not a crafting table/)
  assert.equal(checkCraft({ item: 'minecraft:stick', count: 4 }), 'inventory')
  assert.equal(checkCraft({ item: 'minecraft:stick' }, 'minecraft:crafting_table'), 'crafting_table')
})

test('a craft request survives the locked protocol', () => {
  const [stick] = BOOK.get('minecraft:stick')
  const grid = [{ slot: 28, item: { stack_id: 7 }, count: 1 }, { slot: 30, item: { stack_id: 8 }, count: 1 }]
  const actions = craftActions(stick, grid, -5, 3, EMPTY_ITEM)
  const [request] = roundTrip('item_stack_request', createStackRequest(-5, actions)).requests
  assert.deepEqual(request.actions.map(action => action.type_id),
    ['craft_recipe', 'results_deprecated', 'consume', 'consume', 'place'])
  assert.equal(request.actions[0].recipe_network_id, 11)
  assert.equal(request.actions[1].result_items[0].name, 'minecraft:stick')
  // The numbers a real BDS takes; any other closes the connection.
  assert.deepEqual(request.actions.map(action => action.legacy_type_id), [12, 20, 5, 5, 1])
  const slot = ({ slot_type: type, slot, stack_id: stackId }) => [type.container_id, slot, stackId]
  assert.deepEqual(slot(request.actions[2].source), ['crafting_input', 28, 7])
  assert.deepEqual(slot(request.actions[4].source), ['creative_output', 50, -5])
  assert.deepEqual(slot(request.actions[4].destination), ['hotbar', 3, 0])
  assert.equal(request.actions[4].count, 4)
})

// A stand-in for BDS's crafting: its own inventory and grid with stack IDs that every request must name, and the
// recipes above checked against what lies in the grid.
function bench ({ player = {}, table = false, answersResync = true, opens = true } = {}) {
  let stack = 900
  const server = { player: inventory(player), grid: new Map(), sent: [], crafted: [], refuse: () => false }
  const later = (name, packet) => {
    if (server.silent?.()) return
    if (server.delay && name === 'item_stack_response') setTimeout(() => visit.handle(name, packet), server.delay)
    else queueMicrotask(() => visit.handle(name, packet))
  }
  const where = slot => (slot.slot_type.container_id === 'crafting_input' ? 'grid' : 'player')
  const read = slot => (where(slot) === 'grid' ? server.grid.get(slot.slot) ?? EMPTY_ITEM : server.player[slot.slot])
  const write = (slot, item) => (where(slot) === 'grid'
    ? (item.count ? server.grid.set(slot.slot, item) : server.grid.delete(slot.slot))
    : (server.player[slot.slot] = item))
  const answer = (request, slots) => later('item_stack_response', { responses: [{ status: 'ok',
    request_id: request.request_id, containers: slots.map(slot => {
      const now = read(slot)
      return { slot_type: slot.slot_type, slots: [{ slot: slot.slot, count: now.count, item_stack_id: now.stack_id ?? 0 }] }
    }) }] })
  const refuse = request => later('item_stack_response', { responses: [{ status: 49, request_id: request.request_id }] })
  const click = () => {
    if (!opens) return
    later('container_open', table ? { window_id: 3, window_type: 'workbench' } : { window_id: 0, window_type: 'inventory' })
    // BDS sends the inventory with a table's window, but not with the Bot's own.
    if (table) later('inventory_content', { window_id: 'inventory', input: structuredClone(server.player) })
  }
  const resync = () => {
    const packet = roundTrip('inventory_transaction', createResyncTransaction())
    assert.equal(packet.transaction.transaction_type, 'inventory_mismatch')
    if (answersResync) later('inventory_content', { window_id: 'inventory', input: structuredClone(server.player) })
  }
  const send = (name, params) => {
    const packet = roundTrip(name, params)
    server.sent.push([name, packet])
    if (name === 'container_close') return later('container_close', { window_id: packet.window_id, window_type: 'none' })
    const [request] = packet.requests
    const [first] = request.actions
    if (server.refuse(request)) return refuse(request)
    if (first.type_id === 'place') {
      const from = read(first.source); const to = read(first.destination)
      if (from.stack_id !== first.source.stack_id || (to.count ? to.stack_id : 0) !== first.destination.stack_id) {
        return refuse(request)
      }
      write(first.destination, { ...from, count: Number(to.count ?? 0) + first.count, stack_id: to.count ? to.stack_id : ++stack })
      write(first.source, from.count > first.count ? { ...from, count: from.count - first.count } : EMPTY_ITEM)
      return answer(request, [first.source, first.destination])
    }
    assert.equal(first.type_id, 'craft_recipe')
    const recipe = [...BOOK.values()].flat().find(entry => entry.networkId === first.recipe_network_id)
    const consumed = request.actions.filter(action => action.type_id === 'consume')
    const place = request.actions.at(-1)
    for (const action of consumed) {
      const item = read(action.source)
      if (item.stack_id !== action.source.stack_id || item.count < action.count) return refuse(request)
    }
    const slots = layout(recipe, table ? GRIDS.crafting_table : GRIDS.inventory).map(entry => entry.slot)
    assert.deepEqual(consumed.map(action => action.source.slot), slots)
    assert.equal(place.source.stack_id, request.request_id)
    const to = read(place.destination)
    if ((to.count ? to.stack_id : 0) !== place.destination.stack_id) return refuse(request)
    for (const action of consumed) {
      const item = read(action.source)
      write(action.source, item.count > action.count ? { ...item, count: item.count - action.count } : EMPTY_ITEM)
    }
    write(place.destination, { ...EMPTY_ITEM, network_id: recipe.output.networkId, has_stack_id: true, extra,
      count: Number(to.count ?? 0) + recipe.output.count, stack_id: to.count ? to.stack_id : ++stack })
    server.crafted.push(recipe.id)
    answer(request, [...consumed.map(action => action.source), place.destination])
  }
  let id = -1
  const visit = new ContainerVisit({
    slots: 'crafting_input', send, click, facts, itemName, near: () => true, nextRequestId: () => (id -= 2),
    onInventory: () => {}, resync
  })
  server.visit = visit
  server.start = (item, count, book = BOOK, ingredient) => {
    visit.craft = { book, grid: table ? GRIDS.crafting_table : GRIDS.inventory, item, count, ingredient }
    return visit.run()
  }
  server.counts = () => Object.fromEntries(server.player.flatMap((item, slot) =>
    (item.count ? [[slot, [NAMES.get(item.network_id), item.count]]] : [])))
  return server
}

test('sticks are crafted in the 2x2 grid until the count is made', async () => {
  const server = bench({ player: { 0: ['minecraft:oak_planks', 5] } })
  const result = await server.start('minecraft:stick', 8)
  assert.deepEqual({ ...result, recipe: undefined }, { recipe: undefined, item: 'minecraft:stick', wanted: 8, made: 8,
    crafts: 2, returned: true })
  assert.deepEqual(server.crafted, ['minecraft:stick', 'minecraft:stick'])
  assert.deepEqual(server.counts(), { 0: ['minecraft:oak_planks', 1], 1: ['minecraft:stick', 8] })
  assert.equal(server.grid.size, 0)
  assert.equal(server.sent.at(-1)[0], 'container_close')
})

test('the count is rounded up to whole crafts and stops when the ingredients run out', async () => {
  const server = bench({ player: { 4: ['minecraft:oak_planks', 3] } })
  const result = await server.start('minecraft:stick', 9)
  assert.deepEqual([result.made, result.crafts, result.reason], [4, 1, 'missing'])
  assert.deepEqual(server.counts(), { 0: ['minecraft:stick', 4], 4: ['minecraft:oak_planks', 1] })
})

test('an iron pickaxe is crafted at a crafting table and leftovers go back before it closes', async () => {
  const server = bench({ table: true, player: { 0: ['minecraft:iron_ingot', 4], 9: ['minecraft:stick', 3] } })
  const result = await server.start('minecraft:iron_pickaxe', 1)
  assert.deepEqual([result.made, result.reason, result.returned], [1, undefined, true])
  assert.deepEqual(server.counts(), { 0: ['minecraft:iron_ingot', 1], 1: ['minecraft:iron_pickaxe', 1],
    9: ['minecraft:stick', 1] })
  const refused = bench({ table: true, player: { 0: ['minecraft:iron_ingot', 3], 9: ['minecraft:stick', 2] } })
  refused.refuse = request => request.actions[0].type_id === 'craft_recipe'
  const failed = await refused.start('minecraft:iron_pickaxe', 1)
  assert.deepEqual([failed.made, failed.reason, failed.returned], [0, 'refused', true])
  assert.deepEqual(refused.counts(), { 0: ['minecraft:iron_ingot', 3], 1: ['minecraft:stick', 2] })
})

test('without the inventory nothing is crafted, and a wrong window is refused', async () => {
  const server = bench({ answersResync: false, player: { 2: ['minecraft:oak_log', 1] } })
  await assert.rejects(server.start('minecraft:oak_planks', 4),
    { code: 'blocked', message: 'The server did not send the inventory' })
  assert.deepEqual(server.counts(), { 2: ['minecraft:oak_log', 1] })
  const table = bench({ table: true, player: { 2: ['minecraft:oak_log', 1] } })
  table.visit.craft = { book: BOOK, grid: GRIDS.inventory, item: 'minecraft:oak_planks', count: 1 }
  await assert.rejects(table.visit.run(), { code: 'blocked', message: 'The inventory did not open' })
  const closed = bench({ opens: false })
  await assert.rejects(closed.start('minecraft:stick', 1), { code: 'blocked' })
})

test('a named ingredient narrows the tags that take it and leaves the other recipes out', async () => {
  const given = { 0: ['minecraft:oak_planks', 64], 1: ['minecraft:birch_planks', 2] }
  const server = bench({ player: given })
  const result = await server.start('minecraft:stick', 8, BOOK, 'minecraft:birch_planks')
  assert.deepEqual([result.made, result.reason], [4, 'missing'])
  assert.deepEqual(server.counts(), { 0: ['minecraft:oak_planks', 64], 1: ['minecraft:stick', 4] })
  const choose = (name, held) => chooseRecipe(BOOK, 'minecraft:stick', GRIDS.inventory, inventory(held), itemName,
    stackSize, 1, name)
  assert.deepEqual(choose('minecraft:coal', given), { reason: 'not_an_ingredient' })
  assert.deepEqual(choose('minecraft:birch_planks', { 0: ['minecraft:oak_planks', 64] }),
    { reason: 'missing', needs: [{ item: 'birch_planks', count: 2 }] })
  // Only the cells that can take it are narrowed; a recipe may name it outright.
  const [torch] = recipesWith(BOOK.get('minecraft:torch'), 'minecraft:charcoal')
  assert.deepEqual(torch.cells.map(cell => cell.name), ['minecraft:charcoal', 'minecraft:stick'])
  const [tagged] = recipesWith(BOOK.get('minecraft:torch'), 'minecraft:stick')
  assert.equal(tagged.cells[0].tag, 'minecraft:coals')
  assert.equal(recipesWith(BOOK.get('minecraft:torch')), BOOK.get('minecraft:torch'))
  assert.throws(() => checkCraft({ item: 'minecraft:stick', with: 'coal' }), /Invalid ingredient/)
})

test('a visit with nothing to craft says what is missing', async () => {
  const server = bench({ table: true, player: { 0: ['minecraft:iron_ingot', 3] } })
  const result = await server.start('minecraft:iron_pickaxe', 1)
  assert.deepEqual(result, { item: 'minecraft:iron_pickaxe', wanted: 1, made: 0, crafts: 0, reason: 'missing',
    needs: [{ item: 'iron_ingot', count: 3 }, { item: 'stick', count: 2 }] })
  assert.equal(server.sent.filter(([name]) => name === 'item_stack_request').length, 0)
})

test('a stack without room for a whole output is passed over for an empty slot', async () => {
  const server = bench({ player: { 0: ['minecraft:stick', 62], 1: ['minecraft:oak_planks', 2] } })
  const result = await server.start('minecraft:stick', 4)
  assert.deepEqual([result.made, result.reason], [4, undefined])
  assert.deepEqual(server.counts(), { 0: ['minecraft:stick', 62], 1: ['minecraft:stick', 4] })
})

test('the output never takes the room that ingredients left in the grid need to go back', async () => {
  const given = { 0: ['minecraft:oak_log', 64] }
  for (let slot = 2; slot < 36; slot++) given[slot] = ['minecraft:cobblestone', 64]
  const server = bench({ player: given })
  const result = await server.start('minecraft:oak_planks', 256)
  assert.deepEqual([result.made, result.crafts, result.reason, result.returned], [64, 16, 'full', true])
  assert.deepEqual([server.counts()[0], server.counts()[1]], [['minecraft:oak_planks', 64], ['minecraft:oak_log', 48]])
  assert.equal(server.grid.size, 0)
})

test('when the largest batch leaves no room, a smaller one that uses up a small stack is tried', async () => {
  const given = { 0: ['minecraft:birch_planks', 2], 1: ['minecraft:oak_planks', 64] }
  for (let slot = 2; slot < 36; slot++) given[slot] = ['minecraft:cobblestone', 64]
  const server = bench({ player: given })
  const result = await server.start('minecraft:stick', 128)
  // The birch planks make the first sticks; their stack then takes the sticks the oak planks make, until it is full.
  assert.deepEqual([result.made, result.crafts, result.reason, result.returned], [64, 16, 'full', true])
  assert.deepEqual([server.counts()[0], server.counts()[1]], [['minecraft:stick', 64], ['minecraft:oak_planks', 34]])
  assert.equal(server.grid.size, 0)
})

test('a smaller batch is taken when a large one would leave no room in a full inventory', async () => {
  const given = { 0: ['minecraft:oak_planks', 2], 1: ['minecraft:birch_planks', 63] }
  for (let slot = 2; slot < 36; slot++) given[slot] = ['minecraft:cobblestone', 64]
  const server = bench({ player: given })
  // The birch planks make the largest batch but empty no slot; the two oak planks do, and the sticks then stack there.
  const result = await server.start('minecraft:stick', 64)
  assert.deepEqual([result.made, result.reason, result.returned], [64, undefined, true])
  assert.deepEqual([server.counts()[0], server.counts()[1]], [['minecraft:stick', 64], ['minecraft:birch_planks', 33]])
  assert.equal(server.grid.size, 0)
  const stuck = { 0: ['minecraft:oak_log', 64] }
  for (let slot = 1; slot < 36; slot++) stuck[slot] = ['minecraft:cobblestone', 64]
  const none = bench({ player: stuck })
  const nothing = await none.start('minecraft:oak_planks', 4)
  assert.deepEqual([nothing.made, nothing.reason], [0, 'full'])
  assert.equal(none.sent.filter(([name]) => name === 'item_stack_request').length, 0)
})

test('the smallest stack of a kind is used up first, which frees a slot in a full inventory', async () => {
  const given = { 0: ['minecraft:oak_planks', 64], 1: ['minecraft:oak_planks', 2] }
  for (let slot = 2; slot < 36; slot++) given[slot] = ['minecraft:cobblestone', 64]
  const server = bench({ player: given })
  const result = await server.start('minecraft:stick', 4)
  assert.deepEqual([result.made, result.reason, result.returned], [4, undefined, true])
  assert.deepEqual([server.counts()[0], server.counts()[1]], [['minecraft:oak_planks', 64], ['minecraft:stick', 4]])
})

test('a visit ends before the control connection does, however slowly BDS answers', async t => {
  for (const { delay, silentFrom = Infinity } of [{ delay: 700 }, { delay: 900 }, { delay: 440, silentFrom: 5700 }]) {
    t.mock.timers.enable({ apis: ['Date', 'setTimeout'] })
    const server = bench({ table: true, player: {
      0: ['minecraft:iron_ingot', 64], 1: ['minecraft:iron_ingot', 64], 2: ['minecraft:stick', 64]
    } })
    server.delay = delay
    server.silent = () => Date.now() >= silentFrom
    let ended
    const visit = server.start('minecraft:iron_pickaxe', 20).finally(() => { ended = Date.now() })
    while (ended === undefined && Date.now() < 20_000) {
      t.mock.timers.tick(10)
      await new Promise(resolve => setImmediate(resolve))
    }
    const result = await visit
    t.mock.timers.reset()
    assert.ok(ended <= 7_600, `${delay} ms answers: ended after ${ended} ms`)
    assert.ok(result.made >= 1 && result.made < 20 && result.reason, JSON.stringify(result))
    assert.equal(server.sent.at(-1)[0], 'container_close')
  }
})

test('block items keep their hashed ID, which recipes send signed', () => {
  const book = readRecipes({ shaped_recipes: [shaped('t', 5, 1, 1, [byName('minecraft:coal')],
    { ...output('minecraft:torch', 4), block_runtime_id: -5 })] }, itemName)
  const [torch] = book.get('minecraft:torch')
  assert.equal(torch.output.blockRuntimeId, 0xfffffffb)
  const [request] = roundTrip('item_stack_request', createStackRequest(-5, craftActions(torch,
    [{ slot: 28, item: { stack_id: 7 }, count: 1 }], -5, 3, EMPTY_ITEM))).requests
  assert.equal(request.actions[1].result_items[0].block_runtime_id >>> 0, 0xfffffffb)
})

test('the recipe choice counts refills of the grid', () => {
  const [stick] = BOOK.get('minecraft:stick')
  const held = inventory({ 0: ['minecraft:oak_planks', 64], 1: ['minecraft:oak_planks', 64],
    2: ['minecraft:oak_planks', 64], 3: ['minecraft:oak_planks', 8] })
  assert.equal(batchPlan(stick, GRIDS.inventory, held, itemName, stackSize, 100).batch, 64)
  assert.equal(possibleCrafts(stick, GRIDS.inventory, held, itemName, stackSize, 100), 100)
  assert.equal(possibleCrafts(stick, GRIDS.inventory, held, itemName, stackSize, 500), 100)
})
