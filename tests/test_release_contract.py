from __future__ import annotations

import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import tomllib
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parents[1]

CACHE_MISS_GUARD = "steps.endstone-wheel-cache.outputs.cache-hit != 'true'"


def _step_block(workflow: str, marker: str) -> str:
    start = workflow.index(marker)
    end = workflow.find("\n      - ", start + len(marker))
    return workflow[start:] if end == -1 else workflow[start:end]


def _hashfiles_segments(workflow: str) -> list[str]:
    return re.findall(r"hashFiles\((.*?)\)", workflow, flags=re.DOTALL)


class ReleaseWheelContractTests(unittest.TestCase):
    def test_every_package_install_run_passes_the_core_wheel(self) -> None:
        # The installer refuses to run without all three wheel directories, so
        # a missing flag only shows up late in a release candidate.
        for name in ("ci.yml", "full-validation.yml", "release-candidate.yml"):
            workflow = (ROOT / ".github/workflows" / name).read_text(encoding="utf-8")
            for match in re.finditer(r"python scripts/test_package_install\.py(.*?)(?:\n\s*\n|\Z)", workflow, re.DOTALL):
                with self.subTest(workflow=name, offset=match.start()):
                    self.assertIn("--core-wheel-dir", match.group(1))

    def test_manifest_separates_current_artifact_from_historical_evidence(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "compatibility-manifest.json"
            completed = subprocess.run(
                (sys.executable, "scripts/generate_compatibility_manifest.py", str(output)),
                cwd=ROOT,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            manifest = json.loads(output.read_text(encoding="utf-8"))
            lock = json.loads((ROOT / "endstone.lock").read_text(encoding="utf-8"))

            # 1. Generated manifest contains current package version from lock.
            self.assertEqual(
                manifest["endstone"]["package_version"], lock["endstone"]["package_version"]
            )
            self.assertEqual(manifest["schema_version"], 2)

            # 2. Current artifact does NOT claim M0/M2 human achievement observation.
            safety = manifest["tested_safety_conditions"]
            self.assertFalse(safety["actual_xbox_achievement_unlock_observed"])
            self.assertFalse(safety["m2_actual_xbox_achievement_unlock_observed"])
            self.assertEqual(safety["actual_xbox_achievement_unlock_scope"], "m0_bot_ping")
            self.assertEqual(
                safety["m2_actual_xbox_achievement_unlock_scope"],
                "representative_m2_controls",
            )

            # 3-4. Historical evidence is explicitly associated with .1.
            historical = manifest["historical_validation"]
            self.assertEqual(
                historical["patched_endstone_package_version"], "0.11.11+endbot.1"
            )
            self.assertNotEqual(
                historical["patched_endstone_package_version"],
                manifest["endstone"]["package_version"],
            )
            self.assertTrue(historical["m0"]["observed"])
            self.assertEqual(historical["m0"]["scope"], "m0_bot_ping")
            self.assertTrue(historical["m2"]["observed"])
            self.assertEqual(historical["m2"]["scope"], "representative_m2_controls")

            # 5. Recorded M0 Endbot revision is included where the repo has it.
            self.assertEqual(
                historical["m0"]["endbot_revision"],
                "f509ac4e8677d9bc870b341f001b8e42f512df97",
            )

            # 6. Schema validates the generated representation (manual const checks,
            # no new validator dependency).
            schema = json.loads(
                (ROOT / "release/compatibility-manifest.schema.json").read_text(encoding="utf-8")
            )
            self.assertEqual(schema["properties"]["schema_version"]["const"], 2)
            self.assertEqual(manifest["schema_version"], schema["properties"]["schema_version"]["const"])
            safety_schema = schema["properties"]["tested_safety_conditions"]
            self.assertIn("m2_actual_xbox_achievement_unlock_scope", safety_schema["required"])
            self.assertEqual(
                safety_schema["properties"]["actual_xbox_achievement_unlock_observed"]["const"],
                False,
            )
            self.assertEqual(
                safety_schema["properties"]["m2_actual_xbox_achievement_unlock_observed"]["const"],
                False,
            )
            self.assertEqual(
                safety_schema["properties"]["m2_actual_xbox_achievement_unlock_scope"]["const"],
                manifest["tested_safety_conditions"]["m2_actual_xbox_achievement_unlock_scope"],
            )
            historical_schema = schema["properties"]["historical_validation"]
            self.assertIn("patched_endstone_package_version", historical_schema["required"])
            self.assertEqual(
                historical_schema["properties"]["patched_endstone_package_version"]["const"],
                historical["patched_endstone_package_version"],
            )
            self.assertEqual(
                historical_schema["properties"]["m0"]["properties"]["endbot_revision"]["const"],
                historical["m0"]["endbot_revision"],
            )
            self.assertEqual(
                historical_schema["properties"]["m2"]["properties"]["scope"]["const"],
                historical["m2"]["scope"],
            )

    def test_release_candidate_repairs_and_inspects_endstone_wheel(self) -> None:
        workflow = (ROOT / ".github/workflows/release-candidate.yml").read_text(encoding="utf-8")
        self.assertIn("python scripts/build_endstone_wheel.py", workflow)
        self.assertIn("python scripts/inspect_linux_wheel.py", workflow)
        self.assertIn("--output-dir dist", workflow)
        self.assertNotIn("python -m build --wheel --outdir dist build/endstone-patched", workflow)

        builder = (ROOT / "scripts/build_endstone_wheel.py").read_text(encoding="utf-8")
        self.assertRegex(builder, r'"-m",\s+"cibuildwheel",')
        self.assertIn('"git", "clone", "--quiet", "--local", "--no-hardlinks"', builder)
        self.assertIn("cwd=isolated_source", builder)
        self.assertNotIn('"-m", "build"', builder)

    def test_every_endstone_build_pins_transitive_conan_requirements(self) -> None:
        profile = (ROOT / "scripts/endstone-conan.profile").read_text(encoding="utf-8")
        self.assertIn("include(default)", profile)
        pins = dict(
            re.findall(r"(?m)^([a-z0-9_]+)/\*: \1/([0-9.]+#[0-9a-f]{32})$", profile.split("[replace_requires]", 1)[1])
        )
        # Every host requirement that upstream recipes leave as a range, pinned with its recipe revision.
        self.assertEqual(set(pins), {"zlib", "zstd", "libdwarf", "xz_utils", "libunwind", "libcurl"})
        self.assertTrue(pins["zlib"].startswith("1.3.2#"))
        builder = (ROOT / "scripts/build_endstone_wheel.py").read_text(encoding="utf-8")
        self.assertIn('"scripts" / "endstone-conan.profile"', builder)
        self.assertIn("host-profile={ISOLATED_PROFILE_NAME}", builder)
        for name in ("release-candidate.yml", "full-validation.yml"):
            workflow = (ROOT / ".github/workflows" / name).read_text(encoding="utf-8")
            installs = re.findall(r"conan install [^\n]*", workflow)
            self.assertTrue(installs, name)
            for install in installs:
                self.assertIn("-pr:h ../../scripts/endstone-conan.profile", install, name)

    def test_full_validation_uses_repaired_wheel_for_paired_install(self) -> None:
        workflow = (ROOT / ".github/workflows/full-validation.yml").read_text(encoding="utf-8")
        build = workflow.index("python scripts/build_endstone_wheel.py")
        inspect = workflow.index("python scripts/inspect_linux_wheel.py", build)
        install = workflow.index("python scripts/test_package_install.py", inspect)
        self.assertLess(build, inspect)
        self.assertLess(inspect, install)

    def test_release_candidate_version_must_match_package_metadata(self) -> None:
        workflow = (ROOT / ".github/workflows/release-candidate.yml").read_text(encoding="utf-8")
        check = workflow.index('python scripts/check_release_version.py "$CANDIDATE_VERSION"')
        manifest = workflow.index("python scripts/generate_compatibility_manifest.py", check)
        self.assertLess(check, manifest)

        runtime_version = json.loads((ROOT / "runtime/package.json").read_text(encoding="utf-8"))["version"]
        plugin_version = tomllib.loads(
            (ROOT / "plugin/endbot/pyproject.toml").read_text(encoding="utf-8")
        )["project"]["version"]
        cli_version = tomllib.loads((ROOT / "cli/endbot/pyproject.toml").read_text(encoding="utf-8"))[
            "project"
        ]["version"]
        core_version = tomllib.loads(
            (ROOT / "core/pyproject.toml").read_text(encoding="utf-8")
        )["project"]["version"]
        # The tracked runtime, plugin, core, and CLI versions name the same
        # release (npm spelling such as 0.1.0-rc.2, PEP 440 spelling such as
        # 0.1.0rc2), so the release-candidate workflow input matches all
        # package metadata files.
        from packaging.version import Version

        self.assertEqual(Version(runtime_version), Version(plugin_version))
        self.assertEqual(Version(runtime_version), Version(cli_version))
        self.assertEqual(Version(runtime_version), Version(core_version))
        self.assertEqual(plugin_version, str(Version(plugin_version)), "Python versions use normalized PEP 440")

        accepted = subprocess.run(
            (sys.executable, "scripts/check_release_version.py", runtime_version),
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(accepted.returncode, 0, accepted.stderr)

        rejected = subprocess.run(
            (sys.executable, "scripts/check_release_version.py", "9.9.9-rc1"),
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("does not match runtime package version", rejected.stderr)


class SupplyChainContractTests(unittest.TestCase):
    def test_third_party_actions_images_and_installers_are_pinned(self):
        """Tags and `latest` can move; a full commit SHA, an image digest and a checksum cannot."""
        for path in sorted((ROOT / ".github/workflows").glob("*.yml")):
            text = path.read_text(encoding="utf-8")
            for line in text.splitlines():
                if "uses:" in line and "./.github/" not in line:
                    with self.subTest(workflow=path.name, line=line.strip()):
                        self.assertRegex(line, r"uses: [\w.-]+/[\w./-]+@[0-9a-f]{40} # v\S+$")
                if "python:3.12-slim-bookworm" in line:
                    with self.subTest(workflow=path.name, image=line.strip()):
                        self.assertRegex(line, r"@sha256:[0-9a-f]{64}$")
            if "llvm.sh" in text:
                with self.subTest(workflow=path.name, installer="llvm.sh"):
                    self.assertRegex(text, r'echo "[0-9a-f]{64}  llvm.sh" \| sha256sum -c -\n\s+chmod \+x llvm.sh')


class CICacheContractTests(unittest.TestCase):
    def test_fast_ci_skips_endstone_preparation_but_keeps_coverage(self) -> None:
        workflow = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        self.assertNotIn("prepare_endstone", workflow)
        self.assertNotIn("scripts/prepare_endstone.py", workflow)
        for required in (
            "python scripts/check_portability.py",
            "ruff check scripts tests plugin/endbot",
            "python -m unittest discover -s tests",
            "python -m unittest discover -s plugin/endbot/tests",
            "python -m build --wheel --outdir dist/plugin",
            "npm ci --prefix runtime",
            "npm run check --prefix runtime",
            "npm test --prefix runtime",
        ):
            self.assertIn(required, workflow)
        self.assertIn("cache: npm", workflow)
        self.assertIn("runtime/package-lock.json", workflow)
        self.assertNotIn("node_modules", workflow)

    def test_full_validation_restores_cache_before_heavy_setup(self) -> None:
        workflow = (ROOT / ".github/workflows/full-validation.yml").read_text(encoding="utf-8")
        checkout = workflow.index("actions/checkout")
        restore = workflow.index("actions/cache/restore")
        llvm = workflow.index("Install LLVM 20")
        prepare = workflow.index("Prepare patched Endstone")
        conan = workflow.index("conan install")
        self.assertLess(checkout, restore)
        self.assertLess(restore, llvm)
        self.assertLess(restore, prepare)
        self.assertLess(restore, conan)
        self.assertIn("dist/endstone", workflow)

    def test_endstone_cache_uses_exact_matching(self) -> None:
        workflow = (ROOT / ".github/workflows/full-validation.yml").read_text(encoding="utf-8")
        self.assertIn("actions/cache/restore@55cc8345863c7cc4c66a329aec7e433d2d1c52a9 # v6", workflow)
        self.assertIn("actions/cache/save@55cc8345863c7cc4c66a329aec7e433d2d1c52a9 # v6", workflow)
        # The wheel cache must never fall back to another key; build
        # accelerators (Conan, ccache) may, because they never replace a build.
        for marker in ("Restore validated Endstone wheel", "Save validated Endstone wheel"):
            with self.subTest(step=marker):
                self.assertNotIn("restore-keys", _step_block(workflow, marker))
        self.assertNotIn("github.sha", workflow)
        for identifier in (
            "endstone-wheel-v1",
            "linux-x64",
            "cpy312",
            "llvm20",
            "cibw3.4.1",
        ):
            self.assertIn(identifier, workflow)
        segments = _hashfiles_segments(workflow)
        self.assertTrue(segments)
        fingerprinted = " ".join(segments)
        for required_input in (
            "endstone.lock",
            "patches/endstone/**",
            "scripts/prepare_endstone.py",
            "scripts/build_endstone_wheel.py",
            "scripts/endstone-conan.profile",
            ".github/workflows/full-validation.yml",
        ):
            self.assertIn(required_input, fingerprinted)
        self.assertNotIn("plugin/endbot", fingerprinted)
        self.assertNotIn("runtime/", fingerprinted)

    def test_expensive_endstone_steps_run_only_on_cache_miss(self) -> None:
        workflow = (ROOT / ".github/workflows/full-validation.yml").read_text(encoding="utf-8")
        for marker in (
            "Install LLVM 20 and libc++",
            "Prepare patched Endstone",
            "Resolve patched Endstone dependencies",
            "Build patched Endstone",
            "Run patched Endstone tests",
            "Build repaired Endstone wheel",
        ):
            with self.subTest(step=marker):
                block = _step_block(workflow, marker)
                self.assertIn("cache-hit", block)
                self.assertIn(CACHE_MISS_GUARD, block)

    def test_build_accelerators_run_on_miss_and_save_only_outside_pull_requests(self) -> None:
        workflow = (ROOT / ".github/workflows/full-validation.yml").read_text(encoding="utf-8")
        for marker in ("Restore Conan package cache", "Restore compiler cache"):
            with self.subTest(step=marker):
                block = _step_block(workflow, marker)
                self.assertIn(CACHE_MISS_GUARD, block)
                self.assertNotIn("dist/endstone", block)
        for marker in ("Trim Conan package cache", "Upload Conan package cache", "Save compiler cache"):
            with self.subTest(step=marker):
                block = _step_block(workflow, marker)
                self.assertIn(CACHE_MISS_GUARD, block)
                self.assertIn("github.event_name != 'pull_request'", block)
                self.assertNotIn("dist/endstone", block)
        self.assertIn("CMAKE_CXX_COMPILER_LAUNCHER=ccache", workflow)

    def test_downstream_gates_run_on_hit_and_miss(self) -> None:
        workflow = (ROOT / ".github/workflows/full-validation.yml").read_text(encoding="utf-8")
        for marker in (
            "Inspect repaired Endstone wheel",
            "Build plugin and test paired installation",
            "Test in a clean Linux consumer without LLVM",
        ):
            with self.subTest(step=marker):
                block = _step_block(workflow, marker)
                self.assertNotIn("cache-hit", block)
        self.assertIn("python scripts/inspect_linux_wheel.py", workflow)
        self.assertIn("python -m build --wheel --outdir dist/plugin", workflow)
        self.assertIn("python scripts/test_package_install.py", workflow)

    def test_cache_save_happens_only_after_validation_on_miss(self) -> None:
        workflow = (ROOT / ".github/workflows/full-validation.yml").read_text(encoding="utf-8")
        inspect = workflow.index("Inspect repaired Endstone wheel")
        paired = workflow.index("Build plugin and test paired installation")
        consumer = workflow.index("Test in a clean Linux consumer without LLVM")
        save = workflow.index("Save validated Endstone wheel")
        self.assertLess(inspect, paired)
        self.assertLess(paired, consumer)
        self.assertLess(consumer, save)
        block = _step_block(workflow, "Save validated Endstone wheel")
        self.assertIn(CACHE_MISS_GUARD, block)
        self.assertIn("dist/endstone", block)
        self.assertIn("endstone-wheel-v1-linux-x64-cpy312-llvm20-cibw3.4.1-", block)

    def test_release_candidate_stays_clean_build(self) -> None:
        workflow = (ROOT / ".github/workflows/release-candidate.yml").read_text(encoding="utf-8")
        self.assertNotIn("actions/cache/restore", workflow)
        self.assertNotIn("actions/cache/save", workflow)
        self.assertNotIn("cache-hit", workflow)
        self.assertNotIn("endstone-wheel-cache", workflow)
        for required in (
            "python scripts/prepare_endstone.py",
            "conan install",
            "cmake --build",
            "ctest --preset",
            "python scripts/build_endstone_wheel.py",
            "python scripts/inspect_linux_wheel.py",
            "python scripts/test_package_install.py",
        ):
            self.assertIn(required, workflow)
        self.assertIn("npm ci --prefix runtime", workflow)


def _load_script(name: str):
    path = ROOT / "scripts" / name
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _release_job_blocks() -> dict[str, str]:
    workflow = (ROOT / ".github/workflows/release-candidate.yml").read_text(encoding="utf-8")
    linux = workflow.split("  linux:", 1)[1].split("  windows:", 1)[0]
    windows, rest = workflow.split("  windows:", 1)[1].split("  e2e:", 1)
    e2e, assemble = rest.split("  assemble:", 1)
    return {"workflow": workflow, "linux": linux, "windows": windows, "e2e": e2e, "assemble": assemble}


class WindowsWheelContractTests(unittest.TestCase):
    def test_release_candidate_builds_both_platforms_then_assembles(self) -> None:
        blocks = _release_job_blocks()
        workflow = blocks["workflow"]
        self.assertIn("needs: [linux, windows, e2e]", blocks["assemble"])
        self.assertIn("runs-on: ubuntu-22.04", blocks["linux"])
        self.assertIn("runs-on: windows-2022", blocks["windows"])
        self.assertIn('python-version: "3.12"', blocks["windows"])
        self.assertIn("--build-selector cp312-win_amd64", blocks["windows"])
        self.assertIn("python scripts/inspect_windows_wheel.py", blocks["windows"])
        self.assertIn("python scripts/test_package_install.py", blocks["windows"])
        self.assertIn("python scripts/prepare_endstone.py", blocks["windows"])
        self.assertIn("python scripts/check_portability.py", blocks["windows"])
        self.assertIn("python -m unittest discover -s tests", blocks["windows"])
        self.assertIn("python -m unittest discover -s plugin/endbot/tests", blocks["windows"])
        # The pure-Python plugin and CLI wheels are built in each platform
        # job from the same commit; assemble publishes exactly one of each,
        # taking the Linux-built pair, so the wheel is never built there.
        self.assertEqual(
            workflow.count("python -m build --wheel --outdir dist/plugin plugin/endbot"), 2
        )
        self.assertEqual(workflow.count("python -m build --wheel --outdir dist/core core"), 2)
        self.assertEqual(workflow.count("python -m build --wheel --outdir dist/cli cli/endbot"), 2)
        self.assertIn(
            "python -m build --wheel --outdir dist/plugin plugin/endbot", blocks["linux"]
        )
        self.assertIn(
            "python -m build --wheel --outdir dist/plugin plugin/endbot", blocks["windows"]
        )
        self.assertNotIn("python -m build", blocks["assemble"])
        self.assertIn("actions/download-artifact@d3f86a106a0bac45b974a628896c90dbdf5c8093 # v4", blocks["assemble"])
        self.assertIn("endstone-linux-wheel", workflow)
        self.assertIn("endstone-windows-wheel", workflow)
        self.assertIn("endbot-${{ inputs.version }}-candidate", blocks["assemble"])

    def test_windows_job_mirrors_upstream_toolchain_without_secrets(self) -> None:
        blocks = _release_job_blocks()
        self.assertIn("ilammy/msvc-dev-cmd@0b201ec74fa43914dc39ae48a89fd1d8cb592756 # v1", blocks["windows"])
        self.assertIn("lukka/get-cmake@fffaaafeea488556c2c12dad60690008bc1caacb # v4.4.2", blocks["windows"])
        constraints = (ROOT / "packaging/python-constraints.txt").read_text(encoding="utf-8")
        self.assertIn("cibuildwheel==3.4.1", constraints.splitlines())
        self.assertRegex(blocks["windows"], r"pip install -c packaging/python-constraints\.txt .*\bcibuildwheel\b")
        # No secret is passed to any step (the workflow comment may name the
        # token it deliberately omits, so match secret references, not words).
        self.assertNotIn("${{ secrets.", blocks["workflow"])
        self.assertNotIn("SENTRY_AUTH_TOKEN:", blocks["workflow"])
        # No container runtime exists on the Windows runner.
        self.assertNotIn("docker", blocks["windows"])

    def test_build_endstone_wheel_supports_windows_selector(self) -> None:
        builder = _load_script("build_endstone_wheel.py")
        tag = f"cp{sys.version_info.major}{sys.version_info.minor}"
        with mock.patch.object(sys, "platform", "win32"):
            self.assertEqual(builder.default_build_selector(), f"{tag}-win_amd64")
        with mock.patch.object(sys, "platform", "linux"):
            self.assertEqual(builder.default_build_selector(), f"{tag}-manylinux_x86_64")

        version = "0.11.12+endbot.1"
        # Linux behaviour is unchanged: manylinux required, raw linux rejected.
        builder.check_repaired_wheel(
            Path(f"endstone-{version}-cp312-cp312-manylinux_2_31_x86_64.whl"),
            version,
            "cp312-manylinux_x86_64",
        )
        with self.assertRaises(builder.WheelBuildError) as linux_failure:
            builder.check_repaired_wheel(
                Path(f"endstone-{version}-cp312-cp312-linux_x86_64.whl"),
                version,
                "cp312-manylinux_x86_64",
            )
        self.assertIn("manylinux-tagged wheel", str(linux_failure.exception))
        # Windows behaviour: locked version plus a win_amd64 tag, no linux tag.
        builder.check_repaired_wheel(
            Path(f"endstone-{version}-cp312-cp312-win_amd64.whl"),
            version,
            "cp312-win_amd64",
        )
        with self.assertRaises(builder.WheelBuildError) as windows_failure:
            builder.check_repaired_wheel(
                Path(f"endstone-{version}-cp312-cp312-manylinux_2_31_x86_64.whl"),
                version,
                "cp312-win_amd64",
            )
        self.assertIn("win_amd64-tagged wheel", str(windows_failure.exception))
        with self.assertRaises(builder.WheelBuildError) as version_failure:
            builder.check_repaired_wheel(
                Path("endstone-0.11.12-cp312-cp312-win_amd64.whl"),
                version,
                "cp312-win_amd64",
            )
        self.assertIn("locked package version", str(version_failure.exception))

    def _make_windows_wheel(
        self,
        directory: Path,
        version: str,
        tag: str = "cp312-cp312-win_amd64",
        metadata_version: str | None = None,
        include_dll: bool = True,
        include_pyd: bool = True,
    ) -> Path:
        wheel = directory / f"endstone-{version}-{tag}.whl"
        dist_info = f"endstone-{version}.dist-info"
        with zipfile.ZipFile(wheel, "w") as archive:
            archive.writestr("endstone/__init__.py", "")
            if include_pyd:
                archive.writestr("endstone/_python.cp312-win_amd64.pyd", b"\x00")
            if include_dll:
                archive.writestr("endstone/endstone_runtime.dll", b"\x00")
            archive.writestr(
                f"{dist_info}/WHEEL",
                "Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: false\n"
                "Tag: cp312-cp312-win_amd64\n",
            )
            archive.writestr(
                f"{dist_info}/METADATA",
                f"Metadata-Version: 2.4\nName: endstone\nVersion: {metadata_version or version}\n",
            )
        return wheel

    def test_inspect_windows_wheel_accepts_locked_wheel(self) -> None:
        inspector = _load_script("inspect_windows_wheel.py")
        lock = json.loads((ROOT / "endstone.lock").read_text(encoding="utf-8"))
        version = lock["endstone"]["package_version"]
        with tempfile.TemporaryDirectory() as directory:
            wheel = self._make_windows_wheel(Path(directory), version)
            inspector.inspect(wheel)

    def test_inspect_windows_wheel_rejects_bad_artifacts(self) -> None:
        inspector = _load_script("inspect_windows_wheel.py")
        lock = json.loads((ROOT / "endstone.lock").read_text(encoding="utf-8"))
        version = lock["endstone"]["package_version"]
        cases = {
            "linux tag": {
                "tag": "cp312-cp312-manylinux_2_31_x86_64",
            },
            "wrong interpreter": {
                "tag": "cp311-cp311-win_amd64",
            },
            "unpatched version": {
                "metadata_version": "0.11.12",
            },
            "missing runtime dll": {
                "include_dll": False,
            },
            "missing extensions": {
                "include_pyd": False,
            },
        }
        for label, kwargs in cases.items():
            with self.subTest(case=label), tempfile.TemporaryDirectory() as directory:
                wheel = self._make_windows_wheel(Path(directory), version, **kwargs)
                with self.assertRaises(inspector.WheelInspectionError):
                    inspector.inspect(wheel)

    def test_paired_install_handles_windows_layout(self) -> None:
        installer = (ROOT / "scripts/test_package_install.py").read_text(encoding="utf-8")
        self.assertIn('sys.platform == "win32"', installer)
        self.assertIn('"win_amd64" not in endstone_wheel.name', installer)
        self.assertIn('environment / "Scripts" / "python.exe"', installer)

    def test_paired_install_resolves_pip_file_urls_on_this_platform(self) -> None:
        spec = importlib.util.spec_from_file_location("package_install", ROOT / "scripts/test_package_install.py")
        installer = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(installer)
        with tempfile.TemporaryDirectory() as directory:
            wheel = (Path(directory) / "dir with space" / "endstone-1-cp312-cp312-win_amd64.whl").resolve()
            self.assertEqual(installer.file_url_to_path(wheel.as_uri()), wheel)
        with self.assertRaises(installer.InstallTestError):
            installer.file_url_to_path("https://example.invalid/endstone.whl")

    def test_bds_build_stays_on_the_single_locked_baseline(self) -> None:
        # Windows BDS 1.26.51.1 reports build 51061361 while the Linux
        # package reports 51061372. The manifest records the single lock
        # value (the Linux baseline) and must not silently invent a
        # per-platform reading; any per-platform record needs a schema
        # change and deliberate validation first.
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "compatibility-manifest.json"
            completed = subprocess.run(
                (sys.executable, "scripts/generate_compatibility_manifest.py", str(output)),
                cwd=ROOT,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            manifest = json.loads(output.read_text(encoding="utf-8"))
            lock = json.loads((ROOT / "endstone.lock").read_text(encoding="utf-8"))
            self.assertEqual(manifest["bds"], lock["bds"])


class BundleContractTests(unittest.TestCase):
    def test_toolchain_lock_pins_both_platforms(self) -> None:
        lock = json.loads((ROOT / "packaging/toolchain.lock.json").read_text(encoding="utf-8"))
        for component in ("python", "node"):
            with self.subTest(component=component):
                platforms = lock[component]["platforms"]
                self.assertEqual(sorted(platforms), ["linux-x86_64", "windows-x86_64"])
                for platform, entry in platforms.items():
                    with self.subTest(platform=platform):
                        self.assertTrue(entry["url"].startswith("https://"), entry["url"])
                        self.assertRegex(entry["sha256"], r"\A[0-9a-f]{64}\Z")

    def test_toolchain_lock_pins_expected_releases(self) -> None:
        lock = json.loads((ROOT / "packaging/toolchain.lock.json").read_text(encoding="utf-8"))
        self.assertTrue(lock["python"]["version"].startswith("3.12."))
        self.assertEqual(lock["python"]["flavour"], "install_only_stripped")
        self.assertTrue(lock["node"]["version"].startswith("24."))
        python_url = lock["python"]["platforms"]["windows-x86_64"]["url"]
        self.assertIn("x86_64-pc-windows-msvc", python_url)
        self.assertIn("x86_64-unknown-linux-gnu", lock["python"]["platforms"]["linux-x86_64"]["url"])
        self.assertIn("win-x64", lock["node"]["platforms"]["windows-x86_64"]["url"])
        self.assertIn("linux-x64", lock["node"]["platforms"]["linux-x86_64"]["url"])

    def test_bundle_builder_refuses_the_wrong_platform(self) -> None:
        other = "linux-x86_64" if os.name == "nt" else "windows-x86_64"
        completed = subprocess.run(
            (
                sys.executable,
                "scripts/build_bundle.py",
                "--version", "0.0.0-test",
                "--platform", other,
                "--plugin-wheel", "dist/plugin/endstone_endbot-0.1.0-py3-none-any.whl",
                "--core-wheel", "dist/core/endbot_core-0.1.0-py3-none-any.whl",
                "--cli-wheel", "dist/cli/endbot-0.1.0-py3-none-any.whl",
                "--output-dir", "dist/bundle",
            ),
            cwd=ROOT,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertNotEqual(completed.returncode, 0)
        self.assertIn("must be built ON the target platform", completed.stderr)

    def test_release_candidate_builds_platform_bundles_then_assembles(self) -> None:
        blocks = _release_job_blocks()
        workflow = blocks["workflow"]
        for platform, job in (("linux-x86_64", "linux"), ("windows-x86_64", "windows")):
            with self.subTest(platform=platform):
                self.assertIn("python scripts/build_bundle.py", blocks[job])
                self.assertIn(f"--platform {platform}", blocks[job])
                self.assertIn("--endstone-wheel", blocks[job])
                self.assertIn("--plugin-wheel", blocks[job])
                self.assertIn("--core-wheel", blocks[job])
                self.assertIn("--cli-wheel", blocks[job])
                self.assertIn("--endstone-license", blocks[job])
                self.assertIn("--runner-dir build/runner-stage", blocks[job])
                self.assertIn("--web-dir web/dist/bundle", blocks[job])
        # Each platform job uploads its self-tested bundle as an
        # intermediate artifact; assemble is the only job that publishes.
        self.assertIn("bundle-linux", workflow)
        self.assertIn("bundle-windows", workflow)
        self.assertIn("name: bundle-linux", blocks["linux"])
        self.assertIn("name: bundle-windows", blocks["windows"])
        self.assertIn("name: endbot-${{ inputs.version }}-candidate", blocks["assemble"])
        # Assemble publishes exactly one plugin wheel and one CLI wheel:
        # the Linux-built pure pair. Both bundles join dist/ so SHA256SUMS
        # covers them alongside the existing wheels and tarballs.
        self.assertIn("staging/bundle-linux/plugin/*.whl", blocks["assemble"])
        self.assertIn("staging/bundle-linux/core/*.whl", blocks["assemble"])
        self.assertIn("staging/bundle-linux/cli/*.whl", blocks["assemble"])
        self.assertIn("staging/bundle-linux/bundle/*", blocks["assemble"])
        self.assertIn("staging/bundle-windows/*", blocks["assemble"])
        self.assertIn("sha256sum ./* > SHA256SUMS", blocks["assemble"])

    def test_candidate_carries_the_ui_pack_under_its_checksums(self) -> None:
        blocks = _release_job_blocks()
        assemble = blocks["assemble"]
        build = assemble.index("python scripts/build_ui_pack.py --out dist")
        # Built into dist/ before SHA256SUMS, so the checksums and the
        # provenance attestation cover it.
        self.assertLess(build, assemble.index("sha256sum ./* > SHA256SUMS"))
        # A release-asset only: the operator bundles never carry it.
        for job in ("linux", "windows"):
            with self.subTest(job=job):
                self.assertNotIn("build_ui_pack.py", blocks[job])

    def test_bundle_self_test_covers_the_operator_path(self) -> None:
        builder = (ROOT / "scripts/build_bundle.py").read_text(encoding="utf-8")
        self.assertIn("test_bundle.py", builder)
        tester = (ROOT / "scripts/test_bundle.py").read_text(encoding="utf-8")
        for required in (
            "--bundle-root",
            "--allow-missing-endstone",
            "launcher --help",
            "doctor",
            "importlib.metadata.version('endstone')",
            "check-syntax.js",
            "python-freeze.txt",
            "bedrock-protocol",
        ):
            self.assertIn(required, tester)


if __name__ == "__main__":
    unittest.main()


class BundleConsumerE2EContractTests(unittest.TestCase):
    def test_candidate_is_assembled_only_after_both_bundles_pass_the_consumer_e2e(self) -> None:
        blocks = _release_job_blocks()
        self.assertIn("needs: [linux, windows]", blocks["e2e"])
        self.assertIn("uses: ./.github/workflows/bundle-e2e.yml", blocks["e2e"])
        self.assertIn("needs: [linux, windows, e2e]", blocks["assemble"])
        e2e = (ROOT / ".github/workflows/bundle-e2e.yml").read_text(encoding="utf-8")
        self.assertIn("workflow_call:", e2e)
        self.assertIn("os: windows-2022", e2e)
        self.assertIn("os: ubuntu-22.04", e2e)
        self.assertIn("python scripts/e2e_consumer.py", e2e)

    def test_sanitized_environment_exposes_no_developer_toolchain(self) -> None:
        consumer = _load_script("e2e_consumer.py")
        base = {
            "PATH": os.pathsep.join(["/opt/python/bin", "/usr/local/node/bin", "/usr/bin"]),
            "PYTHONPATH": "x",
            "VIRTUAL_ENV": "y",
            "NODE_OPTIONS": "z",
            "ENDBOT_PYTHON": "w",
            "SystemRoot": r"C:\Windows",
            "LANG": "C.UTF-8",
        }
        with tempfile.TemporaryDirectory() as directory:
            environment = consumer.sanitized_environment(base, Path(directory))
        for key in ("PYTHONPATH", "VIRTUAL_ENV", "NODE_OPTIONS", "ENDBOT_PYTHON"):
            self.assertNotIn(key, environment)
        self.assertNotIn("python", environment["PATH"])
        self.assertNotIn("node", environment["PATH"])
        if os.name == "nt":
            self.assertTrue(environment["PATH"].startswith("C:\\Windows\\System32"))
            self.assertEqual(environment["LANG"], "C.UTF-8")
        else:
            self.assertEqual(environment["PATH"], directory)

    def test_custom_ports_rewrite_the_generated_instance_files(self) -> None:
        consumer = _load_script("e2e_consumer.py")
        with tempfile.TemporaryDirectory() as directory:
            instance = Path(directory)
            server = instance / "server"
            server.mkdir()
            (server / "server.properties").write_text(
                "server-port=19132\nonline-mode=true\n", encoding="utf-8"
            )
            (instance / "endbot.toml").write_text(
                "[server]\npath = 'server'\ntransport = 'nethernet'\n\n[runtime]\ncontrol-port = 19142\n",
                encoding="utf-8",
            )

            consumer.configure_ports(instance, 29142, 29143, 29132)

            self.assertIn("server-port=29132\n", (server / "server.properties").read_text(encoding="utf-8"))
            config = (instance / "endbot.toml").read_text(encoding="utf-8")
            self.assertIn("control-port = 29142", config)
            self.assertIn("[endbotd]\nlink-port = 29143\n", config)

    def test_consumer_rejects_overlapping_custom_ports(self) -> None:
        consumer = _load_script("e2e_consumer.py")
        with self.assertRaises(SystemExit):
            consumer.parse_args(
                ["bundle.zip", "--control-port", "29142", "--link-port", "29142", "--server-port", "29132"]
            )


class ProvenanceContractTests(unittest.TestCase):
    def test_every_candidate_file_gets_build_provenance(self) -> None:
        assemble = _release_job_blocks()["assemble"]
        self.assertIn("id-token: write", assemble)
        self.assertIn("attestations: write", assemble)
        attest = assemble.index("actions/attest-build-provenance@e8998f949152b193b063cb0ec769d69d929409be # v2")
        self.assertIn("subject-path: dist/*", assemble)
        # Attest after SHA256SUMS exists so it is covered too, and before upload.
        self.assertLess(assemble.index("sha256sum ./* > SHA256SUMS"), attest)
        self.assertLess(attest, assemble.index("Upload candidate (never publish)"))

EXPECTED_STRIPPED_PYTHON = {
    "windows-x86_64": (
        (
            "https://github.com/astral-sh/python-build-standalone/releases/download/"
            "20260901/cpython-3.12.14%2B20260901-x86_64-pc-windows-msvc-install_only_stripped.tar.gz"
        ),
        "7c45c9622400d578709a9b2cddbe8124cc21d382409d9f13406d706d28e31b14",
    ),
    "linux-x86_64": (
        (
            "https://github.com/astral-sh/python-build-standalone/releases/download/"
            "20260901/cpython-3.12.14%2B20260901-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz"
        ),
        "72748da13197c1fb161e3afeef20a6a385ff24f2165e6e2758e47008e7faba4c",
    ),
}


class SlimBundleContractTests(unittest.TestCase):
    EXPECTED_PYTHON_RELEASE = "20260901"
    EXPECTED_PYTHON_VERSION = "3.12.14"

    def test_core_owns_web_dependencies_not_the_cli(self) -> None:
        def project(path):
            return tomllib.loads((ROOT / path / "pyproject.toml").read_text(encoding="utf-8"))["project"]

        pins = (ROOT / "packaging/python-constraints.txt").read_text(encoding="utf-8").splitlines()
        pinned = {dep.name: dep.specifier for dep in map(Requirement, (
            line for line in pins if line and not line.startswith("#")
        ))}
        core_web = {dep.name: dep.specifier for dep in map(Requirement, project("core")["optional-dependencies"]["web"])}
        cli = {dep.name for dep in map(Requirement, project("cli/endbot")["dependencies"])}
        self.assertIn("cryptography", core_web.keys() & cli)
        for dependency in ("webauthn", "websockets"):
            self.assertNotIn(dependency, cli)
            self.assertEqual(core_web[dependency], pinned[dependency])

    def test_bundle_installs_core_web_extra_with_constraints_even_without_endstone(self) -> None:
        builder = _load_script("build_bundle.py")
        with tempfile.TemporaryDirectory(prefix="endbot wheels ") as directory:
            path = Path(directory)
            plugin, core, cli = (path / f"{name}.whl" for name in ("plugin", "core", "cli"))
            freeze = path / "python-freeze.txt"
            for endstone in (path / "endstone.whl", None):
                with self.subTest(endstone=endstone), mock.patch.object(builder, "run") as run:
                    run.return_value.stdout = "frozen\n"
                    builder.install_python_wheels(Path(sys.executable), endstone, plugin, core, cli, freeze)
                    local, dependencies, freeze_call = (call.args for call in run.call_args_list)
                    self.assertIn("--no-index", local)
                    self.assertIn("--no-deps", local)
                    self.assertIn(str(core), local)
                    self.assertIn(f"endbot-core[web] @ {core.resolve().as_uri()}", dependencies)
                    self.assertIn("--only-binary=:all:", dependencies)
                    self.assertEqual(dependencies[dependencies.index("--constraint") + 1],
                                     str(ROOT / "packaging/python-constraints.txt"))
                    self.assertEqual(str(plugin) in dependencies, endstone is not None)
                    self.assertEqual(freeze_call[-1], "freeze")
                    self.assertEqual(freeze.read_text(encoding="utf-8"), "frozen\n")

    def test_toolchain_lock_pins_stripped_python_for_both_platforms(self) -> None:
        lock = json.loads((ROOT / "packaging/toolchain.lock.json").read_text(encoding="utf-8"))
        python = lock["python"]
        self.assertEqual(python["version"], self.EXPECTED_PYTHON_VERSION)
        self.assertEqual(python["release"], self.EXPECTED_PYTHON_RELEASE)
        self.assertEqual(python["flavour"], "install_only_stripped")
        self.assertEqual(sorted(python["platforms"]), ["linux-x86_64", "windows-x86_64"])
        for platform, (url, sha256) in EXPECTED_STRIPPED_PYTHON.items():
            with self.subTest(platform=platform):
                entry = python["platforms"][platform]
                self.assertEqual(entry["url"], url)
                self.assertEqual(entry["sha256"], sha256)

    def test_bundle_builder_prunes_after_installs(self) -> None:
        builder = (ROOT / "scripts/build_bundle.py").read_text(encoding="utf-8")
        # The explicit prune list exists: typescript and raknet-node go,
        # raknet-native stays (bedrock-protocol ping() requires it eagerly).
        self.assertIn("RUNTIME_PRUNE_MODULES", builder)
        self.assertIn('"typescript"', builder)
        self.assertIn('"raknet-node"', builder)
        self.assertIn("raknet-native", builder)
        self.assertIn("def prune_bundle", builder)
        self.assertIn("def prove_runtime_modules_unused", builder)
        self.assertIn("def prove_runtime_modules_removed", builder)
        self.assertIn("require.cache", builder)
        # The prune step runs after all installs: pip installs the wheels
        # and the bundled npm runs npm ci first, because both tools are
        # needed during the build but never at runtime.
        installs = builder.index("install_python_wheels(python,")
        runtime = builder.index("build_runtime(node,")
        prune = builder.index("prune_bundle(python_dir,")
        self.assertLess(installs, prune)
        self.assertLess(runtime, prune)

    def test_bundle_self_test_covers_the_pruned_tree(self) -> None:
        tester = (ROOT / "scripts/test_bundle.py").read_text(encoding="utf-8")
        for required in (
            "typescript",
            "raknet-node",
            "raknet-native",
            "cryptography",
            "tomlkit",
            "ensurepip",
            "tkinter",
            "idlelib",
            "turtledemo",
            "nethernet",
        ):
            self.assertIn(required, tester)


class RunnerBundleTests(unittest.TestCase):
    def make_stage(self, root: Path, platform: str) -> tuple[Path, str]:
        stage = root / "stage with spaces"
        stage.mkdir()
        binary = "endbot-luau-runner.exe" if platform == "windows-x86_64" else "endbot-luau-runner"
        for name in (binary, "api.luau", "LUAU_LICENSE.txt", "NLOHMANN_JSON_LICENSE.txt"):
            (stage / name).write_text(f"fixture {name}\n", encoding="utf-8")
        (stage / binary).chmod(0o755)
        return stage, binary

    def test_staged_runner_is_copied_with_licenses_and_no_build_files(self):
        builder = _load_script("build_bundle.py")
        for platform in ("windows-x86_64", "linux-x86_64"):
            with self.subTest(platform=platform), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                stage, binary = self.make_stage(root, platform)
                (stage / "private-build-file").write_text("do not ship", encoding="utf-8")
                bundle = root / "bundle"
                app = bundle / "app" / "test"
                builder.copy_runner(stage, app, bundle, platform)
                self.assertEqual(sorted(p.name for p in (app / "runner").iterdir()), sorted([binary, "api.luau"]))
                self.assertEqual((app / "runner" / binary).read_bytes(), (stage / binary).read_bytes())
                for name in builder.RUNNER_LICENSES:
                    self.assertEqual((bundle / "licenses" / name).read_bytes(), (stage / name).read_bytes())
                if os.name != "nt" and platform == "linux-x86_64":
                    self.assertTrue(os.access(app / "runner" / binary, os.X_OK))

    def test_missing_or_empty_staged_inputs_fail_before_packaging(self):
        builder = _load_script("build_bundle.py")
        with tempfile.TemporaryDirectory() as directory:
            stage, binary = self.make_stage(Path(directory), "windows-x86_64")
            for name in (binary, "api.luau", *builder.RUNNER_LICENSES):
                source = stage / name
                saved = source.read_bytes()
                source.unlink()
                with self.subTest(missing=name), self.assertRaisesRegex(builder.BundleError, name):
                    builder.validate_runner(stage, "windows-x86_64")
                source.touch()
                with self.subTest(empty=name), self.assertRaisesRegex(builder.BundleError, name):
                    builder.validate_runner(stage, "windows-x86_64")
                source.write_bytes(saved)

    @unittest.skipIf(os.name == "nt", "POSIX executable mode validation")
    def test_linux_runner_requires_executable_bit(self):
        builder = _load_script("build_bundle.py")
        with tempfile.TemporaryDirectory() as directory:
            stage, binary = self.make_stage(Path(directory), "linux-x86_64")
            (stage / binary).chmod(0o644)
            with self.assertRaisesRegex(builder.BundleError, "not executable"):
                builder.validate_runner(stage, "linux-x86_64")

    def test_runner_smoke_uses_packaged_bootstrap_and_requires_params_and_done(self):
        tester = _load_script("test_bundle.py")
        builder = _load_script("build_bundle.py")
        platform = "windows-x86_64" if os.name == "nt" else "linux-x86_64"
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            stage, binary = self.make_stage(root, platform)
            bundle = root / "bundle"
            app = bundle / "app" / "test"
            builder.copy_runner(stage, app, bundle, platform)
            output = json.dumps({"type": "params", "id": 1, "schema": [], "requires": []}) + '\n{"type":"done"}\n'
            with mock.patch.object(tester.subprocess, "run") as run:
                run.return_value.stdout = output
                tester.check_runner(bundle, "test")
                args, kwargs = run.call_args
                self.assertEqual(args[0], [str(app / "runner" / binary)])
                frames = [json.loads(line) for line in kwargs["input"].splitlines()]
                self.assertEqual(frames[0]["source"], "params{}")
                self.assertEqual(frames[0]["bootstrap"], (stage / "api.luau").read_text(encoding="utf-8"))
                self.assertTrue(frames[1]["accepted"])
                self.assertTrue(kwargs["check"])
                self.assertEqual(kwargs["timeout"], 10)
                for bad_output in ('{"type":"done"}\n', 'not-json\n', output + '{"type":"error"}\n'):
                    run.return_value.stdout = bad_output
                    with self.subTest(output=bad_output), self.assertRaises(tester.BundleTestError):
                        tester.check_runner(bundle, "test")
            (app / "runner" / binary).unlink()
            with self.assertRaises(tester.BundleTestError):
                tester.check_runner(bundle, "test")

    def test_only_explicit_local_opt_out_allows_an_absent_runner(self):
        tester = _load_script("test_bundle.py")
        with tempfile.TemporaryDirectory() as directory:
            bundle = Path(directory)
            with self.assertRaises(tester.BundleTestError):
                tester.check_runner(bundle, "test")
            tester.check_runner(bundle, "test", allow_missing=True)
            (bundle / "app" / "test" / "runner").mkdir(parents=True)
            with self.assertRaises(tester.BundleTestError):
                tester.check_runner(bundle, "test", allow_missing=True)

    def test_ci_and_candidates_build_and_test_the_native_runner(self):
        fast = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
        self.assertIn("working-directory: runner", fast)
        self.assertIn("node build.mjs", fast)
        self.assertIn("node --test", fast)
        self.assertIn("hashFiles('runner/luau.lock.json')", fast)
        blocks = _release_job_blocks()
        for platform in ("linux", "windows"):
            workflow = blocks[platform]
            self.assertLess(workflow.index("node runner/build.mjs --out build/runner-stage"),
                            workflow.index("python scripts/build_bundle.py"))
            self.assertIn("node --test", workflow)
            self.assertIn("--runner-dir build/runner-stage", workflow)
            # Staging is bundled, never uploaded as an extra loose artifact.
            upload = "uses: actions/upload-artifact@ea165f8d65b6e75b540449e92b4886f43607fa02 # v4"
            for block in workflow.split(upload)[1:]:
                self.assertNotIn("runner-stage", block)
        self.assertIn("ilammy/msvc-dev-cmd@0b201ec74fa43914dc39ae48a89fd1d8cb592756 # v1", blocks["windows"])
        self.assertIn("lukka/get-cmake@fffaaafeea488556c2c12dad60690008bc1caacb # v4.4.2", blocks["windows"])


class BinShimPruneTests(unittest.TestCase):
    def test_bin_entries_into_pruned_packages_are_removed(self) -> None:
        builder = _load_script("build_bundle.py")
        with tempfile.TemporaryDirectory() as directory:
            bin_dir = Path(directory) / ".bin"
            bin_dir.mkdir()
            (bin_dir / "tsc.cmd").write_text(r'@"%~dp0\..\typescript\bin\tsc" %*' + "\r\n", encoding="utf-8")
            (bin_dir / "tsc").write_text('#!/bin/sh\nexec node "$basedir/../typescript/bin/tsc"\n', encoding="utf-8")
            (bin_dir / "mkdirp.cmd").write_text(r'@"%~dp0\..\mkdirp\bin\cmd.js" %*' + "\r\n", encoding="utf-8")
            if os.name != "nt":
                kept_target = Path(directory) / "mkdirp" / "bin" / "cmd.js"
                kept_target.parent.mkdir(parents=True)
                kept_target.write_text("// kept package\n", encoding="utf-8")
                os.symlink("../typescript/bin/tsserver", bin_dir / "tsserver")
                os.symlink("../mkdirp/bin/cmd.js", bin_dir / "mkdirp")
            builder.prune_dangling_bin_entries(bin_dir, ("typescript", "raknet-node"))
            kept = sorted(path.name for path in bin_dir.iterdir())
        self.assertEqual(kept, ["mkdirp.cmd"] if os.name == "nt" else ["mkdirp", "mkdirp.cmd"])
