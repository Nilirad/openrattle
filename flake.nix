{
  description = "Pinned build, proof, and project environment for Open Rattle";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
    rust-overlay = {
      url = "github:oxalica/rust-overlay";
      inputs.nixpkgs.follows = "nixpkgs";
    };
  };

  outputs = { self, nixpkgs, rust-overlay }:
    let
      system = "x86_64-linux";
      pkgs = import nixpkgs {
        inherit system;
        overlays = [ rust-overlay.overlays.default ];
      };

      # The compiler's stage 0 reads antt/rust-toolchain.toml. Give Cargo that
      # exact toolchain, and the musl target that bootstrap.sh links against.
      rust = pkgs.rust-bin.nightly."2026-08-15".minimal.override {
        extensions = [ "clippy" "rustfmt" ];
        targets = [ "x86_64-unknown-linux-musl" ];
      };

      # The repository pins Bazel 9.3.1, which is newer than nixpkgs' bazel_9.
      # Run the official release binary with the glibc and libstdc++ that the
      # FHS environment supplies.
      bazelSrc = pkgs.fetchurl {
        url = "https://github.com/bazelbuild/bazel/releases/download/9.3.1/bazel-9.3.1-linux-x86_64";
        hash = "sha256-f3dbVLvsSH768PSczaHS7QLNNPWC7f3Wru7HbjnvWFw=";
      };
      bazel = pkgs.runCommand "bazel-9.3.1" { } ''
        install -Dm755 ${bazelSrc} $out/bin/bazel
      '';

      # The bootstrap scripts and their nested scripts use #!/bin/bash. NixOS
      # has no /bin/bash, so provide a conventional filesystem to run them in.
      tools = pkgs.buildFHSEnv {
        name = "rattle-tools";
        targetPkgs = ps: with ps; [
          rust
          bazel
          gcc
          gnumake
          pkg-config
          git
          cacert
          zlib
          openssl
          libxml2
          ncurses
        ];
        profile = ''
          export SSL_CERT_FILE=/etc/ssl/certs/ca-bundle.crt
          export NIX_SSL_CERT_FILE="$SSL_CERT_FILE"
        '';
        runScript = "bash";
      };

      # The repository checks use test fixtures with #!/bin/bash. Node runs the
      # site tests, and actionlint checks the workflow files. Keep this FHS
      # environment separate so the bootstrap environment stays unchanged.
      checkTools = pkgs.buildFHSEnv {
        name = "rattle-check-tools";
        targetPkgs = ps: with ps; [
          rust
          python3
          nodejs
          actionlint
          gcc
          gnumake
          pkg-config
          git
          cacert
          zlib
          openssl
          libxml2
          ncurses
          coreutils
          gnugrep
          findutils
          gnused
          gawk
          diffutils
          which
        ];
        profile = ''
          export SSL_CERT_FILE=/etc/ssl/certs/ca-bundle.crt
          export NIX_SSL_CERT_FILE="$SSL_CERT_FILE"
          export LC_ALL=C
        '';
        runScript = "bash";
      };

      # These wrappers run in the caller's checkout so that build output stays
      # in the working tree. Inside the FHS environment they use its bash.
      bootstrap = pkgs.writeShellScriptBin "rattle-bootstrap" ''
        root="$(${pkgs.git}/bin/git rev-parse --show-toplevel 2>/dev/null || pwd)"
        if [ ! -f "$root/rattle/bootstrap.sh" ]; then
          echo "error: run this from inside the Open Rattle checkout" >&2
          exit 2
        fi
        exec ${tools}/bin/rattle-tools -c '
          cd "$1" || exit
          shift
          exec ./rattle/bootstrap.sh "$@"
        ' rattle "$root" "$@"
      '';

      hello = pkgs.writeShellScriptBin "rattle-hello" ''
        root="$(${pkgs.git}/bin/git rev-parse --show-toplevel 2>/dev/null || pwd)"
        if [ ! -f "$root/rattle/tests/programs/hello/BUILD.bazel" ]; then
          echo "error: run this from inside the Open Rattle checkout" >&2
          exit 2
        fi
        if [ ! -x "$root/rattle/build/rattle" ]; then
          echo "error: the compiler is not built; run 'nix run .#bootstrap' first" >&2
          exit 2
        fi
        exec ${tools}/bin/rattle-tools -c '
          cd "$1/rattle" || exit
          shift
          # Do not replace the convenience links in the shared checkout.
          exec bazel run --experimental_convenience_symlinks=ignore //tests/programs/hello -- "$@"
        ' rattle "$root" "$@"
      '';

      rattle = pkgs.writeShellScriptBin "rattle" ''
        root="$(${pkgs.git}/bin/git rev-parse --show-toplevel 2>/dev/null || pwd)"
        if [ ! -x "$root/rattle/build/rattle" ]; then
          echo "error: the compiler is not built; run 'nix run .#bootstrap' first" >&2
          exit 2
        fi
        exec ${tools}/bin/rattle-tools -c '
          cd "$1" || exit
          shift
          exec ./rattle/build/rattle "$@"
        ' rattle "$root" "$@"
      '';

      shell = pkgs.writeShellScriptBin "rattle-shell" ''
        exec ${tools}/bin/rattle-tools -c 'exec bash'
      '';

      # Run the repository checks in the FHS environment.
      check = pkgs.writeShellScriptBin "rattle-check" ''
        root="$(${pkgs.git}/bin/git rev-parse --show-toplevel 2>/dev/null || pwd)"
        if [ ! -f "$root/tools/check.py" ]; then
          echo "error: run this from inside the Open Rattle checkout" >&2
          exit 2
        fi
        exec ${checkTools}/bin/rattle-check-tools -c '
          cd "$1" || exit
          shift
          exec python3 tools/check.py "$@"
        ' check "$root" "$@"
      '';

      # A source tree for projects that prove programs against this checkout.
      # The compiler itself is installed separately and must match the pin.
      rattleProofSource = pkgs.runCommand "rattle-toolchain-source" {
        nativeBuildInputs = [ pkgs.python3 pkgs.git ];
      } ''
        python3 ${./nix/prepare_toolchain_source.py} \
          --source "${self}" \
          --output "$out" \
          --pin ${./nix/toolchain.json}
      '';

      projectCli = import ./nix/project-cli.nix { inherit pkgs; };

      newProject = pkgs.writeShellScriptBin "rattle-new" ''
        export RATTLE_TEMPLATE_DIR=${./nix/templates/project}
        export RATTLE_GIT=${pkgs.git}/bin/git
        exec ${projectCli}/bin/rattle-project new "$@"
      '';

      pinToolchain = pkgs.writeShellScriptBin "rattle-pin-toolchain" ''
        export PATH=${pkgs.git}/bin:$PATH
        root="$(${pkgs.git}/bin/git -c safe.directory='*' rev-parse --show-toplevel 2>/dev/null || pwd)"
        if [ ! -f "$root/nix/toolchain.py" ]; then
          echo "error: run this from inside the Open Rattle checkout" >&2
          exit 2
        fi
        exec ${pkgs.python3}/bin/python3 "$root/nix/toolchain.py" pin --root "$root"
      '';

      mkProject = import ./nix/project.nix {
        inherit pkgs system tools projectCli;
        proofSource = rattleProofSource;
      };

      toolchainUnitTests = pkgs.runCommand "rattle-toolchain-unit-tests" {
        nativeBuildInputs = [ pkgs.python3 ];
      } ''
        export PYTHONDONTWRITEBYTECODE=1
        cd ${self}
        python3 nix/tests/test_project_toolchain.py
        touch $out
      '';

      # The compiler is a prebuilt CI artifact fetched by nix/toolchain.py.
      # These packages are local development references: they run that cached
      # toolchain instead of building or copying a compiler into the store.
      toolchain = "/home/nilirad/dev/openrattle/.nilirad/toolchain/current";

      rattlePackage = pkgs.writeShellScriptBin "rattle" ''
        toolchain="''${RATTLE_TOOLCHAIN:-${toolchain}}"
        if [ ! -x "$toolchain/package/rattle" ]; then
          echo "rattle: no compiler toolchain at $toolchain/package" >&2
          echo "rattle: run 'nix run .#package-compiler' in the Open Rattle checkout" >&2
          exit 2
        fi
        exec "$toolchain/package/rattle" "$@"
      '';

      cargoRattlePackage = pkgs.writeShellScriptBin "cargo-rattle" ''
        toolchain="''${RATTLE_TOOLCHAIN:-${toolchain}}"
        if [ ! -x "$toolchain/package/cargo-rattle" ]; then
          echo "cargo-rattle: no compiler toolchain at $toolchain/package" >&2
          echo "cargo-rattle: run 'nix run .#package-compiler' in the Open Rattle checkout" >&2
          exit 2
        fi
        export RATTLE_COMPILER="$toolchain/package"
        exec ${pkgs.python3}/bin/python3 "$toolchain/package/cargo-rattle" "$@"
      '';

      syncCompiler = pkgs.writeShellScriptBin "rattle-sync-compiler" ''
        root="$(${pkgs.git}/bin/git rev-parse --show-toplevel 2>/dev/null || pwd)"
        if [ ! -f "$root/nix/toolchain.py" ]; then
          echo "error: run this from inside the Open Rattle checkout" >&2
          exit 2
        fi
        exec ${pkgs.python3}/bin/python3 "$root/nix/toolchain.py" sync --root "$root"
      '';

      packageCompiler = pkgs.writeShellScriptBin "rattle-package-compiler" ''
        root="$(${pkgs.git}/bin/git rev-parse --show-toplevel 2>/dev/null || pwd)"
        if [ ! -f "$root/nix/toolchain.py" ]; then
          echo "error: run this from inside the Open Rattle checkout" >&2
          exit 2
        fi
        exec ${pkgs.python3}/bin/python3 "$root/nix/toolchain.py" package \
          --root "$root" --fhs "${tools}/bin/rattle-tools"
      '';

      proof = pkgs.writeShellScriptBin "rattle-proof" ''
        root="$(${pkgs.git}/bin/git rev-parse --show-toplevel 2>/dev/null || pwd)"
        if [ ! -f "$root/nix/toolchain.py" ]; then
          echo "error: run this from inside the Open Rattle checkout" >&2
          exit 2
        fi
        exec ${pkgs.python3}/bin/python3 "$root/nix/toolchain.py" prove \
          --root "$root" --fhs "${tools}/bin/rattle-tools" -- "$@"
      '';

      app = program: { type = "app"; inherit program; };
    in {
      packages.${system} = {
        default = rattlePackage;
        rattle = rattlePackage;
        cargo-rattle = cargoRattlePackage;
        rattle-tools = tools;
        rattle-check-tools = checkTools;
        rattle-check = check;
        rattle-toolchain-source = rattleProofSource;
        rattle-project-cli = projectCli;
      };

      apps.${system} = {
        bootstrap = app "${bootstrap}/bin/rattle-bootstrap";
        hello = app "${hello}/bin/rattle-hello";
        rattle = app "${rattle}/bin/rattle";
        shell = app "${shell}/bin/rattle-shell";
        check = app "${check}/bin/rattle-check";
        sync-compiler = app "${syncCompiler}/bin/rattle-sync-compiler";
        package-compiler = app "${packageCompiler}/bin/rattle-package-compiler";
        proof = app "${proof}/bin/rattle-proof";
        new = app "${newProject}/bin/rattle-new";
        pin-toolchain = app "${pinToolchain}/bin/rattle-pin-toolchain";
      };

      lib = {
        inherit mkProject;
      };

      checks.${system} = {
        toolchain-unit = toolchainUnitTests;
        toolchain-source = rattleProofSource;
      };
    };
}
