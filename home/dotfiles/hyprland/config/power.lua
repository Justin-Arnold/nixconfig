-- Battery Saver on laptops. power-mode writes the current profile to
-- $XDG_RUNTIME_DIR/power-mode and reloads Hyprland, so it sticks across
-- reloads. In power-saver the effects go off.
local host = require("hyprland.data.host")

local M = { saver = false }

if host.laptop then
    local dir = os.getenv("XDG_RUNTIME_DIR")
    local file = dir and io.open(dir .. "/power-mode", "r")
    if file then
        M.saver = file:read("l") == "power-saver"
        file:close()
    end
end

-- Runs last from init.lua so it wins over animation.lua and decoration.lua
function M.apply()
    if not M.saver then
        return
    end
    hl.config({
        animations = { enabled = false },
        decoration = {
            blur = { enabled = false },
            shadow = { enabled = false },
        },
    })
end

return M
