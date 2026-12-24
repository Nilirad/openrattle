#!/usr/bin/env python3
# Copyright 2026 Open Rattle contributors
# SPDX-License-Identifier: Apache-2.0

"""Build the proof-capable Rattle source tree and verify its compiler pin.

The source tree keeps the files that the compiler key counts. That process
imports compiler_key.py from the source so the file selection matches the
repository's own key definition. A temporary git repository turns that tree
into the same kind of input that compiler_key.py reads.
"""

import argparse
import importlib.util
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path


class Failure(RuntimeError):
    pass


def fail(message):
    raise Failure(message)


def load_key_module(source):
    path = source / ".github/scripts/compiler_key.py"
    spec = importlib.util.spec_from_file_location("openrattle_compiler_key", path)
    if spec is None or spec.loader is None:
        fail(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def ignored(rel, module, generated):
    parts = Path(rel).parts
    if any(part in (".git",) for part in parts):
        return True
    if rel in generated:
        return True
    if parts and parts[-1].startswith("bazel-"):
        return True
    if len(parts) >= 2 and parts[0] in ("rattle", "x86-model") and parts[1] == ".lake":
        return True
    if len(parts) >= 3 and parts[:2] == ("x86-model", "x86") and ".lake" in parts[2:]:
        return True
    for prefix in module.UNREAD:
        if rel == prefix or rel.startswith(prefix + "/"):
            return True
    return False


def copy_entry(source, output, rel, directory, module, generated):
    path = source / rel
    destination = output / rel
    destination.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink():
        if not module.counts(rel):
            return 0
        os.symlink(os.readlink(path), destination)
        return 1
    if path.is_dir():
        count = 0
        for entry in sorted(path.iterdir(), key=lambda it: it.name):
            child = (Path(rel) / entry.name).as_posix()
            if ignored(child, module, generated):
                continue
            count += copy_entry(source, output, child, entry.is_dir(), module, generated)
        if not any(destination.iterdir()):
            destination.rmdir()
        return count
    if not directory and not module.counts(rel):
        return 0
    if path.is_file():
        shutil.copy2(path, destination)
        return 1
    return 0


def git(output, *args):
    result = subprocess.run(
        ["git", "-C", str(output), *args],
        capture_output=True,
        text=True,
        env=os.environ
        | {
            "GIT_AUTHOR_NAME": "Rattle toolchain",
            "GIT_AUTHOR_EMAIL": "toolchain@openrattle.invalid",
            "GIT_COMMITTER_NAME": "Rattle toolchain",
            "GIT_COMMITTER_EMAIL": "toolchain@openrattle.invalid",
        },
    )
    if result.returncode != 0:
        fail(f"git {' '.join(args)} failed: {(result.stderr or result.stdout).strip()}")


def compiler_key(source, output):
    temp_repo = output / ".git"
    if temp_repo.exists():
        shutil.rmtree(temp_repo)
    git(output, "init", "-q")
    git(output, "config", "user.name", "Rattle toolchain")
    git(output, "config", "user.email", "toolchain@openrattle.invalid")
    git(output, "add", "-f", "-A", ".")
    git(output, "commit", "-q", "-m", "toolchain source")
    result = subprocess.run(
        [sys.executable, str(source / ".github/scripts/compiler_key.py"), str(output)],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        fail(f"compiler_key.py failed: {(result.stderr or result.stdout).strip()}")
    key = ""
    for line in result.stdout.splitlines():
        if line.startswith("key="):
            key = line.removeprefix("key=")
    if not key:
        fail("compiler_key.py printed no key")
    shutil.rmtree(temp_repo)
    return key


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--pin", type=Path, required=True)
    args = parser.parse_args()

    source = args.source.resolve()
    output = args.output.resolve()
    pin = json.loads(args.pin.read_text(encoding="utf-8"))
    module = load_key_module(source)
    output.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(args.pin, output / "toolchain.json")

    # These are the only generated trees that can overlap counted paths. The
    # unread trees never contain counted files, so skipping them is safe.
    generated = {
        "rattle/build",
        "antt/target",
        "rattle/user.bazelrc",
    }
    files = 0
    for folder in module.FOLDERS:
        root = source / folder
        if not root.exists():
            fail(f"the source has no {folder}/ directory")
        files += copy_entry(source, output, folder, root.is_dir(), module, generated)

    found = compiler_key(source, output)

    # The placeholder makes a missing compiler override fail at build time. The
    # real compiler arrives through the @rattle//bazel:rattle label flag.
    stub = output / "rattle/build/rattle"
    stub.parent.mkdir(parents=True, exist_ok=True)
    stub.write_text(
        "#!/bin/sh\n"
        "echo 'rattle: no compiler configured; run the project through its Nix toolchain' >&2\n"
        "exit 2\n",
        encoding="utf-8",
    )
    stub.chmod(0o755)

    if found != pin.get("compiler_key"):
        fail(
            f"compiler key is {found}, not the pinned {pin.get('compiler_key')}. "
            "Run the toolchain pin update for this source."
        )
    print(f"toolchain source: {files} files, {found}")


if __name__ == "__main__":
    try:
        main()
    except Failure as error:
        print(f"prepare toolchain source: {error}", file=sys.stderr)
        raise SystemExit(1)
