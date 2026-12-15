local M = {}
local pending_monitor

-- Match the main calendar only. Settings shares the same app ID.
hl.window_rule({
    name = "rencal-main",
    match = { class = "^rencal$", title = "^renCal$" },
    float = true,
})

local function is_calendar(window)
    return window.initial_class == "rencal" and window.initial_title == "renCal"
end

local function place(window, monitor)
    if not monitor then return end
    local width, height = monitor.width, monitor.height
    if monitor.transform % 2 == 1 then
        width, height = height, width
    end
    -- Output modes are physical pixels. Reservations and dispatchers use
    -- logical pixels, including on fractional-scale displays.
    local reserved = monitor.reserved
    width = width / monitor.scale - reserved.left - reserved.right
    height = height / monitor.scale - reserved.top - reserved.bottom

    local workspace = monitor.active_workspace
    if (window.fullscreen or 0) ~= 0 then
        hl.dispatch(hl.dsp.window.fullscreen_state({ window = window, internal = 0, client = 0 }))
    end
    if not window.floating then
        hl.dispatch(hl.dsp.window.float({ window = window, action = "toggle" }))
    end
    if workspace and (not window.workspace or window.workspace.id ~= workspace.id) then
        hl.dispatch(hl.dsp.window.move({ window = window, workspace = workspace, follow = false }))
    end
    hl.dispatch(hl.dsp.window.resize({
        window = window,
        x = math.min(1500, math.floor(width * 0.70 + 0.5)),
        y = math.min(1000, math.floor(height * 0.75 + 0.5)),
        relative = false,
    }))
    hl.dispatch(hl.dsp.window.center({ window = window }))
    hl.dispatch(hl.dsp.focus({ window = window }))
end

-- A second launch can reuse the mapped window without a window.open event.
-- Do this on launch, never on ordinary focus changes after a manual resize.
function M.prepare(from_clock)
    local monitor = (from_clock and hl.get_monitor_at_cursor()) or hl.get_active_monitor()
    pending_monitor = nil
    if not monitor then return end
    for _, window in ipairs(hl.get_windows({ mapped = true, class = "rencal" })) do
        if is_calendar(window) then
            place(window, monitor)
            return
        end
    end
    pending_monitor = monitor.name
end

hl.on("window.open", function(window)
    if not is_calendar(window) then return end
    local monitor = pending_monitor and hl.get_monitor(pending_monitor)
    pending_monitor = nil
    place(window, monitor or window.monitor or hl.get_active_monitor())
end)

return M
