# Copyright 2026 Open Rattle contributors
# SPDX-License-Identifier: Apache-2.0

"""Make the compiler selected by the Nix wrapper available to Rattle rules."""

def _rattle_compiler_impl(rctx):
    version = rctx.os.environ.get("RATTLE_COMPILER", "")
    if not version:
        fail(
            "RATTLE_COMPILER is not set. Run Bazel through the project toolchain, " +
            "from its development shell or its Nix apps.",
        )
    if not rctx.path(version).exists:
        fail("the compiler at %s does not exist" % version)
    rctx.symlink(version, "compiler")
    rctx.file(
        "BUILD.bazel",
        """genrule(
    name = "rattle",
    srcs = ["compiler"],
    outs = ["rattle.bin"],
    cmd = "cp $< $@",
    executable = True,
    visibility = ["//visibility:public"],
)
""",
    )

rattle_compiler = repository_rule(
    implementation = _rattle_compiler_impl,
    environ = ["RATTLE_COMPILER"],
    local = True,
)
