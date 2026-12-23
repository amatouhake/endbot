-- Built-in script `chain` (Endbot ships it; read-only in game, shared with every controller).
-- Runs skills one after another on one Bot, for the person who started it:
--   /botscript run chain Alice "come; hit zombie 3; mine oak_log 10; give oak_log 10"
-- Steps are separated by `;` or new lines. Every step is checked before the first one runs.
-- A step ends when its work is done; a failure, or another command that stops or replaces the
-- step's work, ends the whole chain and says which step it was. A new chain you start for the
-- same Bot stops this one (endbotd does that for this built-in), so the latest instruction wins.
--
-- Skills, their Japanese names and limits: docs/SCRIPTING.md, "`chain`: run skills one after another".
local a = params {
    param.bot "bot",
    param.string "steps",
}

local MAX_STEPS, MAX_COUNT, MAX_INTERVAL = 16, 1000, 1200
local MAX_JUMP_COUNT, MAX_WAIT_SECONDS, DAY_TICKS = 64, 600, 24000
local MINE_BATCH, MINE_POLL = 4, 20
local PICKUP_WAIT, PICKUP_WALKS, PICKUP_RADIUS = 15, 8, 10
local DRY_WALKS = 3
local PICKUP_CELLS = 2 -- cells tried for one drop before it is left
local COME_WALK_TICKS = 3700 -- endbotd caps one goto walk at 3600 ticks
local WAIT_SLICE = 200 -- ticks per job:wait, so a stop or a revoked grant is noticed between slices
local COME_FALLBACK = {too_far = true, no_path = true, node_limit = true, ["read timeout"] = true}

local ALIASES = {
    stop = "stop", ["止まって"] = "stop", ["止まれ"] = "stop", ["止めて"] = "stop",
    come = "come", ["来て"] = "come", ["こっち来て"] = "come",
    tp = "tp", teleport = "tp", ["テレポートして"] = "tp", ["テレポート"] = "tp",
    ["ワープして"] = "tp", ["ワープ"] = "tp",
    hit = "hit", ["殴って"] = "hit", ["攻撃して"] = "hit",
    mine = "mine", ["掘って"] = "mine",
    give = "give", ["渡して"] = "give", ["ちょうだい"] = "give",
    look = "look", ["見て"] = "look", ["こっち見て"] = "look",
    jump = "jump", ["ジャンプ"] = "jump", ["跳んで"] = "jump",
    walk = "walk", ["歩いて"] = "walk",
    hold = "hold", ["持って"] = "hold",
    drop = "drop", ["捨てて"] = "drop",
    eat = "eat", ["食べて"] = "eat",
    wait = "wait", ["待って"] = "wait",
    smelt = "smelt", ["焼いて"] = "smelt",
    collect = "collect", ["取り出して"] = "collect",
    craft = "craft", ["作って"] = "craft", ["クラフト"] = "craft",
    put = "put", ["入れて"] = "put", ["しまって"] = "put",
    take = "take", ["取って"] = "take",
    place = "place", ["置いて"] = "place", ["設置して"] = "place",
}
local lower = string.lower
-- Names the item-moving skills treat as something other than one item type; none empties slots or armor.
local NOT_ITEMS = {all = true, stack = true, offhand = true, head = true, chest = true, legs = true, feet = true,
    everything = true}
local EVERYTHING_WORDS = {everything = true, ["全部"] = true}
local FURNACE_KINDS = {furnace = true, blast_furnace = true, smoker = true}
local PLACEABLE = {crafting_table = true, furnace = true, chest = true, barrel = true}
local FURNACE_SLOTS = {input = "1", fuel = "2", output = "3"}
local FOODS = " bread cooked_beef cooked_porkchop cooked_chicken cooked_mutton cooked_rabbit cooked_cod"
    .. " cooked_salmon apple golden_apple enchanted_golden_apple carrot golden_carrot baked_potato cookie"
    .. " melon_slice pumpkin_pie sweet_berries glow_berries beetroot beetroot_soup mushroom_stew rabbit_stew"
    .. " suspicious_stew dried_kelp "
local DIRECTIONS = {
    forward = "forward", back = "backward", left = "left", right = "right",
    ["前"] = "forward", ["後ろ"] = "backward", ["左"] = "left", ["右"] = "right",
}
local TIMES = {morning = 0, noon = 6000, evening = 12000, night = 13000}

local function words(text)
    local list = {}
    for word in string.gmatch(text, "%S+") do table.insert(list, word) end
    return list
end

local function whole(word, low, high)
    local value = tonumber(word)
    if value == nil or value % 1 ~= 0 or value < low or value > high then return nil end
    return value
end

local function typeName(word)
    return word ~= nil and tonumber(word) == nil and string.match(word, "^[%w_:]+$") ~= nil and #word <= 64
end

-- Block and item types always carry their namespace, so a type is never read as a command word
-- (`mine once` would otherwise mine whatever the Bot looks at).
local function qualified(word)
    local id = lower(word)
    return if string.find(id, ":", 1, true) then id else "minecraft:" .. id
end

local function bare(id)
    return (string.gsub(lower(id or ""), "^minecraft:", ""))
end

local function forever(word)
    word = lower(word or "")
    return word == "forever" or word == "ずっと"
end

local function everythingWord(word)
    return EVERYTHING_WORDS[lower(word or "")] == true
end

-- One step's text to {skill, ...arguments}; nil and the reason when it is not a valid step.
local function parseStep(text)
    local w = words(text)
    local skill = ALIASES[lower(w[1])]
    if skill == nil then
        return nil, "unknown skill " .. w[1] .. " (stop, come, tp, hit, mine, give, look, jump, walk, hold,"
            .. " drop, eat, wait, smelt, collect, craft, put, take, place)"
    end
    local rest = table.move(w, 2, #w, 1, {})
    if skill == "stop" or skill == "come" or skill == "tp" or skill == "look" or skill == "eat" then
        if #rest > 0 then return nil, skill .. " takes nothing" end
        return {skill = skill}
    elseif skill == "hit" then
        local step, i = {skill = "hit", entity = "nearest"}, 1
        if rest[i] ~= nil and tonumber(rest[i]) == nil and not forever(rest[i]) then
            local entity = string.gsub(rest[i], "^@", "")
            if not typeName(entity) then return nil, "hit: invalid entity type " .. rest[i] end
            step.entity = entity
            i += 1
        end
        if forever(rest[i]) then
            i += 1
        elseif rest[i] ~= nil then
            step.count = whole(rest[i], 1, MAX_COUNT)
            if step.count == nil then return nil, "hit: count must be 1-" .. MAX_COUNT end
            i += 1
        end
        if step.count ~= nil and rest[i] ~= nil then
            step.interval = whole(rest[i], 1, MAX_INTERVAL)
            if step.interval == nil then return nil, "hit: every must be 1-" .. MAX_INTERVAL .. " ticks" end
            i += 1
        end
        if rest[i] ~= nil then return nil, "hit [entity] [count [every]|forever]" end
        return step
    elseif skill == "jump" then
        local count = whole(rest[1] or "1", 1, MAX_JUMP_COUNT)
        if count == nil then return nil, "jump: count must be 1-" .. MAX_JUMP_COUNT end
        if rest[2] ~= nil then return nil, "jump [count]" end
        return {skill = "jump", count = count}
    elseif skill == "walk" then
        if rest[1] == nil then return nil, "walk needs a direction" end
        local direction = DIRECTIONS[lower(rest[1])]
        if direction == nil then return nil, "walk: direction must be forward, back, left or right" end
        local seconds = nil
        if not forever(rest[2]) then
            seconds = whole(rest[2] or "1", 1, MAX_WAIT_SECONDS)
            if seconds == nil then return nil, "walk: seconds must be 1-" .. MAX_WAIT_SECONDS .. " or forever" end
        end
        if rest[3] ~= nil then return nil, "walk <forward|back|left|right> [seconds|forever]" end
        return {skill = "walk", direction = direction, seconds = seconds, forever = seconds == nil}
    elseif skill == "hold" then
        if not typeName(rest[1]) then return nil, "hold needs an item type" end
        if rest[2] ~= nil then return nil, "hold <item>" end
        return {skill = "hold", name = qualified(rest[1])}
    elseif skill == "place" then
        local kind = rest[1] and bare(rest[1])
        if not PLACEABLE[kind or ""] or rest[2] ~= nil then
            return nil, "place <crafting_table|furnace|chest|barrel>"
        end
        return {skill = "place", name = qualified(kind)}
    elseif skill == "wait" then
        if rest[1] == nil then return nil, "wait needs seconds or morning, noon, evening or night" end
        local word = lower(rest[1])
        local seconds = whole(word, 1, MAX_WAIT_SECONDS)
        if seconds == nil and TIMES[word] == nil then
            return nil, "wait: seconds must be 1-" .. MAX_WAIT_SECONDS .. ", or morning, noon, evening or night"
        end
        if rest[2] ~= nil then return nil, "wait <seconds|morning|noon|evening|night>" end
        return {skill = "wait", seconds = seconds, time = TIMES[word]}
    elseif skill == "smelt" then
        if not typeName(rest[1]) then return nil, "smelt needs an item type" end
        if NOT_ITEMS[lower(rest[1])] then return nil, "smelt needs one item type, not " .. rest[1] end
        local step = {skill = "smelt", name = qualified(rest[1]), count = 1, kind = "furnace"}
        local i = 2
        if rest[i] ~= nil and lower(rest[i]) ~= "in" then
            step.count = whole(rest[i], 1, 64)
            if step.count == nil then return nil, "smelt: invalid count " .. rest[i] end
            i += 1
        end
        if rest[i] ~= nil then
            local usage = "smelt <item> [count] [in furnace|blast_furnace|smoker]"
            if lower(rest[i]) ~= "in" or rest[i + 1] == nil then return nil, usage end
            local kind = lower(rest[i + 1])
            if not FURNACE_KINDS[kind] then return nil, "smelt: unknown furnace kind " .. rest[i + 1] end
            step.kind = kind
            i += 2
            if rest[i] ~= nil then return nil, usage end
        end
        return step
    elseif skill == "collect" then
        local step = {skill = "collect", kind = "furnace"}
        if rest[1] ~= nil then
            local usage = "collect [from furnace|blast_furnace|smoker]"
            if lower(rest[1]) ~= "from" or rest[2] == nil or rest[3] ~= nil then return nil, usage end
            local kind = lower(rest[2])
            if not FURNACE_KINDS[kind] then return nil, "collect: unknown furnace kind " .. rest[2] end
            step.kind = kind
        end
        return step
    else -- mine, give, drop, craft, put and take take a type, then how much
        if (skill == "give" or skill == "drop" or skill == "put") and everythingWord(rest[1]) then
            if skill == "put" then
                local usage = "put everything [into chest|barrel]"
                if rest[2] == nil then return {skill = "put", everything = true, kind = "chest"} end
                if lower(rest[2]) ~= "into" or rest[3] == nil or rest[4] ~= nil then return nil, usage end
                local kind = lower(rest[3])
                if kind ~= "chest" and kind ~= "barrel" then
                    return nil, "put: container must be chest or barrel"
                end
                return {skill = "put", everything = true, kind = kind}
            end
            if rest[2] ~= nil then return nil, skill .. " everything" end
            return {skill = skill, everything = true}
        end
        if not typeName(rest[1]) then
            return nil, skill .. " needs " .. (if skill == "mine" then "a block" else "an item") .. " type"
        end
        local keyword = lower(rest[1])
        if NOT_ITEMS[keyword] and (keyword ~= "chest" or skill == "give" or skill == "drop") then
            return nil, skill .. " needs one item type, not " .. rest[1]
        end
        local step = {skill = skill, name = qualified(rest[1])}
        local word = rest[2] and lower(rest[2])
        if skill == "mine" and word == "until" then
            local usage = "mine <block> [count|until night|morning|full]"
            if rest[3] == nil then return nil, usage end
            local condition = lower(rest[3])
            if condition ~= "night" and condition ~= "morning" and condition ~= "full" then
                return nil, "mine: until must be night, morning or full"
            end
            step.condition = condition
            if rest[4] ~= nil then return nil, usage end
        elseif skill == "put" or skill == "take" then
            local preposition = if skill == "put" then "into" else "from"
            local usage = skill .. " <item> <count|all> [" .. preposition .. " chest|barrel]"
            if rest[2] == nil then return nil, usage end
            step.kind = "chest"
            if word ~= "all" then
                step.count = whole(rest[2], 1, 3456)
                if step.count == nil then return nil, skill .. ": count must be 1-3456 or all" end
            end
            if rest[3] ~= nil then
                if lower(rest[3]) ~= preposition or rest[4] == nil or rest[5] ~= nil then return nil, usage end
                local kind = lower(rest[4])
                if kind ~= "chest" and kind ~= "barrel" then
                    return nil, skill .. ": container must be chest or barrel"
                end
                step.kind = kind
            end
        else
            local usage = if skill == "mine" then "mine <block> [count|until night|morning|full]"
                elseif skill == "craft" then "craft <item> [count]" else skill .. " <item> [count|all]"
            if word == "all" and (skill == "give" or skill == "drop") then
                step.all = true
            elseif word ~= nil or skill == "craft" then
                local limit = if skill == "craft" then 64 elseif skill == "mine" then MAX_COUNT else 10455
                step.count = whole(rest[2] or "1", 1, limit)
                if step.count == nil then
                    return nil, if skill == "craft" then "craft: count must be 1-64"
                        else skill .. ": invalid count " .. rest[2]
                end
            end
            if rest[3] ~= nil then return nil, usage end
        end
        return step
    end
end

local function parse(text)
    local steps = {}
    for piece in string.gmatch(text .. ";", "([^;\n]*)[;\n]") do
        if string.match(piece, "%S") then
            if #steps >= MAX_STEPS then error("at most " .. MAX_STEPS .. " steps", 0) end
            local step, problem = parseStep(piece)
            if step == nil then error("step " .. (#steps + 1) .. ": " .. problem, 0) end
            step.text = string.match(piece, "^%s*(.-)%s*$")
            table.insert(steps, step)
        end
    end
    if #steps == 0 then error("no steps: give skills separated by ;", 0) end
    for index, step in steps do
        if step.skill == "hit" and step.count == nil and index < #steps then
            error("step " .. index .. ": hit without a count never ends, so it must be the last step", 0)
        end
        if step.skill == "walk" and step.forever and index < #steps then
            error("step " .. index .. ": walk forever never ends, so it must be the last step", 0)
        end
    end
    return steps
end

-- Skills. Each returns true, or false and why; it returns only when its work has ended.
local skills = {}

-- Waits for a job in slices until it ends or `budget` ticks pass (nil: no limit).
-- Returns the final wait result, or nil when the budget ran out.
local function await(job, budget)
    local spent = 0
    while true do
        local slice = if budget == nil then WAIT_SLICE else math.min(WAIT_SLICE, budget - spent)
        local w = job:wait{timeout = slice}
        if w.code ~= "timeout" then return w end
        spent += slice
        if budget ~= nil and spent >= budget then return nil end
    end
end

local function awaitEnd(job, budget, wanted, timeout)
    local w = await(job, budget)
    if w == nil then return false, timeout end
    if not w.ok then return false, w.reason end
    if w.reason ~= wanted then return false, w.reason end
    return true
end

local function countHeld(inv, name, main)
    local held = 0
    for _, slot in (inv.data and inv.data.slots) or {} do
        if (not main or tonumber(slot.slot) ~= nil) and bare(slot.name) == bare(name) then
            held += slot.count or 0
        end
    end
    return held
end

-- Main slots in use and all they hold. A block may drop something else (stone gives cobblestone), so "full"
-- means every slot is used and the last batch added nothing.
local function mainUsage(inv)
    local used, total = 0, 0
    for _, slot in (inv.data and inv.data.slots) or {} do
        if tonumber(slot.slot) ~= nil and (slot.count or 0) > 0 then
            used += 1
            total += slot.count
        end
    end
    return used, total
end

-- The 36 main inventory slots, hotbar included, in slot order. Equipment labels are not numbers,
-- so armor and the offhand never appear here.
local function mainRows(inv)
    local rows = {}
    for _, slot in (inv.data and inv.data.slots) or {} do
        local number = tonumber(slot.slot)
        if number ~= nil and number % 1 == 0 and number >= 1 and number <= 36
                and slot.name ~= nil and (slot.count or 0) > 0 then
            table.insert(rows, {slot = tostring(number), count = slot.count})
        end
    end
    table.sort(rows, function(a, b) return tonumber(a.slot) < tonumber(b.slot) end)
    return rows
end

local function everythingRows(b, verb)
    local inv = b:inventory()
    if not inv.ok then return nil, inv.reason end
    local rows = mainRows(inv)
    if #rows == 0 then return nil, "nothing to " .. verb end
    return rows
end

-- Dropping one numbered main slot can never fall through to equipment, unlike an item selector.
local function dropEverything(b, verb)
    local rows, why = everythingRows(b, verb)
    if rows == nil then return false, why end
    for _, row in rows do
        local r = b:drop(row.slot)
        if not r.ok then return false, r.reason end
    end
    return true
end

local function slotNamed(slots, label)
    for _, slot in slots or {} do
        if slot.label == label or (slot.label == nil and tostring(slot.slot) == FURNACE_SLOTS[label]) then
            return slot
        end
    end
    return nil
end

-- The burnable log/wood/planks families of the runtime's fuel list: crimson and warped wood does not burn.
local FUEL_WOODS = " acacia birch cherry dark_oak jungle mangrove oak pale_oak poplar spruce "
local function burnableWood(name)
    local base = string.match(name, "^stripped_(.+)$") or name
    local wood = string.match(base, "^(.+)_log$") or string.match(base, "^(.+)_wood$")
    if wood and string.find(FUEL_WOODS, " " .. wood .. " ", 1, true) then return true end
    local planks = string.match(name, "^(.+)_planks$")
    return planks == "bamboo" or (planks ~= nil and string.find(FUEL_WOODS, " " .. planks .. " ", 1, true) ~= nil)
end

local function fuelInfo(name)
    name = bare(name)
    if name == "coal" then return 8, 1 end
    if name == "charcoal" then return 8, 2 end
    if name == "coal_block" then return 80, 3 end
    if name == "blaze_rod" then return 12, 4 end
    if burnableWood(name) then return 1.5, if string.sub(name, -7) == "_planks" then 5 else 6 end
    if name == "stick" then return 0.5, 7 end
    if name == "bamboo" then return 0.25, 8 end
    return nil, nil
end

-- One fuel type fills the furnace slot, so a kind wins only when the Bot carries enough of that type. Fuel already
-- in the slot counts, and only more of that same type can go on top of it.
local function fuelChoice(inv, count, input, current)
    local best, amount, bestRank = nil, 0, 99
    local only = current and current.name and bare(current.name)
    local have = if only then (current.count or 0) * (fuelInfo(only) or 0) else 0
    for _, slot in (inv.data and inv.data.slots) or {} do
        local name = bare(slot.name)
        local rate, rank = fuelInfo(name)
        if rate ~= nil and name ~= bare(input) and (only == nil or name == only) then
            local needed = math.ceil((count - have) / rate)
            if rank < bestRank and countHeld(inv, name, true) >= needed then
                best, amount, bestRank = slot.name, needed, rank
            end
        end
    end
    return best, amount
end

local function enoughFuel(slot, count)
    if slot == nil or slot.name == nil then return false end
    local rate = fuelInfo(slot.name)
    return rate ~= nil and (slot.count or 0) * rate >= count
end

local function moveReason(r)
    return (r.data and r.data.reason) or r.reason or r.code or "nothing moved"
end

local function inputItem(reply, before)
    local slot = slotNamed(reply.data and reply.data.slots, "input")
    if slot == nil or slot.name == nil then
        slot = slotNamed(before.data and before.data.slots, "input")
    end
    return if slot ~= nil and slot.name ~= nil then bare(slot.name) else "another item"
end

local function worldTime()
    local r = world.time()
    if not r.ok then return nil, r.reason end
    local value = r.data and r.data.time
    if type(value) ~= "number" then return nil, "world time was unavailable" end
    return value % DAY_TICKS
end

function skills.stop(b)
    local r = b:stop()
    return r.ok, r.reason
end

function skills.tp(b)
    local r = b:tp("me")
    if not r.ok then return false, r.reason end
    if r.job == nil then return true end
    return awaitEnd(r.job, 200, "arrived", "the teleport was not acknowledged")
end

function skills.come(b)
    local function cannotWalk(why)
        log(string.format("%s: cannot walk there (%s); teleporting", a.bot, why))
        return skills.tp(b)
    end
    local r = b:goto("me")
    if not r.ok then
        if COME_FALLBACK[r.reason] then return cannotWalk(r.reason) end
        return false, r.reason
    end
    if r.job == nil then return true end
    local w = await(r.job, COME_WALK_TICKS)
    if w == nil then
        r.job:stop()
        return false, "the walk did not finish in time"
    end
    if COME_FALLBACK[w.reason] then return cannotWalk(w.reason) end
    if not w.ok then return false, w.reason end
    if w.reason ~= "arrived" then return false, w.reason end
    return true
end

function skills.look(b)
    local r = b:look("me")
    return r.ok, r.reason
end

function skills.jump(b, step)
    local count = step.count
    local r = b:jump({count = count})
    if not r.ok then return false, r.reason end
    if r.job == nil then return true end
    return awaitEnd(r.job, 200 + count * 40, "count reached", "the jumps did not finish in time")
end

function skills.walk(b, step)
    local ticks = if step.forever then nil else step.seconds * 20
    local r = if ticks then b:move(step.direction, {ticks = ticks}) else b:move(step.direction)
    if not r.ok then return false, r.reason end
    if r.job == nil then return true end
    if ticks then return awaitEnd(r.job, 200 + ticks, "duration elapsed", "the walk did not finish in time") end
    local w = await(r.job, nil)
    if not w.ok then return false, w.reason end
    return true
end

function skills.hold(b, step)
    local r = b:hold(step.name)
    return r.ok, r.reason
end

-- drop gives what it has; a drop or give step that cannot hand over the whole amount drops nothing.
local function heldAmount(b, step, fallback, main)
    local inv = b:inventory()
    if not inv.ok then return nil, inv.reason end
    local held = countHeld(inv, step.name, main)
    local count = step.count or (if step.all then held else fallback or held)
    if count == 0 then return nil, "has no " .. bare(step.name) end
    if held < count then return nil, string.format("has %d %s, not %d", held, bare(step.name), count) end
    return count
end

local function dropExactly(b, step)
    local count, why = heldAmount(b, step, 1)
    if count == nil then return false, why end
    local r = b:drop(step.name, {count = count})
    return r.ok, r.reason
end

function skills.drop(b, step)
    if step.everything then return dropEverything(b, "drop") end
    return dropExactly(b, step)
end

local withStation

function skills.craft(b, step)
    local r = b:craft(step.name, {count = step.count})
    if not r.ok and r.data and r.data.reason == "needs_crafting_table" then
        r = withStation(b, "crafting_table", {}, function()
            return b:craft(step.name, {count = step.count, at = "crafting_table"})
        end)
    end
    if not r.ok then return false, r.reason end
    local made = (r.data and r.data.made) or 0
    if made < step.count then
        return false, string.format("made %d %s, not %d (%s)", made, bare(step.name), step.count,
            (r.data and r.data.reason) or "missing")
    end
    return true
end

local function movedEnough(r, wanted, direction)
    if not r.ok then return false, r.reason end
    local moved = (r.data and r.data.count) or 0
    if wanted and moved < wanted then
        return false, string.format("only %d of %d " .. direction .. " (%s)", moved, wanted, moveReason(r))
    end
    if moved == 0 then return false, moveReason(r) end
    return true
end

function skills.put(b, step)
    if step.everything then
        local rows, why = everythingRows(b, "put")
        if rows == nil then return false, why end
        local total = 0
        for _, row in rows do total += row.count end
        local r = withStation(b, step.kind, {}, function()
            return b:put("all", {into = step.kind})
        end)
        local ok, short = movedEnough(r, total, "went in")
        if not ok then return false, short end
        -- Items picked up on the way are moved too; any stack left behind means the container ran out of room.
        local left = everythingRows(b, "put")
        if left ~= nil and #left > 0 then return false, "some items did not go in (" .. moveReason(r) .. ")" end
        return true
    end
    local count, why = heldAmount(b, step, nil, true)
    if count == nil then return false, why end
    local r = withStation(b, step.kind, {}, function()
        return b:put(step.name, {count = count, into = step.kind})
    end)
    return movedEnough(r, count, "went in")
end

function skills.take(b, step)
    local options = {from = step.kind, count = step.count}
    local r = withStation(b, step.kind, {}, function()
        return b:take(step.name, options)
    end)
    return movedEnough(r, step.count, "came out")
end

function skills.smelt(b, step)
    local count = step.count or 1
    local inv = b:inventory()
    if not inv.ok then return false, inv.reason end
    local held = countHeld(inv, step.name, true)
    if held < count then return false, string.format("has %d %s, not %d", held, bare(step.name), count) end
    local before = withStation(b, step.kind, {}, function()
        return b:container(step.kind)
    end)
    if not before.ok then return false, before.reason end
    local slots = before.data and before.data.slots
    local at = before.data and before.data.container
    local inputSlot = slotNamed(slots, "input")
    local burnCount = count
    if inputSlot ~= nil and inputSlot.name ~= nil and bare(inputSlot.name) == bare(step.name) then
        burnCount += inputSlot.count or 0
    end
    local fuelName, fuelCount = nil, 0
    local current = slotNamed(slots, "fuel")
    if not enoughFuel(current, burnCount) then
        fuelName, fuelCount = fuelChoice(inv, burnCount, step.name, current)
        if fuelName == nil and current ~= nil and current.name ~= nil then
            return false, string.format("the fuel slot holds %s; carry more of it", bare(current.name))
        end
        if fuelName == nil then
            return false, string.format("no fuel for %d %s (coal, charcoal, planks, logs...)", burnCount,
                bare(step.name))
        end
    end
    local input = b:put(step.name, {count = count, intoX = at.x, intoY = at.y, intoZ = at.z, input = true})
    local moved = (input.data and input.data.count) or 0
    if moved < count then
        local why = moveReason(input)
        local slotProblem = why == "slot" or string.find(input.reason or "", "slot is full", 1, true) ~= nil
        local busy = inputItem(input, before)
        if moved == 0 and busy ~= bare(step.name) and (slotProblem or busy ~= "another item") then
            return false, "the furnace is busy with " .. busy
        end
        if moved == 0 and not input.ok then return false, input.reason or why end
        return false, string.format("only %d of %d went in (%s)", moved, count, why)
    end
    if fuelCount > 0 then
        local fuel = b:put(fuelName, {count = fuelCount, intoX = at.x, intoY = at.y, intoZ = at.z, fuel = true})
        local fuelMoved = (fuel.data and fuel.data.count) or 0
        if fuelMoved < fuelCount then return false, "input in, but fuel: " .. moveReason(fuel) end
    end
    return true
end

function skills.collect(b, step)
    local r = withStation(b, step.kind, {}, function()
        return b:take("all", {from = step.kind})
    end)
    if not r.ok then
        if r.code == "not_found" then return false, "nothing to collect" end
        return false, r.reason
    end
    local pieces = {}
    for _, row in (r.data and r.data.moved) or {} do
        table.insert(pieces, bare(row.item) .. " x" .. (row.count or 0))
    end
    local what = if #pieces > 0 then table.concat(pieces, ", ")
        else tostring((r.data and r.data.count) or 0) .. " items"
    local why = r.data and r.data.reason
    log("collected " .. what .. (if why ~= nil then " (" .. why .. ")" else ""))
    return true
end

function skills.eat(b)
    local inv = b:inventory()
    if not inv.ok then return false, inv.reason end
    local chosen = nil
    for _, slot in (inv.data and inv.data.slots) or {} do
        if string.find(FOODS, " " .. bare(slot.name) .. " ", 1, true) and (slot.count or 0) > 0 then
            chosen = slot
            break
        end
    end
    if chosen == nil then return false, "no food to eat" end
    local before = countHeld(inv, chosen.name)
    local held = b:hold(chosen.name)
    if not held.ok then return false, held.reason end
    local r = b:use({hold = 40})
    if not r.ok then return false, r.reason end
    local w = nil
    if r.job ~= nil then w = await(r.job, 200) end
    local after = b:inventory()
    if not after.ok then return false, after.reason end
    if countHeld(after, chosen.name) < before then return true end
    if r.job ~= nil and w == nil then return false, "eating did not finish in time" end
    if w ~= nil and (not w.ok or w.reason ~= "completed") then return false, w.reason end
    return false, "could not eat (full?)"
end

function skills.wait(b, step)
    if step.seconds ~= nil then
        local left = step.seconds * 20
        while left > 0 do
            local slice = math.min(WAIT_SLICE, left)
            wait(slice)
            left -= slice
        end
        return true
    end
    local start, why = worldTime()
    if start == nil then return false, why end
    local needed = (step.time - start) % DAY_TICKS
    if needed == 0 then return true end
    -- Sum the time between reads: world time may run ahead of a wait and wrap past the start.
    local now, waited, passed = start, 0, 0
    while true do
        if passed >= needed then return true end
        -- With the daylight cycle off the time never comes; give up after a day.
        if waited > DAY_TICKS + WAIT_SLICE then return false, "the time of day is not passing" end
        local slice = math.min(WAIT_SLICE, math.max(needed - passed, 20))
        wait(slice)
        waited += slice
        local previous = now
        now, why = worldTime()
        if now == nil then return false, why end
        passed += (now - previous) % DAY_TICKS
    end
end

function skills.hit(b, step)
    local options = {count = step.count, interval = step.interval}
    if not step.count and not step.interval then options.mode = "continuous" end
    local r = b:attack("@" .. step.entity, options)
    if not r.ok then return false, r.reason end
    if r.job == nil then return true end
    if step.count == nil then
        -- Endless: the run keeps the attack going until someone stops it; that is how it ends well.
        local w = await(r.job, nil)
        if not w.ok then return false, w.reason end
        return true
    end
    -- No explicit stop on a timeout: the chain ends, and the run's cleanup stops only the inputs this run
    -- still owns, never a command someone started since.
    return awaitEnd(r.job, 200 + step.count * math.max(step.interval or 20, 20) * 2, "count reached",
        "no " .. step.entity .. " was hit in time")
end

local function miningEnd(w)
    if not w.ok then return false, w.reason end
    local mining = w.results and w.results[1] and w.results[1].mining
    if mining and mining.state then
        if mining.state ~= "completed" then return false, w.reason end
    elseif w.reason ~= "block count reached" and w.reason ~= "completed" then
        return false, w.reason
    end
    return true
end

local function mineKey(block)
    return block.x .. ":" .. block.y .. ":" .. block.z
end

local OPEN_CELLS = {air = true, cave_air = true, void_air = true, light_block = true, short_grass = true,
    tall_grass = true, grass = true, fern = true, large_fern = true, deadbush = true, seagrass = true,
    kelp = true, vine = true, glow_lichen = true, snow_layer = true, reeds = true, wheat = true,
    carrots = true, potatoes = true, beetroot = true, redstone_wire = true, tripwire = true,
    pink_petals = true, red_mushroom = true, brown_mushroom = true}
local OPEN_PARTS = {"rail", "torch", "button", "lever", "pressure_plate", "sapling", "_sign", "banner",
    "carpet", "flower", "tulip", "dandelion", "poppy", "orchid", "allium", "bluet", "daisy",
    "lily_of_the_valley", "rose", "lilac", "peony"}
local NOT_FLOOR = {water = true, flowing_water = true, lava = true, flowing_lava = true, fire = true,
    soul_fire = true}

-- Each read is one operation, a noticeable wait. `seen` keeps the cells one search has read.
local function typeAt(b, x, y, z, seen)
    local key = x .. "," .. y .. "," .. z
    if seen and seen[key] then return seen[key] end
    local r = b:block(x, y, z)
    local name = if r.ok and r.data then bare(r.data.type) else nil
    if seen then seen[key] = name end
    return name
end

-- The walking terrain's passable names, minus water and the plants it treats as hazards.
local function openCell(name)
    if name == nil then return false end
    if OPEN_CELLS[name] then return true end
    if string.sub(name, -6) == "_block" then return false end
    for _, part in OPEN_PARTS do
        if string.find(name, part, 1, true) then return true end
    end
    return false
end

-- A conservative standable cell: solid floor, with room for feet and head. Unknown blocks are solid,
-- so a name the small list does not know simply makes the pathfinder decide a fallback.
local function standable(b, x, y, z, seen)
    if not openCell(typeAt(b, x, y, z, seen)) or not openCell(typeAt(b, x, y + 1, z, seen)) then return false end
    local floor = typeAt(b, x, y - 1, z, seen)
    return floor ~= nil and not openCell(floor) and not NOT_FLOOR[floor]
end

local WALK_ATTEMPTS = 3
local WALK_POSITION_SCAN = 32
-- Endbotd's detailed walking failures. Everything else (stopped, replaced, died, disconnected,
-- or a state refusal) ends the step instead of being blamed on one target block.
local PATH_WALK = {no_path = true, too_far = true, node_limit = true, ["read timeout"] = true,
    stuck = true, ["target moved"] = true, ["target lost"] = true}

local function horizontalPositions(block, position)
    local rings = {}
    for ring = 1, 5 do
        local row = {}
        for dx = -ring, ring do
            for dz = -ring, ring do
                if math.max(math.abs(dx), math.abs(dz)) == ring and math.sqrt(dx * dx + dz * dz) <= 5 then
                    table.insert(row, {dx, dz})
                end
            end
        end
        table.sort(row, function(a, c)
            local function score(side)
                local x, z = block.x + side[1] + 0.5, block.z + side[2] + 0.5
                if position then
                    local px, pz = position.x - x, position.z - z
                    return px * px + pz * pz
                end
                return side[1] * side[1] + side[2] * side[2]
            end
            local as, cs = score(a), score(c)
            if as ~= cs then return as < cs end
            local am, cm = math.abs(a[1]) + math.abs(a[2]), math.abs(c[1]) + math.abs(c[2])
            if am ~= cm then return am < cm end
            if a[1] ~= c[1] then return a[1] < c[1] end
            return a[2] < c[2]
        end)
        rings[ring] = row
    end
    -- The nearest approach cell in each ring comes before sideways alternatives. Thus a hazard
    -- that makes the adjacent cell unpathable is next retried from one cell farther back.
    local positions = {}
    for ring = 1, 5 do
        if rings[ring][1] then table.insert(positions, rings[ring][1]) end
    end
    for ring = 1, 5 do
        for index = 2, #rings[ring] do table.insert(positions, rings[ring][index]) end
    end
    return positions
end

-- Lazily returns standable cells in reach of the block, approach side first. Laziness keeps an
-- ordinary successful walk to three block reads; further cells are examined only after no_path.
local function walkSpotter(b, block, seen)
    local first, position = 0, nil
    local s = b:status()
    if s.ok and s.data and s.data.position then
        position = s.data.position
        local feet = math.floor(position.y)
        if block.y > feet then first = -math.min(3, block.y - feet) end
    end
    local levels, have = {}, {}
    for _, dy in {first, 0, -1, 1, -2, -3} do
        if dy <= 1 and dy >= -3 and not have[dy] then
            have[dy] = true
            table.insert(levels, dy)
        end
    end
    local positions = horizontalPositions(block, position)
    local index, checked, returned = 1, 0, false
    return function()
        while index <= #positions and checked < WALK_POSITION_SCAN do
            local side = positions[index]
            index += 1
            checked += 1
            for _, dy in levels do
                local x, y, z = block.x + side[1], block.y + dy, block.z + side[2]
                if standable(b, x, y, z, seen) then
                    returned = true
                    return {x, y, z}
                end
            end
        end
        -- The final fallback is still beside the block, never inside its cell.
        if not returned and positions[1] then
            returned = true
            return {block.x + positions[1][1], block.y, block.z + positions[1][2]}
        end
        return nil
    end
end

local function tryWalk(b, spot)
    local r = b:goto(spot[1], spot[2], spot[3])
    if not r.ok then return false, r.reason, PATH_WALK[r.reason] == true end
    if r.job == nil then return true end
    local w = await(r.job, COME_WALK_TICKS)
    if w == nil then
        r.job:stop()
        return false, "the walk did not finish in time", false
    end
    if not w.ok or w.reason ~= "arrived" then return false, w.reason, PATH_WALK[w.reason] == true end
    return true
end

-- `search` is shared by the blocks of one search, which are often one tree: the cells read (`seen`) and
-- those no path led to (`failed`), so that they are not each read and tried again.
local function walkNear(b, block, search)
    local problem = "no standable cell"
    local nextSpot = walkSpotter(b, block, search.seen)
    for _ = 1, WALK_ATTEMPTS do
        local spot = nextSpot()
        if spot == nil then break end
        local key = table.concat(spot, ",")
        if search.failed[key] then
            problem = "no_path"
        else
            local ok, why, path = tryWalk(b, spot)
            if ok then return true end
            if not path then return false, why, false end
            if why == "no_path" then search.failed[key] = true end
            problem = why
        end
    end
    return false, problem, true
end

local function visibleRows(b, names)
    if type(names) ~= "table" then names = {names} end
    local rows = {}
    for _, name in names do
        local r = b:blocks(name, {limit = 64, area = area.sphere(16)})
        if not r.ok then return nil, r.reason end
        for _, block in (r.data and r.data.blocks) or {} do table.insert(rows, block) end
    end
    table.sort(rows, function(a, c)
        local ad, cd = a.distance or 0, c.distance or 0
        if ad ~= cd then return ad < cd end
        if a.x ~= c.x then return a.x < c.x end
        if a.y ~= c.y then return a.y < c.y end
        return a.z < c.z
    end)
    return rows
end

-- Finds a target the Bot can use now, or walks beside the nearest visible candidate. A candidate
-- whose path fails, or that still is not in reach after the walk, is not tried again. A stopped
-- or replaced walk is an operator/runtime outcome and ends the step instead. `dry` is about blocks beside
-- water or lava, whose drops are lost: "first" walks to them last, "only" leaves them out and
-- tries no more than DRY_WALKS walks.
local function nearVisible(b, names, label, skipped, dry)
    local what = bare(label or (if type(names) == "table" then names[1] else names))
    local problem, walked, moved = nil, nil, false
    local search, walks = {seen = {}, failed = {}}, 0
    while true do
        local rows, why = visibleRows(b, names)
        if rows == nil then return nil, why end
        local choice = nil
        for _, block in rows do
            if dry == "only" and block.besideLiquid then continue end
            if block.reachable then return true, nil, false, moved end
            if not skipped[mineKey(block)] and (choice == nil
                or (dry and choice.besideLiquid and not block.besideLiquid)) then choice = block end
        end
        if walked ~= nil then
            skipped[walked] = true
            problem = "walking did not bring it into reach"
            walked = nil
        elseif choice == nil then
            if #rows == 0 then return false, nil, true, moved end
            return false, "no visible " .. what .. " could be reached"
                .. (if problem then " (" .. problem .. ")" else ""), false, moved
        else
            if dry == "only" and walks >= DRY_WALKS then return false, nil, false, moved end
            walks += 1
            local ok, walkWhy, path = walkNear(b, choice, search)
            local key = mineKey(choice)
            if ok then
                walked = key
                moved = true
                search.failed = {}  -- a path may lead there from the new place
            elseif not path then
                return nil, walkWhy
            else
                skipped[key] = true
                problem = walkWhy
            end
        end
    end
end

local function stationNames(kind)
    local base = bare(kind)
    if FURNACE_KINDS[base] then return {qualified(base), qualified("lit_" .. base)} end
    return {qualified(base)}
end

-- A station operation first uses the in-reach station exactly as before. Only its "none here"
-- invalid argument makes the chain search and walk; the operation is then retried once.
withStation = function(b, kind, skipped, act)
    local r = act()
    if r.ok or r.code ~= "invalid_argument" then return r end
    local ready, problem, empty = nearVisible(b, stationNames(kind), kind, skipped)
    if ready == nil then return {ok = false, reason = problem} end
    if not ready then
        if empty then return {ok = false, reason = "No " .. bare(kind) .. " in sight within 16 blocks"} end
        return {ok = false, reason = problem}
    end
    return act()
end

local function mineBatch(b, name, count, budget)
    local options = {tool = "best"}
    if count then options.count = count end
    local r = b:destroy(name, options)
    if not r.ok then return false, r.reason, 0, 0, false, r.code == "invalid_argument" end
    if r.job == nil then return true, nil, count or 1, 0, false end
    local elapsed, waiting = 0, false
    while true do
        if elapsed >= budget then return false, "not done in time" end
        wait(MINE_POLL)
        elapsed += MINE_POLL
        local w = r.job:wait{timeout = 0}
        if w.code ~= "timeout" then
            local ok, why = miningEnd(w)
            if not ok then return false, why end
            return true, nil, count or 1, elapsed, false
        end
        local mining = w.results and w.results[1] and w.results[1].mining or {}
        if mining.state == "waiting" then
            if waiting then
                r.job:stop()
                return true, nil, mining.blocksBroken or 0, elapsed, true
            end
            waiting = true
        else
            waiting = false
        end
    end
end

-- The drops on the ground now, by runtime ID, or nil when they cannot be read.
local function dropRows(b)
    local r = b:entities{type = "@item", limit = 64}
    if not r.ok then return nil end
    return (r.data and r.data.entities) or {}
end

local function dropLeft(b, id)
    for _, drop in dropRows(b) or {} do
        if drop.runtimeId == id then return true end
    end
    return false
end

-- Picks one drop up from its own cell or, when the Bot cannot stand there (a hole one block high) or
-- stops just short, from a cell beside it, nearest first and at most one block lower. Returns whether
-- it was picked up, then why not, whether that was only a path failure, whether the Bot got to one of
-- those cells, and whether that was the drop's own.
local function pickUp(b, target)
    local at = target.position
    local x, y, z = math.floor(at.x), math.floor(at.y + 0.25), math.floor(at.z)
    local cells = {{x, y, z}}
    for _, side in {{1, 0}, {-1, 0}, {0, 1}, {0, -1}} do
        for dy = 0, -1, -1 do table.insert(cells, {x + side[1], y + dy, z + side[2]}) end
    end
    local function far(cell)
        local dx, dz = cell[1] + 0.5 - at.x, cell[3] + 0.5 - at.z
        return dx * dx + dz * dz + (y - cell[2])
    end
    table.sort(cells, function(a, c) return far(a) < far(c) end)
    local problem, tried, reached, inside = "no standable cell", 0, false, false
    for _, cell in cells do
        if tried >= PICKUP_CELLS then break end
        if standable(b, cell[1], cell[2], cell[3]) then
            tried += 1
            local ok, why, path = tryWalk(b, cell)
            if not ok and not path then return false, why, false, reached end
            if ok then
                reached = true
                if cell[1] == x and cell[2] == y and cell[3] == z then inside = true end
                wait(PICKUP_WAIT)
                if not dropLeft(b, target.runtimeId) then return true end
                problem = "not picked up"
            else
                problem = why
            end
        end
    end
    return false, problem, true, reached, inside
end

-- The runtime IDs of the drops around the Bot now, or nil when they cannot be read.
local function knownDrops(b)
    local rows = dropRows(b)
    if rows == nil then return nil end
    local known = {}
    for _, drop in rows do known[drop.runtimeId] = true end
    return known
end

-- Makes a way to a drop that no path leads to: in a hole one block high, or under an overhang that leaves
-- no room to step down. Of the two blocks above it, it mines those of the type being mined (the grass on
-- top counts as dirt) and nothing else. Returns whether it mined any, then why it was stopped, if it was:
-- a block that merely would not break is left at that.
local function openAbove(b, name, drop)
    local at, wanted = drop.position, bare(name)
    local x, y, z = math.floor(at.x), math.floor(at.y + 0.25), math.floor(at.z)
    local opened = false
    for dy = 1, 2 do
        local above = typeAt(b, x, y + dy, z)
        if above == wanted or (above == "grass_block" and wanted == "dirt") then
            local r = b:destroy(x, y + dy, z)
            if not r.ok then return opened end
            if r.job then
                local w = await(r.job, 300)
                if w == nil then
                    r.job:stop()
                    return opened
                end
                local ok, why = miningEnd(w)
                if not ok then
                    local mining = w.results and w.results[1] and w.results[1].mining
                    if mining and mining.state == "failed" then return opened end
                    return opened, why or "stopped"
                end
            end
            opened = true
        elseif not openCell(above) then
            return opened
        end
    end
    return opened
end

-- The cell the Bot stands in, or nil when it cannot be read.
local function standing(b)
    local s = b:status()
    local at = s.ok and s.data and s.data.position
    return if at then {math.floor(at.x), math.floor(at.y + 0.25), math.floor(at.z)} else nil
end

-- Walks to the drops the last batch left, nearest first: those near the place it mined from that
-- `known`, read there before the batch, does not have. A drop first seen on the way is not one of
-- them. Picking up is best effort: a drop without a path stays, and two drops in a row that
-- are reached but not picked up (a full inventory) end it. Only a stopped or replaced walk fails. `trip.home` keeps
-- the place the Bot left, because blocks seen from there can be out of sight from the last drop.
-- The third result says whether the batch dropped anything, near enough to pick up or not.
local function collectDrops(b, name, known, trip)
    if known == nil then return true end
    wait(PICKUP_WAIT)
    local fresh, misses, seen = {}, 0, false
    for _, drop in dropRows(b) or {} do
        if not known[drop.runtimeId] then
            seen = true
            if (drop.distance or 0) <= PICKUP_RADIUS then fresh[drop.runtimeId] = true end
        end
    end
    if next(fresh) == nil then return true, nil, seen end
    if trip.home == nil then trip.home = standing(b) end
    for _ = 1, PICKUP_WALKS do
        local choice = nil
        for _, drop in dropRows(b) or {} do
            if fresh[drop.runtimeId] and drop.position then
                choice = drop
                break
            end
        end
        if choice == nil then return true, nil, true end
        local ok, why, path, reached, inside = pickUp(b, choice)
        if not ok and path and not inside then
            local opened, stopped = openAbove(b, name, choice)
            if stopped then return false, stopped end
            if opened then
                wait(PICKUP_WAIT)
                if dropLeft(b, choice.runtimeId) then
                    ok, why, path, reached = pickUp(b, choice)
                else
                    ok = true
                end
            end
        end
        if not ok and not path then return false, why end
        fresh[choice.runtimeId] = nil
        if ok then
            misses = 0
        elseif reached then
            misses += 1
            if misses >= 2 then return true, nil, true end
        end
    end
    return true, nil, true
end

-- How many items the main inventory holds, or nil when it cannot be read.
local function carried(b)
    local inv = b:inventory()
    if not inv.ok then return nil end
    local _, total = mainUsage(inv)
    return total
end

-- Whether each block of this type drops something: leaves do only now and then, and glass, ice and sculk do
-- not without Silk Touch. An item that floats by must not pass for a drop of theirs.
local function dropsItself(name)
    for _, part in {"leaves", "glass", "ice$", "sculk"} do
        if string.find(name, part) then return false end
    end
    return true
end

-- Mines one count across as many walks as it takes. `exhausted` means no visible block remains.
local function mineUnit(b, name, count, skipped, budget, trip)
    local left, got, spent, stalled = count, 0, 0, 0
    local spare = if count and trip.exact and dropsItself(name) then count else 0
    local empty, lost = 0, false
    while true do
        if lost then
            -- The drops did not arrive: go on at a block that is not beside water or lava, if there is one.
            lost = false
            local from = standing(b)
            local ready, problem, _, moved = nearVisible(b, name, name, table.clone(skipped), "only")
            if ready == nil then return false, problem end
            if ready and moved then
                trip.home = nil
            elseif moved and from then
                -- No such block came into reach: the rest is where the Bot was.
                local back, backWhy, path = tryWalk(b, from)
                if not back and not path then return false, backWhy end
            end
        end
        local known = knownDrops(b)
        local before = if spare > 0 then carried(b) else nil
        local ok, why, broken, elapsed, exhausted, refused = mineBatch(b, name, left, budget)
        if not ok and not refused then return false, why end
        local progress = false
        if ok then
            got += broken
            spent += elapsed
            progress = broken > 0
            if progress then
                local picked, pickWhy, seen = collectDrops(b, name, known, trip)
                if not picked then return false, pickWhy end
                -- Drops can fall where the Bot cannot go. Mine as many again as did not arrive, up to twice
                -- the count in all; blocks that drop nothing, and a Bot that gets nothing twice, are left at that.
                local after = if before then carried(b) else nil
                if after then
                    local gained = after - before
                    empty = if gained > 0 then 0 else empty + 1
                    if empty >= 2 or (gained <= 0 and not seen) then spare = 0 end
                    local again = math.clamp(broken - gained, 0, spare)
                    spare -= again
                    left += again
                    lost = again > 0
                end
            end
            if left then
                left -= broken
                if left <= 0 then return true, nil, got, spent, false end
                if not exhausted then continue end
            elseif not exhausted then
                return true, nil, got, spent, false
            end
        end
        -- With a place to go back to, a block that cannot be reached from the last drop is only
        -- skipped for good once going back is ruled out: it may be in reach from there.
        local tried = if trip.home then table.clone(skipped) else skipped
        local ready, problem, none, moved = nearVisible(b, name, name, tried, "first")
        if ready == nil then return false, problem end
        local returned = false
        if ready then
            if moved then trip.home = nil end
        else
            -- Picking up may have led the Bot out of sight of the rest: look again from where it mined.
            local home = trip.home
            trip.home = nil
            if home ~= nil then
                local back, backWhy, path = tryWalk(b, home)
                if not back and not path then return false, backWhy end
                returned = back
            end
            if not returned then
                -- Only blocks to make up for lost drops are missing: the count itself is mined.
                if count and got >= count then return true, nil, got, spent, false end
                if none then return true, nil, got, spent, true end
                return false, problem
            end
        end
        if not returned then
            for key in tried do skipped[key] = true end
        end
        if moved or progress or returned then
            stalled = 0
        else
            stalled += 1
            if stalled >= 2 and count and got >= count then return true, nil, got, spent, false end
            if stalled >= 2 then return false, "a visible " .. bare(name) .. " stayed out of reach" end
        end
    end
end

function skills.mine(b, step)
    -- The best tool the Bot carries for each block, as `destroy ... tool best`.
    if not step.condition then
        local ok, why, _, _, exhausted = mineUnit(b, step.name, step.count, {},
            600 + (step.count or 1) * 300, {exact = true})
        if not ok then return false, why end
        if exhausted then return false, "No " .. bare(step.name) .. " in sight within 16 blocks" end
        return true
    end
    local target = TIMES[step.condition]
    local mined, waited, now, needed, passed = 0, 0, 0, 0, 0
    if target then
        local why
        now, why = worldTime()
        if now == nil then return false, why end
        needed = (target - now) % DAY_TICKS
        -- Already night (13000-22999): the condition holds, so the step is done.
        if needed == 0 or (step.condition == "night" and now >= 13000 and now < 23000) then return true end
    end
    local before, skipped, trip = nil, {}, {}
    while true do
        if step.condition == "full" then
            local inv = b:inventory()
            if not inv.ok then return false, inv.reason end
            local used, total = mainUsage(inv)
            if used >= 36 and before ~= nil and total <= before then return true end
            before = total
        end
        local ok, why, count, elapsed, exhausted = mineUnit(b, step.name, MINE_BATCH, skipped, 1800, trip)
        if not ok then return false, why end
        mined += count
        waited += elapsed
        if exhausted then
            if mined > 0 then return true end
            return false, "No " .. bare(step.name) .. " in sight within 16 blocks"
        end
        if target then
            local previous = now
            now, why = worldTime()
            if now == nil then return false, why end
            passed += (now - previous) % DAY_TICKS
            if passed >= needed then return true end
            if waited > DAY_TICKS + WAIT_SLICE then return false, "the time of day is not passing" end
        end
    end
end

-- Blocks a right-click uses, so nothing can be placed by clicking them.
local USED_PARTS = {"chest", "table", "furnace", "smoker", "barrel", "door", "bed", "gate", "anvil", "shulker",
    "hopper", "dispenser", "dropper", "crafter", "lectern", "loom", "cutter", "composter", "campfire", "cauldron",
    "beacon", "jukebox", "noteblock", "grindstone", "pot", "cake", "brewing", "command", "frame", "repeater",
    "comparator", "daylight", "respawn", "bell", "vault",
    "dragon_egg"}
local PLACE_CELLS = {}
for dx = -2, 2 do
    for dz = -2, 2 do
        if dx ~= 0 or dz ~= 0 then table.insert(PLACE_CELLS, {dx, dz}) end
    end
end
-- Two blocks away first: beside the Bot, its own body can be in the way.
table.sort(PLACE_CELLS, function(a, c)
    local function score(cell) return math.abs(cell[1] * cell[1] + cell[2] * cell[2] - 4) end
    local as, cs = score(a), score(c)
    if as ~= cs then return as < cs end
    if a[1] ~= c[1] then return a[1] < c[1] end
    return a[2] < c[2]
end)
local PLACE_ATTEMPTS = 6
local TARGET_REFUSED = {not_a_target = true, out_of_reach = true, blocked = true}

-- A cell that is free, with a floor that a click does not use and room above to open a lid. A chest is
-- kept away from other chests: beside one it would become half of a double chest.
local function placeable(b, name, x, y, z, seen)
    local cell = typeAt(b, x, y, z, seen)
    if cell ~= "air" and cell ~= "cave_air" and cell ~= "short_grass" then return false end
    if not openCell(typeAt(b, x, y + 1, z, seen)) then return false end
    local floor = typeAt(b, x, y - 1, z, seen)
    if floor == nil or openCell(floor) or NOT_FLOOR[floor] then return false end
    if floor ~= "bedrock" then
        for _, part in USED_PARTS do
            if string.find(floor, part, 1, true) then return false end
        end
    end
    if name == "chest" then
        for _, side in {{1, 0}, {-1, 0}, {0, 1}, {0, -1}} do
            if typeAt(b, x + side[1], y, z + side[2], seen) == name then return false end
        end
    end
    return true
end

function skills.place(b, step)
    local s = b:status()
    if not s.ok then return false, s.reason end
    local at = s.data and s.data.position
    if at == nil then return false, "the Bot's position is not known" end
    local held = b:hold(step.name)
    if not held.ok then return false, held.reason end
    local name, seen, tried, problem = bare(step.name), {}, 0, nil
    local x, y, z = math.floor(at.x), math.floor(at.y + 0.25), math.floor(at.z)
    for _, dy in {0, -1, 1} do
        for _, side in PLACE_CELLS do
            local cx, cy, cz = x + side[1], y + dy, z + side[2]
            if placeable(b, name, cx, cy, cz, seen) then
                tried += 1
                local r = b:interact(cx, cy - 1, cz, {face = "up"})
                if r.ok then
                    for _ = 1, 4 do
                        wait(5)
                        if typeAt(b, cx, cy, cz) == name then return true end
                    end
                    problem = "the server did not accept it there"
                elseif TARGET_REFUSED[r.code] then
                    problem = r.reason
                else
                    return false, r.reason
                end
                if tried >= PLACE_ATTEMPTS then return false, "could not place " .. name .. " (" .. problem .. ")" end
            end
        end
    end
    return false, "no free place for " .. name .. " beside the Bot" .. (if problem then " (" .. problem .. ")" else "")
end

function skills.give(b, step)
    local ok, why = skills.come(b)
    if not ok then return false, why end
    if step.everything then return dropEverything(b, "give") end
    return dropExactly(b, step)
end

local steps = parse(a.steps)
local b = bot(a.bot)
for index, step in steps do
    log(string.format("%s %d/%d: %s", a.bot, index, #steps, step.text))
    local ok, why = skills[step.skill](b, step)
    if not ok then
        error(string.format("%s stopped at step %d/%d (%s): %s", a.bot, index, #steps, step.text, why or "failed"), 0)
    end
end
log(string.format("%s finished %d step%s", a.bot, #steps, if #steps == 1 then "" else "s"))
