# Endbot commands

What a player with a controller grant can type and tap in game: `/bot`, `/botask`, `/botgroup`,
`/botscript` and `/botweb`.
Access is granted by the server's operator ([controller enrollment](OPERATIONS.md#granting-access)); the
roles and what each may do are in [PERMISSIONS.md](PERMISSIONS.md).

How these commands are implemented is in [BOT_CONTROL.md](BOT_CONTROL.md). What was checked on real servers is in
the [validation status](COMPATIBILITY.md#bot-operations).

**Contents**

- [Basics](#basics)
  - [Quick start](#quick-start)
  - [Help, list and status](#help-list-and-status)
  - [Operational states](#operational-states)
  - [Command results](#command-results)
  - [Reply language](#reply-language)
  - [Control forms](#control-forms)
- [Bots: spawn, despawn and move](#bots-spawn-despawn-and-move)
  - [Lifecycle](#lifecycle)
  - [Teleport](#teleport)
  - [Chunk loading range](#chunk-loading-range)
- [Movement and actions](#movement-and-actions)
  - [Walking to a destination](#walking-to-a-destination)
  - [Moving, sprinting and stopping](#moving-sprinting-and-stopping)
  - [Looking](#looking)
  - [Jump, attack and use](#jump-attack-and-use)
  - [Holding use](#holding-use)
  - [Durations (`for`) and charged presses (`hold`)](#durations-for-and-charged-presses-hold)
- [Inventory](#inventory)
  - [Inventory and hotbar](#inventory-and-hotbar)
  - [Swap and hold](#swap-and-hold)
  - [Dropping items](#dropping-items)
  - [Containers](#containers)
  - [Recipes](#recipes)
  - [Crafting](#crafting)
- [Blocks and entities](#blocks-and-entities)
  - [Targets: crosshair, coordinates, block types and `@` entities](#targets-crosshair-coordinates-block-types-and--entities)
  - [Areas: `within` and `except`](#areas-within-and-except)
  - [Interacting with blocks](#interacting-with-blocks)
  - [Mining blocks](#mining-blocks)
  - [Looking around](#looking-around)
  - [Entities and vehicles](#entities-and-vehicles)
- [Other features](#other-features)
  - [Asking in plain language](#asking-in-plain-language)
  - [Shared Group menus and results](#shared-group-menus-and-results)
  - [Scripts and triggers](#scripts-and-triggers)
  - [Linking the web](#linking-the-web)
- [Appendix](#appendix)
  - [Syntax summary](#inputs-and-actions)
  - [Autocomplete](#autocomplete)

## Basics

How commands, replies, menus and help work. Read this first.

### Quick start

Every command names its Bot; there is no selected target.

```text
/bot Alice spawn
/bot Alice tp me
/bot Alice jump
/bot Alice attack continuous
/bot Alice stop
/bot Alice despawn
```

Typing `/bot` alone opens the Bot list. `/bot Alice` opens Alice's menu, and `/bot #group` opens the group
operation menu (see [control forms](#control-forms)).

### Help, list and status

Show the command summary, the known Bots, or one Bot's state.

```text
/bot help
/bot help <page>
/bot help <operation>
/bot list
/bot <name> status
```

| Command | What it shows |
| --- | --- |
| `/bot help` | Help page 1 |
| `/bot help <page>` | Page 1, 2 or 3 of the command summary, modeled on vanilla Bedrock `/help` |
| `/bot help <operation>` | Every syntax of that operation with a short explanation, for example `/bot help move` |
| `/bot list` | Every known profile with its lifecycle state, owner and visibility, as `Alice [online] (yours, shared)` |
| `/bot <name> status` | Runtime state, plus dimension, position and rotation from BDS while the Bot is in the world, then the owner and visibility |

The help pages cover:

- page 1: lifecycle, status and teleport;
- page 2: movement and actions;
- page 3: inventory, blocks and Bot settings.

Each help line is its own chat message, so it reads well in Bedrock chat.

```text
--- Endbot help page 1 of 3: lifecycle, status and teleport ---
/bot ping | /bot list | /bot help - connectivity, profiles, this help
/bot menu - open the Bot control forms (players only)
/bot <name> spawn - create or connect a Bot
/bot <name> resume - reconnect a profile without moving it
...
Next page: /bot help 2 - detail: /bot help <command>
```

```text
Endbot help: move
/bot <name> move forward|backward|left|right|stop
/bot <name> move forward|backward|left|right for <ticks>
Movement acts as held input; stop halts it. for stops it after that many ticks.
```

Notes:

- `status` shows `yaw=` in the range [0, 360), the same as `look`'s result and a script's `status` `data.look`.
- At the server console, `/bot` alone shows help page 1 instead of the list.
- The owner is shown by name: `yours` for your own Bot, and `unowned` or `no owner` for a Bot with none. `/bot list`
  names another player's private Bot too; operating it is refused.

### Operational states

What `/bot list` and `status` mean by each state:

| State | Meaning |
| --- | --- |
| `connecting` | A requested session has not spawned yet |
| `online` | The session is active |
| `reconnecting` | An explicit reconnect or an automatic retry is in progress |
| `offline` | The Bot is intentionally offline |
| `failed` | Retries ran out; `status` includes the last error |

- Each Bot reconnects and takes input independently of every other Bot.
- After an unexpected disconnect, a Bot keeps its UUID and retries with growing waits, at most 30 seconds apart, until
  the configured number of attempts.
- The attempts start again once the Bot has stayed online for 30 seconds. A Bot that loses its connection sooner after
  each login ends `failed`; `resume`, `reconnect` or `spawn` starts it again.
- `reconnect` and a live `rename` wait for the old connection to close first, so two sessions never overlap.

### Command results

Every reply about a Bot starts with `Endbot: <Bot>: ` and says what was applied, including errors and syntax errors.

```text
/bot Alice move forward       -> Endbot: Alice: movement set to forward
/bot Alice jump               -> Endbot: Alice: jump once requested
/bot Alice use continuous     -> Endbot: Alice: use continuous started
/bot Alice stop               -> Endbot: Alice: movement and actions stopped (sprint/sneak off)
/bot Alice hotbar 2           -> Endbot: Alice: hotbar slot 2 selected
/bot Alice move sideways      -> Endbot: Alice: Unknown or invalid Bot action: move
```

- Look replies include yaw and pitch; interaction replies include the block and face.
- Rename and lifecycle replies name the requested change.
- An error names the action, for example `Endbot: Alice: move failed: Bot is offline`.

A reply confirms that the input was applied or the request accepted, not the outcome. BDS still decides collision,
item use, reach and every other world result; check with `status` and by looking at the world.

Connecting is asynchronous: `connecting` does not mean the spawn has finished.

### Reply language

Replies, help text and menus come in English or Japanese.

| `[ui] language` in `endbot.toml` | Language |
| --- | --- |
| `"auto"` (default) | Each player's game client language: Japanese clients see Japanese, all others English |
| `"en"` | English for every player |
| `"ja"` | Japanese for every player |

The operator sets this ([configuration](OPERATIONS.md#settings)).

Only the wording changes. Command words and syntax stay English in every language:

- the help shows `/bot <name> move forward|backward|left|right for <ticks>` with a Japanese description;
- form mode buttons and clause fields keep their command names (`once`, `continuous`, `interval <ticks>`,
  `for <ticks>`), so forms still teach the typed command;
- the gray echo of a form's command is unchanged.

These stay English:

- the server console and the server log;
- the `/bot` description in command autocompletion;
- messages from the Endbot runtime, for example a missing Bot.

A notice from an ongoing job, such as continuous mining ending, uses the language of the player who started it.

Japanese text uses only kana, kanji, ASCII and the Japanese comma and full stop, because the Bedrock chat font lacks
many symbols (arrows show as boxes).

### Control forms

Run the common operations from Bedrock menus instead of typing them.

```text
/bot               -> Bot and Group target list (players); help page 1 (console)
/bot menu          -> the same target list
/bot Alice         -> Alice's menu (same as /bot Alice menu)
/bot Alice menu    -> Alice's actions and compact state/position summary
/bot #miners       -> the group operation menu (same as /bot #miners menu)
/bot #miners menu  -> the same operation menu, applied to #miners
```

#### The target list

The list is ordered by what `/bot` can address:

1. online Bots, by name; connecting, retrying and failed Bots carry a dark `JOIN`, `RETRY` or `FAIL` prefix;
2. one `Offline (n)...` button holding the offline Bots;
3. `#group (count)` entries, which open the group operation screen directly;
4. `+ New Bot here`;
5. **Manage groups...**, which opens `/botgroup menu`;
6. **Scripts...**, which opens `/botscript menu` (only when scripting is enabled).

Group management is not a `/bot` operation, so it appears only as that link.

#### A Bot's screen

Category names follow Minecraft's control settings. An online Bot has:

| Button | What it holds |
| --- | --- |
| Stop everything | `stop` |
| Movement | move, goto, jump, sprint / sneak |
| Look | look |
| Teleport | tp |
| Gameplay | attack, use item, destroy, interact, nearby entities (**Look around...**), interact with entity, dismount |
| Inventory | list inventory, recipe, hotbar, hold, swap, drop, containers, craft |
| Bot | resume/spawn, reconnect, confirmed despawn, radius and status |

- An offline Bot offers resume/spawn, radius and the Bot settings category.
- The Bot settings offer rename and a confirmed forget; forget still needs an offline Bot.
- A group screen has the same operations and works with mixed or offline members, reporting failures per
  operation. Rename and forget need an individual Bot.

#### Mode forms

Jump and Use item have no target: they offer the command's modes, `once`, `continuous`, `interval`, `stop`, plus
`for` for Use item. Attack, Interact and Destroy blocks first ask what to aim at, then open one form for how it
repeats:

| Button | On | Target |
| --- | --- | --- |
| Crosshair... | Attack, Interact, Destroy blocks | What the Bot looks at |
| `x y z...` | Interact, Destroy blocks | One block, with its face |
| `<block type>...` | Interact, Destroy blocks | The nearest block of a type, with `within` and `except` |
| `@<entity>...` | Attack, Interact | An entity type, `nearest` or an id |

- On Jump and Use item, a mode without parameters runs at once, and a mode with parameters opens a form with only
  its clauses, named as typed: `interval <ticks>`, `hold <ticks>`, `for <ticks>` and `count`. Ticks are 20 per
  second.
- Every target form asks for the target, then a `mode` (`once`, `continuous`, `interval`; Destroy blocks has no
  `interval`) and the same clauses. The crosshair form has no target field, and Destroy blocks adds `within` and
  `except` to it, which apply to `continuous` only, as in the typed command. Destroy blocks `x y z...` is one block
  and has none.
- A blank optional clause is left out: a blank `for` means until stopped, a blank `count` means no limit.
- Use item `once` opens a form because it accepts `hold`.
- Move opens one form for `move <direction> [for <ticks>]`; a quick single tap of movement is left to the command.
- Go to opens one form for `goto <player>` or `goto <x> <y> <z>`.

Example: three charged bow shots are Use item, `interval...`, with interval 30, hold 20, count 3.

#### Using the forms

- Dropdowns, sliders and text fields take the input. Coordinate fields accept the same `~` forms as the command,
  and their labels say what `~` is relative to.
- Closing a form, or cancelling the despawn confirmation, returns to the screen it came from.
- Submitting closes the form and the normal chat reply appears; run `/bot` again to continue.
- Each command a button or form runs is echoed once in gray as its typed form, for example
  `/bot Alice use interval 30 hold 20 for 80`, before the reply. Menu navigation is not echoed.

A form does exactly what the typed command does, with the same permission check and replies. If your permission is
revoked while a form is open, submitting it gets the usual permission reply.

These stay command-only: the `facing` clause of `spawn` and `tp`, and the help detail pages. Coordinate spawn, block
interaction and rename/forget do have form controls.

The server console cannot open forms: `/bot menu` there replies with a pointer to `/bot help`, and a bare target such
as `/bot Alice` keeps the player-only menu reply.

## Bots: spawn, despawn and move

Creating Bots, taking them offline and bringing them back, names, limits, teleporting and the chunk loading range (help page 1).

### Lifecycle

Create, connect, disconnect, rename and remove a Bot.

```text
/bot <name> spawn
/bot <name> spawn at <player>
/bot <name> spawn at <x> <y> <z>
/bot <name> spawn at <x> <y> <z> facing <yaw> <pitch>
/bot <name> spawn at <x> <y> <z> facing <player>
/bot <name> spawn at <x> <y> <z> facing <x> <y> <z>
/bot <name> spawn at <x> <y> <z> in <dimension>
/bot <name> resume
/bot <name> reconnect
/bot <name> despawn
/bot <name> forget
/bot <name> rename <new-name>
/bot <name> visibility shared|private
/bot <name> owner <GamerTag>
```

| Operation | What it does |
| --- | --- |
| `spawn` | Creates the profile if needed and places the Bot at you; `at` places it at a player or at coordinates. An existing offline profile keeps its UUID but goes to the requested place |
| `resume` | Reconnects an existing profile without moving it, so BDS's saved player position wins |
| `reconnect` | Disconnects and reconnects without changing identity or location |
| `despawn` | Takes the Bot offline on purpose and cancels automatic reconnect |
| `forget` | Removes the Endbot registration of an offline Bot; BDS player data is kept |
| `rename` | Renames the Bot; a live Bot keeps its UUID and reconnects so its login name changes |
| `visibility` | Makes the Bot `shared` or `private` |
| `owner` | Console only: assigns the Bot to a player |

Example:

```text
/bot Alice spawn at 100 64 -20 in nether
/bot Alice rename Miner_1
```

#### Names

- 1–16 ASCII letters, digits or underscores.
- Names are case-insensitive: `alice` and `Alice` collide.
- The names of online real players are refused. Endbot cannot see every offline player's GamerTag, so avoid names of
  known real players.
- `help`, `list`, `menu` and `ping` (any case) are reserved, because `/bot help`, `/bot list`, `/bot menu` and
  `/bot ping` use them. Creating or renaming to one is refused from commands, forms and scripts. A Bot that already
  has such a name keeps working; `/bot list` and its menu mark it and suggest `rename`.

#### Spawn notes

- `spawn at <player>` places the Bot where that player stands, looking the same way, as `tp <player>` sends it
  there. `me` is you. The player must be online, and one word after `at` is always a player's name.
- From the server console, `spawn` without coordinates leaves placement to BDS: a new Bot appears at the world spawn
  point, a known Bot where it last was. Use `spawn at <x> <y> <z> in <dimension>` to place it.
- Coordinates and the dimension are checked before anything is created, and a first spawn refuses an active real
  player's name; an existing Bot may reuse its own UUID and name. A refused spawn changes nothing.
- If a spawn never reaches the world, `resume`, `reconnect`, `despawn`, `forget` or `rename` discards its pending
  placement, so it is never used later.

#### Limits

`spawn`, `resume` and `reconnect` respect the operator's `[limits]` ([Bot limits](OPERATIONS.md#bot-limits)).

- A Bot that would take a slot kept for human players, or exceed `max-bots`, is refused with the current counts.
- A Group or script fails only the affected members.
- `despawn` and `forget` are never limited.
- Bots already online stay online when the limit is lowered.

#### Visibility and owner

- `visibility`, `forget` and `rename` are for the Bot's owner or the console.
- In the menu, the owner finds **Make private** or **Share with controllers** under **Bot...**, **Profile...**.
- An unowned Bot stays shared: `visibility` is refused with a pointer to the console's `owner` command, so a player
  cannot claim an older Bot by making it private.
- `owner` (console only) assigns the Bot to the named online player or controller. It keeps the Bot's visibility, or
  uses the configured default for a Bot that had none.

### Teleport

Move a Bot to a player, coordinates, or another dimension.

```text
/bot <name> tp me
/bot <name> tp <player>
/bot <name> tp <x> <y> <z>
/bot <name> tp <x> <y> <z> facing <yaw> <pitch>
/bot <name> tp <x> <y> <z> facing <player>
/bot <name> tp <x> <y> <z> facing <x> <y> <z>
/bot <name> tp <x> <y> <z> in <dimension>
```

- Dimensions: `overworld`, `nether` and `end` (their Minecraft namespaced IDs), or a raw namespaced ID.
- `in <dimension>` comes last, as in `spawn`. The dimension may also lead: `tp in <dimension> <x> <y> <z>` and
  `spawn in <dimension> at <x> <y> <z>` mean the same.
- The **Teleport...** and **Spawn at...** forms have a **Dimension** list for coordinates. Its first
  choice, **Not specified**, writes no `in <dimension>`; with a player chosen as the destination the list is not
  used.
- `~` in the destination and in `facing` are measured from the same moment.
- `facing <yaw> <pitch>` sets the angles ([Looking](#looking)). `facing <x> <y> <z>` turns the Bot's eyes to that
  point, and `facing <player>` to that player's eyes. One word after `facing` is always a player's name.
- `me` in place of a player's name is you, wherever a player is named: `tp me`, `spawn at me`, `facing me` and
  `look at me`. It needs you in the game, so the server console is refused.
- `facing` and `in <dimension>` mean the same in `spawn` and `tp`, and go together:
  `tp 100 64 -20 facing Steve in nether`.
- `tp` also takes the angles without the word: `tp <x> <y> <z> <yaw> <pitch>`.
- Teleport does not use vanilla `/tp` and does not need cheat permissions.

Example:

```text
/bot Alice tp me
/bot Alice tp 100 64 -20 facing Steve
/bot Alice tp 100 64 -20 in nether
```

A Bot teleported into the air falls and lands normally.

### Chunk loading range

Set how many chunks around a Bot the server sends it.

```text
/bot <name> radius <chunks>
/bot <name> radius
/bot <name> radius default
```

| Form | What it does |
| --- | --- |
| `radius <chunks>` | Sets this Bot's range, 2..32 chunks |
| `radius` | Shows the requested value, where it comes from, and the server's answer |
| `radius default` | Removes the Bot's own value; the shared setting applies again |

Example:

```text
/bot Idle radius 5
/bot Explorer radius 12
/bot Alice radius         -> Endbot: Alice: chunk radius 12 (Bot override); server confirmed 10
```

- Without a Bot value, `[runtime].chunk-radius` in `endbot.toml` applies (default 5).
- A change affects only that Bot and applies at once while online, without reconnecting.
- Offline Bots can be configured too; they show `applies when online`.
- The Bot's value survives reconnect, rename and runtime restart.
- Right after a change the reply says `server confirmation pending`; query again (or use `status`) to see the
  confirmed range.

Use a small range for Bots that stay put and a larger one for exploring Bots. BDS can adjust either request; on the earlier
Endstone/BDS pair a request for 3 became 5 ([validation status](COMPATIBILITY.md#bot-operations)).

The range does not change the server's simulation distance, move the Bot, or guarantee terrain generation. See
[operator configuration](OPERATIONS.md#chunk-radius).

## Movement and actions

Walking, looking, jumping, attacking and using items, and how long an action lasts (help page 2).

### Walking to a destination

Ask the Bot to walk around obstacles to a player or to fixed coordinates.

```text
/bot <name> goto <player>
/bot <name> goto <x> <y> <z>
```

Example:

```text
/bot Alice goto me
/bot Alice goto Steve
/bot Alice goto 100 64 -20
```

- A player destination is where that player stands when the command is accepted; the Bot does not keep following a
  moving player. Going to a player finishes beside them rather than inside their position.
- Coordinate destinations use the same `~` forms as `tp`, relative to the command source. `goto me` needs a player
  command source.
- The walk is limited to 64 blocks horizontally and 24 vertically. The Bot walks, steps up one block and drops at
  most three; it does not fly, dig, place blocks or use doors deliberately.
- The destination is planned over the terrain when the command is accepted. If the Bot becomes stuck or the first
  route proves wrong, Endbot reads the terrain again and replans at most twice.
- Planning uses a snapshot of static blocks. It does not predict moving players, mobs, temporary obstructions or
  doors opening; those can make the Bot stuck and consume one of the replans.
- A riding or sneaking Bot, or one using a container, cannot start `goto`. Starting continuous mining or opening a
  container ends the walk; `stop`, `move stop`, another `goto` or a directional `move` replaces or stops it.
- The reply means the walk started. Its result appears as a job end: `arrived`, `no safe walking path was found`,
  `the destination is too far to walk`, `the walking path search grew too large`, `the terrain could not be read in
  time`, `the Bot could not make progress` or `the walk timed out`.
- The whole job times out after three minutes, including terrain reads and replanning. Death, disconnect or a
  dimension change ends it without resuming.

### Moving, sprinting and stopping

Movement acts as a held key until stopped.

```text
/bot <name> move forward|backward|left|right|stop
/bot <name> move forward|backward|left|right for <ticks>
/bot <name> sprint on|off
/bot <name> sneak on|off
/bot <name> stop
```

- `stop` clears movement, scheduled actions, sprint and sneak, and ends mining. The Bot stays connected.
- `look` keeps its last rotation after `stop`.

### Looking

Turn the Bot to an angle, or toward a point, a player or an entity.

```text
/bot <name> look <yaw> <pitch>
/bot <name> look at <x> <y> <z>
/bot <name> look at <player>
/bot <name> look at @<type|id|nearest>
```

| Value | Meaning |
| --- | --- |
| yaw | Degrees: 0 faces south (+Z), 90 west (-X), 180 north, 270 east; any value is taken modulo 360 |
| pitch | -90 (straight up) to 90 (straight down) |

- `look` answers once BDS reports the new rotation (within 1 degree), so an `attack`, `use`, `destroy` or `interact`
  sent right after it acts on the new view.
- `look at` turns the Bot's eyes, 1.62 blocks above its feet, to that exact point. A crosshair `destroy`, `interact`
  or `target` after it therefore acts on the block that holds the point. Whole numbers are a block's corner: name a
  point inside the block, such as `1.5 64.5 2.5` for the block at `1 64 2`.
- `look at <player>` turns to that player's eyes, as `tp ... facing <player>` does; the player must be online. One
  word after `at` is a player's name unless it starts with `@`, and `look at me` turns to you, as `tp me` comes to
  you.
- `look at @<type|id|nearest>` picks an entity the way [`entity @...`](#looking-around) does, within 16 blocks, and
  aims half a block above its feet, where `attack @...` and `interact @...` aim.
- Both turn once, toward where the player or entity is at that moment. The Bot does not keep following.
- If BDS does not report it within about 0.5 s (10 ticks at 20 TPS), `look` fails with a timeout; the Bot may still
  turn.
- A typed `look <yaw> <pitch>` reply echoes the angles as you gave them. The Look form's slider runs from -180 to
  180, and any value is applied modulo 360.

### Jump, attack and use

Press an action once, keep it going, or repeat it on an interval.

```text
/bot <name> jump|attack|use [once|continuous|interval <ticks>|stop]
/bot <name> jump|attack [continuous|interval <ticks>] count <n>
/bot <name> use interval <ticks> count <n>
/bot <name> use hold <ticks> [interval <ticks>] count <n>
```

| Mode | Meaning |
| --- | --- |
| `once` (default) | One press |
| `continuous` | Every input tick (20 per second) |
| `interval <ticks>` | Every that many ticks, 1–72000 |
| `stop` | Stops this action |

Example: `/bot Alice attack interval 20` attacks once a second.

`count <n>` (1–72000) ends a repeating `jump` after that many jumps and a repeating `attack` after that many hits on
an entity; a swing at nothing is not counted. Alone it means `continuous`.

`use` counts presses, each counted when it is released, so its `count` needs `interval` or `hold`:
`use hold 30 count 3` shoots a bow three times. A plain `use continuous` is one press however long it lasts, and
takes no `count`. A trigger with nothing usable in hand presses nothing and is not counted.

`use` uses the held item in the air, such as food, a bow or a trident. With an empty hand it does nothing. Endbot
never invents an item or runs a server command.

### Holding use

`use continuous` holds right-click until `use stop` or `stop`, for example to charge and throw a trident or shoot a
bow.

- Eating needs vanilla's eating conditions.
- `use once` and `use interval` are short presses; they do not hold long enough to eat or fully charge an item.
- Switching hotbar slots releases the previous item.

`use for <ticks>` holds use for 1–72000 input ticks, then releases. For example, `/bot Alice use for 40` is one
two-second hold, enough to charge a bow or trident.

- The hold starts with the first use. If a block interaction is still pending, the hold waits without losing time.
- Stopping before that first use cancels it without a release.
- A hand that starts empty stays a no-op; it does not wait for a future pickup.
- The reply confirms the request, not a shot or a meal. It is a duration: food may finish early, repeat during a
  long hold, or fail vanilla's conditions. Server lag affects the outcome.
- `use stop` and `stop` release early, which can fire a charged item.
- Selecting a hotbar slot releases and cancels it; death, a dimension change and disconnect discard it.
- A new timed use replaces the previous one with a fresh hold and deadline.
- When it ends, movement and other inputs continue. Nothing resumes after reconnect.

### Durations (`for`) and charged presses (`hold`)

`for <ticks>` sets how long an input keeps going, for every action, movement and continuous mining. `hold <ticks>`
makes each use press a charged press.

```text
/bot Alice move forward for 40                 walk forward for 2 seconds, then stop moving
/bot Alice jump for 100                        jump every tick for 100 ticks (same as jump continuous for 100)
/bot Alice attack interval 20 for 200          attack every 20 ticks for 200 ticks
/bot Alice use for 40                          hold use for 40 ticks, then release (unchanged)
/bot Alice use hold 30                         charge for 30 ticks, release once
/bot Alice use hold 30 for 200                 charge 30 / release, repeated back to back for 200 ticks
/bot Alice use hold 30 interval 40 for 200     start a 30-tick charge every 40 ticks for 200 ticks
/bot Alice destroy for 200                     continuous mining for 200 ticks
/bot Alice destroy count 64                    continuous mining until 64 blocks are broken
```

Rules:

- All values are 1–72000 input ticks (20 per second).
- Without a mode an action is `once`; with `for` it is `continuous`.
- `once ... for` and `stop ... for` are refused, because one press has no duration.
- `interval`, `hold` and `for` may come in any order, at most once each. `interval` replaces `once`/`continuous`.

How `for` runs:

- It counts from the command (the next input tick), so the input runs for exactly that many ticks.
- Exception: plain `use for <ticks>` / `use continuous for <ticks>` counts from its first use, so a delayed press does
  not lose its charge (see [holding use](#holding-use)).
- When it ends, only that input stops; movement, other actions, sprint/sneak and mining continue.
- A new command for the same input replaces its deadline; a command without `for` removes it.
- `stop`, `<input> stop`, death and disconnect end it early.
- `status` lists every input that is running, with the ticks left where it has a `for`, for example
  `inputs: move forward 30 ticks left, attack continuous, use interval 40 hold 30, sprint`.

How `interval` treats the held item:

- An `interval` action outlives the item it first used. Using up a stack (drinking a potion) or an empty hand ends
  only the press in progress; the next trigger uses whatever is held then.
- A trigger with an empty hand sends nothing and waits for the next interval.
- `once`, `continuous` and plain `use for` still cancel when their item is used up or the hotbar slot changes.

How `hold` works (use only):

- Each press holds use for `hold` ticks, then releases, like `use for`, so a bow or trident can shoot repeatedly.
- `hold` alone charges once.
- `hold ... for` (or `continuous hold`) starts the next charge right after the release.
- `hold ... interval <ticks>` starts a charge every interval ticks. The interval must be longer than the hold, so each
  release gets its own tick.
- A `for` deadline in the middle of a charge releases at once, which may fire a partly charged item. Pick a multiple
  of the press cycle to avoid it.
- Hotbar selection, a changed or empty held item, a dimension change, death and disconnect cancel holds. They never
  resume after reconnect.
- Each release confirms an input, not a shot.

`count <blocks>` is the `destroy`-only partner of `for`; see [mining blocks](#mining-blocks). Item-count conditions
for other inputs are not available.

The Jump, Attack, Use item, Move and Destroy blocks forms offer the same clauses (see [control forms](#control-forms)).

## Inventory

What a Bot carries, what it holds and what it drops (help page 3).

### Inventory and hotbar

See what a Bot carries and which slot it holds.

```text
/bot <name> inventory
/bot <name> hotbar
/bot <name> hotbar <1-9>
```

Slots are numbered as on the game screen, and every inventory command uses these labels:

| Label | Slot |
| --- | --- |
| 1–9 | Hotbar |
| 10–36 | Main inventory |
| `offhand`, `head`, `chest`, `legs`, `feet` | Offhand and armor |

Example: `inventory` lists slots like `3: diamond_pickaxe x1, 10: stone x64`.

- `inventory` lists only non-empty slots, without the `minecraft:` prefix, with counts.
- Tools and armor show remaining/maximum durability, for example `iron_pickaxe x1 (210/250)`.
- An empty inventory reports `inventory is empty`; equipment alone is still listed.
- `inventory` reads BDS directly and changes nothing. In forms, **Inventory... → List inventory** runs it.
- `hotbar` shows the selected slot and the hotbar items; `hotbar <1-9>` selects a slot.
- An offline Bot reports that it is not in the world. Ordinary Xbox players cannot be inventory targets.

Pickups show up by themselves, normally within about 0.2 seconds, so `hotbar`, `drop` and held-item actions can use
them without reconnecting. An empty or unknown selected slot fails with `Selected hotbar slot is empty`. If a picked-up
item seems missing and the server lacks the matching Endbot plugin, reconnecting the Bot recovers it.

### Swap and hold

Rearrange stacks or bring an item into the hand.

```text
/bot <name> swap <a> <b>
/bot <name> hold <item>
/bot <name> hold best [for <block type>] [spare <uses>] [with silk_touch|fortune]
```

`swap <a> <b>` exchanges two whole stacks in slots 1–36.

- One empty side makes it a move. Equal slots or two empty slots are errors.
- Offhand and armor are not included; equipping is not available.
- Examples: `/bot Alice swap 10 2` exchanges a main and a hotbar slot; `/bot Alice swap 1 36` moves a hotbar stack
  into an empty main slot.

`hold <item>` takes an exact identifier, `diamond_pickaxe` or `minecraft:diamond_pickaxe`. Upper and lower case are the
same: `hold Stone` is `hold stone`.

- If the item is on the hotbar, it selects the lowest matching hotbar slot, like `hotbar <n>`.
- Otherwise it swaps the lowest matching main slot into the selected hotbar slot, sending that slot's stack back.
- A missing item is reported by the identifier you asked for.

Replies describe requests, not results, for example `hold diamond_pickaxe: selected hotbar 3 requested` or
`hold diamond_pickaxe: moved slot 14 to hotbar 1 requested`.

#### Holding the best tool

`hold best` holds the item that breaks the block in sight best; `hold best for <block type>` asks for a block type
instead, such as `hold best for oak_log`.

- Endbot works out how long each item in the inventory would take, with its Efficiency level, as a player's client
  predicts the break.
- Items that make the block drop come first. Among those no more than one tick slower than the fastest, it takes the
  cheapest: the least durability when new (a hand, a block or any item without durability counts as none), then the
  least durability left. A diamond pickaxe is not worn on stone that a stone pickaxe breaks as fast.
- Some blocks drop something only to an item with Silk Touch (glass, ice, sculk, coral, amethyst buds, infested stone,
  bee nests, turtle eggs), only to shears (vines, glow lichen, seagrass, nether sprouts, small dripleaf) or only to
  either (bushes, dry grass, hanging roots, pale hanging moss), so those items come first there.
- An empty hotbar slot stands for a bare hand. A tie keeps the selected slot, then prefers the hotbar.
- `spare <uses>` never wears a tool below that many uses left, so it is not broken. A break spends one use, two
  with a sword, and none on a block that breaks at once, except with shears. With every item left out and no empty
  hotbar slot, it is an error.
- `with silk_touch` chooses only items with Silk Touch; the usual ranking still applies among them. `with fortune`
  chooses only items with Fortune, takes the highest Fortune level first, and applies the usual ranking within that
  level. Only one of the two may be given, in any order with `spare`; neither goes with plain `hold <item>`. `spare`
  still keeps a worn enchanted tool out of the choice. When nothing enchanted is left to hold, the error names the
  enchantment.
- Holding works as `hold <item>`: a hotbar slot is selected, a main slot swaps into the selected hotbar slot.
- A block Endbot has no break data for (see [the tool table](COMPATIBILITY.md#tool-table)) keeps the held item.
- Haste, Mining Fatigue, water and standing in the air slow every item alike, so they do not change the choice.

The reply names the choice and its predicted time, for example
`hold best for stone: moved stone_pickaxe from slot 14 to hotbar 1 (about 12 ticks)` or
`hold best for stone with fortune: moved diamond_pickaxe (fortune 3) from slot 14 to hotbar 1 (about 3 ticks)`.
BDS still decides the real break time and drops.

In forms, **Inventory... / Hold item...** takes an item ID and **Swap slots...** offers two 1-36 dropdowns. They echo
the typed command, including any item prefix. Group targets accept swap and hold too.

### Dropping items

Drop items through normal Bedrock inventory actions.

```text
/bot <name> drop
/bot <name> drop stack
/bot <name> drop <1-36|offhand|head|chest|legs|feet>
/bot <name> drop <item> [count]
/bot <name> drop all
```

| Form | Drops |
| --- | --- |
| `drop` | One of the selected item |
| `drop stack` | The selected stack |
| `drop <slot>` | That slot's whole stack (slot labels as for `inventory`) |
| `drop <item>` | Every stack of that exact item (`stone` or `minecraft:stone`) |
| `drop <item> <count>` | Up to that many (1-10455), in increasing slot order, then offhand/head/chest/legs/feet |
| `drop all` | Every non-empty slot, including offhand and every armor slot (helmet too) |

Example replies: `drop slot 12 stone x5 requested`, `drop all requested for 41 slots`. When fewer items are found than
asked for, the reply gives both, for example `drop stone x3 requested (asked for 5)`.

- Numbers 1-36 and the equipment names are slots; `all` and `stack` are keywords; anything else is an item. Use the
  `minecraft:` prefix for an item named like a keyword or slot.
- Upper and lower case are the same: `drop ALL` is `drop all`, and `drop Stone` is `drop stone`.
- Counts apply only to items.
- Replies say requested, not completed; BDS checks each drop. If BDS refuses one, the inventory shown corrects itself,
  which can take about one second.
- In forms, **Inventory... / Drop item...** offers one/stack, a slot, an item with optional count, and drop all. The
  form asks before drop all; typed commands run immediately.
- Group targets use the same grammar.

### Containers

See what is in a chest, take items out and put items in.

```text
/bot <name> container [<container>]
/bot <name> take <item|slot|all> [count] [from <container>]
/bot <name> put <item|slot|all> [count] [into <container>] [fuel|input]
```

`<container>` is one of:

| Form | Container |
| --- | --- |
| left out | The one the Bot looks at |
| `<x> <y> <z>` | The one at that position; `~` is relative to the Bot |
| `<block type> [within <area>] [except <area>]` | The nearest one of that type in reach, for example `chest` or `barrel within 4` |

What to move is one of:

| Form | Items |
| --- | --- |
| `<item> [count]` | That item, from as many slots as needed; without a count, all of it |
| `<slot> [count]` | That slot: for `take` a slot of the container, as `container` numbers them; for `put` 1–36, as for `inventory` |
| `all` | Everything in an ordinary container. `put all` includes the hotbar and tools; armor and the offhand stay |

Example:

```text
/bot Alice container chest
/bot Alice take iron_ingot 32 from chest
/bot Alice put all into barrel within 4
/bot Alice put oak_log 8 into furnace fuel
```

- One command opens the container, moves the items and closes it. The Bot does not walk: the container must be within
  6 blocks and not hidden behind another block.
- It works with chests (large, trapped and copper ones too), ender chests, barrels, shulker boxes, hoppers,
  dispensers, droppers, furnaces, blast furnaces, smokers and brewing stands. The lit forms of the furnace blocks are
  the same containers. Other blocks are not clicked.
- A furnace, blast furnace or smoker lists slot 1 as `input`, slot 2 as `fuel` and slot 3 as `output`. A brewing stand
  lists slot 1 as `ingredient`, slots 2-4 as `bottle 1` to `bottle 3`, and slot 5 as `fuel`; those names appear even
  while the slots are empty.
- Putting into a furnace, blast furnace or smoker routes the item: something that smelts in that block goes to
  `input`, something that only burns goes to `fuel`, and something that does both (such as a log) goes to `input`.
  The trailing keyword `input` forces the input slot and refuses an item that does not smelt there; `fuel` forces the
  fuel slot, as in `put oak_log 8 into furnace fuel`; the two are not used together. With an area the keyword stays
  at the end (`put coal into furnace within 4 fuel`). Something that neither smelts there nor burns is refused.
- Putting into a brewing stand routes blaze powder to `fuel`; potions, splash potions, lingering potions and glass
  bottles to the first empty bottle slots, one each; and anything else to `ingredient`. `fuel` is valid there only for
  blaze powder. A slot that already holds a different item is not overwritten; what fits moves and the reply names why
  the rest stayed.
- `put all` is refused in these blocks because the slots mean different things. `put <slot>` follows the same routing
  as the item in that inventory slot.
- In a furnace, blast furnace or smoker, `take all` takes only `output`; input and fuel stay. In a brewing stand it
  takes only the three bottle slots. `take <item>` still takes that item from whichever slots hold it, and
  `take <slot>` uses the numbers `container` shows.
- The reply says what really moved, after BDS accepted it: `took iron_ingot x20 from chest (asked for 32; there are no
  more)`. Moving only a part is a success that names the reason; moving nothing is an error.
- A visit lasts at most 6 seconds. A visit that ends early, for example because the chest breaks or the Bot dies,
  keeps what already moved and reports it.
- Trying to open a container stops movement, mining and repeated actions, also when it does not open. A block that is
  not one of these containers, or one out of reach, leaves them alone.
- Commands run in order, so one typed during a visit, `stop` included, runs after it.
- A sneaking Bot cannot open containers; use `sneak off` first. A container that a player could not open either, such
  as a chest under a solid block, reports `The container did not open`.
- Numbers are slots and `all` is a keyword; anything else is an item, so `take chest` takes the chest item.
- In forms, **Inventory... / Containers...** has all three.
- For a Group, `container` is a [query](#queries) and the members of `take` and `put` run one after another.
  `/botgroup result #group` shows what each member moved.

### Recipes

See how an item can be made, without crafting or smelting anything.

```text
/bot <name> recipe <item>
```

Examples:

```text
/bot Alice recipe iron_pickaxe
/bot Alice recipe iron_ingot
```

Their replies have one line for each recipe:

```text
Endbot: Alice: iron_pickaxe: 3 iron_ingot + 2 stick (table) -> 1
Endbot: Alice: smelt raw_iron in furnace -> 1 iron_ingot
```

- The item is an exact identifier, `iron_pickaxe` or `minecraft:iron_pickaxe`; upper and lower case are the same.
- In a crafting line the output count follows the arrow. `(table)` means the recipe does not fit the Bot's own 2x2
  grid, so `craft` needs a crafting table for it.
- A furnace, blast furnace or smoker line names its input and output count. A tag ingredient is written as
  `any planks`, `any logs` and so on; scripts also receive item names that satisfy it.
- The recipes are the ones BDS sent when the Bot joined, limited to the crafting recipes `craft` can really use.
  An item with no usable recipe answers `<item>: no recipe`.
- Until BDS has sent its recipes after login, the reply is `blocked`. Otherwise the query only reads them: nothing
  moves, no window opens and the Bot does not stop what it is doing.
- In forms, **Inventory... / Recipe...** asks for the item. For a Group, `recipe` is a [query](#queries).

### Crafting

Craft items from what the Bot carries, in its own 2x2 grid or at a crafting table.

```text
/bot <name> craft <item> [count]
/bot <name> craft <item> [count] at <x> <y> <z>
/bot <name> craft <item> [count] at crafting_table [within <area>] [except <area>]
/bot <name> craft ... with <item>
```

Example:

```text
/bot Alice craft stick 4
/bot Alice craft oak_planks 16
/bot Alice craft iron_pickaxe at crafting_table
/bot Alice craft stick 4 with birch_planks
```

- Without `at`, the Bot uses the 2x2 grid of its own inventory, as a player does with the inventory open. Recipes
  that need 3x3, such as tools, need `at` and a crafting table within 6 blocks and not hidden behind another block.
- `count` is how many items to make, rounded up to whole crafts: `craft stick 6` crafts twice and makes 8. Without a
  count, the Bot crafts once. At most 2304.
- The Bot uses the recipes BDS sends when it joins, so they match the server's version. Only `minecraft:` items can be
  crafted for now: recipes that make or take an add-on's own items are skipped. Where a recipe takes any planks, logs,
  wool and so on, the Bot picks what it carries, keeping to one kind where it can.
- `with` names one ingredient to use. Only recipes that can take it are used, and wherever it fits, nothing else is
  taken: `craft stick 4 with birch_planks` leaves other planks alone and stops when the birch planks run out. Other
  ingredients are chosen as usual, so a campfire made `with spruce_log` takes coal or charcoal.
- The reply says what was made, after BDS accepted it: `crafted stick x4`, or `crafted stick x4 (asked for 8; the
  ingredients ran out)`. Making only a part is a success that names the reason.
- Nothing made is an error: `No crafting recipe makes <item>`, `No crafting recipe makes <item> with <ingredient>`, `<item> needs a crafting table: add at crafting_table`,
  or `Not enough ingredients for <item>: one craft takes ...` with what one craft needs.
- The crafted items go into the inventory. What stays in the grid when the visit ends goes back too, and the Bot stops
  early (`the inventory is full`) rather than fill the room those ingredients need. If something still cannot go
  back, the reply adds `Some ingredients could not go back into the inventory`; BDS then returns or drops them when the
  window closes.
- Like a container, crafting is one visit of at most 6 seconds that stops movement, mining and repeated actions
  first. A sneaking Bot cannot use a crafting table. Furnaces, smithing tables, stonecutters and other stations are
  not used.
- In forms, **Inventory... / Craft...** asks for the item, the count and, optionally, the ingredient to use and the
  crafting table.
- For a Group, the members craft one after another; `/botgroup result #group` shows what each made.

## Blocks and entities

How to point at a block or an entity, then interacting, mining, looking around and riding (help page 3).

### Targets: crosshair, coordinates, block types and `@` entities

Left- and right-click verbs stay separate (`attack`/`destroy`, `use`/`interact`), and their targets share one syntax:

| Form | Target | Examples |
| --- | --- | --- |
| none | what the Bot is looking at | `interact`, `destroy`, `attack` |
| `<x> <y> <z> [face]` | that block; `~` is relative to the Bot; without a face, the side facing the Bot | `interact ~~-1~`, `destroy 1 64 2 up` |
| `<block type>` | the nearest block of that type the Bot can reach within 6 blocks | `interact chest`, `destroy oak_log` |
| `@<type\|id\|nearest>` | the nearest matching non-player entity (`interact` within 6 blocks, `attack` within 4.5) | `interact @cow`, `attack @zombie`, `interact @9` |

`@` follows vanilla's entity-selector sign and is required for every entity, including `entity @cow` and ids
(`interact @9`). Listings show ids that way (`cow @9 (3.4m)`), and script data carries it as `selector`.

How the target is picked differs, and so does what stands in the way:

| Command | Picked by | A wall in between | Players |
| --- | --- | --- | --- |
| `interact`, `destroy` and `target` without a target | A ray from the Bot's eyes, in the plugin: the first block or entity within 6 blocks | Is hit first | Never picked |
| `attack` without a target | The entity nearest the look direction, within about 20 degrees and 4.5 blocks, among those in sight, in the Bot itself on every input tick | Hides the entity when it fills its cell: the Bot swings at the air | Can be picked |
| `attack @...`, `interact @...` | The nearest match in reach and in sight | Stops the click when it fills its cell | Never picked |

BDS itself does not check the line of sight: on BDS 1.26.65.1 it applied an attack and fed a cow through a stone
wall, with or without `@`. Endbot checks it for every `attack` and for `interact @...`, in the plugin:

- A line must run from the Bot's eyes to the entity, half a block or one block above its feet.
- A block that fills its cell stops the line: stone and every other full block, and also glass, leaves and ice.
  Blocks that are nearly full stop it too, such as chests, farmland, soul sand and mud.
- Everything else lets it through: air, water and lava, plants, and partial shapes such as slabs, stairs, fences,
  fence gates, walls, doors, trapdoors, panes and bars. A Bot outside a pen reaches the animals in it.
- An entity in reach that is hidden is refused with `Target is blocked by another block` (code `blocked`). With a
  type or `nearest`, the nearest one in sight is taken.
- `attack` without a target follows the same line. It is still picked in the Bot on every input tick, but only
  among the entities and players that the plugin reports as in sight. When the one in front is hidden, the Bot
  swings at the air and the reply is `requested`, as for any swing at nothing: this form names no entity to refuse.
  A single `attack` asks the plugin what the Bot sees before it swings, so it starts a moment later than before.

Every target takes the same repeat clauses: `continuous` or `interval <ticks>`, then `for <ticks>` and
`count <n>` (1–72000) in any order. `count` alone means `continuous`. `once`, the default, is a single click. After a
target, `stop` ends the repeat of that verb, whatever the target was.

| Verb | Repeats on | Not available |
| --- | --- | --- |
| `interact` | the crosshair, `<x> <y> <z> [face]`, a block type, `@` entities | |
| `attack` | the crosshair, `@` entities | blocks: use `destroy` |
| `destroy` | the crosshair (`destroy continuous`), a block type | `<x> <y> <z>` is one block, so it takes no `for` or `count`; no `interval`, because the loop waits for the next block by itself |

Repeating entity targets:

- `attack @zombie continuous|interval <ticks>|for <ticks>` aims at the nearest match in sight on every trigger and
  does nothing while none is in reach and in sight. It never falls back to the crosshair, so a player there is never
  hit.
- The line of sight of a repeat is checked when it starts and then about five times a second, not before every
  click, so the clicks keep their pace. A wall that goes up is noticed at the next check; one click already on its
  way can still land.
- `interact @cow count 5` (or `interval`/`for`) right-clicks a matching entity it has not clicked yet in this run, then
  the one clicked longest ago, so a herd is fed one by one.
- `count` counts clicks sent to an entity; BDS decides the outcome (a cow already in love eats nothing).
- After each click the next waits until BDS reports the changed held item (wheat eaten, a sword worn), or at most 10
  ticks, because a click with an outdated held item is rejected.
- `once` is a single click. `attack @cow stop`, `interact stop` or `stop` ends a run.
- `status` shows the running target and the clicks left, for example `interact @cow continuous 2 left`.
- A repeat that finds nothing in reach and in sight for about two seconds says so once (`attack @9 is waiting:
  nothing to act on in reach`) and keeps waiting. This also covers an `@<id>` whose entity is gone: stop it with
  `attack stop`.
- When the plugin cannot report the Bot's sight for 10 seconds (BDS stopped, or the link to it is down), the repeat
  ends with `controller timed out`, as a repeating block interaction does.
- `attack continuous` and `attack interval <ticks>` without a target are checked the same way: when they start and
  about five times a second, at their own pace, and they end with `controller timed out` after 10 seconds without
  the plugin. They never say that they wait: they swing whether or not anything is there.

Repeating block and crosshair interactions:

- `interact continuous` holds right-click on whatever the Bot looks at: each click targets what is in the crosshair
  at that moment, a block or an entity. `interact count 16` with blocks in hand places sixteen.
- `interact 1 64 2 interval 20` clicks that block once a second. `~` is fixed when the command is given, so the Bot
  keeps clicking the same block after it moves.
- `interact chest continuous within 5` clicks the nearest reachable block of that type each time. An area's `~` is
  also fixed when the command is given.
- `count` counts the clicks that were sent; BDS decides what each click does.
- A click that has no target, or is out of reach, is skipped and tried again. After about two seconds without one the
  Bot says once that it is waiting.

Two things follow from the plugin having to find the block for every click:

| What | Reason |
| --- | --- |
| A block or the crosshair is clicked at most once every 4 ticks; `continuous` and a shorter `interval` run at that pace | Each click is resolved in the world by the plugin, which polls every 4 ticks. An entity is aimed by the Bot itself, every tick |
| The repeat ends when the plugin is disabled, or when Endbot's server side does not respond for 200 input ticks | Nothing would find the next click |

Once endbotd has started renewing the runtime's controller lease, every continuing input ends with
`controller timed out` 10 seconds after endbotd stops renewing it. When endbotd restarts sooner than that, a `move`,
`jump`, `use`, `sprint` or `sneak` goes on; end it with `stop`.

Like mining, every input a player started ends when that player's control permission is revoked, or when the Bot
becomes private to someone else: `goto`, `move`, `jump`, `attack`, `use`, `interact`, and `sprint` and `sneak`,
which are turned off. This is noticed within about a second, and the player is told once per input
(`move stopped: control permission revoked`). An input that someone else replaced since, or stopped, is theirs and
goes on. The console's inputs never end this way. Endbot remembers who started an input until endbotd restarts;
after a restart, end a revoked player's leftover inputs with `stop`.

Block types:

- `destroy oak_log count 10` (or `continuous`/`for`) is a continuous mining loop: it turns to the nearest visible
  block of that type for each block and waits while none is in reach. Blocks that touch water or lava come last,
  because their drops are easily lost. It never walks.
- Unknown block types are reported as such, and `destroy @…` points to `attack`.

In Luau: `bot:interact("@cow")`, `bot:interact("chest")`, `bot:destroy("oak_log")`, `bot:attack("@zombie")`,
`bot:interact({ mode = "continuous", count = 16 })`, `bot:interact("chest", { interval = 20 })`.

### Areas: `within` and `except`

One area value narrows the blocks an operation may pick. `within <area>` keeps only the blocks inside it,
`except <area>` leaves out the blocks inside it, and both take the same forms; the number of values selects the form:

| Area | Shape | Example |
| --- | --- | --- |
| `<x> <y> <z>` | one block | `except ~ ~-1 ~` (the block under the Bot) |
| `<x1> <y1> <z1> <x2> <y2> <z2>` | a box, both corners included, as for `/fill` | `within ~-3 ~ ~-3 ~3 ~10 ~3` |
| `<r>` | a sphere of radius `r` around the Bot | `within 6` |
| `<r> of <x> <y> <z>` | a sphere of radius `r` around a point | `within 4 of 10 70 -3` |

Areas apply to `blocks <type>`, `destroy <block type>`, `destroy continuous` (also through `for`/`count`) and
`interact <block type>`. Coordinates, the single crosshair block and `@` entities take no area.

Rules:

- An area only narrows candidates. It never widens reach or sight: `destroy` and `interact` keep their 6-block reach
  and line of sight, and `blocks` never looks past 16 blocks from the Bot.
- `~` (and the centre of `<r>`) is measured from the Bot when the command is accepted, so a continuous loop keeps its
  area while the Bot moves.
- `within` holds at most a radius-16 sphere (17157 blocks); a larger box is refused. `except` has no cap.
- Without an area: `blocks` scans a sphere of 8 around the Bot, typed `destroy` and `interact` pick from everything in
  reach, and a sight loop mines what the crosshair finds.
- The Bot's footing is not special: `except ~ ~-1 ~` protects it.
- Chat takes `within` and `except` once each, in any position after the operation. Luau scripts may chain several
  exclusions with `area:minus()` (see [areas in scripts](SCRIPTING.md#areas)).
- A continuous loop applies its area on every retarget. A sight loop whose crosshair rests outside the area waits as
  if nothing were in sight.
- Other numbers of values are syntax errors. Later shapes will take a leading shape word (`within cylinder ...`).
- `blocks ... radius` and `blocks ... at` were replaced by `within <r>` and `within <r> of <x> <y> <z>`; the old
  spellings fail with a message naming the new syntax.

`/bot help area` shows the table in game.

### Interacting with blocks

`interact` is a normal right-click on a block face.

```text
/bot <name> interact
/bot <name> interact <x> <y> <z> [face]
/bot <name> interact <block type> [within <area>] [except <area>]
/bot <name> interact [<target>] [continuous|interval <ticks>] [for <ticks>] [count <n>]
/bot <name> interact stop
```

BDS decides reach, legality, collision, placement and item use. A placeable held item can therefore place a block in
Survival, without Endbot editing the world. Targets and repeating are explained in
[targets](#targets-crosshair-coordinates-block-types-and--entities).

`use` and `interact` differ: `use` uses the held item in the air, `interact` right-clicks a block or an entity.

### Mining blocks

Break blocks with ordinary Survival mining: hold left-click on a block, or keep mining whatever comes into sight.

```text
/bot <name> destroy [once]
/bot <name> destroy <x> <y> <z> [face]
/bot <name> destroy continuous [for <ticks>] [count <blocks>] [within <area>] [except <area>]
/bot <name> destroy for <ticks>
/bot <name> destroy count <blocks>
/bot <name> destroy <block type> [once|continuous|stop] [for <ticks>] [count <blocks>] [within <area>] [except <area>]
/bot <name> destroy stop
/bot <name> destroy ... tool best [spare <uses>] [with silk_touch|fortune]
/bot <name> destroy ... tool <item> [spare <uses>]
```

| Form | What it mines |
| --- | --- |
| `destroy`, `destroy once` | One block in the Bot's line of sight, within 6 blocks |
| `destroy <x> <y> <z> [face]` | That one block, if reachable and unobstructed; the Bot turns toward it |
| `destroy continuous` | Block after block along the Bot's sight, waiting when nothing is in reach |
| `destroy for <ticks>` | Continuous mining for that many ticks (same as `continuous for`) |
| `destroy count <blocks>` | Continuous mining until that many blocks are gone (same as `continuous count`) |
| `destroy <block type>` | The nearest block of that type the Bot can reach within 6 blocks ([targets](#targets-crosshair-coordinates-block-types-and--entities)) |
| `destroy <block type> continuous` (or `for`/`count`) | Continuous mining, turning to the nearest visible block of that type for each block |
| `destroy stop`, `destroy <block type> stop` | Stops mining, including a waiting continuous loop |

Example:

```text
/bot Alice hotbar 1
/bot Alice destroy continuous for 200 count 64
/bot Alice destroy ~ ~-1 ~ up
/bot Alice destroy acacia_log within 6 except ~ ~-1 ~ count 20
/bot Alice status
```

`destroy` takes the mode words `once` (the default), `continuous` and `stop`, like `jump`, `attack` and `use`. There
is no `interval` mode, because `continuous` already waits for the next block.

#### Before you start

- Select the tool with `hotbar` first, or add `tool best` or `tool <item>` ([below](#choosing-the-tool)); mining does not walk.
- Starting clears movement, attack and item-use inputs.
- Relative coordinates are measured from the Bot, also for commands from the server console.
- A face uses the same names as `interact`.

#### Choosing the tool

`tool best` holds the best item for the block before it is broken, as [`hold best`](#holding-the-best-tool) does.
`tool <item>` holds that item instead, such as `destroy stone tool iron_pickaxe`. Both go with every form that breaks
something: `destroy tool best`, `destroy <x> <y> <z> tool best`, `destroy oak_log tool stone_axe`,
`destroy continuous count 64 tool best spare 10`, `destroy continuous count 64 tool best with fortune spare 10`.

- A continuous loop picks again for every new block, so a loop that meets stone, then dirt, then a log changes tools
  as it goes. A block that is still breaking keeps its tool.
- `spare <uses>` keeps worn tools, as for `hold best`. When nothing is left to hold, a
  single block is refused and a loop ends with a message.
- `with silk_touch` or `with fortune` narrows `tool best` as it does `hold best`, in any order with `spare`; only one
  of the two may be given. It does not go with `tool <item>`. When no item with the enchantment is left to hold, a
  single block is refused and a loop ends with a message, exactly as when `spare` leaves nothing.
- With `tool <item>`, several stacks of the item are chosen among as `hold best` would. Without any, or with only worn
  ones that `spare` keeps, a single block is refused and a loop ends; no other tool takes its place.
- With `tool best`, a block Endbot has no break data for keeps the held item.
- Changing the item restarts the block, as any change of the held item does, so the switch happens before the first
  hit.

#### What counts as in the way

- Grass, flowers, torches and other blocks without a collision box do not block a named block. The crosshair still
  stops at them, as a player's does.
- A refusal names the block in the way (see [targeting blocks](SCRIPTING.md#targeting-blocks)).
- Targeting works on whole block cells: a slab or fence stops an aimed line like a full block, while `blocks` treats
  it as see-through.

#### Continuous mining

`destroy continuous` holds left-click along the Bot's current sight. After each block it picks the next reachable
block along the same line. It stays in place and does not dig out an area.

When nothing is within 6 blocks, or an unbreakable block such as bedrock is in front, it waits. Placing a reachable
block in sight resumes mining by itself.

#### Ending after a time or a number of blocks

| Clause | Ends mining | Message when it ends |
| --- | --- | --- |
| `for <ticks>` | After that many input ticks from the command; a block still breaking is abandoned | `Endbot: Alice: destroy continuous stopped: duration elapsed` |
| `count <blocks>` | Once that many blocks are broken; a block already breaking is finished | `... stopped: block count reached` |

- Both values are 1–72000.
- `for` and `count` combine in either order; mining ends at whichever comes first.
- `count` counts blocks BDS reports broken, so waiting between blocks costs nothing and server load or TPS does not
  matter. `for` is wall-clock input ticks.
- These messages are info level and go to the player who started mining.
- Single-block `destroy` and coordinates take no `for` or `count`.

#### Status

The first reply names the target, for example
`Endbot: Alice: destroying minecraft:stone at 1 64 2; see status for the result`. No completion message is sent;
`status` shows the mining state:

```text
destroying minecraft:stone at 1 64 2                                (breaking now)
destroying minecraft:stone at 1 64 2 (continuous, 12/64 blocks)    (destroy count)
destroy continuous waiting for a block in sight (last: ..., 3 blocks)  (destroy continuous, nothing in reach)
last destroy: block broken or changed (minecraft:stone at 1 64 2)  (finished)
last destroy: block count reached (64/64 blocks, minecraft:stone at 1 64 2)  (count reached)
last destroy: failed: target out of reach (...)                    (failed)
last destroy: canceled by teleport (...)                           (canceled)
```

- While a `for` run is going, `status` shows the ticks left.
- A finished run keeps its total, for example
  `last destroy: duration elapsed (137 blocks, minecraft:stone at 1 64 2)`.
- A finished job stays visible as `last destroy` until the next one starts.

#### What BDS decides

BDS does the breaking: hardness and tool speed, drops, durability, and plugins that cancel the break. Endbot never
sets a block to air, runs `/setblock` or grants operator permissions.

Single-block mining ends when BDS reports the block changed, so a replacement or another player's change also ends
it. Continuous mining picks again. Endbot waits for the server instead of predicting instant breaking or loot.

A rejected or protected target may stay active until stopped, or until the 12000-input-tick timeout (about ten
minutes at 20 TPS).

#### Other commands while mining

- `move`, `look`, `attack`, `use`, `drop` and `interact` do not cancel mining. A continuous loop follows the new sight
  direction for its next block.
- Starting to mine ends what was running of movement, `attack`, `use` and a repeating `interact`, because mining takes
  the hand and the look. A repeating `jump` continues. Give those commands again after `destroy` to run them together.
- Changing the hotbar slot or the held item (a pickup or a broken tool) restarts the current block with the new item.
- Attacking or using an item while mining sends both inputs; BDS decides the outcome.

These end the current block: a teleport, a dimension change, the target moving out of reach, or the 10-minute
timeout. Single-block mining ends there; continuous mining picks its next target.

#### When mining ends

Mining ends only on:

- `destroy stop` (mining only) or `stop` (mining and all movement and actions);
- an elapsed `for` duration or a reached `count`;
- death or disconnect;
- revocation of the starting player's permission;
- the plugin being disabled;
- Endbot's server side not responding for 200 input ticks (about ten seconds).

Continuous mining keeps running after its player logs off. Mining is not saved or resumed on reconnect.

The command reply confirms start and stop. When mining ends for any other reason (a failed single block, death,
disconnect, revocation, a lost runtime), the player who started it gets one chat message, for example
`Endbot: Alice: destroy continuous stopped: canceled by death`. Broken blocks are not announced.

For operators: start and stop are logged on the server console at info level, other endings at warning level (also
when the player is offline). The log stays English.

`attack` attacks entities; use `destroy` for blocks. The name follows the game's "Attack/Destroy" control.

### Looking around

Ask what is near the Bot. These read BDS and never change anything.

```text
/bot <name> target
/bot <name> block <x> <y> <z>
/bot <name> blocks <type> [limit <1-64>] [within <area>] [except <area>]
/bot <name> entity [@<type|id|nearest>]
/bot <name> entities [@<type>] [limit <1-64>]
```

| Command | Shows |
| --- | --- |
| `target` | What the crosshair hits within 6 blocks: the nearer of a block (position, face, type) and a non-player entity |
| `block <x> <y> <z>` | One block's type and states, and whether the Bot can target it now (in reach, out of reach, or what is in the way) |
| `blocks <type>` | The nearest visible blocks of that type, as `x y z (distance)`, nearest first; those the Bot can target now are marked `in reach` |
| `entity [@...]` | One entity within 16 blocks in detail (id, distance, position, health, name tag); without an argument, the nearest |
| `entities` | Non-player entities within 16 blocks, nearest first, as `<type> @<id> (<distance>m)`: 10 unless `limit` says otherwise, and with `@<type>` only that type |

Example:

```text
/bot Alice blocks oak_log within 5 of ~ ~8 ~
```

Notes on `entities`:

- `@<type>` lists one type, such as `entities @zombie`. The `@` is required, as everywhere an entity is named.
- Dropped items are listed only when asked for, with `entities @item`; they are never a target.
- `limit` is how many to list, from 1 to 64. A chat reply names the first 10 and counts the rest as `(+N)`; a
  script gets every entry.
- One entity is [`entity @<type|id|nearest>`](#entities-and-vehicles); `entities` takes no id and no `nearest`.
- In the menu, **List nearby entities** is the plain `entities` in one tap, and **List entities by type...** asks
  the type and the limit. On the web, the `entities` button lists at once and leaves both inputs open under it.

Notes on `blocks`:

- It searches a sphere of 8 around the Bot or the given [area](#areas-within-and-except), never past 16 blocks from
  the Bot.
- It lists up to `limit` entries (default 10, at most 64).
- It counts only blocks a player could see: a face touching air, liquid, plants, leaves, glass, ice or a partial
  shape such as a slab or fence. Buried ores stay hidden.
- Search a tall structure with an area around the height that matters, as in the example.

Other notes:

- `~` is relative to the Bot; `block` refuses coordinates beyond 30000000.
- `target`, `block` and `blocks` also return data to scripts.
- A Group target prints every member's result, like `status`, with no history or audit entry.
- The Gameplay form's **Look around...** offers these with the nearby-entity list.

### Entities and vehicles

Right-click an entity, ride, and get off.

```text
/bot <name> interact @<type|id|nearest>
/bot <name> dismount
```

`interact @<type|nearest|id>` picks the nearest matching non-player entity within 6 blocks that no block hides (see
[targets](#targets-crosshair-coordinates-block-types-and--entities)), turns the Bot toward it and right-clicks it with the held item on the next
input tick.

- `cow` and `minecraft:cow` are the same.
- `nearest` takes any type except dropped items, orbs, projectiles and effects.
- An id comes from `entities`.

It works like a player's right-click; BDS decides every outcome and the reply only confirms the request:

- feeding and breeding use up the held item;
- shears shear and a name tag names;
- an empty hand on a minecart, boat or rideable animal mounts it.

While riding:

- the Bot follows the vehicle; `status` and the Bot screen show `riding <type>`;
- `interact` on another vehicle switches to it, as a player can; `nearest` skips the vehicle being ridden;
- steering horses or boats is not available.

`dismount` leaves the vehicle. The Bot picks a free spot next to it (a solid floor with two passable blocks above), at
the vehicle's level, then one above, then one below:

- minecarts try, relative to travel: right, left, rear right, rear left, front right, front left, rear, front
  ([Minecraft Wiki](https://minecraft.wiki/w/Minecart#Dismounting));
- boats prefer the Bot's look direction ([Boat#Exiting](https://minecraft.wiki/w/Boat#Exiting));
- other rideables use the same ring.

With no free spot, the Bot stays where the vehicle was. A second `dismount` while one is pending is refused. If BDS
does not confirm the exit within 40 ticks, the Bot stops counting as riding.

A Bot whose floor is removed falls, also next to a boat. Standing on slabs, carpets, water, a boat or a shulker is
left alone.

## Other features

Natural-language commands, Groups, scripts and the web, each with its own page.

### Asking in plain language

`/botask <sentence>` turns one plain-language sentence into checked `chain` steps on one online Bot you may
control. It works only where the operator has enabled it and scripting.

```text
/botask Alice come here
/botask Alice 来て
```

A confident answer shows the exact `/botscript run chain` command and runs it as if typed. A less confident answer
opens a confirmation form with the likely commands and **Cancel**. Where the operator chose the `llm` mode, a
sentence can also become a plan of several steps, such as "make an iron pickaxe"; a plan of two or more steps opens
a **Run this plan?** form first. The scope, privacy and operator setup are in [ASK.md](ASK.md).

### Shared Group menus and results

Operate a Group from the same menus as a single Bot. Group syntax and selectors are in [GROUPS.md](GROUPS.md).

```text
/botgroup                     group browsing and creation (same as /botgroup menu)
/botgroup menu #miners        members and membership management, with Group operations...
/bot #miners menu             the shared Bot operation screen for the group
/botgroup result #miners [history]
/botgroup visibility #group shared|private
/botgroup owner #group <GamerTag>
```

#### Menus

- `/bot #miners menu` opens the Bot operation screen for the whole group, including teleport, lifecycle and chunk
  radius.
- Back from an operation screen returns to group management when you came from there, or to the target list when you
  opened it directly.
- **Group management...** links to the group's management screen; when you came from management, the existing **Back
  to group management** button is used instead.
- Members open their normal Bot screen.
- Deleting a group asks for confirmation and keeps the Bots.
- Forms submit the same `/bot` or `/botgroup` commands with the same permission checks. An outdated form is
  rejected.

#### Results

A whole-group command that changes something replies with at most two lines: counts and grouped failure types. This
confirms acceptance, not finished world actions. An unavailable response after inputs were sent is reported as
unknown acceptance.

`/botgroup result #miners [history]` prints every member's result for one operation:

- no number or `1`: the latest operation;
- `2`: the one before, and so on.

The menu shows the same results with `/botgroup menu #miners result [history]`, with older/newer buttons.

- Up to 20 operations are kept per player and group, and 128 overall; the oldest go first.
- Results are private to you and that group, and are lost on restart.

#### Queries

`/bot #miners status`, `inventory`, `recipe`, `hotbar`, `container` and `radius` print every member's result, labeled
with `#group[index]` and the Bot name.

- A failure fills that member's line; the other members are still queried.
- Indexed queries work the same way.
- Queries do not change `result` history, so checking state after an action keeps that action as the latest result.
- `hotbar <slot>` and `radius <value|default>` change things, so they reply with a summary and are kept in history.

#### Ownership

- The owner or the console sets a Group's visibility to `shared` or `private`.
- An unowned Group stays shared and is refused with a pointer to `owner`.
- Only the console reassigns a Group's owner; the GamerTag must be an online player or a controller.
- A private Group is left out of other players' lists and is "not found" for them.
- Only the owner or the console deletes a Group. They remove any member; another controller removes only a Bot of
  their own, and never the last member. A Group with no owner has no such limit.

The full Group behavior: [GROUPS.md](GROUPS.md).

### Scripts and triggers

Run Luau scripts and start them on events. Scripts work where the operator has turned them on
([setup](SCRIPTING_SETUP.md)).

```text
/botscript list
/botscript show <name> [page]
/botscript run <name> [positional arguments...]
/botscript runs
/botscript stop <run-id|name>
/botscript delete <name>
/botscript help
/botscript menu
/botscript trigger add <script> <kind> [field=value ...] [name=<name>] [visibility=shared|private] [-- <arg> ...]
/botscript trigger list
/botscript trigger show <name>
/botscript trigger enable <name>
/botscript trigger disable <name>
/botscript trigger remove <name>
/botscript trigger set <name> <policy>=<value> ...
/botscript trigger visibility <name> shared|private
```

Start with the [tutorial](SCRIPTING_TUTORIAL.md); [SCRIPTING.md](SCRIPTING.md) is the reference.

Example:

```text
/botscript run row #miners "~ ~ ~" 2
```

#### Running scripts

- A run uses your authority, checked again for every operation. It survives logout until it is stopped or your grant
  is revoked.
- Runs never resume after restart.
- Positional arguments follow the script's declaration order, then `name=value`. Quote a position, as in the example.
- Typed commands cannot write source. **Scripts...** in `/bot menu` (after **+ New Bot here**) does: shared source,
  line-by-line and book editing, templates, parameter forms, the source on each script's screen, stopping your runs
  and confirmed deletion.
- Turning scripting off keeps the source.

#### Triggers

A trigger binds an event kind and filter to a script and starts it for each occurrence.

- The script declares `param.event("event")`.
- `trigger add` and `trigger enable` approve the script's declaration and parameters, so only someone who may run the
  script can arm it.
- `area=` takes area values in one quoted token as `within` does (`"100 64 200"`, `"0 64 0 3 65 3"`,
  `"5 of 0 64 0"`), optionally with `except <values>`.
- `--` separates the script arguments.
- `trigger set` takes `concurrency`, `cooldown` (ticks), `startsPerMinute` and `queue`.
- Only the policy and the visibility of a trigger can be changed. To change its kind, filter, script, arguments or
  name, remove it and add it again. A renamed script leaves its triggers paused as `script unavailable`.
- The console addresses another owner's trigger as `<owner>/<name>` (display name or owner key).

Limits set by the operator:

- `[limits] max-triggers-per-controller`: default 8 armed triggers; `0` disables triggers. You may store four times
  as many (32), armed or not; `trigger add` over that is refused until you remove one.
- `max-watched-blocks-per-controller`: default 1024.

Pausing, disabling and the policy defaults: [SCRIPTING.md](SCRIPTING.md#triggers).

### Linking the web

Link your own account to the Endbot web from the game.

```text
/botweb link     a code for the Endbot web: 6 symbols, 5 minutes, one use
/botweb status   whether this player has a web account, with its passkey and session counts (the default)
/botweb unlink   delete this player's web account, passkeys and sessions
/botweb help     this list
```

- Only a player with a grant and Xbox authentication can link, and only for themselves.
- The web must be enabled on the server.
- A new code replaces an earlier one.
- Unlinking leaves the controller grant as it is.
- On the web, "To my position" in Teleport is `tp me`; it works while you are online in the game. So does `me` typed
  as the target of `look at`.

How the web works: [WEB.md](WEB.md).

## Appendix

Every syntax on one screen, and the limits of command autocomplete.

<a id="inputs-and-actions"></a>
### Syntax summary

```text
/bot Alice move forward|backward|left|right|stop
/bot Alice goto <player>
/bot Alice goto <x> <y> <z>
/bot Alice look <yaw> <pitch>
/bot Alice look at <x> <y> <z>
/bot Alice look at <player>
/bot Alice look at @<type|id|nearest>
/bot Alice move forward|backward|left|right for <ticks>
/bot Alice jump|attack|use [once|continuous|interval <ticks>|stop]
/bot Alice jump|attack|use [continuous|interval <ticks>] for <ticks>
/bot Alice jump|attack [continuous|interval <ticks>] [for <ticks>] count <n>
/bot Alice use interval <ticks> [for <ticks>] count <n>
/bot Alice use for <ticks>
/bot Alice use hold <ticks> [interval <ticks>] [for <ticks>] [count <n>]
/bot Alice sprint on|off
/bot Alice sneak on|off
/bot Alice inventory
/bot Alice recipe <item>
/bot Alice hotbar
/bot Alice hotbar <1-9>
/bot Alice swap <a> <b>
/bot Alice hold <item>
/bot Alice hold best [for <block type>] [spare <uses>] [with silk_touch|fortune]
/bot Alice interact [<x> <y> <z> [face] | <block type> [within <area>] [except <area>] | @<type|id|nearest>]
/bot Alice interact [<target>] [once|continuous|interval <ticks>|stop] [for <ticks>] [count <n>]
/bot Alice attack @<type|id|nearest> [once|continuous|interval <ticks>|stop] [for <ticks>] [count <n>]
/bot Alice interact stop
/bot Alice destroy <block type> [once|continuous|stop] [for <ticks>] [count <blocks>] [within <area>] [except <area>]
/bot Alice destroy continuous [for <ticks>] [count <blocks>] [within <area>] [except <area>]
/bot Alice destroy ... tool best [spare <uses>] [with silk_touch|fortune]
/bot Alice destroy ... tool <item> [spare <uses>]
/bot Alice entities [@<type>] [limit <1-64>]
/bot Alice entity [@<type|id|nearest>]
/bot Alice target
/bot Alice block <x> <y> <z>
/bot Alice blocks <type> [limit <1-64>] [within <area>] [except <area>]
/bot Alice dismount
/bot Alice drop
/bot Alice drop stack
/bot Alice drop <1-36|offhand|head|chest|legs|feet>
/bot Alice drop <item> [count]
/bot Alice drop all
/bot Alice container [<x> <y> <z> | <block type> [within <area>] [except <area>]]
/bot Alice take <item|slot> [count] [from <x> <y> <z> | from <block type> [within <area>]]
/bot Alice take all [from <x> <y> <z> | from <block type> [within <area>]]
/bot Alice put <item|1-36> [count] [into <x> <y> <z> | into <block type> [within <area>]] [fuel|input]
/bot Alice put all [into <x> <y> <z> | into <block type> [within <area>]]
/bot Alice craft <item> [count] [with <item>] [at <x> <y> <z> | at crafting_table [within <area>]]
/bot Alice stop
```

Coordinates anywhere in `/bot` accept vanilla's compact relative form: `~~-1~` is `~ ~-1 ~`.

### Autocomplete

Every documented form works when typed, but in-game autocomplete only partly helps. Bot names are not suggested; use
`/bot list` to find them. Free-form tails such as the tool-choice `spare` and `with` clauses are not suggested either.
Why: [command declaration](BOT_CONTROL.md#command-declaration).
