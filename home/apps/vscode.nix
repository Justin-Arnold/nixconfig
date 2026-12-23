{ inputs, pkgs, lib, osConfig, ... }:
let
  gneiss = inputs.gneiss.packages.${pkgs.stdenv.hostPlatform.system};

  # The label each theme's extension gives it in VS Code.
  colorTheme = {
    zenwritten-dark = "Zenbones Zenwritten Dark";
    nord = "Nord";
    gneiss = "Gneiss";
  }.${osConfig.systemProfile.theme};
in
{
  config = lib.mkIf osConfig.systemProfile.hasGui {
    programs.vscode = {
      enable = true;
      # Electron doesn't know Hyprland, so point it at gnome-keyring itself
      package = lib.mkIf (osConfig.services.gnome.gnome-keyring.enable or false)
        (pkgs.vscode.override { commandLineArgs = "--password-store=gnome-libsecret"; });
      mutableExtensionsDir = false;
      profiles.default = {
        extensions = with pkgs.vscode-extensions; [
          vue.volar
          vscode-icons-team.vscode-icons
          eamodio.gitlens
          tamasfe.even-better-toml
          streetsidesoftware.code-spell-checker
          dbaeumer.vscode-eslint
          oderwat.indent-rainbow
          esbenp.prettier-vscode
          bradlc.vscode-tailwindcss
          arcticicestudio.nord-visual-studio-code
          jnoortheen.nix-ide
          # Copilot and Copilot Chat are built into VS Code now.
          # From the gneiss flake input.
          gneiss.vscode
        ] ++ pkgs.vscode-utils.extensionsFromVscodeMarketplace [
          # Zenbones themes, including Zenwritten. Not in nixpkgs.
          {
            publisher = "rpbritton";
            name = "zenbones";
            version = "0.0.3";
            hash = "sha256-YwOlDLcooUu79n4rcv832Pa+bBGrYMOKl5cUdEnrOwo=";
          }
        ];
        userSettings = {
          # Styling
          "window.autoDetectColorScheme" = true;
          "workbench.preferredDarkColorTheme" = colorTheme;
          "workbench.preferredLightColorTheme" = colorTheme;
          "cSpell.userWords" = [
            "pkgs"
            "Nord"
            "Zenbones"
            "Zenwritten"
            "Gneiss"
          ];
          "[json].editor.defaultFormatter" = "esbenp.prettier-vscode";
          "workbench.iconTheme" = "vscode-icons";
          "editor.fontFamily" = osConfig.systemProfile.fonts.primary.family;
          "editor.fontLigatures" = true;
        };
      };
    };
  };
}
