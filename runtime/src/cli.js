#!/usr/bin/env node
// Copyright 2026 amatouhake and Endbot contributors
// SPDX-License-Identifier: Apache-2.0

import path from 'node:path'

import { warmUpBedrockProtocol } from './bedrock-protocol-loader.js'
import { loadConfig } from './config.js'
import { ControlServer } from './control-server.js'
import { BotLifecycle } from './lifecycle.js'
import { loadOrCreateControlToken, prepareOwnerKeyPair } from './local-identity.js'
import { installProcessGuard } from './process-guard.js'
import { ProfileStore } from './profile-store.js'
import { createSessionFactory } from './protocol-session.js'

const configIndex = process.argv.indexOf('--config')
const configPath = configIndex >= 0 ? process.argv[configIndex + 1] : 'endbot-runtime.json'
if (!configPath) throw new Error('--config requires a filename')

const config = loadConfig(configPath)
try {
  await warmUpBedrockProtocol({ version: config.gameVersion, transport: config.transport })
} catch (error) {
  let warning
  try {
    warning = error instanceof Error ? error.message : String(error)
  } catch {
    warning = 'the warm-up error could not be described'
  }
  process.stderr.write(`${JSON.stringify({ event: 'endbot_bedrock_protocol_warmup_warning', warning })}\n`)
}
const token = loadOrCreateControlToken(config.controlTokenPath)
prepareOwnerKeyPair(config.ownerPrivateKeyPath, config.ownerPublicKeyPath)
const store = new ProfileStore(path.join(config.dataDirectory, 'profiles'), {
  log: warning => process.stderr.write(`${JSON.stringify({ event: 'endbot_profile_store_warning', warning })}\n`)
})
const lifecycle = new BotLifecycle({
  store, sessionFactory: createSessionFactory(config), chunkRadius: config.chunkRadius, reconnect: config.reconnect,
  connectionThrottleMs: config.connectionThrottleMs
})
const control = new ControlServer({
  host: config.controlHost,
  port: config.controlPort,
  token,
  lifecycle,
  requestTimeoutMs: config.controlRequestTimeoutMs,
  // `shutdown` control method (docs/OPERATIONS.md, "Stop"): respond first,
  // then reuse the signal-driven stop path and exit 0.
  onShutdown: () => exitAfterStop(0)
})

await control.listen()
await lifecycle.start()
process.stdout.write(`${JSON.stringify({ event: 'endbot_runtime_ready', host: config.controlHost, port: control.port })}\n`)

let stopping = false
async function stop () {
  if (stopping) return
  stopping = true
  await control.close()
  await lifecycle.close()
}
// Both outcomes end the process. Under the guard below, a stop that failed would be written down as one more
// error and the process would stay.
function exitAfterStop (code) {
  void stop().then(() => process.exit(code), () => process.exit(1))
}
process.on('SIGINT', () => exitAfterStop(0))
process.on('SIGTERM', () => exitAfterStop(0))

// From the ready line on, an error that nothing caught is written down and the runtime goes on (#306 Q-B3k).
// Before it, such an error still ends the process at once: a runtime that cannot start must not stay.
const GIVE_UP_DEADLINE_MS = 10_000
installProcessGuard({
  onGiveUp: () => {
    // The connections are closed if that works in time; the exit is certain either way.
    setTimeout(() => process.exit(1), GIVE_UP_DEADLINE_MS)
    exitAfterStop(1)
  }
})
