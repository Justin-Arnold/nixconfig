# mail-triage (mail_triage.py next to this file). Jev's calls go through
# jev-mcp's server.py, so they get the agents' own checks and retries.
{ python3, writeShellApplication }:
let
  python = python3.withPackages (ps: [ ps.google-api-python-client ps.google-auth-oauthlib ]);
  jevServer = ../../../modules/roles/hermes-agents/jev-mcp/server.py;
in
writeShellApplication {
  name = "mail-triage";
  # check.nix tests it with this same Python.
  passthru = { inherit python jevServer; };
  text = ''
    export MAIL_TRIAGE_JEV=${jevServer}
    exec ${python}/bin/python3 -I ${./mail_triage.py} "$@"
  '';
}
