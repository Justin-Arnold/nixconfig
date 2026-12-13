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
}
