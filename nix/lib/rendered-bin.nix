{
  lib,
  pkgs,
  profile,
}:
let
  capabilities = import ./profiles.nix { inherit profile; };
  template = import ./template.nix { inherit lib; };
  renderedVolctl = template.renderTemplate {
    conditions.".is_macbook" = capabilities.isMacbook;
  } (builtins.readFile ../../bin/executable_volctl.sh.tmpl);
in
{
  "executable_volctl.sh.tmpl" = pkgs.writeText "volctl.sh" renderedVolctl;
}
