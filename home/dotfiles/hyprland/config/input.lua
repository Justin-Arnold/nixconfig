-- https://wiki.hypr.land/Configuring/Variables/#input

hl.config({
    input = {
        kb_layout  = "us",
        kb_variant = "",
        kb_model   = "",
        kb_options = "",
        kb_rules   = "",

        follow_mouse = 1,

        sensitivity = 0, -- -1.0 - 1.0, 0 means no modification.

        -- Touchpad only, does nothing on the desktop
        touchpad = {
            natural_scroll = true,
            tap_to_click = true,
            -- Two finger click is right click, like on a Mac
            clickfinger_behavior = true,
            disable_while_typing = true,
        },
    },
})

-- Three finger swipe between workspaces
hl.gesture({
    fingers = 3,
    direction = "horizontal",
    action = "workspace",
})
