# Endbot

<img src="assets/icon/endbot-icon-512.png" alt="Endbot" width="96" align="right">

Endbot is a practical Fake Player foundation for the official Minecraft Bedrock Dedicated Server (BDS), using
[Endstone](https://github.com/EndstoneMC/endstone) as the extension platform. It preserves the normal Microsoft/Xbox
authentication path for people while adding a narrow, server-owner-controlled ES384 trust path for accountless bots.

Endbot is pre-alpha. Bots are persistent profiles with real NetherNet client sessions that reconnect by themselves.
Players the operator has granted access drive them with `/bot`: movement and actions, teleport, mining, inventory and
item use, each validated by BDS like a player's own input.

- [Groups](docs/GROUPS.md) operate many Bots as one target.
- [Scripts](docs/SCRIPTING_TUTORIAL.md) in Luau automate them; scripting is off by default.
- [Events and triggers](docs/EVENTS.md) let scripts react to block changes, players, time and Bots.
- A [web page](docs/WEB_DEPLOY.md) for controllers runs on a Cloudflare Worker that each operator deploys.

What has been checked on real servers and clients, and what has not, is under
[validation status](docs/COMPATIBILITY.md#validation-status). Work tasks, Discord, blueprints and AI behavior are not
implemented.

## Quick start (server operators)

No Python, Node.js, pip, or npm install is needed: the platform bundle carries its own runtimes, and BDS is downloaded
through Endstone's official acquisition path.

1. Download `endbot-<version>-windows-x86_64.zip` or `endbot-<version>-linux-x86_64.tar.gz` and `SHA256SUMS` from the
   release, verify the checksum, and extract it where the instance should live.
2. Preview, then apply the setup (`endbot.cmd` on Windows, `./endbot` on Linux):

   ```text
   endbot setup --fresh --controller <YourGamerTag>
   endbot setup --fresh --controller <YourGamerTag> --apply
   ```

   To adopt an existing server instead, use `--existing <path-to-bds>`; it backs up everything it may touch first.
3. `endbot start`, join once with your GamerTag (this binds control to your XUID), then run `/bot Alice spawn`.
   Fresh setup allow-lists each `--controller` GamerTag automatically; on an adopted server with `allow-list=true`,
   add yourself first (`endbot console allowlist add <YourGamerTag>` after `endbot start`, or edit `allowlist.json`
   while the server is stopped).
4. `endbot stop` shuts down BDS and the runtime cleanly; `endbot doctor` checks the whole instance; `endbot update
   <bundle>` installs a new release next to the current one and `endbot update --rollback` returns to it.

See [installation](docs/INSTALL.md), [operations](docs/OPERATIONS.md), and [commands](docs/COMMANDS.md).
Endbot uses NetherNet only. BDS 1.26.70 removed RakNet and the old `transport` server property altogether;
legacy `transport` lines left by older servers are inert, and a contradictory one must be removed before adoption. The
0.2.0 to 0.4.0 opt-in RakNet transport remains gone (see [NetherNet signalling](docs/OPERATIONS.md#nethernet-signalling)).
The sections below describe the developer and source-build workflow.

## Safety invariants

- Official BDS and Endstone; no replacement server.
- `online-mode=true` and the vanilla Microsoft/Xbox validation path remain intact.
- `allow-cheats=false`; no experiments, Beta APIs, GameTest, or required packs.
- Local bot auth is disabled by default and accepts only the configured issuer, ES384 owner signature, valid lifetime
  and audience, unused token ID, valid UUID/name, and client-public-key binding.
- BDS is downloaded by Endstone's normal bootstrap and is never bundled here.

These settings preserve an achievement-compatible configuration and world state in the validated baseline. The recorded
M0 gate and the later M2 Windows-client session each observed an actual Xbox achievement unlock from a normally
authenticated Bedrock client against historical patched package `0.11.11+endbot.1`, and the `0.11.13+endbot.1` gate
observed one in a session that used operator commands. The `0.11.15+endbot.1` gate observed the Xbox achievement
Body Guard on an instance updated from 0.4.0, and the `0.11.16+endbot.1` gate observed Sticky Situation. The
`0.11.17+endbot.1` gate observed Top of the World on an instance updated from 0.8.0, in a session that used operator
`/give`, and the current `0.11.18+endbot.1` gate observed Dry Spell on an instance updated from 0.9.0, in a session with
items given from the server console (see `docs/COMPATIBILITY.md`).
See [achievement validation](docs/ACHIEVEMENTS.md) for the exact scope and caveats.

## Compatibility

| Component | Pinned baseline |
| --- | --- |
| Endstone | `v0.11.18` / `d90d27a2add4991c5fd24c6440bf80f3bedc92e5` |
| Patched Endstone package | `0.11.18+endbot.1` |
| BDS | `1.26.71.1` (Windows build `54583804` and Linux build `54583820` confirmed in startup logs) |
| Bedrock protocol | `2259` |

`endstone.lock` is authoritative. A green build alone does not establish support for another pair.

## Architecture

Endbot keeps the Endstone delta small and reproducible:

```text
pinned official Endstone + patches/endstone series -> disposable patched checkout
                                                      -> modified Endstone build

Endbot plugin  -> commands, human authorization, BDS observation and teleport
       | authenticated JSON request/response on loopback
Endbot runtime -> profiles, local identity, NetherNet sessions, reconnect and inputs
```

The core patch is necessary because BDS rejects an accountless login inside its login-validation path before a normal
plugin can authorize it. All non-local and invalid candidates continue through the original Microsoft validator.
Ordinary bot behavior belongs outside this patch.

Bots have one hidden immutable UUID for persistence and one unique user-visible Minecraft name as their command handle.
There is no second user-visible “Bot ID” and no hidden command-selection state.

## Prepare and test

Requirements for the foundation tests are Python 3.12+, Node.js 24+, and Git. From a fresh clone:

```bash
python3 scripts/prepare_endstone.py
PYTHONPATH=plugin/endbot/src:core/src python3 -m unittest discover -s plugin/endbot/tests -v
python3 -m unittest discover -s tests -v
npm test --prefix runtime
python3 scripts/check_portability.py
```

The first command verifies `v0.11.18` resolves to the exact locked commit, keeps a bare upstream cache under `.cache/`,
clones a disposable tree to `build/endstone-patched`, applies the ordered patch series with `git am`, and tags that
patched commit with the locked Endbot-local package version. It refuses to overwrite an existing output directory. To
reuse a populated cache without network access, choose a new output and add `--offline`.

To build and run all patched upstream tests on Linux with the same Python tools as CI, use Python 3.12:

```bash
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -c packaging/python-constraints.txt build cibuildwheel conan hatchling ninja uv
cd build/endstone-patched
conan install . --build=missing -pr:h ../../scripts/endstone-conan.profile
. build/RelWithDebInfo/generators/conanbuild.sh
cmake --preset conan-relwithdebinfo -DENDSTONE_GENERATE_STUBS=OFF
cmake --build --preset conan-relwithdebinfo
ctest --preset conan-relwithdebinfo --output-on-failure
```

Endstone's Linux build requires its documented Clang/libc++ toolchain. CI installs and tests that toolchain explicitly;
the repaired wheel command additionally requires Docker.
After the build, `python3 scripts/build_endstone_wheel.py` runs the pinned checkout's cibuildwheel configuration. Its
manylinux container invokes Endstone's `auditwheel` repair command, and only the repaired wheel is written under
`dist/endstone/`. CI inspects its ELF dependencies/loader paths and imports it in a clean Linux image.

Build the shared core and plugin wheels with `python -m build --no-isolation --wheel core` and
`python -m build --no-isolation --wheel plugin/endbot`; install them together with the repaired patched
Endstone wheel. The plugin requires the exact Endbot-local package version, so pip cannot satisfy it with the official
unpatched `0.11.18` wheel, and it requires the matching `endbot-core` wheel from the same build. The plugin registers the `/bot` tree, including the original `/bot ping`, and uses
`endbot.command.control`. The permission defaults to false and is granted to authenticated controllers through
bootstrap enrollment or persistent console-managed policy. `endbot controllers add|remove|list` changes access while
BDS runs; revocation overrides legacy UUID/XUID allowlists. It does not grant operator or vanilla command rights. See
[commands and operation](docs/COMMANDS.md).

Install runtime dependencies and create an operator-owned configuration outside source control:

```bash
npm ci --prefix runtime
cp runtime/endbot-runtime.example.json endbot-runtime.json
node runtime/src/cli.js --config endbot-runtime.json
```

The runtime creates its control token and owner key on first start. endbotd (`python -m endbotd --config
endbotd.toml`, from `core/`) drives the runtime with that token and accepts the plugin's link with its own
`endbotd.token`; configure patched Endstone with the exported owner public key. Managed instances generate all of
this on `endbot start`. All control traffic is bound to
loopback; remote binds are rejected. Paths in the example are resolved relative to the copied configuration file.

Before starting a server, run the scoped property check:

```bash
python3 scripts/preflight.py /path/to/server.properties --acknowledge-world-state-unverified
```

The acknowledgement names the check's boundary; it does not certify world history or Xbox achievement behavior.

## Documentation

The [documentation index](docs/README.md) lists every document by reader:

- **Players** who control Bots: [getting started](docs/GETTING_STARTED.md), [commands](docs/COMMANDS.md),
  [Groups](docs/GROUPS.md), the [scripting tutorial](docs/SCRIPTING_TUTORIAL.md) and [reference](docs/SCRIPTING.md).
  日本語のプレイヤー向けガイドは [docs/ja](docs/ja/README.md) にあります。
- **Operators** who run a server: [install](docs/INSTALL.md), [operations](docs/OPERATIONS.md),
  [deploying the web](docs/WEB_DEPLOY.md), [security](docs/SECURITY.md) and
  [compatibility](docs/COMPATIBILITY.md).
- **Developers**: [architecture](docs/ARCHITECTURE.md), [product direction](docs/DIRECTION.md) and the design
  documents.

Open work and known issues are [GitHub issues](https://github.com/amatouhake/endbot/issues/). [Third-party notices](THIRD_PARTY_NOTICES.md).

## Contributing

Read [AGENTS.md](AGENTS.md), keep the auth patch narrow, add tests with each behavior change, and run both fast test
suites plus the patch preparation check. Do not commit secrets, BDS binaries, generated worlds, or machine-local paths.
The project is licensed under Apache-2.0.
