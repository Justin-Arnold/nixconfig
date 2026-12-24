{ pkgs, lib, self }:
let
  homeFor = host: host.config.home-manager.users.justin;
  desktop = homeFor self.nixosConfigurations.desktop;
  laptop = homeFor self.nixosConfigurations.macbook;
  mac = homeFor self.darwinConfigurations.macmini;
  alias = home: home.programs.ssh.settings.desktop.data;
  snapshots = lib.head (import ./snapshots.nix { inherit pkgs; }).home.packages;
in
assert lib.all (home:
  home.programs.codex.enable
  && home.programs.codex.mutableSettings
  && home.programs.codex.skills ? qa-swarm
  && (alias home).HostName == (alias desktop).HostName
  && (alias home).StrictHostKeyChecking == "yes"
  && (alias home).ForwardAgent == false
  && lib.hasInfix "Host desktop " home.home.file.".ssh/config".text
) [ desktop laptop mac ];
assert desktop.systemd.user.timers ? desktop-snapshots;
assert !(laptop.systemd.user.timers ? desktop-snapshots);
assert lib.any (cask: (cask.name or cask) == "chatgpt")
  self.darwinConfigurations.macmini.config.homebrew.casks;
pkgs.runCommand "desktop-development-tests" {
  nativeBuildInputs = [ snapshots pkgs.age pkgs.sqlite pkgs.zsh pkgs.gitMinimal ];
} ''
  bash ${./test.sh} ${./desktop-codex.sh} ${../../../scripts/dev-audit.sh}
  touch "$out"
''
