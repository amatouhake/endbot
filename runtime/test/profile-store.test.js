// Copyright 2026 amatouhake and Endbot contributors
// SPDX-License-Identifier: Apache-2.0

import assert from 'node:assert/strict'
import fs from 'node:fs'
import os from 'node:os'
import path from 'node:path'
import test from 'node:test'

import { ProfileStore } from '../src/profile-store.js'

function store () {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'endbot-profiles-'))
  test.after(() => fs.rmSync(directory, { recursive: true }))
  return new ProfileStore(directory)
}

function temporaryDirectory (t) {
  const directory = fs.mkdtempSync(path.join(os.tmpdir(), 'endbot-profiles-'))
  t.after(() => fs.rmSync(directory, { recursive: true, force: true }))
  return directory
}

function writeProfile (directory, identityId, name) {
  fs.writeFileSync(path.join(directory, `${identityId}.json`), JSON.stringify({
    schemaVersion: 1,
    identityId,
    name,
    desiredOnline: false
  }))
}

test('creates profiles with immutable UUIDs and reuses persisted state', () => {
  const profiles = store()
  const alice = profiles.create('Alice')
  const updated = profiles.update(alice.identityId, { desiredOnline: true })
  const reloaded = new ProfileStore(profiles.directory).getByName('alice')
  assert.equal(updated.identityId, alice.identityId)
  assert.deepEqual(reloaded, updated)
})

test('rename preserves UUID and rejects case-insensitive collisions', () => {
  const profiles = store()
  const alice = profiles.create('Alice')
  profiles.create('Bob')
  const renamed = profiles.update(alice.identityId, { name: 'Builder' })
  assert.equal(renamed.identityId, alice.identityId)
  assert.equal(profiles.getByName('Alice'), undefined)
  assert.equal(profiles.getByName('builder').identityId, alice.identityId)
  assert.throws(() => profiles.update(alice.identityId, { name: 'BOB' }), error => error.code === 'name_conflict')
})

test('a stray invalid profile is quarantined and valid profiles still load', t => {
  const directory = temporaryDirectory(t)
  const identityId = '11111111-1111-4111-8111-111111111111'
  writeProfile(directory, identityId, 'Alice')
  fs.writeFileSync(path.join(directory, 'bad.json'), '{}')
  const warnings = []
  const profiles = new ProfileStore(directory, { log: warning => warnings.push(warning) })
  assert.equal(profiles.getByName('alice').identityId, identityId)
  assert.equal(fs.existsSync(path.join(directory, 'bad.json')), false)
  const quarantined = fs.readdirSync(directory).filter(name => name.startsWith('bad.json.invalid-'))
  assert.equal(quarantined.length, 1)
  assert.equal(quarantined[0].endsWith('.json'), false)
  assert.equal(warnings.length, 1)
  assert.match(warnings[0], /bad\.json/)
  assert.match(warnings[0], /schema/)
  assert.ok(warnings[0].includes(quarantined[0]))
})

test('a profile whose filename does not match its identity is quarantined', t => {
  const directory = temporaryDirectory(t)
  const identityId = '11111111-1111-4111-8111-111111111111'
  writeProfile(directory, identityId, 'Alice')
  fs.renameSync(path.join(directory, `${identityId}.json`), path.join(directory, 'stray.json'))
  const warnings = []
  const profiles = new ProfileStore(directory, { log: warning => warnings.push(warning) })
  assert.deepEqual(profiles.list(), [])
  assert.equal(fs.existsSync(path.join(directory, 'stray.json')), false)
  assert.equal(fs.readdirSync(directory).filter(name => name.startsWith('stray.json.invalid-')).length, 1)
  assert.equal(warnings.length, 1)
  assert.match(warnings[0], /stray\.json/)
  assert.match(warnings[0], /does not match identity/)
})

test('symlink profile entries are quarantined rather than followed', t => {
  const directory = temporaryDirectory(t)
  const identityId = '11111111-1111-4111-8111-111111111111'
  const target = path.join(directory, 'target')
  fs.writeFileSync(target, JSON.stringify({ schemaVersion: 1, identityId, name: 'Alice', desiredOnline: false }))
  const link = path.join(directory, `${identityId}.json`)
  try {
    fs.symlinkSync(target, link, process.platform === 'win32' ? 'file' : undefined)
  } catch (error) {
    if (process.platform === 'win32' && ['EPERM', 'EACCES'].includes(error.code)) return t.skip('Windows symlink privilege unavailable')
    throw error
  }
  const warnings = []
  const profiles = new ProfileStore(directory, { log: warning => warnings.push(warning) })
  assert.deepEqual(profiles.list(), [])
  assert.equal(fs.existsSync(target), true)
  assert.equal(fs.lstatSync(link, { throwIfNoEntry: false }), undefined)
  const quarantined = fs.readdirSync(directory).filter(name => name.startsWith(`${identityId}.json.invalid-`))
  assert.equal(quarantined.length, 1)
  assert.equal(fs.lstatSync(path.join(directory, quarantined[0])).isSymbolicLink(), true)
  assert.equal(warnings.length, 1)
  assert.match(warnings[0], /regular file/)
})

test('a duplicate profile name fails load without changing the profiles already in memory', t => {
  const directory = temporaryDirectory(t)
  const firstId = '11111111-1111-4111-8111-111111111111'
  const secondId = '22222222-2222-4222-8222-222222222222'
  writeProfile(directory, firstId, 'Alice')
  const profiles = new ProfileStore(directory)
  const before = profiles.list()
  const byId = profiles.byId
  const byName = profiles.byName
  writeProfile(directory, secondId, 'ALICE')
  assert.throws(() => profiles.load(), error => {
    assert.match(error.message, /Duplicate Endbot profile name/)
    assert.match(error.message, new RegExp(`${firstId}\\.json`))
    assert.match(error.message, new RegExp(`${secondId}\\.json`))
    return true
  })
  assert.deepEqual(profiles.list(), before)
  assert.equal(profiles.byId, byId)
  assert.equal(profiles.byName, byName)
  assert.equal(profiles.getByName('alice').identityId, firstId)
  assert.equal(profiles.getById(firstId).name, 'Alice')
  assert.equal(fs.readdirSync(directory).some(name => name.includes('.invalid-')), false)
})

test('create tolerates a stray invalid file and keeps existing profiles in memory', t => {
  const directory = temporaryDirectory(t)
  const profiles = new ProfileStore(directory)
  const alice = profiles.create('Alice')
  fs.writeFileSync(path.join(directory, 'bad.json'), '{}')
  const bob = profiles.create('Bob')
  assert.equal(profiles.getById(alice.identityId).name, 'Alice')
  assert.equal(profiles.getById(bob.identityId).name, 'Bob')
  assert.deepEqual(profiles.list().map(profile => profile.name), ['Alice', 'Bob'])
})

test('create refuses when a valid profile with the same name appears concurrently', t => {
  const directory = temporaryDirectory(t)
  const profiles = new ProfileStore(directory)
  writeProfile(directory, '11111111-1111-4111-8111-111111111111', 'Alice')
  assert.throws(() => profiles.create('ALICE'), error => {
    assert.equal(error.code, 'name_conflict')
    assert.match(error.message, /concurrently/)
    return true
  })
  assert.equal(profiles.getByName('Alice'), undefined)
})

test('forget removes only the selected profile', () => {
  const profiles = store()
  const alice = profiles.create('Alice')
  const bob = profiles.create('Bob')
  profiles.remove(alice.identityId)
  assert.equal(profiles.getByName('Alice'), undefined)
  assert.equal(profiles.getById(bob.identityId).name, 'Bob')
})

test('optional chunk radius persists through reload and rename and can return to inheritance', () => {
  const profiles = store()
  const alice = profiles.create('Alice')
  assert.equal('chunkRadius' in alice, false)
  profiles.update(alice.identityId, { chunkRadius: 12 })
  const reloaded = new ProfileStore(profiles.directory)
  const renamed = reloaded.update(alice.identityId, { name: 'Builder' })
  assert.equal(renamed.chunkRadius, 12)
  reloaded.update(alice.identityId, { chunkRadius: undefined })
  assert.equal('chunkRadius' in new ProfileStore(profiles.directory).getByName('Builder'), false)
  const persisted = JSON.parse(fs.readFileSync(path.join(profiles.directory, `${alice.identityId}.json`)))
  assert.equal('chunkRadius' in persisted, false)
})

test('invalid chunk radius updates are rejected and an invalid persisted profile is quarantined', () => {
  const profiles = store()
  const alice = profiles.create('Alice')
  for (const chunkRadius of [null, 1, 33, '12', 2.5, true]) {
    assert.throws(() => profiles.update(alice.identityId, { chunkRadius }), /chunkRadius/)
    assert.equal('chunkRadius' in profiles.getById(alice.identityId), false)
  }
  const filename = path.join(profiles.directory, `${alice.identityId}.json`)
  fs.writeFileSync(filename, JSON.stringify({ ...alice, chunkRadius: 0 }))
  const warnings = []
  const reloaded = new ProfileStore(profiles.directory, { log: warning => warnings.push(warning) })
  assert.equal(reloaded.getByName('Alice'), undefined)
  assert.equal(fs.existsSync(filename), false)
  assert.equal(fs.readdirSync(profiles.directory).filter(name => name.startsWith(`${alice.identityId}.json.invalid-`)).length, 1)
  assert.equal(warnings.length, 1)
  assert.match(warnings[0], /chunkRadius/)
})

test('a profile from a newer schema stops loading instead of being quarantined', t => {
  const directory = temporaryDirectory(t)
  const identityId = '11111111-1111-4111-8111-111111111111'
  const filename = path.join(directory, `${identityId}.json`)
  fs.writeFileSync(filename, JSON.stringify({ schemaVersion: 2, identityId, name: 'Future', desiredOnline: false }))
  const warnings = []
  assert.throws(() => new ProfileStore(directory, { log: warning => warnings.push(warning) }),
    /newer than this runtime supports/)
  assert.ok(fs.existsSync(filename))
  assert.deepEqual(warnings, [])
})
