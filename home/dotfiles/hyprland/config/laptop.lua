-- Laptop only binds
local host = require("hyprland.data.host")
local keybindings = require("hyprland.data.keybindings")

if not host.laptop then
    return
end

local mod = keybindings.main_mod .. " + SHIFT"

-- The MacBook has no keyboard backlight keys
hl.bind(mod .. " + F1", hl.dsp.exec_cmd("brightnessctl -d '*kbd_backlight*' set 10%-"), {
    locked = true,
    repeating = true,
    description = "Keyboard backlight dimmer",
})
hl.bind(mod .. " + F2", hl.dsp.exec_cmd("brightnessctl -d '*kbd_backlight*' set 10%+"), {
    locked = true,
    repeating = true,
    description = "Keyboard backlight brighter",
})

-- Battery Saver on/off, Wayle's battery menu does this too
hl.bind(mod .. " + B", hl.dsp.exec_cmd("/etc/profiles/per-user/justin/bin/power-mode toggle"), {
    description = "Switch Battery Saver on or off",
})

-- Lock, hypridle runs hyprlock for it
hl.bind(keybindings.main_mod .. " + Escape", hl.dsp.exec_cmd("loginctl lock-session"), {
    description = "Lock the screen",
})
