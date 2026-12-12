# Native Windows development and live smoke

This is a development and manual-smoke workflow for running the whole pinned baseline on one Windows machine:

```text
Minecraft for Windows  <->  native Windows patched Endstone + official BDS  <->  native Windows Endbot plugin/runtime
```

It exists so that WSL-hosted behavior (which needs `hostAddressLoopback` networking) can be A/B-tested against a
loopback-only native topology. It is not a release or packaging path, it does not change the pinned Endstone/BDS pair,
and every safety invariant in the README applies unchanged: `online-mode=true`, `allow-cheats=false`, no experiments,
Beta APIs, GameTest, or required packs, the normal Microsoft/Xbox path for people, and local bot auth disabled unless
the operator enables it with the runtime-generated owner public key. The transport is `nethernet`: BDS 1.26.60 refuses players on RakNet, so the earlier RakNet path and its
[validation record](https://github.com/amatouhake/endbot/blob/a02eaf7c63dbeba08c5e6c7ca638a8f3eab70926/docs/RAKNET_VALIDATION.md) are history (`scripts/preflight.py` does not check the transport).

Native Windows hosting of the runtime and server was designed for but was not part of the recorded M2 validation; see
[`COMPATIBILITY.md`](COMPATIBILITY.md).

Current status after PR #4: native Windows hosting has additionally been live-smoked successfully (patched Endstone
`0.11.11+endbot.2`, official Windows BDS `1.26.51.1` build `51061361`, protocol `2193`, Alice local Bot alongside a
normal Microsoft/Xbox human client). Linux nevertheless remains the CI/release-artifact baseline, and the PR #4 smoke
added no new Xbox-achievement observation for `+endbot.2`. The current package is `0.11.16+endbot.1` on upstream
`v0.11.16` with BDS `1.26.65.1` (Windows build `53624742`); its compatibility state is recorded in
[`COMPATIBILITY.md`](COMPATIBILITY.md).

## Prerequisites

The pinned Endstone builds on Windows with its own supported toolchain, declared in `.conan2/profiles/default` of the
prepared tree: MSVC as the Conan compiler setting, `clang-cl` as the C/C++ compiler executable, `lld-link`, Ninja, and
MSVC `cl` only for `sentry-native`. Precisely:

| Requirement | Where it comes from |
| --- | --- |
| Visual Studio 2022 "Desktop development with C++" (MSVC v143, Windows 10/11 SDK) | Visual Studio Installer |
| `clang-cl` and `lld-link`, LLVM 18+ | Visual Studio Installer component `Microsoft.VisualStudio.Component.VC.Llvm.Clang` ("C++ Clang Compiler for Windows"; VS 17.14 ships LLVM 19). `Microsoft.VisualStudio.Component.VC.Llvm.ClangToolset` is optional. |
| CMake 3.29+, Ninja, Conan 2+ | Install the pinned tools inside the project `.venv` as shown below. |
| Python 3.12 (matches CI; python.org build, not the Microsoft Store build) | python.org |
| Node.js 24+ and Git | nodejs.org, Git for Windows |

`scripts/check_windows_toolchain.py` reports each item as `ok`, `not-on-PATH`, `too-old`, or `missing` with the exact
remedy, and never installs anything. `cl`, `clang-cl`, and `lld-link` are on `PATH` only inside a Visual Studio
"x64 Native Tools" developer prompt, so run the build steps from the Start-menu "x64 Native Tools Command Prompt for
VS 2022" or "Developer PowerShell for VS 2022" shortcut. (Invoking `Launch-VsDevShell.ps1` directly from a plain
PowerShell prints a benign `vswhere.exe` not-found message on some installations but still puts `cl` on `PATH`.)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -c packaging/python-constraints.txt build hatchling packaging ruff cmake ninja conan
python -m pip install -c packaging/python-constraints.txt --no-build-isolation "./core[web]" ./cli/endbot
python scripts\check_windows_toolchain.py
```

Do not run `conan profile detect`; the prepared tree ships its own Jinja profile and the PEP 517 backend uses it.

## Fast tests

These run unmodified on Windows:

```powershell
python scripts\check_portability.py
ruff check scripts tests plugin\endbot cli\endbot core
python -m unittest discover -s tests -v
$env:PYTHONPATH = "plugin\endbot\src;core\src"
python -m unittest discover -s plugin\endbot\tests -v
Remove-Item Env:PYTHONPATH
python -m build --wheel --outdir dist\core core --no-isolation
python -m build --wheel --outdir dist\plugin plugin\endbot --no-isolation
npm ci --prefix runtime --allow-remote=root
npm run check --prefix runtime
npm test --prefix runtime
```

`--allow-remote=root` is an npm 12 policy opt-in, not a Windows requirement: npm 12 refuses tarball URL dependencies
by default, and `root` permits only the URLs already written in `runtime/package.json` (the pinned
`prismarine-xbox-services` source tarball, which is not on the npm registry). Pass the flag on the npm 12 command line
only; no tracked `.npmrc` change is needed. NetherNet uses pure JavaScript (`werift`). Bundle assembly still checks that the `raknet-native` addon
`bedrock-protocol` loads for its ping fallback, both before and after dependency pruning.

## Prepare and build patched Endstone

```powershell
python scripts\prepare_endstone.py
```

This creates `build\endstone-patched` exactly as on Linux (bare cache under `.cache\`, `git am` of the patch series,
local tag `v0.11.16+endbot.1`). The script refuses to overwrite an existing output directory; to start over, run
`Remove-Item -Recurse -Force build\endstone-patched` first (the tree also accumulates a project-local Conan cache
under its ignored `.conan2\` entries, which `git -C build\endstone-patched clean -fdX` resets on its own). Then,
from a Visual Studio x64 developer prompt with `.venv` active:

```powershell
cd build\endstone-patched
python -m pip install -U . -C build-dir=./build
```

This is upstream's supported source install: the `conan-py-build` backend runs Conan with the shipped profile, builds
with Ninja/clang-cl, and installs the `endstone` package into the active environment. `build-dir` keeps the C++ build
tree inside the (git-ignored) `build\` directory of the prepared checkout so reinstalls are incremental. The first
build downloads and compiles Conan dependencies and takes a long time.

Verify the Endbot-local package contract before going further:

```powershell
python -c "import importlib.metadata as m, endstone; print(m.version('endstone'), endstone.__minecraft_version__)"
```

Expected: `0.11.16+endbot.1 26.65` (Endstone reports the Minecraft version without the leading `1.`; its bootstrap
prepends it, so this is BDS `1.26.65.x`). The prepared tree carries the local tag `v0.11.16+endbot.1` on the patched
commit (see `git -C build\endstone-patched tag --points-at HEAD`), which the build backend reads for the package
version. Do not install the official `endstone==0.11.16` wheel into this
environment; the plugin's exact pin exists to prevent running against an unpatched server.

## Install the plugin

With the same `.venv` active, from the repository root:

```powershell
python -m pip install -U plugin\endbot
python -c "import importlib.metadata as m; print(m.entry_points(group='endstone'))"
```

The `endstone` entry-point group must list `endbot = endstone_endbot.plugin:EndbotPlugin`. Endstone discovers
installed entry points itself; nothing needs to be copied into the server's `plugins\` folder.

## Run the runtime

Keep the configuration and its generated secrets outside the repository, for example in `C:\endbot-local`:

```powershell
New-Item -ItemType Directory C:\endbot-local
Copy-Item runtime\endbot-runtime.example.json C:\endbot-local\endbot-runtime.json
node runtime\src\cli.js --config C:\endbot-local\endbot-runtime.json
```

Relative paths in the file resolve against the file's own directory, so the example creates
`C:\endbot-local\secrets\control.token`, `owner-private.pem`, `owner-public.pem`, and `data\profiles\`. On Windows
the runtime relies on the user profile's NTFS ACLs instead of POSIX `0600` modes; keep the directory under the
operator's own profile. The runtime prints `{"event":"endbot_runtime_ready","host":"127.0.0.1","port":19142}` when
the loopback control socket is listening. A non-loopback `controlHost` is rejected at startup and must stay that way.

Start BDS before spawning a Bot. Observed on Windows, and not believed to be Windows-specific: a spawn issued while
BDS is unreachable stays `connecting`, a later `despawn` fails with `Timed out waiting for the Bedrock session to
close`, the profile is retained in `failed` state, and `despawn`/`forget` do not clear it. Restart the runtime with
BDS reachable before retrying.

## Start native BDS/Endstone

From a plain PowerShell with `.venv` active (no developer prompt is needed at run time):

```powershell
New-Item -ItemType Directory C:\endbot-local\server
endstone -s C:\endbot-local\server
```

Endstone's normal bootstrap downloads the official BDS that matches its pinned Minecraft version (`1.26.52`, BDS
`1.26.52.3` build `51798905` on Windows, protocol `2193`) into the server folder after confirmation; never copy a BDS binary into
the repository. (The Linux compatibility baseline records build `51061372` for the same release; see the
per-platform distinction below.) On Windows the bootstrap also runs `CheckNetIsolation LoopbackExempt -a` for the Minecraft for
Windows app SID through a UAC prompt so the same-machine client can reach a loopback server; if you decline, run that
command yourself from an elevated prompt, otherwise the client will not see the local server.

Stop the server after the first start, then configure:

1. `server.properties`: keep `online-mode=true` and `allow-cheats=false`, and set `transport=nethernet`
   (BDS 1.26.60 refuses players on RakNet).
   With the operator CLI, select `[server] transport` in `endbot.toml` instead of editing generated JSON.
   Do not enable experiments or packs. Check safety
   with `python scripts\preflight.py C:\endbot-local\server\server.properties --acknowledge-world-state-unverified`
   (`preflight` is safety-only; matching transport is checked separately by `endbot doctor`).
   BDS `1.26.52` ships `allow-list=true`. It applies to humans only: a Bot accepted by the local-bot trust path joins
   without an `allowlist.json` entry (see `docs/OPERATIONS.md`, "Local Bots and the BDS allow-list"). Add every human tester to `allowlist.json`, or set
   `allow-list=false` on a local smoke server (it is an access list, not an authentication or achievement invariant). Leave `server-udp-ports` unset: delete the shipped `server-udp-ports=19132` line (or leave it
   commented) and do not replace it with a range. Since upstream Endstone `v0.11.12`, Endstone no longer writes
   `server-udp-ports` on NetherNet servers, and the server shares a single UDP port (the signaling port) across
   sessions instead of allocating one port per client from that window. A bare single-port value narrows Bedrock's
   UDP allocation window so every session must bind the same port while each one asks for its own socket; that is
   what previously limited a NetherNet server to one client (second client got an SDP answer with no ICE candidates
   and the game reported `Kelp` / `InitialConnection-32` before any `Player connected:` line). The old
   `server-udp-ports=20000-20100` range workaround is unnecessary on this baseline and must not be applied: leaving
   the property unset lets Bedrock pick its own window again, and the second-connection regression check below
   verifies the fix rather than depending on the old accidental single-port configuration.
2. `endstone.toml`: set the `[local-bot-auth]` table from `config\endstone.local-auth.example.toml`, `enabled = true`,
   and `public-key-file` pointing at the runtime's `owner-public.pem` (copy it next to `endstone.toml` or use an
   absolute path). Only the public key is ever configured in Endstone. The `[network]` table now also carries
   `stun-servers` (default `stun:stun.l.google.com:19302`); Endstone's config migration adds it to an existing
   `endstone.toml` on upgrade. It is only used with `transport=nethernet` behind NAT so clients learn the server's
   public address, and loopback smoke needs no change there.
3. endbotd: write an `endbotd.toml` (`[link]` port and `token-file`, `[runtime]` port 19142 and the runtime's
   `control.token`, `[plugin] data-folder` = `plugins\endbot`) and an `endbotd.token` of at least 32 random
   characters, and point `plugins\endbot\config.toml` `[endbotd]` at the same port and token file. Add the human
   tester's UUID or decimal XUID to one `[authorization]` allowlist in `endbotd.toml`; do not make the tester an
   operator. To capture the XUID, let the tester join once and read `Player connected: <name>, xuid: <xuid>` from the
   server log; endbotd reads its allowlist at start, so restart it after editing. Start it with
   `python -m endbotd --config endbotd.toml` before the server.

Restart the server. The log shows the Endbot plugin enabling, and `Local bot authentication is enabled for issuer
'endbot://local-bot'` on the first login attempt. The runtime must be running before any `/bot <name> spawn`.

BDS generates a new NetherNet DTLS identity on every start. The runtime does not pin it (see [SECURITY.md](SECURITY.md#runtime--bds-connection)), so
Bots resume after a BDS restart without manual steps; an old `bds-nethernet.pin` from rc.1 can be deleted.

The Windows package of BDS `1.26.52.3` reports `Build ID: 51798905`; the Linux package of the same release, which the
compatibility baseline records, reports `51798919` (previously `51061361` / `51061372` for `1.26.51.1`). Both were
downloaded through Endstone's pinned metadata with integrity checks, so the difference is per-platform packaging rather
than a different Minecraft version.

`endbot.command.control` is attached only to allowlisted players, so the server console cannot run `/bot` (BDS answers
`Incorrect permission level for command: bot`). To confirm an accountless join before a human tests, drive the runtime
directly over its loopback control socket with the plugin's own client, for example
`RuntimeControlClient("127.0.0.1", 19142, Path(r"C:\endbot-local\secrets\control.token")).request("spawn", name="Alice")`
from `endbot_core.control`; the server log must then show `Accepted local bot 'Alice' (...)`, `Player Spawned:
Alice xuid:` with an empty XUID, and vanilla `list` counts the Bot. This bypasses only the command layer and spawn
placement, not the login path.

## Reusable sandbox BDS for repeated runs

Windows Firewall records its allow/block decision per executable path. A fresh BDS directory per validation run
therefore raises a new "Minecraft" firewall prompt every time (and a new loopback-exemption UAC prompt per download).
Keep one sandbox directory instead, for example under `%USERPROFILE%\endbot-dev\sandbox\server`:

```powershell
python scripts\raknet_spike.py --server-dir $env:USERPROFILE\endbot-dev\sandbox\server --output build\raknet-spike-1
```

`--server-dir` acquires the locked BDS through Endstone on first use, or again in the same path when the lock moves to
another version. Before every run it deletes what earlier runs created (worlds, plugin data, Endstone config, logs) and
restores pristine `server.properties`, `allowlist.json` and `permissions.json`. Run artifacts, keys and the report
still go to the fresh `--output`. Only a directory created this way (it carries `.endbot-sandbox`) is reset; any other
non-empty directory is refused, and one `raknet_spike.py --server-dir` run may hold a sandbox at a time (the
lock covers that run; `scripts/sandbox_server.py` itself only holds it while it resets). For a manual session, prepare or reset the
same directory with `python scripts\sandbox_server.py <dir>`, then configure and start it as above. Never point it at
an operator instance or a world that matters. RakNet Bots and a same-machine client use loopback, which Windows
Firewall does not filter.

## Manual smoke

Join from Minecraft for Windows through normal Microsoft/Xbox sign-in and run, in order:

```text
/bot
/bot ping
/bot Alice spawn
/bot Alice status
/bot Alice jump
/bot Alice move forward
/bot Alice attack
/bot Alice interact <x> <y> <z> <face>
/bot Alice stop
/bot Alice despawn
```

`/bot ping` proves plugin-to-runtime loopback control; `spawn` proves the accountless local-bot login through the
patched validator, which the server log reports as `Accepted local bot 'Alice' (...) from issuer
'endbot://local-bot'`. Record the human jump behavior here before comparing with the WSL topology. A native smoke
that does not reproduce the previously observed WSL jump anomaly establishes only that this topology did not
reproduce it; it is not a root-cause finding for the WSL behavior.

## Command parser smoke (real BDS required)

Repository unit tests prove the Python parser and the declaration coverage model, but they cannot execute the
closed-source BDS overload matcher. After any change to `COMMAND_USAGES`, run each of these on the pinned
native BDS build and confirm it reaches the Python layer (a Bot response or an `Endbot:` usage message, never a
Bedrock syntax error):

```text
/bot
/bot ping
/bot menu
/bot help
/bot help 2
/bot help 3
/bot help move
/bot help teleport
/bot help dance
/bot Alice spawn
/bot Alice status
/bot Alice menu
/bot Alice move forward
/bot Alice tp me
/bot Alice tp 100 64 -20 facing Steve
/bot Alice look at 1 64 2
/bot Alice attack interval 20
/bot Alice use for 40
/bot Alice use hold 30 interval 40 for 200
/bot Alice jump interval 20 for 100
/bot Alice move forward for 40
/bot Alice destroy for 200
/bot Alice destroy count 64
/bot Alice interact 1 64 2 up
/bot Alice hotbar 9
/bot Alice inventory
/bot #miners inventory
/bot #miners[1] inventory
/bot Alice radius
/bot Alice radius 12
/bot Alice radius default
/bot Alice drop stack
/bot Alice stop
/bot Alice despawn
```

Native autocomplete on this baseline stays degraded by design: generic string/message overloads remain visible
and dominate filtering, so operation and direction suggestions do not narrow cleanly. Confirm execution for
every line above; record any completion change as evidence for the deferred redesign, not as a reason to remove
a parseability overload.

## Live scripting and Group probes

In the pinned Python environment with the runtime dependencies present, build the native runner, then run from the
repository root:

```text
node runner/build.mjs
python scripts/raknet_spike.py --scripting --server-dir build/scripting-sandbox --output build/scripting-live-1
```

Use a new ignored output directory each time. `--server-dir` is the existing disposable sandbox mechanism;
it resets the sandbox world. The probe enables `[scripting]` only in that generated instance config and uses
the locally built `runner/.build/native/bin/endbot-luau-runner[.exe]` and matching `api.luau`. Missing/stale builds
fail with the build command. No server settings are weakened. Omit `--scripting` to retain the default config.

The fixture installs only into the output's plugin copy, prepares a flat Survival arena through the SDK, and saves
scripts through the same guarded command path as a player. Position evidence comes from BDS `player.location`, never
from runtime prediction. `report.json` and `scripting-results.json` in the output directory hold the evidence; they
stay out of the repository.

The Group probe is `python scripts/raknet_spike.py --groups --output build/<fresh-directory>`.

## Cleanup and shutdown

Stop the client first, then despawn any Bot (`/bot Alice despawn`), stop the runtime with `Ctrl+C`, and stop BDS
with `stop` in its console. Leave the downloaded server, world, generated secrets, runtime profiles, and saved
NetherNet pin under the outside-the-repository directory (for example `C:\endbot-local`) or delete that directory
when the smoke machine no longer needs it. Never copy BDS binaries, worlds, secrets, pins, or
machine-specific addresses or identifiers into the repository. The prepared `build\endstone-patched` tree and the
project-local `.venv\`, `build\`, `dist\`, and `node_modules\` directories are git-ignored build state.

This guide does not publish Windows release artifacts and does not change the pinned compatibility pair in
`endstone.lock`: Linux remains the CI/release-artifact baseline even though native Windows hosting has been
live-smoked successfully after PR #4 (see [`COMPATIBILITY.md`](COMPATIBILITY.md#compatibility-change-gate)), and the Windows build-ID distinction above is
per-platform packaging, not a new baseline. The post-PR-#4 Windows smoke added no new Xbox-achievement observation
for `+endbot.2`; the current `0.11.16+endbot.1` gate is recorded in `COMPATIBILITY.md`.
