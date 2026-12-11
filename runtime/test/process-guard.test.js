// Copyright 2026 amatouhake and Endbot contributors
// SPDX-License-Identifier: Apache-2.0

import assert from 'node:assert/strict'
import { EventEmitter } from 'node:events'
import test from 'node:test'

import { installProcessGuard } from '../src/process-guard.js'

function guarded (options = {}) {
  const target = new EventEmitter()
  const lines = []
  const state = { clock: 0, gaveUp: 0 }
  const remove = installProcessGuard({
    target, write: line => lines.push(JSON.parse(line)), onGiveUp: () => { state.gaveUp += 1 }, now: () => state.clock, ...options
  })
  return { target, lines, state, remove }
}

test('an error nothing caught is written as one line with its stack', () => {
  const { target, lines, state } = guarded()
  target.emit('uncaughtException', new TypeError('probe'), 'uncaughtException')
  target.emit('unhandledRejection', new Error('refused'), Promise.resolve())
  assert.deepEqual(lines.map(line => [line.event, line.kind, line.error, line.recent, line.limit]), [
    ['endbot_runtime_error', 'uncaught_exception', 'probe', 1, 5],
    ['endbot_runtime_error', 'unhandled_rejection', 'refused', 2, 5]
  ])
  assert.match(lines[0].stack, /^TypeError: probe\n/)
  assert.equal(state.gaveUp, 0)
})

test('errors that keep coming make the runtime give up, once', () => {
  const { target, lines, state } = guarded()
  for (let index = 0; index < 4; index++) target.emit('uncaughtException', new Error(`error ${index}`))
  assert.equal(state.gaveUp, 0)
  target.emit('unhandledRejection', new Error('the fifth'))
  assert.equal(state.gaveUp, 1)
  assert.deepEqual(lines.at(-1), { event: 'endbot_runtime_giving_up', errors: 5, windowMs: 60_000 })
  // More of them while it stops are written, and ask for no second stop.
  target.emit('uncaughtException', new Error('while stopping'))
  assert.equal(state.gaveUp, 1)
  assert.equal(lines.at(-1).event, 'endbot_runtime_error')
})

test('only the errors of the last minute count', () => {
  const { target, state } = guarded()
  for (let index = 0; index < 4; index++) target.emit('uncaughtException', new Error('early'))
  state.clock = 60_000
  // The four early ones are a minute old: these are counted from one again.
  for (let index = 0; index < 4; index++) target.emit('uncaughtException', new Error('late'))
  assert.equal(state.gaveUp, 0)
  target.emit('uncaughtException', new Error('late'))
  assert.equal(state.gaveUp, 1)
})

test('the guard itself never throws', () => {
  const hostile = { get message () { throw new Error('no message') } }
  Object.setPrototypeOf(hostile, Error.prototype)
  const unprintable = { toString () { throw new Error('no text') } }
  for (const reason of [undefined, null, 'a string', 42, hostile, unprintable]) {
    const { target, lines } = guarded()
    assert.doesNotThrow(() => target.emit('unhandledRejection', reason))
    assert.equal(lines.length, 1)
    assert.equal(typeof lines[0].error, 'string')
  }
  const failing = guarded({ write: () => { throw new Error('the log is gone') }, limit: 1 })
  assert.doesNotThrow(() => failing.target.emit('uncaughtException', new Error('probe')))
  // It still gives up when it cannot write.
  assert.equal(failing.state.gaveUp, 1)
  const throwing = guarded({ onGiveUp: () => { throw new Error('the stop failed') }, limit: 1 })
  assert.doesNotThrow(() => throwing.target.emit('uncaughtException', new Error('probe')))
})

test('removing the guard takes its listeners away', () => {
  const { target, remove } = guarded()
  remove()
  assert.equal(target.listenerCount('uncaughtException'), 0)
  assert.equal(target.listenerCount('unhandledRejection'), 0)
})
