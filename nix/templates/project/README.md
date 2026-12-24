# __PROJECT_NAME__

A Rattle program with proof checking through Bazel and a pinned Nix toolchain.

## Commands

From this directory:

```sh
nix run .#build
nix develop
rattle build
```

`build` checks every proof needed by every selected target. A failed proof
fails the command.

Use `--unproved` only for quick iteration:

```sh
nix run .#build -- --unproved
rattle build --unproved
```

An unproved build checks no proof and gives no guarantee. It uses the same
source and compiler, through the target `//:__PROJECT_NAME__.unproved`.

For direct Bazel:

```sh
nix run .#bazel -- build //:__PROJECT_NAME__
rattle bazel build //:__PROJECT_NAME__
```

The Bazel wrapper supplies the pinned Rattle source and compiler. It does not
change proof checking or target definitions.

## Layout

- `BUILD.bazel` defines the proved target and its manual unproved target.
- `src/main.rt` contains the program. `proofs/Lib.antt` holds the default proof
  tactic; add other proofs and `specs/` files beside it.
- `MODULE.bazel` pins the project's Bazel dependencies and registers the Rust
  toolchain that Rattle's AnTT builds use.
- `.bazelignore` keeps generated `.rattle` and Bazel output links out of
  `//...` builds.
- `flake.nix` pins the Rattle toolchain. Update it with `nix flake update rattle`.

To add another program, use a new package directory with its own `BUILD.bazel`
and source files, and declare its proved and unproved targets. The unproved
target needs `proved = False` and `tags = ["manual"]`. Then add it to
`unprovedTargets` in `flake.nix` if `rattle build --unproved` should include it
without an explicit label.

## Trust

The default build trusts the project's Bazel files and the pinned Rattle
rules, logic, standard library, and compiler. Do not add someone else's Bazel
module as a source of Rattle crates; use Rattle packages instead. The compiler
is installed on first use only after its SHA-256 matches the toolchain pin.
If the CI artifact is unavailable, set `RATTLE_COMPILER` to a matching compiler
file or package directory. The first proof build also fetches Bazel's modules
and Rust toolchain. The compiler and Bazel caches live under
`~/.local/share/nix/rattle-toolchains`; the generated `.rattle` directory is
not part of the project.
