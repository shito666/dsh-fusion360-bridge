// Smoke test: no Fusion, no Harness runtime required.
// Verifies the bundle registers its seven tools and that the conservative safety
// defaults reject dangerous calls before anything reaches Fusion.
import assert from 'node:assert/strict'
import { mkdtempSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { apply, name, inject } from '../index.js'

assert.equal(name, 'dsh-fusion360-bridge')
assert.deepEqual(inject, ['tools'])

const defs = []
const ctx = { tools: { register: (definition) => { defs.push(definition); return () => {} } } }
const queueDir = mkdtempSync(join(tmpdir(), 'f360-smoke-'))
apply(ctx, { queueDir, autoProvision: false, allowLaunchFusion: false })

const byName = new Map(defs.map((definition) => [definition.name, definition]))
assert.deepEqual(
  [...byName.keys()].sort(),
  ['f360_documents', 'f360_exec', 'f360_export', 'f360_launch_fusion', 'f360_ping', 'f360_provision_addin', 'f360_state'],
)

const exec = byName.get('f360_exec')
await assert.rejects(() => exec.execute({}), /exactly one of "code" or "file"/)
await assert.rejects(() => exec.execute({ code: 'x = 1', file: 'x.py' }), /exactly one of "code" or "file"/)

const exportTool = byName.get('f360_export')
const existing = join(queueDir, 'already-there.step')
writeFileSync(existing, 'x')
await assert.rejects(() => exportTool.execute({ path: existing }), /refusing to overwrite existing file/)

const launch = byName.get('f360_launch_fusion')
await assert.rejects(() => launch.execute({}), /launching Fusion 360 is disabled/)

for (const definition of defs) {
  assert.equal(typeof definition.description, 'string')
  assert.equal(definition.parameters.type, 'object')
  assert.equal(typeof definition.execute, 'function')
  assert.equal(typeof definition.output.render, 'function')
}

console.log(`smoke ok: ${defs.length} tools, safety defaults enforced`)
