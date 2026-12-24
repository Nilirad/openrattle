{ pkgs }:
pkgs.runCommand "rattle-project-cli" { } ''
  install -d $out/lib $out/bin
  install -m 0644 ${./project_toolchain.py} $out/lib/project_toolchain.py
  install -m 0644 ${./toolchain.py} $out/lib/toolchain.py
  cat > $out/bin/rattle-project <<EOF
#!${pkgs.runtimeShell}
exec ${pkgs.python3}/bin/python3 $out/lib/project_toolchain.py "\$@"
EOF
  chmod 0755 $out/bin/rattle-project
''
