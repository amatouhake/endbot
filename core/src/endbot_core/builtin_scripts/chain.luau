-- Built-in script `chain` (Endbot ships it; read-only in game, shared with every controller).
-- Runs skills one after another on one Bot, for the person who started it:
--   /botscript run chain Alice "come; hit zombie 3; mine oak_log 10; give oak_log 10"
-- Steps are separated by `;` or new lines. Every step is checked before the first one runs.
-- A step ends when its work is done; a failure, or another command that stops or replaces the
-- step's work, ends the whole chain and says which step it was. A new chain you start for the
-- same Bot stops this one (endbotd does that for this built-in), so the latest instruction wins.
--
-- Skills (Japanese names in brackets are accepted too):
--   stop                         [止まって]  stop what the Bot is doing
--   come                         [来て]      teleport to you (walking is not built yet)
--   hit [entity] [count] [every] [殴って]    attack the nearest entity of that type (default: nearest);
--                                            without count it keeps attacking, so it must be the last step
--   mine <block> [count]         [掘って]    break that many blocks of a type (default 1) with the best tool
--   give <item> [count]          [渡して]    come to you, then drop that many of the item (default 1)
local a = params {
    param.bot "bot",
    param.string "steps",
}

local MAX_STEPS = 16
local MAX_COUNT = 1000
local MAX_INTERVAL = 1200
local WAIT_SLICE = 200 -- ticks per job:wait, so a stop or a revoked grant is noticed between slices

local ALIASES = {
    stop = "stop", ["止まって"] = "stop", ["止まれ"] = "stop", ["止めて"] = "stop",
    come = "come", ["来て"] = "come", ["こっち来て"] = "come",
    hit = "hit", ["殴って"] = "hit", ["攻撃して"] = "hit",
    mine = "mine", ["掘って"] = "mine",
    give = "give", ["渡して"] = "give", ["ちょうだい"] = "give",
}
-- Names `drop` treats as something other than one item type; a give step never empties slots or armor.
local NOT_ITEMS = {all = true, stack = true, offhand = true, head = true, chest = true, legs = true, feet = true}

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
    local id = string.lower(word)
    return if string.find(id, ":", 1, true) then id else "minecraft:" .. id
end

local function bare(id)
    return (string.gsub(string.lower(id or ""), "^minecraft:", ""))
end

-- One step's text to {skill, ...arguments}; nil and the reason when it is not a valid step.
local function parseStep(text)
    local w = words(text)
    local skill = ALIASES[string.lower(w[1])] or ALIASES[w[1]]
    if skill == nil then return nil, "unknown skill " .. w[1] .. " (stop, come, hit, mine, give)" end
    local rest = table.move(w, 2, #w, 1, {})
    if skill == "stop" or skill == "come" then
        if #rest > 0 then return nil, skill .. " takes nothing" end
        return {skill = skill}
    elseif skill == "hit" then
        local step, i = {skill = "hit", entity = "nearest"}, 1
        if rest[i] ~= nil and tonumber(rest[i]) == nil then
            local entity = string.gsub(rest[i], "^@", "")
            if not typeName(entity) then return nil, "hit: invalid entity type " .. rest[i] end
            step.entity = entity
            i += 1
        end
        if rest[i] ~= nil then
            step.count = whole(rest[i], 1, MAX_COUNT)
            if step.count == nil then return nil, "hit: count must be 1-" .. MAX_COUNT end
            i += 1
        end
        if rest[i] ~= nil then
            step.interval = whole(rest[i], 1, MAX_INTERVAL)
            if step.interval == nil then return nil, "hit: every must be 1-" .. MAX_INTERVAL .. " ticks" end
            i += 1
        end
        if rest[i] ~= nil then return nil, "hit [entity] [count] [every]" end
        return step
    else -- mine and give take a type and an optional count
        if not typeName(rest[1]) then return nil, skill .. " needs " .. (if skill == "mine" then "a block" else "an item") .. " type" end
        if skill == "give" and NOT_ITEMS[string.lower(rest[1])] then return nil, "give needs one item type, not " .. rest[1] end
        local step = {skill = skill, name = qualified(rest[1])}
        if rest[2] ~= nil then
            step.count = whole(rest[2], 1, if skill == "mine" then MAX_COUNT else 10455)
            if step.count == nil then return nil, skill .. ": invalid count " .. rest[2] end
        end
        if rest[3] ~= nil then return nil, skill .. " <type> [count]" end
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

function skills.stop(b)
    local r = b:stop()
    if not r.ok then return false, r.reason end
    return true
end

function skills.come(b)
    local r = b:tp("me")
    if not r.ok then return false, r.reason end
    if r.job == nil then return true end
    local w = await(r.job, 200)
    if w == nil then return false, "the teleport was not acknowledged" end
    if not w.ok then return false, w.reason end
    if w.reason ~= "arrived" then return false, w.reason end
    return true
end

function skills.hit(b, step)
    local options = {}
    if step.count ~= nil then options.count = step.count end
    if step.interval ~= nil then options.interval = step.interval end
    if step.count == nil and step.interval == nil then options.mode = "continuous" end
    local r = b:attack("@" .. step.entity, options)
    if not r.ok then return false, r.reason end
    if r.job == nil then return true end
    if step.count == nil then
        -- Endless: the run keeps the attack going until someone stops it; that is how it ends well.
        local w = await(r.job, nil)
        if not w.ok then return false, w.reason end
        return true
    end
    local w = await(r.job, 200 + step.count * math.max(step.interval or 20, 20) * 2)
    -- No explicit stop on a timeout: the chain ends, and the run's cleanup stops only the inputs this run
    -- still owns, never a command someone started since.
    if w == nil then return false, "no " .. step.entity .. " was hit in time" end
    if not w.ok then return false, w.reason end
    if w.reason ~= "count reached" then return false, w.reason end
    return true
end

function skills.mine(b, step)
    -- The best tool the Bot carries for each block, as `destroy ... tool best`.
    local r = if step.count == nil then b:destroy(step.name, {tool = "best"})
        else b:destroy(step.name, {count = step.count, tool = "best"})
    if not r.ok then return false, r.reason end
    if r.job == nil then return true end
    local w = await(r.job, 600 + (step.count or 1) * 300)
    if w == nil then return false, "not done in time" end -- the run's cleanup stops only its own mining
    if not w.ok then return false, w.reason end
    local mining = w.results and w.results[1] and w.results[1].mining
    if mining ~= nil and mining.state ~= nil then
        if mining.state ~= "completed" then return false, w.reason end
    elseif w.reason ~= "block count reached" and w.reason ~= "completed" then
        return false, w.reason
    end
    return true
end

function skills.give(b, step)
    local ok, why = skills.come(b)
    if not ok then return false, why end
    local count = step.count or 1
    -- drop gives what it has; a give step that cannot hand over the whole amount gives nothing.
    local inv = b:inventory()
    if not inv.ok then return false, inv.reason end
    local held = 0
    for _, slot in (inv.data and inv.data.slots) or {} do
        if bare(slot.name) == bare(step.name) then held += slot.count or 0 end
    end
    if held < count then return false, string.format("has %d %s, not %d", held, bare(step.name), count) end
    local r = b:drop(step.name, {count = count})
    if not r.ok then return false, r.reason end
    return true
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
