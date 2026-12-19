// Copyright 2026 amatouhake and Endbot contributors
// SPDX-License-Identifier: Apache-2.0

import assert from 'node:assert/strict'
import test from 'node:test'

import { CONTROLLER_LEASE_TICKS, ControllerLease, InputState } from '../src/actions.js'

test('timed use expires after exactly N input ticks without stopping other inputs', () => {
  const inputs = new InputState()
  inputs.setMovement('forward')
  inputs.setAction('attack', 'continuous')
  inputs.setAction('use', 'continuous', undefined, 3)
  assert.equal(inputs.snapshot().actions.use.remainingTicks, 3)
  for (let blocked = 0; blocked < 2; blocked++) {
    inputs.step()
    assert.equal(inputs.snapshot().actions.use.remainingTicks, 3)
  }
  for (let tick = 0; tick < 3; tick++) {
    assert.deepEqual(inputs.step().triggered, ['attack', 'use'])
    inputs.startTimedUse(inputs.actionRevision('use'))
  }
  assert.deepEqual(inputs.step().triggered, ['attack'])
  assert.equal(inputs.snapshot().movement, 'forward')
  assert.equal(inputs.actionMode('use'), undefined)
  for (const duration of [0, 72001, 1.5, '20', true]) {
    assert.throws(() => inputs.setAction('use', 'continuous', undefined, duration), /Duration/)
  }
  assert.throws(() => inputs.setAction('jump', 'once', undefined, 20), /Duration/)
  assert.throws(() => inputs.setAction('jump', 'stop', undefined, 20), /Duration/)
})

test('for counts from acceptance for jump attack and interval use', () => {
  const inputs = new InputState()
  inputs.setAction('jump', 'continuous', undefined, 3)
  inputs.setAction('use', 'interval', 2, 4)
  assert.equal(inputs.snapshot().actions.jump.remainingTicks, 3)
  const triggered = []
  for (let tick = 0; tick < 6; tick++) triggered.push(inputs.step().triggered.sort().join('+'))
  assert.deepEqual(triggered, ['jump+use', 'jump', 'jump+use', '', '', ''])
  assert.deepEqual(inputs.snapshot().actions, {})
})

test('a new command replaces the previous deadline', () => {
  const inputs = new InputState()
  inputs.setAction('attack', 'continuous', undefined, 2)
  inputs.step()
  inputs.setAction('attack', 'interval', 1, 3)
  for (let tick = 0; tick < 3; tick++) assert.deepEqual(inputs.step().triggered, ['attack'])
  assert.deepEqual(inputs.step().triggered, [])
  inputs.setAction('attack', 'continuous', undefined, 5)
  inputs.setAction('attack', 'continuous')
  assert.equal(inputs.snapshot().actions.attack.remainingTicks, undefined)
})

test('timed movement stops only movement after N ticks', () => {
  const inputs = new InputState()
  inputs.setAction('attack', 'continuous')
  inputs.setMovement('forward', 2)
  assert.equal(inputs.snapshot().movementRemainingTicks, 2)
  assert.equal(inputs.step().movement, 'forward')
  assert.equal(inputs.step().movement, 'forward')
  const expired = inputs.step()
  assert.equal(expired.movement, undefined)
  assert.deepEqual(expired.triggered, ['attack'])
  assert.equal(inputs.snapshot().movementRemainingTicks, undefined)
  inputs.setMovement('left', 5)
  inputs.setMovement('right')
  assert.equal(inputs.snapshot().movementRemainingTicks, undefined)
  for (const duration of [0, 72001, 1.5]) assert.throws(() => inputs.setMovement('forward', duration), /duration/)
  assert.throws(() => inputs.setMovement('stop', 10), /duration/)
})

test('use hold schedules presses that the session releases', () => {
  const inputs = new InputState()
  inputs.setAction('use', 'once', undefined, undefined, 3)
  const revision = inputs.actionRevision('use')
  assert.deepEqual(inputs.step().triggered, ['use'])
  assert.deepEqual(inputs.step().triggered, [])
  assert.equal(inputs.actionMode('use'), 'once')
  assert.equal(inputs.holdTicks('use'), 3)
  assert.equal(inputs.hasTimedUse(), true)
  inputs.finishHold(revision + 1)
  assert.equal(inputs.actionMode('use'), 'once')
  inputs.finishHold(revision)
  assert.equal(inputs.actionMode('use'), undefined)

  inputs.setAction('use', 'continuous', undefined, 10, 3)
  const presses = []
  for (let tick = 1; tick <= 10; tick++) if (inputs.step().triggered.includes('use')) presses.push(tick)
  assert.deepEqual(presses, [1, 5, 9])
  inputs.finishHold(inputs.actionRevision('use'))
  assert.equal(inputs.snapshot().actions.use.holdTicks, 3)
  inputs.step()
  assert.equal(inputs.actionMode('use'), undefined)

  inputs.setAction('use', 'interval', 8, undefined, 3)
  assert.equal(inputs.snapshot().actions.use.intervalTicks, 8)
  assert.throws(() => inputs.setAction('use', 'interval', 3, undefined, 3), /longer than hold/)
  assert.throws(() => inputs.setAction('jump', 'once', undefined, undefined, 3), /Hold/)
  assert.throws(() => inputs.setAction('use', 'once', undefined, undefined, 0), /Hold/)
  inputs.cancelTimedUse()
  assert.equal(inputs.actionMode('use'), undefined)
})

test('once, continuous, interval, and stop share one scheduler', () => {
  const inputs = new InputState()
  inputs.setAction('jump', 'once')
  inputs.setAction('attack', 'continuous')
  inputs.setAction('use', 'interval', 3)
  assert.deepEqual(inputs.step().triggered.sort(), ['attack', 'jump', 'use'])
  assert.deepEqual(inputs.step().triggered, ['attack'])
  assert.deepEqual(inputs.step().triggered, ['attack'])
  assert.deepEqual(inputs.step().triggered.sort(), ['attack', 'use'])
  inputs.setAction('attack', 'stop')
  assert.deepEqual(inputs.step().triggered, [])
})

test('global stop clears movement actions sprint and sneak but not look', () => {
  const inputs = new InputState()
  inputs.setMovement('forward')
  inputs.setFlag('sprint', true)
  inputs.setFlag('sneak', true)
  inputs.setLook(450, -20)
  inputs.setAction('attack', 'continuous')
  inputs.stopAll()
  assert.deepEqual(inputs.snapshot(), {
    movement: null, teleports: 0, sprint: false, sneak: false, look: { yaw: 90, pitch: -20 }, actions: {},
    ended: { move: { job: 1, reason: 'stopped' }, attack: { job: 2, reason: 'stopped' } }
  })
})

test('an unarmed controller lease never ends inputs', () => {
  const lease = new ControllerLease()
  const inputs = new InputState(lease)
  inputs.setMovement('forward')
  inputs.setAction('attack', 'continuous')
  inputs.setFlag('sprint', true)
  for (let tick = 0; tick < CONTROLLER_LEASE_TICKS * 2; tick++) inputs.step()
  assert.equal(inputs.snapshot().movement, 'forward')
  assert.equal(inputs.actionMode('attack'), 'continuous')
  assert.equal(inputs.snapshot().sprint, true)
})

test('an armed controller lease ends every continuing input after 200 ticks without a heartbeat', () => {
  const lease = new ControllerLease()
  const inputs = new InputState(lease)
  inputs.setMovement('forward')
  inputs.setAction('jump', 'continuous')
  inputs.setAction('attack', 'continuous', undefined, 72_000)
  inputs.setAction('use', 'continuous')
  inputs.setAction('interact', 'continuous', undefined, undefined, undefined, { type: 'minecraft:cow' })
  inputs.setFlag('sprint', true)
  inputs.setFlag('sneak', true)
  lease.heartbeat()
  for (let tick = 0; tick < CONTROLLER_LEASE_TICKS - 1; tick++) inputs.step()
  assert.equal(inputs.snapshot().movement, 'forward')
  assert.equal(inputs.actionMode('attack'), 'continuous')
  assert.equal(inputs.actionMode('interact'), 'continuous')
  const expired = inputs.step()
  assert.deepEqual(expired.transitions, ['stop_sprint', 'stop_sneak'])
  const snapshot = inputs.snapshot()
  assert.equal(snapshot.movement, null)
  assert.deepEqual(snapshot.actions, {})
  assert.equal(snapshot.sprint, false)
  assert.equal(snapshot.sneak, false)
  for (const channel of ['move', 'jump', 'attack', 'use', 'interact']) {
    assert.equal(snapshot.ended[channel].reason, 'controller timed out')
  }
})

test('one expired controller lease covers every Bot input state', () => {
  const lease = new ControllerLease()
  const first = new InputState(lease)
  const second = new InputState(lease)
  first.setMovement('forward')
  second.setMovement('left')
  lease.heartbeat()
  for (let tick = 0; tick < CONTROLLER_LEASE_TICKS; tick++) first.step()
  assert.equal(first.snapshot().movement, null)
  second.step()
  assert.equal(second.snapshot().movement, null)
  assert.equal(second.snapshot().ended.move.reason, 'controller timed out')
  const later = new InputState(lease)
  later.setMovement('forward')
  later.step()
  assert.equal(later.snapshot().movement, null)
})

test('heartbeats inside the controller lease keep inputs running without restarting stopped ones', () => {
  const lease = new ControllerLease()
  const inputs = new InputState(lease)
  inputs.setMovement('forward')
  inputs.setAction('attack', 'continuous', undefined, 72_000)
  lease.heartbeat()
  for (let renewal = 0; renewal < 3; renewal++) {
    for (let tick = 0; tick < CONTROLLER_LEASE_TICKS - 1; tick++) inputs.step()
    assert.equal(inputs.snapshot().movement, 'forward')
    assert.equal(inputs.actionMode('attack'), 'continuous')
    lease.heartbeat()
  }
  for (let tick = 0; tick < CONTROLLER_LEASE_TICKS; tick++) inputs.step()
  assert.equal(inputs.snapshot().movement, null)
  assert.equal(inputs.snapshot().ended.attack.reason, 'controller timed out')
  lease.heartbeat()
  inputs.step()
  assert.equal(inputs.snapshot().movement, null)
  assert.equal(inputs.actionMode('attack'), undefined)
})

test('every continuing input is a job whose end and reason stay visible', () => {
  const inputs = new InputState()
  inputs.setMovement('forward', 2)
  const move = inputs.snapshot().movementJob
  inputs.setAction('jump', 'interval', 5, 3)
  const jump = inputs.snapshot().actions.jump.job
  assert.notEqual(move, jump)
  inputs.step()
  assert.equal(inputs.snapshot().movementJob, move)
  inputs.step()
  inputs.step()
  inputs.step()
  const snapshot = inputs.snapshot()
  assert.equal(snapshot.movementJob, undefined)
  assert.deepEqual(snapshot.ended.move, { job: move, reason: 'duration elapsed' })
  assert.deepEqual(snapshot.ended.jump, { job: jump, reason: 'duration elapsed' })

  // A new job of the same channel replaces the running one; stop ends it with its reason.
  inputs.setMovement('left')
  const first = inputs.snapshot().movementJob
  inputs.setMovement('right')
  assert.deepEqual(inputs.snapshot().ended.move, { job: first, reason: 'replaced' })
  inputs.setMovement('stop', undefined, 'mining started')
  assert.equal(inputs.snapshot().ended.move.reason, 'mining started')

  inputs.setAction('attack', 'continuous', undefined, undefined, undefined, { type: 'minecraft:zombie' }, 1)
  const attack = inputs.snapshot().actions.attack.job
  inputs.countHit('attack', attack)
  assert.deepEqual(inputs.snapshot().ended.attack, { job: attack, reason: 'count reached' })

  inputs.setAction('use', 'once', undefined, undefined, 10)
  const use = inputs.snapshot().actions.use.job
  inputs.cancelTimedUse('held item changed')
  assert.deepEqual(inputs.snapshot().ended.use, { job: use, reason: 'held item changed' })

  inputs.setAction('attack', 'continuous')
  inputs.reset()
  assert.equal(inputs.snapshot().ended.attack.reason, 'disconnected')

  // Acknowledged server teleports are counted and survive a reset (reconnect).
  inputs.teleported()
  inputs.reset()
  assert.equal(inputs.snapshot().teleports, 1)
})

test('sprint and sneak transitions are emitted once and reset clears stale transitions', () => {
  const inputs = new InputState()
  inputs.setFlag('sprint', true)
  inputs.setFlag('sneak', true)
  assert.deepEqual(inputs.step().transitions, ['start_sprint', 'start_sneak'])
  assert.deepEqual(inputs.step().transitions, [])
  inputs.setFlag('sprint', false)
  inputs.setFlag('sneak', false)
  assert.deepEqual(inputs.step().transitions, ['stop_sprint', 'stop_sneak'])
  inputs.setFlag('sprint', true)
  inputs.reset()
  assert.deepEqual(inputs.step().transitions, [])
  assert.equal(inputs.snapshot().sprint, false)
})

test('a supplied interact job marks clicks due, counts the ones sent and needs its lease renewed', () => {
  const inputs = new InputState()
  inputs.setAction('interact', 'interval', 3, undefined, undefined, { supplied: true, label: 'chest' }, 2)
  const job = inputs.actionRevision('interact')
  // The runtime does not click a supplied target itself: the trigger only marks a click due.
  assert.deepEqual(inputs.step().triggered, [])
  assert.deepEqual(inputs.snapshot().actions.interact, { mode: 'interval', job, intervalTicks: 3,
    target: { supplied: true, label: 'chest' }, remainingCount: 2, due: true })
  assert.equal(inputs.takeDue('interact', job + 1), false)
  assert.equal(inputs.takeDue('interact', job), true)
  assert.equal(inputs.takeDue('interact', job), false)
  assert.equal(inputs.snapshot().actions.interact.due, undefined)
  inputs.countHit('interact', job)
  assert.equal(inputs.snapshot().actions.interact.remainingCount, 1)
  inputs.step()
  inputs.step()
  assert.equal(inputs.snapshot().actions.interact.due, undefined)
  inputs.step()
  assert.equal(inputs.takeDue('interact', job), true)
  inputs.countHit('interact', job)
  assert.deepEqual(inputs.snapshot().ended.interact, { job, reason: 'count reached' })

  inputs.setAction('interact', 'continuous', undefined, undefined, undefined, { supplied: true, label: 'crosshair' })
  const leased = inputs.actionRevision('interact')
  for (let tick = 0; tick < 199; tick++) inputs.step()
  assert.equal(inputs.renewSupplied('interact', leased + 1), false)
  assert.equal(inputs.renewSupplied('interact', leased), true)
  for (let tick = 0; tick < 199; tick++) inputs.step()
  assert.equal(inputs.actionRevision('interact'), leased)
  inputs.step()
  assert.deepEqual(inputs.snapshot().ended.interact, { job: leased, reason: 'controller timed out' })
  assert.equal(inputs.renewSupplied('interact', leased), false)

  const supplied = { supplied: true, label: 'chest' }
  assert.throws(() => inputs.setAction('interact', 'continuous', undefined, undefined, undefined, supplied, undefined,
    undefined, ['7']), /sight list/)
  // An attack without a target takes one, because it picks its entity in the runtime; no other action does.
  for (const [action, mode] of [['jump', 'continuous'], ['use', 'continuous'], ['use', 'once'], ['attack', 'stop']]) {
    assert.throws(() => inputs.setAction(action, mode, undefined, undefined, undefined, undefined, undefined,
      undefined, ['7']), /sight list/)
  }
  assert.throws(() => inputs.setAction('interact', 'once', undefined, undefined, undefined, supplied), /supplied target/)
  assert.throws(() => inputs.setAction('attack', 'continuous', undefined, undefined, undefined, supplied), /supplied target/)
  assert.throws(() => inputs.setAction('interact', 'continuous'), /needs a target/)
  // An entity target is never leased: the runtime aims it by itself.
  inputs.setAction('interact', 'continuous', undefined, undefined, undefined, { type: 'minecraft:cow' })
  for (let tick = 0; tick < 400; tick++) inputs.step()
  assert.equal(inputs.actionMode('interact'), 'continuous')
})

test('count needs no target, counts use presses only with interval or hold, and a repeat without a target reports waiting', () => {
  const inputs = new InputState()
  inputs.setAction('jump', 'continuous', undefined, undefined, undefined, undefined, 2)
  const jump = inputs.actionRevision('jump')
  inputs.countHit('jump', jump)
  assert.equal(inputs.snapshot().actions.jump.remainingCount, 1)
  inputs.countHit('jump', jump)
  assert.deepEqual(inputs.snapshot().ended.jump, { job: jump, reason: 'count reached' })
  inputs.setAction('attack', 'interval', 5, undefined, undefined, undefined, 72_000)
  assert.equal(inputs.snapshot().actions.attack.remainingCount, 72_000)
  // A plain held use is one press with nothing to count.
  assert.throws(() => inputs.setAction('use', 'continuous', undefined, undefined, undefined, undefined, 2), /Count/)
  assert.throws(() => inputs.setAction('use', 'continuous', undefined, 100, undefined, undefined, 2), /Count/)
  assert.throws(() => inputs.setAction('use', 'once', undefined, undefined, 10, undefined, 2), /Count/)
  inputs.setAction('use', 'continuous', undefined, undefined, 10, undefined, 2)
  assert.equal(inputs.snapshot().actions.use.remainingCount, 2)
  inputs.setAction('use', 'interval', 5, undefined, undefined, undefined, 2)
  const use = inputs.actionRevision('use')
  inputs.countHit('use', use)
  inputs.countHit('use', use)
  assert.deepEqual(inputs.snapshot().ended.use, { job: use, reason: 'count reached' })
  assert.throws(() => inputs.setAction('jump', 'once', undefined, undefined, undefined, undefined, 2), /Count/)
  assert.throws(() => inputs.setAction('jump', 'continuous', undefined, undefined, undefined, undefined, 72_001), /Count/)

  inputs.setAction('attack', 'interval', 5, undefined, undefined, { runtimeId: '9' })
  const attack = inputs.actionRevision('attack')
  inputs.step()
  inputs.missed('attack', attack)
  assert.equal(inputs.snapshot().actions.attack.waiting, undefined)
  for (let tick = 0; tick < 40; tick++) inputs.step()
  assert.equal(inputs.snapshot().actions.attack.waiting, true)
  inputs.missed('attack', attack)  // a later miss does not restart the clock
  assert.equal(inputs.snapshot().actions.attack.waiting, true)
  inputs.countHit('attack', attack)
  assert.equal(inputs.snapshot().actions.attack.waiting, undefined)
})

test('an attack without a target carries its sight list to the tick that swings', () => {
  // #306 B3. A single attack is over by the time its swing is made, so the list is in the tick's result.
  const inputs = new InputState()
  const sighted = (mode, visible) => inputs.setAction('attack', mode, undefined, undefined, undefined, undefined,
    undefined, undefined, visible)
  sighted('once', ['7'])
  const tick = inputs.step()
  assert.deepEqual(tick.triggered, ['attack'])
  assert.deepEqual([...tick.sights.attack], ['7'])
  assert.equal(inputs.snapshot().actions.attack, undefined)
  // Nobody checks the sight of this one, and its tick says nothing about sight.
  inputs.setAction('attack', 'once')
  assert.equal(inputs.step().sights, undefined)

  // A repeat trusts a list for a second, swings at nothing after that, and ends without a controller.
  sighted('continuous', ['7', '8'])
  const job = inputs.actionRevision('attack')
  assert.equal(inputs.snapshot().actions.attack.target, undefined)
  for (let step = 0; step < 19; step++) assert.deepEqual([...inputs.step().sights.attack], ['7', '8'])
  let stale = inputs.step()
  assert.deepEqual([stale.triggered, [...stale.sights.attack]], [['attack'], []])
  assert.equal(inputs.renewSight('attack', job, ['9']), true)
  assert.deepEqual([...inputs.step().sights.attack], ['9'])
  for (let step = 0; step < 198; step++) stale = inputs.step()
  assert.deepEqual([stale.triggered, [...stale.sights.attack]], [['attack'], []])
  assert.equal(inputs.actionRevision('attack'), job)
  inputs.step()
  assert.deepEqual(inputs.snapshot().ended.attack, { job, reason: 'controller timed out' })
  // One with an interval reports its list only on the ticks that swing.
  inputs.setAction('attack', 'interval', 3, undefined, undefined, undefined, undefined, undefined, ['7'])
  assert.deepEqual([0, 1, 2, 3].map(() => inputs.step().sights !== undefined), [true, false, false, true])
})

test('a sighted entity repeat trusts its sight list for a second and ends without a controller', () => {
  // #306 B3: the controller reports the IDs in the Bot's line of sight with the start and on every poll.
  const inputs = new InputState()
  const cow = { type: 'minecraft:cow' }
  inputs.setAction('attack', 'continuous', undefined, undefined, undefined, cow)
  const plain = inputs.actionRevision('attack')
  // Nobody checks the sight of this one: no list, and a report for it changes nothing.
  assert.equal(inputs.actionSight('attack'), undefined)
  assert.equal(inputs.renewSight('attack', plain, ['7']), true)
  assert.equal(inputs.actionSight('attack'), undefined)

  inputs.setAction('attack', 'continuous', undefined, undefined, undefined, cow, undefined, undefined, ['7', '8'])
  const job = inputs.actionRevision('attack')
  assert.deepEqual([...inputs.actionSight('attack')], ['7', '8'])
  // The list is the controller's business: status shows the target as before.
  assert.deepEqual(inputs.snapshot().actions.attack.target, cow)
  for (let tick = 0; tick < 19; tick++) inputs.step()
  assert.deepEqual([...inputs.actionSight('attack')], ['7', '8'])
  inputs.step()
  assert.deepEqual([...inputs.actionSight('attack')], [])
  assert.equal(inputs.renewSight('attack', job + 1, ['9']), false)
  assert.equal(inputs.renewSight('attack', job, ['9']), true)
  assert.deepEqual([...inputs.actionSight('attack')], ['9'])
  for (let tick = 0; tick < 199; tick++) inputs.step()
  assert.equal(inputs.actionRevision('attack'), job)
  assert.deepEqual([...inputs.actionSight('attack')], [])
  inputs.step()
  assert.deepEqual(inputs.snapshot().ended.attack, { job, reason: 'controller timed out' })
  assert.equal(inputs.renewSight('attack', job, ['9']), false)
})

test('navigation prepare route hold finish and stop share the input job allocator', () => {
  const inputs = new InputState()
  inputs.setAction('jump', 'continuous')
  const jump = inputs.actionRevision('jump')
  assert.equal(inputs.navigate({ mode: 'prepare', timeoutTicks: 100 }), true)
  const prepared = inputs.snapshot().navigation
  assert.notEqual(prepared.job, jump)
  assert.deepEqual(prepared, { job: prepared.job, phase: 'preparing', waypoint: 0, waypoints: 0 })

  const route = [[0, 64, 0], [2, 64, 0]]
  assert.equal(inputs.navigate({ mode: 'route', job: prepared.job, waypoints: route }), true)
  assert.deepEqual(inputs.snapshot().navigation, { job: prepared.job, phase: 'walking', waypoint: 0, waypoints: 2 })
  const walking = inputs.step({ feet: { x: 0.5, y: 64, z: 0.5 }, onGround: true })
  assert.equal(walking.movement, 'forward')
  assert.equal(walking.yaw, 270)

  assert.equal(inputs.navigate({ mode: 'hold', job: prepared.job }), true)
  assert.equal(inputs.step({ feet: { x: 0.5, y: 64, z: 0.5 }, onGround: true }).movement, undefined)
  assert.equal(inputs.navigate({ mode: 'route', job: prepared.job, waypoints: route }), true)
  assert.equal(inputs.step({ feet: { x: 0.5, y: 64, z: 0.5 }, onGround: true }).movement, 'forward')

  assert.equal(inputs.navigate({ mode: 'finish', job: prepared.job, reason: 'arrived' }), true)
  assert.equal(inputs.snapshot().navigation, undefined)
  assert.deepEqual(inputs.snapshot().ended.goto, { job: prepared.job, reason: 'arrived' })
  assert.equal(inputs.navigate({ mode: 'finish', job: prepared.job, reason: 'stuck' }), false)
  assert.equal(inputs.navigate({ mode: 'stop', job: prepared.job }), false)
  assert.equal(inputs.navigate({ mode: 'stop' }), false)

  assert.equal(inputs.navigate({ mode: 'prepare', timeoutTicks: 100 }), true)
  const stopped = inputs.snapshot().navigation.job
  assert.notEqual(stopped, prepared.job)
  assert.equal(inputs.navigate({ mode: 'stop' }), true)
  assert.deepEqual(inputs.snapshot().ended.goto, { job: stopped, reason: 'stopped' })
})

test('a stale navigation job cannot affect its replacement', () => {
  const inputs = new InputState()
  const route = [[0, 64, 0], [2, 64, 0]]
  inputs.navigate({ mode: 'prepare', timeoutTicks: 100 })
  const first = inputs.snapshot().navigation.job
  inputs.navigate({ mode: 'route', job: first, waypoints: route })
  inputs.navigate({ mode: 'prepare', timeoutTicks: 100 })
  const replacement = inputs.snapshot().navigation.job
  assert.notEqual(replacement, first)
  assert.deepEqual(inputs.snapshot().ended.goto, { job: first, reason: 'replaced' })

  for (const request of [
    { mode: 'route', job: first, waypoints: route },
    { mode: 'hold', job: first },
    { mode: 'finish', job: first, reason: 'stuck' },
    { mode: 'stop', job: first }
  ]) assert.equal(inputs.navigate(request), false)
  assert.deepEqual(inputs.snapshot().navigation, { job: replacement, phase: 'preparing', waypoint: 0, waypoints: 0 })
  assert.deepEqual(inputs.snapshot().ended.goto, { job: first, reason: 'replaced' })

  assert.equal(inputs.navigate({ mode: 'route', job: replacement, waypoints: route }), true)
  assert.equal(inputs.snapshot().navigation.phase, 'walking')
})

test('navigation routes are bounded integer cardinal cell lists', () => {
  const inputs = new InputState()
  inputs.navigate({ mode: 'prepare', timeoutTicks: 100 })
  const job = inputs.snapshot().navigation.job
  const valid = [[0, 64, 0], [4, 64, 0], [5, 65, 0], [5, 65, 3]]
  assert.equal(inputs.navigate({ mode: 'route', job, waypoints: valid }), true)

  const invalidRoutes = [
    [],
    Array.from({ length: 257 }, (_, index) => [index, 64, 0]),
    [[0, 64, 0], [1.5, 64, 0]],
    [[0, 64, 0], [1, , 0]],
    [[0, 64, 0], [30_000_001, 64, 0]],
    [[0, 64, 0], [1, -65, 0]],
    [[0, 64, 0], [1, 321, 0]],
    [[0, 64, 0], [1, 64, 1]],
    [[0, 64, 0], [0, 65, 0]],
    [[0, 64, 0], [0, 64, 0]]
  ]
  for (const waypoints of invalidRoutes) {
    assert.throws(() => inputs.navigate({ mode: 'route', job, waypoints }), /Navigation/)
  }
  assert.equal(inputs.snapshot().navigation.phase, 'walking')
  assert.throws(() => inputs.navigate({ mode: 'route', job, waypoints: valid, waypointTolerance: 0 }), /tolerance/)
  assert.throws(() => inputs.navigate({ mode: 'route', job, waypoints: valid, stallTicks: 0 }), /stall/)
  assert.throws(() => inputs.navigate({ mode: 'prepare', timeoutTicks: 3601 }), /timeout/)
  assert.throws(() => inputs.navigate({ mode: 'finish', job, reason: 'arrived-ish' }), /finish reason/)
  assert.throws(() => inputs.navigate({ mode: 'inspect', job }), /Unsupported navigation mode/)
})

test('navigation stalls without progress, confirms at the final waypoint and times out', () => {
  const inputs = new InputState()
  inputs.navigate({ mode: 'prepare', timeoutTicks: 100 })
  const job = inputs.snapshot().navigation.job
  inputs.navigate({ mode: 'route', job, stallTicks: 3, waypoints: [[0, 64, 0], [2, 64, 0]] })
  const feet = { x: 0.5, y: 64, z: 0.5 }
  assert.equal(inputs.step({ feet, onGround: true }).movement, 'forward')
  assert.equal(inputs.step({ feet, onGround: true }).movement, 'forward')
  assert.equal(inputs.step({ feet, onGround: true }).movement, 'forward')
  assert.equal(inputs.step({ feet, onGround: true }).movement, undefined)
  assert.equal(inputs.snapshot().navigation.phase, 'stalled')

  inputs.navigate({ mode: 'route', job, waypoints: [[0, 64, 0], [1, 64, 0]] })
  assert.equal(inputs.step({ feet, onGround: true }).movement, 'forward')
  assert.equal(inputs.step({ feet: { x: 1.1, y: 64, z: 0.5 }, onGround: true }).movement, 'forward')
  assert.equal(inputs.step({ feet: { x: 1.2, y: 64, z: 0.5 }, onGround: true }).movement, undefined)
  assert.equal(inputs.snapshot().navigation.phase, 'confirming')

  inputs.navigate({ mode: 'prepare', timeoutTicks: 2 })
  const timed = inputs.snapshot().navigation.job
  inputs.step({ feet, onGround: true })
  assert.equal(inputs.snapshot().navigation.job, timed)
  inputs.step({ feet, onGround: true })
  assert.equal(inputs.snapshot().navigation, undefined)
  assert.deepEqual(inputs.snapshot().ended.goto, { job: timed, reason: 'timeout' })
})

test('step-up waypoints use feet height and do not confirm below the standing cell', () => {
  const inputs = new InputState()
  inputs.navigate({ mode: 'prepare', timeoutTicks: 100 })
  const job = inputs.snapshot().navigation.job
  inputs.navigate({ mode: 'route', job, waypoints: [[0, 64, 0], [1, 65, 0]] })

  let state = inputs.step({ feet: { x: 0.8, y: 64, z: 0.5 }, onGround: true })
  assert.equal(state.navigationJump, true)
  state = inputs.step({ feet: { x: 1.2, y: 64.5, z: 0.5 }, onGround: false })
  assert.equal(state.movement, 'forward')
  assert.equal(inputs.snapshot().navigation.phase, 'walking')
  state = inputs.step({ feet: { x: 1.2, y: 65, z: 0.5 }, onGround: true })
  assert.equal(state.movement, undefined)
  assert.equal(inputs.snapshot().navigation.phase, 'confirming')
})

test('navigation centers a turn waypoint before steering along the next cardinal', () => {
  const inputs = new InputState()
  inputs.navigate({ mode: 'prepare', timeoutTicks: 100 })
  const job = inputs.snapshot().navigation.job
  inputs.navigate({ mode: 'route', job, waypoints: [[0, 64, 0], [1, 64, 0], [1, 64, 1]] })

  inputs.step({ feet: { x: 0.5, y: 64, z: 0.5 }, onGround: true })
  let state = inputs.step({ feet: { x: 1.25, y: 64, z: 0.5 }, onGround: true })
  assert.equal(inputs.snapshot().navigation.waypoint, 1)
  assert.equal(state.yaw, 270)
  state = inputs.step({ feet: { x: 1.5, y: 64, z: 0.5 }, onGround: true })
  assert.equal(inputs.snapshot().navigation.waypoint, 2)
  assert.equal(state.yaw, 0)
})

test('direct movement, stopAll, reset and lease expiry end navigation with their causes', () => {
  const inputs = new InputState()
  inputs.navigate({ mode: 'prepare', timeoutTicks: 100 })
  const first = inputs.snapshot().navigation.job
  inputs.setMovement('forward')
  assert.deepEqual(inputs.snapshot().ended.goto, { job: first, reason: 'replaced' })

  inputs.navigate({ mode: 'prepare', timeoutTicks: 100 })
  const second = inputs.snapshot().navigation.job
  inputs.setMovement('stop')
  assert.deepEqual(inputs.snapshot().ended.goto, { job: second, reason: 'stopped' })

  const stopped = new InputState()
  stopped.setAction('attack', 'continuous')
  stopped.navigate({ mode: 'prepare', timeoutTicks: 100 })
  const gotoJob = stopped.snapshot().navigation.job
  stopped.stopAll()
  assert.deepEqual([...stopped.ended.keys()], ['goto', 'attack'])
  assert.deepEqual(stopped.snapshot().ended.goto, { job: gotoJob, reason: 'stopped' })

  const disconnected = new InputState()
  disconnected.navigate({ mode: 'prepare', timeoutTicks: 100 })
  const disconnectedJob = disconnected.snapshot().navigation.job
  disconnected.reset()
  assert.deepEqual(disconnected.snapshot().ended.goto, { job: disconnectedJob, reason: 'disconnected' })

  const lease = new ControllerLease()
  const leased = new InputState(lease)
  leased.navigate({ mode: 'prepare', timeoutTicks: 300 })
  const leasedJob = leased.snapshot().navigation.job
  lease.heartbeat()
  for (let tick = 0; tick < CONTROLLER_LEASE_TICKS; tick++) leased.step()
  assert.deepEqual(leased.snapshot().ended.goto, { job: leasedJob, reason: 'controller timed out' })
})

test('navigation prepare refuses sneaking', () => {
  const inputs = new InputState()
  inputs.setFlag('sneak', true)
  assert.throws(() => inputs.navigate({ mode: 'prepare', timeoutTicks: 100 }), /sneaking/)
  assert.equal(inputs.snapshot().navigation, undefined)
})


test('navigation prepare is nonmoving and replaces a held directional input', () => {
  const inputs = new InputState()
  inputs.setMovement('forward')
  const movement = inputs.snapshot().movementJob
  inputs.navigate({ mode: 'prepare', timeoutTicks: 100 })
  const snapshot = inputs.snapshot()
  assert.equal(snapshot.movement, null)
  assert.deepEqual(snapshot.ended.move, { job: movement, reason: 'replaced' })
  assert.equal(inputs.step({ feet: { x: 0.5, y: 64, z: 0.5 }, onGround: true }).movement, undefined)
})

test('a job-bearing movement stop cannot end navigation after that movement was replaced', () => {
  const inputs = new InputState()
  inputs.setMovement('forward')
  const movement = inputs.snapshot().movementJob
  inputs.navigate({ mode: 'prepare', timeoutTicks: 100 })
  const navigation = inputs.snapshot().navigation.job

  assert.equal(inputs.setMovement('stop', undefined, 'stopped', movement), false)
  const snapshot = inputs.snapshot()
  assert.equal(snapshot.navigation.job, navigation)
  assert.equal(snapshot.movement, null)

  const newer = new InputState()
  newer.setMovement('forward')
  const first = newer.snapshot().movementJob
  newer.setMovement('backward')
  assert.equal(newer.setMovement('stop', undefined, 'stopped', first), false)
  assert.equal(newer.snapshot().movement, 'backward')
  assert.equal(newer.setMovement('stop', undefined, 'stopped', newer.snapshot().movementJob), true)
  assert.equal(newer.snapshot().movement, null)
})

test('direct look does not end navigation and navigation steering wins the next tick', () => {
  const inputs = new InputState()
  inputs.setFlag('sprint', true)
  inputs.navigate({ mode: 'prepare', timeoutTicks: 100 })
  const job = inputs.snapshot().navigation.job
  inputs.navigate({ mode: 'route', job, waypoints: [[0, 64, 0], [2, 64, 0]] })
  inputs.setLook(10, 20)
  const state = inputs.step({ feet: { x: 0.5, y: 64, z: 0.5 }, onGround: true })
  assert.equal(state.yaw, 270)
  assert.equal(state.pitch, 20)
  assert.equal(state.sprint, true)
  assert.equal(inputs.snapshot().navigation.job, job)
})

test('a compressed staircase jumps near each cell boundary rather than waiting for its endpoint', () => {
  const inputs = new InputState()
  inputs.navigate({ mode: 'prepare', timeoutTicks: 100 })
  const job = inputs.snapshot().navigation.job
  inputs.navigate({ mode: 'route', job, waypoints: [[0, 64, 0], [3, 67, 0]] })
  assert.equal(inputs.step({ feet: { x: 0.6, y: 64, z: 0.5 }, onGround: true }).navigationJump, undefined)
  assert.equal(inputs.step({ feet: { x: 0.65, y: 64, z: 0.5 }, onGround: true }).navigationJump, true)
  assert.equal(inputs.step({ feet: { x: 0.65, y: 64, z: 0.5 }, onGround: false }).navigationJump, undefined)
})

test('waypoint standing height uses a deliberate exact-block tolerance', () => {
  const inputs = new InputState()
  inputs.navigate({ mode: 'prepare', timeoutTicks: 100 })
  const job = inputs.snapshot().navigation.job
  inputs.navigate({ mode: 'route', job, waypoints: [[0, 64, 0], [1, 64, 0]] })
  inputs.step({ feet: { x: 0.5, y: 64, z: 0.5 }, onGround: true })
  assert.equal(inputs.step({ feet: { x: 1.2, y: 64.2501, z: 0.5 }, onGround: true }).movement, 'forward')
  assert.equal(inputs.snapshot().navigation.phase, 'walking')
  assert.equal(inputs.step({ feet: { x: 1.2, y: 64.25, z: 0.5 }, onGround: true }).movement, undefined)
  assert.equal(inputs.snapshot().navigation.phase, 'confirming')
})

test('drop waypoints wait for feet within the landing vertical tolerance', () => {
  const inputs = new InputState()
  inputs.navigate({ mode: 'prepare', timeoutTicks: 100 })
  const job = inputs.snapshot().navigation.job
  inputs.navigate({ mode: 'route', job, waypoints: [[0, 64, 0], [1, 61, 0]] })
  inputs.step({ feet: { x: 0.5, y: 64, z: 0.5 }, onGround: true })
  assert.equal(inputs.step({ feet: { x: 1.2, y: 62, z: 0.5 }, onGround: false }).movement, 'forward')
  assert.equal(inputs.snapshot().navigation.phase, 'walking')
  assert.equal(inputs.step({ feet: { x: 1.2, y: 60.9, z: 0.5 }, onGround: true }).movement, undefined)
  assert.equal(inputs.snapshot().navigation.phase, 'confirming')
})

test('a stripped route can step up to its first target while an included start cell is only an anchor', () => {
  const stripped = new InputState()
  stripped.navigate({ mode: 'prepare', timeoutTicks: 100 })
  let job = stripped.snapshot().navigation.job
  stripped.navigate({ mode: 'route', job, waypoints: [[1, 65, 0], [2, 65, 0]] })
  let state = stripped.step({ feet: { x: 0.8, y: 64, z: 0.5 }, onGround: true })
  assert.equal(stripped.snapshot().navigation.waypoint, 0)
  assert.equal(state.navigationJump, true)

  const anchored = new InputState()
  anchored.navigate({ mode: 'prepare', timeoutTicks: 100 })
  job = anchored.snapshot().navigation.job
  anchored.navigate({ mode: 'route', job, waypoints: [[0, 64, 0], [1, 64, 0]] })
  state = anchored.step({ feet: { x: 0.5, y: 64, z: 0.5 }, onGround: true })
  assert.equal(anchored.snapshot().navigation.waypoint, 1)
  assert.equal(state.yaw, 270)
})
