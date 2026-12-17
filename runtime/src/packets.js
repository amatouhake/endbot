// Copyright 2026 amatouhake and Endbot contributors
// SPDX-License-Identifier: Apache-2.0

export const EMPTY_ITEM = { network_id: 0, count: 0, metadata: 0, has_stack_id: false, block_runtime_id: 0 }

export function hasUsableHeldItem (item) {
  return item != null && Number(item.network_id) !== 0
}

// The look a server packet gives the Bot. A plugin can teleport a player with
// any pitch, and BDS sends one outside ±90 on to the Bot. A look no client can
// hold must not end the runtime: the pitch is held to ±90.
export function serverRotation (packet) {
  const yaw = packet?.yaw ?? packet?.rotation?.z
  const pitch = packet?.pitch ?? packet?.rotation?.x
  if (!Number.isFinite(yaw) || !Number.isFinite(pitch)) return undefined
  return { yaw, pitch: Math.max(-90, Math.min(90, pitch)) }
}

export function addJumpInputFlags (inputData, { started, airborne }) {
  if (started) inputData.push('jump_down', 'start_jumping')
  if (airborne) inputData.push('jumping')
}

export function addToggleInputFlags (inputData, state) {
  if (state.sprint) inputData.push('sprinting')
  // Cooked `_down` flags are held state ("key is down now"), not one-tick
  // edges: the server derives press/release by diffing consecutive ticks.
  // Sustained sneak therefore asserts `sneak_down` on every tick while
  // held, exactly like vanilla holding the sneak key. Sending the edge
  // once produced a single crouch tick and then stood back up. Raw flags
  // mirror the same sequence: pressed+current on the press tick, current
  // while held, released on release.
  if (state.sneak) inputData.push('sneaking', 'sneak_down', 'sneak_current_raw')
  const names = {
    start_sprint: 'start_sprinting',
    stop_sprint: 'stop_sprinting',
    start_sneak: 'start_sneaking',
    stop_sneak: 'stop_sneaking'
  }
  for (const transition of state.transitions) {
    // Transitions fire once, so press/release markers are sent only on
    // their own tick, never repeated while held.
    if (transition === 'start_sneak') inputData.push('sneak_pressed_raw')
    if (transition === 'stop_sneak') inputData.push('sneak_released_raw')
    inputData.push(names[transition])
  }
}

export function createUseTransaction ({ hotbarSlot, heldItem, position, triggerType = 'player_input' }) {
  return {
    transaction: {
      legacy: { legacy_request_id: 0 },
      transaction_type: 'item_use',
      actions: [],
      transaction_data: {
        action_type: 'click_air',
        trigger_type: triggerType,
        block_position: {
          x: Math.floor(position.x),
          y: Math.floor(position.y),
          z: Math.floor(position.z)
        },
        face: 255,
        hotbar_slot: hotbarSlot,
        hand: 'main_hand',
        held_item: heldItem,
        player_pos: { ...position },
        click_pos: { x: 0, y: 0, z: 0 },
        block_runtime_id: 0,
        client_prediction: 'success',
        client_cooldown_state: 'off'
      }
    }
  }
}

export function createUseInput (options) {
  const transaction = createUseTransaction(options).transaction
  return { legacy: transaction.legacy, actions: transaction.actions, data: transaction.transaction_data }
}

export function createBlockInteractionInput ({ hotbarSlot, heldItem, position, blockPosition, blockRuntimeId, face }) {
  const click = { x: 0.5, y: 0.5, z: 0.5 }
  if (face === 0) click.y = 0
  if (face === 1) click.y = 1
  if (face === 2) click.z = 0
  if (face === 3) click.z = 1
  if (face === 4) click.x = 0
  if (face === 5) click.x = 1
  return {
    legacy: { legacy_request_id: 0 },
    actions: [],
    data: {
      action_type: 'click_block',
      trigger_type: 'player_input',
      block_position: { x: blockPosition[0], y: blockPosition[1], z: blockPosition[2] },
      face,
      hotbar_slot: hotbarSlot,
      hand: 'main_hand',
      held_item: heldItem,
      player_pos: { ...position },
      click_pos: click,
      block_runtime_id: blockRuntimeId,
      client_prediction: 'success',
      client_cooldown_state: 'off'
    }
  }
}

export function createBlockInteractionAction ({ runtimeEntityId, blockPosition, face, action }) {
  return {
    runtime_entity_id: runtimeEntityId,
    action,
    position: { x: blockPosition[0], y: blockPosition[1], z: blockPosition[2] },
    result_position: { x: blockPosition[0], y: blockPosition[1], z: blockPosition[2] },
    face
  }
}

export function createMiningAction (action, blockPosition, face) {
  return { action, position: { x: blockPosition[0], y: blockPosition[1], z: blockPosition[2] }, face }
}

function withCount (item, count) {
  return count === 0 ? EMPTY_ITEM : { ...item, count }
}

export function createSwapTransaction ({ a, b, itemA = EMPTY_ITEM, itemB = EMPTY_ITEM }) {
  if (![a, b].every(slot => Number.isSafeInteger(slot) && slot >= 0 && slot < 36)) throw new Error('Inventory slots must be from 1 to 36')
  if (a === b) throw new Error('Swap requires two different slots')
  if (!hasUsableHeldItem(itemA) && !hasUsableHeldItem(itemB)) throw new Error('Both inventory slots are empty')
  const legacy = item => {
    if (!hasUsableHeldItem(item)) return EMPTY_ITEM
    const copy = { ...item, has_stack_id: false }
    delete copy.stack_id
    return copy
  }
  const first = legacy(itemA); const second = legacy(itemB)
  return { transaction: { legacy: { legacy_request_id: 0 }, transaction_type: 'normal',
    actions: [
      { source_type: 'container', window_id: 0, slot: a, old_item: first, new_item: second },
      { source_type: 'container', window_id: 0, slot: b, old_item: second, new_item: first }
    ], transaction_data: undefined } }
}

/** A player's client reports slots it disagrees about this way, and BDS answers with the whole inventory. */
export function createResyncTransaction () {
  return { transaction: { legacy: { legacy_request_id: 0 }, transaction_type: 'inventory_mismatch', actions: [],
    transaction_data: undefined } }
}

export function createDropTransaction ({ hotbarSlot, heldItem, stack, windowId = 0, slot = hotbarSlot, count = stack ? Number(heldItem?.count) : 1 }) {
  if (!hasUsableHeldItem(heldItem)) throw new Error('Selected hotbar slot is empty')
  if (![0, 119, 120].includes(windowId)) throw new Error('Invalid drop window')
  const maximum = { 0: 35, 119: 0, 120: 3 }[windowId]
  if (maximum === undefined || !Number.isInteger(slot) || slot < 0 || slot > maximum) throw new Error('Invalid drop slot')
  if (!Number.isInteger(count) || count < 1 || count > Number(heldItem.count) || count > 255) throw new Error('Invalid drop count')
  // Legacy transactions never carry stack network IDs, even from native caches.
  heldItem = { ...heldItem, has_stack_id: false }
  delete heldItem.stack_id
  const remaining = Number(heldItem.count) - count
  return {
    transaction: {
      legacy: { legacy_request_id: 0 },
      transaction_type: 'normal',
      actions: [
        {
          source_type: 'container',
          window_id: windowId,
          flags: undefined,
          slot,
          old_item: heldItem,
          new_item: withCount(heldItem, remaining)
        },
        {
          source_type: 'world_interaction',
          window_id: undefined,
          flags: 0,
          slot: 0,
          old_item: EMPTY_ITEM,
          new_item: withCount(heldItem, count)
        }
      ],
      transaction_data: undefined
    }
  }
}

export function createReleaseTransaction ({ hotbarSlot, heldItem, position }) {
  return {
    transaction: {
      legacy: { legacy_request_id: 0 },
      transaction_type: 'item_release',
      actions: [],
      transaction_data: {
        action_type: 'release',
        hotbar_slot: hotbarSlot,
        held_item: heldItem,
        head_pos: { x: position.x, y: position.y + 1.62, z: position.z }
      }
    }
  }
}

export function createAttackTransaction ({ runtimeId, hotbarSlot, heldItem, position, clickPosition, actionType = 'attack' }) {
  return {
    transaction: {
      legacy: { legacy_request_id: 0 },
      transaction_type: 'item_use_on_entity',
      actions: [],
      transaction_data: {
        entity_runtime_id: runtimeId,
        action_type: actionType,
        hotbar_slot: hotbarSlot,
        held_item: heldItem,
        player_pos: { ...position },
        click_pos: clickPosition ? { ...clickPosition } : { x: 0, y: 1, z: 0 }
      }
    }
  }
}

// Right-click on an entity: feeding, breeding, shearing, name tags and mounting.
export function createEntityInteractTransaction (options) {
  return createAttackTransaction({ ...options, actionType: 'interact' })
}

// The vanilla client leaves a vehicle with this interact action.
export function createLeaveVehicle (vehicleRuntimeId) {
  return { action_id: 'leave_vehicle', target_entity_id: vehicleRuntimeId, has_position: false }
}

export function createEntityMouseOver (runtimeId) {
  return { action_id: 'mouse_over_entity', target_entity_id: runtimeId, has_position: false }
}
