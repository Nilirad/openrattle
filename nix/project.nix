{ pkgs, system, proofSource, tools, projectCli }:
{ defaultTargets ? [ "//..." ], unprovedTargets ? [ ] }:
let
  lib = pkgs.lib;
  app = program: { type = "app"; inherit program; };

  environment = ''
    export RATTLE_TOOLCHAIN_SOURCE=${lib.escapeShellArg "${proofSource}"}
    export RATTLE_TOOLS=${lib.escapeShellArg "${tools}/bin/rattle-tools"}
    export RATTLE_DEFAULT_TARGETS_JSON=${lib.escapeShellArg (builtins.toJSON defaultTargets)}
    export RATTLE_UNPROVED_TARGETS_JSON=${lib.escapeShellArg (builtins.toJSON unprovedTargets)}
  '';

  rattle = pkgs.writeShellScriptBin "rattle" ''
    ${environment}
    exec ${projectCli}/bin/rattle-project "$@"
  '';

  bazel = pkgs.writeShellScriptBin "bazel" ''
    ${environment}
    exec ${projectCli}/bin/rattle-project bazel "$@"
  '';

  build = pkgs.writeShellScriptBin "rattle-build" ''
    exec ${rattle}/bin/rattle build "$@"
  '';

  bazelApp = pkgs.writeShellScriptBin "rattle-bazel" ''
    exec ${bazel}/bin/bazel "$@"
  '';
in
{
  apps.${system} = {
    default = app "${build}/bin/rattle-build";
    build = app "${build}/bin/rattle-build";
    bazel = app "${bazelApp}/bin/rattle-bazel";
  };

  devShells.${system}.default = pkgs.mkShell {
    packages = [ rattle bazel ];
    shellHook = ''
      echo "Rattle project: 'rattle build' checks proofs; 'rattle build --unproved' skips them." >&2
    '';
  };
}
