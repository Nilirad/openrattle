{
  description = "A proved Rattle project";

  inputs.rattle.url = __TOOLCHAIN_REF__;

  outputs = { self, rattle }: rattle.lib.mkProject {
    defaultTargets = [ "//..." ];
    unprovedTargets = [ "//:__PROJECT_NAME__.unproved" ];
  };
}
