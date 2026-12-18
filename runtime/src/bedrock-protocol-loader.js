// Copyright 2026 amatouhake and Endbot contributors
// SPDX-License-Identifier: Apache-2.0

import { createRequire } from 'node:module'

const require = createRequire(import.meta.url)
// Resolved on first use, so the runtime still starts (and reports the problem) when the
// dependencies are missing, as it did when bedrock-protocol was imported lazily.
let serializerModulePath
let serializerRequire
let Serializer
let CompiledProtodef
let ProtoDefCompiler

function resolveDependencies () {
  if (serializerModulePath) return
  const modulePath = require.resolve('bedrock-protocol/src/transforms/serializer.js')
  const fromSerializer = createRequire(modulePath)
  const protodef = fromSerializer('protodef')
  ;({ Serializer } = protodef)
  ;({ CompiledProtodef, ProtoDefCompiler } = protodef.Compiler)
  serializerRequire = fromSerializer
  serializerModulePath = modulePath
}

const generatedSources = new Map()
const pregeneratedProtocols = new Map()
let serializerModule
let originalCreateProtocol
let originalCreateDeserializer
let ParserConstructor
let bedrockProtocol

// Upstream can use protocol code generated ahead of time when a package ships it.
// That path already makes an independent protocol on every call, so leave it as it is.
function hasPregeneratedProtocol (version) {
  let pregenerated = pregeneratedProtocols.get(version)
  if (pregenerated === undefined) {
    try {
      serializerRequire(`../../data/${version}/size.js`)
      pregenerated = true
    } catch {
      pregenerated = false
    }
    pregeneratedProtocols.set(version, pregenerated)
  }
  return pregenerated
}

function generateProtocolSource (version) {
  const protocol = serializerRequire('minecraft-data')('bedrock_' + version).protocol
  const compiler = new ProtoDefCompiler()
  compiler.addTypesToCompile(protocol.types)
  compiler.addTypes(serializerRequire('../datatypes/compiler-minecraft'))
  return {
    compiler,
    sizeOfCode: compiler.sizeOfCompiler.generate(),
    writeCode: compiler.writeCompiler.generate(),
    readCode: compiler.readCompiler.generate()
  }
}

function generatedProtocolSource (version) {
  let source = generatedSources.get(version)
  if (!source) {
    source = generateProtocolSource(version)
    generatedSources.set(version, source)
  }
  return source
}

// Every evaluation of the generated source returns functions closed over a new ctx.
// The source is shared; the CompiledProtodef and its mutable ctx never are.
function createIndependentProtocol (version) {
  if (hasPregeneratedProtocol(version)) return originalCreateProtocol(version)
  const source = generatedProtocolSource(version)
  return new CompiledProtodef(
    source.compiler.sizeOfCompiler.compile(source.sizeOfCode),
    source.compiler.writeCompiler.compile(source.writeCode),
    source.compiler.readCompiler.compile(source.readCode)
  )
}

function captureGeneratedSource (compiler) {
  const captured = { compiler }
  for (const [part, key] of [['sizeOfCompiler', 'sizeOfCode'], ['writeCompiler', 'writeCode'], ['readCompiler', 'readCode']]) {
    const generate = compiler[part].generate
    compiler[part].generate = (...args) => {
      const code = generate.apply(compiler[part], args)
      captured[key] = code
      return code
    }
  }
  return captured
}

// bedrock-protocol keeps its Parser class private. One upstream deserializer is
// built only to learn that constructor; its protocol is discarded. While that
// first compilation runs, capture the generated source it already produces so
// the same work seeds the cache.
function learnParserConstructor (version) {
  const compileProtoDefSync = ProtoDefCompiler.prototype.compileProtoDefSync
  let captured
  ProtoDefCompiler.prototype.compileProtoDefSync = function (...args) {
    if (this.readCompiler.types.mcpe_packet) captured = captureGeneratedSource(this)
    return compileProtoDefSync.apply(this, args)
  }
  try {
    const probe = originalCreateDeserializer(version)
    ParserConstructor = probe.constructor
    if (captured?.sizeOfCode && captured.writeCode && captured.readCode && !generatedSources.has(version)) {
      generatedSources.set(version, captured)
    }
  } finally {
    ProtoDefCompiler.prototype.compileProtoDefSync = compileProtoDefSync
  }
}

function createIndependentSerializer (version) {
  return new Serializer(createIndependentProtocol(version), 'mcpe_packet')
}

function createIndependentDeserializer (version) {
  if (!ParserConstructor) learnParserConstructor(version)
  return new ParserConstructor(createIndependentProtocol(version), 'mcpe_packet')
}

// client.js destructures these functions when it loads, so the exports have to
// be replaced before the bedrock-protocol entry point is required.
function installSerializerCompilation () {
  if (serializerModule) return serializerModule
  resolveDependencies()
  serializerModule = require(serializerModulePath)
  originalCreateProtocol = serializerModule.createProtocol
  originalCreateDeserializer = serializerModule.createDeserializer
  serializerModule.createSerializer = createIndependentSerializer
  serializerModule.createDeserializer = createIndependentDeserializer
  return serializerModule
}

export async function loadBedrockProtocol () {
  if (!bedrockProtocol) {
    installSerializerCompilation()
    bedrockProtocol = require('bedrock-protocol')
  }
  return bedrockProtocol
}

export async function warmUpBedrockProtocol ({ version, transport }) {
  await loadBedrockProtocol()
  // The first deserializer also exposes upstream's Parser constructor. Build it
  // first so that compilation seeds the generated-source cache.
  serializerModule.createDeserializer(version)
  serializerModule.createSerializer(version)
  if (transport === 'nethernet') {
    // nethernet is bedrock-protocol's dependency; resolve it from there, as the client does.
    createRequire(require.resolve('bedrock-protocol'))('nethernet/src/webrtc.js').getWebRTC()
  }
}
