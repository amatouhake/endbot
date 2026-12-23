# Natural-language Bot commands

`/botask` turns one plain-language sentence into checked `/botscript run chain` steps on one online Bot. It is
optional, off by default, and uses Google's Gemini API when the operator enables it. It has two modes, chosen by the
operator with `[ask] mode`:

- **`decision`** (the default): the Gemini Decisions API picks **one** chain skill and its arguments.
- **`llm`**: a Gemini language model (Gemini 3.5 Flash Lite by default) writes a short **plan** of up to 16 steps,
  and Endbot expands and checks it before anything runs. It handles compound and goal requests such as "mine 8 sand
  and bring it to me" or "make an iron pickaxe". When the language model is busy or unavailable, the request falls
  back to the `decision` pipeline.

This page is for players who use it and operators who decide whether their server should. The command reference entry
is in [COMMANDS.md](COMMANDS.md#asking-in-plain-language); operator settings are summarized in
[OPERATIONS.md](OPERATIONS.md#settings).

## What players can ask

```text
/botask <sentence>
```

Examples:

```text
/botask Alice come here
/botask Alice teleport to me
/botask Alice hit the nearest zombie 3 times every 2 seconds
/botask Alice mine 10 oak logs
/botask Alice give me 2 apples
/botask Alice look at me
/botask Alice jump 3 times
/botask Alice walk forward for 5 seconds
/botask Alice hold an apple
/botask Alice drop 2 apples
/botask Alice eat
/botask Alice wait until night
```

Japanese sentences work too:

```text
/botask Alice 来て
/botask Alice テレポートして
/botask Alice ゾンビを3回殴って
/botask Alice オークの原木を10個掘って
/botask Alice りんごを2個渡して
```

Romaji counters and intervals such as `5ko`, `3kai` and `2byou` are read as numbers:

```text
/botask Alice tsuchi wo 5ko hotte
/botask Alice ushi wo 3kai nagutte
/botask Alice 2byou oki ni 3kai nagutte
```

Spelled-out numbers are read too: Japanese kanji numerals, English number words, and romaji numbers attached to
a counter such as `ko`, `kai` or `byou`:

```text
/botask Alice 土を五個掘って
/botask Alice hit the cow twice
```

### In `llm` mode

The same sentences work, and so do requests that need several steps or that name a goal instead of the steps:

```text
/botask Alice, mine 8 sand and bring it to me
/botask Alice 30秒右に歩いてからこっち来て
/botask Alice, make an iron pickaxe
/botask Alice ガラスを4個作って持ってきて
/botask Alice, mine dirt until it is night, then put it all into the chest
```

A plan uses the built-in `chain` steps, including `craft`, `smelt`, `collect`, `put`/`take` with a chest or
barrel, `walk` for up to 600 seconds or forever, and `mine … until night|morning|full`
([SCRIPTING.md](SCRIPTING.md)). For anything that has to be crafted or smelted the model writes one `make <item>`
step, and Endbot works out the rest from the server's own recipes and the Bot's inventory and surroundings:
gathering wood or ore (never by breaking a placed furnace, chest or other crafted block), crafting the table, sticks and other parts, fuel, smelting, waiting and collecting.
When a crafting table or furnace is needed and none is in sight, the plan makes one and puts it down first
(`place`). A plan of several steps is always shown for confirmation, so you see that step before anything is placed.
Requests to give, drop or store everything stay as one step. The planner treats the main inventory as empty
afterward, while `chain` decides at run time which item types are in the Bot's 36 main slots; armor and the offhand
never move.

Before anything runs, Endbot simulates the whole plan against the Bot's inventory and surroundings. A plan that
cannot work (an item the Bot does not have, no visible furnace, a block that cannot be mined with its tools, more
than 16 steps) is sent back to the model once with the reason; if the corrected plan still cannot work, the request
is refused with that reason. Apart from the run-time-resolved `everything` moves, a plan that the check is unsure
about is refused rather than run.

`llm` mode can put down only a crafting table, furnace, chest or barrel, where the Bot finds room. It cannot place
other blocks, build, go to coordinates or named places, react to later events ("when you are
hungry"), affect the server or other players, or create items from nothing. The model refuses such requests or
asks one question back, as a chat line in the player's language.

### Skills in `decision` mode

In `decision` mode the answer is always one of these built-in chain skills:

| Skill | What the Bot does |
| --- | --- |
| `stop` | Stop movement and actions |
| `come` | Walk to the asking player, teleporting only when it cannot walk there |
| `tp` | Teleport to the asking player at once |
| `hit` | Hit an entity, optionally a count and an interval |
| `mine` | Mine one kind of block, optionally a count |
| `give` | Give one kind of item from the Bot's inventory to the asking player, optionally a count |
| `look` | Turn to face the asking player |
| `jump` | Jump, optionally a count from 1 to 64 |
| `walk` | Walk forward, back, left or right, optionally for 1 to 10 seconds |
| `hold` | Hold one kind of item from the Bot's inventory |
| `drop` | Drop one kind of item from the Bot's inventory here, optionally a count |
| `eat` | Eat, with no arguments |
| `wait` | Wait 1 to 600 seconds, or until morning, noon, evening or night |

### Which Bot

Only Bots you may control and that are online are choices. Another player's private Bot is not offered or added
to the Bot choices sent to the language service.

Naming a Bot that is not online, or that you may not control, refuses the request; the refusal names up to three
online Bots you may control. If the sentence names no Bot and exactly one online Bot is yours to control, an
otherwise valid request goes to that Bot. With several Bots, an otherwise clear request can open the confirmation
form with one button per Bot, up to three. An unnamed `hit`, `give`, `hold` or `drop` request needs a Bot name
because its entity or item choices come from one Bot's surroundings or inventory. With more than three Bots, an
unnamed request refuses instead of offering only some of them.

In `llm` mode, with several Bots you may control, name the Bot at the start of the sentence: `Alice, come here`,
`Alice: come here`, `Aliceに砂を掘らせて`, `Alice 来て`. A name elsewhere in the sentence does not choose a Bot,
so an item word that happens to be a Bot's name cannot send the plan to that Bot; such a request asks which Bot.

In `decision` mode, `/botask` does not read intentions beyond that shape. It does not run several steps, answer
questions, chat, use coordinates, choose players as targets, or write a custom script. If the sentence is outside
these skills, use `/botscript run chain` or plain `/bot` commands yourself.

## What happens

### In `decision` mode

1. Endbot checks the sentence locally for the Bot name, numbers and obvious type words.
2. The language service chooses the skill, the Bot when the sentence does not name one, what ambiguous numbers mean,
   and the entity/block/item type when that is not already clear.
3. Endbot validates the answer against the same fixed type rules the `chain` script accepts. A model answer cannot
   create a new skill, target several Bots, or inject another chain step.
4. With a confident answer, chat echoes the command (for example
   `Endbot: Running /botscript run chain Alice "mine oak_log 10"`) and Endbot runs it exactly as if you had typed it.
5. Below the confidence threshold, a form titled **Which did you mean?** opens instead. It has one button for each
   likely command and a **Cancel** button. Pressing a button is the same as typing that command; endbotd keeps no
   hidden state for the form.

The confirmation threshold is `[ask] confirm-below` (default `0.8`). The confidence comes from the model's own
reported confidence and choice probabilities. It is **not yet calibrated**: `0.8` is a conservative starting point,
not a measured "80% correct" probability.

### In `llm` mode

1. Endbot chooses the Bot locally ([Which Bot](#which-bot)) and reads its inventory and surroundings.
2. The language model answers with a plan, a refusal, or one question. A refusal or question is shown as a chat line.
3. Endbot expands `make` steps and checks the plan as described [above](#in-llm-mode), with one correction round.
4. A plan of **one** step echoes the command and runs it, as in `decision` mode.
5. A plan of **two or more** steps opens a form titled **Run this plan?** with the sentence, the model's short
   note and the numbered steps, and **Run** and **Cancel** buttons. **Run** is the same as typing the whole
   `/botscript run chain` command; endbotd keeps no hidden state for the form.
6. If the plan turns out to be already done (for example the Bot already has the item), the model's note is shown
   and nothing runs.

If the language model call fails because of a rate limit, quota, outage or unreadable answer, the same sentence
goes through the `decision` pipeline instead. A missing or rejected API key does not fall back, because both modes
use the same key. `confirm-below` applies to that fallback only.

The plan is checked when it is made, not while it runs. The world can change in between, and a full inventory can
stop a plan (mining, `take`, or collecting from a furnace); the `chain` script then stops at that step and says
which one failed.

### Both modes

Refusals and service failures are chat lines in your game language. When a request is accepted for
interpretation, the line quotes the sentence so you can tell which attempt failed; formatting codes and control
characters are removed, and a long sentence is shortened to 60 characters. If a script named `chain` was saved
before Endbot shipped its built-in `chain`, that stored script keeps the name and `/botask` refuses every request
until the operator renames it; players see only that `/botask` is unavailable, and the endbotd log line says
`code=chain_shadowed`. Rate limits apply: one request at a time and, by default, six requests per player per
minute.

## Enabling it (operator)

Do not enable `/botask` on a server that players under 18 use or are likely to use. Google's Gemini API terms do
not allow a service directed towards, or likely to be accessed by, people under 18
([Data use and the operator's responsibility](#data-use-and-the-operators-responsibility)).

`/botask` needs all three of these:

1. `[scripting] enabled = true`, because the validated result runs through the built-in `chain` script.
2. `[ask] enabled = true` in `endbot.toml`.
3. A Gemini API key saved in the instance:

   ```text
   endbot ask set-key
   ```

   Create the key in [Google AI Studio](https://aistudio.google.com/). The command prompts without echoing; use
   `endbot ask set-key --stdin` for a secret-management script. Never put the key in `endbot.toml` or a command
   argument. `endbot ask status` shows the configuration and whether a key is saved, and `endbot ask clear-key`
   deletes it.

Configuration changes apply on the next `endbot start`. The key file is read for each API call, so replacing or
clearing the key needs no restart. Run `endbot doctor`; its `ask` check reports configuration and key-file problems.

### `[ask]` settings in `endbot.toml`

| Setting | Default | Effect |
| --- | --- | --- |
| `enabled` | `false` | Turns `/botask` on. Scripting must also be enabled. |
| `mode` | `decision` | `decision` for one-step Decisions, `llm` for checked Gemini plans with Decisions fallback. |
| `model` | `gemini-decision-2` | The Gemini Decisions model name (the fallback pipeline in `llm` mode). |
| `llm-model` | `gemini-3.5-flash-lite` | Gemini `generateContent` model in `llm` mode. |
| `confirm-below` | `0.8` | Decisions confidence that opens the confirmation form instead of running at once. |
| `timeout-seconds` | `10` | Gemini call timeout, 1 to 30 seconds; one Decisions answer can use two calls. |
| `per-player-per-minute` | `6` | `/botask` requests accepted for one player in a 60-second window, 1 to 60. A player also may have only one in flight. |
| `debug-log` | `false` | Logs `/botask` sentences, model answers and plans locally; troubleshooting only. |

`endbot start` writes generated endbotd configuration with one additional `[ask] key-path` entry pointing at
`state/secrets/ask-api-key`. It is generated, not a key to write in `endbot.toml`.

## What is sent to Google

### In `decision` mode

Each request contains fixed instructions and answer schemas, the sentence itself, and only the game facts needed to
choose among fixed answers:

- the names of online Bots the asking player may control;
- for `hit`, the types of non-player entities within 16 blocks of the chosen Bot, once each;
- for `give`, `hold` and `drop`, the item types in the chosen Bot's inventory, once each;
- for `mine`, Endbot's fixed list of minable block types.

The fixed instructions describe the thirteen skills, number meanings, and allowed answers. One request can make two
calls.

### In `llm` mode

Each request contains the fixed planning instructions, the sentence itself, and this context for the one chosen Bot:

- the Bot's name;
- the time of day as one of `day`, `sunset`, `night` or `sunrise`;
- the item types and counts in the Bot's main inventory (not armor or offhand);
- the types of mineable blocks found by the bounded 16-block scan using the exposed-block rule of `bot:blocks`;
- `stations_nearby`: which of crafting table, furnace, blast furnace, smoker, chest and barrel are visible
  within 16 blocks (lit furnace forms count as their kind);
- the types of non-player entities within 16 blocks.

Each list holds types only, once each, at most 64. The wide block scan is a server-thread job because Endstone
block reads must not occupy one tick for too long: it scans cells nearest first in 3D, reads no cell twice, shares
its cache with the exposure checks, and covers the whole 16-block sphere unless the 64-type limit finishes it first.
The plugin advances it by at most 2,000 fresh block reads per server tick (about 3 ms at the measured Endstone read
cost, before Python bookkeeping). endbotd polls it for up to 3 seconds; if it is still running, endbotd uses the
nearest-first partial list instead of failing the request and cancels the job. A scan abandoned by its caller is
dropped after 15 seconds. Every type reported, partial or complete, still uses the exposed-block rule;
`stations_nearby` is filtered from that same scan.

A plan that needs correcting makes one more call carrying the same request, the model's first answer and Endbot's
one-sentence reason. When the call falls back, the `decision` request above is sent as well.

The recipes Endbot uses to expand `make` steps come from the server itself and are not sent.

### In both modes

Endbot does **not** send GamerTags, XUIDs, player or Bot coordinates, or server chat. It does not send other players'
private Bot names as choices or candidate context. The sentence itself is sent exactly as typed, so any fact a player
types into it is part of that sentence. The API key is only in the request header and is never written to logs.
By default, the sentence, the model's answer and the plan steps are never written to Endbot logs either; the endbotd
log line records only the outcome, mode, step count, whether it fell back or was corrected, and how long it took.
With `[ask] debug-log = true`, endbotd also writes the sentence, each raw language-model answer, planner problems and
expanded steps, and the Bot context sent with the request to its local log, each capped to a single line of at
most 2000 characters. Operators turn this on only
for troubleshooting on their own server; `endbot doctor` warns while it is on.

## Data use and the operator's responsibility

On Google's free tier, inputs may be used to improve Google's products and may be read by people. The paid tier is
not used that way. The operator, not Endbot or the player, is the API customer.

Before enabling `/botask`, the operator must read Google's current
[Gemini API terms](https://ai.google.dev/gemini-api/terms) and obey them. As of the terms effective 23 March 2026:

- The operator must be 18 or older, and the API must not be used in a service directed towards, or likely to be
  accessed by, people under 18. **Leave `/botask` off on any server that players under 18 use or are likely to use.**
- A service offered to users in the EEA, Switzerland or the UK may use only the paid tier.

Terms can change; the operator, not this document, is responsible for checking them.

If those terms or the data list above are not acceptable for the server, leave `[ask] enabled = false`. Players can
still use `/botscript run chain` and every plain `/bot` command without any external language service.
