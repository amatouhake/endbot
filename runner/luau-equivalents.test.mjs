import test from 'node:test';
import assert from 'node:assert/strict';
import { existsSync } from 'node:fs';
import { readFile } from 'node:fs/promises';
import { executable, startRun } from './host.mjs';

const fixtures = JSON.parse(await readFile(
  new URL('../plugin/endbot/tests/fixtures/luau_equivalents.json', import.meta.url), 'utf8'));
const missingRunner = !existsSync(executable);

test('shared fixture lines emit the same typed operations', {
  skip: missingRunner ? 'native runner binary is absent' : false,
  timeout: 10000,
}, async () => {
  const received = [];
  const source = `params{}\n${fixtures.map(entry => entry.luau).join('\n')}`;
  const run = startRun(source, {}, {
    onOperation: event => {
      received.push({ target: event.target, operation: event.operation, params: event.params });
      return { ok: true };
    },
  });
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(received, fixtures.map(({ target, operation, params }) => ({ target, operation, params })));
});
