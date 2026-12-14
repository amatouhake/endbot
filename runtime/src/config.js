// Copyright 2026 amatouhake and Endbot contributors
// SPDX-License-Identifier: Apache-2.0

import fs from 'node:fs'
import path from 'node:path'

export const LOOPBACK_HOSTS = new Set(['127.0.0.1', 'localhost', '::1'])

export function botChunkRadius (value = 5) {
  if (!Number.isSafeInteger(value) || value < 2 || value > 32) {
    throw new Error('Endbot chunkRadius must be an integer from 2 to 32 chunks')
  }
  return value
}

export function serverTransport (value = 'nethernet') {
  if (!['nethernet', 'raknet'].includes(value)) throw new Error('Endbot transport must be nethernet or raknet')
  return value
}

// NetherNet signalling: `lan` finds BDS through UDP 7551 discovery, `direct`
// signals over HTTP on the configured server port (src/direct-signalling.js).
// `endbot start` always writes the field (direct by default); an absent field
// keeps the older hand-written runtime JSON on LAN discovery.
export function nethernetSignalling (value = 'lan') {
  if (!['lan', 'direct'].includes(value)) throw new Error('Endbot nethernetSignalling must be lan or direct')
  return value
}

// The effective `[settings] connection-throttle` from <server>/endstone.toml,
// derived by the CLI (0 when the setting disables it or endgate is on).
// Absent keeps Endstone's generated default so an older CLI's runtime config
// still gets the spacing BDS applies anyway.
export function connectionThrottleMs (value = 4000) {
  if (!Number.isSafeInteger(value) || value < 0) {
    throw new Error('Endbot connectionThrottleMs must be a non-negative integer of milliseconds')
  }
  return value
}

export function loadConfig (filename) {
  const root = path.dirname(path.resolve(filename))
  const value = JSON.parse(fs.readFileSync(filename, 'utf8'))
  const resolve = name => path.resolve(root, value[name])
  const serverHost = value.serverHost ?? '127.0.0.1'
  // See docs/SECURITY.md: the BDS connection is trusted because it is
  // same-host loopback, not because the server identity is pinned.
  if (!LOOPBACK_HOSTS.has(serverHost)) throw new Error('Endbot serverHost must be a loopback address')
  for (const key of ['serverName', 'levelName']) {
    if (value[key] !== undefined && (typeof value[key] !== 'string' || value[key] === '')) {
      throw new Error(`Endbot ${key} must be a non-empty string`)
    }
  }
  if ((value.serverName === undefined) !== (value.levelName === undefined)) {
    throw new Error('Endbot serverName and levelName must be configured together')
  }
  return {
    dataDirectory: resolve('dataDirectory'),
    controlTokenPath: resolve('controlTokenPath'),
    ownerPrivateKeyPath: resolve('ownerPrivateKeyPath'),
    ownerPublicKeyPath: value.ownerPublicKeyPath ? resolve('ownerPublicKeyPath') : undefined,
    controlHost: value.controlHost ?? '127.0.0.1',
    controlPort: value.controlPort ?? 19142,
    controlRequestTimeoutMs: value.controlRequestTimeoutMs ?? 8_000,
    serverHost,
    // Preserve legacy hand-written configs; current operator setup always writes nethernet.
    transport: serverTransport(value.transport),
    nethernetSignalling: nethernetSignalling(value.nethernetSignalling),
    serverPort: value.serverPort ?? 19132,
    gameVersion: value.gameVersion ?? '1.26.70',
    // Expected BDS advertisement (server.properties server-name and the world
    // display name from level.dat LevelName, falling back to level-name);
    // when both are set the runtime connects only to that server.
    serverName: value.serverName,
    levelName: value.levelName,
    discoveryTimeoutMs: value.discoveryTimeoutMs ?? 8_000,
    connectTimeoutMs: value.connectTimeoutMs ?? 15_000,
    connectionThrottleMs: connectionThrottleMs(value.connectionThrottleMs),
    chunkRadius: botChunkRadius(value.chunkRadius),
    localAuthIssuer: value.localAuthIssuer ?? 'endbot://local-bot',
    localAuthAudience: value.localAuthAudience ?? 'endstone://local-bot',
    reconnect: value.reconnect ?? {}
  }
}
