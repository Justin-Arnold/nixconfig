# Skills for the harness agents' CLIs, each pinned to a commit and fetched by
# hash. agents.nix links them into each agent's own skills folder.
{ pkgs }:
let
  # anthropics/skills, at the last commit that changed frontend-design.
  anthropicRev = "41bbe19d1a1a7eaab5e7bb9050a417e5c6cffc8f";
  anthropic = path: hash: pkgs.fetchurl {
    url = "https://raw.githubusercontent.com/anthropics/skills/${anthropicRev}/skills/${path}";
    inherit hash;
  };
  # nextlevelbuilder/ui-ux-pro-max-skill, at the commit I tried it at.
  uiUxProMax = pkgs.fetchFromGitHub {
    owner = "nextlevelbuilder";
    repo = "ui-ux-pro-max-skill";
    rev = "dc798091282c826f85948d65968ac75492e62b9d";
    hash = "sha256-l3i0Suir0ipNDqm6U9JxpfDGLCJOzJFGIaFpnFAonEI=";
  };
in
{
  # Anthropic's design skill: pick a look, type and copy for the brief instead
  # of the generated defaults, then check the result in screenshots. The most
  # installed UI skill in December 2026. Markdown only, Apache-2.0.
  frontend-design = pkgs.runCommand "skill-frontend-design" { } ''
    mkdir $out
    cp ${anthropic "frontend-design/SKILL.md" "sha256-2RlwY56fXDdoKserYAlNNfHHwfONcxvVY5ZWOu4QwdM="} $out/SKILL.md
    cp ${anthropic "frontend-design/LICENSE.txt" "sha256-DVQuDIgE45qn836wDaWnYhSdxoLXgpRRKH4RuTjpRZQ="} $out/LICENSE.txt
  '';

  # Picks a style, palette and fonts for the product from its own tables
  # first, with scripts that only need Python's standard library. Second to
  # frontend-design in December's installs. MIT. For the Phyle site
  # bake-off's second round.
  ui-ux-pro-max = pkgs.runCommand "skill-ui-ux-pro-max" { } ''
    cp -r ${uiUxProMax}/.claude/skills/ui-ux-pro-max $out
    chmod -R u+w $out
    rm -r $out/scripts/tests
    cp ${uiUxProMax}/LICENSE $out/LICENSE
  '';
}
