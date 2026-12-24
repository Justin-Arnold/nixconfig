-- Loads the whole Hyprland config against a stand-in for Hyprland's Lua API
-- and checks the hotkey hints: that every bind has a description, what the
-- hint says for a set of held modifiers, and when it shows and hides. Also
-- the host's monitors, workspace groups and laptop binds.
--
-- usage: lua test.lua <dir holding hyprland/init.lua>
-- POWER_MODE=power-saver runs the Battery Saver checks instead

local root = assert(arg[1], "usage: lua test.lua <config dir>")
package.path = root .. "/?.lua;" .. root .. "/?/init.lua;" .. package.path

local failures = 0
local function check(name, ok, detail)
    if ok then
        print("ok   " .. name)
    else
        failures = failures + 1
        print("FAIL " .. name .. (detail and ("\n     " .. tostring(detail):gsub("\n", "\n     ")) or ""))
    end
end

-- The stand-in ---------------------------------------------------------

-- Anything not modelled below is a callable, indexable no-op.
local anything = setmetatable({}, {
    __index = function(self) return self end,
    __call = function(self) return self end,
})

local binds, handlers, timers, notifications, down = {}, {}, {}, {}, {}
local monitors, configs, workspace_rules = {}, {}, {}
local active_monitor -- what hl.get_active_monitor returns

-- What the config dispatches, as { what, where }.
local dispatched = {}
local shown_special -- the special workspace showing, for the Tab mode checks
local function with_rest(t) return setmetatable(t, { __index = function() return anything end }) end

hl = setmetatable({
    bind = function(keys, action, opts)
        table.insert(binds, { keys = keys, action = action, opts = opts })
        return anything
    end,
    on = function(event, fn)
        handlers[event] = handlers[event] or {}
        table.insert(handlers[event], fn)
        return anything
    end,
    timer = function(fn, opts)
        local timer = { fn = fn, timeout = opts.timeout, type = opts.type, enabled = true }
        function timer:set_enabled(value) self.enabled = value end
        table.insert(timers, timer)
        return timer
    end,
    notification = {
        create = function(opts)
            local n = { text = opts.text, timeout = opts.timeout, alive = true }
            function n:set_text(text) self.text = text end
            function n:dismiss() self.alive = false end
            function n:is_alive() return self.alive end
            table.insert(notifications, n)
            return n
        end,
    },
    is_key_down = function(code) return down[code] == true end,
    plugin = with_rest({
        hy3 = with_rest({ move_to_workspace = function(ws) return { "send", ws } end }),
    }),
    dsp = with_rest({
        focus = function(opts) return { "focus", opts.workspace } end,
        workspace = with_rest({ toggle_special = function(name) return { "toggle", name } end }),
        window = with_rest({ move = function(opts) return { "move", opts.workspace } end }),
    }),
    dispatch = function(d) table.insert(dispatched, d) end,
    monitor = function(rule) table.insert(monitors, rule) return anything end,
    config = function(values) table.insert(configs, values) return anything end,
    workspace_rule = function(rule) table.insert(workspace_rules, rule) return anything end,
    get_active_monitor = function() return active_monitor end,
    get_active_window = function() return { stable_id = 1 } end,
    get_active_special_workspace = function() return shown_special end,
}, { __index = function() return anything end })

-- The generated scene binds, as `scene binds` writes them.
local scene_file = "/etc/xdg/scene/hyprland.lua"
local scene_binds = [[hl.bind("SUPER + ALT + S", hl.dsp.exec_cmd("scene save --notify"), { description = 'Scene: Save snapshot' })]]
-- The soundboard command, present where roles.soundboard is on.
local soundboard_cmd = "/run/current-system/sw/bin/soundboard"
local real_open, real_dofile = io.open, dofile
io.open = function(path, ...)
    if path == scene_file or path == soundboard_cmd then return { close = function() end } end
    return real_open(path, ...)
end
dofile = function(path)
    if path == scene_file then return assert(load(scene_binds))() end
    return real_dofile(path)
end

require("hyprland.init")
local hotkeys = require("hyprland.config.hotkeys")
local displays = require("hyprland.data.displays")
local host = require("hyprland.data.host")
local saver = os.getenv("POWER_MODE") == "power-saver"

-- Monitors and Battery Saver ------------------------------------------

local function monitor_rule(output)
    for _, rule in ipairs(monitors) do
        if rule.output == output then return rule end
    end
end
local function animations_off()
    for _, values in ipairs(configs) do
        if values.animations and values.animations.enabled == false then return true end
    end
    return false
end

check("a catch-all rule places any other monitor", monitor_rule("") ~= nil)
for _, monitor in ipairs(displays.monitors) do
    local rule = monitor_rule(monitor.output)
    local want = (saver and host.laptop and monitor.power_saver_mode) or monitor.mode
    check("monitor " .. monitor.name .. " runs at " .. want,
          rule and rule.mode == want and rule.scale == monitor.scale and rule.position == monitor.position,
          rule and rule.mode)
end
if saver and host.laptop then
    check("Battery Saver turns animations off", animations_off())
else
    check("animations stay on " .. (saver and "where Battery Saver doesn't apply" or "outside Battery Saver"),
          not animations_off())
end

local pinned = 0
for _, group in ipairs(displays.groups) do
    if group.monitor then pinned = pinned + #group.workspaces end
end
check("only workspaces of groups with a monitor get a rule", #workspace_rules == pinned,
      #workspace_rules .. " rules for " .. pinned .. " workspaces")

if saver then
    -- Battery Saver doesn't touch binds, so stop here
    if failures > 0 then
        print(failures .. " check(s) failed")
        os.exit(1)
    end
    print("all checks passed")
    os.exit(0)
end

-- Binds ----------------------------------------------------------------

local missing, seen, duplicates = {}, {}, {}
for _, bind in ipairs(binds) do
    local opts = bind.opts or {}
    if not (opts.description or opts.desc) then
        table.insert(missing, bind.keys)
    end
    local mods, key = hotkeys.parse(bind.keys)
    local names = {}
    for mod in pairs(mods) do table.insert(names, mod) end
    table.sort(names)
    local combo = table.concat(names, "+") .. "+" .. tostring(key)
    if seen[combo] then table.insert(duplicates, bind.keys) end
    seen[combo] = true
end
check("the config makes its binds", #binds > 30, #binds .. " binds")
check("every bind has a description", #missing == 0, table.concat(missing, ", "))
check("no two binds share a key combination", #duplicates == 0, table.concat(duplicates, ", "))
check("every described bind is recorded for the hint, scene binds included",
      #hotkeys.binds == #binds, #hotkeys.binds .. " of " .. #binds)

local function has_line(text, line)
    for l in (text .. "\n"):gmatch("(.-)\n") do
        if l == line then return true end
    end
    return false
end

-- Hint text ------------------------------------------------------------

local super = hotkeys.hint_text({ super = true })
check("holding Super lists the Super binds under a title", super:match("^Super\n") ~= nil, super)
check("binds that differ only in key and the bracketed end share a line",
      has_line(super, "H J K L  →  Focus window (left/down/up/right)"), super)
check("a bind of its own keeps its whole description",
      has_line(super, "Tab  →  Next workspace in group (Tab mode)"), super)
check("keys are shown the way they are printed", has_line(super, "/  →  Search hotkeys"), super)
check("binds with more modifiers come in their own sections",
      super:find("\n%+ Ctrl\n") and super:find("\n%+ Shift\n") and super:find("\n%+ Alt\n")
      and super:find("\n%+ Ctrl\n") < super:find("\n%+ Shift\n"), super)
check("generated scene binds are listed", has_line(super, "S  →  Scene: Save snapshot"), super)
check("the soundboard clips share a line, and stopping has its own",
      has_line(super, "F1 F2 F3 F4 F5 F6 F7 F8 F9  →  Play soundboard clip")
      and has_line(super, "F10  →  Stop soundboard clip"), super)

local ctrl = hotkeys.hint_text({ super = true, ctrl = true })
check("adding Ctrl narrows the list to binds that build on Super + Ctrl",
      ctrl:match("^Super %+ Ctrl\n") and not ctrl:find("Focus window")
      and has_line(ctrl, "H J K L  →  Resize window (narrower/taller/shorter/wider)"), ctrl)

local group_keys, group_names = {}, {}
for key, group in ipairs(displays.groups) do
    table.insert(group_keys, tostring(key))
    table.insert(group_names, group.name)
end
local shift = hotkeys.hint_text({ super = true, shift = true })
check("meeting privacy is on Super + Shift + P",
      seen["shift+super+P"] and has_line(shift, "P  →  Toggle meeting privacy"), shift)
check("sending a window to another workspace group is on Super + Shift",
      has_line(shift, table.concat(group_keys, " ") .. "  →  Send window to workspace group ("
               .. table.concat(group_names, "/") .. ")")
      and has_line(shift, "Tab  →  Next workspace to send to (Tab mode)")
      and not ctrl:find("Send window"), shift)

check("Super + Escape locks the screen", seen["super+Escape"])
check("Super + Shift + B toggles Battery Saver only on laptops",
      (seen["shift+super+B"] or false) == host.laptop)
for _, key in ipairs({ "Down", "Up" }) do
    check("Super + Brightness " .. key .. " controls the keyboard light only on laptops",
          (seen["super+XF86MonBrightness" .. key] or false) == host.laptop)
end
check("plain brightness keys still control the screen", seen["+XF86MonBrightnessDown"] and seen["+XF86MonBrightnessUp"])
check("volume keys are bound", seen["+XF86AudioRaiseVolume"] and seen["+XF86AudioLowerVolume"])

local none = hotkeys.hint_text({ super = true, ctrl = true, shift = true, alt = true })
check("a set of modifiers with no binds says so", none == "No hotkeys build on Super + Ctrl + Shift + Alt", none)

-- Showing and hiding ---------------------------------------------------

local SUPER, CTRL, ONE, A = 133, 37, 10, 38

-- Hyprland may record a key after the event runs, so the stand-in does too.
local function key(code, state)
    for _, fn in ipairs(handlers["input.keyboard.key"]) do
        fn(code, 0, state)
    end
    down[code] = state == 1 or nil
end
local function press(code) key(code, 1) end
local function release(code) key(code, 0) end
local function fire(timer)
    if timer and timer.enabled then
        timer.enabled = false
        timer.fn()
    end
end
local function latest() return notifications[#notifications] end

press(SUPER)
local timer = timers[#timers]
check("holding Super starts a one-shot timer of the configured delay",
      timer and timer.type == "oneshot" and timer.timeout == hotkeys.delay_ms and #notifications == 0)
fire(timer)
check("when the timer fires, the hint shows", #notifications == 1 and latest().alive and latest().text == super,
      latest() and latest().text)

press(CTRL)
check("adding Ctrl while the hint shows narrows it in place", #notifications == 1 and latest().text == ctrl,
      latest().text)
release(CTRL)
check("letting go of Ctrl widens it again", latest().text == super, latest().text)
release(SUPER)
check("letting go of Super hides it", not latest().alive)

local before = #timers
press(SUPER)
press(ONE)
check("pressing another key during the hold stops the timer", #timers == before + 1 and not timers[#timers].enabled)
release(ONE)
press(CTRL)
check("and no new timer starts for the rest of that hold", #timers == before + 1)
release(CTRL)
release(SUPER)
check("so the hint never shows", #notifications == 1)

press(A)
release(A)
press(SUPER)
fire(timers[#timers])
check("typing before Super is held does not stop the hint", #notifications == 2 and latest().alive)
press(ONE)
check("a key pressed once the hint shows leaves it up", latest().alive)
release(ONE)
release(SUPER)
check("letting go of Super still hides it", not latest().alive)

press(SUPER)
local early = timers[#timers]
release(SUPER)
fire(early)
check("letting go before the delay means the hint never shows", not early.enabled and #notifications == 2)

-- Workspace taps -------------------------------------------------------

local SHIFT = 50

local function tap(keys, times)
    for _, bind in ipairs(binds) do
        if bind.keys == keys then
            for _ = 1, times or 1 do bind.action() end
            return
        end
    end
    error("no bind " .. keys)
end
local function last()
    local d = dispatched[#dispatched]
    return d and (d[1] .. " " .. tostring(d[2])) or "nothing"
end

check("the floating workspaces moved off F", not seen["super+F"] and not seen["shift+super+F"])
check("the floating workspaces moved off 0", not seen["super+0"] and not seen["shift+super+0"])
check("the hint shows the backtick for both floating workspace actions",
      has_line(super, "`  →  Toggle floating workspace")
      and has_line(shift, "`  →  Move window to floating workspace"), super)

for slot = 1, 3 do
    local count = #dispatched
    press(SUPER)
    tap("SUPER + grave", slot)
    check("Super + grave waits for Super release", #dispatched == count, last())
    release(SUPER)
    check("toggle floating workspace " .. slot, #dispatched == count + 1
          and last() == "toggle floating-" .. slot, last())

    press(SUPER)
    press(SHIFT)
    tap("SUPER + SHIFT + grave", slot)
    release(SHIFT)
    check("releasing Shift alone does not move the window", #dispatched == count + 1, last())
    release(SUPER)
    check("move window to floating workspace " .. slot, #dispatched == count + 2
          and last() == "move special:floating-" .. slot, last())
end

press(SUPER)
tap("SUPER + grave", 5)
release(SUPER)
check("more than three taps stops at the third", last() == "toggle floating-3", last())

press(SUPER)
tap("SUPER + 1", 2)
release(SUPER)
check("the screen groups still pick a workspace by taps", last() == "focus 2", last())

press(SUPER)
tap("SUPER + grave")
press(9)
release(9)
release(SUPER)
check("Escape still cancels a pick", last() == "focus 2", last())

tap("SUPER + F12")
tap("SUPER + grave")
check("in Tab mode Super + grave shows the first floating workspace at once", last() == "toggle floating-1", last())
shown_special = { name = "special:floating-1" }
tap("SUPER + Tab")
check("and Super + Tab steps to the next while one is showing", last() == "toggle floating-2", last())
shown_special = { name = "special:floating-3" }
tap("SUPER + Tab")
check("wrapping round after the third", last() == "toggle floating-1", last())

-- Tab mode goes through the group on the focused monitor, or the one
-- holding the active workspace when groups follow focus
shown_special = nil
for _, group in ipairs(displays.groups) do
    local output = group.monitor
    active_monitor = {
        name = output and not output:match("^desc:") and output or "eDP-1",
        description = output and output:match("^desc:(.*)") or "Built-in display",
        active_workspace = { id = group.workspaces[1] },
    }
    tap("SUPER + Tab")
    check("Super + Tab in group " .. group.name .. " goes to its next workspace",
          last() == "focus " .. tostring(group.workspaces[2]), last())
end

-- renCal uses a single window. Check both a fresh map and a launch that
-- reuses it while another monitor is focused.
local calendar = require("hyprland.config.rencal")
local function display(name, width, height, scale, workspace)
    return {
        name = name, width = width, height = height, scale = scale, transform = 0,
        active_workspace = { id = workspace },
        reserved = { top = 45, bottom = 0, left = 0, right = 0 },
    }
end
local laptop = display("panel", 3456, 2160, 2, 1)
local wide = display("wide", 3440, 1440, 1, 2)
local side = display("side", 2560, 2880, 1.25, 3)
local main = { initial_class = "rencal", initial_title = "renCal", workspace = laptop.active_workspace }
local settings = { initial_class = "rencal", initial_title = "Settings" }
local windows, actions = { settings }, {}
hl.get_windows = function() return windows end
hl.get_monitor_at_cursor = function() return side end
hl.get_monitor = function(name) return name == side.name and side or nil end
hl.dsp.window = setmetatable({}, { __index = function(_, name)
    return function(opts) return { name = name, opts = opts } end
end })
hl.dsp.focus = hl.dsp.window.focus
hl.dispatch = function(action)
    assert(action.opts.window == main, "only the main calendar should be targeted")
    actions[action.name] = action.opts
end
local function sized(x, y)
    return actions.resize and actions.resize.x == x and actions.resize.y == y
        and not actions.resize.relative and actions.center and actions.focus
end

active_monitor = laptop
calendar.prepare(true)
for _, fn in ipairs(handlers["window.open"]) do fn(settings) end
check("Settings doesn't consume the clock launch", next(actions) == nil)
for _, fn in ipairs(handlers["window.open"]) do fn(main) end
check("clock targets the DualUp under the pointer", sized(1434, 1000)
      and actions.float and actions.move.workspace == side.active_workspace)

windows, actions, active_monitor = { settings, main }, {}, wide
main.fullscreen = 2
calendar.prepare(false)
check("launcher restores a fullscreen calendar on the ultrawide", sized(1500, 1000)
      and actions.fullscreen_state.internal == 0 and actions.move.workspace == wide.active_workspace)

actions, active_monitor = {}, laptop
main.floating, main.fullscreen = true, 0
calendar.prepare(false)
check("a floating relaunch on the laptop keeps its workspace and respects the bar",
      sized(1210, 776) and not actions.move and not actions.float)

if failures > 0 then
    print(failures .. " check(s) failed")
    os.exit(1)
end
print("all checks passed")
