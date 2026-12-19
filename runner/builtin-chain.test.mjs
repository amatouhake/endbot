// The built-in `chain` script (core/src/endbot_core/builtin_scripts/chain.luau) driven through the
// standalone harness: a fake host answers operations and job waits, so no BDS is involved.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { startRun } from './host.mjs';

const source = readFileSync(new URL('../core/src/endbot_core/builtin_scripts/chain.luau', import.meta.url), 'utf8');

// A fake Bot: every continuing operation returns a job, and its wait ends with the reason `ends` gives.
function fakeBot({ refuse = {}, ends = {}, mining = 'completed', slots = null, eat = false } = {}) {
  const calls = [];
  const inventory = slots ?? [
    { slot: '1', name: 'minecraft:oak_log', count: 64 }, { slot: '2', name: 'minecraft:cobblestone', count: 64 },
  ];
  let nextId = 1;
  return {
    calls,
    options: {
      onOperation(event) {
        calls.push([event.operation, event.params]);
        if (refuse[event.operation]) return { ok: false, code: 'conflict', reason: refuse[event.operation] };
        if (event.operation === 'inventory') {
          // By default the Bot holds plenty of whatever it is asked to drop.
          return { ok: true, code: 'ok', data: { name: 'Alice', slots: inventory } };
        }
        const kind = {
          tp: 'tp', attack: 'attack', destroy: 'mining', move: 'move', jump: 'jump', use: 'use',
        }[event.operation];
        if (!kind || event.params.mode === 'stop') return { ok: true, code: 'ok' };
        const job = kind === 'mining' ? { kind } : { kind, ids: { 'uuid-alice': nextId++ } };
        return { ok: true, code: 'ok', job };
      },
      onWaitJob(event) {
        const kind = event.job.kind;
        calls.push(['wait', kind]);
        if (kind === 'use' && eat) {
          const index = inventory.findIndex(slot => slot.name === 'minecraft:bread');
          if (index >= 0 && --inventory[index].count === 0) inventory.splice(index, 1);
        }
        const end = ends[kind] ?? {
          tp: 'arrived', attack: 'count reached', mining: 'block count reached',
          move: 'duration elapsed', jump: 'count reached', use: 'completed',
        }[kind];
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

function clockedRun(fake, start, drift = 0) {
  let time = start;
  const waits = [];
  let timeReads = 0;
  return {
    waits,
    timeReads: () => timeReads,
    options: {
      ...fake.options,
      onWait(event) {
        time = (time + event.ticks + drift) % 24000;
        waits.push(event.ticks);
      },
      onWorldTime() {
        timeReads += 1;
        return { ok: true, code: 'ok', data: { time, phase: 'day' } };
      },
    },
  };
}

test('runs every step in order, waiting for each one to end', async () => {
  const fake = fakeBot();
  const run = startRun(source, { bot: 'Alice', steps: 'come; hit zombie 3; mine oak_log 10; give oak_log 10; stop' },
    fake.options);
  const end = await run.done;
  assert.equal(end.type, 'done', JSON.stringify(end));
  assert.deepEqual(fake.calls, [
    ['tp', { target: 'me' }], ['wait', 'tp'],
    ['attack', { target: '@zombie', count: 3 }], ['wait', 'attack'],
    ['destroy', { type: 'minecraft:oak_log', count: 10, tool: 'best' }], ['wait', 'mining'],
    ['tp', { target: 'me' }], ['wait', 'tp'], ['inventory', {}],
    ['drop', { selector: 'minecraft:oak_log', count: 10 }],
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
    ['destroy', { type: 'minecraft:stone', tool: 'best' }],
    ['attack', { target: '@nearest', count: 2, interval: 10 }],
    ['tp', { target: 'me' }], ['inventory', {}], ['drop', { selector: 'minecraft:cobblestone', count: 1 }],
  ]);
});

test('new skill forms and Japanese aliases parse and run', async () => {
  const fake = fakeBot({ eat: true, slots: [
    { slot: '1', name: 'minecraft:cobblestone', count: 64 }, { slot: '2', name: 'minecraft:bread', count: 1 },
  ] });
  const clock = clockedRun(fake, 0);
  const steps = [
    '見て', 'こっち見て', 'ジャンプ', '跳んで 2', '歩いて 前 2', 'walk back', 'walk 左', 'walk 右',
    '持って bread', '捨てて cobblestone 2', '食べて', '待って 1',
  ].join(';');
  const run = startRun(source, { bot: 'Alice', steps }, clock.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(ops(fake.calls), [
    ['look', { target: 'me' }], ['look', { target: 'me' }],
    ['jump', { count: 1 }], ['jump', { count: 2 }],
    ['move', { direction: 'forward', ticks: 40 }], ['move', { direction: 'backward', ticks: 20 }],
    ['move', { direction: 'left', ticks: 20 }], ['move', { direction: 'right', ticks: 20 }],
    ['hold', { item: 'minecraft:bread' }], ['inventory', {}], ['drop', { selector: 'minecraft:cobblestone', count: 2 }],
    ['inventory', {}], ['hold', { item: 'minecraft:bread' }], ['use', { hold: 40 }], ['inventory', {}],
  ]);
  assert.deepEqual(clock.waits, [20]);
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
    ['stop; look now', /step 2: look takes nothing/],
    ['stop; jump 0', /step 2: jump: count must be 1-64/],
    ['stop; jump 65', /step 2: jump: count must be 1-64/],
    ['stop; jump often', /step 2: jump: count must be 1-64/],
    ['stop; jump 2 extra', /step 2: jump \[count\]/],
    ['stop; walk', /step 2: walk needs a direction/],
    ['stop; walk north', /step 2: walk: direction/],
    ['stop; walk forward 0', /step 2: walk: seconds must be 1-10/],
    ['stop; walk forward 11', /step 2: walk: seconds must be 1-10/],
    ['stop; walk forward 2 extra', /step 2: walk <forward\|back\|left\|right> \[seconds\]/],
    ['stop; hold', /step 2: hold needs an item type/],
    ['stop; hold bread 2', /step 2: hold <item>/],
    ['stop; drop all', /step 2: drop needs one item type, not all/],
    ['stop; drop stack', /step 2: drop needs one item type, not stack/],
    ['stop; drop offhand', /step 2: drop needs one item type, not offhand/],
    ['stop; drop head', /step 2: drop needs one item type, not head/],
    ['stop; drop 3', /step 2: drop needs an item type/],
    ['stop; drop bread 0', /step 2: drop: invalid count 0/],
    ['stop; drop bread 1.5', /step 2: drop: invalid count 1\.5/],
    ['stop; eat now', /step 2: eat takes nothing/],
    ['stop; wait', /step 2: wait needs seconds or morning, noon, evening or night/],
    ['stop; wait 0', /step 2: wait: seconds must be 1-600/],
    ['stop; wait 601', /step 2: wait: seconds must be 1-600/],
    ['stop; wait someday', /step 2: wait: seconds must be 1-600/],
    ['stop; wait 1 extra', /step 2: wait <seconds\|morning\|noon\|evening\|night>/],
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

test('a step that never ends in time fails and leaves the stop to the run cleanup', async () => {
  for (const [steps, ends, message, last] of [
    ['hit zombie 1', { attack: 'timeout' }, /no zombie was hit in time/, 'attack'],
    ['mine stone 2', { mining: 'timeout' }, /not done in time/, 'destroy'],
  ]) {
    const fake = fakeBot({ ends });
    const run = startRun(source, { bot: 'Alice', steps }, fake.options);
    const end = await run.done;
    assert.equal(end.type, 'error');
    assert.match(end.message, message);
    // An explicit stop could end a newer command; cleanup stops only what this run still owns.
    assert.deepEqual(ops(fake.calls).map(call => call[0]), [last]);
  }
});

test('types are namespaced, so a type is never read as a command word', async () => {
  const fake = fakeBot();
  const run = startRun(source, { bot: 'Alice', steps: 'mine once; mine Continuous 2' }, fake.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(ops(fake.calls), [
    ['destroy', { type: 'minecraft:once', tool: 'best' }],
    ['destroy', { type: 'minecraft:continuous', count: 2, tool: 'best' }],
  ]);
});

test('look faces whoever started the run at once', async () => {
  const fake = fakeBot();
  const run = startRun(source, { bot: 'Alice', steps: 'look' }, fake.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(fake.calls, [['look', { target: 'me' }]]);
});

test('jump waits until its count is reached', async () => {
  let fake = fakeBot();
  let run = startRun(source, { bot: 'Alice', steps: 'jump 3' }, fake.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(fake.calls, [['jump', { count: 3 }], ['wait', 'jump']]);

  fake = fakeBot({ ends: { jump: 'stopped' } });
  run = startRun(source, { bot: 'Alice', steps: 'jump 3' }, fake.options);
  const end = await run.done;
  assert.equal(end.type, 'error');
  assert.match(end.message, /step 1\/1 \(jump 3\): stopped/);
});

test('walk moves in the requested direction for that many seconds', async () => {
  const fake = fakeBot();
  const run = startRun(source, { bot: 'Alice', steps: 'walk back 2' }, fake.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(fake.calls, [
    ['move', { direction: 'backward', ticks: 40 }], ['wait', 'move'],
  ]);
});

test('hold holds the item at once', async () => {
  const fake = fakeBot();
  const run = startRun(source, { bot: 'Alice', steps: 'hold iron_sword' }, fake.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(fake.calls, [['hold', { item: 'minecraft:iron_sword' }]]);
});

test('drop drops where the bot stands without coming first', async () => {
  const fake = fakeBot();
  const run = startRun(source, { bot: 'Alice', steps: 'drop oak_log 2' }, fake.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(ops(fake.calls), [['inventory', {}], ['drop', { selector: 'minecraft:oak_log', count: 2 }]]);
});

test('drop holding fewer than the count drops nothing and stops the chain', async () => {
  const fake = fakeBot({ slots: [{ slot: '1', name: 'minecraft:cobblestone', count: 3 }] });
  const run = startRun(source, { bot: 'Alice', steps: 'drop cobblestone 5; walk forward' }, fake.options);
  const end = await run.done;
  assert.equal(end.type, 'error');
  assert.match(end.message, /step 1\/2 \(drop cobblestone 5\): has 3 cobblestone, not 5/);
  assert.deepEqual(ops(fake.calls), [['inventory', {}]]);
});

test('eat holds the first food, uses it long enough and confirms one went down', async () => {
  let fake = fakeBot({ eat: true, slots: [
    { slot: '1', name: 'minecraft:cobblestone', count: 64 }, { slot: '4', name: 'minecraft:bread', count: 2 },
  ] });
  let run = startRun(source, { bot: 'Alice', steps: 'eat' }, fake.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(ops(fake.calls), [
    ['inventory', {}], ['hold', { item: 'minecraft:bread' }], ['use', { hold: 40 }], ['inventory', {}],
  ]);

  fake = fakeBot({ slots: [{ slot: '1', name: 'minecraft:cobblestone', count: 64 }] });
  run = startRun(source, { bot: 'Alice', steps: 'eat' }, fake.options);
  let end = await run.done;
  assert.equal(end.type, 'error');
  assert.match(end.message, /step 1\/1 \(eat\): no food to eat/);
  assert.deepEqual(ops(fake.calls), [['inventory', {}]]);

  fake = fakeBot({ slots: [{ slot: '1', name: 'minecraft:bread', count: 1 }] });
  run = startRun(source, { bot: 'Alice', steps: 'eat' }, fake.options);
  end = await run.done;
  assert.equal(end.type, 'error');
  assert.match(end.message, /step 1\/1 \(eat\): could not eat \(full\?\)/);

  fake = fakeBot({ eat: true, ends: { use: 'stopped' }, slots: [{ slot: '1', name: 'minecraft:bread', count: 1 }] });
  run = startRun(source, { bot: 'Alice', steps: 'eat' }, fake.options);
  assert.equal((await run.done).type, 'done');

  fake = fakeBot({ ends: { use: 'stopped' }, slots: [{ slot: '1', name: 'minecraft:bread', count: 1 }] });
  run = startRun(source, { bot: 'Alice', steps: 'eat' }, fake.options);
  end = await run.done;
  assert.equal(end.type, 'error');
  assert.match(end.message, /step 1\/1 \(eat\): stopped/);
});

test('wait seconds pauses in slices no longer than the wait slice', async () => {
  const fake = fakeBot();
  const clock = clockedRun(fake, 0);
  const run = startRun(source, { bot: 'Alice', steps: 'wait 11' }, clock.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(clock.waits, [200, 20]);
  assert.equal(clock.timeReads(), 0);
});

test('wait for a time of day polls the world time in slices', async () => {
  const fake = fakeBot();
  const clock = clockedRun(fake, 1000);
  const run = startRun(source, { bot: 'Alice', steps: 'wait noon' }, clock.options);
  assert.equal((await run.done).type, 'done');
  assert.equal(clock.waits.length, 25);
  assert.ok(clock.waits.every(ticks => ticks <= 200));
  assert.equal(clock.timeReads(), 26);
});

test('wait morning crosses midnight without waiting another day', async () => {
  const fake = fakeBot();
  const clock = clockedRun(fake, 23990);
  const run = startRun(source, { bot: 'Alice', steps: 'wait morning' }, clock.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(clock.waits, [20]);
  assert.equal(clock.timeReads(), 2);
});

test('wait for a time of day still ends when world time runs ahead of the waits and wraps past the start', async () => {
  // Starts just after noon; each wait lets the world run 81 ticks beyond it, so an observation can land just past the
  // start time on the next day. The target was passed, so the wait must end, not time out.
  const fake = fakeBot();
  const clock = clockedRun(fake, 6001, 81);
  const run = startRun(source, { bot: 'Alice', steps: 'wait noon; jump' }, clock.options);
  assert.equal((await run.done).type, 'done');
  assert.ok(clock.waits.reduce((sum, ticks) => sum + ticks, 0) < 24000);
});

test('every named time of day parses and an already reached time ends at once', async () => {
  for (const [word, time] of [['morning', 0], ['noon', 6000], ['evening', 12000], ['night', 13000]]) {
    const fake = fakeBot();
    const clock = clockedRun(fake, time);
    const run = startRun(source, { bot: 'Alice', steps: `wait ${word}` }, clock.options);
    assert.equal((await run.done).type, 'done', word);
    assert.deepEqual(clock.waits, [], word);
    assert.equal(clock.timeReads(), 1, word);
  }
});

test('give hands over exactly the amount, or nothing', async () => {
  let fake = fakeBot({ slots: [{ slot: '1', name: 'minecraft:oak_log', count: 3 },
    { slot: '5', name: 'minecraft:oak_log', count: 1 }] });
  let run = startRun(source, { bot: 'Alice', steps: 'give oak_log 10; mine stone' }, fake.options);
  let end = await run.done;
  assert.equal(end.type, 'error');
  assert.match(end.message, /step 1\/2 \(give oak_log 10\): has 4 oak_log, not 10/);
  assert.deepEqual(ops(fake.calls).map(call => call[0]), ['tp', 'inventory']);

  fake = fakeBot({ slots: [{ slot: '1', name: 'minecraft:oak_log', count: 32 }] });
  run = startRun(source, { bot: 'Alice', steps: 'give oak_log' }, fake.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(ops(fake.calls).at(-1), ['drop', { selector: 'minecraft:oak_log', count: 1 }]);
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
