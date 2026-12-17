// Copyright 2026 amatouhake and Endbot contributors
// SPDX-License-Identifier: Apache-2.0

import { createRequire } from 'node:module'

import { EMPTY_ITEM } from './packets.js'
import { sameItem } from './inventory-sync.js'
import { createStackRequest, stackAction, stackSlot } from './stack-requests.js'

const require = createRequire(import.meta.url)

// The stack-request name of each container's slots. Only blocks whose moves were checked against the locked BDS are
// here: a click on any other block would use or place the held item instead.
const CONTAINERS = new Map([
  ...['chest', 'trapped_chest', 'ender_chest', 'hopper', 'dispenser', 'dropper'].map(name => [name, 'container']),
  ['barrel', 'barrel']
])

export function containerSlots (blockName) {
  const name = String(blockName).replace(/^minecraft:/, '')
  if (/^(?:[a-z_]+_)?copper_chest$/.test(name)) return 'container'
  if (/^(?:[a-z_]+_)?shulker_box$/.test(name)) return 'shulker'
  return CONTAINERS.get(name)
}

const OPEN_TIMEOUT_MS = 2000
const RESPONSE_TIMEOUT_MS = 1000
const CLOSE_TIMEOUT_MS = 750
// Opening, every move and closing must end before the control connection does (8 seconds by default).
const VISIT_TIME_MS = 6000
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

export function checkMove (move) {
  if (move === undefined) return
  const { direction, selector, count } = move ?? {}
  if (direction !== 'take' && direction !== 'put') throw new Error('Invalid container move')
  const slot = typeof selector === 'string' && /^[1-9][0-9]?$/.test(selector) && Number(selector) <= 54
  const item = typeof selector === 'string' && /^minecraft:[a-z0-9_./-]+$/.test(selector)
  if (selector !== 'all' && !slot && !item) throw new Error('Invalid container selector')
  if (count !== undefined && (selector === 'all' || !Number.isSafeInteger(count) || count < 1 || count > MAX_MOVE_COUNT)) {
    throw new Error(`Container count must be an integer from 1 to ${MAX_MOVE_COUNT}`)
  }
}

/** Refuse a block or a move no visit can serve; return the stack-request name of the block's slots. */
export function checkVisit (blockName, move) {
  checkMove(move)
  const slots = containerSlots(blockName)
  if (!slots) throw new Error('Not a container Bots can use')
  return slots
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

  constructor ({ send, click, slots, nextRequestId, near, itemName, facts, onInventory, openWindow }) {
    Object.assign(this, { send, click, slots, nextRequestId, near, itemName, facts, onInventory })
    // A window an earlier right-click left open; BDS opens no second one over it.
    this.window = openWindow
    this.container = undefined
    this.player = undefined
  }

  async run (move) {
    const deadline = Date.now() + VISIT_TIME_MS
    try {
      if (this.window) await this.#close()
      this.#check()
      this.container = this.player = undefined
      this.click()
      if (!await this.#until(() => this.window && this.container && this.player, OPEN_TIMEOUT_MS)) {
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
      else if (this.window && window === windowName(this.window.window_id)) this.container = [...packet.input]
    }
    if (name === 'inventory_slot') this.#set(windowName(packet.window_id), packet.slot, packet.item)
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

  #set (window, slot, item) {
    if (window === 'inventory') { if (this.player && slot < PLAYER_SLOTS) this.player[slot] = item } else if (
      this.window && window === windowName(this.window.window_id) && this.container) this.container[slot] = item
  }

  // A response names slots, counts and stack IDs but not the item, which is the one that was moved.
  #accept (response) {
    const { item } = this.#pending
    for (const { slot_type: type, slots } of response.containers ?? []) {
      const player = ['hotbar', 'inventory', 'hotbar_and_inventory'].includes(type.container_id)
      const list = player ? this.player : type.container_id === this.slots ? this.container : undefined
      if (!list) continue
      for (const { slot, count, item_stack_id: stackId } of slots) {
        list[slot] = count ? { ...item, count, has_stack_id: true, stack_id: stackId } : EMPTY_ITEM
        if (player) this.onInventory(slot, list[slot])
      }
    }
  }

  async #move ({ direction, selector, count }, deadline) {
    // Read through the visit each time: BDS sends the contents again while items are already moving.
    const from = () => (direction === 'take' ? this.container : this.player)
    const to = () => (direction === 'take' ? this.player : this.container)
    const last = direction === 'take' ? from().length : PLAYER_SLOTS
    if (/^[0-9]+$/.test(selector) && Number(selector) > last) {
      throw failure(`Container slots are 1 to ${last}`, 'invalid_argument')
    }
    const wanted = index => filled(from()[index]) && (selector === 'all' || selector === String(index + 1) ||
      selector === this.itemName(from()[index].network_id))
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
        const target = this.#destination(item, to(), refused)
        if (!target) { reason = refused.size ? 'refused' : 'full'; break }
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

  // Stacks fill up first, then the first empty slot. Items with their own data are never merged.
  #destination (item, to, refused) {
    const { stackSize } = this.facts(this.itemName(item.network_id))
    if (stackSize > 1 && !item.extra?.has_nbt) {
      const index = to.findIndex((other, slot) => !refused.has(slot) && filled(other) && other.count < stackSize &&
        sameItem({ ...other, count: 1 }, { ...item, count: 1 }))
      if (index >= 0) return { index, space: stackSize - to[index].count }
    }
    const index = to.findIndex((other, slot) => !refused.has(slot) && !filled(other))
    return index < 0 ? undefined : { index, space: Infinity }
  }

  async #place (direction, source, destination, item, other, count) {
    const name = (player, slot) => (player ? slot < 9 ? 'hotbar' : 'inventory' : this.slots)
    const id = this.nextRequestId()
    this.#pending = { id, item }
    this.send('item_stack_request', createStackRequest(id, [stackAction('place',
      stackSlot(name(direction === 'put', source), source, Number(item.stack_id ?? 0)),
      stackSlot(name(direction === 'take', destination), destination, filled(other) ? Number(other.stack_id ?? 0) : 0),
      count)]))
    // Even a canceled visit waits for this answer: BDS may already have moved the items.
    const answered = await this.#until(() => this.#pending.response, RESPONSE_TIMEOUT_MS, true)
    const { response } = this.#pending
    this.#pending = undefined
    if (!answered) throw this.#cancelled ?? failure('The server did not answer the item move', 'timeout')
    return response.status === 'ok'
  }

  #listing () {
    return this.container.flatMap((item, index) => {
      if (!filled(item)) return []
      const name = this.itemName(item.network_id) ?? `unknown:${item.network_id}`
      const { maxDurability: max } = this.facts(name)
      const damage = Number(item.extra?.nbt?.nbt?.value?.Damage?.value ?? 0)
      return [{ slot: String(index + 1), name, count: Number(item.count),
        ...(max ? { durability: { remaining: max - damage, max } } : {}) }]
    })
  }

  async #close () {
    this.closing = true
    this.send('container_close', { window_id: this.window.window_id, window_type: this.window.window_type, server: false })
    await this.#until(() => !this.window, CLOSE_TIMEOUT_MS, true)
    this.window = undefined
    this.closing = false
  }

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
