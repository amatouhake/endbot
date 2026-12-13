// Copyright 2026 amatouhake and Endbot contributors
// SPDX-License-Identifier: Apache-2.0

import crypto from 'node:crypto'
import fs from 'node:fs'
import path from 'node:path'

import { botChunkRadius } from './config.js'
import { loadOrCreatePersistentArtifact } from './local-identity.js'

const PROFILE_VERSION = 1
const NAME_PATTERN = /^[A-Za-z0-9_]{1,16}$/

export class ProfileError extends Error {
  constructor (code, message) {
    super(message)
    this.code = code
  }
}

export function validateBotName (name) {
  if (typeof name !== 'string' || !NAME_PATTERN.test(name)) {
    throw new ProfileError('invalid_name', 'Bot names must contain 1-16 letters, digits, or underscores')
  }
  return name
}

// A profile from a newer Endbot is not damaged, only unreadable here (after a rollback, say): loading must stop
// rather than quarantine it, or every Bot would vanish until it is renamed back by hand.
class NewerProfileError extends Error {}

function validateProfile (value) {
  if (value && Number.isSafeInteger(value.schemaVersion) && value.schemaVersion > PROFILE_VERSION) {
    throw new NewerProfileError(`Endbot profile schema ${value.schemaVersion} is newer than this runtime supports (${PROFILE_VERSION})`)
  }
  if (!value || value.schemaVersion !== PROFILE_VERSION) throw new Error('Unsupported Endbot profile schema')
  if (!/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i.test(value.identityId)) {
    throw new Error('Endbot profile identityId is not a UUID v4')
  }
  validateBotName(value.name)
  if (typeof value.desiredOnline !== 'boolean') throw new Error('Endbot profile desiredOnline must be boolean')
  if (value.chunkRadius !== undefined) botChunkRadius(value.chunkRadius)
  return Object.freeze({
    schemaVersion: PROFILE_VERSION,
    identityId: value.identityId.toLowerCase(),
    name: value.name,
    desiredOnline: value.desiredOnline,
    ...(value.chunkRadius === undefined ? {} : { chunkRadius: value.chunkRadius })
  })
}

function parseProfileFile (filename) {
  const metadata = fs.lstatSync(filename)
  if (!metadata.isFile() || metadata.isSymbolicLink()) throw new Error('Endbot profile path must be a regular file')
  return validateProfile(JSON.parse(fs.readFileSync(filename, 'utf8')))
}

function readValidProfileFile (directory, entryName) {
  const profile = parseProfileFile(path.join(directory, entryName))
  if (`${profile.identityId}.json` !== entryName) throw new Error(`Profile filename does not match identity: ${entryName}`)
  return profile
}

function serializeProfile (profile) {
  return `${JSON.stringify(profile, null, 2)}\n`
}

function syncDirectory (directory) {
  if (process.platform === 'win32') return
  const descriptor = fs.openSync(directory, 'r')
  try { fs.fsyncSync(descriptor) } finally { fs.closeSync(descriptor) }
}

function atomicReplace (filename, contents) {
  const directory = path.dirname(filename)
  fs.mkdirSync(directory, { recursive: true, mode: 0o700 })
  const temporary = `${filename}.${process.pid}.${crypto.randomBytes(6).toString('hex')}.tmp`
  try {
    const descriptor = fs.openSync(temporary, 'wx', 0o600)
    try {
      fs.writeFileSync(descriptor, contents)
      fs.fsyncSync(descriptor)
    } finally {
      fs.closeSync(descriptor)
    }
    fs.renameSync(temporary, filename)
    if (process.platform !== 'win32') fs.chmodSync(filename, 0o600)
    syncDirectory(directory)
  } finally {
    fs.rmSync(temporary, { force: true })
  }
}

export class ProfileStore {
  constructor (directory, options = {}) {
    const log = typeof options === 'function' ? options : options?.log
    this.directory = path.resolve(directory)
    this.byId = new Map()
    this.byName = new Map()
    this.log = typeof log === 'function' ? log : null
    this.load()
  }

  #warn (message) {
    if (!this.log) return
    try { this.log(message) } catch {}
  }

  #quarantine (entryName, error) {
    const reason = String(error?.message ?? error)
    const timestamp = new Date().toISOString().replace(/:/g, '-')
    let quarantinedName = `${entryName}.invalid-${timestamp}`
    for (let suffix = 2; fs.existsSync(path.join(this.directory, quarantinedName)); suffix++) {
      quarantinedName = `${entryName}.invalid-${timestamp}-${suffix}`
    }
    try {
      fs.renameSync(path.join(this.directory, entryName), path.join(this.directory, quarantinedName))
    } catch (renameError) {
      this.#warn(`Invalid Endbot profile entry ${entryName}: ${reason}; quarantine failed: ${String(renameError?.message ?? renameError)}`)
      return
    }
    this.#warn(`Invalid Endbot profile entry ${entryName}: ${reason}; quarantined as ${quarantinedName}`)
  }

  #findPersistedName (name, exceptEntryName) {
    const normalized = name.toLowerCase()
    for (const entry of fs.readdirSync(this.directory, { withFileTypes: true })) {
      if (!entry.name.endsWith('.json') || entry.name === exceptEntryName) continue
      let profile
      try {
        profile = readValidProfileFile(this.directory, entry.name)
      } catch {
        continue
      }
      if (profile.name.toLowerCase() === normalized) return { profile, entryName: entry.name }
    }
    return undefined
  }

  load () {
    fs.mkdirSync(this.directory, { recursive: true, mode: 0o700 })
    const byId = new Map()
    const byName = new Map()
    const identityFiles = new Map()
    const nameFiles = new Map()
    for (const entry of fs.readdirSync(this.directory, { withFileTypes: true })) {
      if (!entry.name.endsWith('.json')) continue
      let profile
      try {
        profile = readValidProfileFile(this.directory, entry.name)
      } catch (error) {
        if (error instanceof NewerProfileError) throw new Error(`${entry.name}: ${error.message}; use the Endbot version that wrote it`)
        this.#quarantine(entry.name, error)
        continue
      }
      const normalized = profile.name.toLowerCase()
      if (byId.has(profile.identityId)) {
        throw new Error(`Duplicate Endbot profile identity ${profile.identityId}: ${identityFiles.get(profile.identityId)} and ${entry.name}`)
      }
      if (byName.has(normalized)) {
        throw new Error(`Duplicate Endbot profile name ${profile.name}: ${nameFiles.get(normalized)} and ${entry.name}`)
      }
      byId.set(profile.identityId, profile)
      byName.set(normalized, profile.identityId)
      identityFiles.set(profile.identityId, entry.name)
      nameFiles.set(normalized, entry.name)
    }
    this.byId = byId
    this.byName = byName
  }

  list () {
    return [...this.byId.values()].sort((a, b) => a.name.localeCompare(b.name))
  }

  getByName (name) {
    const identityId = this.byName.get(String(name).toLowerCase())
    return identityId ? this.byId.get(identityId) : undefined
  }

  getById (identityId) { return this.byId.get(String(identityId).toLowerCase()) }

  create (name) {
    validateBotName(name)
    if (this.getByName(name)) throw new ProfileError('name_conflict', `A Bot named ${name} already exists`)
    const candidate = validateProfile({
      schemaVersion: PROFILE_VERSION,
      identityId: crypto.randomUUID(),
      name,
      desiredOnline: false
    })
    const entryName = `${candidate.identityId}.json`
    const filename = path.join(this.directory, entryName)
    const persisted = loadOrCreatePersistentArtifact(
      filename,
      () => serializeProfile(candidate),
      parseProfileFile,
      'Endbot profile'
    ).value
    // A single controller owns name mutation. Re-check protects accidental
    // concurrent controller startup from admitting an ambiguous name.
    if (this.#findPersistedName(name, entryName)) {
      throw new ProfileError('name_conflict', `A Bot named ${name} was created concurrently`)
    }
    this.byId.set(persisted.identityId, persisted)
    this.byName.set(persisted.name.toLowerCase(), persisted.identityId)
    return persisted
  }

  update (identityId, changes) {
    const current = this.getById(identityId)
    if (!current) throw new ProfileError('not_found', 'Bot profile does not exist')
    const next = validateProfile({ ...current, ...changes, identityId: current.identityId })
    if (next.name.toLowerCase() !== current.name.toLowerCase()) {
      const collision = this.getByName(next.name)
      if (collision && collision.identityId !== current.identityId) {
        throw new ProfileError('name_conflict', `A Bot named ${next.name} already exists`)
      }
    }
    atomicReplace(path.join(this.directory, `${current.identityId}.json`), serializeProfile(next))
    this.byId.set(current.identityId, next)
    this.byName.delete(current.name.toLowerCase())
    this.byName.set(next.name.toLowerCase(), current.identityId)
    return next
  }

  remove (identityId) {
    const current = this.getById(identityId)
    if (!current) throw new ProfileError('not_found', 'Bot profile does not exist')
    fs.unlinkSync(path.join(this.directory, `${current.identityId}.json`))
    syncDirectory(this.directory)
    this.byId.delete(current.identityId)
    this.byName.delete(current.name.toLowerCase())
  }
}
