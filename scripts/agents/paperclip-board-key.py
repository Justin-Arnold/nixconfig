#!/usr/bin/env python3
"""Make a board key that doesn't expire and put it into SOPS without printing it.

KEYS says where each one goes:
  board-bridge  board-bridge's key, paperclip/board-bridge-key in
                secrets/hosts/agents.yaml
  cli           the Paperclip MCP server in Justin's own coding CLIs
                (home/apps/agent-clis.nix), paperclip/cli-board-key in
                secrets/secrets.yaml. A board key, not an agent's: Paperclip
                takes an agent's changes only inside one of its runs, and
                the CLIs act as Justin, who has none.

It signs in like paperclip-apply.py, with a link to approve in the browser
where you're signed in to Paperclip. Then it:

1. makes a board key with that name that doesn't expire (the key a sign-in
   gives lasts 30 days);
2. writes it to its place in SOPS with `sops set`, passing the value on
   stdin;
3. revokes its own sign-in key.

If SOPS can't take it, the new key is revoked, so none is left unused. A key
of that name made earlier keeps working until you revoke it, so what uses it
isn't cut off before you switch. Once you have, --revoke-old revokes every
key of that name but the newest, and makes none.

SOPS_AGE_KEY_FILE defaults to ~/.config/sops/age/keys.txt, the operator key.

usage:
  scripts/agents/paperclip-board-key.py [board-bridge|cli] [--revoke-old] [--url https://paperclip.servicestack.xyz]
"""
import argparse
import importlib.util
import json
import os
import pathlib
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parent.parent
# name: (SOPS file, path in it)
KEYS = {
    "board-bridge": ("secrets/hosts/agents.yaml", ["paperclip", "board-bridge-key"]),
    "cli": ("secrets/secrets.yaml", ["paperclip", "cli-board-key"]),
}


def load_apply():
    spec = importlib.util.spec_from_file_location("paperclip_apply", HERE / "paperclip-apply.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def named_keys(pc, name):
    keys = [k for k in pc.call("get", "/api/board-api-keys") or [] if k.get("name") == name and not k.get("revokedAt")]
    return sorted(keys, key=lambda k: k.get("createdAt") or "")


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("name", nargs="?", default="board-bridge", choices=sorted(KEYS))
    ap.add_argument("--revoke-old", action="store_true", help="revoke every key of that name but the newest, and make none")
    ap.add_argument("--url", default="https://paperclip.servicestack.xyz")
    args = ap.parse_args()
    name = args.name
    sops_file, path = KEYS[name]
    sops_path = "".join(f'["{part}"]' for part in path)
    env = {**os.environ, "SOPS_AGE_KEY_FILE": os.environ.get("SOPS_AGE_KEY_FILE",
                                                              str(pathlib.Path.home() / ".config/sops/age/keys.txt"))}
    if not args.revoke_old and not pathlib.Path(env["SOPS_AGE_KEY_FILE"]).is_file():
        sys.exit(f"no age key at {env['SOPS_AGE_KEY_FILE']}: set SOPS_AGE_KEY_FILE to the operator key")

    apply = load_apply()
    pc = apply.Paperclip(args.url)
    pc.key = apply.sign_in(pc, command="paperclip-board-key", client="scripts/agents/paperclip-board-key.py")
    try:
        if args.revoke_old:
            keys = named_keys(pc, name)
            for key in keys[:-1]:
                pc.call("delete", f"/api/board-api-keys/{key['id']}")
                print(f"revoked the {name} key made {key.get('createdAt')}")
            print(f"kept the newest, made {keys[-1].get('createdAt')}" if keys else f"there's no {name} key")
            return

        older = named_keys(pc, name)
        key = pc.call("post", "/api/board-api-keys", {"name": name, "expiresAt": None})
        # The value goes to sops on stdin, JSON-encoded as `sops set` wants it.
        done = subprocess.run(["sops", "set", "--value-stdin", str(REPO / sops_file), sops_path],
                              input=json.dumps(key["token"]), text=True, env=env, capture_output=True)
        if done.returncode != 0:
            pc.call("delete", f"/api/board-api-keys/{key['id']}")
            sys.exit(f"sops couldn't set {sops_path}, so the new key is revoked: {done.stderr.strip()[:300]}")
        print(f"made a board key named {name} that doesn't expire, and put it in "
              f"{sops_file} at {'/'.join(path)}")
        if older:
            print(f"{len(older)} older {name} key(s) still work. Once you've switched what uses it, run "
                  "this again with --revoke-old.")
    finally:
        try:
            pc.call("post", "/api/cli-auth/revoke-current")
        except SystemExit as err:
            print(f"couldn't revoke this run's sign-in key: {err}", file=sys.stderr)


if __name__ == "__main__":
    main()
