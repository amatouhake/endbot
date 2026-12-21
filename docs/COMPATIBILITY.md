# Compatibility and releases

The supported Endstone/BDS pair, what people checked on it and what they did not, the gate a new pair must pass, and
what a release candidate contains.

Two checks are always manual and never follow from a green build: the world's achievement history (creative and
experiment history in `level.dat`) and an actual Xbox achievement unlock. Each package and each pair needs its own
observation; the procedure is in [ACHIEVEMENTS.md](ACHIEVEMENTS.md).

## Current baseline

| Pin in `endstone.lock` | Value |
| --- | --- |
| Endstone | `v0.11.18` at `d90d27a2add4991c5fd24c6440bf80f3bedc92e5` |
| BDS | `1.26.71.1` (Windows build `54583804` and Linux build `54583820` confirmed in startup logs) |
| Protocol | `2259` |
| `support_status` | `"validated-baseline"`, since the gate below passed on 2026-12-17 |

### Conan host profile

Endstone pins its direct Conan requirements, but some transitive ones are version ranges.

- `scripts/endstone-conan.profile` pins each of those, with its recipe revision: zlib, zstd, libdwarf, and on Linux
  xz_utils, libunwind and libcurl.
- The pins are what the 0.5.0 and 0.6.0 release candidates resolved. Every patched Endstone build uses the profile as
  its host profile.
- It is part of the pair: change it only with a compatibility pass, like `endstone.lock`.
- The direct requirements' own recipe revisions are not pinned yet.
- Endstone 0.11.18 resolved with the same profile.

### Why Endbot moved to this pair

- Endstone 0.11.18 lets players outside the network join a NetherNet server behind NAT again, which 0.11.17 (Endbot
  0.9.0) had broken. It asks a STUN server for the public address at each start
  ([SECURITY.md](SECURITY.md#public-address-discovery-stun)).
- It fixes upstream memory leaks while players explore, when commands run and when projectiles spawn.
- BDS 1.26.71 keeps protocol `2259`. The runtime keeps the 1.26.70 schema, because minecraft-data has no 1.26.71 data.
- The Endbot patch series is unchanged.

### 0.11.18 / 1.26.71.1 compatibility gate — 2026-12-17

On `0.9.1-rc.1`, a scratch branch that only set the version (run 49958189588).

- **Lock and patches.** `prepare_endstone.py` resolved `v0.11.18` to the locked commit and applied both patches cleanly.
  Patch-set revision: `4aa5155b494b6c272dea72960d15a154af074ea897d5528cd3d8144a063f2e9a`; patched commit:
  `52bf355907ea656afc5b57ba685a441b8255114b`.
- **Builds and tests.** The run cold-built the patched Endstone on Windows and Linux; the upstream tests passed on Linux
  (283 of 283), and both jobs passed with the plugin, contract, runtime and Luau runner suites in them.
- **Bundle consumer E2E.** Both CI jobs passed. The Linux bundle also passed under WSL2, which logged build `54583820`.
- **Windows live smoke.** `scripts/raknet_spike.py` passed on build `54583804` with
  `--mining --inventory --item-use --entity --groups` and, in a second run, with `--scripting`. Both include the
  wrong-key, wrong-issuer, wrong-audience and auth-disabled refusals, a clean shutdown, and `level.dat` with no creative,
  cheat or experiment history. The runs used a local merge with the container operations of
  [#368](https://github.com/amatouhake/endbot/pull/368), not the candidate's own plugin and runtime.
- **Update and rollback**, Windows, the candidate's bundle: an instance on 0.9.0 with 16 Bots was updated with
  `--backup-worlds`. All 16 came back on two restarts, in 113.8 s and 106.7 s (111.2 s twice on 0.9.0). `--rollback`
  switched the app back, and 0.9.0 refused to start on the newer BDS.
- **STUN.** An updated instance logged its public address. With an unreachable STUN server, BDS logged a warning and
  started, and all 16 Bots joined.
- **A person, on Windows with Minecraft 26.71**, on another instance updated from 0.9.0, with the client on the server's
  own PC:
  - joined beside three Bots, ran `/bot ping` and `/bot list`, despawned and spawned a Bot, moved it, made it jump and
    opened the menu;
  - unlocked the Xbox achievement **Dry Spell**. The furnace, wet sponges and coal came from `give` on the server
    console; nobody was an operator and `allow-cheats` stayed `false`. As upstream treats every command as not a cheat,
    this is not evidence of a session without commands. `level.dat` stayed clean;
  - got in on 3 of 5 tries while three Bots kept logging in one after another. The others ended with the client's
    NetherNet connection error, as on 0.9.0; [OPERATIONS.md](OPERATIONS.md#start) says what to do about it.

Not run on this pair:

- a join from outside the network, through NAT: nobody had such a connection to test with, so the upstream fix is
  unconfirmed here;
- a client on another device joining while Bots log in;
- the UI pack against 1.26.71.1 vanilla files: bedrock-samples has not published them. The pack was last checked against
  1.26.70.3;
- the first binding of a controller by GamerTag on a real client.

### Releases on this pair

| Release | Gate and achievement observation | Release pass |
| --- | --- | --- |
| 0.9.1 | The gate above and its Dry Spell observation, on `0.9.1-rc.1` | The [release notes](https://github.com/amatouhake/endbot/releases/tag/v0.9.1) say what was run on the release files |
| 0.10.0 | The same gate; the pair did not change, so the achievement was not repeated | The [release notes](https://github.com/amatouhake/endbot/releases/tag/v0.10.0) say what was run on the release files |

## Previous validated baseline: 0.11.17 / 1.26.70.3

The gate below is why the previous pair was `"validated-baseline"`. It remains evidence only for the packages and pair
named there.

### Why Endbot moved to 0.11.17 / 1.26.70.3

- Endstone 0.11.17 adds BDS 1.26.70. The protocol moves from `2225` to `2259`, so Minecraft 26.70 clients need the
  move and 26.65 clients cannot join the new server.
- BDS 1.26.70 removes RakNet, the `transport` setting and `server-portv6`. `server-port` is now the TCP HTTP
  signalling port and, with `server-udp-ports` unset, the UDP gameplay port too. `server-ip` selects only the local
  TCP signalling bind; `server-public-ip` is the NAT advertisement setting. Endbot therefore no longer writes or
  requires `transport=nethernet` in `server.properties`: a legacy `nethernet` line is accepted as inert, while a
  contradictory `transport=raknet` line must be removed deliberately before adoption or start.
- The Endbot patch series was rebased rather than applied unchanged. Upstream restructured login validation and the
  default configuration around endgate, connection throttling and the packet limiter. The rebased ordering still
  tries local-bot verification only when a raw request exists and always falls back to the stock validator before any
  authentication result is dereferenced.
- The runtime moves to `bedrock-protocol` 3.62.0 and `minecraft-data` 3.120.0, which ship the 1.26.70 / protocol-2259
  schema. The plugin's generated block table follows that exact data version.
- In the schema comparison, the transaction, interact, container-close and script-custom-event layouts Endbot uses
  are unchanged. The `input_mode` map removed `motion_controller` at 4 and added `game_pad_and_mouse` at 5, while
  Endbot's `mouse` value remains 1. The input-data bit at 65 is now `swap_offhand` and player action 38 was added
  with the same name; Endbot sends neither. In `ItemStackRequest` only the unrelated action 16 changed from
  `craft_reserved` to `craft_disc_press`; Endbot's probe-only take/place/swap/drop builders use actions 0-3 and
  round-trip under 2259, while product inventory writes use legacy transactions. `virtual_container_open` and
  `virtual_container_close` were added beside the legacy container packets and need live observation, but Endbot has
  no product container-UI transaction path. These were reasons for the live gate.
- Upstream 0.11.17 also adds connection throttling, login progress timeouts and packet limits. The throttle keys on
  the remote ICE candidate, which is never a loopback one: every Bot presents this PC's LAN address, so the runtime
  spaces Bot logins one at a time, `connection-throttle` + 1 s apart, rather than relying on the exemption.
- Upstream 0.11.17 also fixes the Linux direct-signalling listener so a closed connection in TIME-WAIT no longer
  blocks a quick restart; Endbot's 75-second pre-start wait was removed with the move.

### 0.11.17 / 1.26.70.3 compatibility gate — 2026-12-14 to 2026-12-15

- **Lock and patches.** `python scripts/prepare_endstone.py --offline --output build/endstone-prepare-v01117-proof`
  resolved `v0.11.17` to the locked commit and applied both patches cleanly. Patch-set revision:
  `4aa5155b494b6c272dea72960d15a154af074ea897d5528cd3d8144a063f2e9a`; patched commit:
  `292598e738b949d793837b2d11b5d53437d469ac`.
- **Patched Endstone native builds.** Conan resolved with the repository profile, CMake/Ninja built the same patch
  revision on Windows and Linux, and `ctest --preset conan-relwithdebinfo --output-on-failure` passed 281/281 tests
  on both platforms, including the six `LocalBotAuthTest` cases.
- **Runtime.** `npm run check --prefix runtime` passed. The runtime suite passed 306/306 on Windows (Node 24.17.0)
  and Linux (Node 24.21.0) against the 1.26.70 serializers/deserializers. The Luau runner suite passed 49 tests with
  6 opposite-platform skips on Windows and 54 tests with one opposite-platform skip on Linux.
- **Generated data and UI.** The plugin block table was regenerated from minecraft-data 3.120.0 Bedrock 1.26.70 and
  its offline tests pass. The UI pack's 23 inherited vanilla elements were confirmed against the 1.26.70.3 samples.
- **Python and contract tests.** The plugin suite passed 1424 tests (5 skips), the CLI suite passed 454 tests
  (6 skips), the repository contract suite passed 160 tests (1 skip), `ruff` passed, and the portability and
  translation checks passed.
- **Wheels and package installation.** The Windows wheel inspection passed. The Linux wheel was repaired as
  `manylinux_2_31_x86_64` and auditwheel inspection passed its eight ELF objects. Exact offline paired installation
  of the patched Endstone, plugin and core wheels passed on both platforms, including `pip check` and the plugin
  entry point.
- **Bundles and consumer E2E.** Both exact final platform archives passed bundle self-tests and the complete consumer
  lifecycle: fresh setup and doctor, BDS startup, runtime control ping, plugin link, Bot join through local-bot trust,
  console round trip, live doctor, clean stop, synthetic update with Bot resume, rollback with Bot resume, and final
  clean stop. Linux used the default ports and logged BDS `1.26.70.3` build `53798479` accepting clients on
  `[::]:19132`. Windows logged build `53798458`. The Windows leg ran the exact archive on ports
  29132/29142/29143 because this host's mirrored-mode WSL network had reserved the default ports for the Linux run;
  the port change is ordinary instance configuration, not an artifact or product change.
- **Windows live smoke.** `scripts/raknet_spike.py --mining --inventory --item-use --entity --groups --scripting`
  passed to completion on BDS `1.26.70.3` build `53798458`, direct NetherNet signalling, patched Endstone
  `0.11.17+endbot.1`, bedrock-protocol `3.62.0` and plugin `0.8.0`: movement and jump, reconnect with the same
  identity, radius 12 reconnect/isolation, mining, natural pickups and drops including a cancelled drop, product
  inventory moves/drops, timed item use, feeding and riding, Groups, Luau scripts, a second Bot, controller policy
  across a BDS restart, the wrong-key/wrong-issuer/wrong-audience/auth-disabled refusals (each with Login sent,
  kicked and no spawn), live doctor, clean shutdown, and `level.dat` storage version 10 with survival GameType 0 and
  no creative/cheat/experiment history.
- **Probe inventory matrix.** The opt-in stack-request matrix is probe evidence, not a product feature gate. Product
  legacy hotbar/main-inventory moves and drops were accepted. Natural pickups preserved names, enchantments, damage
  and NBT. Modern native stack requests remain partly rejected or inconclusive and are not used by product inventory
  writes.

- **Release-candidate builds.** Scratch branches that only set the version: `0.9.0-rc.1` (run 49245344625), `rc.2`
  (run 49280429407) and `rc.3` (run 49320444171). Each cold-built and upstream-tested the patched Endstone, and both
  bundle consumer E2E jobs passed.
- **Update and rollback**, on `rc.1`: a Windows instance on 0.8.0 with BDS `1.26.65.1` was updated with
  `--backup-worlds`. `--rollback` switched the app back, and 0.8.0 then refused to start on the newer BDS. Endstone
  refused to put the older BDS back, and the updater restored the server files it had changed.
- **People, on Windows with Minecraft 26.70**, on that updated instance with `rc.1`:
  - an Xbox-authenticated human joined beside Bots, ran `/bot ping` (pong) and `/bot list`, and watched a Bot spawn,
    walk and jump; the menu worked with and without the UI pack;
  - the player unlocked the Xbox achievement **Top of the World** with no achievements-disabled notice. The player was
    made an operator for the session and used `/give`: `allow-cheats` stayed `false`, and upstream treats every command
    as not a cheat since 0.11.13. Like the previous gate, this is therefore not evidence of a cheat-free session.
    `level.dat` stayed clean, and the operator entry was removed afterwards;
  - a repeating `attack` ended with `controller timed out` after endbotd was killed and did not start again when
    endbotd came back ([#334](https://github.com/amatouhake/endbot/issues/334));
  - `attack @cow` hit the visible cow among 404 dropped items, and `entities` listed it
    ([#335](https://github.com/amatouhake/endbot/issues/335));
  - the owner of a new Bot and of a new Group was kept across a restart.
- **Many Bots at once**, Windows, fresh instances, Bots only. On `rc.2` the connection throttle refused Bots: 8 to 11 of
  16 came back after a restart. `rc.3` spaces the logins ([#364](https://github.com/amatouhake/endbot/pull/364)):
  16 of 16 joined when spawned one after another and on two restarts (111.6 s and 111.8 s). With
  `connection-throttle = 0`, 16 of 16 joined on one restart in 26.9 s.
- **endbotd stopping**, on `rc.3`, Windows, one Bot moving, jumping and sneaking: all three went on when endbotd was
  killed and the supervisor restarted it at once. With endbotd frozen for 16 seconds, all three ended, the move and the
  jump with `controller timed out`, and they did not start again when it came back.
- **People, on `rc.3`**, with the client on the server's own PC:
  - with the Bots online, the player joined and drove a Bot (`despawn`, `spawn`, `tp me`, `move`, `jump`, `attack`);
  - while three Bots kept logging in one after another, about 1 of 10 tries to join got in. With
    `connection-throttle = 0`, 5 of 5 did. [OPERATIONS.md](OPERATIONS.md#start) says what to do about it.

Not run on that pair:

- the first binding of a controller by GamerTag on a real client; the human session used an instance whose controller was
  already bound;
- more than 16 Bots logging in at once, and a client on another device joining while Bots log in;
- LAN signalling and firewall behaviour beyond direct signalling on the server's own PC.

The new virtual-container packets need a live observation only if Endbot adopts a container-UI transaction path; the
product has none.

### Releases on 0.11.17 / 1.26.70.3

| Release | Gate and achievement observation | Release pass |
| --- | --- | --- |
| 0.9.0 | The gate above and its Top of the World observation, on `0.9.0-rc.1`, with `rc.2` and `rc.3` rechecking what changed after it | The [release notes](https://github.com/amatouhake/endbot/releases/tag/v0.9.0) say what was run on the release files |

## Earlier validated baseline: 0.11.16 / 1.26.65.1

The gate below is why that pair was `"validated-baseline"`. It remains evidence only for the packages
and pair named there.

<a id="0-11-16-gate"></a>

### 0.11.16 / 1.26.65.1 compatibility gate — 2026-11-17 to 2026-11-18

- **Lock and patches.** `scripts/prepare_endstone.py` resolved `v0.11.16` to the locked commit and applied the series
  cleanly.
- **Release-candidate build.** Run 44071799031 (a scratch branch that only set the version to `0.7.2-rc.1`) cold-built
  and upstream-tested the patched Endstone on Linux and Windows. Both bundle consumer E2E jobs passed: a fresh setup
  acquiring BDS `1.26.65.1` through Endstone (`version.txt` says `26.65`), a Bot joining through local-bot trust,
  console, `doctor --live`, update and rollback.
- **Windows live smoke** (`scripts/raknet_spike.py --mining --inventory --item-use --entity --groups --scripting`,
  BDS build `53624742`) passed twice in a row:
  - movement, mining, pickups and drops (including a cancelled drop), timed item use, feeding and riding, Groups, Luau
    scripts, a second Bot, reconnect, and controller management;
  - the wrong-key, wrong-issuer, wrong-audience and auth-disabled refusals;
  - `level.dat` with no creative or experiment history.
  - Earlier runs found two fixture checks that had gone stale (fixed with the move) and failed once in the cancelled
    drop case. That case then passed in two pickup-only runs and both full runs. Upstream changed when a cancelled drop
    is put back in this release, so a recurrence is worth reporting.
- **Linux** (Ubuntu under WSL2): a fresh setup from the candidate's Linux bundle started BDS build `53624744`, a Bot
  joined through local-bot trust, and `doctor --live` passed.
- **Update.** A Windows instance on 0.7.0 with BDS `1.26.60.6`, a world, scripts and a trigger was updated to the
  candidate. BDS moved to `1.26.65.1` with a backup, and the scripts, trigger and stores carried over.
- **People, on Windows:** on that updated instance an Xbox-authenticated human joined beside a Bot, ran `/bot ping`
  (pong), drove the Bot (`list`, `tp me`, `jump`), and unlocked the Xbox achievement **Sticky Situation** with no
  achievements-disabled notice. The player was made an operator for the session and used `/give` for honey blocks:
  `allow-cheats` stayed `false`, and upstream treats every command as not a cheat since 0.11.13. Like the 0.2.1 gate,
  this is therefore not evidence of a cheat-free session. `level.dat` stayed clean, and the operator entry was removed
  afterwards.
- Replay, expiry and client-key negative controls are covered by the patch's verifier tests in the candidate's
  upstream test run, not live.

### Releases on the validated 0.11.16 pair

| Release | Gate and achievement observation | Release pass |
| --- | --- | --- |
| 0.7.2 (2026-11-18 JST) | The gate above and its Sticky Situation observation, on `0.7.2-rc.1`; no human client or Xbox check was re-run on the release files | Bots only, on the release files (run 44122347061): a Windows update from a fresh 0.7.1 instance that moved BDS from `1.26.60.6` to `1.26.65.1` with a backup, then a Bot and a Luau script, and a Linux fresh setup under WSL2 with a Bot; `doctor --live` passed on both |
| 0.8.0 (2026-12-12 JST) | Pair unchanged; the 0.7.2 gate and its achievement observation stand. No Xbox achievement check was part of this pass | Human client on `0.8.0-rc.1` and `rc.2` (run 48938965239) with the game and the web: the repeat clauses, `count`, line of sight, placement and `look at`, ownership surfaces, triggers, `world.players()` and the new forms; the two form problems found are fixed in rc.2. Not run on a real client: endbotd stopping mid-repetition, a cow among hundreds of drops, and the cases that need a second Xbox account. The release files (run 48947818888) started on the same instance with both Bots joining; `doctor` reported no creative or experiment history |

<a id="previous-baseline-021-to-040"></a>

## Previous baselines

A patched package never inherits an earlier package's human or Xbox observations, even on the same upstream pair.

| Endbot | Endstone | BDS | Protocol | Human and Xbox observation |
| --- | --- | --- | --- | --- |
| 0.7.2 to 0.8.0 | `v0.11.16` (`23cb5758`), package `0.11.16+endbot.1` | `1.26.65.1` | 2225 | 2026-11-18: on an instance updated from 0.7.0, an Xbox-authenticated human unlocked **Sticky Situation** with no achievements-disabled notice, in a session that also used operator `/give` ([gate](#0-11-16-gate)) |
| 0.5.0 to 0.7.1 | `v0.11.15` (`b4aaa87d`), package `0.11.15+endbot.1` | `1.26.60.6` | 2225 | 2026-10-30: on an instance updated from 0.4.0, an Xbox-authenticated human unlocked **Body Guard** with no achievements-disabled notice ([gate](#0-11-15-1-26-60-6-0-5-0-to-0-7-1)) |
| 0.2.1 to 0.4.0 | `v0.11.13` (`3491c609`), package `0.11.13+endbot.1` | `1.26.52.3` | 2193 | 2026-10-09: on a vanilla server adopted with `setup --existing`, an Xbox-authenticated human joined beside a Bot, ran `/bot ping` and unlocked **Rabbit Season**. Operator `/give` and `/effect` were used in the same session, so it is not evidence of a cheat-free session |
| 0.1.0 to 0.2.0 | `v0.11.12` (`1c71186c`), package `0.11.12+endbot.1` | `1.26.51.1` | 2193 | 2026-09-27: on the exact 0.1.0 release files, the operator unlocked **Archer** after driving Bots with `/bot` |
| before 0.1.0 | `v0.11.11`, package `0.11.11+endbot.1` | `1.26.51.1` | 2193 | M0 (2026-09-18): `/bot ping` and an unlock in one session, with ten external Bots tested. M2 (2026-09-19): an unlock after lifecycle, input and dimension-teleport operations |

<a id="0-11-15-1-26-60-6-0-5-0-to-0-7-1"></a>

### 0.11.15 / 1.26.60.6 (0.5.0 to 0.7.1)

#### Why 0.5.0 moved to that pair

- Minecraft 26.60 clients use protocol `2225` and cannot join the `1.26.52` pair, which is why 0.5.0 moves.
- BDS 1.26.60 refuses players on RakNet ("NetherNet is the only supported transport type", checked on the Linux build
  2026-10-30), so Endbot drops its opt-in RakNet transport.
- The Endbot patch series needed only a three-way context rebase (`runtime/CMakeLists.txt`,
  `server_network_handler.cpp`, `tests/CMakeLists.txt`).
- The runtime moves to `bedrock-protocol` 3.61.0 and `minecraft-data` 3.119.0, which ship the 1.26.60 / protocol-2225
  schema; the runtime unit suite passes against it.
- Upstream 0.11.15 binds event cancellation per event class; the plugin uses none of that API.

#### Compatibility gate — 2026-10-30

- **Release-candidate builds.** Runs 41023533108 and 41024591616 cold-built and upstream-tested the patched Endstone
  on Linux and Windows.
- **Bundle consumer E2E.** A fresh setup acquiring BDS `1.26.60.6` through Endstone, a Bot joining through local-bot
  trust, console, `doctor --live`, update and rollback passed on both platforms, with LAN discovery and with direct
  signalling. The Linux rollback start then exposed the server-port TIME-WAIT wait now in `endbot start`.
- **Windows live smoke** (`scripts/raknet_spike.py --mining --inventory --item-use --entity --groups --scripting`,
  direct signalling, BDS build `52886189`) passed:
  - movement, jump, chunk radius, reconnect, mining, pickups and drops, timed item use, feeding and riding, Groups,
    Luau scripts, and controller management across a BDS restart;
  - the wrong-key, wrong-issuer, wrong-audience and auth-disabled refusals.
  - Three fixture fixes came out of it: a wider scripting platform, a retry while a fed cow wanders off the crosshair,
    and waiting for the plugin to relink after a restart.
  - One run also failed once on a pickup/drop check that passed on the other runs.
- **The `0.5.0-rc.1` candidate** (run 41044019145, with #173: a login that never reaches spawn now fails the attempt;
  found when Bots stayed in `reconnecting` after a restart) passed its CI cold build, both consumer E2E jobs and
  assembly.
- **People, on Windows with Minecraft 26.60:**
  - one client joined three instances on the same PC by address while their Bots were online, two of them at once,
    with UDP 7551 held by one BDS; `/bot list` and `/bot <Bot> tp me` worked on each;
  - on an instance updated from 0.4.0 the player unlocked the Xbox achievement **Body Guard** with no
    achievements-disabled notice, and `level.dat` stayed clean
    ([record](https://github.com/amatouhake/endbot/blob/a02eaf7c63dbeba08c5e6c7ca638a8f3eab70926/docs/PERMISSIONS_VALIDATION.md#050-human-pass-with-one-account--2026-10-30-jst)).

#### Later releases on that pair

| Release | Pair | Gate and achievement observation | Release pass |
| --- | --- | --- | --- |
| 0.6.0 (2026-11-02 JST) | Unchanged: no `endstone.lock`, `patches/endstone/` or runtime dependency changed, so no new compatibility gate applies | The 2026-10-30 gate and achievement observation stand | Covered the new command surface on a client; see [bot operations](#bot-operations) |
| 0.7.0 (2026-11-12 JST) | Unchanged: `endstone.lock`, `patches/endstone/` and the runtime dependencies are unchanged | The 2026-10-30 gate and achievement observation stand | Checked `level.dat` again and found no creative or experiment history ([events](#events-watches-and-triggers)) |
| 0.7.1 (2026-11-17 JST) | Unchanged, as for 0.7.0 | The 2026-10-30 gate and achievement observation stand; no human client or Xbox check was re-run | Bots only, on the release files: the Linux confinement fix ([scripting](#scripting)) and a Windows update from 0.7.0 and rollback, with no creative or experiment history in `level.dat` on either platform |

The Conan host profile above is new in 0.7.0. It pins what the 0.6.0 candidate had resolved, after conancenter
published newer ranges that broke the Windows build, so the built Endstone is the same.

0.2.0 to 0.4.0 also offered an opt-in RakNet transport. BDS 1.26.60 refuses players on RakNet, so `endbot setup` and
`endbot start` have not offered it since 0.5.0.

The gates, their negative controls and what each left open are in the records as they stood at 0.7.0:

- [compatibility](https://github.com/amatouhake/endbot/blob/a02eaf7c63dbeba08c5e6c7ca638a8f3eab70926/docs/COMPATIBILITY.md#previous-baseline-021-to-040)
- [achievements](https://github.com/amatouhake/endbot/blob/a02eaf7c63dbeba08c5e6c7ca638a8f3eab70926/docs/ACHIEVEMENTS.md)
- [M2](https://github.com/amatouhake/endbot/blob/a02eaf7c63dbeba08c5e6c7ca638a8f3eab70926/docs/M2_VALIDATION.md)
- [RakNet](https://github.com/amatouhake/endbot/blob/a02eaf7c63dbeba08c5e6c7ca638a8f3eab70926/docs/RAKNET_VALIDATION.md)
- the [release record](https://github.com/amatouhake/endbot/blob/a02eaf7c63dbeba08c5e6c7ca638a8f3eab70926/release/FINAL_CHECKLIST.md)

## Validation status

What people checked on earlier pairs, and what they did not. A green build never stands in for these checks. Each area
links to the dated record of its runs, kept at the commit that last held it.

Except for the container check of 2026-12-17, no entry in this section ran on the current 0.11.18 / 1.26.71.1 pair;
what else did is in [its gate](#01118--126711-compatibility-gate--2026-12-17). Unless an entry names the 0.11.16 pair,
it ran on the 0.11.15 / 1.26.60.6 pair, which the entries call the current pair. The gates from 0.11.16 to 0.11.18 re-ran the
Bot smoke that covers Bot operations, Groups and scripts, but not every case below.

### Web

Checked on 0.7.0 release candidates (rc.1 to rc.3, then rc.5 and rc.6) by the operator, on Cloudflare with real
passkeys on a Windows PC and an Android phone
([record](https://github.com/amatouhake/endbot/blob/a02eaf7c63dbeba08c5e6c7ca638a8f3eab70926/docs/WEB_VALIDATION.md)):

- deploy, redeploy and `rotate-key`; the token permissions in the guide; a Worker Endbot did not create is refused;
- after `rotate-key`, Cloudflare took about 2 minutes (rc.2), 3 min 23 s (rc.3) and 5 min 02 s (release pass) to start
  using the new key;
- linking from `/botweb link` on the phone and the PC, a second passkey from a second code, cross-device QR sign-in;
- the rate limits; revoking a grant with sessions open and during a script run;
- status, history and script editing with BDS stopped;
- a Worker with a wrong link key refused; network loss and a power cut of the server PC;
- a protocol mismatch refused and named in the log; `endbot update`, `--rollback` and `--force` between 0.7.0
  candidates, with passkeys and triggers kept;
- a custom domain and the change back to `workers.dev`, each deleting passkeys and sessions as documented;
- the trusted site in `link` and `sign-in` mode, two keys, a replayed and a foreign-browser assertion refused, an XUID
  without a grant refused, and `endbot web revoke`. The site was a signer Worker made for the pass, not an operator's
  production site.

Not run:

- whether a custom-domain deploy needs the zone's Workers Routes: Edit and DNS: Edit in addition to Editor on all
  Workers (the pass gave all three);
- a trigger made private disappearing from another viewer's open list, and the web refusing a change to another
  player's trigger: both need a second Xbox account ([#272](https://github.com/amatouhake/endbot/issues/272));
- a rollback from 0.7.0 to 0.6.0 ([#278](https://github.com/amatouhake/endbot/issues/278)). It needs `[events]`,
  `[web]` and the three new `[limits]` keys removed first, because 0.6.0 refuses keys it does not know.

### Events, watches and triggers

Checked on the locked pair. What each event kind guarantees, and the measurement behind it, is in
[EVENT_MEASUREMENTS.md](EVENT_MEASUREMENTS.md).

With Bots only, 2026-11-08
([record](https://github.com/amatouhake/endbot/blob/a02eaf7c63dbeba08c5e6c7ca638a8f3eab70926/docs/EVENTS_VALIDATION.md#bot-only-live-smoke)):

- a watched block change delivered once;
- the 64-occurrence queue reporting `missed`;
- a dropped plugin link reported as a gap;
- a watched area over the limit refused;
- a trigger starting its script;
- triggers coming back armed after endbotd was killed.

With one Xbox account in the Windows client, on `0.7.0-rc.5` and `rc.6`
([record](https://github.com/amatouhake/endbot/blob/a02eaf7c63dbeba08c5e6c7ca638a8f3eab70926/docs/EVENTS_VALIDATION.md#release-pass)):

- a human breaking and placing watched blocks; `player.join`, `player.leave` and opt-in `player.chat`, with `/tell`,
  `/msg` and `/w` never delivered;
- `bot.online`, `bot.offline`, `bot.died`, `job.finished`, `server.started`, `schedule` and `world.time`;
- BDS stopped with a watch open, BDS started again, and endbotd killed under a running BDS;
- the start cap throttling a trigger, the per-controller share of watched cells, and a relative watched area refused
  with its reason;
- revoking a grant disabling the player's triggers, which stay disabled after a regrant;
- the trigger forms in the Windows client and the trigger screens on a phone;
- `state/triggers.json` carried through `endbot update`, `--rollback` and `--force`;
- `level.dat` with no creative or experiment history after the pass.

Not run:

- a shared script's declaration growing under another player's trigger (`script changed`), and a player refused a
  change to another player's trigger: both need a second Xbox account
  ([#272](https://github.com/amatouhake/endbot/issues/272));
- a chat muted by a behavior pack still reaching `player.chat` ([#273](https://github.com/amatouhake/endbot/issues/273));
- a profile removed while its Bot is online (`bot.offline` with `reason=removed`)
  ([#273](https://github.com/amatouhake/endbot/issues/273));
- actual Xbox achievement unlocks, which were not part of this pass.

### Bot operations

On the current pair:

- The 2026-10-30 compatibility gate's Windows smoke covers movement, jump, chunk radius, reconnect, mining, pickups
  and drops, timed item use, feeding and riding, Groups and Luau scripts (see [the gate](#0-11-15-1-26-60-6-0-5-0-to-0-7-1)).
- 2026-11-02, Bots only
  ([record](https://github.com/amatouhake/endbot/blob/a02eaf7c63dbeba08c5e6c7ca638a8f3eab70926/docs/MINING_VALIDATION.md#look-observation-gate-2026-11-02-jst)):
  - `look` completing when BDS observes the rotation;
  - a named block reached through grass, a block wrapped in leaves listed but refused with the obstruction named, and
    reach up to 6 blocks;
  - boxes, spheres and `except` narrowing `blocks` and `destroy`, with the removed `radius` spelling refused.
- 2026-11-02, one human Windows client
  ([record](https://github.com/amatouhake/endbot/blob/a02eaf7c63dbeba08c5e6c7ca638a8f3eab70926/docs/MINING_VALIDATION.md#human-windows-client-pass-2026-11-02-jst)):
  the Japanese help pages, the Find blocks form, `look` then crosshair `destroy`, and the removed spelling refused.
- 2026-12-17, Bots only, Windows, on BDS 1.26.70.3 and again on 1.26.71.1 with Endstone 0.11.18
  (`scripts/raknet_spike.py --containers`, 107 cases each): `container`, `take` and `put` typed as `/bot` commands, with
  the Bot's slots read back from BDS:
  - single, two adjacent, trapped, ender and two copper chests, a barrel, an undyed and a red shulker box, a hopper, a
    dispenser and a dropper;
  - a full chest, a full inventory, partial moves, renamed items and tools kept apart, and a shulker box refused inside
    another;
  - a chest covered by a block, a sneaking Bot, a chest broken during a visit, and a visit after a reconnect;
  - the same three for a Group of one Bot;
  - with Endstone 0.11.18 only, each of the three once from a Luau script.

  Not checked live: a plugin that cancels the opening, and enchanted or damaged items.
- `craft`, with `scripts/raknet_spike.py --crafting` through `/bot`, with BDS reporting what the Bot then held: 147
  cases, all as expected.
  - The Bot's own 2x2 grid and a crafting table, rounding up, running out, a batch of 64 crafts, a full inventory, and
    refusals: no recipe, no table, a chest instead of a table, a sneaking Bot;
  - every item the runtime counts as a tag's member (planks, logs, wooden slabs, wool and the rest), one craft each;
  - `with`: one kind of planks, one ingredient of several, what ran out, and an item the recipe does not take;
  - swap and drop after a craft, and a Group of one Bot;
  - from a Luau script (with `--scripting` added): `craft` with `with` and at a table, a refusal, `hold` with `block`
    and `destroy` with `tool`.

  Of the 2695 crafting-table recipes BDS sent, the runtime reads 2635. The rest have several outputs, or an output with
  its own data such as a banner or a firework star.

  Not checked live: most recipes one by one.
- 2026-12-18, one person with a Windows client, on `0.10.0-rc.2` and BDS 1.26.71.1, all as expected:
  - the forms to look into a chest, take and put items, with the person holding the same chest open and seeing the count
    change at once;
  - the craft form with an ingredient named, refused without a table for a pickaxe, and at a crafting table;
  - `hold best for stone`, `destroy stone tool best` and `destroy continuous count 5 tool best spare 10`;
  - `take` and `craft ... with` for a Group of two Bots;
  - on the web, taking, putting and crafting, the fields for the tool and the place, the Japanese labels, and a phone's
    width.

  A Group member without the items was counted as a missing Bot profile in the summary. That was fixed afterwards
  ([#376](https://github.com/amatouhake/endbot/pull/376)), with unit tests only.

On the earlier pair (`1.26.52.3`), not repeated since:

- [mining](https://github.com/amatouhake/endbot/blob/a02eaf7c63dbeba08c5e6c7ca638a8f3eab70926/docs/MINING_VALIDATION.md),
  including a human client watching continuous mining and a live revoke and regrant;
- [pickups, drops, swap and hold](https://github.com/amatouhake/endbot/blob/a02eaf7c63dbeba08c5e6c7ca638a8f3eab70926/docs/INVENTORY_VALIDATION.md);
- [Groups](https://github.com/amatouhake/endbot/blob/cad9d962b49dedabb60d6dd37641c67d2e31df84/docs/GROUPS.md#verification),
  by console probe and on a human client;
- [timed item use and equipment](https://github.com/amatouhake/endbot/blob/a02eaf7c63dbeba08c5e6c7ca638a8f3eab70926/docs/ITEM_USE_SYNC_VALIDATION.md),
  including a human client confirming the trident throw;
- [dimension changes, radius and controller policy](https://github.com/amatouhake/endbot/blob/a02eaf7c63dbeba08c5e6c7ca638a8f3eab70926/docs/BOT_BEHAVIOR_VALIDATION.md),
  Bots only.

Also on the earlier pair, 2026-10-24:

- Windows RakNet, console:
  - `interact @cow` fed the cow, the crosshair `interact` reached it, `attack @cow` damaged it and `destroy dirt` broke
    the nearest dirt block;
  - after the held-item wait was added, `interact @cow count 3` fed three different cows (three wheat) and
    `destroy oak_log count 5` broke a five-log trunk; before it, rapid clicks after the first were rejected by BDS.
- Windows RakNet (`scripts/raknet_spike.py --entity`):
  - feeding a cow consumed wheat;
  - the Bot boarded a minecart by id, rode a powered minecart about 12 blocks with BDS keeping its position on the
    cart, refused interaction while riding (before vehicle switching), and walked normally after leaving both a
    stationary and a moving cart;
  - switching from a minecart to a boat without dismounting, a boat exit in the look direction and a moving-minecart
    side exit each ran with no correction.
- Bots only: a radius-12 `blocks` search took about 23 ms of server-thread time (before areas replaced the
  `radius` option).

Also on the earlier pair:

- a Bot's request for 3 chunks was raised to 5 by BDS; the `[runtime] chunk-radius` default of 5 (previously the
  protocol library requested 10) follows that observed effective range;
- one idle Bot with one occupied hotbar slot cost about 0.2 ms per read at the default hotbar sync settings. That
  sample is not a capacity benchmark and says nothing about many Bots or large NBT.

Not run:

- dimension changes watched by human clients, portal travel and knockback after a transition
  ([#274](https://github.com/amatouhake/endbot/issues/274));
- item use and held-item rendering beyond the trident case, other-client rendering of `swap` and `hold`, low TPS and
  large NBT ([#275](https://github.com/amatouhake/endbot/issues/275));
- a felling script on a real tree, live Luau `area.*` values and the script-facing reach and look fields
  ([#276](https://github.com/amatouhake/endbot/issues/276));
- boats and horses, a revocation in the middle of a Group batch, the UI pack on a mobile client, and sustained
  multi-Bot load ([#277](https://github.com/amatouhake/endbot/issues/277));
- the control forms on a human client: open `/bot`, `/bot menu`, `/bot <name>` and `/bot <name> menu`, submit each
  input form once, cancel the despawn confirmation, close forms with Escape, and confirm a revoked controller cannot
  act from an already open form;
  - unit tests cover the screen contents, every form response mapping to parser-accepted arguments, malformed
    responses, and view delivery and revocation;
- the Japanese wording on a human client beyond the help pages: a `status` reply, an error, the Bot list and Bot
  screens, and one mode form;
- native command hints for `swap` and `hold` and the Hold item and Swap slots forms on a human client, and item use
  after a dimension change ([#274](https://github.com/amatouhake/endbot/issues/274),
  [#275](https://github.com/amatouhake/endbot/issues/275)).

### Scripting

- **Bots only**
  ([record](https://github.com/amatouhake/endbot/blob/cad9d962b49dedabb60d6dd37641c67d2e31df84/docs/SCRIPTING.md#live-validation)):
  a Group row template placing Bots within 0.35 blocks, a patrol stopped by name and by run id, console input
  surviving a run's cleanup, a runaway loop ended by the execution budget, the operation rate limit throttling, a
  message flood ending the run, and mining at spots.
  - The two rate-limit cases ran on the current pair (2026-11-02), the others on the earlier pair (2026-10-23).
- **One human Windows client with two Bots, on 0.10.1-dev.1 and 0.10.1-dev.2 builds of main on the current pair
  (2026-12-19 to 2026-12-20; dev.2 was built from 8a4a2aa, and #416 was copied in by hand):**
  - `goto me` and `goto <x> <y> <z>` walked and ended `arrived`.
  - `chain` `come` walked to the player, and teleported after logging `cannot walk there (no_path)`.
  - `give` came first and refused when the Bot held none of the item.
  - `tp`, `stop`, `mine` and `hit`, as `chain` steps and from `/botask`.
  - `/botask`:
    - English, Japanese and romaji sentences became `come`, `tp`, `stop`, `mine` and `hit` plans;
    - a low-confidence reading opened the candidates form;
    - a request outside its skills was refused as out of scope.
  - The player judged every result as expected. The difficulty was peaceful for the dev.2 checks.
- **Linux with `os-confinement = true`, on the 0.7.1 release files (2026-11-17, Ubuntu under WSL2, Bots only,
  [#299](https://github.com/amatouhake/endbot/issues/299)):**
  - Declaration checks passed with a newly added script, through `/botscript reload` and `/botscript trigger add`
    from the console. No `confinement failed` was logged. On 0.7.0 every such check failed.
  - Runs started by hand and by a schedule trigger ran at nice 10.
  - A disabled trigger was enabled again, and a script moved a Bot.
  - Not run: saving from the web and opening the in-game run form, which go through the same check. The check's own
    process was too short-lived to capture its `--nice 0` argument.
- **A human Windows client, for 0.4.0 on the earlier pair:** templates, Copy and edit, revision history, rename,
  sharing, book import and export, `runs` and `stop`, and a runaway loop interrupted.
- **A Windows client, 2026-10-25:** form fields drop pasted line breaks, and the multi-line authoring loop works
  (create from a template or blank, Write into held book, edit the pages, Replace all from held book).
- **The optional UI resource pack**, on one Windows client 1.26.60.5 with the pack active as a global resource, default
  GUI scale, 1080p (2026-11-03,
  [record](https://github.com/amatouhake/endbot/blob/cad9d962b49dedabb60d6dd37641c67d2e31df84/docs/UI_PACK.md#client-check-2026-11-03-jst-windows-126605)):
  - `/bot` and `/botscript` in the larger window with compact, unclipped buttons;
  - the tall field on a marked input, with typing, backspace and Enter working and saves keeping line breaks, Japanese
    text, `§` codes, tabs and trailing spaces;
  - lines of 152 and 2603 characters and pastes of 156 and 2508 characters kept in full;
  - the field taking focus only when its frame is clicked;
  - without the pack, the whole-script entry unusable (only the first lines shown, typing does nothing, input stops at
    about 100 characters);
  - *Endbot UI* listed in Global Resources with a two-line description and the abstract-E icon.

Not run:

- a second controller seeing only shared scripts ([#272](https://github.com/amatouhake/endbot/issues/272));
- the OS confinement under real memory pressure, CPU exhaustion and parent death inside a running BDS on both
  platforms, beyond the unit and OS probes;
- for the UI pack: the field on a mobile client, a fresh achievement unlock with the pack active, and serving the pack
  as a server resource pack instead of a global one ([#277](https://github.com/amatouhake/endbot/issues/277)).
- in game: a player target re-checked after the player moved away; `give` actually dropping items; and the `chain`
  skills `look`, `jump`, `walk`, `hold`, `drop`, `eat`, `wait`, `smelt`, `collect`, `craft`, `put` and `take`, plus
  walking `mine` and station searches beyond reach, the `mine ... until ...` and `hit ... forever` forms. These
  have only unit tests against a fake host. `eat` cannot work on peaceful.

### Permissions and endbotd

Checked for 0.5.0:

- endbotd
  ([record](https://github.com/amatouhake/endbot/blob/a02eaf7c63dbeba08c5e6c7ca638a8f3eab70926/docs/ENDBOTD_VALIDATION.md)):
  the Bot-only live smoke, then a human Windows client finding commands, forms, script menus and messages unchanged,
  and a command issued while endbotd restarts refused with a reason and working afterwards. One observation stayed
  unexplained ([#279](https://github.com/amatouhake/endbot/issues/279)).
- The permission model
  ([record](https://github.com/amatouhake/endbot/blob/a02eaf7c63dbeba08c5e6c7ca638a8f3eab70926/docs/PERMISSIONS_VALIDATION.md)):
  the Bot-only live smoke, and a human pass with one account covering the update from 0.4.0, roles and ownership as
  far as one person can see them.

On the 0.1.x baseline (patched Endstone `0.11.12+endbot.1`, BDS 1.26.51.1):

- with `allow-list=true` and an empty `allowlist.json`, a Bot accepted by the local-bot path joined, and nothing was
  written to `allowlist.json`;
- the release gates for that behaviour: a non-allowlisted human is still rejected with `allow-list=true`; an
  allowlisted human joins; a Bot with a wrong issuer, wrong owner signature, or with local-bot-auth disabled is
  rejected; the accepted Bot has member (not operator) permissions;
- the 2026-09-24 operator gate found two TOML traps in manual plugin configs: Windows paths in double-quoted strings
  (backslash escapes) and XUIDs written as bare numbers.

Not run: every check that needs a real second person ([#272](https://github.com/amatouhake/endbot/issues/272)).

- 0.5.0 shipped without them; their logic is covered by unit tests.
- With the default `shared`, nothing changes for players until someone makes an item private.

## Compatibility change gate

A proposed Endstone/BDS update is not supported merely because it compiles. It must pass:

1. exact lock resolution and clean patch application;
2. patched Endstone build and upstream tests;
3. Endbot plugin, runtime, auth-policy, portability, and preflight tests;
4. real BDS normal-player Microsoft login;
5. valid local-bot login plus wrong-key/signature/expiry/issuer/`cpk`, disabled-mode, and replay negative controls;
6. concurrent-bot smoke testing and reconnect behavior appropriate to that release;
7. configuration and version-aware world-history inspection;
8. the manual `/bot ping` and actual Xbox achievement observation in [ACHIEVEMENTS.md](ACHIEVEMENTS.md).

Only after reviewed evidence should `endstone.lock`, the compatibility manifest, and support documentation change.

### Tool table

`hold best` and `destroy ... tool best` choose by a table of block hardness, the tool each block's material is mined
with, the tools that make a block drop, and tool speeds: `core/src/endbot_core/tool_table.py`. BDS does not tell a
plugin how fast an item breaks a block, and Endstone has no API for it, so the table comes from minecraft-data, which
the runtime already pins. `python scripts/generate_tool_table.py` writes it from the runtime's minecraft-data
(`runtime/node_modules`, or `--data <dir>`). It holds Bedrock 1.26.70 blocks with 1.26.51 tool speeds, the newest
minecraft-data 3.120.0 has. `tests/test_tool_table.py` fails when the runtime's game version or the pinned
minecraft-data moves away from the table.

On a new BDS version:

1. Regenerate the table after the runtime's minecraft-data moves, and read the diff: new blocks, changed hardness,
   new tool tiers.
2. Run `python scripts/raknet_spike.py --tools`. A Bot runs `hold best` and `destroy ... tool best` on a real BDS, and
   BDS is asked what each block without a tool tier drops to a hand, to Silk Touch and to shears. A difference from
   the lists in `core/src/endbot_core/tools.py` fails the run and is named in the report.
3. A block missing from the table keeps the held item, so a gap costs a slower choice, never a wrong break: BDS still
   decides break time, drops and durability.

Checked on 2026-12-17, Bots only, Windows, BDS 1.26.71.1: ten `hold best` cases (tiers, swaps, Efficiency, Silk Touch,
`spare`), four `tool best` cases including a loop that changes tools between blocks, one named
tool, and the drops of 912 blocks. Not checked: real break times against the predicted ones, the forms on a real
client, and the web.

Platform coverage:

- Linux remains the CI/release-artifact baseline.
- The runtime uses Node and Python filesystem/socket APIs that are portable to Windows and avoids POSIX-only runtime
  requirements.
- Native Windows hosting has been live-smoked successfully since PR #4, including the 2026-10-30 gate's Windows
  live smoke above, and the release candidate builds a Windows wheel and bundle and runs the Windows consumer
  E2E. That still does not give Linux and Windows identical CI/release coverage.

## Release contents

`.github/workflows/release-candidate.yml` assembles a release candidate on manual dispatch. It does not publish a
production release, and no workflow does. It must not package the official BDS binary.

| Job | What it does |
| --- | --- |
| `linux` | Clean-builds the patched Endstone tree with the Conan host profile and runs its upstream tests |
| | Builds, repairs and inspects the Linux Endstone wheel, and builds the core, plugin and CLI wheels |
| | Builds and tests the Linux Luau runner; builds the web bundle and the Linux operator bundle |
| | Installs the wheels in a clean consumer image with no LLVM runtime |
| `windows` | Builds and inspects the Windows Endstone wheel; builds the core, plugin and CLI wheels; builds and tests the Windows Luau runner; builds the web bundle and the Windows operator bundle |
| `e2e` | Runs the clean-consumer bundle E2E (`.github/workflows/bundle-e2e.yml`) on both bundles before anything is assembled |
| `assemble` | Collects both Endstone wheels, the pure wheels and both operator bundles |
| | Packages the Endbot runtime and example configuration as tarballs; generates the compatibility manifest; builds the optional UI pack |
| | Writes `SHA256SUMS`, attests build provenance, and uploads the `dist/` candidate as a workflow artifact |

- `scripts/generate_compatibility_manifest.py` binds metadata to the current Endbot Git revision and the SHA-256 of the
  ordered patch series.
- The Linux Endstone artifact is repaired with pinned upstream Endstone's configured cibuildwheel manylinux image and
  `auditwheel` repair command, then inspected and installed with the plugin in a clean consumer image that has no LLVM
  runtime.
- Raw build-host wheels remain inside cibuildwheel's disposable container and are never uploaded.
- Publishing a release is a manual step; see [release/README.md](../release/README.md).
