// Copyright 2026 amatouhake and Endbot contributors
// SPDX-License-Identifier: Apache-2.0

// Inventory request builders. Container visits and crafting move items with them; swap, drop and hold still use
// ordinary transactions, which renumber stacks, so the two are never mixed while a window is open.

// The crafting grids are slots of one container: the inventory's 2x2 is 28-31 and a crafting table's 3x3 is 32-40.
// Furnace and brewing families are one-slot or bottle runs of the open window, so their request slots keep the
// window's indexes (fuel 1, furnace output 2, bottles 1-3, brewing fuel 4). What a recipe makes appears in slot 50
// of the container the schema calls `creative_output` (the protocol's created output, the one after `cursor`), with
// the request's own ID as its stack ID.
export const CRAFTING_SLOTS = { first: 28, last: 40 }
export const CREATED_OUTPUT_SLOT = 50
const FIRST_SLOT = { crafting_input: CRAFTING_SLOTS.first, creative_output: CREATED_OUTPUT_SLOT }

export function stackSlot (container, slot, stackId) {
  const limits = { hotbar_and_inventory: 35, hotbar: 8, inventory: 35, offhand: 0, armor: 3, cursor: 0,
    container: 53, barrel: 26, shulker: 26, crafting_input: CRAFTING_SLOTS.last, creative_output: CREATED_OUTPUT_SLOT,
    furnace_ingredient: 0, furnace_fuel: 1, furnace_output: 2, blast_furnace_ingredient: 0, smoker_ingredient: 0,
    brewing_input: 0, brewing_result: 3, brewing_fuel: 4 }
  if (!Object.hasOwn(limits, container) || !Number.isInteger(slot) || slot < (FIRST_SLOT[container] ?? 0) ||
      slot > limits[container]) {
    throw new Error('Invalid stack request slot')
  }
  if (!Number.isInteger(stackId) || stackId < -2147483648 || stackId > 2147483647) {
    throw new Error('Invalid stack network ID')
  }
  return { slot_type: { container_id: container, dynamic_container_id: undefined }, slot, stack_id: stackId }
}

export function stackAction (type, source, destination, count) {
  const ids = { take: 0, place: 1, swap: 2, drop: 3, consume: 5 }
  if (!Object.hasOwn(ids, type)) throw new Error('Unsupported stack request action')
  if (type !== 'swap' && (!Number.isInteger(count) || count < 1 || count > 255)) {
    throw new Error('Stack request count must be from 1 to 255')
  }
  // Revalidate rather than allowing arbitrary container names through builders.
  const checked = value => stackSlot(value?.slot_type?.container_id, value?.slot, value?.stack_id)
  return {
    type_id: type,
    legacy_type_id: ids[type], // 1.26.40+ repeats the action type as a byte.
    ...(type === 'swap' ? {} : { count }),
    source: checked(source),
    ...(type === 'drop' ? { randomly: false } : type === 'consume' ? {} : { destination: checked(destination) })
  }
}

const ITEM_NAME = /^minecraft:[a-z0-9_./-]+$/
const int32 = value => Number.isInteger(value) && value >= -2147483648 && value <= 2147483647

// `legacy_type_id` repeats an action's number in an older list, which differs from `type_id` after `create`. BDS 1.26.71
// closes the connection as malformed unless it is 12 and 20 here; the schema does not check it.
/** The first action of a craft: which recipe from `crafting_data`, made once per request. */
export function craftRecipeAction (recipeNetworkId, timesCrafted = 1) {
  if (!Number.isInteger(recipeNetworkId) || recipeNetworkId < 1 || recipeNetworkId > 2147483647) {
    throw new Error('Invalid recipe network ID')
  }
  if (timesCrafted !== 1) throw new Error('A craft request makes one craft')
  return { type_id: 'craft_recipe', legacy_type_id: 12, recipe_network_id: recipeNetworkId, times_crafted: timesCrafted }
}

/** What the craft makes, as vanilla clients still send it after `craft_recipe`. */
export function craftResultsAction (items, timesCrafted = 1) {
  if (timesCrafted !== 1) throw new Error('A craft request makes one craft')
  if (!Array.isArray(items) || items.length !== 1) throw new Error('A craft makes one kind of item')
  const result_items = items.map(({ name, metadata, count, blockRuntimeId }) => {
    if (typeof name !== 'string' || !ITEM_NAME.test(name)) throw new Error('Invalid crafted item name')
    if (!int32(metadata) || !Number.isInteger(count) || count < 1 || count > 64 || !Number.isInteger(blockRuntimeId) ||
        blockRuntimeId < 0 || blockRuntimeId > 0xffffffff) {
      throw new Error('Invalid crafted item')
    }
    // Recipes whose output carries data are not crafted, so the extra data is always empty.
    return { type: 'name', legacy_type: 1, name, metadata, count, block_runtime_id: blockRuntimeId,
      extra: { has_nbt: 0, can_place_on: [], can_destroy: [] } }
  })
  return { type_id: 'results_deprecated', legacy_type_id: 20, result_items, times_crafted: timesCrafted }
}

export function createStackRequest (requestId, actions) {
  if (!Number.isInteger(requestId) || requestId >= 0 || requestId < -2147483648 || requestId % 2 === 0) {
    // BDS disconnects a client that sends an even ID.
    throw new Error('Use a unique negative odd stack request ID')
  }
  if (!Array.isArray(actions) || !actions.length) throw new Error('Stack request needs actions')
  return { requests: [{ request_id: requestId, actions, custom_names: [], cause: -1 }] }
}
