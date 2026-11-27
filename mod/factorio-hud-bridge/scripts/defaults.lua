-- Hand-curated default recipe picks and raw-material list.
-- When a product has several recipes, we pick the one players usually want.
return {
    raw = {
        water = true,
        steam = true,
        wood = true,
    },
    -- product -> recipe-name   ("__raw__" means treat as raw input, not craftable)
    overrides = {
        ["petroleum-gas"] = "basic-oil-processing",
        ["heavy-oil"] = "advanced-oil-processing",
        ["light-oil"] = "advanced-oil-processing",
        ["solid-fuel"] = "solid-fuel-from-light-oil",
        ["uranium-235"] = "uranium-processing",
        ["uranium-238"] = "uranium-processing",
    },
}
