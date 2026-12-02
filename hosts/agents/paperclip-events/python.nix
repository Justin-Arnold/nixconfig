# The Python paperclip-events runs with, and its check tests with: aiohttp
# for the websocket.
{ pkgs }:
pkgs.python3.withPackages (ps: [ ps.aiohttp ])
