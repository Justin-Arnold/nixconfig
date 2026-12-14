# The scripts the agents use on workbench, packaged. agents.nix installs
# them, and the agents-packages check builds them, which shellchecks each.
{ pkgs }:
let
  python = pkgs.python3.withPackages (p: [ p.playwright ]);
  # Python's Playwright and these browsers come from the same nixpkgs, so
  # their versions match. It can't check for system libraries on NixOS.
  playwrightEnv = {
    PLAYWRIGHT_BROWSERS_PATH = "${pkgs.playwright-driver.browsers}";
    PLAYWRIGHT_SKIP_VALIDATE_HOST_REQUIREMENTS = "true";
  };
in
{
  agentWorktree = pkgs.writeShellApplication {
    name = "agent-worktree";
    runtimeInputs = [ pkgs.git pkgs.coreutils ];
    text = builtins.readFile ./agent-worktree.sh;
  };

  agentReview = pkgs.writeShellApplication {
    name = "agent-review";
    runtimeInputs = [ pkgs.git pkgs.coreutils ];
    text = builtins.readFile ./agent-review.sh;
  };

  # A browser for the agents that build and review UI: Playwright's own
  # Chromium, through Python. page-shots takes full-page screenshots at a
  # phone's, a tablet's and a desktop's width; playwright-python runs an
  # agent's own script, for hover, focus and clicks.
  pageShots = pkgs.writeShellApplication {
    name = "page-shots";
    runtimeEnv = playwrightEnv;
    text = ''exec ${python}/bin/python3 ${./page-shots.py} "$@"'';
  };

  playwrightPython = pkgs.writeShellApplication {
    name = "playwright-python";
    runtimeEnv = playwrightEnv;
    text = ''exec ${python}/bin/python3 "$@"'';
  };

  # Antigravity's CLI behind Paperclip's Gemini adapter, under the name
  # the adapter looks for. agy-paperclip.py says why.
  agyPaperclip = pkgs.writeShellApplication {
    name = "gemini";
    runtimeEnv.AGY_PAPERCLIP_AGY = "${pkgs.antigravity-cli}/bin/agy";
    text = ''exec ${pkgs.python3}/bin/python3 -I ${./agy-paperclip.py} "$@"'';
  };

  pruneWorktrees = pkgs.writeShellApplication {
    name = "prune-worktrees";
    runtimeInputs = [ pkgs.git pkgs.coreutils pkgs.findutils pkgs.gnused pkgs.gnugrep ];
    text = builtins.readFile ./prune-worktrees.sh;
  };
}
