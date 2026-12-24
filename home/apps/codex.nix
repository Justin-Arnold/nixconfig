{ inputs, lib, pkgs, ... }:

let
  codexCliUpstream =
    inputs.codex-cli-nix.packages.${pkgs.stdenv.hostPlatform.system}.default;

  # On arm Linux, swap codex's bundled rg for nixpkgs' ripgrep. The bundled one
  # uses jemalloc, which crashes on Asahi's 16K pages:
  # https://github.com/BurntSushi/ripgrep/issues/2180
  codexCli =
    if pkgs.stdenv.hostPlatform.isLinux && pkgs.stdenv.hostPlatform.isAarch64
    then codexCliUpstream.overrideAttrs (old: {
      postInstall = (old.postInstall or "") + ''
        ln -sf ${lib.getExe pkgs.ripgrep} $out/lib/codex/codex-path/rg
      '';
    })
    else codexCliUpstream;
in {
  # Merged into Codex's own config.toml, which it and the desktop app write
  # to as well. The MCP servers come from programs.mcp (agent-clis.nix).
  programs.codex = {
    enable = true;
    package = codexCli;
    mutableSettings = true;
    enableMcpIntegration = true;
    skills.qa-swarm = ../skills/qa-swarm;
  };
}
