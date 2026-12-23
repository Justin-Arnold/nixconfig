local keybindings = require("hyprland.data.keybindings")

-- hypridle runs hyprlock for the session.
hl.bind(keybindings.main_mod .. " + Escape", hl.dsp.exec_cmd("loginctl lock-session"), {
    description = "Lock the screen",
})

-- Screenshots
hl.bind(keybindings.main_mod .. " + SHIFT + S", hl.dsp.exec_cmd("grimblast --freeze copy area"), {
    description = "Screenshot an area to the clipboard",
})

hl.bind(keybindings.main_mod .. " + SHIFT + P", hl.dsp.exec_cmd("/etc/profiles/per-user/justin/bin/wayle-meetings privacy"), {
    description = "Toggle meeting privacy",
})

-- Wallpaper: swap to the next Gneiss design (gneiss-wallpaper, in
-- home/apps/hyprpaper.nix).
hl.bind(keybindings.main_mod .. " + F11", hl.dsp.exec_cmd("/etc/profiles/per-user/justin/bin/gneiss-wallpaper next"), {
    description = "Swap the wallpaper",
})
