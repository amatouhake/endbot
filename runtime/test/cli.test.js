// Copyright 2026 amatouhake and Endbot contributors
// SPDX-License-Identifier: Apache-2.0

// The real entry point, started as its own process with no BDS and no Bot: what an error that nothing caught does
// to it (#306 Q-B3k).

import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import fs from 'node:fs'
import net from 'node:net'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath, pathToFileURL } from 'node:url'

const CLI = fileURLToPath(new URL('../src/cli.js', import.meta.url))

// Loaded before the entry point: throws or rejects in the runtime process when the test says so.
const PRELOAD = `
process.on('message', kind => {
  if (kind === 'throw') setImmediate(() => { throw new Error('probe exception') })
  if (kind === 'reject') Promise.reject(new Error('probe rejection'))
})
`

const until = async (condition, label, seconds = 30) => {
  const deadline = Date.now() + seconds * 1000
  while (!condition() && Date.now() < deadline) await new Promise(resolve => setTimeout(resolve, 10))
  assert.ok(condition(), `${label} did not come`)
}

function runtime (t, { controlPort = 0, config: overrides = {} } = {}) {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'endbot-cli-'))
  const config = path.join(directory, 'endbot-runtime.json')
  const preload = path.join(directory, 'preload.mjs')
  fs.writeFileSync(config, JSON.stringify({
    dataDirectory: './data',
    controlTokenPath: './secrets/control.token',
    ownerPrivateKeyPath: './secrets/owner-private.pem',
    ownerPublicKeyPath: './secrets/owner-public.pem',
    controlPort,
    ...overrides
  }))
  fs.writeFileSync(preload, PRELOAD)
  const child = spawn(process.execPath, ['--import', pathToFileURL(preload).href, CLI, '--config', config], {
    stdio: ['ignore', 'pipe', 'pipe', 'ipc']
  })
  const seen = { stdout: '', stderr: '', exit: undefined }
  child.stdout.on('data', chunk => { seen.stdout += chunk })
  child.stderr.on('data', chunk => { seen.stderr += chunk })
  child.on('exit', (code, signal) => { seen.exit = { code, signal } })
  t.after(async () => {
    if (seen.exit === undefined) child.kill()
    await until(() => seen.exit !== undefined, 'the end of the runtime process')
    fs.rmSync(directory, { recursive: true, force: true })
  })
  const events = text => text.split('\n').filter(line => line.startsWith('{')).map(line => JSON.parse(line))
  return {
    child,
    seen,
    errors: () => events(seen.stderr).filter(line => line.event === 'endbot_runtime_error'),
    gaveUp: () => events(seen.stderr).filter(line => line.event === 'endbot_runtime_giving_up'),
    warmUpWarnings: () => events(seen.stderr).filter(line => line.event === 'endbot_bedrock_protocol_warmup_warning'),
    ready: async () => {
      await until(() => seen.stdout.includes('endbot_runtime_ready') || seen.exit !== undefined, 'the ready line')
      assert.equal(seen.exit, undefined, `the runtime ended before it was ready: ${seen.stderr}`)
      return {
        port: events(seen.stdout).find(line => line.event === 'endbot_runtime_ready').port,
        token: fs.readFileSync(path.join(directory, 'secrets', 'control.token'), 'utf8').trim()
      }
    }
  }
}

function control ({ port, token }, method, params = {}) {
  return new Promise((resolve, reject) => {
    const socket = net.createConnection({ host: '127.0.0.1', port })
    let response = ''
    socket.on('connect', () => socket.write(`${JSON.stringify({ version: 1, id: '1', token, method, params })}\n`))
    socket.on('data', chunk => { response += chunk })
    socket.on('end', () => resolve(JSON.parse(response)))
    socket.on('error', reject)
  })
}

test('an error that nothing caught is written down and the runtime goes on', async t => {
  const started = runtime(t)
  const address = await started.ready()
  started.child.send('throw')
  started.child.send('reject')
  await until(() => started.errors().length === 2, 'the two error lines')
  assert.deepEqual(started.errors().map(line => [line.kind, line.error]).sort(), [
    ['uncaught_exception', 'probe exception'],
    ['unhandled_rejection', 'probe rejection']
  ])
  assert.match(started.errors()[0].stack, /probe/)
  // Still there, and still answering.
  assert.equal(started.seen.exit, undefined)
  assert.deepEqual((await control(address, 'profiles')).result, [])
  // And it still stops in order when asked.
  assert.deepEqual((await control(address, 'shutdown')).result, { stopping: true })
  await until(() => started.seen.exit !== undefined, 'the end of the runtime process')
  assert.deepEqual(started.seen.exit, { code: 0, signal: null })
})

test('errors that keep coming end the runtime, for its supervisor to start it again', async t => {
  const started = runtime(t)
  await started.ready()
  for (let index = 0; index < 5; index++) started.child.send(index % 2 ? 'reject' : 'throw')
  await until(() => started.seen.exit !== undefined, 'the end of the runtime process')
  assert.deepEqual(started.seen.exit, { code: 1, signal: null })
  assert.equal(started.errors().length, 5)
  assert.deepEqual(started.gaveUp().map(line => line.errors), [5])
})

test('a runtime that cannot start still ends at once', async t => {
  // The guard starts with the ready line: before it, a control port that is taken must not leave a process behind.
  const taken = net.createServer()
  await new Promise(resolve => taken.listen(0, '127.0.0.1', resolve))
  t.after(() => new Promise(resolve => taken.close(resolve)))
  const started = runtime(t, { controlPort: taken.address().port })
  await until(() => started.seen.exit !== undefined, 'the end of the runtime process')
  assert.notEqual(started.seen.exit.code, 0)
  assert.match(started.seen.stderr, /EADDRINUSE/)
  assert.equal(started.seen.stdout.includes('endbot_runtime_ready'), false)
  assert.deepEqual(started.errors(), [])
})

test('a warm-up failure is written down and does not stop the runtime', async t => {
  const started = runtime(t, { config: { gameVersion: '0.0.0' } })
  const address = await started.ready()
  await until(() => started.warmUpWarnings().length === 1, 'the warm-up warning')
  assert.match(started.warmUpWarnings()[0].warning, /0\.0\.0|unsupported|protocol/i)
  assert.deepEqual((await control(address, 'profiles')).result, [])
  assert.deepEqual((await control(address, 'shutdown')).result, { stopping: true })
  await until(() => started.seen.exit !== undefined, 'the end of the runtime process')
  assert.deepEqual(started.seen.exit, { code: 0, signal: null })
})
