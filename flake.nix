{
  description = "Personal Nix Configuration";

  inputs = {
    # The base: packages, home-manager, and nix-darwin with Homebrew.
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
    home-manager = {
      url = "github:nix-community/home-manager";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    darwin = {
      url = "github:lnl7/nix-darwin";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    nix-homebrew.url = "github:zhaofengli-wip/nix-homebrew";

    # Asahi kernel and boot stuff for the macbook. On main instead of a release
    # since main loads the firmware from the ESP at boot, so no --impure and
    # Apple's firmware never ends up in this repo.
    nixos-apple-silicon = {
      url = "github:nix-community/nixos-apple-silicon";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    # Secrets and disk layouts on the hosts.
    sops-nix.url = "github:Mic92/sops-nix";
    disko = {
      url = "github:nix-community/disko";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    # Provisioning (flake/provisioning.nix): Terraform from Nix, and installs.
    terranix = {
      url = "github:terranix/terranix";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    nixos-anywhere = {
      url = "github:nix-community/nixos-anywhere";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    # Gneiss, the default color theme: its palette and ports.
    gneiss = {
      url = "github:gneiss-theme/gneiss";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    # Apps for the desktops and Macs.
    deskport = {
      url = "github:keithxc/deskport/v2.9.7";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    # renCal copies providers from this input into its package. 0.14.13 fixes
    # unwanted guest invitations when moving events between calendars.
    caldir = {
      url = "github:t4t5/caldir/v0.14.13";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    rencal = {
      url = "github:t4t5/rencal/v0.10.1";
      inputs.nixpkgs.follows = "nixpkgs";
      inputs.caldir.follows = "caldir";
    };
    zen-browser.url = "github:0xc000022070/zen-browser-flake";
    _1password-shell-plugins.url = "github:1Password/shell-plugins";
    # Codex loads the host Mesa driver. An older glibc can leave it
    # rendering in software when the driver needs newer symbols.
    codex-desktop-linux = {
      url = "github:ilysenko/codex-desktop-linux";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    codex-cli-nix.url = "github:sadjow/codex-cli-nix/main";
    claude-desktop = {
      url = "github:aaddrick/claude-desktop-debian";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    p99.url = "github:Justin-Arnold/p99";
    # Phyle, Justin's dual-pane file manager, built from its own flake.
    # Tracks dev, where its milestones land: main is still older than the
    # database Phyle keeps, so an update back to main couldn't open it.
    phyle = {
      url = "github:Justin-Arnold/phyle/dev";
      inputs.nixpkgs.follows = "nixpkgs";
    };

    # The agents VM's Hermes instances (roles.hermesAgents), pinned to a
    # release. Its own nixpkgs builds it; home-manager is only for its checks.
    hermes-agent = {
      url = "github:NousResearch/hermes-agent/v0.22.5";
      inputs.home-manager.follows = "home-manager";
    };
    nix-openclaw = {
      url = "github:openclaw/nix-openclaw/v2026.11.6";
      inputs.nixpkgs.follows = "nixpkgs";
      inputs.home-manager.follows = "home-manager";
    };
  };

  outputs =
    inputs@{ self, nixpkgs, ... }:
    let
      inherit (nixpkgs) lib;

      # What the checks and provisioning apps build for. CI doesn't run on the
      # macbook, but I work from it, so its checks have to build there too.
      systems = [
        "aarch64-darwin"
        "aarch64-linux"
        "x86_64-linux"
      ];

      inherit (import ./flake/builders.nix { inherit inputs systems; }) pkgsFor mkNixos mkDarwin;
      provisioning = import ./flake/provisioning.nix {
        inherit
          inputs
          lib
          systems
          pkgsFor
          ;
      };
    in
    {
      # Each is hosts/<name>/configuration.nix, built for that system.
      # scripts/flake-check.sh lists the ones that no longer evaluate.
      nixosConfigurations = lib.mapAttrs mkNixos {
        agents = "x86_64-linux";
        automation = "x86_64-linux";
        cglt-previews = "x86_64-linux";
        dashboard = "x86_64-linux";
        desktop = "x86_64-linux";
        dockhand = "x86_64-linux";
        forge = "x86_64-linux";
        gadoe-mirror = "x86_64-linux";
        github-runner = "x86_64-linux";
        inference = "x86_64-linux";
        jellyfin = "x86_64-linux";
        lab118-services = "x86_64-linux";
        macbook = "aarch64-linux";
        music = "x86_64-linux";
        omada-controller = "x86_64-linux";
        openclaw = "x86_64-linux";
        pangolin-newt = "x86_64-linux";
        parallels = "aarch64-linux";
        workbench = "x86_64-linux";
      };
      darwinConfigurations = lib.mapAttrs mkDarwin {
        macmini = "aarch64-darwin";
      };

      # Rendered Terraform and `nix run .#<action>` (scripts/provisioning).
      inherit (provisioning) terranixConfigurations apps;

      # Every check by name; each lives next to what it tests.
      checks = import ./flake/checks.nix {
        inherit
          self
          lib
          systems
          pkgsFor
          ;
        inherit (provisioning) infraManifest;
      };
    };
}
