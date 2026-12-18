"""endbotd web configuration and bundle resolution tests."""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from endbotd import web_assets
from endbotd.config import EndbotdConfig
from endbotd.web_assets import WebBundleError, resolve_bundle, safe_asset_path

PROTOCOL = json.loads(
    (Path(web_assets.__file__).parent / "web_protocol.schema.json").read_text(encoding="utf-8")
)["version"]


class EndbotdWebConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.path = self.root / "endbotd.toml"

    def load(self, text: str) -> EndbotdConfig:
        self.path.write_text(text, encoding="utf-8")
        return EndbotdConfig.load(self.path)

    def test_web_local_defaults(self) -> None:
        config = self.load("")
        self.assertFalse(config.web_local)
        self.assertEqual(config.web_local_port, 19144)
        self.assertIsNone(config.web_bundle_directory)

    def test_web_local_settings_and_relative_bundle_directory(self) -> None:
        config = self.load("[web]\nlocal = true\nlocal-port = 20002\nbundle-directory = 'bundles/web'\n")
        self.assertTrue(config.web_local)
        self.assertEqual(config.web_local_port, 20002)
        self.assertEqual(config.web_bundle_directory, self.root.resolve() / "bundles" / "web")

    def test_web_bundle_directory_may_be_absolute(self) -> None:
        absolute = self.root / "elsewhere"
        config = self.load(f"[web]\nbundle-directory = '{absolute.as_posix()}'\n")
        self.assertEqual(config.web_bundle_directory, absolute)

    def test_web_local_settings_are_validated(self) -> None:
        for setting, key in (
            ('local = "true"', "web.local"),
            ("local-port = true", "web.local-port"),
            ("local-port = 0", "web.local-port"),
            ("local-port = 65536", "web.local-port"),
            ("bundle-directory = 5", "web.bundle-directory"),
            ("bundle-directory = ''", "web.bundle-directory"),
        ):
            with self.subTest(setting=setting), self.assertRaisesRegex(ValueError, key):
                self.load(f"[web]\n{setting}\n")


class WebAssetTests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)

    @staticmethod
    def write_bundle(path: Path, protocol: int = PROTOCOL) -> Path:
        (path / "worker").mkdir(parents=True)
        (path / "worker" / "index.js").write_text("worker\n", encoding="utf-8")
        (path / "assets").mkdir()
        (path / "assets" / "index.html").write_text("<html>endbot</html>\n", encoding="utf-8")
        (path / "manifest.json").write_text(json.dumps({"protocol": protocol}) + "\n", encoding="utf-8")
        return path

    def test_configured_bundle_directory_wins_and_relative_paths_use_config_dir(self) -> None:
        bundle = self.write_bundle(self.root / "configured")
        self.assertEqual(resolve_bundle(self.root, "configured"), bundle.resolve())
        absolute = self.write_bundle(self.root / "absolute")
        self.assertEqual(resolve_bundle(self.root, absolute), absolute.resolve())

    def test_installed_layout_uses_the_sibling_web_directory(self) -> None:
        version = self.root / "app" / "1.2.3"
        bundle = self.write_bundle(version / "web")
        module = version / "python" / "Lib" / "site-packages" / "endbotd" / "web_assets.py"
        module.parent.mkdir(parents=True)
        module.write_text("", encoding="utf-8")
        with patch.object(web_assets, "__file__", str(module)):
            self.assertEqual(resolve_bundle(self.root), bundle.resolve())

    def test_source_checkout_uses_web_dist_bundle(self) -> None:
        repository = self.root / "repo"
        bundle = self.write_bundle(repository / "web" / "dist" / "bundle")
        module = repository / "core" / "src" / "endbotd" / "web_assets.py"
        module.parent.mkdir(parents=True)
        module.write_text("", encoding="utf-8")
        with patch.object(web_assets, "__file__", str(module)):
            self.assertEqual(resolve_bundle(self.root), bundle.resolve())

    def test_no_layout_names_the_fix(self) -> None:
        module = self.root / "unrelated" / "endbotd" / "web_assets.py"
        module.parent.mkdir(parents=True)
        module.write_text("", encoding="utf-8")
        with (
            patch.object(web_assets, "__file__", str(module)),
            self.assertRaisesRegex(WebBundleError, "web.bundle-directory"),
        ):
            resolve_bundle(self.root)

    def test_missing_manifest_names_the_fix(self) -> None:
        bundle = self.root / "bundle"
        (bundle / "assets").mkdir(parents=True)
        (bundle / "assets" / "index.html").write_text("html", encoding="utf-8")
        with self.assertRaisesRegex(WebBundleError, "manifest.json.*web.bundle-directory"):
            resolve_bundle(self.root, bundle)

    def test_protocol_mismatch_names_the_bundle_version_problem(self) -> None:
        bundle = self.write_bundle(self.root / "bundle", protocol=PROTOCOL + 1)
        with self.assertRaisesRegex(WebBundleError, "protocol"):
            resolve_bundle(self.root, bundle)

    def test_index_html_must_be_a_non_empty_regular_file(self) -> None:
        bundle = self.write_bundle(self.root / "bundle")
        index = bundle / "assets" / "index.html"
        index.write_bytes(b"")
        with self.assertRaisesRegex(WebBundleError, "empty"):
            resolve_bundle(self.root, bundle)
        index.write_text("html", encoding="utf-8")
        self.assertEqual(resolve_bundle(self.root, bundle), bundle.resolve())
        index.unlink()
        index.mkdir()
        with self.assertRaisesRegex(WebBundleError, "regular file"):
            resolve_bundle(self.root, bundle)

    def test_safe_asset_path_maps_urls_into_assets(self) -> None:
        bundle = self.write_bundle(self.root / "bundle")
        script = bundle / "assets" / "assets" / "app.js"
        script.parent.mkdir()
        script.write_text("script\n", encoding="utf-8")
        self.assertEqual(safe_asset_path(bundle, "/"), (bundle / "assets" / "index.html").resolve())
        self.assertEqual(safe_asset_path(bundle, "/assets/app.js"), script.resolve())
        self.assertEqual(safe_asset_path(bundle, "assets/app.js"), script.resolve())

    def test_safe_asset_path_refuses_traversal_absolute_backslash_and_nul(self) -> None:
        bundle = self.write_bundle(self.root / "bundle")
        for url_path in (
            "/../secret",
            "/%2e%2e%2fsecret",
            "//server/share",
            "C:/secret",
            "/assets\\app.js",
            "/app\x00.js",
        ):
            with self.subTest(url_path=url_path):
                self.assertIsNone(safe_asset_path(bundle, url_path))

    def test_safe_asset_path_refuses_a_symlink_outside_assets(self) -> None:
        bundle = self.write_bundle(self.root / "bundle")
        outside = self.root / "outside.txt"
        outside.write_text("secret", encoding="utf-8")
        link = bundle / "assets" / "linked.txt"
        try:
            link.symlink_to(outside)
        except (NotImplementedError, OSError) as error:
            if os.name == "nt":
                self.skipTest(f"symlinks cannot be created here: {error}")
            raise
        self.assertIsNone(safe_asset_path(bundle, "/linked.txt"))


if __name__ == "__main__":
    unittest.main()
