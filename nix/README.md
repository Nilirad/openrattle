# Open Rattle compiler and proof environment

The Nix outputs no longer compile the compiler. They use a prebuilt compiler
whose source key matches the checkout, and they keep it in the Nix store under
an explicit garbage-collection root.

## Projects outside this checkout

The flake also supplies a proof-capable toolchain for Bazel projects:

```sh
nix run .#new -- ../myapp
cd ../myapp
nix run .#build
```

`new` writes a project that pins this checkout as its `rattle` flake input. Its
Bazel module uses the pinned Rattle rules and proof data. `build` runs Bazel
with proof checking enabled, so a failed proof fails the command. These
commands skip proof checking:

```sh
nix run .#build -- --unproved
nix develop
rattle build --unproved
```

Run `new` from this checkout, or give it a toolchain reference with
`--toolchain-ref path:/path/to/openrattle` (or a Git flake reference) when
running it elsewhere.

An unproved build chooses explicit `proved = False` targets. It uses the same
Rattle source, compiler, and Bazel files. It prints a warning and makes no
claim about the program.

The development shell also supplies `rattle` and `bazel`. Direct Bazel uses the
same source and compiler:

```sh
rattle bazel build //:myapp
```

A project flake can also be written by hand:

```nix
{
  inputs.rattle.url = "path:/home/nilirad/dev/openrattle";
  outputs = { rattle, ... }: rattle.lib.mkProject {
    defaultTargets = [ "//..." ];
    unprovedTargets = [ "//:myapp.unproved" ];
  };
}
```

The toolchain input must be updated deliberately with
`nix flake update rattle`. Commit a Git revision instead of the path for a
project that other machines must build.

### What the project toolchain checks

`nix/toolchain.json` pins a compiler key, compiler SHA-256, and CI artifact.
The Nix source package contains the Rattle module, its logic, its standard
library proofs, the AnTT sources, and the x86 model. Its build computes the
compiler key from those files with the repository's own
`.github/scripts/compiler_key.py` rules and fails if the result differs from
the pin.

The project wrapper verifies the compiler SHA-256 before every Bazel
invocation. If the compiler cache is empty, it downloads the pinned artifact
through `gh`, verifies the archive and compiler hashes, imports the compiler
into the Nix store, and roots it. It never builds a compiler. If the artifact
is unavailable, set `RATTLE_COMPILER` to a compiler file or package directory
with the pinned SHA-256.

The wrapper supplies the Rattle module and compiler through Bazel flags. It
does not generate targets, change `proved` attributes, or rewrite BUILD files.
The project's `BUILD.bazel` remains the source of truth, and an unproved
target is kept out of normal builds with the `manual` tag.

The generated `.rattle/toolchain.bazelrc` holds the toolchain flags for the
wrapper. Bazel state, downloaded modules, and its output bases live under the
shared `$HOME/.local/share/nix/rattle-toolchains/bazel` directory; this keeps
them out of the project. The project `.rattle` directory is ignored by Git
and `.bazelignore`.

After changing compiler inputs in this checkout, regenerate the pin with:

```sh
nix run .#pin-toolchain
```

The command uses the existing compiler acquisition path and refuses
uncommitted compiler inputs. Update and commit the pin with the source change.

## Commands

Run these from the checkout:

```sh
nix run .#check -- --before-ci
```

This runs `tools/check.py` inside a pinned FHS environment that supplies
`/bin/bash`, Python, Node.js and `actionlint`. Omit `--before-ci` to run the
full check; that still includes the long AnTT and stack jobs.

```sh
nix run .#sync-compiler
```

This finds the compiler for the checkout's compiler source key, preferring the
project's pinned source build and then the successful main CI run for those
sources. It verifies the artifact, imports it into the Nix store, roots it, and
installs it as `rattle/build/rattle` for Bazel. It never runs `bootstrap.sh`.
If no matching prebuilt compiler exists, it stops.

```sh
nix run .#package-compiler
```

This builds the official standalone compiler package with
`tools/install/package.sh`, imports and roots it, and updates
`.nilirad/toolchain/current`. That package is for running programs without
proofs, as the upstream package is. Its standard library has no proofs.

```sh
nix run .#proof -- //compiler:proved //compiler:verdicts
```

This checks that the checkout and `rattle/build/rattle` match the same compiler
key, then runs the given Bazel tests inside the pinned FHS environment. Proof
checking stays in Bazel with the current source. The proof command refuses
compiler inputs with uncommitted changes. It does not run a compiler bootstrap.

## Other Nix environments

`packages.<system>.rattle` and `packages.<system>.cargo-rattle` are small
wrappers over `.nilirad/toolchain/current/package`. They let another
development shell use the cached compiler without rebuilding it. They are local
references: `RATTLE_TOOLCHAIN` can name another toolchain directory, but they
are not portable packages for another machine. The upstream signed release
installer is the portable route.

## Cache and roots

- `.nilirad/toolchain/<key>/` holds the selected compiler metadata and links.
- `.nilirad/toolchain/current` points to the selected compiler key.
- `.nilirad/gc-roots/` holds the compiler and package roots.
- `.nilirad/artifacts/` holds the downloaded artifact and package archive.
- `/nix` and the workspace are on persistent ZFS datasets.

The compiler and package are GC-rooted, so `nix-collect-garbage` and a reboot
do not remove them. Deleting `.nilirad` removes the roots.

The old source-built compiler and its GC roots are kept as a fallback. The
source-building Nix derivation was removed so no ordinary Nix command can start
a two-hour compiler bootstrap.

## Limits

The compiler is pinned by content hash but is installed at run time. A machine
without the CI artifact or a matching local compiler cannot prove a project
until a compiler release or another durable distribution exists. The first
Bazel build also fetches its modules and Rust toolchain. Rattle currently
targets x86-64 Linux.
