// Copyright 2026 amatouhake and Endbot contributors
// SPDX-License-Identifier: Apache-2.0

import { createRequire } from 'node:module'

import { EMPTY_ITEM } from './packets.js'
import { sameItem } from './inventory-sync.js'
import { batchPlan, chooseRecipe, craftActions, craftedItem, craftsFor, smeltsIn } from './crafting.js'
import { createStackRequest, CREATED_OUTPUT_SLOT, stackAction, stackSlot } from './stack-requests.js'

const require = createRequire(import.meta.url)

// The stack-request layout of each container. Ordinary containers number every slot in one container type. Furnaces
// and brewing stands name each slot family separately, but the slot number stays the whole window's slot index. A
// click on any other block would use or place the held item.
const CONTAINERS = new Map([
  ...['chest', 'trapped_chest', 'ender_chest', 'hopper', 'dispenser', 'dropper'].map(name => [name, 'container']),
  ['barrel', 'barrel']
])

const furnaceLayout = (family, ingredient, windowType) => ({
  kind: 'furnace', family, windowType, size: 3, takeAll: [2],
  parts: [
    { label: 'input', logical: 0, container: ingredient, slot: 0 },
    { label: 'fuel', logical: 1, container: 'furnace_fuel', slot: 1 },
    { label: 'output', logical: 2, container: 'furnace_output', slot: 2 }
  ]
})
const FURNACE = furnaceLayout('furnace', 'furnace_ingredient', 'furnace')
const BLAST_FURNACE = furnaceLayout('blast_furnace', 'blast_furnace_ingredient', 'blast_furnace')
const SMOKER = furnaceLayout('smoker', 'smoker_ingredient', 'smoker')
const BREWING = {
  kind: 'brewing', windowType: 'brewing_stand', size: 5, takeAll: [1, 2, 3],
  parts: [
    { label: 'ingredient', logical: 0, container: 'brewing_input', slot: 0 },
    { label: 'bottle 1', logical: 1, container: 'brewing_result', slot: 1 },
    { label: 'bottle 2', logical: 2, container: 'brewing_result', slot: 2 },
    { label: 'bottle 3', logical: 3, container: 'brewing_result', slot: 3 },
    { label: 'fuel', logical: 4, container: 'brewing_fuel', slot: 4 }
  ]
}
const SPECIAL_CONTAINERS = new Map([
  ['furnace', FURNACE], ['lit_furnace', FURNACE],
  ['blast_furnace', BLAST_FURNACE], ['lit_blast_furnace', BLAST_FURNACE],
  ['smoker', SMOKER], ['lit_smoker', SMOKER], ['brewing_stand', BREWING]
])

/** The container's slot layout, or undefined for a block Bots do not open. */
export function containerLayout (blockName) {
  const name = String(blockName).replace(/^minecraft:/, '')
  if (/^(?:[a-z_]+_)?copper_chest$/.test(name)) return { kind: 'flat', container: 'container' }
  if (/^(?:[a-z_]+_)?shulker_box$/.test(name)) return { kind: 'flat', container: 'shulker' }
  const flat = CONTAINERS.get(name)
  return flat ? { kind: 'flat', container: flat } : SPECIAL_CONTAINERS.get(name)
}

const OPEN_TIMEOUT_MS = 2000
const RESPONSE_TIMEOUT_MS = 1000
const CLOSE_TIMEOUT_MS = 750
// The whole visit must end before the control connection does (8 seconds by default). After VISIT_TIME_MS nothing new
// is moved or crafted, and only a crafting grid is still emptied; after REQUEST_TIME_MS no request is waited for; the
// window has closed by END_TIME_MS.
const VISIT_TIME_MS = 6000
const REQUEST_TIME_MS = 7000
const END_TIME_MS = 7500
export const MAX_MOVE_COUNT = 54 * 64
const PLAYER_SLOTS = 36

const failure = (message, code) => Object.assign(new Error(message), { code })
const filled = item => Number(item?.network_id ?? 0) !== 0 && Number(item.count) > 0
const windowName = id => (id === 0 ? 'inventory' : id === 'first' ? 1 : id === 'last' ? 100 : id)

/** Item facts the protocol does not carry, from the data of the locked game version. */
export function itemFacts (version) {
  let items = {}
  try { items = require('minecraft-data')(`bedrock_${version}`)?.itemsByName ?? {} } catch {}
  return identifier => {
    const entry = items[String(identifier).replace(/^minecraft:/, '')]
    return { stackSize: entry?.stackSize, maxDurability: entry?.maxDurability }
  }
}

// Vanilla Bedrock furnace fuels at the locked game version, condensed by item family; minecraft-data has no Bedrock
// fuel list. These are the fuelDuration entries of stirante/minecraft-item-db, checked against the locked registry.
const FUEL_WOODS = ['acacia', 'birch', 'cherry', 'dark_oak', 'jungle', 'mangrove', 'oak', 'pale_oak', 'poplar', 'spruce']
const FUEL_WOOD_PARTS = ['log', 'wood', 'planks', 'slab', 'stairs', 'fence', 'fence_gate', 'door', 'trapdoor', 'button',
  'pressure_plate', 'sign', 'hanging_sign', 'shelf', 'sapling', 'boat', 'chest_boat']
const OAK_FUEL_NAMES = { button: 'wooden_button', door: 'wooden_door', fence_gate: 'fence_gate',
  pressure_plate: 'wooden_pressure_plate', trapdoor: 'trapdoor' }
const BAMBOO_FUEL_PARTS = ['block', 'button', 'chest_raft', 'door', 'fence', 'fence_gate', 'hanging_sign', 'mosaic',
  'mosaic_slab', 'mosaic_stairs', 'planks', 'pressure_plate', 'raft', 'shelf', 'sign', 'slab', 'stairs', 'trapdoor']
const SIMPLE_FUELS = ['azalea', 'banner', 'barrel', 'blaze_rod', 'bookshelf', 'bow', 'bowl', 'cartography_table',
  'charcoal', 'chest', 'chiseled_bookshelf', 'coal', 'coal_block', 'composter', 'crafting_table', 'crossbow',
  'daylight_detector', 'deadbush', 'dried_kelp_block', 'fishing_rod', 'fletching_table', 'flowering_azalea', 'jukebox',
  'ladder', 'lava_bucket', 'leaf_litter', 'lectern', 'loom', 'mangrove_roots', 'noteblock', 'scaffolding',
  'short_dry_grass', 'smithing_table', 'stick', 'tall_dry_grass', 'trapped_chest', 'wooden_axe', 'wooden_hoe',
  'wooden_pickaxe', 'wooden_shovel', 'wooden_spear', 'wooden_sword']
const CUSHION_COLORS = ['black', 'blue', 'brown', 'cyan', 'gray', 'green', 'light_blue', 'light_gray', 'lime', 'magenta',
  'orange', 'pink', 'purple', 'red', 'white', 'yellow']
export const FUEL_ITEMS = new Set(SIMPLE_FUELS.map(name => `minecraft:${name}`))
for (const wood of FUEL_WOODS) {
  for (const part of FUEL_WOOD_PARTS) {
    const name = wood === 'mangrove' && part === 'sapling' ? 'mangrove_propagule'
      : wood === 'oak' && OAK_FUEL_NAMES[part] ? OAK_FUEL_NAMES[part] : `${wood}_${part}`
    FUEL_ITEMS.add(`minecraft:${name}`)
  }
  FUEL_ITEMS.add(`minecraft:stripped_${wood}_log`).add(`minecraft:stripped_${wood}_wood`)
}
FUEL_ITEMS.add('minecraft:bamboo').add('minecraft:stripped_bamboo_block')
for (const part of BAMBOO_FUEL_PARTS) FUEL_ITEMS.add(`minecraft:bamboo_${part}`)
for (const color of CUSHION_COLORS) FUEL_ITEMS.add(`minecraft:${color}_cushion`)

export function isFuel (name) {
  return FUEL_ITEMS.has(String(name).startsWith('minecraft:') ? String(name) : `minecraft:${name}`)
}

const BOTTLE_ITEMS = new Set(['minecraft:potion', 'minecraft:splash_potion', 'minecraft:lingering_potion',
  'minecraft:glass_bottle'])

/** Which logical slots a routed `put` may use, or the fixed refusal the item gets. */
export function putRoute (layout, name, metadata, smelting, forceFuel = false, forceInput = false) {
  if (layout?.kind === 'furnace') {
    const fuel = isFuel(name)
    const smelts = smeltsIn(smelting, layout.family, name, metadata)
    if (forceInput) return smelts ? { slots: [0] } : { error: 'The item does not smelt in this block' }
    if (forceFuel) return fuel ? { slots: [1] } : { error: 'The item is not a fuel' }
    if (smelts) return { slots: [0] }
    return fuel ? { slots: [1] } : { error: 'The item neither smelts in this block nor burns as fuel' }
  }
  if (layout?.kind === 'brewing') {
    if (forceFuel) {
      return name === 'minecraft:blaze_powder' ? { slots: [4] }
        : { error: 'Only blaze_powder can go into brewing stand fuel' }
    }
    if (name === 'minecraft:blaze_powder') return { slots: [4] }
    if (BOTTLE_ITEMS.has(name)) return { slots: [1, 2, 3], merge: false, space: 1 }
    return { slots: [0] }
  }
  return {}
}

export function checkMove (move) {
  if (move === undefined) return
  const { direction, selector, count, fuel, input } = move ?? {}
  if (direction !== 'take' && direction !== 'put') throw new Error('Invalid container move')
  const slot = typeof selector === 'string' && /^[1-9][0-9]?$/.test(selector) && Number(selector) <= 54
  const item = typeof selector === 'string' && /^minecraft:[a-z0-9_./-]+$/.test(selector)
  if (selector !== 'all' && !slot && !item) throw new Error('Invalid container selector')
  if (count !== undefined && (selector === 'all' || !Number.isSafeInteger(count) || count < 1 || count > MAX_MOVE_COUNT)) {
    throw new Error(`Container count must be an integer from 1 to ${MAX_MOVE_COUNT}`)
  }
  if (fuel !== undefined && (direction !== 'put' || fuel !== true)) throw new Error('Invalid container move')
  if (input !== undefined && (direction !== 'put' || input !== true)) throw new Error('Invalid container move')
  if (fuel === true && input === true) throw new Error('Invalid container move')
}

/** Refuse a block or a move no visit can serve; return the block's slot layout. */
export function checkVisit (blockName, move) {
  checkMove(move)
  const layout = containerLayout(blockName)
  if (!layout) throw new Error('Not a container Bots can use')
  if (move?.direction !== 'put') return layout
  if (move.fuel && layout.kind === 'flat') throw new Error('This container has no fuel slot')
  if (move.input && layout.kind !== 'furnace') throw new Error('This container has no input slot')
  if (layout.kind !== 'flat' && move.selector === 'all') throw new Error('put all is not meaningful in this container')
  if (layout.kind !== 'flat' && move.fuel && /^minecraft:/.test(move.selector)) {
    const route = putRoute(layout, move.selector, 0, undefined, true)
    if (route.error) throw new Error(route.error)
  }
  return layout
}

/**
 * One visit to a container: click it, read what BDS sends, move items, close it.
 *
 * The slots here are a ledger of their own. The session's inventory cache drops native stack IDs whenever the plugin
 * observation or a legacy transaction changes a slot, and a stack request with an old ID is refused; opening a window
 * makes BDS send every stack again, so the ledger starts from that and follows native packets only.
 */
export class ContainerVisit {
  #waiters = new Set()
  #cancelled
  #pending

  // `craft`, when given, makes this a crafting visit: `slots` is then `crafting_input` and `craft` holds the recipes,
  // the grid, the item and how many. `resync` asks BDS for the inventory again.
  constructor ({ send, click, slots, nextRequestId, near, itemName, facts, onInventory, openWindow, craft, resync, smelting }) {
    Object.assign(this, { send, click, nextRequestId, near, itemName, facts, onInventory, craft, resync, smelting })
    this.layout = typeof slots === 'string' ? { kind: 'flat', container: slots } : slots
    // A window an earlier right-click left open; BDS opens no second one over it.
    this.window = openWindow
    this.container = undefined
    this.player = undefined
  }

  // A refusal known from the selector is answered before the container is clicked. Slot selectors are read only
  // after the window opens, because only then does the ledger know which item they hold.
  #validatePut (move) {
    if (move?.direction !== 'put' || this.layout.kind === 'flat' || !/^minecraft:/.test(move.selector)) return
    if (this.layout.kind === 'furnace' && !move.fuel && !this.smelting) {
      throw failure('The server has not sent its recipes', 'blocked')
    }
    const route = putRoute(this.layout, move.selector, undefined, this.smelting, move.fuel === true,
      move.input === true)
    if (route.error) throw failure(route.error, 'invalid_argument')
  }

  #logical (container, slot) {
    if (this.layout.kind === 'flat') return container === undefined || container === this.layout.container ? slot : undefined
    // Slot updates and request responses use the whole window's slot index even when their container name is one family.
    if (container === undefined) return this.layout.parts.find(part => part.slot === slot)?.logical
    return this.layout.parts.find(part => part.container === container && part.slot === slot)?.logical
  }

  #position (player, index) {
    if (player) return { container: index < 9 ? 'hotbar' : 'inventory', slot: index }
    if (this.layout.kind === 'flat') return { container: this.layout.container, slot: index }
    const part = this.layout.parts[index]
    return { container: part.container, slot: part.slot }
  }

  #receiveContent (packet) {
    // Content packets restate the whole open window and address it from slot zero, whatever family name they carry.
    if (this.layout.kind === 'flat') {
      this.container = [...packet.input]
      return
    }
    this.container = Array.from({ length: this.layout.size }, (_, slot) => packet.input[slot] ?? EMPTY_ITEM)
  }

  #containerReady () {
    return this.container !== undefined
  }

  async run (move) {
    this.began = Date.now()
    const deadline = this.began + VISIT_TIME_MS
    try {
      this.#check()
      this.#validatePut(move)
      if (this.window) await this.#close()
      this.container = this.player = undefined
      this.click()
      if (this.craft) return await this.#craftVisit(deadline)
      if (!await this.#until(() => this.window && this.#containerReady() && this.player, OPEN_TIMEOUT_MS)) {
        throw failure('The container did not open', 'blocked')
      }
      if (this.layout.windowType && this.window.window_type !== this.layout.windowType) {
        throw failure('The container did not open', 'blocked')
      }
      const result = move ? await this.#move(move, deadline) : {}
      return { ...result, windowType: this.window?.window_type, size: this.container.length, slots: this.#listing() }
    } finally {
      if (this.window) await this.#close().catch(() => {})
    }
  }

  cancel (message, code = 'canceled') {
    this.#cancelled ??= failure(message, code)
    this.#wake()
  }

  handle (name, packet) {
    if (name === 'container_open') this.window = packet
    if (name === 'container_close' && this.window &&
        windowName(packet.window_id) === windowName(this.window.window_id)) {
      this.window = undefined
      if (!this.closing && this.container) this.cancel('The container was closed')
    }
    if (name === 'inventory_content') {
      const window = windowName(packet.window_id)
      if (window === 'inventory') this.player = [...packet.input]
      // A crafting grid is followed through the responses alone.
      else if (this.window && !this.craft && window === windowName(this.window.window_id)) this.#receiveContent(packet)
    }
    if (name === 'inventory_slot') {
      this.#set(windowName(packet.window_id), packet.slot, packet.item, packet.container?.container_id)
    }
    if (name === 'inventory_transaction') {
      for (const action of packet.transaction?.actions ?? []) {
        if (action.source_type === 'container') this.#set(windowName(action.window_id), action.slot, action.new_item)
      }
    }
    if (name === 'item_stack_response') {
      const response = packet.responses.find(entry => entry.request_id === this.#pending?.id)
      if (response) {
        this.#pending.response = response
        if (response.status === 'ok') this.#accept(response)
      }
    }
    this.#wake()
  }

  #set (window, slot, item, type = undefined) {
    if (window === 'inventory') {
      if (this.player && slot < PLAYER_SLOTS) this.player[slot] = item
    } else if (this.window && !this.craft && window === windowName(this.window.window_id) && this.container) {
      const index = type === undefined ? slot : this.#logical(type, slot)
      if (index !== undefined && index < this.container.length) this.container[index] = item
    }
  }

  // A response names slots, counts and stack IDs but not the item: a slot that held one keeps it, and one that was
  // empty now holds the item the request moved or made.
  #accept (response) {
    const { item } = this.#pending
    for (const { slot_type: type, slots } of response.containers ?? []) {
      const player = ['hotbar', 'inventory', 'hotbar_and_inventory'].includes(type.container_id)
      const known = this.layout.kind === 'flat' ? type.container_id === this.layout.container
        : this.layout.parts.some(part => part.container === type.container_id)
      if (!player && !known) continue
      for (const { slot, count, item_stack_id: stackId } of slots) {
        const index = player ? slot : this.#logical(type.container_id, slot)
        if (index === undefined) continue
        const list = player ? this.player : this.container
        const kept = filled(list[index]) ? list[index] : item
        list[index] = count ? { ...kept, count, has_stack_id: true, stack_id: stackId } : EMPTY_ITEM
        if (player) this.onInventory(index, list[index])
      }
    }
  }

  async #move ({ direction, selector, count, fuel, input }, deadline) {
    // Read through the visit each time: BDS sends the contents again while items are already moving.
    const from = () => (direction === 'take' ? this.container : this.player)
    const to = () => (direction === 'take' ? this.player : this.container)
    const last = direction === 'take' ? from().length : PLAYER_SLOTS
    if (/^[0-9]+$/.test(selector) && Number(selector) > last) {
      throw failure(`Container slots are 1 to ${last}`, 'invalid_argument')
    }
    const outputOnly = direction === 'take' && selector === 'all' && this.layout.takeAll !== undefined
    const wanted = index => filled(from()[index]) && (!outputOnly || this.layout.takeAll.includes(index)) &&
      (selector === 'all' || selector === String(index + 1) || selector === this.itemName(from()[index].network_id))
    const sources = Array.from({ length: last }, (_, index) => index).filter(wanted)
    const available = sources.reduce((total, index) => total + Number(from()[index].count), 0)
    const moved = new Map()
    let left = count ?? Infinity
    let reason
    for (const source of sources) {
      // Slots BDS refused this stack, so that each is tried once.
      const refused = new Set()
      while (left > 0 && wanted(source)) {
        if (Date.now() >= deadline) { reason = 'time'; break }
        const ended = this.#cancelled ?? (this.near() ? undefined
          : failure('The Bot moved away from the container', 'out_of_reach'))
        if (ended) { if (!moved.size) throw ended; reason = 'interrupted'; break }
        const item = from()[source]
        let route = {}
        if (direction === 'put' && this.layout.kind !== 'flat') {
          if (this.layout.kind === 'furnace' && !fuel && !this.smelting) {
            if (!moved.size) throw failure('The server has not sent its recipes', 'blocked')
            reason = 'interrupted'
            break
          }
          const name = this.itemName(item.network_id) ?? `unknown:${item.network_id}`
          route = putRoute(this.layout, name, item.metadata ?? 0, this.smelting, fuel === true, input === true)
          if (route.error) {
            if (!moved.size) throw failure(route.error, 'invalid_argument')
            reason = 'refused'
            break
          }
        }
        const target = this.#destination(item, to(), refused, 1, route.slots, route.merge !== false, route.space)
        // A routed put has one place to go: say so when that slot is full or holds something else.
        if (!target) { reason = refused.size ? 'refused' : route.slots ? 'slot' : 'full'; break }
        const amount = Math.min(Number(item.count), target.space, left)
        const name = this.itemName(item.network_id) ?? `unknown:${item.network_id}`
        let accepted
        try {
          accepted = await this.#place(direction, source, target.index, item, to()[target.index], amount)
        } catch (error) {
          // What already moved stays moved, so only a visit that moved nothing is an error.
          if (!moved.size) throw error
          reason = 'interrupted'
          break
        }
        if (!accepted) { refused.add(target.index); if (refused.size > 2) { reason = 'refused'; break } else continue }
        moved.set(name, (moved.get(name) ?? 0) + amount)
        left -= amount
      }
      if (reason === 'time' || reason === 'interrupted' || left <= 0) break
    }
    // A stack that stayed does not matter once others made up the count.
    if (left <= 0) reason = undefined
    return { available, moved: [...moved].map(([item, total]) => ({ item, count: total })),
      movedCount: [...moved.values()].reduce((total, value) => total + value, 0), ...(reason && { reason }) }
  }

  // Stacks fill up first, then the first empty slot. Items with their own data are never merged. `need` skips stacks
  // with less room than that, for a crafted output that cannot be split. Routed containers give the logical slots the
  // item may use; bottle slots do not merge and hold one bottle each.
  #destination (item, to, refused, need = 1, candidates = undefined, merge = true, emptySpace = Infinity) {
    const { stackSize } = this.facts(this.itemName(item.network_id))
    const allowed = slot => candidates === undefined || candidates.includes(slot)
    if (merge && stackSize > 1 && !item.extra?.has_nbt) {
      const index = to.findIndex((other, slot) => allowed(slot) && !refused.has(slot) && filled(other) &&
        stackSize - other.count >= need && sameItem({ ...other, count: 1 }, { ...item, count: 1 }))
      if (index >= 0) return { index, space: stackSize - to[index].count }
    }
    const index = to.findIndex((other, slot) => allowed(slot) && !refused.has(slot) && !filled(other))
    return index < 0 ? undefined : { index, space: emptySpace }
  }

  async #place (direction, source, destination, item, other, count) {
    const from = this.#position(direction === 'put', source)
    const to = this.#position(direction === 'take', destination)
    return this.#request(() => [stackAction('place',
      stackSlot(from.container, from.slot, Number(item.stack_id ?? 0)),
      stackSlot(to.container, to.slot, filled(other) ? Number(other.stack_id ?? 0) : 0),
      count)], item)
  }

  // One request in flight: build its actions with its ID (a craft's output is named by it), send, wait for BDS.
  async #request (actions, item) {
    const id = this.nextRequestId()
    const request = createStackRequest(id, actions(id))
    this.#pending = { id, item }
    this.send('item_stack_request', request)
    // Even a canceled visit waits for this answer: BDS may already have moved the items.
    const answered = await this.#until(() => this.#pending.response,
      Math.min(RESPONSE_TIMEOUT_MS, this.#left(REQUEST_TIME_MS)), true)
    const { response } = this.#pending
    this.#pending = undefined
    if (!answered) throw this.#cancelled ?? failure('The server did not answer the item move', 'timeout')
    return response.status === 'ok'
  }

  // Open the grid, choose the recipe from what the inventory holds now, and craft one at a time until the count is
  // made or something runs out. Whatever is left in the grid goes back before the window closes.
  async #craftVisit (deadline) {
    const { book, grid, item, count, ingredient } = this.craft
    const kind = grid.windowType === 'inventory' ? 'inventory' : 'crafting table'
    if (!await this.#until(() => this.window, OPEN_TIMEOUT_MS)) throw failure(`The ${kind} did not open`, 'blocked')
    if (this.window.window_type !== grid.windowType) throw failure(`The ${kind} did not open`, 'blocked')
    // Opening a block's window makes BDS send the inventory with its stack IDs; opening the Bot's own does not, so it
    // is asked for.
    if (kind === 'inventory') this.resync()
    if (!await this.#until(() => this.player, OPEN_TIMEOUT_MS)) {
      throw failure('The server did not send the inventory', 'blocked')
    }
    this.container = Array.from({ length: CREATED_OUTPUT_SLOT + 1 }, () => EMPTY_ITEM)
    const stackSize = name => this.facts(name).stackSize
    const chosen = chooseRecipe(book, item, grid, this.player, this.itemName, stackSize, count, ingredient)
    if (!chosen.recipe) {
      return { item, wanted: count, made: 0, crafts: 0, reason: chosen.reason, ...(chosen.needs && { needs: chosen.needs }) }
    }
    const { recipe } = chosen
    const crafts = craftsFor(recipe, count)
    const result = { recipe: recipe.id, item, wanted: count, made: 0, crafts: 0 }
    try {
      result.reason = await this.#craftBatches(recipe, grid, crafts, deadline, result)
    } finally {
      // Ingredients left in the grid go back now; BDS would otherwise return or drop them when the window closes.
      result.returned = await this.#clearGrid().catch(() => false)
    }
    if (result.crafts >= crafts) delete result.reason
    return result
  }

  async #craftBatches (recipe, grid, crafts, deadline, result) {
    const output = craftedItem(recipe)
    while (result.crafts < crafts) {
      const { plan, reason } = this.#batch(recipe, grid, output, crafts - result.crafts)
      if (!plan) return reason
      for (const cell of plan.cells) {
        for (const { index, count } of cell.sources) {
          const ended = this.#ended(deadline, result)
          if (ended) return ended
          const source = this.player[index]
          const placed = await this.#placeInGrid(index, cell.slot, source, count)
          if (!placed) return 'refused'
        }
      }
      for (let made = 0; made < plan.batch; made++) {
        const ended = this.#ended(deadline, result)
        if (ended) return ended
        const cells = plan.cells.map(({ slot, cell }) => ({ slot, item: this.container[slot], count: cell.count }))
        if (cells.some(({ item, count }) => !filled(item) || Number(item.count) < count)) return 'refused'
        const target = this.#destination(output, this.player, new Set(), recipe.output.count)
        if (!target) return 'full'
        // The output must not take the room that the ingredients left in the grid need to go back.
        const after = this.player.map((entry, index) => (index === target.index
          ? { ...output, count: Number(filled(entry) ? entry.count : 0) + recipe.output.count } : entry))
        const leftovers = cells.flatMap(({ item, count }) => (Number(item.count) > count
          ? [{ ...item, count: Number(item.count) - count }] : []))
        if (!this.#roomFor(leftovers, after)) return 'full'
        const other = this.player[target.index]
        let accepted
        try {
          accepted = await this.#request(id => craftActions(recipe, cells, id, target.index, other), output)
        } catch (error) {
          if (!result.crafts) throw error
          return 'interrupted'
        }
        if (!accepted) return 'refused'
        result.crafts += 1
        result.made += recipe.output.count
      }
    }
  }

  // The largest batch whose first craft leaves room for both the output and what stays in the grid. A smaller batch
  // can use up a small stack of another kind, which frees a slot that a larger one would not.
  #batch (recipe, grid, output, wanted) {
    const stackSize = name => this.facts(name).stackSize
    let reason = 'missing'
    for (let limit = wanted; limit >= 1;) {
      const plan = batchPlan(recipe, grid, this.player, this.itemName, stackSize, limit)
      if (!plan) break
      if (this.#firstCraftFits(recipe, output, plan)) return { plan }
      reason = 'full'
      limit = plan.batch - 1
    }
    return { reason }
  }

  #firstCraftFits (recipe, output, plan) {
    const left = [...this.player]
    const leftovers = []
    for (const { cell, sources } of plan.cells) {
      for (const { index, count } of sources) {
        const rest = Number(left[index].count) - count
        left[index] = rest > 0 ? { ...left[index], count: rest } : { network_id: 0, count: 0 }
      }
      const rest = (plan.batch - 1) * cell.count
      if (rest > 0) leftovers.push({ ...this.player[sources[0].index], count: rest })
    }
    const target = this.#destination(output, left, new Set(), recipe.output.count)
    if (!target) return false
    left[target.index] = { ...output, count: Number(filled(left[target.index]) ? left[target.index].count : 0) + recipe.output.count }
    return this.#roomFor(leftovers, left)
  }

  // Whether every item fits into the slots, merging into stacks first as #clearGrid moves them.
  #roomFor (items, slots) {
    const left = [...slots]
    for (const item of items) {
      let count = Number(item.count)
      while (count > 0) {
        const target = this.#destination(item, left, new Set())
        if (!target) return false
        const moved = Math.min(count, target.space)
        left[target.index] = { ...item, count: Number(filled(left[target.index]) ? left[target.index].count : 0) + moved }
        count -= moved
      }
    }
    return true
  }

  #ended (deadline, result) {
    if (Date.now() >= deadline) return 'time'
    const ended = this.#cancelled ?? (this.near() ? undefined : failure('The Bot moved away from the crafting table', 'out_of_reach'))
    if (!ended) return undefined
    if (!result.crafts) throw ended
    return 'interrupted'
  }

  async #placeInGrid (from, slot, item, count) {
    const other = this.container[slot]
    return this.#request(() => [stackAction('place',
      stackSlot(from < 9 ? 'hotbar' : 'inventory', from, Number(item.stack_id ?? 0)),
      stackSlot('crafting_input', slot, filled(other) ? Number(other.stack_id ?? 0) : 0), count)], item)
  }

  // True when the grid is empty afterwards. A stack may need two slots when the first one fills.
  async #clearGrid () {
    if (this.#cancelled || !this.window) return !this.container.some(filled)
    for (let slot = 0; slot < this.container.length; slot++) {
      for (let tries = 0; tries < 3 && filled(this.container[slot]); tries++) {
        // BDS returns or drops what is left when the window closes.
        if (this.#left(REQUEST_TIME_MS) === 0) return false
        const item = this.container[slot]
        const target = this.#destination(item, this.player, new Set())
        if (!target) return false
        const other = this.player[target.index]
        const moved = await this.#request(() => [stackAction('place',
          stackSlot('crafting_input', slot, Number(item.stack_id ?? 0)),
          stackSlot(target.index < 9 ? 'hotbar' : 'inventory', target.index, filled(other) ? Number(other.stack_id ?? 0) : 0),
          Math.min(Number(item.count), target.space))], item)
        if (!moved) return false
      }
    }
    return !this.container.some(filled)
  }

  #listing () {
    return this.container.flatMap((item, index) => {
      const label = this.layout.parts?.[index]?.label
      if (!filled(item)) return label === undefined ? [] : [{ slot: String(index + 1), label }]
      const name = this.itemName(item.network_id) ?? `unknown:${item.network_id}`
      const { maxDurability: max } = this.facts(name)
      const damage = Number(item.extra?.nbt?.nbt?.value?.Damage?.value ?? 0)
      return [{ slot: String(index + 1), ...(label === undefined ? {} : { label }), name, count: Number(item.count),
        ...(max ? { durability: { remaining: max - damage, max } } : {}) }]
    })
  }

  async #close () {
    this.closing = true
    this.send('container_close', { window_id: this.window.window_id, window_type: this.window.window_type, server: false })
    await this.#until(() => !this.window, Math.min(CLOSE_TIMEOUT_MS, this.#left(END_TIME_MS)), true)
    this.window = undefined
    this.closing = false
  }

  /** Milliseconds until that point of the visit, never negative. */
  #left (time) { return Math.max(0, this.began + time - Date.now()) }

  #check () { if (this.#cancelled) throw this.#cancelled }

  #wake () { for (const waiter of [...this.#waiters]) waiter() }

  #until (done, milliseconds, always = false) {
    return new Promise((resolve, reject) => {
      const finish = settle => { clearTimeout(timer); this.#waiters.delete(check); settle() }
      const check = () => {
        if (this.#cancelled && !always) finish(() => reject(this.#cancelled))
        else if (done()) finish(() => resolve(true))
      }
      const timer = setTimeout(() => finish(() => resolve(false)), milliseconds)
      this.#waiters.add(check)
      check()
    })
  }
}
