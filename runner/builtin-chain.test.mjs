// The built-in `chain` script (core/src/endbot_core/builtin_scripts/chain.luau) driven through the
// standalone harness: a fake host answers operations and job waits, so no BDS is involved.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { startRun } from './host.mjs';

const source = readFileSync(new URL('../core/src/endbot_core/builtin_scripts/chain.luau', import.meta.url), 'utf8');

// A fake Bot: every continuing operation returns a job, and its wait ends with the reason `ends` gives.
function fakeBot({ refuse = {}, ends = {}, mining = 'completed' } = {}) {
  const calls = [];
  let nextId = 1;
  return {
    calls,
    options: {
      onOperation(event) {
        calls.push([event.operation, event.params]);
        if (refuse[event.operation]) return { ok: false, code: 'conflict', reason: refuse[event.operation] };
        const kind = { tp: 'tp', attack: 'attack', destroy: 'mining' }[event.operation];
        if (!kind || event.params.mode === 'stop') return { ok: true, code: 'ok' };
        const job = kind === 'mining' ? { kind } : { kind, ids: { 'uuid-alice': nextId++ } };
        return { ok: true, code: 'ok', job };
      },
      onWaitJob(event) {
        const kind = event.job.kind;
        calls.push(['wait', kind]);
        const end = ends[kind] ?? { tp: 'arrived', attack: 'count reached', mining: 'block count reached' }[kind];
        if (end === 'timeout') return { ok: false, code: 'timeout', reason: 'timeout', results: [] };
        const results = kind === 'mining'
          ? [{ name: 'Alice', ok: true, code: 'ok', reason: end, mining: { state: mining, reason: end } }]
          : [{ name: 'Alice', ok: true, code: 'ok', reason: end }];
        return { ok: true, code: 'ok', reason: end, results };
      },
      limits: { maxTicks: 100000, requestMs: 2000 },
    },
  };
}

const ops = calls => calls.filter(call => call[0] !== 'wait');

test('runs every step in order, waiting for each one to end', async () => {
  const fake = fakeBot();
  const run = startRun(source, { bot: 'Alice', steps: 'come; hit zombie 3; mine oak_log 10; give oak_log 10; stop' },
    fake.options);
  const end = await run.done;
  assert.equal(end.type, 'done', JSON.stringify(end));
  assert.deepEqual(fake.calls, [
    ['tp', { target: 'me' }], ['wait', 'tp'],
    ['attack', { target: '@zombie', count: 3 }], ['wait', 'attack'],
    ['destroy', { type: 'oak_log', count: 10 }], ['wait', 'mining'],
    ['tp', { target: 'me' }], ['wait', 'tp'], ['drop', { selector: 'oak_log', count: 10 }],
    ['stop', {}],
  ]);
  const logs = run.events.filter(e => e.type === 'log').map(e => e.message ?? e.text);
  assert.equal(logs.length, 6);
});

test('Japanese skill names, new lines and defaults', async () => {
  const fake = fakeBot();
  const run = startRun(source, { bot: 'Alice', steps: '来て\n掘って stone\n殴って 2 10\n渡して cobblestone' }, fake.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(ops(fake.calls), [
    ['tp', { target: 'me' }],
    ['destroy', { type: 'stone' }],
    ['attack', { target: '@nearest', count: 2, interval: 10 }],
    ['tp', { target: 'me' }], ['drop', { selector: 'cobblestone' }],
  ]);
});

test('every step is checked before anything runs', async () => {
  for (const [steps, message] of [
    ['come; fly 3', /step 2: unknown skill fly/],
    ['hit zombie; come', /step 1: hit without a count never ends/],
    ['mine', /step 1: mine needs a block type/],
    ['give all', /give needs one item type/],
    ['give 3', /give needs an item type/],
    ['hit zombie 0', /count must be/],
    ['mine stone 5 6', /mine <type> \[count\]/],
    ['come now', /come takes nothing/],
    [' ; ', /no steps/],
    [Array(17).fill('stop').join(';'), /at most 16 steps/],
  ]) {
    const fake = fakeBot();
    const run = startRun(source, { bot: 'Alice', steps }, fake.options);
    const end = await run.done;
    assert.equal(end.type, 'error', steps);
    assert.match(end.message, message, steps);
    assert.deepEqual(fake.calls, [], steps);
  }
});

test('a refused or interrupted step ends the chain and names the step', async () => {
  let fake = fakeBot({ refuse: { destroy: 'not_a_target' } });
  let run = startRun(source, { bot: 'Alice', steps: 'come; mine diamond_ore; give diamond 1' }, fake.options);
  let end = await run.done;
  assert.equal(end.type, 'error');
  assert.match(end.message, /Alice stopped at step 2\/3 \(mine diamond_ore\): not_a_target/);
  assert.deepEqual(ops(fake.calls).map(call => call[0]), ['tp', 'destroy']);

  // Someone stopped the Bot (another chain's `stop`, or /bot Alice stop): the attack ended early.
  fake = fakeBot({ ends: { attack: 'stopped' } });
  run = startRun(source, { bot: 'Alice', steps: 'hit zombie 5; come' }, fake.options);
  end = await run.done;
  assert.equal(end.type, 'error');
  assert.match(end.message, /step 1\/2 \(hit zombie 5\): stopped/);
  assert.deepEqual(ops(fake.calls).map(call => call[0]), ['attack']);

  // Mining that ended but did not complete (the mining job was canceled).
  fake = fakeBot({ ends: { mining: 'stopped' }, mining: 'canceled' });
  run = startRun(source, { bot: 'Alice', steps: 'mine stone 4' }, fake.options);
  end = await run.done;
  assert.match(end.message, /step 1\/1 \(mine stone 4\): stopped/);
});

test('a step that never ends in time is stopped and fails', async () => {
  const fake = fakeBot({ ends: { attack: 'timeout' } });
  const run = startRun(source, { bot: 'Alice', steps: 'hit zombie 1' }, fake.options);
  const end = await run.done;
  assert.equal(end.type, 'error');
  assert.match(end.message, /no zombie was hit in time/);
  assert.deepEqual(ops(fake.calls).at(-1), ['attack', { mode: 'stop' }]);
});

test('an endless hit as the last step keeps the run until the attack is stopped', async () => {
  const fake = fakeBot({ ends: { attack: 'stopped' } });
  const run = startRun(source, { bot: 'Alice', steps: 'come; hit' }, fake.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(ops(fake.calls), [['tp', { target: 'me' }], ['attack', { target: '@nearest', mode: 'continuous' }]]);
});

test('the built-in source fits the default script size limit with room to spare', () => {
  assert.ok(Buffer.byteLength(source) < 16384);
});
