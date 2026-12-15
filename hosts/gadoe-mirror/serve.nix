# How cglt-previews reads the copies: the user mirror-read, with one key, accepted only from
# cglt-previews' address and only for mirror-serve's read-only commands (mirror-serve.sh). The
# private half is the monorepo's preview-snapshots secret PREVIEW_SSH_KEY_GADOEMIRROR, loaded
# into the snapshot job's ssh agent and forwarded to cglt-previews for the session.
{ pkgs, ... }:
let
  facts = import ./facts.nix;

  serve = pkgs.writeShellApplication {
    name = "mirror-serve";
    runtimeInputs = with pkgs; [ coreutils rrsync rsync util-linux ];
    text = ''
      export MIRROR_ROOT=${facts.mirrorRoot}
    '' + builtins.readFile ./mirror-serve.sh;
  };
in
{
  users.groups.${facts.readUser} = { };
  users.users.${facts.readUser} = {
    isSystemUser = true;
    group = facts.readUser;
    # Reads the copies through their group.
    extraGroups = [ facts.pullUser ];
    # sshd runs the forced command through the user's shell.
    shell = pkgs.bashInteractive;
    home = "/var/empty";
    openssh.authorizedKeys.keys = [
      ''restrict,from="${facts.previews}",command="${serve}/bin/mirror-serve" ${facts.readKey}''
    ];
  };

  environment.systemPackages = [ serve ];
}
