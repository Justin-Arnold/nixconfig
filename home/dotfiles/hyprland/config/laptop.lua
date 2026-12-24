-- Laptop only binds
local host = require("hyprland.data.host")
local keybindings = require("hyprland.data.keybindings")

if not host.laptop then
    return
end

-- Also switch workspaces with four fingers, alongside input.lua's three.
hl.gesture({
    fingers = 4,
    direction = "horizontal",
    action = "workspace",
})

local mod = keybindings.main_mod

-- The MacBook sends screen brightness keys for F1/F2 without Fn.
hl.bind(mod .. " + XF86MonBrightnessDown", hl.dsp.exec_cmd("brightnessctl -d '*kbd_backlight*' set 10%-"), {
    locked = true,
    repeating = true,
    description = "Keyboard backlight dimmer",
})
hl.bind(mod .. " + XF86MonBrightnessUp", hl.dsp.exec_cmd("brightnessctl -d '*kbd_backlight*' set 10%+"), {
    locked = true,
    repeating = true,
    description = "Keyboard backlight brighter",
})

-- Battery Saver on/off, Wayle's battery menu does this too
hl.bind(mod .. " + SHIFT + B", hl.dsp.exec_cmd("/etc/profiles/per-user/justin/bin/power-mode toggle"), {
    description = "Switch Battery Saver on or off",
})
