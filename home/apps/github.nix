{ pkgs, lib, config, osConfig, ... }:
let
  rebuild = if pkgs.stdenv.hostPlatform.isDarwin then "darwin-rebuild" else "nixos-rebuild";
  # nr switches this host to its config in its own checkout, by its name in
  # the flake. It looks for the checkout when it runs, in each place a host
  # keeps it, so it's the same command everywhere. Extra arguments go to the
  # rebuild, like nr --show-trace.
  nr = pkgs.writeShellApplication {
    name = "nr";
    text = ''
      host=${lib.escapeShellArg osConfig.systemProfile.flakeName}
      for dir in "$HOME/code/personal/nixconfig" "$HOME/Code/personal/nixconfig" "$HOME/nixconfig"; do
        if [[ -f $dir/hosts/$host/configuration.nix ]]; then
          echo "nr: switching $host from $dir" >&2
          exec sudo ${rebuild} switch --flake "$dir#$host" "$@"
        fi
      done
      echo "nr: no nixconfig checkout with hosts/$host in ~/code/personal, ~/Code/personal or ~" >&2
      exit 1
    '';
  };
in
{
  # Add the GitHub CLI tool
  home.packages = [
    nr
    pkgs.gh
    # Dependencies for this file
    pkgs.tmux
    pkgs.jq
    pkgs.fzf
  ];

  # sops.secrets.github-cli-token = {
   # defaultSopsFile = ../../secrets/secrets.yaml;  # Adjust path as needed
   # age.keyFile = "${config.home.homeDirectory}/.config/sops/age/keys.txt";
#
#    key = "github/cli_token";
#    mode = "0400";
 # };

  programs.zsh = {
    shellAliases = {
      ghr = "searchGithubRepos";
    };

    # `op plugin init` makes this file, so the servers don't have it.
    initContent = ''
      if [[ -f ~/.config/op/plugins.sh ]]; then
        source ~/.config/op/plugins.sh
      fi

      searchGithubRepos() {
        gh repo list --json sshUrl,name | \
          jq -r '.[] | "\(.name) \(.sshUrl)"' | \
          fzf-tmux -p | \
          awk '{print $2}' | \
          xargs git clone
      }
    '';
  };


      #export GH_TOKEN="$(cat ${config.sops.secrets.github-cli-token.path})"
    #'';
}
