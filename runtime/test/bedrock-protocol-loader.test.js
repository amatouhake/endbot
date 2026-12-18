// Copyright 2026 amatouhake and Endbot contributors
// SPDX-License-Identifier: Apache-2.0

import assert from 'node:assert/strict'
import { createRequire } from 'node:module'
import test from 'node:test'

const require = createRequire(import.meta.url)
const VERSION = '1.26.70'

test('the bedrock protocol loader returns one module for repeated and concurrent calls', async () => {
  const { loadBedrockProtocol } = await import('../src/bedrock-protocol-loader.js')
  const [first, second, third] = await Promise.all([
    loadBedrockProtocol(),
    loadBedrockProtocol(),
    loadBedrockProtocol()
  ])
  assert.strictEqual(first, second)
  assert.strictEqual(first, third)
  assert.strictEqual(await loadBedrockProtocol(), first)
  assert.equal(typeof first.createClient, 'function')
})

test('generated protocol source is reused without sharing protocol state', async t => {
  const { Compiler } = require('protodef')
  const compileProtoDefSync = Compiler.ProtoDefCompiler.prototype.compileProtoDefSync
  let compilations = 0
  let sourceGenerations = 0
  Compiler.ProtoDefCompiler.prototype.compileProtoDefSync = function (...args) {
    if (this.readCompiler.types.mcpe_packet) compilations += 1
    return compileProtoDefSync.apply(this, args)
  }
  const generate = new Map()
  for (const CompilerPart of [Compiler.SizeOfCompiler, Compiler.WriteCompiler, Compiler.ReadCompiler]) {
    generate.set(CompilerPart, CompilerPart.prototype.generate)
    CompilerPart.prototype.generate = function (...args) {
      if (this.types.mcpe_packet) sourceGenerations += 1
      return generate.get(CompilerPart).apply(this, args)
    }
  }
  t.after(() => {
    Compiler.ProtoDefCompiler.prototype.compileProtoDefSync = compileProtoDefSync
    for (const [CompilerPart, original] of generate) CompilerPart.prototype.generate = original
  })

  const { loadBedrockProtocol } = await import('../src/bedrock-protocol-loader.js')
  await loadBedrockProtocol()
  const transforms = require('bedrock-protocol/src/transforms/serializer.js')
  const firstDeserializer = transforms.createDeserializer(VERSION)
  const secondDeserializer = transforms.createDeserializer(VERSION)
  const firstSerializer = transforms.createSerializer(VERSION)
  const secondSerializer = transforms.createSerializer(VERSION)

  assert.equal(compilations, 1)
  assert.equal(sourceGenerations, 3)
  assert.notStrictEqual(firstDeserializer, secondDeserializer)
  assert.notStrictEqual(firstSerializer, secondSerializer)
  assert.notStrictEqual(firstDeserializer.proto, secondDeserializer.proto)
  assert.notStrictEqual(firstSerializer.proto, secondSerializer.proto)
  assert.notStrictEqual(firstDeserializer.proto.readCtx, secondDeserializer.proto.readCtx)
  assert.notStrictEqual(firstSerializer.proto.writeCtx, secondSerializer.proto.writeCtx)

  firstDeserializer.proto.setVariable('ShieldItemID', 123)
  assert.equal(firstDeserializer.proto.readCtx.ShieldItemID, 123)
  assert.equal(secondDeserializer.proto.readCtx.ShieldItemID, undefined)
  assert.equal(secondDeserializer.proto.writeCtx.ShieldItemID, undefined)
  assert.equal(secondDeserializer.proto.sizeOfCtx.ShieldItemID, undefined)

  const packet = { name: 'set_time', params: { time: 123 } }
  const wire = firstSerializer.createPacketBuffer(packet)
  assert.deepEqual(secondDeserializer.parsePacketBuffer(wire).data, packet)
})
