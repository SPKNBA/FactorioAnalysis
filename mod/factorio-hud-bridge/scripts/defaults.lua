-- Hand-curated default recipe picks and raw-material list.
return {
    -- Always treated as raw inputs (never expanded further).
    raw = {
        water = true,
        steam = true,
        wood = true,
    },

    -- product -> ordered recipe preferences. When the HUD respects research, the
    -- first preference the force has unlocked wins; if none are unlocked, the
    -- solver falls back to its normal scoring over every unlocked producer.
    -- (A plain "__raw__" string means: treat as a raw input, never craft it.)
    overrides = {
        ["petroleum-gas"] = { "basic-oil-processing", "advanced-oil-processing" },
        ["heavy-oil"]     = { "advanced-oil-processing" },
        ["light-oil"]     = { "advanced-oil-processing" },
        ["solid-fuel"]    = { "solid-fuel-from-light-oil", "solid-fuel-from-petroleum-gas", "solid-fuel-from-heavy-oil" },
        ["uranium-235"]   = { "uranium-processing" },
        ["uranium-238"]   = { "uranium-processing" },
    },
}
