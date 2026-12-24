#!/usr/bin/env python3
# Copyright 2026 Open Rattle contributors
# SPDX-License-Identifier: Apache-2.0

"""Use a prebuilt compiler for a checkout without bootstrapping it.

The compiler key is the one the repository's CI uses
(`.github/scripts/compiler_key.py`). Commands:

  sync     install the matching compiler and make it rattle/build/rattle
  package  make the official standalone compiler package and cache it
  prove    check the compiler for this checkout and run Bazel proofs
  pin      write the compiler pin used by project toolchains

The commands only add prebuilt compiler artifacts to the Nix store. They never
invoke bootstrap.sh. A missing matching compiler is an error.
"""

import argparse
import hashlib
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import zipfile
from pathlib import Path


REPO = "openrattleorg/rattle"
COMPILER_DIRS = ("antt", "rattle", "x86-model")
TOOLCHAIN = ".nilirad/toolchain"
ARTIFACTS = ".nilirad/artifacts"
GC_ROOTS = ".nilirad/gc-roots"


class Failure(RuntimeError):
    pass


def run(argv, *, cwd=None, capture=False, env=None, stdout=None):
    kwargs = {"cwd": cwd, "env": env}
    if capture:
        kwargs["capture_output"] = True
        kwargs["text"] = True
    if stdout is not None:
        kwargs["stdout"] = stdout
        kwargs["stderr"] = subprocess.PIPE
    result = subprocess.run(argv, **kwargs)
    if result.returncode != 0:
        detail = ""
        if capture:
            detail = (result.stderr or result.stdout or "").strip()
        elif stdout is not None:
            detail = (result.stderr or b"").decode("utf-8", "replace").strip()
        raise Failure(f"{' '.join(map(str, argv))} failed" + (f": {detail}" if detail else ""))
    return result


def git(root, *args, bytes=False):
    result = subprocess.run(["git", "-C", str(root), *args], capture_output=True)
    if result.returncode != 0:
        detail = result.stderr.decode("utf-8", "replace").strip()
        raise Failure("git failed: " + (" ".join(args) or "git") + (f": {detail}" if detail else ""))
    return result.stdout if bytes else result.stdout.decode().strip()


def key_module(root):
    path = root / ".github/scripts/compiler_key.py"
    spec = importlib.util.spec_from_file_location("openrattle_compiler_key", path)
    if spec is None or spec.loader is None:
        raise Failure(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def has_commit(root, commit):
    return subprocess.run(
        ["git", "-C", str(root), "cat-file", "-e", f"{commit}^{{commit}}"],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    ).returncode == 0


def key_at(root, module, commit):
    return module.key(module.files(root, commit))


def compiler_state(root):
    module = key_module(root)
    tracked = git(root, "diff", "--name-only", "-z", "HEAD", "--", *COMPILER_DIRS, bytes=True).split(b"\0")
    untracked = git(root, "ls-files", "--others", "--exclude-standard", "-z", "--", *COMPILER_DIRS, bytes=True).split(b"\0")
    dirty = sorted({
        path.decode()
        for path in [*tracked, *untracked]
        if path and module.counts(path.decode())
    })
    if dirty:
        raise Failure(
            "compiler inputs have uncommitted changes: "
            + ", ".join(dirty)
            + ". Commit them before acquiring a compiler for this tree."
        )
    head = git(root, "rev-parse", "HEAD")
    return module, key_at(root, module, head), head


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".new")
    temporary.write_text(json.dumps(value, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def gh_json(endpoint):
    result = run(["gh", "api", endpoint], capture=True)
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as error:
        raise Failure(f"GitHub returned invalid JSON for {endpoint}: {error}") from error


def gh_download(endpoint, destination):
    with open(destination, "wb") as stream:
        run(["gh", "api", endpoint], stdout=stream)


def installed_compiler(root, key):
    toolchain = root / TOOLCHAIN
    key_dir = toolchain / key
    metadata = read_json(key_dir / "metadata.json") if (key_dir / "metadata.json").is_file() else None
    if metadata is None or metadata.get("compiler_key") != key:
        return None, metadata
    compiler = Path(metadata.get("compiler_store", ""))
    if not compiler.is_file() or sha256(compiler) != metadata.get("compiler_sha256"):
        return None, metadata
    return compiler, metadata


def add_root(link, target):
    link.parent.mkdir(parents=True, exist_ok=True)
    if link.is_symlink():
        if link.resolve() == target.resolve():
            return
        link.unlink()
    elif link.exists():
        raise Failure(f"GC root path exists and is not a link: {link}")
    run(["nix-store", "--add-root", str(link), "--realise", str(target)])


def add_to_store(path, name):
    result = run(["nix", "store", "add-path", "--name", name, str(path)], capture=True)
    lines = [line.strip() for line in result.stdout.splitlines() if line.strip()]
    if not lines:
        raise Failure(f"nix store add-path returned no store path for {path}")
    return Path(lines[-1])


def replace_symlink(link, target):
    temporary = link.with_name(link.name + ".new")
    if temporary.is_symlink() or temporary.exists():
        temporary.unlink()
    temporary.symlink_to(target)
    os.replace(temporary, link)


def find_api_artifact(root, module, key, *, source_built):
    """Return the newest usable artifact from main that matches the key."""
    if source_built:
        pin = read_json(root / ".github/rattle-compiler.json")
        commit = pin["pin"]["commit"]
        if not has_commit(root, commit) or key_at(root, module, commit) != key:
            return None
        row = next(
            (row for row in pin.get("compilers", []) if row.get("system") == "Linux" and row.get("machine") == "x86_64"),
            None,
        )
        if row is None:
            return None
        name = row["artifact"].replace("{commit}", commit)
        entries = gh_json(f"repos/{REPO}/actions/artifacts?name={name}&per_page=100").get("artifacts", [])
        for entry in entries:
            if entry.get("expired"):
                continue
            workflow = entry.get("workflow_run", {})
            if workflow.get("head_branch") != "main" or workflow.get("head_sha") != commit:
                continue
            return {
                "id": entry["id"],
                "name": entry["name"],
                "digest": "sha256:" + row["sha256"],
                "commit": commit,
                "run": workflow.get("id"),
                "source": "pinned source build",
            }
        return None

    runs = gh_json(
        f"repos/{REPO}/actions/workflows/bootstrap.yml/runs?branch=main&per_page=100"
    ).get("workflow_runs", [])
    for workflow in runs:
        if workflow.get("conclusion") != "success" or workflow.get("event") != "push":
            continue
        if workflow.get("head_branch") != "main":
            continue
        if workflow.get("head_repository", {}).get("full_name") not in (None, REPO):
            continue
        commit = workflow.get("head_sha")
        if not commit or not has_commit(root, commit) or key_at(root, module, commit) != key:
            continue
        entries = gh_json(
            f"repos/{REPO}/actions/runs/{workflow['id']}/artifacts"
        ).get("artifacts", [])
        for entry in entries:
            if entry.get("expired") or entry.get("name") != "compiler":
                continue
            return {
                "id": entry["id"],
                "name": entry["name"],
                "digest": entry.get("digest"),
                "commit": commit,
                "run": workflow["id"],
                "source": "CI main compiler",
            }
    return None


def extract_compiler(archive, destination):
    with zipfile.ZipFile(archive) as bundle:
        files = [
            info for info in bundle.infolist()
            if not info.is_dir() and Path(info.filename).name == "rattle"
        ]
        if len(files) != 1:
            raise Failure(
                f"artifact {archive} has {len(files)} files named rattle; expected exactly one"
            )
        data = bundle.read(files[0])
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(data)
    destination.chmod(0o755)


def fetch_compiler(root, module, key):
    artifact = find_api_artifact(root, module, key, source_built=True)
    if artifact is None:
        artifact = find_api_artifact(root, module, key, source_built=False)
    if artifact is None:
        raise Failure(
            f"no prebuilt compiler found for {key}. Refusing to bootstrap; "
            "the CI compiler for this source key may have expired or not finished."
        )
    digest = artifact.get("digest") or ""
    if not digest.startswith("sha256:"):
        raise Failure(f"artifact {artifact['id']} has no SHA-256 digest")
    expected = digest.split(":", 1)[1]

    artifacts = root / ARTIFACTS
    artifacts.mkdir(parents=True, exist_ok=True)
    archive = artifacts / f"compiler-{key}.zip"
    gh_download(f"repos/{REPO}/actions/artifacts/{artifact['id']}/zip", archive)
    actual = sha256(archive)
    if actual != expected:
        raise Failure(
            f"artifact {artifact['id']} is sha256:{actual}, not the reported sha256:{expected}"
        )

    key_dir = root / TOOLCHAIN / key
    key_dir.mkdir(parents=True, exist_ok=True)
    compiler_file = key_dir / "compiler"
    extract_compiler(archive, compiler_file)
    compiler_sha = sha256(compiler_file)
    compiler_store = add_to_store(compiler_file, f"rattle-compiler-{key[-12:]}")
    root_path = root / GC_ROOTS / f"compiler-{key[-12:]}"
    add_root(root_path, compiler_store)
    metadata = {
        "compiler_key": key,
        "compiler_sha256": compiler_sha,
        "compiler_store": str(compiler_store),
        "compiler_gc_root": str(root_path),
        "artifact": artifact,
        "artifact_zip_sha256": actual,
        "fetched_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    write_json(key_dir / "metadata.json", metadata)
    return compiler_store, metadata


def ensure_compiler(root, module, key):
    compiler, metadata = installed_compiler(root, key)
    if compiler is not None:
        add_root(root / GC_ROOTS / f"compiler-{key[-12:]}", compiler)
        return compiler, metadata
    cached = root / TOOLCHAIN / key / "compiler"
    if metadata is not None and cached.is_file() and sha256(cached) == metadata.get("compiler_sha256"):
        compiler_store = add_to_store(cached, f"rattle-compiler-{key[-12:]}")
        add_root(root / GC_ROOTS / f"compiler-{key[-12:]}", compiler_store)
        metadata["compiler_store"] = str(compiler_store)
        metadata["compiler_gc_root"] = str(root / GC_ROOTS / f"compiler-{key[-12:]}")
        write_json(root / TOOLCHAIN / key / "metadata.json", metadata)
        return compiler_store, metadata
    return fetch_compiler(root, module, key)


def compiler_file(root, metadata):
    return Path(metadata["compiler_store"])


def ensure_build_compiler(root, metadata):
    build = root / "rattle/build"
    build.mkdir(parents=True, exist_ok=True)
    target = build / "rattle"
    wanted = metadata["compiler_sha256"]
    if target.is_file() and not target.is_symlink():
        previous = sha256(target)
        if previous != wanted:
            fallback = root / TOOLCHAIN / "fallback" / previous
            fallback.mkdir(parents=True, exist_ok=True)
            backup = fallback / "rattle"
            if not backup.exists():
                shutil.copy2(target, backup)
                backup.chmod(0o755)
    if target.is_file() and sha256(target) == wanted:
        return
    temporary = target.with_name(target.name + ".new")
    shutil.copy2(compiler_file(root, metadata), temporary)
    temporary.chmod(0o755)
    os.replace(temporary, target)
    write_json(build / ".rattle-toolchain.json", {
        "compiler_key": metadata["compiler_key"],
        "compiler_sha256": wanted,
        "compiler_store": metadata["compiler_store"],
    })


def ensure_package(root, key, metadata, fhs):
    existing = (metadata or {}).get("package") or {}
    package_store = Path(existing.get("store", ""))
    if existing.get("store") and package_store.is_dir():
        add_root(root / GC_ROOTS / f"package-{key[-12:]}", package_store)
    else:
        out_dir = root / ARTIFACTS / f"package-{key[-12:]}"
        if out_dir.exists():
            shutil.rmtree(out_dir)
        out_dir.mkdir(parents=True)
        version = f"local-{key[-12:]}"
        packaging = root / ".nilirad/packaging"
        if packaging.exists():
            shutil.rmtree(packaging)
        packaging.mkdir(parents=True)
        try:
            # package.sh reads rattle/bazel-bin. Use a private prefix instead,
            # so this does not replace convenience links in the shared checkout.
            original = (root / "tools/install/package.sh").read_text(encoding="utf-8")
            marker = "built=$root/rattle/bazel-bin/library"
            if marker not in original:
                raise Failure("tools/install/package.sh no longer has the expected bazel-bin path")
            patched = packaging / "package.sh"
            patched.write_text(
                original.replace(
                    marker,
                    "built=$root/.nilirad/packaging/bazel-bin/library",
                ),
                encoding="utf-8",
            )
            patched.chmod(0o755)
            prefix = packaging / "bazel-"
            script = (
                'cd "$1" || exit; shift; '
                'export BAZEL_FLAGS="--symlink_prefix=$1"; shift; '
                'exec "$@"'
            )
            run([
                fhs, "-c", script, "rattle-package",
                str(root), str(prefix), str(patched), str(out_dir), version,
            ])
        finally:
            shutil.rmtree(packaging, ignore_errors=True)
        archive = out_dir / "rattle-x86_64-linux.tar.gz"
        sums = out_dir / "SHA256SUMS"
        if not archive.is_file() or not sums.is_file():
            raise Failure("package.sh did not produce the compiler package")
        expected = sums.read_text(encoding="utf-8").split()[0]
        if sha256(archive) != expected:
            raise Failure("package.sh's archive does not match its SHA256SUMS")
        with tarfile.open(archive, "r:gz") as bundle:
            members = bundle.getmembers()
            for member in members:
                name = Path(member.name)
                if name.is_absolute() or ".." in name.parts:
                    raise Failure(f"package archive has an unsafe path: {member.name}")
            unpack = Path(tempfile.mkdtemp(prefix="openrattle-package-", dir=str(out_dir)))
            bundle.extractall(unpack, filter="data")
        package_dir = unpack / "rattle-x86_64-linux"
        if not (package_dir / "rattle").is_file():
            raise Failure("the extracted compiler package has no rattle executable")
        if sha256(package_dir / "rattle") != metadata["compiler_sha256"]:
            raise Failure("the packaged compiler is not the compiler selected for this key")
        package_store = add_to_store(package_dir, "rattle-x86_64-linux")
        add_root(root / GC_ROOTS / f"package-{key[-12:]}", package_store)
        saved = root / ARTIFACTS / f"rattle-{key[-12:]}.tar.gz"
        shutil.copy2(archive, saved)
        existing = {
            "store": str(package_store),
            "gc_root": str(root / GC_ROOTS / f"package-{key[-12:]}"),
            "version": version,
            "archive": str(saved),
            "archive_sha256": expected,
        }
        metadata = metadata or {}
        metadata["package"] = existing
        write_json(root / TOOLCHAIN / key / "metadata.json", metadata)
        shutil.rmtree(out_dir)
        package_store = Path(existing["store"])
    toolchain = root / TOOLCHAIN
    key_dir = toolchain / key
    package_link = key_dir / "package"
    replace_symlink(package_link, package_store)
    replace_symlink(toolchain / "current", key_dir)
    return existing


def command_sync(root):
    module, key, head = compiler_state(root)
    compiler_store, metadata = ensure_compiler(root, module, key)
    ensure_build_compiler(root, metadata)
    print(f"compiler key: {key}")
    print(f"compiler artifact: {metadata['artifact']['source']} at {metadata['artifact']['commit']}")
    print(f"compiler sha256: {metadata['compiler_sha256']}")
    print(f"rattle/build/rattle: {root / 'rattle/build/rattle'}")
    print(f"checkout: {head}")


def command_package(root, fhs):
    module, key, head = compiler_state(root)
    _, metadata = ensure_compiler(root, module, key)
    ensure_build_compiler(root, metadata)
    package = ensure_package(root, key, metadata, fhs)
    print(f"compiler key: {key}")
    print(f"standalone package: {package['store']}")
    print(f"wrapper toolchain: {root / TOOLCHAIN / 'current'}")
    print("standalone builds are unproved; use the proof environment for checked builds.")


def command_prove(root, fhs, targets):
    if not targets:
        raise Failure("no Bazel targets given")
    if any(target in ("--unproved", "--define checked=off") for target in targets):
        raise Failure("the proof command does not accept unproved or unchecked Bazel flags")
    module, key, head = compiler_state(root)
    compiler, metadata = installed_compiler(root, key)
    if compiler is None:
        raise Failure(f"no compiler is installed for {key}; run the sync-compiler app first")
    add_root(root / GC_ROOTS / f"compiler-{key[-12:]}", compiler)
    target = root / "rattle/build/rattle"
    if not target.is_file() or target.is_symlink() or sha256(target) != metadata["compiler_sha256"]:
        raise Failure(
            "rattle/build/rattle is not the compiler for this source key; "
            "run the sync-compiler app first"
        )
    script = (
        'cd "$1/rattle" || exit; shift; '
        'exec bazel test --experimental_convenience_symlinks=ignore "$@"'
    )
    run([fhs, "-c", script, "rattle-proof", str(root), *targets])


def command_pin(root):
    module, key, head = compiler_state(root)
    _, metadata = ensure_compiler(root, module, key)
    artifact = metadata.get("artifact") or {}
    archive_sha256 = metadata.get("artifact_zip_sha256")
    if not archive_sha256:
        digest = artifact.get("digest", "")
        if digest.startswith("sha256:"):
            archive_sha256 = digest.removeprefix("sha256:")
    required = {
        "artifact id": artifact.get("id"),
        "artifact name": artifact.get("name"),
        "artifact archive SHA-256": archive_sha256,
    }
    missing = [name for name, value in required.items() if value is None]
    if missing:
        raise Failure("the compiler metadata has no " + ", ".join(missing))
    pin = {
        "schema": 1,
        "compiler_key": key,
        "compiler_sha256": metadata["compiler_sha256"],
        "artifact": {
            "repository": REPO,
            "id": artifact["id"],
            "name": artifact["name"],
            "archive_sha256": archive_sha256,
            "commit": artifact.get("commit", head),
            "run": artifact.get("run"),
            "source": artifact.get("source", "prebuilt compiler"),
        },
    }
    destination = root / "nix/toolchain.json"
    write_json(destination, pin)
    print(f"compiler key: {key}")
    print(f"compiler sha256: {pin['compiler_sha256']}")
    print(f"toolchain pin: {destination}")
    print(f"checkout: {head}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)
    sync = subparsers.add_parser("sync", help="install the matching compiler for this checkout")
    sync.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    package = subparsers.add_parser("package", help="build and cache the standalone compiler package")
    package.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    package.add_argument("--fhs", required=True)
    prove = subparsers.add_parser("prove", help="check the compiler key and run Bazel proofs")
    prove.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    prove.add_argument("--fhs", required=True)
    prove.add_argument("targets", nargs=argparse.REMAINDER)
    pin = subparsers.add_parser("pin", help="write the compiler pin for this checkout")
    pin.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    root = args.root.resolve()
    # The checkout may belong to the human, while a Nix app runs as the
    # invoking user. Let git read this one repository without changing the
    # user's configuration. The compiler-key helper also calls git.
    count = int(os.environ.get("GIT_CONFIG_COUNT", "0"))
    os.environ["GIT_CONFIG_COUNT"] = str(count + 1)
    os.environ[f"GIT_CONFIG_KEY_{count}"] = "safe.directory"
    os.environ[f"GIT_CONFIG_VALUE_{count}"] = str(root)
    try:
        if args.command == "sync":
            command_sync(root)
        elif args.command == "package":
            command_package(root, args.fhs)
        elif args.command == "prove":
            targets = args.targets[1:] if args.targets[:1] == ["--"] else args.targets
            command_prove(root, args.fhs, targets)
        elif args.command == "pin":
            command_pin(root)
    except Failure as error:
        print(f"rattle toolchain: {error}", file=sys.stderr)
        return 1
    except subprocess.CalledProcessError as error:
        print(f"rattle toolchain: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
