# Every flake check, by name. CI builds each attribute of checks.x86_64-linux
# as its own job (.github/workflows/check.yml), so these names are what it
# shows; scripts/flake-check.sh builds them locally.
#
# Each check lives next to what it tests; this file only gives them names.
{ self, lib, systems, pkgsFor, infraManifest }:
let
  # The hosts with an eval-test.nix: the real host with example values for
  # parts it doesn't have set up yet, so those parts and their assertions
  # evaluate too. The real hosts themselves are evaluated by
  # `scripts/flake-check.sh eval`. Built once and shared by every system's checks.
  examples = lib.genAttrs [
    "agents"
    "cglt-previews"
    "lab118-services"
    "openclaw"
    "workbench"
  ] (host: self.nixosConfigurations.${host}.extendModules {
    modules = [ ../hosts/${host}/eval-test.nix ];
  });

  # A host's generated hypr/hyprland/data files. Plain text, so any system
  # can read any host's.
  hyprlandData = host:
    let config = self.nixosConfigurations.${host}.config;
    in lib.genAttrs [ "colors" "displays" "host" ] (name:
      config.home-manager.users.${config.systemProfile.username}
        .xdg.configFile."hypr/hyprland/data/${name}.lua".text);

  # A host's Mailspring theme: its files by their path in the theme's folder,
  # as text.
  mailspringTheme = host:
    let
      config = self.nixosConfigurations.${host}.config;
      dir = "Mailspring/packages/ui-system-profile/";
    in
    lib.mapAttrs' (path: file: lib.nameValuePair (lib.removePrefix dir path) file.text)
      (lib.filterAttrs (path: _: lib.hasPrefix dir path)
        config.home-manager.users.${config.systemProfile.username}.xdg.configFile);
in
lib.genAttrs systems (system:
  let
    pkgs = pkgsFor.${system};
  in
  {
    doppler-secrets = import ../modules/roles/doppler-secrets/check.nix { inherit pkgs lib; };
    sqlite-backup = import ../modules/roles/sqlite-backup/check.nix { inherit pkgs lib; };
    scene = import ../modules/roles/scene/check.nix { inherit pkgs; };
    wayle-meetings = pkgs.runCommand "wayle-meetings-tests" { nativeBuildInputs = [ pkgs.python3 ]; } ''
      cp ${../home/apps/rencal/meetings.py} meetings.py
      cp ${../home/apps/rencal/test_meetings.py} test_meetings.py
      python3 -B -m unittest -v test_meetings
      touch "$out"
    '';
    macbook-suspend = pkgs.runCommand "macbook-suspend-tests" { nativeBuildInputs = [ pkgs.python3 ]; } ''
      cp ${../hosts/macbook/suspend-battery.py} suspend_battery.py
      cp ${../hosts/macbook/suspend-test.py} test_suspend.py
      cp ${../home/apps/hypridle-suspend.sh} idle.sh
      python3 -B -m unittest -v test_suspend
      touch "$out"
    '';
    macbook-cpu-power = pkgs.runCommand "macbook-cpu-power-tests" { } ''
      bash ${../hosts/macbook/cpu-power-test.sh} ${../hosts/macbook/cpu-power.sh}
      touch "$out"
    '';
    hyprland-hotkeys = import ../home/apps/hyprland-hotkeys/check.nix {
      inherit pkgs;
      data = hyprlandData "desktop";
    };
    # Same test with the macbook's setup: one screen and the laptop binds
    hyprland-hotkeys-laptop = import ../home/apps/hyprland-hotkeys/check.nix {
      inherit pkgs;
      data = hyprlandData "macbook";
    };
    agent-watch = import ../hosts/agents/agent-watch/check.nix { inherit pkgs; };
    agent-costs = import ../hosts/agents/agent-costs/check.nix { inherit pkgs; };
    lab-health = import ../hosts/agents/lab-health/check.nix { inherit pkgs; };
    board-bridge = import ../hosts/agents/board-bridge/check.nix { inherit pkgs; };
    paperclip-events = import ../hosts/agents/paperclip-events/check.nix { inherit pkgs; };
    lane-fallback = import ../hosts/agents/lane-fallback/check.nix { inherit pkgs; };
    lane-eval = import ../scripts/agents/lane-eval/check.nix { inherit pkgs; };
    notes = import ../hosts/agents/notes/check.nix { inherit pkgs; };
    lists-gateway = import ../hosts/agents/lists-gateway/check.nix { inherit pkgs; };
    recipe-print = import ../hosts/agents/recipe-print/check.nix { inherit pkgs; };
    music-ingest = import ../hosts/music/music-ingest/check.nix { inherit pkgs; };
    notes-mcp = import ../modules/roles/hermes-agents/notes-mcp/check.nix { inherit pkgs; };
    jev-mcp = import ../modules/roles/hermes-agents/jev-mcp/check.nix { inherit pkgs; };
    paperclip-mcp = import ../modules/roles/hermes-agents/paperclip-mcp/check.nix { inherit pkgs; };
    websearch-mcp = import ../modules/roles/hermes-agents/websearch-mcp/check.nix { inherit pkgs; };
    lab-mcp = import ../modules/roles/hermes-agents/lab-mcp/check.nix { inherit pkgs; };
    notifications-stack = import ../modules/roles/notifications-stack/check.nix { inherit pkgs; };
    provisioning = import ../scripts/provisioning/tests/check.nix {
      inherit pkgs;
      manifest = infraManifest.${system};
    };
    cglt-previews-preview-ctl = import ../hosts/cglt-previews/preview-ctl-check.nix { inherit pkgs; };
    paperclip-spec = import ../hosts/agents/paperclip-spec-check.nix {
      inherit pkgs lib;
      agents = self.nixosConfigurations.agents.config;
      workbench = self.nixosConfigurations.workbench.config;
    };
    inference-eval = import ../hosts/inference/models-check.nix {
      inherit pkgs lib;
      host = self.nixosConfigurations.inference;
    };
  }
  # <host>-eval: the example evaluates.
  // lib.mapAttrs'
    (host: example: lib.nameValuePair "${host}-eval" (pkgs.writeText "${host}-eval"
      (builtins.unsafeDiscardStringContext example.config.system.build.toplevel.drvPath)))
    examples
  // lib.optionalAttrs (lib.hasSuffix "-linux" system) {
    desktop-development = import ../home/apps/desktop-development/check.nix {
      inherit pkgs lib self;
    };
    # What the agents run, which only ever runs on Linux.
    agents-packages = import ../hosts/agents/packages-check.nix { inherit pkgs; };
    # The agents' browser tools on workbench, in Chromium.
    browser-tools = import ../hosts/workbench/tests/browser-tools-check.nix { inherit pkgs; };
    # The desktop's Mailspring theme, compiled as Mailspring compiles it.
    # Mailspring is only on the Linux machines.
    mailspring-theme = import ../home/apps/mailspring/check.nix {
      inherit pkgs lib;
      files = mailspringTheme "desktop";
    };
  })
