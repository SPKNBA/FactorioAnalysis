-- Hotkey: send the machine under the cursor (or the panel's target) to the live web view.
data:extend({
    {
        type = "custom-input",
        name = "fhud-send-to-web",
        key_sequence = "CONTROL + SHIFT + W",
        consuming = "none",
        action = "lua",
    },
})
