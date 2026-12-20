// Copyright 2026 amatouhake and Endbot contributors
// SPDX-License-Identifier: Apache-2.0

// Crafting from the recipes BDS sends at login. Nothing here sends a packet: the visit in containers.js places the
// ingredients and asks for each craft, and these functions say which recipe, which stacks and where they go.

import { sameItem } from './inventory-sync.js'
import { craftRecipeAction, craftResultsAction, CREATED_OUTPUT_SLOT, stackAction, stackSlot } from './stack-requests.js'

// Where a Bot crafts: its own 2x2 grid, or the 3x3 of a crafting table it clicks.
export const GRIDS = {
  inventory: { first: 28, width: 2, windowType: 'inventory' },
  crafting_table: { first: 32, width: 3, windowType: 'workbench' }
}
// As many as the main inventory holds, the same cap the command parser uses.
export const MAX_CRAFT_COUNT = 36 * 64
const ANY_METADATA = 32767
const ITEM_NAME = /^minecraft:[a-z0-9_./-]+$/
// BDS writes some ingredients with their data value after the name, `minecraft:milk_bucket:0`, and repeats the value in
// `metadata`.
const INGREDIENT_NAME = /^(minecraft:[a-z0-9_./-]+)(?::\d+)?$/

export function craftingStation (blockName) {
  return String(blockName).replace(/^minecraft:/, '') === 'crafting_table' ? 'crafting_table' : undefined
}

export function checkCraft ({ item, count, with: ingredient } = {}, blockName) {
  if (typeof item !== 'string' || !ITEM_NAME.test(item)) throw new Error('Invalid item to craft')
  if (ingredient !== undefined && (typeof ingredient !== 'string' || !ITEM_NAME.test(ingredient))) {
    throw new Error('Invalid ingredient')
  }
  if (count !== undefined && (!Number.isSafeInteger(count) || count < 1 || count > MAX_CRAFT_COUNT)) {
    throw new Error(`Craft count must be an integer from 1 to ${MAX_CRAFT_COUNT}`)
  }
  if (blockName !== undefined && !craftingStation(blockName)) throw new Error('Not a crafting table')
  return blockName === undefined ? 'inventory' : 'crafting_table'
}

// The vanilla item tags crafting recipes use. BDS sends recipes that name a tag but not which items carry it, so the
// members are read from item names; a tag not listed here matches nothing and its recipes are never used.
const WOODS = ['acacia', 'bamboo', 'birch', 'cherry', 'crimson', 'dark_oak', 'jungle', 'mangrove', 'oak', 'pale_oak',
  'poplar', 'spruce', 'warped']
const isLog = name => {
  const wood = /^(?:stripped_)?([a-z_]+)_(?:log|wood|stem|hyphae)$/.exec(name)?.[1]
  return WOODS.includes(wood)
}
const STONES = new Set(['cobblestone', 'cobbled_deepslate', 'blackstone'])
const TAGS = {
  planks: name => name.endsWith('_planks'),
  logs: isLog,
  logs_that_burn: name => isLog(name) && !/(?:^|_)(?:crimson|warped)_/.test(name),
  wooden_slabs: name => WOODS.some(wood => name === `${wood}_slab`),
  wool: name => name.endsWith('_wool'),
  coals: name => name === 'coal' || name === 'charcoal',
  stone_tool_materials: name => STONES.has(name),
  stone_crafting_materials: name => STONES.has(name),
  soul_fire_base_blocks: name => name === 'soul_sand' || name === 'soul_soil',
  egg: name => ['egg', 'brown_egg', 'blue_egg'].includes(name),
  metal_nuggets: name => ['iron_nugget', 'gold_nugget', 'copper_nugget'].includes(name),
  mushrooms_for_stew: name => ['brown_mushroom', 'red_mushroom', 'shelf_mushroom'].includes(name)
}

export function tagHas (tag, itemName) {
  const name = String(itemName).replace(/^minecraft:/, '')
  const short = String(tag).replace(/^minecraft:/, '')
  if (Object.hasOwn(TAGS, short)) return TAGS[short](name)
  // minecraft:oak_logs, minecraft:crimson_stems and the like: the logs and stems of one wood.
  const wood = /^([a-z_]+)_(?:logs|stems)$/.exec(short)?.[1]
  return wood !== undefined && WOODS.includes(wood) && isLog(name) && name.replace(/^stripped_/, '').startsWith(`${wood}_`)
}

function ingredient (entry) {
  if (entry?.type !== 'valid' || entry.descriptor_type === 'empty') return null
  const count = Number(entry.count)
  if (!Number.isInteger(count) || count < 1 || count > 64) return undefined
  if (entry.descriptor_type === 'name') {
    const name = INGREDIENT_NAME.exec(entry.name)?.[1]
    return name && { name, metadata: Number(entry.metadata), count }
  }
  if (entry.descriptor_type === 'item_tag' && typeof entry.tag === 'string') return { tag: entry.tag, count }
  // MoLang descriptors and anything newer are not understood, so their recipes are left out.
  return undefined
}

/**
 * Read `crafting_data` into recipes by the item they make. Only crafting-table recipes with one output are kept:
 * a recipe that also leaves items behind (a cake's buckets) or copies data (dyed shulker boxes) is not crafted.
 */
export function readRecipes (packet, itemName) {
  const book = new Map()
  const add = (recipe, shaped) => {
    if (recipe?.block !== 'crafting_table' || recipe.output?.length !== 1) return
    const [output] = recipe.output
    const name = itemName(output.network_id)
    const cells = (recipe.input ?? []).map(ingredient)
    if (!name || cells.includes(undefined) || !cells.some(Boolean) || Number(output.extra?.has_nbt ?? 0) !== 0) return
    const networkId = Number(recipe.network_id)
    if (!Number.isInteger(networkId) || networkId < 1) return
    const width = shaped ? Number(recipe.width) : 0
    const height = shaped ? Number(recipe.height) : 0
    if (shaped && (width < 1 || height < 1 || width > 3 || height > 3 || cells.length !== width * height)) return
    if (!shaped && cells.length > 9) return
    const entry = {
      id: recipe.recipe_id, networkId, shaped, width, height, cells, priority: Number(recipe.priority ?? 0),
      output: { name, networkId: Number(output.network_id), count: Number(output.count),
        // Block IDs are hashes: signed here, unsigned in every other packet.
        metadata: Number(output.metadata), blockRuntimeId: Number(output.block_runtime_id ?? 0) >>> 0 }
    }
    if (!Number.isInteger(entry.output.count) || entry.output.count < 1 || entry.output.count > 64) return
    book.set(name, [...(book.get(name) ?? []), entry])
  }
  for (const recipe of packet?.shaped_recipes ?? []) add(recipe, true)
  for (const recipe of packet?.shapeless_recipes ?? []) add(recipe, false)
  return book
}

const SMELTING_BLOCKS = ['furnace', 'blast_furnace', 'smoker']
// Enough examples to recognize a tag without turning one recipe answer into an item registry dump.
export const TAG_ITEM_LIMIT = 32

function* smeltingEntries (packet) {
  for (const recipe of [...(packet?.shaped_recipes ?? []), ...(packet?.shapeless_recipes ?? [])]) {
    if (!SMELTING_BLOCKS.includes(recipe?.block)) continue
    const cells = (recipe.input ?? []).map(ingredient)
    const used = cells.filter(Boolean)
    if (cells.includes(undefined) || used.length !== 1) continue
    yield { block: recipe.block, input: used[0], outputs: recipe.output ?? [] }
  }
}

/** The one-ingredient furnace, blast-furnace and smoker recipes `crafting_data` carries, by block tag. */
export function readSmeltingRecipes (packet) {
  const book = new Map(SMELTING_BLOCKS.map(block => [block, []]))
  for (const entry of smeltingEntries(packet)) book.get(entry.block).push(entry.input)
  return book
}

/** The same smelting recipes by the item they make, with their block, input and output count. */
export function readSmeltingOutputs (packet, itemName) {
  const book = new Map()
  for (const entry of smeltingEntries(packet)) {
    if (entry.outputs.length !== 1) continue
    const [output] = entry.outputs
    const name = itemName(output.network_id)
    const count = Number(output.count)
    if (!name || !Number.isInteger(count) || count < 1 || count > 64) continue
    const recipe = { block: entry.block, input: entry.input, output: { name, count } }
    book.set(name, [...(book.get(name) ?? []), recipe])
  }
  return book
}

function tagItems (tag, itemNames) {
  const accepted = itemNames.filter(name => tagHas(tag, name))
  return { items: accepted.slice(0, TAG_ITEM_LIMIT), more: Math.max(0, accepted.length - TAG_ITEM_LIMIT) }
}

function inputView (cell, itemNames, counted) {
  if (cell.name !== undefined) return counted ? { item: cell.name, count: cell.count } : { item: cell.name }
  return { tag: cell.tag, ...(counted ? { count: cell.count } : {}), ...tagItems(cell.tag, itemNames) }
}

/** One craft's ingredient cells, with repetitions of the same item or tag added together. */
export function ingredientViews (cells, itemNames) {
  const views = []
  const byKey = new Map()
  for (const cell of cells.filter(Boolean)) {
    const key = cell.tag !== undefined ? `tag:${cell.tag}` : `item:${cell.name}`
    let view = byKey.get(key)
    if (view === undefined) {
      view = inputView({ ...cell, count: 0 }, itemNames, true)
      byKey.set(key, view)
      views.push(view)
    }
    view.count += cell.count
  }
  return views
}

// A tag no known item satisfies can never be filled from the inventory, so its recipe is not one the Bot can use.
const usable = view => view.tag === undefined || view.items.length > 0

/** The read-only answer to how `item` can be crafted or smelted with the recipes BDS sent. */
export function recipeAnswer (item, craftingBook, smeltingBook, itemNames) {
  return {
    item,
    crafting: (craftingBook.get(item) ?? []).map(recipe => ({
      makes: recipe.output.count,
      table: !fits(recipe, GRIDS.inventory),
      ingredients: ingredientViews(recipe.cells, itemNames)
    })).filter(recipe => recipe.ingredients.every(usable)),
    smelting: (smeltingBook.get(item) ?? []).map(recipe => ({
      block: recipe.block,
      input: inputView(recipe.input, itemNames, false),
      makes: recipe.output.count
    })).filter(recipe => usable(recipe.input))
      .sort((a, b) => SMELTING_BLOCKS.indexOf(a.block) - SMELTING_BLOCKS.indexOf(b.block))
  }
}

/** Whether `name` is an input of a smelting recipe for that block. Without metadata, only the name is asked. */
export function smeltsIn (book, block, itemName, metadata = undefined) {
  const name = String(itemName ?? '')
  return (book?.get(block) ?? []).some(cell => (cell.tag !== undefined ? tagHas(cell.tag, name)
    : cell.name === name && (cell.metadata === ANY_METADATA || metadata === undefined || cell.metadata === Number(metadata))))
}

/**
 * The recipes that can use `ingredient`, with every cell whose tag takes it narrowed to that item. Cells that cannot
 * take it keep what they accept, so a campfire made with oak logs still takes either coal.
 */
export function recipesWith (recipes, ingredient) {
  if (ingredient === undefined) return recipes
  return recipes.flatMap(recipe => {
    let used = false
    const cells = recipe.cells.map(cell => {
      if (cell?.name === ingredient) used = true
      if (cell?.tag === undefined || !tagHas(cell.tag, ingredient)) return cell
      used = true
      return { name: ingredient, metadata: ANY_METADATA, count: cell.count }
    })
    return used ? [{ ...recipe, cells }] : []
  })
}

export function fits (recipe, grid) {
  return recipe.shaped ? recipe.width <= grid.width && recipe.height <= grid.width
    : recipe.cells.filter(Boolean).length <= grid.width * grid.width
}

/** The grid slot of each ingredient: shaped ones keep their shape from the top-left corner. */
export function layout (recipe, grid) {
  if (!recipe.shaped) return recipe.cells.filter(Boolean).map((cell, index) => ({ slot: grid.first + index, cell }))
  return recipe.cells.flatMap((cell, index) => (cell
    ? [{ slot: grid.first + Math.floor(index / recipe.width) * grid.width + index % recipe.width, cell }]
    : []))
}

const filled = item => Number(item?.network_id ?? 0) !== 0 && Number(item.count) > 0
// Items with their own data (a renamed or enchanted one) are never used up as ingredients.
const plain = item => filled(item) && Number(item.extra?.has_nbt ?? 0) === 0

export function matches (cell, item, itemName) {
  if (!plain(item)) return false
  const name = itemName(item.network_id)
  if (!name) return false
  if (cell.tag !== undefined) return tagHas(cell.tag, name)
  return name === cell.name && (cell.metadata === ANY_METADATA || cell.metadata === Number(item.metadata ?? 0))
}

/**
 * Which inventory stacks fill each grid slot for `batch` crafts. Slots that name one item come first, then tags;
 * a tag keeps to the kind of item it took before when it can, so a stick is not made of two woods for no reason.
 */
function assign (cells, inventory, batch, itemName, stackSize) {
  const left = inventory.map(item => (plain(item) ? Number(item.count) : 0))
  const order = [...cells].sort((a, b) => Number(a.cell.tag !== undefined) - Number(b.cell.tag !== undefined))
  const used = []
  const plan = []
  // What the slots of each tag still need together, so that one kind can fill all of them when it is there.
  const pending = new Map()
  for (const { cell } of order) if (cell.tag !== undefined) pending.set(cell.tag, (pending.get(cell.tag) ?? 0) + batch * cell.count)
  for (const { slot, cell } of order) {
    const need = batch * cell.count
    const kinds = []
    inventory.forEach((item, index) => {
      if (!left[index] || !matches(cell, item, itemName)) return
      const kind = kinds.find(entry => sameItem({ ...entry.item, count: 1 }, { ...item, count: 1 }))
      if (kind) { kind.total += left[index]; kind.slots.push(index) } else kinds.push({ item, total: left[index], slots: [index] })
    })
    const usable = kinds.filter(kind => kind.total >= need && need <= (stackSize(itemName(kind.item.network_id)) ?? 64))
    const group = pending.get(cell.tag) ?? need
    const kind = usable.find(entry => used.some(item => sameItem({ ...item, count: 1 }, { ...entry.item, count: 1 }))) ??
      usable.find(entry => entry.total >= group) ?? usable[0]
    if (!kind) return undefined
    if (cell.tag !== undefined) pending.set(cell.tag, group - need)
    used.push(kind.item)
    let wanted = need
    const sources = []
    // Small stacks go first: one that is used up leaves its slot to the output.
    for (const index of [...kind.slots].sort((a, b) => left[a] - left[b])) {
      const take = Math.min(left[index], wanted)
      if (!take) continue
      sources.push({ index, count: take })
      left[index] -= take
      wanted -= take
      if (!wanted) break
    }
    plan.push({ slot, cell, item: kind.item, sources })
  }
  return plan.sort((a, b) => a.slot - b.slot)
}

/** The largest batch up to `wanted` that the inventory can fill, with its plan; a grid slot holds one stack. */
export function batchPlan (recipe, grid, inventory, itemName, stackSize, wanted) {
  const cells = layout(recipe, grid)
  const most = Math.min(wanted, ...cells.map(({ cell }) => Math.floor(64 / cell.count)))
  for (let batch = most; batch >= 1; batch--) {
    const plan = assign(cells, inventory, batch, itemName, stackSize)
    if (plan) return { batch, cells: plan }
  }
  return undefined
}

/** How many of `wanted` crafts the inventory pays for, refilling the grid as the crafting does. */
export function possibleCrafts (recipe, grid, inventory, itemName, stackSize, wanted) {
  const left = [...inventory]
  let crafts = 0
  while (crafts < wanted) {
    const plan = batchPlan(recipe, grid, left, itemName, stackSize, wanted - crafts)
    if (!plan) break
    for (const { sources } of plan.cells) {
      for (const { index, count } of sources) left[index] = { ...left[index], count: Number(left[index].count) - count }
    }
    crafts += plan.batch
  }
  return crafts
}

/** How many crafts make at least `count` of the recipe's item. */
export function craftsFor (recipe, count) {
  return Math.ceil(count / recipe.output.count)
}

/**
 * Pick the recipe for `count` of `item`. Of those that fit the grid, the one the inventory can make most of wins,
 * counting refills of the grid, then the lower priority BDS gave it. `ingredient` names one item the craft must use. `reason` explains an empty choice: no recipe, a 3x3 recipe in the 2x2, or not
 * enough ingredients for even one craft.
 */
export function chooseRecipe (book, item, grid, inventory, itemName, stackSize, count, ingredient) {
  const known = book.get(item) ?? []
  if (!known.length) return { reason: 'no_recipe' }
  const recipes = recipesWith(known, ingredient)
  if (!recipes.length) return { reason: 'not_an_ingredient' }
  const fitting = recipes.filter(recipe => fits(recipe, grid))
  if (!fitting.length) return { reason: 'needs_crafting_table' }
  const ranked = fitting.map(recipe => ({
    recipe, made: possibleCrafts(recipe, grid, inventory, itemName, stackSize, craftsFor(recipe, count)) * recipe.output.count
  })).sort((a, b) => b.made - a.made || a.recipe.priority - b.recipe.priority)
  const [best] = ranked
  if (!best.made) return { reason: 'missing', needs: needs(fitting[0]) }
  return { recipe: best.recipe }
}

/** One craft's ingredients in words a reply can show, such as `planks x2` for any planks. */
export function needs (recipe) {
  const counted = new Map()
  for (const cell of recipe.cells.filter(Boolean)) {
    const name = cell.tag !== undefined ? `any ${cell.tag.replace(/^minecraft:/, '')}` : cell.name.replace(/^minecraft:/, '')
    counted.set(name, (counted.get(name) ?? 0) + cell.count)
  }
  return [...counted].map(([item, count]) => ({ item, count }))
}

/** The request that crafts once from what is in the grid and puts the result in one inventory slot. */
export function craftActions (recipe, grid, requestId, destination, other) {
  const slotName = slot => (slot < 9 ? 'hotbar' : 'inventory')
  return [
    craftRecipeAction(recipe.networkId),
    craftResultsAction([recipe.output]),
    ...grid.map(({ slot, item, count }) => stackAction('consume', stackSlot('crafting_input', slot,
      Number(item.stack_id ?? 0)), undefined, count)),
    stackAction('place', stackSlot('creative_output', CREATED_OUTPUT_SLOT, requestId),
      stackSlot(slotName(destination), destination, filled(other) ? Number(other.stack_id ?? 0) : 0), recipe.output.count)
  ]
}

/** What a crafted item looks like in the ledger until BDS says more. */
export function craftedItem (recipe) {
  const { networkId, count, metadata, blockRuntimeId } = recipe.output
  return { network_id: networkId, count, metadata, has_stack_id: true, block_runtime_id: blockRuntimeId,
    extra: { has_nbt: 0, can_place_on: [], can_destroy: [] } }
}
