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
// Furnaces, chests and barrels are small mutable models; `after` keeps a job active for that many waits first.
function fakeBot({ refuse = {}, ends = {}, mining = 'completed', slots = null, eat = false,
  furnace = {}, putLimits = {}, putReasons = {}, take = {}, craft = null, containers = {},
  miningStatus = {}, after = {}, visibleBlocks = {}, onGoto = null, position = null,
  blockTypeAt = null, drops = null, lost = [] } = {}) {
  const calls = [];
  const jobWaits = [];
  const activeAfter = { ...after };
  const inventory = slots ?? [
    { slot: '1', name: 'minecraft:oak_log', count: 64 }, { slot: '2', name: 'minecraft:cobblestone', count: 64 },
  ];
  const numericSlot = row => /^[1-9]\d*$/.test(String(row.slot)) && Number(row.slot) <= 36;
  const addInventory = (item, count) => {
    item = qualified(item);
    let left = count;
    for (const row of inventory) {
      if (!numericSlot(row) || row.name !== item || !(row.count < 64)) continue;
      const moved = Math.min(left, 64 - row.count);
      row.count += moved;
      left -= moved;
    }
    for (let number = 1; number <= 36 && left > 0; number += 1) {
      let row = inventory.find(entry => String(entry.slot) === String(number));
      if (row?.count > 0) continue;
      if (!row) {
        row = { slot: String(number), count: 0 };
        inventory.push(row);
      }
      const moved = Math.min(left, 64);
      row.name = item;
      row.count = moved;
      left -= moved;
    }
    return count - left;
  };
  const removeInventory = (selector, count, mainOnly = false) => {
    const label = String(selector);
    if (/^[1-9]\d*$/.test(label) && Number(label) <= 36) {
      const row = inventory.find(entry => String(entry.slot) === label);
      const moved = Math.min(row?.count ?? 0, count ?? row?.count ?? 0);
      if (row) {
        row.count -= moved;
        if (row.count === 0) {
          delete row.name;
          delete row.count;
        }
      }
      return moved;
    }
    const item = qualified(selector);
    let left = count;
    for (const row of inventory) {
      if ((mainOnly && !numericSlot(row)) || row.name !== item || !(row.count > 0)) continue;
      const moved = Math.min(left, row.count);
      row.count -= moved;
      left -= moved;
      if (row.count === 0) {
        delete row.name;
        delete row.count;
      }
      if (left === 0) break;
    }
    return count - left;
  };
  const slotsInFurnace = furnaceSlots(furnace);
  const containerData = kind => ({
    container: { type: qualified(kind ?? 'furnace'), x: 1, y: 64, z: 2, size: 3 },
    slots: slotsInFurnace,
  });
  const boxes = {
    chest: (containers.chest ?? []).map(row => ({ ...row })),
    barrel: (containers.barrel ?? []).map(row => ({ ...row })),
  };
  const boxData = kind => ({
    container: { type: qualified(kind), x: 1, y: 64, z: 2, size: kind === 'chest' ? 54 : 27 },
    slots: boxes[kind],
  });
  const putInBox = (rows, item, count) => {
    let left = count;
    while (left > 0) {
      let row = rows.find(entry => entry.name === item && entry.count < 64) ?? rows.find(entry => !entry.name);
      if (!row) {
        row = { slot: String(rows.length + 1), count: 0 };
        rows.push(row);
      }
      const moved = Math.min(left, 64 - (row.count ?? 0));
      row.name = item;
      row.count = (row.count ?? 0) + moved;
      left -= moved;
    }
  };
  const boxPut = params => {
    const kind = params.into;
    const rows = boxes[kind];
    if (params.selector === 'all') {
      const sources = inventory.filter(row => numericSlot(row) && row.count > 0);
      const asked = sources.reduce((sum, row) => sum + row.count, 0);
      const count = Math.min(asked, putLimits[kind] ?? asked);
      if (count === 0) {
        return { ok: false, code: 'conflict', reason: 'put failed: Nothing moved: the container is full' };
      }
      let left = count;
      const moved = new Map();
      for (const source of sources) {
        const amount = Math.min(left, source.count);
        if (amount === 0) break;
        putInBox(rows, source.name, amount);
        removeInventory(source.slot, amount);
        moved.set(source.name, (moved.get(source.name) ?? 0) + amount);
        left -= amount;
      }
      const reason = count < asked ? (putReasons[kind] ?? 'full') : undefined;
      return { ok: true, code: 'ok', data: {
        count, asked, moved: [...moved].map(([item, total]) => ({ item, count: total })),
        ...boxData(kind), ...(reason ? { reason } : {}),
      } };
    }
    const item = qualified(params.selector);
    const asked = params.count ?? 64;
    const count = Math.min(asked, putLimits[kind] ?? asked);
    if (count === 0) {
      return { ok: false, code: 'conflict', reason: 'put failed: Nothing moved: the container is full' };
    }
    putInBox(rows, item, count);
    removeInventory(item, count, true);
    const reason = count < asked ? (putReasons[kind] ?? 'full') : undefined;
    return { ok: true, code: 'ok', data: {
      count, asked, moved: [{ item, count }], ...boxData(kind), ...(reason ? { reason } : {}),
    } };
  };
  const boxTake = params => {
    const kind = params.from;
    const item = qualified(params.selector);
    const rows = boxes[kind];
    const there = rows.filter(row => row.name === item).reduce((sum, row) => sum + row.count, 0);
    if (there === 0) {
      return { ok: false, code: 'not_found', reason: 'take failed: Nothing moved: there are no such items' };
    }
    const asked = params.count ?? there;
    const count = Math.min(there, asked);
    let left = count;
    for (const row of rows) {
      if (row.name !== item) continue;
      const moved = Math.min(left, row.count);
      row.count -= moved;
      left -= moved;
      if (row.count === 0) {
        delete row.name;
        delete row.count;
      }
      if (left === 0) break;
    }
    addInventory(item, count);
    const reason = count < asked ? (take.reason ?? 'missing') : undefined;
    return { ok: true, code: 'ok', data: {
      count, asked, moved: [{ item, count }], ...boxData(kind), ...(reason ? { reason } : {}),
    } };
  };
  const putAnswer = params => {
    if (params.into === 'chest' || params.into === 'barrel') return boxPut(params);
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
    if (params.from === 'chest' || params.from === 'barrel') return boxTake(params);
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
  let destroying = null;
  return {
    calls,
    jobWaits,
    inventory,
    boxes,
    options: {
      onOperation(event) {
        if (event.operation === 'entities' && drops === null) {
          return { ok: true, code: 'ok', data: { name: 'Alice', entities: [] } };  // nothing lies on the ground
        }
        calls.push([event.operation, event.params]);
        const refusal = typeof refuse[event.operation] === 'function'
          ? refuse[event.operation](event, calls) : refuse[event.operation];
        if (refusal) {
          if (typeof refusal === 'object') {
            return { ok: false, code: refusal.code ?? 'conflict', reason: refusal.reason };
          }
          return { ok: false, code: 'conflict', reason: refusal };
        }
        if (event.operation === 'inventory') {
          // By default the Bot holds plenty of whatever it is asked to drop.
          return { ok: true, code: 'ok', data: { name: 'Alice', slots: inventory } };
        }
        if (event.operation === 'container') {
          return { ok: true, code: 'ok', data: containerData(event.params.target) };
        }
        if (event.operation === 'put') return putAnswer(event.params);
        if (event.operation === 'take') return takeAnswer(event.params);
        if (event.operation === 'craft') {
          if (craft) return craft(event.params);
          const asked = event.params.count ?? 1;
          return { ok: true, code: 'ok', data: { made: asked, crafts: 1, asked } };
        }
        if (event.operation === 'status') {
          const detail = typeof miningStatus === 'function' ? miningStatus() : miningStatus;
          return { ok: true, code: 'ok', data: { name: 'Alice', position: position ?? { x: 0, y: 64, z: 0 },
            mining: { active: true, state: 'active', blocksBroken: 0, ...detail } } };
        }
        if (event.operation === 'drop') {
          const slotDrop = /^[1-9]\d*$/.test(String(event.params.selector));
          removeInventory(event.params.selector, slotDrop ? undefined : event.params.count ?? 1);
        }
        if (event.operation === 'block') {
          const type = blockTypeAt ? blockTypeAt(event.params.x, event.params.y, event.params.z)
            : (event.params.y < 64 ? 'minecraft:stone' : 'minecraft:air');
          return { ok: true, code: 'ok', data: { ...event.params, type, reachable: false } };
        }
        if (event.operation === 'blocks') {
          const rows = typeof visibleBlocks === 'function' ? visibleBlocks(event.params)
            : (Array.isArray(visibleBlocks) ? visibleBlocks : visibleBlocks[event.params.type] ?? []);
          return { ok: true, code: 'ok', data: {
            type: event.params.type, radius: 8, blocks: rows.map(row => ({ ...row })),
          } };
        }
        if (event.operation === 'entities') {
          return { ok: true, code: 'ok', data: { name: 'Alice', entities: drops(calls).map(row => ({ ...row })) } };
        }
        if (event.operation === 'goto' && onGoto) {
          const problem = onGoto(event.params);
          if (problem) return { ok: false, code: 'conflict', reason: problem };
        }
        const kind = {
          tp: 'tp', goto: 'goto', attack: 'attack', destroy: 'mining', move: 'move', jump: 'jump', use: 'use',
        }[event.operation];
        if (!kind || event.params.mode === 'stop') return { ok: true, code: 'ok' };
        if (kind === 'mining') destroying = { type: event.params.type, count: event.params.count ?? 1 };
        const job = kind === 'mining' ? { kind } : { kind, ids: { 'uuid-alice': nextId++ } };
        return { ok: true, code: 'ok', job };
      },
      onWaitJob(event) {
        const kind = event.job.kind;
        calls.push(['wait', kind]);
        jobWaits.push(event.timeout);
        if (activeAfter[kind] > 0) {
          activeAfter[kind] -= 1;
          return { ok: false, code: 'timeout', reason: 'timeout', results: [] };
        }
        if (kind === 'use' && eat) {
          const index = inventory.findIndex(slot => slot.name === 'minecraft:bread');
          if (index >= 0 && --inventory[index].count === 0) inventory.splice(index, 1);
        }
        let end = ends[kind] ?? {
          tp: 'arrived', goto: 'arrived', attack: 'count reached', mining: 'block count reached',
          move: 'duration elapsed', jump: 'count reached', use: 'completed',
        }[kind];
        if (typeof end === 'function') end = end(calls);
        if (end === 'timeout') {
          const detail = typeof miningStatus === 'function' ? miningStatus() : miningStatus;
          const results = kind === 'mining' ? [{ name: 'Alice', ok: false, code: 'timeout', reason: 'timeout',
            mining: { active: true, state: 'active', blocksBroken: 0, ...detail } }] : [];
          return { ok: false, code: 'timeout', reason: 'timeout', results };
        }
        // `lost` is how many of each batch in turn never reach the inventory.
        if (kind === 'mining' && destroying?.type) {
          const arrived = destroying.count - (lost.shift() ?? 0);
          if (arrived > 0) addInventory(destroying.type, arrived);
        }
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
// Without the inventory reads by which `mine` counts what arrived.
const acts = calls => ops(calls).filter(call => call[0] !== 'inventory');
const firstMineWaits = () => calls => (
  calls.filter(call => call[0] === 'destroy').length === 1 ? 'timeout' : 'block count reached'
);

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
    ['inventory', {}], ['destroy', { type: 'minecraft:oak_log', count: 10, tool: 'best' }], ['wait', 'mining'],
    ['inventory', {}],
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
    ['mine stone 5 6', /mine <block> \[count\|until night\|morning\|full\]/],
    ['come now', /come takes nothing/],
    ['tp now', /tp takes nothing/],
    ['stop; look now', /step 2: look takes nothing/],
    ['stop; jump 0', /step 2: jump: count must be 1-64/],
    ['stop; jump 65', /step 2: jump: count must be 1-64/],
    ['stop; jump often', /step 2: jump: count must be 1-64/],
    ['stop; jump 2 extra', /step 2: jump \[count\]/],
    ['stop; walk', /step 2: walk needs a direction/],
    ['stop; walk north', /step 2: walk: direction/],
    ['stop; walk forward 0', /step 2: walk: seconds must be 1-600 or forever/],
    ['stop; walk forward 601', /step 2: walk: seconds must be 1-600 or forever/],
    ['stop; walk forward 2 extra', /step 2: walk <forward\|back\|left\|right> \[seconds\|forever\]/],
    ['walk forward forever; come', /step 1: walk forever never ends/],
    ['stop; hold', /step 2: hold needs an item type/],
    ['stop; hold bread 2', /step 2: hold <item>/],
    ['stop; drop all', /step 2: drop needs one item type, not all/],
    ['stop; drop stack', /step 2: drop needs one item type, not stack/],
    ['stop; drop offhand', /step 2: drop needs one item type, not offhand/],
    ['stop; drop head', /step 2: drop needs one item type, not head/],
    ['stop; drop 3', /step 2: drop needs an item type/],
    ['stop; drop bread 0', /step 2: drop: invalid count 0/],
    ['stop; drop bread 1.5', /step 2: drop: invalid count 1\.5/],
    ['stop; drop bread 1 extra', /step 2: drop <item> \[count\|all\]/],
    ['stop; give bread 1 extra', /step 2: give <item> \[count\|all\]/],
    ['stop; eat now', /step 2: eat takes nothing/],
    ['stop; wait', /step 2: wait needs seconds or morning, noon, evening or night/],
    ['stop; wait 0', /step 2: wait: seconds must be 1-600/],
    ['stop; wait 601', /step 2: wait: seconds must be 1-600/],
    ['stop; wait someday', /step 2: wait: seconds must be 1-600/],
    ['stop; wait 1 extra', /step 2: wait <seconds\|morning\|noon\|evening\|night>/],
    ['hit zombie forever; come', /step 1: hit without a count never ends/],
    ['hit zombie forever 10', /hit \[entity\] \[count \[every\]\|forever\]/],
    ['craft', /step 1: craft needs an item type/],
    ['craft all', /step 1: craft needs one item type, not all/],
    ['craft oak_planks 0', /step 1: craft: count must be 1-64/],
    ['craft oak_planks 65', /step 1: craft: count must be 1-64/],
    ['craft oak_planks 1 extra', /step 1: craft <item> \[count\]/],
    ['put stone', /step 1: put <item> <count\|all> \[into chest\|barrel\]/],
    ['give everything 1', /step 1: give everything/],
    ['drop everything all', /step 1: drop everything/],
    ['put everything all', /step 1: put everything \[into chest\|barrel\]/],
    ['put everything into dropper', /step 1: put: container must be chest or barrel/],
    ['put all 1', /step 1: put needs one item type, not all/],
    ['put stone 0', /step 1: put: count must be 1-3456 or all/],
    ['put stone 3457', /step 1: put: count must be 1-3456 or all/],
    ['put stone 1 chest', /step 1: put <item> <count\|all> \[into chest\|barrel\]/],
    ['put stone 1 into dropper', /step 1: put: container must be chest or barrel/],
    ['take stone', /step 1: take <item> <count\|all> \[from chest\|barrel\]/],
    ['take stack 1', /step 1: take needs one item type, not stack/],
    ['take stone 0', /step 1: take: count must be 1-3456 or all/],
    ['take stone 3457', /step 1: take: count must be 1-3456 or all/],
    ['take stone 1 into chest', /step 1: take <item> <count\|all> \[from chest\|barrel\]/],
    ['take stone 1 from dropper', /step 1: take: container must be chest or barrel/],
    ['mine stone until noon', /step 1: mine: until must be night, morning or full/],
    ['mine stone until full extra', /step 1: mine <block> \[count\|until night\|morning\|full\]/],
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
    assert.deepEqual(acts(fake.calls).map(call => call[0]), [last]);
  }
});

test('types are namespaced, so a type is never read as a command word', async () => {
  const fake = fakeBot();
  const run = startRun(source, { bot: 'Alice', steps: 'mine once; mine Continuous 2' }, fake.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(acts(fake.calls), [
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
    { slot: 'offhand', name: 'minecraft:raw_iron', count: 5 },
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

test('craft walks to a visible table when none is in reach', async () => {
  const table = { x: 8, y: 64, z: 0, distance: 8, reachable: false };
  const craftCalls = [];
  const fake = fakeBot({
    visibleBlocks: { 'minecraft:crafting_table': [table] },
    craft(params) {
      craftCalls.push({ ...params });
      if (!params.at) {
        return { ok: false, code: 'invalid_argument', reason: 'needs a table',
          data: { reason: 'needs_crafting_table' } };
      }
      if (!table.reachable) {
        return { ok: false, code: 'invalid_argument', reason: 'No crafting_table in sight within 6 blocks' };
      }
      return { ok: true, code: 'ok', data: { made: 1, crafts: 1, asked: 1 } };
    },
    onGoto(params) {
      if (params.x === 7 && params.y === 64 && params.z === 0) table.reachable = true;
    },
  });
  const run = startRun(source, { bot: 'Alice', steps: 'craft iron_pickaxe' }, fake.options);
  const end = await run.done;
  assert.equal(end.type, 'done', end.message);
  assert.deepEqual(craftCalls, [
    { item: 'minecraft:iron_pickaxe', count: 1 },
    { item: 'minecraft:iron_pickaxe', count: 1, at: 'crafting_table' },
    { item: 'minecraft:iron_pickaxe', count: 1, at: 'crafting_table' },
  ]);
  assert.equal(ops(fake.calls).filter(call => call[0] === 'goto').length, 1);
});

test('smelt walks to a visible furnace when none is in reach', async () => {
  const furnace = { x: 8, y: 64, z: 0, distance: 8, reachable: false };
  const fake = fakeBot({
    slots: [
      { slot: '1', name: 'minecraft:raw_iron', count: 8 }, { slot: '2', name: 'minecraft:coal', count: 1 },
    ],
    visibleBlocks: { 'minecraft:furnace': [furnace] },
    refuse: { container() {
      return furnace.reachable ? null
        : { code: 'invalid_argument', reason: 'No furnace in sight within 6 blocks' };
    } },
    onGoto(params) {
      if (params.x === 7 && params.y === 64 && params.z === 0) furnace.reachable = true;
    },
  });
  const run = startRun(source, { bot: 'Alice', steps: 'smelt raw_iron 8' }, fake.options);
  const end = await run.done;
  assert.equal(end.type, 'done', end.message);
  assert.equal(ops(fake.calls).filter(call => call[0] === 'container').length, 2);
  assert.equal(ops(fake.calls).filter(call => call[0] === 'goto').length, 1);
  assert.deepEqual(ops(fake.calls).filter(call => call[0] === 'blocks').map(call => call[1].type), [
    'minecraft:furnace', 'minecraft:lit_furnace', 'minecraft:furnace', 'minecraft:lit_furnace',
  ]);
});

test('put and take walk to a visible chest when none is in reach', async () => {
  for (const operation of ['put', 'take']) {
    const chest = { x: 8, y: 64, z: 0, distance: 8, reachable: false };
    const fake = fakeBot({
      slots: [{ slot: '1', name: 'minecraft:cobblestone', count: 5 }],
      containers: { chest: [{ slot: '1', name: 'minecraft:cobblestone', count: 5 }] },
      visibleBlocks: { 'minecraft:chest': [chest] },
      refuse: { [operation]() {
        return chest.reachable ? null : { code: 'invalid_argument', reason: 'No chest in sight within 6 blocks' };
      } },
      onGoto(params) {
        if (params.x === 7 && params.y === 64 && params.z === 0) chest.reachable = true;
      },
    });
    const run = startRun(source, { bot: 'Alice', steps: `${operation} cobblestone 1` }, fake.options);
    const end = await run.done;
    assert.equal(end.type, 'done', `${operation}: ${end.message}`);
    assert.equal(ops(fake.calls).filter(call => call[0] === operation).length, 2, operation);
    assert.equal(ops(fake.calls).filter(call => call[0] === 'goto').length, 1, operation);
  }
});

test('collect walks to a visible furnace when none is in reach', async () => {
  const furnace = { x: 8, y: 64, z: 0, distance: 8, reachable: false };
  const fake = fakeBot({
    furnace: { output: { name: 'minecraft:iron_ingot', count: 3 } },
    visibleBlocks: { 'minecraft:furnace': [furnace] },
    refuse: { take() {
      return furnace.reachable ? null
        : { code: 'invalid_argument', reason: 'No furnace in sight within 6 blocks' };
    } },
    onGoto(params) {
      if (params.x === 7 && params.y === 64 && params.z === 0) furnace.reachable = true;
    },
  });
  const run = startRun(source, { bot: 'Alice', steps: 'collect' }, fake.options);
  const end = await run.done;
  assert.equal(end.type, 'done', end.message);
  assert.equal(ops(fake.calls).filter(call => call[0] === 'take').length, 2);
  assert.equal(ops(fake.calls).filter(call => call[0] === 'goto').length, 1);
});

test('a station walk no_path skips that station and tries the next', async () => {
  const first = { x: 8, y: 64, z: 0, distance: 8, reachable: false };
  const second = { x: 10, y: 64, z: 2, distance: 10, reachable: false };
  const fake = fakeBot({
    visibleBlocks: { 'minecraft:crafting_table': [first, second] },
    craft(params) {
      if (!params.at) {
        return { ok: false, code: 'invalid_argument', reason: 'needs a table',
          data: { reason: 'needs_crafting_table' } };
      }
      if (!second.reachable) {
        return { ok: false, code: 'invalid_argument', reason: 'No crafting_table in sight within 6 blocks' };
      }
      return { ok: true, code: 'ok', data: { made: 1, crafts: 1, asked: 1 } };
    },
    onGoto(params) {
      if (params.z === first.z && params.x >= first.x - 3 && params.x < first.x) return 'no_path';
      if (params.x === second.x - 1 && params.z === second.z - 1) second.reachable = true;
      return null;
    },
  });
  const run = startRun(source, { bot: 'Alice', steps: 'craft iron_pickaxe' }, fake.options);
  const end = await run.done;
  assert.equal(end.type, 'done', end.message);
  assert.deepEqual(ops(fake.calls).filter(call => call[0] === 'goto'), [
    ['goto', { x: 7, y: 64, z: 0 }],
    ['goto', { x: 6, y: 64, z: 0 }],
    ['goto', { x: 5, y: 64, z: 0 }],
    ['goto', { x: 9, y: 64, z: 1 }],
  ]);
});

test('a stopped or replaced station walk ends the step instead of skipping the station', async () => {
  for (const reason of ['stopped', 'replaced']) {
    const table = { x: 8, y: 64, z: 0, distance: 8, reachable: false };
    const craftCalls = [];
    const fake = fakeBot({
      visibleBlocks: { 'minecraft:crafting_table': [table] },
      ends: { goto: reason },
      craft(params) {
        craftCalls.push({ ...params });
        if (!params.at) {
          return { ok: false, code: 'invalid_argument', reason: 'needs a table',
            data: { reason: 'needs_crafting_table' } };
        }
        return { ok: false, code: 'invalid_argument', reason: 'No crafting_table in sight within 6 blocks' };
      },
    });
    const run = startRun(source, { bot: 'Alice', steps: 'craft iron_pickaxe' }, fake.options);
    const end = await run.done;
    assert.equal(end.type, 'error');
    assert.match(end.message, new RegExp(`${reason}$`));
    assert.equal(ops(fake.calls).filter(call => call[0] === 'goto').length, 1, reason);
    assert.equal(craftCalls.filter(params => params.at).length, 1, reason);
  }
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
  assert.deepEqual(ops(fake.calls), [
    ['goto', { target: 'me' }], ['attack', { target: '@nearest', mode: 'continuous' }],
  ]);
});

test('craft retries a table recipe in reach without walking, and reports shortfalls', async () => {
  let fake = fakeBot();
  let run = startRun(source, { bot: 'Alice', steps: 'craft oak_planks 4' }, fake.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(ops(fake.calls), [['craft', { item: 'minecraft:oak_planks', count: 4 }]]);

  const craftCalls = [];
  fake = fakeBot({ craft(params) {
    craftCalls.push(params);
    if (!params.at) {
      // The message is in the caller's language; only the data reason decides the retry.
      return { ok: false, code: 'invalid_argument', reason: 'iron_pickaxe には作業台が必要です',
        data: { reason: 'needs_crafting_table' } };
    }
    return { ok: true, code: 'ok', data: { made: 1, crafts: 1, asked: 1 } };
  } });
  run = startRun(source, { bot: 'Alice', steps: 'craft iron_pickaxe' }, fake.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(craftCalls, [
    { item: 'minecraft:iron_pickaxe', count: 1 },
    { item: 'minecraft:iron_pickaxe', count: 1, at: 'crafting_table' },
  ]);
  assert.deepEqual(ops(fake.calls), [
    ['craft', { item: 'minecraft:iron_pickaxe', count: 1 }],
    ['craft', { item: 'minecraft:iron_pickaxe', count: 1, at: 'crafting_table' }],
  ]);

  const missing = 'Not enough ingredients for oak_planks: one craft takes oak_log x1';
  fake = fakeBot({ craft: () => ({ ok: false, code: 'not_found', reason: missing }) });
  run = startRun(source, { bot: 'Alice', steps: 'craft oak_planks 4' }, fake.options);
  let end = await run.done;
  assert.equal(end.type, 'error');
  assert.match(end.message, /one craft takes oak_log x1/);

  fake = fakeBot({ craft: () => ({ ok: true, code: 'ok',
    data: { made: 2, crafts: 1, asked: 4, reason: 'missing' } }) });
  run = startRun(source, { bot: 'Alice', steps: 'craft oak_planks 4' }, fake.options);
  end = await run.done;
  assert.equal(end.type, 'error');
  assert.match(end.message, /made 2 oak_planks, not 4 \(missing\)/);
});

test('craft aliases parse and the count defaults to one', async () => {
  const fake = fakeBot();
  const run = startRun(source, { bot: 'Alice', steps: '作って stick; クラフト oak_planks 4' }, fake.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(ops(fake.calls), [
    ['craft', { item: 'minecraft:stick', count: 1 }],
    ['craft', { item: 'minecraft:oak_planks', count: 4 }],
  ]);
});

test('put moves a number or everything into the chosen container', async () => {
  const fake = fakeBot({ slots: [{ slot: '1', name: 'minecraft:cobblestone', count: 5 }] });
  const steps = '入れて cobblestone 1 INTO CHEST; put cobblestone 2; しまって cobblestone ALL INTO BARREL';
  const run = startRun(source, { bot: 'Alice', steps }, fake.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(ops(fake.calls), [
    ['inventory', {}],
    ['put', { selector: 'minecraft:cobblestone', count: 1, into: 'chest' }],
    ['inventory', {}],
    ['put', { selector: 'minecraft:cobblestone', count: 2, into: 'chest' }],
    ['inventory', {}],
    ['put', { selector: 'minecraft:cobblestone', count: 2, into: 'barrel' }],
  ]);
});

test('put refuses missing or insufficient items before anything moves', async () => {
  let fake = fakeBot({ slots: [{ slot: '1', name: 'minecraft:cobblestone', count: 3 }] });
  let run = startRun(source, { bot: 'Alice', steps: 'put stone all' }, fake.options);
  let end = await run.done;
  assert.equal(end.type, 'error');
  assert.match(end.message, /has no stone/);
  assert.deepEqual(ops(fake.calls), [['inventory', {}]]);

  fake = fakeBot({ slots: [
    { slot: '1', name: 'minecraft:stone', count: 3 }, { slot: 'offhand', name: 'minecraft:stone', count: 5 },
  ] });
  run = startRun(source, { bot: 'Alice', steps: 'put stone 8' }, fake.options);
  end = await run.done;
  assert.equal(end.type, 'error');
  assert.match(end.message, /has 3 stone, not 8/);
  assert.deepEqual(ops(fake.calls), [['inventory', {}]]);
});

test('a partial put fails naming how many went in', async () => {
  const fake = fakeBot({
    slots: [{ slot: '1', name: 'minecraft:stone', count: 5 }],
    putLimits: { chest: 2 }, putReasons: { chest: 'full' },
  });
  const run = startRun(source, { bot: 'Alice', steps: 'put stone 4' }, fake.options);
  const end = await run.done;
  assert.equal(end.type, 'error');
  assert.match(end.message, /only 2 of 4 went in \(full\)/);
  assert.deepEqual(ops(fake.calls), [
    ['inventory', {}],
    ['put', { selector: 'minecraft:stone', count: 4, into: 'chest' }],
  ]);
});

test('take moves a number or everything from the chosen container', async () => {
  const fake = fakeBot({ containers: {
    chest: [{ slot: '1', name: 'minecraft:cobblestone', count: 10 }],
    barrel: [{ slot: '1', name: 'minecraft:cobblestone', count: 6 }],
  } });
  const steps = 'take cobblestone 4; 取って cobblestone ALL FROM BARREL';
  const run = startRun(source, { bot: 'Alice', steps }, fake.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(ops(fake.calls), [
    ['take', { selector: 'minecraft:cobblestone', count: 4, from: 'chest' }],
    ['take', { selector: 'minecraft:cobblestone', from: 'barrel' }],
  ]);
});

test('take fails when nothing is there or fewer than the number come out', async () => {
  let fake = fakeBot({ containers: { chest: [] } });
  let run = startRun(source, { bot: 'Alice', steps: 'take cobblestone all' }, fake.options);
  let end = await run.done;
  assert.equal(end.type, 'error');
  assert.match(end.message, /there are no such items/);

  fake = fakeBot({ containers: { chest: [{ slot: '1', name: 'minecraft:cobblestone', count: 3 }] } });
  run = startRun(source, { bot: 'Alice', steps: 'take cobblestone 5' }, fake.options);
  end = await run.done;
  assert.equal(end.type, 'error');
  assert.match(end.message, /only 3 of 5 came out \(missing\)/);
});

test('walk accepts 600 seconds and forever walks in slices until stopped', async () => {
  let fake = fakeBot();
  let run = startRun(source, { bot: 'Alice', steps: 'walk forward 600' }, fake.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(ops(fake.calls), [['move', { direction: 'forward', ticks: 12000 }]]);

  fake = fakeBot({ ends: { move: 'stopped' }, after: { move: 2 } });
  run = startRun(source, { bot: 'Alice', steps: '歩いて 前 ずっと' }, fake.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(ops(fake.calls), [['move', { direction: 'forward' }]]);
  assert.deepEqual(fake.jobWaits, [200, 200, 200]);

  fake = fakeBot({ ends: { move: 'stopped' } });
  run = startRun(source, { bot: 'Alice', steps: 'walk back Forever' }, fake.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(ops(fake.calls), [['move', { direction: 'backward' }]]);
});

test('mine walks before starting when a typed target is missing in reach', async () => {
  const block = { x: 8, y: 64, z: 0, distance: 8, reachable: false };
  const fake = fakeBot({
    visibleBlocks: [block],
    refuse: { destroy(_event, calls) {
      return calls.filter(call => call[0] === 'destroy').length === 1
        ? { code: 'invalid_argument', reason: 'No birch_log in sight within 6 blocks' } : null;
    } },
    onGoto(params) {
      if (params.x === block.x - 1 && params.y === block.y && params.z === block.z) block.reachable = true;
    },
  });
  const run = startRun(source, { bot: 'Alice', steps: 'mine birch_log' }, fake.options);
  const firstEnd = await run.done;
  assert.equal(firstEnd.type, 'done', firstEnd.message);
  assert.deepEqual(ops(fake.calls).filter(call => call[0] === 'destroy'), [
    ['destroy', { type: 'minecraft:birch_log', tool: 'best' }],
    ['destroy', { type: 'minecraft:birch_log', tool: 'best' }],
  ]);
  assert.equal(ops(fake.calls).filter(call => call[0] === 'goto').length, 1);
});

test('mine walks to a visible block when nothing is in reach, then resumes mining', async () => {
  const block = { x: 8, y: 67, z: 0, distance: 8, reachable: false };
  let fake;
  fake = fakeBot({
    visibleBlocks: [block],
    miningStatus: { state: 'waiting', blocksBroken: 0 },
    ends: { mining: firstMineWaits() },
    onGoto(params) {
      if (params.x === block.x - 1 && params.y === 64 && params.z === block.z) block.reachable = true;
    },
  });
  const run = startRun(source, { bot: 'Alice', steps: 'mine birch_log 1' }, fake.options);
  assert.equal((await run.done).type, 'done');
  const search = { type: 'minecraft:birch_log', limit: 64, area: 'within 16' };
  assert.deepEqual(acts(fake.calls), [
    ['destroy', { type: 'minecraft:birch_log', count: 1, tool: 'best' }],
    ['jobStop', 'mining'],
    ['blocks', search],
    ['status', {}],
    ['block', { x: 7, y: 64, z: 0 }],
    ['block', { x: 7, y: 65, z: 0 }],
    ['block', { x: 7, y: 63, z: 0 }],
    ['goto', { x: 7, y: 64, z: 0 }],
    ['blocks', search],
    ['destroy', { type: 'minecraft:birch_log', count: 1, tool: 'best' }],
  ]);
});

test('mine chooses a standable side cell instead of a blocked neighbour', async () => {
  const block = { x: 8, y: 64, z: 0, distance: 8, reachable: false };
  const fake = fakeBot({
    visibleBlocks: [block],
    miningStatus: { state: 'waiting', blocksBroken: 0 },
    ends: { mining: firstMineWaits() },
    position: { x: 20, y: 64, z: 0 },
    blockTypeAt(x, y, z) {
      if (x === 9 && z === 0 && (y === 64 || y === 65)) return 'minecraft:stone';
      return y < 64 ? 'minecraft:stone' : 'minecraft:air';
    },
    onGoto(params) {
      if (params.x === 10 && params.y === 64 && params.z === 0) block.reachable = true;
    },
  });
  const run = startRun(source, { bot: 'Alice', steps: 'mine birch_log 1' }, fake.options);
  const sideEnd = await run.done;
  assert.equal(sideEnd.type, 'done', sideEnd.message);
  assert.deepEqual(ops(fake.calls).filter(call => call[0] === 'goto'), [
    ['goto', { x: 10, y: 64, z: 0 }],
  ]);
});

test('mine does not search or walk while blocks are already in reach', async () => {
  const fake = fakeBot({ visibleBlocks: [{ x: 2, y: 64, z: 0, distance: 2, reachable: true }] });
  const run = startRun(source, { bot: 'Alice', steps: 'mine birch_log 1' }, fake.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(acts(fake.calls), [
    ['destroy', { type: 'minecraft:birch_log', count: 1, tool: 'best' }],
  ]);
});

test('mine skips a block it cannot walk to and tries the next visible one', async () => {
  const first = { x: 8, y: 64, z: 0, distance: 8, reachable: false };
  const second = { x: 10, y: 64, z: 2, distance: 10, reachable: false };
  let fake;
  fake = fakeBot({
    visibleBlocks: [first, second],
    miningStatus: { state: 'waiting', blocksBroken: 0 },
    ends: { mining: firstMineWaits() },
    onGoto(params) {
      if (params.z === first.z && params.x >= first.x - 3 && params.x < first.x) return 'no_path';
      if (params.x === second.x - 1 && params.z === second.z - 1) second.reachable = true;
      return null;
    },
  });
  const run = startRun(source, { bot: 'Alice', steps: 'mine birch_log 1' }, fake.options);
  const skipEnd = await run.done;
  assert.equal(skipEnd.type, 'done', skipEnd.message);
  assert.deepEqual(ops(fake.calls).filter(call => call[0] === 'goto'), [
    ['goto', { x: 7, y: 64, z: 0 }],
    ['goto', { x: 6, y: 64, z: 0 }],
    ['goto', { x: 5, y: 64, z: 0 }],
    ['goto', { x: 9, y: 64, z: 1 }],
  ]);
  assert.equal(ops(fake.calls).filter(call => call[0] === 'destroy').length, 2);
});

test('mine does not walk again to a cell no path led to for another block of the same tree', async () => {
  const log = y => ({ x: 8, y, z: 0, distance: 8 + (y - 64) / 10, reachable: false });
  const other = { x: 10, y: 64, z: 2, distance: 10, reachable: false };
  const fake = fakeBot({
    visibleBlocks: [log(64), log(65), log(66), other],
    miningStatus: { state: 'waiting', blocksBroken: 0 },
    ends: { mining: firstMineWaits() },
    onGoto(params) {
      if (params.z === 0) return 'no_path';
      if (params.x === other.x - 1 && params.z === other.z - 1) other.reachable = true;
      return null;
    },
  });
  const run = startRun(source, { bot: 'Alice', steps: 'mine birch_log 1' }, fake.options);
  const end = await run.done;
  assert.equal(end.type, 'done', end.message);
  const walks = ops(fake.calls).filter(call => call[0] === 'goto').map(call => JSON.stringify(call[1]));
  assert.equal(new Set(walks).size, walks.length, walks.join(' '));
  const reads = ops(fake.calls).filter(call => call[0] === 'block').map(call => JSON.stringify(call[1]));
  assert.equal(new Set(reads).size, reads.length, 'a cell is read once in one search');
  assert.equal(walks.at(-1), JSON.stringify({ x: 9, y: 64, z: 1 }));
});

test('mine tries a cell without a path again once it has walked somewhere else', async () => {
  const low = { x: 8, y: 64, z: 0, distance: 8, reachable: false };
  const high = { x: 8, y: 65, z: 0, distance: 8.1, reachable: false };
  let walked = false;
  const fake = fakeBot({
    visibleBlocks: [low, high],
    miningStatus: { state: 'waiting', blocksBroken: 0 },
    ends: { mining: firstMineWaits() },
    onGoto(params) {
      if (params.x === 7 && !walked) return 'no_path';
      if (params.x === 7) high.reachable = true;
      walked = true;  // the next cell is reached, but the block is not in reach from it
      return null;
    },
  });
  const run = startRun(source, { bot: 'Alice', steps: 'mine birch_log 1' }, fake.options);
  const end = await run.done;
  assert.equal(end.type, 'done', end.message);
  assert.deepEqual(ops(fake.calls).filter(call => call[0] === 'goto').map(call => call[1].x), [7, 6, 7]);
});

test('mine steps back from a hazard-adjacent cell when no_path', async () => {
  const block = { x: 8, y: 64, z: 0, distance: 8, reachable: false };
  let failAdjacent = false;
  const fake = fakeBot({
    visibleBlocks: [block],
    miningStatus: { state: 'waiting', blocksBroken: 0 },
    ends: {
      mining: firstMineWaits(),
      goto() {
        if (!failAdjacent) return 'arrived';
        failAdjacent = false;
        return 'no_path';
      },
    },
    onGoto(params) {
      if (params.x === 7 && params.y === 64 && params.z === 0) failAdjacent = true;
      if (params.x === 6 && params.y === 64 && params.z === 0) block.reachable = true;
    },
  });
  const run = startRun(source, { bot: 'Alice', steps: 'mine cactus 1' }, fake.options);
  const end = await run.done;
  assert.equal(end.type, 'done', end.message);
  assert.deepEqual(ops(fake.calls).filter(call => call[0] === 'goto'), [
    ['goto', { x: 7, y: 64, z: 0 }],
    ['goto', { x: 6, y: 64, z: 0 }],
  ]);
});

test('a stopped or replaced walk ends mine instead of skipping the block', async () => {
  const block = { x: 8, y: 64, z: 0, distance: 8, reachable: false };
  for (const reason of ['stopped', 'replaced']) {
    const fake = fakeBot({
      visibleBlocks: [{ ...block }],
      miningStatus: { state: 'waiting', blocksBroken: 0 },
      ends: { mining: firstMineWaits(), goto: reason },
    });
    const run = startRun(source, { bot: 'Alice', steps: 'mine birch_log 1' }, fake.options);
    const end = await run.done;
    assert.equal(end.type, 'error');
    assert.match(end.message, new RegExp(`${reason}$`));
    assert.equal(ops(fake.calls).filter(call => call[0] === 'goto').length, 1, reason);
    assert.equal(ops(fake.calls).filter(call => call[0] === 'destroy').length, 1, reason);
  }
});

test('mine does not retry a block forever when walking leaves it out of reach', async () => {
  const block = { x: 8, y: 64, z: 0, distance: 8, reachable: false };
  const fake = fakeBot({
    visibleBlocks: [block],
    miningStatus: { state: 'waiting', blocksBroken: 0 },
    ends: { mining: 'timeout' },
  });
  const run = startRun(source, { bot: 'Alice', steps: 'mine birch_log 1' }, fake.options);
  const end = await run.done;
  assert.equal(end.type, 'error');
  assert.match(end.message, /walking did not bring it into reach/);
  assert.equal(ops(fake.calls).filter(call => call[0] === 'goto').length, 1);
  assert.equal(ops(fake.calls).filter(call => call[0] === 'destroy').length, 1);
});

test('mine stops when a reachable read and the mining loop keep disagreeing', async () => {
  const fake = fakeBot({
    visibleBlocks: [{ x: 2, y: 64, z: 0, distance: 2, reachable: true }],
    miningStatus: { state: 'waiting', blocksBroken: 0 },
    ends: { mining: 'timeout' },
  });
  const run = startRun(source, { bot: 'Alice', steps: 'mine birch_log 1' }, fake.options);
  const end = await run.done;
  assert.equal(end.type, 'error');
  assert.match(end.message, /a visible birch_log stayed out of reach/);
  assert.equal(ops(fake.calls).filter(call => call[0] === 'destroy').length, 2);
});

test('mine stops with a clear reason when no visible block remains', async () => {
  const fake = fakeBot({ ends: { mining: 'timeout' }, miningStatus: { state: 'waiting', blocksBroken: 0 } });
  const run = startRun(source, { bot: 'Alice', steps: 'mine stone 1' }, fake.options);
  const end = await run.done;
  assert.equal(end.type, 'error');
  assert.match(end.message, /No stone in sight within 16 blocks/);
  assert.equal(ops(fake.calls).some(call => call[0] === 'goto'), false);
});

const dropAt = (runtimeId, x, distance) => ({
  runtimeId, type: 'minecraft:item', distance, position: { x: x + 0.5, y: 64, z: 0.5 },
});
const mined = calls => calls.some(call => call[0] === 'wait' && call[1] === 'mining');
const walks = calls => calls.filter(call => call[0] === 'goto').map(call => call[1]);

test('mine walks to the drops it left behind, and only to those', async () => {
  const old = dropAt('1', 9, 1);
  let left = [dropAt('2', 3, 3), dropAt('3', 5, 5), dropAt('4', 30, 30)];
  const fake = fakeBot({
    drops: calls => (mined(calls) ? [old, ...left] : [old]),
    onGoto(params) { left = left.filter(drop => Math.floor(drop.position.x) !== params.x); },
  });
  const run = startRun(source, { bot: 'Alice', steps: 'mine dirt 3' }, fake.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(walks(fake.calls), [{ x: 3, y: 64, z: 0 }, { x: 5, y: 64, z: 0 }]);
});

test('drops that cannot be picked up do not fail mine or hold it up', async () => {
  const left = [2, 3, 4, 5].map(x => dropAt(String(x), x, x));
  let fake = fakeBot({ drops: calls => (mined(calls) ? left : []) });
  let run = startRun(source, { bot: 'Alice', steps: 'mine dirt 4' }, fake.options);
  assert.equal((await run.done).type, 'done');
  assert.equal(walks(fake.calls).length, 4);  // a full inventory: two drops, two cells each, end it

  fake = fakeBot({ drops: calls => (mined(calls) ? left : []), ends: { goto: 'no_path' } });
  run = startRun(source, { bot: 'Alice', steps: 'mine dirt 4' }, fake.options);
  assert.equal((await run.done).type, 'done');
  assert.equal(walks(fake.calls).length, 8);  // each drop is tried from two cells, once

  fake = fakeBot({ refuse: { entities: 'unavailable' }, drops: () => [] });
  run = startRun(source, { bot: 'Alice', steps: 'mine dirt 4' }, fake.options);
  assert.equal((await run.done).type, 'done');
});

test('mine makes up for the blocks that did not arrive, at most the count once more', async () => {
  const batches = calls => calls.filter(call => call[0] === 'destroy').map(call => call[1].count);
  const away = [dropAt('2', 30, 30)];
  const seen = calls => (mined(calls) ? [...away, dropAt(String(calls.length), 3, 3)] : away);
  for (const [lost, expected] of [
    [[], [6]],
    [[2], [6, 2]],
    [[2, 1], [6, 2, 1]],
    [[5, 4, 3], [6, 5, 1]],  // 6 more in all
    [[6, 6], [6, 6]],        // nothing arrives twice: leave it
  ]) {
    const fake = fakeBot({ lost: [...lost], drops: seen });
    const end = await startRun(source, { bot: 'Alice', steps: 'mine dirt 6' }, fake.options).done;
    assert.equal(end.type, 'done', end.message);
    assert.deepEqual(batches(fake.calls), expected);
  }
  for (const [steps, lost, drops] of [
    ['mine dirt 6', [6], () => []],            // no drop was seen
    ['mine glass 6', [6], seen],               // drops nothing: what is seen is something else
    ['mine packed_ice 6', [6], seen],
    ['mine oak_leaves 6', [5], seen],          // drops something now and then
  ]) {
    const fake = fakeBot({ lost, drops });
    assert.equal((await startRun(source, { bot: 'Alice', steps }, fake.options).done).type, 'done');
    assert.deepEqual(batches(fake.calls), [6]);
  }
});

test('mine opens the way to a drop under its own kind of block, and through nothing else', async () => {
  for (const [roof, name, dug] of [
    [{ 66: 'minecraft:grass_block' }, 'dirt', [66]],
    [{ 65: 'minecraft:dirt', 66: 'minecraft:grass_block' }, 'dirt', [65, 66]],
    [{ 65: 'minecraft:dirt', 66: 'minecraft:chest' }, 'dirt', [65]],
    [{ 65: 'minecraft:stone', 66: 'minecraft:dirt' }, 'dirt', []],
    [{ 66: 'minecraft:grass_block' }, 'stone', []],
  ]) {
    const cells = new Map(Object.entries(roof));
    let left = [dropAt('2', 3, 3)];
    const fake = fakeBot({
      drops: calls => (mined(calls) ? left : []),
      blockTypeAt: (x, y) => (x === 3 && cells.get(String(y))) || (y < 64 ? 'minecraft:stone' : 'minecraft:air'),
      refuse: { destroy(event) {
        if (event.params.y !== undefined) cells.delete(String(event.params.y));
        return null;
      } },
      onGoto(params) {
        if (cells.size > 0 || params.x !== 3) return 'no_path';
        left = [];
        return null;
      },
    });
    const end = await startRun(source, { bot: 'Alice', steps: `mine ${name}` }, fake.options).done;
    assert.equal(end.type, 'done', end.message);
    const opened = fake.calls.filter(call => call[0] === 'destroy' && call[1].y !== undefined).map(call => call[1].y);
    assert.deepEqual(opened, dug, JSON.stringify(roof));
    assert.equal(left.length, cells.size > 0 ? 1 : 0);
  }
});

test('mine opens the way when a cell beside the drop is reached but too far to pick it up', async () => {
  let roof = 'minecraft:dirt';
  let left = [dropAt('2', 3, 3)];
  const fake = fakeBot({
    drops: calls => (mined(calls) ? left : []),
    blockTypeAt: (x, y) => (x === 3 && y === 65 ? roof : y < 64 ? 'minecraft:stone' : 'minecraft:air'),
    refuse: { destroy(event) {
      if (event.params.y === 65) roof = 'minecraft:air';
      return null;
    } },
    onGoto(params) {
      if (params.x === 3) left = [];
      return null;
    },
  });
  const end = await startRun(source, { bot: 'Alice', steps: 'mine dirt' }, fake.options).done;
  assert.equal(end.type, 'done', end.message);
  assert.equal(left.length, 0);
  assert.equal(roof, 'minecraft:air');
});

test('stopping the Bot while it opens the way to a drop ends the run; a block that will not break does not', async () => {
  for (const [state, reason, type] of [
    ['canceled', 'stopped', 'error'],
    ['canceled', 'target changed', 'error'],
    ['failed', 'target moved out of reach', 'done'],
  ]) {
    let opening = false;
    const fake = fakeBot({
      drops: calls => (mined(calls) ? [dropAt('2', 3, 3)] : []),
      blockTypeAt: (x, y) => (x === 3 && y === 65 ? 'minecraft:dirt' : y < 64 ? 'minecraft:stone' : 'minecraft:air'),
      refuse: { destroy(event) {
        opening = event.params.y !== undefined;
        return null;
      } },
      ends: { goto: 'no_path' },
    });
    const { onWaitJob } = fake.options;
    fake.options.onWaitJob = event => {
      const answer = onWaitJob(event);
      if (event.job.kind !== 'mining' || !opening) return answer;
      const results = [{ name: 'Alice', ok: true, code: 'ok', reason, mining: { state, reason } }];
      return { ok: true, code: 'ok', reason, results };
    };
    const end = await startRun(source, { bot: 'Alice', steps: 'mine dirt; jump' }, fake.options).done;
    assert.equal(end.type, type, reason);
    if (type === 'error') assert.match(end.message, new RegExp(reason));
    assert.equal(fake.calls.some(call => call[0] === 'jump'), type === 'done', reason);
  }
});

test('mine goes on away from water when drops did not arrive, and at the water when nothing else is there', async () => {
  const wet = { x: 2, y: 64, z: 0, distance: 2, reachable: true, besideLiquid: true };
  const dry = { x: 9, y: 64, z: 0, distance: 9, reachable: false, besideLiquid: false };
  const run = async (visibleBlocks, options = {}) => {
    const away = [dropAt('2', 30, 30)];
    const fake = fakeBot({
      visibleBlocks,
      position: { x: 0, y: 64, z: 0 },
      drops: calls => (mined(calls) ? [...away, dropAt(String(calls.length), 40, 12)] : away),
      onGoto() {
        for (const block of visibleBlocks) if (block === dry) block.reachable = true;
        return null;
      },
      ...options,
    });
    const end = await startRun(source, { bot: 'Alice', steps: 'mine dirt 3' }, fake.options).done;
    assert.equal(end.type, 'done', end.message);
    return { walks: walks(fake.calls), batches: fake.calls.filter(call => call[0] === 'destroy').map(c => c[1].count) };
  };
  let result = await run([wet, dry], { lost: [3] });
  assert.equal(result.walks.length, 1);
  assert.ok(Math.abs(result.walks[0].x - dry.x) <= 5);
  assert.deepEqual(result.batches, [3, 3]);
  dry.reachable = false;
  result = await run([wet, dry]);  // everything arrived: no reason to leave
  assert.deepEqual(result, { walks: [], batches: [3] });
  result = await run([wet], { lost: [2] });
  assert.deepEqual(result, { walks: [], batches: [3, 2] });
});

test('mine goes back to the water when no other block came into reach, after three walks at most', async () => {
  const wet = { x: 2, y: 64, z: 0, distance: 2, reachable: true, besideLiquid: true };
  const dry = [[0, 8], [10, 0], [0, -12], [-14, 0]].map(([x, z]) => (
    { x, y: 64, z, distance: Math.hypot(x, z), reachable: false, besideLiquid: false }));
  const start = { x: 0.5, y: 64, z: 0.5 };
  for (const [reaches, blocked, tried, back] of [
    [null, null, 3, true],    // none comes into reach
    [12, null, 3, false],     // the third does, after two walks that did not help
    [12, 8, 3, false],        // the same when no path led to the first
  ]) {
    for (const block of dry) block.reachable = false;
    wet.reachable = true;
    const visited = [];
    const away = (block, params) => Math.hypot(block.x - params.x, block.z - params.z);
    const near = params => dry.reduce((a, c) => (away(c, params) < away(a, params) ? c : a));
    const fake = fakeBot({
      visibleBlocks: [wet, ...dry], position: start, lost: [1],
      drops: calls => (mined(calls) ? [dropAt(String(calls.length), 40, 12)] : []),
      onGoto(params) {
        if (params.x === 0 && params.z === 0) { wet.reachable = true; visited.push('home'); return null; }
        const block = near(params);
        if (block.distance === blocked) { visited.push(`no path ${block.distance}`); return 'no_path'; }
        wet.reachable = false;
        block.reachable = block.distance === reaches;
        visited.push(block.distance);
        return null;
      },
    });
    const end = await startRun(source, { bot: 'Alice', steps: 'mine dirt 2' }, fake.options).done;
    assert.equal(end.type, 'done', end.message);
    const blocks = new Set(visited.filter(v => v !== 'home').map(v => String(v).replace('no path ', '')));
    assert.equal(blocks.size, tried, JSON.stringify(visited));
    assert.equal(visited.at(-1) === 'home', back, JSON.stringify(visited));
    assert.deepEqual(fake.calls.filter(call => call[0] === 'destroy').map(call => call[1].count), [2, 1]);
  }
});

test('mine walks to a farther block before one beside water', async () => {
  const wet = { x: 7, y: 64, z: 0, distance: 7, reachable: false, besideLiquid: true };
  const dry = { x: 0, y: 64, z: 12, distance: 12, reachable: false, besideLiquid: false };
  const fake = fakeBot({
    visibleBlocks: [wet, dry],
    miningStatus: { state: 'waiting', blocksBroken: 0 },
    ends: { mining: firstMineWaits() },
    onGoto() { dry.reachable = true; return null; },
  });
  const end = await startRun(source, { bot: 'Alice', steps: 'mine dirt 1' }, fake.options).done;
  assert.equal(end.type, 'done', end.message);
  assert.ok(walks(fake.calls)[0].z >= 7, JSON.stringify(walks(fake.calls)));
});

test('mine makes up for drops that fell too far away to pick up', async () => {
  const fake = fakeBot({ lost: [1], drops: calls => (mined(calls) ? [dropAt('2', 3, 12)] : []) });
  const end = await startRun(source, { bot: 'Alice', steps: 'mine dirt 1' }, fake.options).done;
  assert.equal(end.type, 'done', end.message);
  assert.deepEqual(fake.calls.filter(call => call[0] === 'destroy').map(call => call[1].count), [1, 1]);
  assert.deepEqual(walks(fake.calls), []);
});

test('a drop in a hole one block high is picked up from the cell beside it', async () => {
  let left = [{ ...dropAt('2', 3, 3), position: { x: 3.1, y: 64, z: 0.5 } }];
  const fake = fakeBot({
    drops: calls => (mined(calls) ? left : []),
    blockTypeAt: (x, y) => (y < 64 || (x === 3 && y === 65) ? 'minecraft:stone' : 'minecraft:air'),
    onGoto() { left = []; },
  });
  const run = startRun(source, { bot: 'Alice', steps: 'mine dirt' }, fake.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(walks(fake.calls), [{ x: 2, y: 64, z: 0 }]);
});

test('mine leaves items it first sees after walking to the block', async () => {
  const block = { x: 13, y: 64, z: 0, distance: 13, reachable: false };
  const old = dropAt('9', 17, 5);  // too far from the start to be listed there
  const fake = fakeBot({
    visibleBlocks: [block],
    miningStatus: { state: 'waiting', blocksBroken: 0 },
    ends: { mining: firstMineWaits() },
    drops: () => (block.reachable ? [old] : []),
    onGoto() { block.reachable = true; },
  });
  const run = startRun(source, { bot: 'Alice', steps: 'mine iron_ore 1' }, fake.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(walks(fake.calls), [{ x: 12, y: 64, z: 0 }]);
});

test('mine returns to where it mined when picking up led it away from the other blocks', async () => {
  // One ore in reach to the west, one 14 blocks east: from the western drop the eastern one is not listed.
  let at = 0;
  let left = [dropAt('2', -4, 4)];
  const east = () => ({ x: 14, y: 64, z: 0, distance: 14 - at, reachable: at > 8 });
  const fake = fakeBot({
    visibleBlocks: () => (at < -2 ? [] : [east()]),
    miningStatus: () => ({ state: 'waiting', blocksBroken: left.length }),
    ends: { mining: () => (at > 8 ? 'block count reached' : 'timeout') },
    drops: calls => (calls.some(call => call[0] === 'jobStop') ? left : []),
    onGoto(params) { at = params.x; if (at === -4) left = []; },
  });
  const run = startRun(source, { bot: 'Alice', steps: 'mine iron_ore 2' }, fake.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(walks(fake.calls).map(walk => walk.x), [-4, 0, 13]);
});

test('a drop just out of reach from the first cell is picked up from the next one', async () => {
  let left = [{ ...dropAt('2', 3, 3), position: { x: 3.1, y: 64, z: 0.4 } }];
  const fake = fakeBot({
    drops: calls => (mined(calls) ? left : []),
    blockTypeAt: (x, y) => (y < 64 || (x === 3 && y === 65) ? 'minecraft:stone' : 'minecraft:air'),
    onGoto(params) { if (params.x !== 2) left = []; },
  });
  const run = startRun(source, { bot: 'Alice', steps: 'mine dirt' }, fake.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(walks(fake.calls), [{ x: 2, y: 64, z: 0 }, { x: 4, y: 64, z: 0 }]);
});

test('a block that has no path from the drop is tried again from where the Bot mined', async () => {
  let at = 0;
  let left = [dropAt('2', -4, 4)];
  const fake = fakeBot({
    visibleBlocks: () => [{ x: 8, y: 64, z: 0, distance: 8 - at, reachable: at > 5 }],
    miningStatus: () => ({ state: 'waiting', blocksBroken: left.length }),
    drops: calls => (calls.some(call => call[0] === 'jobStop') ? left : []),
    ends: {
      mining: () => (at > 5 ? 'block count reached' : 'timeout'),
      goto(calls) {
        const to = calls.findLast(call => call[0] === 'goto')[1].x;
        if (at === -4 && to !== 0) return 'no_path';
        at = to;
        if (at === -4) left = [];
        return 'arrived';
      },
    },
  });
  const run = startRun(source, { bot: 'Alice', steps: 'mine iron_ore 2' }, fake.options);
  assert.equal((await run.done).type, 'done');
  const xs = walks(fake.calls).map(walk => walk.x);
  assert.equal(xs[0], -4);
  assert.deepEqual(xs.slice(-2), [0, 7]);
  assert.ok(xs.length > 3);  // it was tried from the drop first
});

test('a stopped walk to a drop ends mine', async () => {
  const fake = fakeBot({ drops: calls => (mined(calls) ? [dropAt('2', 3, 3)] : []), ends: { goto: 'stopped' } });
  const run = startRun(source, { bot: 'Alice', steps: 'mine dirt 3; jump' }, fake.options);
  const end = await run.done;
  assert.match(end.message, /step 1\/2 \(mine dirt 3\): stopped/);
});

test('mine until walks and resumes the rest of the batch', async () => {
  const block = { x: 8, y: 64, z: 0, distance: 8, reachable: false };
  let fake;
  fake = fakeBot({
    visibleBlocks: [block],
    miningStatus: { state: 'waiting', blocksBroken: 2 },
    ends: { mining: firstMineWaits() },
    onGoto(params) {
      if (params.x === block.x - 1 && params.y === block.y && params.z === block.z) block.reachable = true;
    },
  });
  const clock = clockedRun(fake, 23980);
  const run = startRun(source, { bot: 'Alice', steps: 'mine stone until morning' }, clock.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(ops(fake.calls).filter(call => call[0] === 'destroy'), [
    ['destroy', { type: 'minecraft:stone', count: 4, tool: 'best' }],
    ['destroy', { type: 'minecraft:stone', count: 2, tool: 'best' }],
  ]);
});

test('mine until full stops once every slot is used and a batch added nothing', async () => {
  const slots = Array.from({ length: 35 }, (_, index) => ({
    slot: String(index + 1), name: 'minecraft:dirt', count: 64,
  }));
  slots.push({ slot: '36', name: 'minecraft:stone', count: 60 });
  let fake = fakeBot({ slots });
  let clock = clockedRun(fake, 0);
  let run = startRun(source, { bot: 'Alice', steps: 'mine stone UnTil FULL' }, clock.options);
  assert.equal((await run.done).type, 'done');
  // The first batch fills the stone stack; the second adds nothing.
  assert.deepEqual(ops(fake.calls).filter(call => call[0] === 'destroy'), [
    ['destroy', { type: 'minecraft:stone', count: 4, tool: 'best' }],
    ['destroy', { type: 'minecraft:stone', count: 4, tool: 'best' }],
  ]);

  // Already full of something the block cannot stack onto: one batch shows nothing more fits.
  const full = Array.from({ length: 36 }, (_, index) => ({
    slot: String(index + 1), name: 'minecraft:dirt', count: 64,
  }));
  fake = fakeBot({ slots: full });
  clock = clockedRun(fake, 0);
  run = startRun(source, { bot: 'Alice', steps: 'mine stone until full' }, clock.options);
  assert.equal((await run.done).type, 'done');
  assert.equal(ops(fake.calls).filter(call => call[0] === 'destroy').length, 1);
});

test('mine until night and morning check world time between batches', async () => {
  let fake = fakeBot();
  let clock = clockedRun(fake, 12960);
  let run = startRun(source, { bot: 'Alice', steps: 'mine stone until night' }, clock.options);
  assert.equal((await run.done).type, 'done');
  assert.equal(ops(fake.calls).filter(call => call[0] === 'destroy').length, 2);
  assert.deepEqual(clock.waits, [20, 15, 20, 15]);  // each batch, then time for its drops to land

  const full = Array.from({ length: 36 }, (_, index) => ({
    slot: String(index + 1), name: 'minecraft:dirt', count: 64,
  }));
  fake = fakeBot({ slots: full });
  clock = clockedRun(fake, 12960);
  run = startRun(source, { bot: 'Alice', steps: 'mine stone until night' }, clock.options);
  assert.equal((await run.done).type, 'done');
  assert.equal(ops(fake.calls).filter(call => call[0] === 'destroy').length, 2);

  // Already night: nothing is mined and the step ends at once.
  fake = fakeBot();
  clock = clockedRun(fake, 18000);
  run = startRun(source, { bot: 'Alice', steps: 'mine stone until night' }, clock.options);
  assert.equal((await run.done).type, 'done');
  assert.equal(ops(fake.calls).filter(call => call[0] === 'destroy').length, 0);

  fake = fakeBot();
  clock = clockedRun(fake, 23980);
  run = startRun(source, { bot: 'Alice', steps: 'mine stone until morning' }, clock.options);
  assert.equal((await run.done).type, 'done');
  assert.equal(ops(fake.calls).filter(call => call[0] === 'destroy').length, 1);
  assert.deepEqual(clock.waits, [20, 15]);
});

test('mine until ends when blocks run out, successfully only after mining one', async () => {
  let fake = fakeBot({ ends: { mining: 'timeout' }, miningStatus: { state: 'waiting', blocksBroken: 2 } });
  let clock = clockedRun(fake, 0);
  let run = startRun(source, { bot: 'Alice', steps: 'mine stone until full' }, clock.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(fake.jobWaits, [0, 0]);
  assert.deepEqual(ops(fake.calls).map(call => call[0]), ['inventory', 'destroy', 'jobStop', 'blocks']);

  fake = fakeBot({ ends: { mining: 'timeout' }, miningStatus: { state: 'waiting', blocksBroken: 0 } });
  clock = clockedRun(fake, 0);
  run = startRun(source, { bot: 'Alice', steps: 'mine stone until full' }, clock.options);
  const end = await run.done;
  assert.equal(end.type, 'error');
  assert.match(end.message, /No stone in sight within 16 blocks/);
  assert.deepEqual(ops(fake.calls).map(call => call[0]), ['inventory', 'destroy', 'jobStop', 'blocks']);
});

test('mine until does not mistake retargeting for running out of blocks', async () => {
  let polls = 0;
  const fake = fakeBot({ after: { mining: 3 }, miningStatus() {
    polls += 1;
    return { state: polls === 1 ? 'waiting' : 'active', blocksBroken: 0 };
  } });
  const clock = clockedRun(fake, 23980);
  const run = startRun(source, { bot: 'Alice', steps: 'mine stone until morning' }, clock.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(fake.jobWaits, [0, 0, 0, 0]);
  assert.equal(ops(fake.calls).filter(call => call[0] === 'destroy').length, 1);
});

test('drop and give everything move every main-slot type and never equipment', async () => {
  const rows = () => [
    { slot: '2', name: 'minecraft:cobblestone', count: 5 },
    { slot: '1', name: 'minecraft:apple', count: 3 },
    { slot: '4', name: 'minecraft:oak_log', count: 7 },
    { slot: '3', name: 'minecraft:apple', count: 2 },
    { slot: 'offhand', name: 'minecraft:shield', count: 1 },
    { slot: 'chest', name: 'minecraft:iron_chestplate', count: 1 },
  ];
  const drops = [
    ['drop', { selector: '1' }], ['drop', { selector: '2' }], ['drop', { selector: '3' }],
    ['drop', { selector: '4' }],
  ];

  let fake = fakeBot({ slots: rows() });
  let run = startRun(source, { bot: 'Alice', steps: 'drop everything' }, fake.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(ops(fake.calls), [['inventory', {}], ...drops]);
  assert.deepEqual(fake.inventory.filter(row => row.count > 0), [
    { slot: 'offhand', name: 'minecraft:shield', count: 1 },
    { slot: 'chest', name: 'minecraft:iron_chestplate', count: 1 },
  ]);

  fake = fakeBot({ slots: rows() });
  run = startRun(source, { bot: 'Alice', steps: 'give everything' }, fake.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(ops(fake.calls), [['goto', { target: 'me' }], ['inventory', {}], ...drops]);
  assert.deepEqual(fake.inventory.filter(row => row.count > 0), [
    { slot: 'offhand', name: 'minecraft:shield', count: 1 },
    { slot: 'chest', name: 'minecraft:iron_chestplate', count: 1 },
  ]);
});

test('put everything moves the main inventory with the container all move', async () => {
  const fake = fakeBot({ slots: [
    { slot: '1', name: 'minecraft:apple', count: 3 },
    { slot: '2', name: 'minecraft:cobblestone', count: 5 },
    { slot: '3', name: 'minecraft:cobblestone', count: 2 },
    { slot: 'offhand', name: 'minecraft:shield', count: 1 },
  ] });
  const run = startRun(source, { bot: 'Alice', steps: 'put everything INTO BARREL' }, fake.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(ops(fake.calls), [
    ['inventory', {}], ['put', { selector: 'all', into: 'barrel' }], ['inventory', {}],
  ]);
  assert.deepEqual(fake.inventory.filter(row => row.count > 0), [
    { slot: 'offhand', name: 'minecraft:shield', count: 1 },
  ]);
  assert.deepEqual(fake.boxes.barrel, [
    { slot: '1', count: 3, name: 'minecraft:apple' },
    { slot: '2', count: 7, name: 'minecraft:cobblestone' },
  ]);
});

test('put everything walks to a visible chest when none is in reach', async () => {
  const chest = { x: 8, y: 64, z: 0, distance: 8, reachable: false };
  const fake = fakeBot({
    slots: [{ slot: '1', name: 'minecraft:apple', count: 3 }],
    visibleBlocks: { 'minecraft:chest': [chest] },
    refuse: { put() {
      return chest.reachable ? null : { code: 'invalid_argument', reason: 'No chest in sight within 6 blocks' };
    } },
    onGoto(params) {
      if (params.x === 7 && params.y === 64 && params.z === 0) chest.reachable = true;
    },
  });
  const run = startRun(source, { bot: 'Alice', steps: 'put everything' }, fake.options);
  assert.equal((await run.done).type, 'done');
  assert.equal(ops(fake.calls).filter(call => call[0] === 'put').length, 2);
  assert.equal(ops(fake.calls).filter(call => call[0] === 'goto').length, 1);
  assert.deepEqual(ops(fake.calls).filter(call => call[0] === 'put'), [
    ['put', { selector: 'all', into: 'chest' }], ['put', { selector: 'all', into: 'chest' }],
  ]);
});

test('put everything fails when items picked up on the way do not fit', async () => {
  const chest = { x: 8, y: 64, z: 0, distance: 8, reachable: false };
  const fake = fakeBot({
    slots: [{ slot: '1', name: 'minecraft:apple', count: 1 }],
    visibleBlocks: { 'minecraft:chest': [chest] },
    putLimits: { chest: 1 }, putReasons: { chest: 'full' },
    refuse: { put() {
      return chest.reachable ? null : { code: 'invalid_argument', reason: 'No chest in sight within 6 blocks' };
    } },
    onGoto(params) {
      if (params.x === 7 && params.y === 64 && params.z === 0) {
        chest.reachable = true;
        fake.inventory.push({ slot: '2', name: 'minecraft:cobblestone', count: 8 });
      }
    },
  });
  const run = startRun(source, { bot: 'Alice', steps: 'put everything' }, fake.options);
  const end = await run.done;
  assert.equal(end.type, 'error');
  assert.match(end.message, /some items did not go in \(full\)/);
});

test('everything fails as nothing to move when only equipment is held', async () => {
  for (const [step, verb] of [['give everything', 'give'], ['drop everything', 'drop'], ['put everything', 'put']]) {
    const fake = fakeBot({ slots: [{ slot: 'offhand', name: 'minecraft:shield', count: 1 }] });
    const run = startRun(source, { bot: 'Alice', steps: step }, fake.options);
    const end = await run.done;
    assert.equal(end.type, 'error', step);
    assert.ok(end.message.includes(`(${step}): nothing to ${verb}`), end.message);
    assert.equal(ops(fake.calls).some(call => call[0] === 'drop' || call[0] === 'put'), false, step);
    assert.deepEqual(fake.inventory, [{ slot: 'offhand', name: 'minecraft:shield', count: 1 }], step);
  }
});

test('a full container stops put everything with the move reason', async () => {
  const fake = fakeBot({
    slots: [
      { slot: '1', name: 'minecraft:apple', count: 5 },
      { slot: '2', name: 'minecraft:cobblestone', count: 4 },
    ],
    putLimits: { chest: 4 }, putReasons: { chest: 'full' },
  });
  const run = startRun(source, { bot: 'Alice', steps: 'put everything' }, fake.options);
  const end = await run.done;
  assert.equal(end.type, 'error');
  assert.match(end.message, /only 4 of 9 went in \(full\)/);
});

test('everything accepts the Japanese 全部 alias', async () => {
  for (const step of ['渡して 全部', '捨てて 全部', '入れて 全部']) {
    const fake = fakeBot({ slots: [{ slot: '1', name: 'minecraft:apple', count: 3 }] });
    const run = startRun(source, { bot: 'Alice', steps: step }, fake.options);
    const end = await run.done;
    assert.equal(end.type, 'done', `${step}: ${end.message}`);
  }
});

test('give and drop accept all as everything held', async () => {
  let fake = fakeBot({ slots: [{ slot: '1', name: 'minecraft:cobblestone', count: 5 }] });
  let run = startRun(source, { bot: 'Alice', steps: 'drop cobblestone ALL' }, fake.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(ops(fake.calls), [
    ['inventory', {}], ['drop', { selector: 'minecraft:cobblestone', count: 5 }],
  ]);

  fake = fakeBot({ slots: [{ slot: '1', name: 'minecraft:cobblestone', count: 5 }] });
  run = startRun(source, { bot: 'Alice', steps: 'give cobblestone all' }, fake.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(ops(fake.calls), [
    ['goto', { target: 'me' }], ['inventory', {}], ['drop', { selector: 'minecraft:cobblestone', count: 5 }],
  ]);

  fake = fakeBot({ slots: [{ slot: '1', name: 'minecraft:stone', count: 5 }] });
  run = startRun(source, { bot: 'Alice', steps: 'drop cobblestone all' }, fake.options);
  const end = await run.done;
  assert.equal(end.type, 'error');
  assert.match(end.message, /has no cobblestone/);
});

test('hit forever is the endless form', async () => {
  const fake = fakeBot({ ends: { attack: 'stopped' } });
  const run = startRun(source, { bot: 'Alice', steps: 'hit zombie Forever' }, fake.options);
  assert.equal((await run.done).type, 'done');
  assert.deepEqual(ops(fake.calls), [['attack', { target: '@zombie', mode: 'continuous' }]]);
});

test('the built-in source fits the hard source cap with room to spare', () => {
  // Built-ins run with the runner's 64 KiB cap; max-script-bytes still bounds player-written scripts.
  // The store reads built-ins with CRLF turned into LF, so a Windows checkout's line endings do not count.
  assert.ok(Buffer.byteLength(source.replace(/\r\n/g, '\n')) < 64 * 1024);
});

// A small world for `place`: clicking the top of a floor puts the held block on it unless `refused` says no.
function placeWorld({ cells = {}, refused = () => false, interact = null } = {}) {
  const world = new Map(Object.entries(cells));
  const clicks = [];
  const at = (x, y, z) => world.get(`${x},${y},${z}`) ?? (y < 64 ? 'minecraft:grass_block' : 'minecraft:air');
  const fake = fakeBot({
    blockTypeAt: at,
    refuse: {
      interact(event) {
        const { x, y, z } = event.params;
        clicks.push([x, y, z]);
        const answer = interact?.(clicks.length);
        if (answer) return answer;
        if (!refused(x, y, z)) world.set(`${x},${y + 1},${z}`, world.placing);
        return null;
      },
    },
  });
  world.placing = 'minecraft:chest';
  return { fake, clicks };
}

test('place holds the block, clicks a floor two blocks away and checks that it is there', async () => {
  for (const text of ['place chest', '置いて minecraft:chest', '設置して CHEST']) {
    const { fake, clicks } = placeWorld();
    const end = await startRun(source, { bot: 'Alice', steps: text }, fake.options).done;
    assert.equal(end.type, 'done', end.message);
    assert.deepEqual(clicks, [[-2, 63, 0]]);
    assert.ok(ops(fake.calls).findIndex(call => call[0] === 'hold') < ops(fake.calls).findIndex(call => call[0] === 'interact'));
    assert.equal(ops(fake.calls).find(call => call[0] === 'interact')[1].face, 'up');
  }
});

test('place skips a floor a click uses, a covered cell and a cell beside another chest', async () => {
  const { fake, clicks } = placeWorld({ cells: {
    '-2,63,0': 'minecraft:crafting_table',
    '0,65,-2': 'minecraft:stone',
    '0,63,2': 'minecraft:dragon_egg',
    '0,64,3': 'minecraft:chest',
  } });
  const end = await startRun(source, { bot: 'Alice', steps: 'place chest' }, fake.options).done;
  assert.equal(end.type, 'done', end.message);
  assert.deepEqual(clicks, [[2, 63, 0]]);
});

test('place tries the next cell when the server does not take one, and gives up after six', async () => {
  const once = placeWorld({ refused: x => x === -2 });
  assert.equal((await startRun(source, { bot: 'Alice', steps: 'place chest' }, once.fake.options).done).type, 'done');
  assert.equal(once.clicks.length, 2);
  const never = placeWorld({ refused: () => true });
  const end = await startRun(source, { bot: 'Alice', steps: 'place chest' }, never.fake.options).done;
  assert.equal(end.type, 'error');
  assert.match(end.message, /could not place chest/);
  assert.equal(never.clicks.length, 6);
});

test('place goes on after a target refusal but ends on any other one', async () => {
  const blocked = placeWorld({ interact: n => (n === 1 ? { code: 'blocked', reason: 'hidden' } : null) });
  assert.equal((await startRun(source, { bot: 'Alice', steps: 'place chest' }, blocked.fake.options).done).type, 'done');
  assert.equal(blocked.clicks.length, 2);
  const revoked = placeWorld({ interact: () => ({ code: 'unauthorized', reason: 'revoked' }) });
  const end = await startRun(source, { bot: 'Alice', steps: 'place chest' }, revoked.fake.options).done;
  assert.match(end.message, /revoked/);
  assert.equal(revoked.clicks.length, 1);
});

test('place takes only the four stations and no count, and needs room', async () => {
  for (const text of ['place', 'place dirt', 'place chest 2']) {
    const { fake } = placeWorld();
    const end = await startRun(source, { bot: 'Alice', steps: text }, fake.options).done;
    assert.equal(end.type, 'error');
    assert.match(end.message, /place <crafting_table\|furnace\|chest\|barrel>/);
    assert.deepEqual(fake.calls, []);
  }
  const full = fakeBot({ blockTypeAt: () => 'minecraft:stone' });
  const end = await startRun(source, { bot: 'Alice', steps: 'place barrel' }, full.options).done;
  assert.match(end.message, /no free place for barrel beside the Bot/);
});
