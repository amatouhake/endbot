// The built-in `chain` script (core/src/endbot_core/builtin_scripts/chain.luau) driven through the
// standalone harness: a fake host answers operations and job waits, so no BDS is involved.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { startRun } from './host.mjs';

const source = readFileSync(new URL('../core/src/endbot_core/builtin_scripts/chain.luau', import.meta.url), 'utf8');

const qualified = name => (String(name).includes(':') ? String(name) : `minecraft:${name}`);
const bare = name => String(name ?? '').replace(/^minecraft:/, '');
const INTO = { intoX: 1, intoY: 64, intoZ: 2 };

const furnaceSlots = ({ input = null, fuel = null, output = null } = {}) => [
  { slot: '1', label: 'input', ...(input ?? {}) },
  { slot: '2', label: 'fuel', ...(fuel ?? {}) },
  { slot: '3', label: 'output', ...(output ?? {}) },
];

// A fake Bot: every continuing operation returns a job, and its wait ends with the reason `ends` gives.
// Furnaces are a small mutable model: `putLimits`/`putReasons` force partial puts, `take` forces a partial collect.
function fakeBot({ refuse = {}, ends = {}, mining = 'completed', slots = null, eat = false,
  furnace = {}, putLimits = {}, putReasons = {}, take = {} } = {}) {
  const calls = [];
  const jobWaits = [];
  const inventory = slots ?? [
    { slot: '1', name: 'minecraft:oak_log', count: 64 }, { slot: '2', name: 'minecraft:cobblestone', count: 64 },
  ];
  const slotsInFurnace = furnaceSlots(furnace);
  const containerData = kind => ({
    container: { type: qualified(kind ?? 'furnace'), x: 1, y: 64, z: 2, size: 3 },
    slots: slotsInFurnace,
  });
  const putAnswer = params => {
    const label = params.fuel === true ? 'fuel' : 'input';
    const slot = slotsInFurnace.find(row => row.label === label);
    const item = qualified(params.selector);
    const asked = params.count ?? 64;
    let count = 0;
    let reason = 'slot';
    if (!slot.name || bare(slot.name) === bare(item)) {
      count = Math.min(asked, putLimits[label] ?? asked);
      reason = count < asked ? (putReasons[label] ?? 'slot') : undefined;
    }
    if (count > 0) {
      slot.name = item;
      slot.count = (slot.count ?? 0) + count;
    }
    if (count === 0) {
      const text = reason === 'slot' ? 'its slot is full or holds another item' : 'the container is full';
      return { ok: false, code: 'conflict', reason: `put failed: Nothing moved: ${text}` };
    }
    return { ok: true, code: 'ok', data: {
      count, asked, moved: [{ item, count }], ...containerData(params.into), ...(reason ? { reason } : {}),
    } };
  };
  const takeAnswer = params => {
    const slot = slotsInFurnace.find(row => row.label === 'output');
    if (!slot.name || !(slot.count > 0)) {
      return { ok: false, code: 'not_found', reason: 'take failed: Nothing moved: there are no such items' };
    }
    const count = Math.min(slot.count, take.count ?? slot.count);
    const item = slot.name;
    slot.count -= count;
    if (slot.count === 0) {
      delete slot.name;
      delete slot.count;
    }
    return { ok: true, code: 'ok', data: {
      count, moved: [{ item, count }], ...containerData(params.from), ...(take.reason ? { reason: take.reason } : {}),
    } };
  };
  let nextId = 1;
  return {
    calls,
    jobWaits,
    options: {
      onOperation(event) {
        calls.push([event.operation, event.params]);
        if (refuse[event.operation]) return { ok: false, code: 'conflict', reason: refuse[event.operation] };
        if (event.operation === 'inventory') {
          // By default the Bot holds plenty of whatever it is asked to drop.
          return { ok: true, code: 'ok', data: { name: 'Alice', slots: inventory } };
        }
        if (event.operation === 'container') {
          return { ok: true, code: 'ok', data: containerData(event.params.target) };
        }
        if (event.operation === 'put') return putAnswer(event.params);
        if (event.operation === 'take') return takeAnswer(event.params);
        const kind = {
          tp: 'tp', goto: 'goto', attack: 'attack', destroy: 'mining', move: 'move', jump: 'jump', use: 'use',
        }[event.operation];
        if (!kind || event.params.mode === 'stop') return { ok: true, code: 'ok' };
        const job = kind === 'mining' ? { kind } : { kind, ids: { 'uuid-alice': nextId++ } };
        return { ok: true, code: 'ok', job };
      },
      onWaitJob(event) {
        const kind = event.job.kind;
        calls.push(['wait', kind]);
        jobWaits.push(event.timeout);
        if (kind === 'use' && eat) {
          const index = inventory.findIndex(slot => slot.name === 'minecraft:bread');
          if (index >= 0 && --inventory[index].count === 0) inventory.splice(index, 1);
        }
        const end = ends[kind] ?? {
          tp: 'arrived', goto: 'arrived', attack: 'count reached', mining: 'block count reached',
          move: 'duration elapsed', jump: 'count reached', use: 'completed',
        }[kind];
        if (end === 'timeout') return { ok: false, code: 'timeout', reason: 'timeout', results: [] };
        const results = kind === 'mining'
          ? [{ name: 'Alice', ok: true, code: 'ok', reason: end, mining: { state: mining, reason: end } }]
          : [{ name: 'Alice', ok: true, code: 'ok', reason: end }];
        return { ok: true, code: 'ok', reason: end, results };
      },
      onStopJob(event) {
        calls.push(['jobStop', event.job.kind]);
        return { ok: true, code: 'ok', reason: 'stopped', results: [] };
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
    ['goto', { target: 'me' }], ['wait', 'goto'],
    ['attack', { target: '@zombie', count: 3 }], ['wait', 'attack'],
    ['destroy', { type: 'minecraft:oak_log', count: 10, tool: 'best' }], ['wait', 'mining'],
    ['goto', { target: 'me' }], ['wait', 'goto'], ['inventory', {}],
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
    ['goto', { target: 'me' }],
    ['destroy', { type: 'minecraft:stone', tool: 'best' }],
    ['attack', { target: '@nearest', count: 2, interval: 10 }],
    ['goto', { target: 'me' }], ['inventory', {}], ['drop', { selector: 'minecraft:cobblestone', count: 1 }],
  ]);
});

test('come walks to whoever started the run', async () => {
  const fake = fakeBot();
  const run = startRun(source, { bot: 'Alice', steps: 'come' }, fake.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(fake.calls, [['goto', { target: 'me' }], ['wait', 'goto']]);
  assert.deepEqual(fake.jobWaits, [200]);
});

test('come teleports after a walk ends because it cannot get there', async () => {
  const fake = fakeBot({ ends: { goto: 'too_far' } });
  const run = startRun(source, { bot: 'Alice', steps: 'come' }, fake.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(fake.calls, [
    ['goto', { target: 'me' }], ['wait', 'goto'], ['tp', { target: 'me' }], ['wait', 'tp'],
  ]);
  assert.ok(run.events.some(event => event.type === 'log'
    && (event.message ?? event.text) === 'Alice: cannot walk there (too_far); teleporting'));
});

test('come teleports when the walk start is refused because it cannot get there', async () => {
  for (const reason of ['too_far', 'no_path', 'node_limit', 'read timeout']) {
    const fake = fakeBot({ refuse: { goto: reason } });
    const run = startRun(source, { bot: 'Alice', steps: 'come' }, fake.options);
    assert.equal((await run.done).type, 'done', reason);
    assert.deepEqual(fake.calls, [['goto', { target: 'me' }], ['tp', { target: 'me' }], ['wait', 'tp']], reason);
    assert.ok(run.events.some(event => event.type === 'log'
      && (event.message ?? event.text) === `Alice: cannot walk there (${reason}); teleporting`), reason);
  }
});

test('come does not teleport when the walk ends for another reason', async () => {
  const fake = fakeBot({ ends: { goto: 'stuck' } });
  const run = startRun(source, { bot: 'Alice', steps: 'come' }, fake.options);
  const end = await run.done;
  assert.equal(end.type, 'error');
  assert.match(end.message, /step 1\/1 \(come\): stuck/);
  assert.deepEqual(fake.calls, [['goto', { target: 'me' }], ['wait', 'goto']]);
});

test('come stops the goto job when its wait budget runs out', async () => {
  const fake = fakeBot({ ends: { goto: 'timeout' } });
  const run = startRun(source, { bot: 'Alice', steps: 'come' }, fake.options);
  const end = await run.done;
  assert.equal(end.type, 'error');
  assert.match(end.message, /step 1\/1 \(come\): the walk did not finish in time/);
  assert.deepEqual(fake.jobWaits, [...Array(18).fill(200), 100]);
  assert.equal(fake.calls.filter(call => call[0] === 'wait' && call[1] === 'goto').length, 19);
  assert.deepEqual(fake.calls.at(-1), ['jobStop', 'goto']);
  assert.equal(ops(fake.calls).some(call => call[0] === 'tp'), false);
});

test('come fails a walk start refused for another reason without teleporting', async () => {
  const fake = fakeBot({ refuse: { goto: 'permission denied' } });
  const run = startRun(source, { bot: 'Alice', steps: 'come' }, fake.options);
  const end = await run.done;
  assert.equal(end.type, 'error');
  assert.match(end.message, /step 1\/1 \(come\): permission denied/);
  assert.deepEqual(fake.calls, [['goto', { target: 'me' }]]);
});

test('tp teleports to whoever started the run and waits for arrival', async () => {
  const fake = fakeBot();
  const run = startRun(source, { bot: 'Alice', steps: 'tp' }, fake.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(fake.calls, [['tp', { target: 'me' }], ['wait', 'tp']]);
  assert.deepEqual(fake.jobWaits, [200]);
});

test('tp aliases parse and run', async () => {
  const fake = fakeBot();
  const steps = ['teleport', 'テレポートして', 'テレポート', 'ワープして', 'ワープ'].join(';');
  const run = startRun(source, { bot: 'Alice', steps }, fake.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(ops(fake.calls), Array.from({ length: 5 }, () => ['tp', { target: 'me' }]));
  assert.equal(fake.calls.filter(call => call[0] === 'wait' && call[1] === 'tp').length, 5);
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
    ['tp now', /tp takes nothing/],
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
    ['smelt', /step 1: smelt needs an item type/],
    ['smelt all', /step 1: smelt needs one item type, not all/],
    ['smelt stack', /step 1: smelt needs one item type, not stack/],
    ['smelt offhand', /step 1: smelt needs one item type, not offhand/],
    ['smelt 3', /step 1: smelt needs an item type/],
    ['smelt raw_iron 0', /step 1: smelt: invalid count 0/],
    ['smelt raw_iron 65', /step 1: smelt: invalid count 65/],
    ['smelt raw_iron 8 furnace', /step 1: smelt <item> \[count\] \[in furnace\|blast_furnace\|smoker\]/],
    ['collect furnace', /step 1: collect \[from furnace\|blast_furnace\|smoker\]/],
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
  assert.deepEqual(ops(fake.calls).map(call => call[0]), ['goto', 'destroy']);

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
  assert.deepEqual(ops(fake.calls).map(call => call[0]), ['goto', 'inventory']);

  fake = fakeBot({ slots: [{ slot: '1', name: 'minecraft:oak_log', count: 32 }] });
  run = startRun(source, { bot: 'Alice', steps: 'give oak_log' }, fake.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(ops(fake.calls).at(-1), ['drop', { selector: 'minecraft:oak_log', count: 1 }]);
});

test('give drops nothing and does not teleport when the player target moves or is lost', async () => {
  for (const reason of ['target moved', 'target lost']) {
    const fake = fakeBot({ ends: { goto: reason } });
    const run = startRun(source, { bot: 'Alice', steps: 'give oak_log 2' }, fake.options);
    const end = await run.done;
    assert.equal(end.type, 'error', reason);
    assert.ok(end.message.includes(`step 1/1 (give oak_log 2): ${reason}`), end.message);
    assert.deepEqual(fake.calls, [['goto', { target: 'me' }], ['wait', 'goto']], reason);
  }
});

test('smelt and collect forms and Japanese aliases parse and run', async () => {
  for (const steps of [
    'smelt raw_iron 8 in furnace; collect from furnace',
    '焼いて raw_iron 8; 取り出して',
  ]) {
    const fake = fakeBot({
      slots: [
        { slot: '1', name: 'minecraft:raw_iron', count: 8 }, { slot: '2', name: 'minecraft:coal', count: 1 },
      ],
      furnace: { output: { name: 'minecraft:iron_ingot', count: 8 } },
    });
    const run = startRun(source, { bot: 'Alice', steps }, fake.options);
    assert.equal((await run.done).type, 'done', steps);
    assert.deepEqual(ops(fake.calls), [
      ['inventory', {}], ['container', { target: 'furnace' }],
      ['put', { selector: 'minecraft:raw_iron', count: 8, ...INTO, input: true }],
      ['put', { selector: 'minecraft:coal', count: 1, ...INTO, fuel: true }],
      ['take', { selector: 'all', from: 'furnace' }],
    ], steps);
  }
});

test('smelt keeps the resolved furnace coordinates for both puts', async () => {
  const fake = fakeBot({ slots: [
    { slot: '1', name: 'minecraft:raw_iron', count: 8 }, { slot: '2', name: 'minecraft:coal', count: 1 },
  ] });
  const run = startRun(source, { bot: 'Alice', steps: 'smelt raw_iron 8' }, fake.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(ops(fake.calls).slice(2), [
    ['put', { selector: 'minecraft:raw_iron', count: 8, ...INTO, input: true }],
    ['put', { selector: 'minecraft:coal', count: 1, ...INTO, fuel: true }],
  ]);
});

test('smelt uses one coal for eight items and six planks for eight items', async () => {
  for (const [fuel, amount] of [['coal', 1], ['oak_planks', 6]]) {
    const fake = fakeBot({ slots: [
      { slot: '1', name: 'minecraft:raw_iron', count: 8 }, { slot: '2', name: `minecraft:${fuel}`, count: amount },
    ] });
    const run = startRun(source, { bot: 'Alice', steps: 'smelt raw_iron 8' }, fake.options);
    assert.equal((await run.done).type, 'done', fuel);
    assert.deepEqual(ops(fake.calls).at(-1), [
      'put', { selector: `minecraft:${fuel}`, count: amount, ...INTO, fuel: true },
    ]);
  }
});

test('fuel is planned for the input already in the slot plus the new count', async () => {
  const fake = fakeBot({
    slots: [
      { slot: '1', name: 'minecraft:raw_iron', count: 8 }, { slot: '2', name: 'minecraft:coal', count: 2 },
    ],
    furnace: { input: { name: 'minecraft:raw_iron', count: 3 } },
  });
  const run = startRun(source, { bot: 'Alice', steps: 'smelt raw_iron 8' }, fake.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(ops(fake.calls).at(-1), [
    'put', { selector: 'minecraft:coal', count: 2, ...INTO, fuel: true },
  ]);
});

test('crimson planks do not burn, so later oak planks are chosen', async () => {
  const fake = fakeBot({ slots: [
    { slot: '1', name: 'minecraft:raw_iron', count: 8 },
    { slot: '2', name: 'minecraft:crimson_planks', count: 6 },
    { slot: '3', name: 'minecraft:oak_planks', count: 6 },
  ] });
  const run = startRun(source, { bot: 'Alice', steps: 'smelt raw_iron 8' }, fake.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(ops(fake.calls).at(-1), [
    'put', { selector: 'minecraft:oak_planks', count: 6, ...INTO, fuel: true },
  ]);
});

test('a log is not used as its own fuel', async () => {
  const fake = fakeBot({ slots: [
    { slot: '1', name: 'minecraft:oak_log', count: 64 }, { slot: '2', name: 'minecraft:birch_log', count: 6 },
  ] });
  const run = startRun(source, { bot: 'Alice', steps: 'smelt oak_log 8' }, fake.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(ops(fake.calls).at(-1), [
    'put', { selector: 'minecraft:birch_log', count: 6, ...INTO, fuel: true },
  ]);
});

test('enough fuel already in the furnace means no fuel is put', async () => {
  const fake = fakeBot({
    slots: [{ slot: '1', name: 'minecraft:raw_iron', count: 8 }],
    furnace: { fuel: { name: 'minecraft:coal', count: 1 } },
  });
  const run = startRun(source, { bot: 'Alice', steps: 'smelt raw_iron 8' }, fake.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(ops(fake.calls), [
    ['inventory', {}], ['container', { target: 'furnace' }],
    ['put', { selector: 'minecraft:raw_iron', count: 8, ...INTO, input: true }],
  ]);
});

test('fuel already in the slot is topped up with the same type only', async () => {
  let fake = fakeBot({
    slots: [
      { slot: '1', name: 'minecraft:raw_iron', count: 24 }, { slot: '2', name: 'minecraft:charcoal', count: 5 },
      { slot: '3', name: 'minecraft:coal', count: 5 },
    ],
    furnace: { fuel: { name: 'minecraft:charcoal', count: 1 } },
  });
  let run = startRun(source, { bot: 'Alice', steps: 'smelt raw_iron 24' }, fake.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(ops(fake.calls).at(-1), [
    'put', { selector: 'minecraft:charcoal', count: 2, ...INTO, fuel: true },
  ]);

  fake = fakeBot({
    slots: [{ slot: '1', name: 'minecraft:raw_iron', count: 24 }, { slot: '2', name: 'minecraft:coal', count: 5 }],
    furnace: { fuel: { name: 'minecraft:charcoal', count: 1 } },
  });
  run = startRun(source, { bot: 'Alice', steps: 'smelt raw_iron 24' }, fake.options);
  const end = await run.done;
  assert.equal(end.type, 'error');
  assert.match(end.message, /the fuel slot holds charcoal; carry more of it/);
  assert.deepEqual(ops(fake.calls), [['inventory', {}], ['container', { target: 'furnace' }]]);
});

test('smelt with no fuel moves nothing', async () => {
  const fake = fakeBot({ slots: [
    { slot: '1', name: 'minecraft:raw_iron', count: 8 }, { slot: '2', name: 'minecraft:cobblestone', count: 64 },
  ] });
  const run = startRun(source, { bot: 'Alice', steps: 'smelt raw_iron 8' }, fake.options);
  const end = await run.done;
  assert.equal(end.type, 'error');
  assert.match(end.message, /no fuel for 8 raw_iron \(coal, charcoal, planks, logs\.\.\.\)/);
  assert.deepEqual(ops(fake.calls), [['inventory', {}], ['container', { target: 'furnace' }]]);
});

test('smelt holding fewer than the count moves nothing', async () => {
  const fake = fakeBot({ slots: [
    { slot: '1', name: 'minecraft:raw_iron', count: 3 }, { slot: '2', name: 'minecraft:coal', count: 1 },
  ] });
  const run = startRun(source, { bot: 'Alice', steps: 'smelt raw_iron 8' }, fake.options);
  const end = await run.done;
  assert.equal(end.type, 'error');
  assert.match(end.message, /has 3 raw_iron, not 8/);
  assert.deepEqual(ops(fake.calls), [['inventory', {}]]);
});

test('a busy furnace names what is in its input', async () => {
  const fake = fakeBot({
    slots: [
      { slot: '1', name: 'minecraft:raw_iron', count: 8 }, { slot: '2', name: 'minecraft:coal', count: 1 },
    ],
    furnace: { input: { name: 'minecraft:cobblestone', count: 2 } },
  });
  const run = startRun(source, { bot: 'Alice', steps: 'smelt raw_iron 8' }, fake.options);
  const end = await run.done;
  assert.equal(end.type, 'error');
  assert.match(end.message, /the furnace is busy with cobblestone/);
  assert.deepEqual(ops(fake.calls), [
    ['inventory', {}], ['container', { target: 'furnace' }],
    ['put', { selector: 'minecraft:raw_iron', count: 8, ...INTO, input: true }],
  ]);
});

test('a partial input put fails without putting fuel', async () => {
  const fake = fakeBot({
    slots: [
      { slot: '1', name: 'minecraft:raw_iron', count: 8 }, { slot: '2', name: 'minecraft:coal', count: 1 },
    ],
    putLimits: { input: 5 },
  });
  const run = startRun(source, { bot: 'Alice', steps: 'smelt raw_iron 8' }, fake.options);
  const end = await run.done;
  assert.equal(end.type, 'error');
  assert.match(end.message, /only 5 of 8 went in \(slot\)/);
  assert.deepEqual(ops(fake.calls), [
    ['inventory', {}], ['container', { target: 'furnace' }],
    ['put', { selector: 'minecraft:raw_iron', count: 8, ...INTO, input: true }],
  ]);
});

test('a partial fuel put fails after the input is in', async () => {
  const fake = fakeBot({
    slots: [
      { slot: '1', name: 'minecraft:raw_iron', count: 8 }, { slot: '2', name: 'minecraft:oak_planks', count: 6 },
    ],
    putLimits: { fuel: 5 },
  });
  const run = startRun(source, { bot: 'Alice', steps: 'smelt raw_iron 8' }, fake.options);
  const end = await run.done;
  assert.equal(end.type, 'error');
  assert.match(end.message, /input in, but fuel: slot/);
  assert.deepEqual(ops(fake.calls), [
    ['inventory', {}], ['container', { target: 'furnace' }],
    ['put', { selector: 'minecraft:raw_iron', count: 8, ...INTO, input: true }],
    ['put', { selector: 'minecraft:oak_planks', count: 6, ...INTO, fuel: true }],
  ]);
});

test('smelt count defaults when in names the block', async () => {
  const fake = fakeBot({ slots: [
    { slot: '1', name: 'minecraft:raw_iron', count: 1 }, { slot: '2', name: 'minecraft:coal', count: 1 },
  ] });
  const run = startRun(source, { bot: 'Alice', steps: 'smelt raw_iron in smoker' }, fake.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(ops(fake.calls), [
    ['inventory', {}], ['container', { target: 'smoker' }],
    ['put', { selector: 'minecraft:raw_iron', count: 1, ...INTO, input: true }],
    ['put', { selector: 'minecraft:coal', count: 1, ...INTO, fuel: true }],
  ]);
});

test('smelt accepts a blast furnace', async () => {
  const fake = fakeBot({ slots: [
    { slot: '1', name: 'minecraft:raw_iron', count: 8 }, { slot: '2', name: 'minecraft:coal', count: 1 },
  ] });
  const run = startRun(source, { bot: 'Alice', steps: 'smelt raw_iron 8 in blast_furnace' }, fake.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(ops(fake.calls), [
    ['inventory', {}], ['container', { target: 'blast_furnace' }],
    ['put', { selector: 'minecraft:raw_iron', count: 8, ...INTO, input: true }],
    ['put', { selector: 'minecraft:coal', count: 1, ...INTO, fuel: true }],
  ]);
});

test('collect takes the output and logs it, including a partial move reason', async () => {
  let fake = fakeBot({ furnace: { output: { name: 'minecraft:iron_ingot', count: 3 } } });
  let run = startRun(source, { bot: 'Alice', steps: 'collect' }, fake.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(ops(fake.calls), [['take', { selector: 'all', from: 'furnace' }]]);
  assert.ok(run.events.some(event => event.type === 'log'
    && (event.message ?? event.text) === 'collected iron_ingot x3'));

  fake = fakeBot({
    furnace: { output: { name: 'minecraft:iron_ingot', count: 3 } },
    take: { count: 2, reason: 'full' },
  });
  run = startRun(source, { bot: 'Alice', steps: 'collect from smoker' }, fake.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(ops(fake.calls), [['take', { selector: 'all', from: 'smoker' }]]);
  assert.ok(run.events.some(event => event.type === 'log'
    && (event.message ?? event.text) === 'collected iron_ingot x2 (full)'));
});

test('collect with nothing in the output fails without taking anything', async () => {
  const fake = fakeBot();
  const run = startRun(source, { bot: 'Alice', steps: 'collect' }, fake.options);
  const end = await run.done;
  assert.equal(end.type, 'error');
  assert.match(end.message, /nothing to collect/);
  assert.deepEqual(ops(fake.calls), [['take', { selector: 'all', from: 'furnace' }]]);
});

test('unknown furnace kinds are refused while parsing, with the step number', async () => {
  for (const [steps, message] of [
    ['come; smelt raw_iron 8 in dropper', /step 2: smelt: unknown furnace kind dropper/],
    ['come; collect from dropper', /step 2: collect: unknown furnace kind dropper/],
  ]) {
    const fake = fakeBot();
    const run = startRun(source, { bot: 'Alice', steps }, fake.options);
    const end = await run.done;
    assert.equal(end.type, 'error');
    assert.match(end.message, message);
    assert.deepEqual(fake.calls, []);
  }
});

test('an endless hit as the last step keeps the run until the attack is stopped', async () => {
  const fake = fakeBot({ ends: { attack: 'stopped' } });
  const run = startRun(source, { bot: 'Alice', steps: 'come; hit' }, fake.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(ops(fake.calls), [['goto', { target: 'me' }], ['attack', { target: '@nearest', mode: 'continuous' }]]);
});

test('the built-in source fits half the hard source cap with room to spare', () => {
  assert.ok(Buffer.byteLength(source) < 32768);
});
