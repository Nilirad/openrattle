#!/usr/bin/env python3
# Copyright 2026 Open Rattle contributors
# SPDX-License-Identifier: Apache-2.0

import contextlib
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

NIX = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(NIX))
import project_toolchain as project  # noqa: E402


class BuildSelection(unittest.TestCase):
    def env(self, default='["//:hello"]', unproved='["//:hello.unproved"]'):
        return {
            "RATTLE_DEFAULT_TARGETS_JSON": default,
            "RATTLE_UNPROVED_TARGETS_JSON": unproved,
        }

    def test_default_targets(self):
        with mock.patch.dict(os.environ, self.env(), clear=True):
            self.assertEqual(project.parse_build_arguments([]), ["//:hello"])

    def test_unproved_maps_a_label(self):
        with mock.patch.dict(os.environ, self.env(), clear=True):
            self.assertEqual(
                project.parse_build_arguments(["--unproved", "//:hello"]),
                ["//:hello.unproved"],
            )

    def test_unproved_accepts_an_existing_unproved_label(self):
        with mock.patch.dict(os.environ, self.env(), clear=True):
            self.assertEqual(
                project.parse_build_arguments(["--unproved", "//:hello.unproved"]),
                ["//:hello.unproved"],
            )

    def test_unproved_uses_configured_defaults(self):
        with mock.patch.dict(os.environ, self.env(), clear=True):
            self.assertEqual(project.parse_build_arguments(["--unproved"]), ["//:hello.unproved"])

    def test_proved_mode_rejects_an_unproved_label(self):
        with mock.patch.dict(os.environ, self.env(), clear=True):
            with self.assertRaises(project.Failure):
                project.parse_build_arguments(["//:hello.unproved"])

    def test_unknown_option_is_rejected(self):
        with mock.patch.dict(os.environ, self.env(), clear=True):
            with self.assertRaises(project.Failure):
                project.parse_build_arguments(["--define=checked=off"])

    def test_unproved_rejects_a_wildcard(self):
        with mock.patch.dict(os.environ, self.env(), clear=True):
            with self.assertRaises(project.Failure):
                project.parse_build_arguments(["--unproved", "//..."])

    def test_unproved_needs_targets_when_none_are_configured(self):
        with mock.patch.dict(os.environ, self.env(unproved="[]"), clear=True):
            with self.assertRaises(project.Failure):
                project.parse_build_arguments(["--unproved"])


class Files(unittest.TestCase):
    def test_new_writes_a_project_without_placeholders(self):
        with tempfile.TemporaryDirectory() as tmp:
            destination = Path(tmp) / "my-project"
            with mock.patch.dict(
                os.environ,
                {"RATTLE_TEMPLATE_DIR": str(NIX / "templates/project")},
                clear=False,
            ):
                with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(
                    io.StringIO()
                ):
                    code = project.main(
                        [
                            "new",
                            str(destination),
                            "--toolchain-ref",
                            "path:/tmp/toolchain",
                            "--no-lock",
                        ]
                    )
            self.assertEqual(code, 0)
            for name in (
                ".bazelignore",
                ".bazelrc",
                ".bazelversion",
                "BUILD.bazel",
                "MODULE.bazel",
                "rattle_toolchain.bzl",
                "flake.nix",
                "src/main.rt",
                "proofs/Lib.antt",
            ):
                self.assertTrue((destination / name).is_file(), name)
            text = (destination / "flake.nix").read_text()
            self.assertIn('path:/tmp/toolchain', text)
            self.assertNotIn("__TOOLCHAIN_REF__", text)
            self.assertIn('"//:my_project.unproved"', text)
            self.assertIn('name = "my_project"', (destination / "BUILD.bazel").read_text())

    def test_template_registers_the_same_rust_toolchain(self):
        def rust_block(path):
            lines = path.read_text().splitlines()
            start = lines.index('rust = use_extension("@rules_rust//rust:extensions.bzl", "rust")')
            end = lines.index('use_repo(rust, "rust_toolchains")')
            return [
                line.strip()
                for line in lines[start : end + 1]
                if line.strip() and not line.lstrip().startswith("#")
            ]

        repo = NIX.parent
        self.assertEqual(
            rust_block(repo / "nix/templates/project/MODULE.bazel"),
            rust_block(repo / "rattle/MODULE.bazel"),
        )
        self.assertIn(
            'bazel_dep(name = "rules_rust", version = "0.74.0")',
            (repo / "nix/templates/project/MODULE.bazel").read_text(),
        )

    def test_bazelrc_contains_both_overrides(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "source"
            (source / "rattle").mkdir(parents=True)
            (source / "rattle/MODULE.bazel").write_text("")
            compiler = root / "compiler"
            compiler.write_text("compiler")
            project_dir = root / "project"
            project_dir.mkdir()
            rc = project.write_bazelrc(project_dir, source, compiler)
            text = rc.read_text()
            self.assertIn(f"--override_module=rattle={source / 'rattle'}", text)
            self.assertIn(f"--repo_env=RATTLE_COMPILER={compiler}", text)
            self.assertIn("--@rattle//bazel:rattle=@rattle_compiler//:rattle", text)
            self.assertIn("query --override_module=rattle=", text)

    def test_compiler_hash_check(self):
        with tempfile.TemporaryDirectory() as tmp:
            compiler = Path(tmp) / "compiler"
            compiler.write_bytes(b"compiler")
            digest = hashlib.sha256(b"compiler").hexdigest()
            pin = {"compiler_sha256": digest}
            self.assertEqual(project.verify_compiler(compiler, pin), compiler)
            pin["compiler_sha256"] = "0" * 64
            with self.assertRaises(project.Failure):
                project.verify_compiler(compiler, pin)


if __name__ == "__main__":
    unittest.main()
