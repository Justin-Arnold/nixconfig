{ config, inputs, lib, pkgs, osConfig, zen-browser, ... }:
let
  forge = import ../../hosts/forge/facts.nix;
  forgeKnownHosts = pkgs.writeText "forge-known-hosts" "${forge.domain} ${forge.sshHostKey}\n";
  workbench = import ../../hosts/workbench/facts.nix;
  workbenchKnownHosts = pkgs.writeText "workbench-known-hosts" "workbench,${workbench.address} ${workbench.sshHostKey}\n";
  desktop = import ../../hosts/desktop/facts.nix;
  desktopKnownHosts = pkgs.writeText "desktop-known-hosts" "desktop,${desktop.address} ${desktop.sshHostKey}\n";

  claudeDesktop = inputs.claude-desktop.packages.${pkgs.stdenv.hostPlatform.system}.claude-desktop;

  claudeUrlOpener = pkgs.writeShellScript "claude-open-web-url" ''
    export PATH="$PATH:${config.home.profileDirectory}/bin"
    export XDG_DATA_DIRS="''${XDG_DATA_DIRS:-/usr/local/share:/usr/share}:${config.home.profileDirectory}/share"
    exec ${lib.getExe' pkgs.glib.bin "gio"} open "$1"
  '';

  # Claude resets PATH at startup, so its stock xdg-open cannot find Home
  # Manager browsers. Use an absolute opener for validated HTTP(S) links.
  # urlVar is the minified name of the checked URL, and it changes between
  # builds: 19.56994.1 calls it n.
  urlVar = "n";
  browserCall = "u.shell.openExternal(${urlVar}).catch(";
  browserCallWithGio = ''
    (/^https?:[/][/]/i.test(${urlVar})
      ? new Promise((resolve, reject) => process.getBuiltinModule("node:child_process").execFile(
          "${claudeUrlOpener}", [${urlVar}], error => error ? reject(error) : resolve()))
      : u.shell.openExternal(${urlVar})).catch(
  '';
  patchBrowserCall = ''
    mapfile -t browserChunks < <(grep -rlF --include='*.js' ${lib.escapeShellArg browserCall} "$work/app/.vite/build")
    if [[ ''${#browserChunks[@]} -ne 1 ]]; then
      echo "Claude Desktop browser handoff changed upstream" >&2
      exit 1
    fi
    substituteInPlace "''${browserChunks[0]}" \
      --replace-fail ${lib.escapeShellArg browserCall} ${lib.escapeShellArg (lib.removeSuffix "\n" browserCallWithGio)}
    patched+=("''${browserChunks[0]}")
  '';
  # Use the package's existing ASAR repack and V8 cache invalidation.
  repackAnchor = ''for f in "''${patched[@]}"; do'';
in {
  imports = [
    ../apps/hyprshell.nix
    ../apps/aichat.nix
    ../apps/codex.nix
    ../apps/agent-clis.nix
    ../apps/mailspring
  ];

  home.packages = [
    pkgs.luarocks
    pkgs.unzip
    (claudeDesktop.overrideAttrs (old: {
      postInstall =
        assert lib.assertMsg (lib.hasInfix repackAnchor old.postInstall)
          "Claude Desktop ASAR repack changed upstream";
        lib.replaceStrings [ repackAnchor ] [ (patchBrowserCall + repackAnchor) ] old.postInstall;
    }))
  ];

  programs.ssh = {
    enable = true;
    enableDefaultConfig = false;
    settings."*" = {
      ForwardAgent = false;
      AddKeysToAgent = "no";
      Compression = false;
      ServerAliveInterval = 0;
      ServerAliveCountMax = 3;
      HashKnownHosts = false;
      UserKnownHostsFile = "~/.ssh/known_hosts";
      ControlMaster = "no";
      ControlPath = "~/.ssh/master-%r@%n:%p";
      ControlPersist = "no";
      IdentityAgent = "~/.1password/agent.sock";
    };
    # Lab hosts reached by name. `agents` alone would resolve to agents.internal,
    # which isn't the VM. Its key is the Mac Mini key, which 1Password offers here too.
    settings.agents = {
      header = "Host agents 10.0.0.152";
      HostName = "10.0.0.152";
      User = "justin";
    };
    # The smoke test (scripts/agents/smoke-e2e.py) checks the agents' side of
    # workbench over this. Its host key is pinned from its facts, like forge's.
    settings.workbench = lib.mkIf (workbench.sshHostKey != null) {
      header = "Host workbench ${workbench.address}";
      HostName = workbench.address;
      User = "justin";
      StrictHostKeyChecking = "yes";
      UserKnownHostsFile = "${workbenchKnownHosts}";
    };
    # The desktop, from the laptop over the home VPN
    # (hosts/desktop/remote-access.nix). Its host key is pinned once it has one.
    settings.desktop = {
      header = "Host desktop ${desktop.address}";
      HostName = desktop.address;
      User = "justin";
    } // lib.optionalAttrs (desktop.sshHostKey != null) {
      StrictHostKeyChecking = "yes";
      UserKnownHostsFile = "${desktopKnownHosts}";
    };
    # Git over SSH to forge, where the vault's history is read. Only the
    # desktop's own key, which Forgejo has as "Desktop", none of 1Password's.
    # forge's host key is pinned from its facts, so a rebuilt forge with a new
    # key is refused until the new one is pinned there.
    settings.forge = {
      header = "Host ${forge.domain}";
      User = forge.sshUser;
      Port = forge.sshPort;
      IdentityFile = "~/.ssh/id_ed25519";
      IdentitiesOnly = true;
      IdentityAgent = "none";
      StrictHostKeyChecking = "yes";
      UserKnownHostsFile = "${forgeKnownHosts}";
    };
    # Satchel staging, where `pnpm run satchel init` seeds the local database
    # and filestore. init appends this block to ~/.ssh/config itself unless a
    # `Host satchel-staging` is already there, and this file is read-only.
    # The values match satchel-manager.ts in the CGLT monorepo.
    settings.satchel-staging = lib.mkIf osConfig.systemProfile.forCglt {
      HostName = "3.13.90.206";
      User = "ubuntu";
      IdentityFile = "~/.ssh/satchel-staging-ssh";
      IdentitiesOnly = true;
      StrictHostKeyChecking = "accept-new";
    };
  };

  #######################
  # Desktop Theming
  #######################
  # At 2x on the MacBook, Bibata ships the matching 56 px cursor.
  home.pointerCursor = {
    enable = true;
    package = pkgs.bibata-cursors;
    name = "Bibata-Modern-Classic";
    size = 28;
    gtk.enable = true;
    x11.enable = true;
  };

  gtk = {
    enable = true;
    theme = {
      name = "Adwaita-dark";
      package = pkgs.gnome-themes-extra;
    };
    gtk3.extraConfig.gtk-application-prefer-dark-theme = 1;
    gtk4.extraConfig.gtk-application-prefer-dark-theme = 1;
  };

  dconf.settings."org/gnome/desktop/interface".color-scheme = "prefer-dark";
  
  qt = {
    enable = true;
    style = {
      name = "adwaita-dark";
    };
  };
}
