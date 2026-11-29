-- Soundboard: Super + F1 … F9 play the clip on that key into the
-- "Mic + Soundboard" input, Super + F10 stops it. The command comes from
-- roles.soundboard (modules/roles/soundboard.nix), which says where the
-- clips go; on a host where that role is off it is absent, and so are
-- these binds.
local keybindings = require("hyprland.data.keybindings")

local cmd = "/run/current-system/sw/bin/soundboard"

local file = io.open(cmd)
if file then
    file:close()

    for i = 1, 9 do
        hl.bind(keybindings.main_mod .. " + F" .. i, hl.dsp.exec_cmd(cmd .. " play F" .. i), {
            description = "Play soundboard clip",
        })
    end

    hl.bind(keybindings.main_mod .. " + F10", hl.dsp.exec_cmd(cmd .. " stop"), {
        description = "Stop soundboard clip",
    })
end
