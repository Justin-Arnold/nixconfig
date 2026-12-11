-- https://wiki.hypr.land/Configuring/Basics/Monitors/

-- Monitors come from systemProfile.displays. Battery Saver switches to
-- power_saver_mode where there is one.
local displays = require("hyprland.data.displays")
local power = require("hyprland.config.power")

for _, monitor in ipairs(displays.monitors) do
    hl.monitor({
        output   = monitor.output,
        mode     = power.saver and monitor.power_saver_mode or monitor.mode,
        position = monitor.position,
        scale    = monitor.scale,
    })
end

-- Anything else that gets plugged in
hl.monitor({
    output   = "",
    mode     = "preferred",
    position = "auto",
    scale    = "auto",
})

-- XWayland apps draw at 1x and get stretched on the 1.25-scaled side
-- monitors. Nearest-neighbor stretching makes their text jagged; linear
-- filtering keeps it smooth, if a little soft.
hl.config({
    xwayland = {
        use_nearest_neighbor = false,
    },
})
