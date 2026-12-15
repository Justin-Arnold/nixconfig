{ inputs, pkgs }:

# The pnpm store produced by our nixpkgs differs from renCal's pinned one.
inputs.rencal.packages.${pkgs.stdenv.hostPlatform.system}.default.overrideAttrs (old: {
  pnpmDeps = pkgs.fetchPnpmDeps {
    inherit (old) pname version src;
    fetcherVersion = 4;
    hash = "sha256-fsu5dKvEvX9VkAtkcm2qYPv2mSWwn+z0sCXowvXLpN8=";
  };
})
