#!/usr/bin/env python3
# Copyright 2026 Open Rattle contributors
# SPDX-License-Identifier: Apache-2.0

"""Project-side wrapper for a proof-capable Rattle toolchain.

The wrapper selects targets and supplies the pinned compiler and Rattle source
to Bazel. It does not generate targets or proof rules. The project's BUILD
files remain the build description.
"""

import argparse
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path


class Failure(RuntimeError):
    pass


def _load_toolchain_helpers():
    path = Path(__file__).with_name("toolchain.py")
    spec = importlib.util.spec_from_file_location("openrattle_toolchain", path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


tc = _load_toolchain_helpers()
CACHE_SUFFIX = Path(".local/share/nix/rattle-toolchains")


def project_root(start):
    start = start.resolve()
    for folder in (start, *start.parents):
        if (folder / "MODULE.bazel").is_file():
            return folder
    raise Failure("run this command from inside a Rattle project (no MODULE.bazel found)")


def source_tree():
    value = os.environ.get("RATTLE_TOOLCHAIN_SOURCE")
    if not value:
        raise Failure("RATTLE_TOOLCHAIN_SOURCE is not set; run the command through the project toolchain")
    source = Path(value)
    if not (source / "rattle/MODULE.bazel").is_file():
        raise Failure(f"{source} is not a Rattle proof source")
    return source


def pin_path(source):
    return source / "toolchain.json"


def read_pin(source):
    path = pin_path(source)
    if not path.is_file():
        raise Failure(f"the toolchain source has no pin at {path}")
    pin = tc.read_json(path)
    for key in ("compiler_key", "compiler_sha256", "artifact"):
        if not pin.get(key):
            raise Failure(f"the toolchain pin has no {key}")
    return pin


def cache_directory():
    value = os.environ.get("RATTLE_TOOLCHAIN_CACHE")
    if value:
        return Path(value).expanduser()
    return Path.home() / CACHE_SUFFIX


def compiler_short(key):
    return key[-12:] if len(key) >= 12 else key


def cache_entry(cache, key):
    return cache / "compilers" / key


def cache_root(cache, key):
    return cache / "gc-roots" / ("compiler-" + compiler_short(key))


def verify_compiler(path, pin):
    path = Path(path)
    if not path.is_file():
        raise Failure(f"compiler file does not exist: {path}")
    actual = tc.sha256(path)
    expected = pin["compiler_sha256"]
    if actual != expected:
        raise Failure(
            f"compiler {path} is sha256:{actual}, not the pinned sha256:{expected}"
        )
    return path


def cached_compiler(cache, pin):
    entry = cache_entry(cache, pin["compiler_key"])
    metadata_path = entry / "metadata.json"
    if not metadata_path.is_file():
        return None
    try:
        metadata = tc.read_json(metadata_path)
    except (OSError, ValueError):
        return None
    if (
        metadata.get("compiler_key") != pin["compiler_key"]
        or metadata.get("compiler_sha256") != pin["compiler_sha256"]
    ):
        return None
    compiler = Path(metadata.get("compiler_store", ""))
    try:
        verify_compiler(compiler, pin)
    except (OSError, Failure):
        return None
    tc.add_root(cache_root(cache, pin["compiler_key"]), compiler)
    return compiler


def compiler_from_environment(pin):
    value = os.environ.get("RATTLE_COMPILER")
    if not value:
        return None
    path = Path(value).expanduser()
    if path.is_dir():
        path = path / "rattle"
    return verify_compiler(path, pin)


def fetch_compiler(cache, pin):
    artifact = pin["artifact"]
    for field in ("repository", "id", "archive_sha256"):
        if not artifact.get(field):
            raise Failure(f"the toolchain pin has no artifact {field}")
    entry = cache_entry(cache, pin["compiler_key"])
    entry.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="install-", dir=str(entry)))
    try:
        archive = work / "compiler.zip"
        endpoint = (
            f"repos/{artifact['repository']}/actions/artifacts/{artifact['id']}/zip"
        )
        try:
            tc.gh_download(endpoint, archive)
        except (tc.Failure, OSError) as error:
            raise Failure(
                "could not download the pinned compiler; set RATTLE_COMPILER to a "
                "compiler file with the pinned SHA-256, or provide working gh access: "
                f"{error}"
            ) from error
        actual = tc.sha256(archive)
        if actual != artifact["archive_sha256"]:
            raise Failure(
                f"compiler archive is sha256:{actual}, not the pinned "
                f"sha256:{artifact['archive_sha256']}"
            )
        compiler_file = work / "rattle"
        tc.extract_compiler(archive, compiler_file)
        actual = tc.sha256(compiler_file)
        if actual != pin["compiler_sha256"]:
            raise Failure(
                f"downloaded compiler is sha256:{actual}, not the pinned "
                f"sha256:{pin['compiler_sha256']}"
            )
        compiler_store = tc.add_to_store(
            compiler_file, "rattle-compiler-" + compiler_short(pin["compiler_key"])
        )
        tc.add_root(cache_root(cache, pin["compiler_key"]), compiler_store)
        tc.write_json(
            entry / "metadata.json",
            {
                "compiler_key": pin["compiler_key"],
                "compiler_sha256": pin["compiler_sha256"],
                "compiler_store": str(compiler_store),
                "artifact": artifact,
            },
        )
        return compiler_store
    finally:
        shutil.rmtree(work, ignore_errors=True)


def ensure_compiler(source=None, install=False):
    source = source or source_tree()
    pin = read_pin(source)
    compiler = compiler_from_environment(pin)
    if compiler is not None:
        return pin, compiler

    cache = cache_directory()
    compiler = cached_compiler(cache, pin)
    if compiler is not None:
        return pin, compiler

    if install:
        print(
            f"rattle: installing pinned compiler {pin['compiler_key']}",
            file=sys.stderr,
            flush=True,
        )
    compiler = fetch_compiler(cache, pin)
    return pin, compiler


def install_compiler(args):
    source = source_tree()
    pin = read_pin(source)
    if args.source_compiler:
        compiler_file = Path(args.source_compiler).expanduser()
        if compiler_file.is_dir():
            compiler_file = compiler_file / "rattle"
        verify_compiler(compiler_file, pin)
        cache = cache_directory()
        entry = cache_entry(cache, pin["compiler_key"])
        entry.mkdir(parents=True, exist_ok=True)
        compiler_store = tc.add_to_store(
            compiler_file, "rattle-compiler-" + compiler_short(pin["compiler_key"])
        )
        tc.add_root(cache_root(cache, pin["compiler_key"]), compiler_store)
        tc.write_json(
            entry / "metadata.json",
            {
                "compiler_key": pin["compiler_key"],
                "compiler_sha256": pin["compiler_sha256"],
                "compiler_store": str(compiler_store),
                "artifact": pin["artifact"],
            },
        )
        print(compiler_store)
        return 0
    _, compiler = ensure_compiler(source, install=True)
    print(compiler)
    return 0


def target_defaults(name, fallback):
    value = os.environ.get(name)
    if value is None:
        return fallback
    try:
        targets = json.loads(value)
    except json.JSONDecodeError as error:
        raise Failure(f"{name} is not valid JSON: {error}") from error
    if not isinstance(targets, list) or not all(isinstance(it, str) for it in targets):
        raise Failure(f"{name} has to be a JSON list of target labels")
    return targets


def target_has_unproved_suffix(label):
    name = label.rsplit(":", 1)[-1]
    return name.endswith(".unproved") or ".unproved." in name


def parse_build(targets, unproved):
    if unproved:
        if targets:
            mapped = []
            for label in targets:
                if "*" in label or "..." in label:
                    raise Failure(
                        "with --unproved, name labels rather than wildcard target patterns"
                    )
                if ":" not in label:
                    raise Failure(
                        f"cannot map {label} to an unproved target; use //package:target"
                    )
                if not target_has_unproved_suffix(label):
                    label += ".unproved"
                mapped.append(label)
            targets = mapped
        else:
            targets = target_defaults("RATTLE_UNPROVED_TARGETS_JSON", [])
            if not targets:
                raise Failure(
                    "--unproved needs targets: pass labels or set unprovedTargets in flake.nix"
                )
    else:
        if targets:
            for label in targets:
                if target_has_unproved_suffix(label):
                    raise Failure(
                        f"{label} is an unproved target; pass --unproved to build it"
                    )
        else:
            targets = target_defaults("RATTLE_DEFAULT_TARGETS_JSON", ["//..."])
            if not targets:
                raise Failure("the project has no default targets")
    return targets


def parse_build_arguments(arguments):
    unproved = False
    targets = []
    for argument in arguments:
        if argument == "--unproved":
            unproved = True
        elif argument.startswith("-"):
            raise Failure(f"unknown build option {argument}")
        else:
            targets.append(argument)
    return parse_build(targets, unproved)


def write_bazelrc(project, source, compiler):
    module = source / "rattle"
    if not (module / "MODULE.bazel").is_file():
        raise Failure(f"the pinned Rattle module is missing at {module}")
    directory = project / ".rattle"
    directory.mkdir(parents=True, exist_ok=True)
    destination = directory / "toolchain.bazelrc"
    common = [
        f"--override_module=rattle={module}",
        f"--repo_env=RATTLE_COMPILER={compiler}",
        "--@rattle//bazel:rattle=@rattle_compiler//:rattle",
    ]
    lines = [
        "# Generated by the pinned Rattle project toolchain. Do not edit.",
        "# The project's own .bazelrc is still read by Bazel.",
    ]
    for command in ("build", "test", "run"):
        lines += [f"{command} {flag}" for flag in common]
    # Query commands need the module override but do not apply build settings or
    # instantiate the compiler repository.
    lines.append(f"query --override_module=rattle={module}")
    lines.append(f"cquery --override_module=rattle={module}")
    lines.append(f"aquery --override_module=rattle={module}")
    temporary = destination.with_name(destination.name + ".new")
    temporary.write_text("\n".join(lines) + "\n", encoding="utf-8")
    os.replace(temporary, destination)
    return destination


def run_bazel(project, arguments, compiler, bazelrc):
    tools = os.environ.get("RATTLE_TOOLS")
    if not tools:
        raise Failure("RATTLE_TOOLS is not set; run through the project toolchain")
    if not Path(tools).is_file():
        raise Failure(f"Rattle tools environment is missing: {tools}")
    cwd = Path.cwd()
    if not cwd.is_dir():
        raise Failure(f"working directory is missing: {cwd}")
    script = (
        'cd "$1" || exit; shift; '
        'rc="$1"; shift; root="$1"; shift; '
        'exec bazel --bazelrc="$rc" --output_user_root="$root" "$@"'
    )
    output_root = os.environ.get("RATTLE_BAZEL_OUTPUT_ROOT") or str(
        cache_directory() / "bazel"
    )
    env = os.environ.copy()
    env["RATTLE_COMPILER"] = str(compiler)
    argv = [
        tools,
        "-c",
        script,
        "rattle-bazel",
        str(cwd),
        str(bazelrc),
        output_root,
        *arguments,
    ]
    result = subprocess.run(argv, env=env)
    return result.returncode


def prepare_project(project):
    source = source_tree()
    pin, compiler = ensure_compiler(source, install=True)
    bazelrc = write_bazelrc(project, source, compiler)
    return source, pin, compiler, bazelrc


def command_build(args):
    project = project_root(Path.cwd())
    targets = parse_build_arguments(args)
    unproved = "--unproved" in args
    _, _, compiler, bazelrc = prepare_project(project)
    if unproved:
        print(
            "rattle: --unproved selected; proof checking is disabled and this "
            "build makes no guarantee",
            file=sys.stderr,
            flush=True,
        )
    else:
        print("rattle: building with Rattle proof checking enabled", file=sys.stderr, flush=True)
    return run_bazel(project, ["build", *targets], compiler, bazelrc)


def command_bazel(args):
    project = project_root(Path.cwd())
    _, _, compiler, bazelrc = prepare_project(project)
    return run_bazel(project, args, compiler, bazelrc)


def find_toolchain_ref(explicit):
    if explicit:
        return explicit
    value = os.environ.get("RATTLE_TOOLCHAIN_FLAKE_REF")
    if value:
        return value
    result = subprocess.run(
        [
            os.environ.get("RATTLE_GIT", "git"),
            "-c",
            "safe.directory=*",
            "rev-parse",
            "--show-toplevel",
        ],
        capture_output=True,
        text=True,
    )
    if result.returncode == 0:
        root = Path(result.stdout.strip())
        if (root / "flake.nix").is_file() and (root / "nix/toolchain.json").is_file():
            return "path:" + str(root)
    detail = (result.stderr or result.stdout).strip()
    raise Failure(
        "name the toolchain flake with --toolchain-ref, for example "
        "--toolchain-ref path:/path/to/openrattle (working directory "
        f"{Path.cwd()}, git: {detail or 'no checkout found'})"
    )


def copy_template(template, destination, name, toolchain_ref):
    for root, folders, files in os.walk(template):
        root_path = Path(root)
        folders[:] = sorted(it for it in folders if it not in (".git",))
        relative_root = root_path.relative_to(template)
        target_root = destination / relative_root
        target_root.mkdir(parents=True, exist_ok=True)
        for filename in sorted(files):
            source = root_path / filename
            target = target_root / filename
            if source.is_symlink():
                os.symlink(os.readlink(source), target)
                continue
            data = source.read_text(encoding="utf-8")
            data = data.replace("__PROJECT_NAME__", name)
            data = data.replace("__TOOLCHAIN_REF__", json.dumps(toolchain_ref))
            target.write_text(data, encoding="utf-8")
            shutil.copymode(source, target)


def command_new(arguments):
    parser = argparse.ArgumentParser(prog="rattle new", description=__doc__)
    parser.add_argument("path", type=Path)
    parser.add_argument("--name")
    parser.add_argument("--toolchain-ref")
    parser.add_argument("--no-lock", action="store_true")
    args = parser.parse_args(arguments)

    template_value = os.environ.get("RATTLE_TEMPLATE_DIR")
    if not template_value:
        raise Failure("RATTLE_TEMPLATE_DIR is not set")
    template = Path(template_value)
    if not template.is_dir():
        raise Failure(f"the project template is missing at {template}")

    destination = args.path.expanduser().resolve()
    if destination.exists():
        if not destination.is_dir() or any(destination.iterdir()):
            raise Failure(f"{destination} already exists and is not empty")
    name = args.name or destination.name.replace("-", "_")
    if not re.fullmatch(r"[a-z][a-z0-9_]*", name):
        raise Failure(
            f"{name!r} is not a Rattle crate name; use lowercase letters, digits and underscores"
        )
    toolchain_ref = find_toolchain_ref(args.toolchain_ref)
    destination.mkdir(parents=True, exist_ok=True)
    copy_template(template, destination, name, toolchain_ref)

    if not args.no_lock:
        lock = subprocess.run(["nix", "flake", "lock"], cwd=destination)
        if lock.returncode != 0:
            print(
                "rattle: the project files are ready, but 'nix flake lock' failed; "
                "run it in the project before continuing",
                file=sys.stderr,
            )
    print(f"created {destination}")
    print(f"project target: //:{name}")
    print(f"unproved target: //:{name}.unproved")
    print("next:")
    print(f"  cd {destination}")
    print(f"  nix run .#build")
    print(f"  nix run .#build -- --unproved")
    return 0


def print_help():
    print(
        "usage: rattle COMMAND [ARGS...]\n\n"
        "commands:\n"
        "  build [--unproved] [TARGET...]  build the project with Bazel\n"
        "  bazel [ARGS...]                 run Bazel with the pinned toolchain\n"
        "  new PATH [--name NAME]          scaffold a project\n"
        "  install-compiler [--from FILE]  install the pinned compiler\n"
        "  help                            show this help"
    )


def main(argv):
    try:
        if not argv or argv[0] in ("help", "-h", "--help"):
            print_help()
            return 0
        command, args = argv[0], argv[1:]
        if command == "build":
            return command_build(args)
        if command == "bazel":
            return command_bazel(args)
        if command == "new":
            return command_new(args)
        if command == "install-compiler":
            parser = argparse.ArgumentParser(prog="rattle install-compiler")
            parser.add_argument("--from", dest="source_compiler")
            return install_compiler(parser.parse_args(args))
        raise Failure(f"unknown command {command}")
    except Failure as error:
        print(f"rattle: {error}", file=sys.stderr)
        return 1
    except (tc.Failure, OSError) as error:
        print(f"rattle: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
