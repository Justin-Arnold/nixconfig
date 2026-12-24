-- https://wiki.hypr.land/Configuring/Basics/Workspace-Rules/

-- The floating workspaces, on Super + backtick, are in workspace_navigation.lua.
local groups = require("hyprland.config.workspace_navigation")

-- Groups with a monitor stay on it, the rest follow focus
for _, group in ipairs(groups) do
    if group.monitor then
        for slot, workspace in ipairs(group.workspaces) do
            hl.workspace_rule({
                workspace = tostring(workspace),
                monitor = group.monitor,
                default = slot == 1 or nil,
            })
        end
    end
end
