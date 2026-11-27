-- Production-chain calculator. Walks prototypes.recipe + prototypes.entity.
--
-- solve(product, rate, opts) -> {
--   root = {name, rate, kind, recipe, machine, machines, byproducts, children, note},
--   machines = { [entity_name] = count },
--   raws = { [item_name] = rate },
--   byproducts = { [item_name] = rate },
-- }
--
-- opts:
--   root_machine_name       -- entity prototype to use at the root (overrides fastest pick)
--   root_machine_speed      -- effective crafting_speed to use at the root
--   root_productivity_bonus -- additive fraction (0.3 = +30%)

local defaults = require("scripts.defaults")

local M = {}

-- ───── caches rebuilt on_init / on_configuration_changed ─────

local producers_cache = nil          -- product-name -> { recipe_prototype, ... }
local crafters_by_cat_cache = nil    -- category -> { entity_prototype, ... }
local miners_by_cat_cache = nil      -- resource_category -> { entity_prototype, ... }
local resource_cache = nil           -- product-name -> resource_prototype (first one found)

local function build_caches()
    producers_cache = {}
    crafters_by_cat_cache = {}
    miners_by_cat_cache = {}
    resource_cache = {}

    for _, recipe in pairs(prototypes.recipe) do
        for _, prod in pairs(recipe.products) do
            local name = prod.name
            producers_cache[name] = producers_cache[name] or {}
            table.insert(producers_cache[name], recipe)
        end
    end

    for _, ent in pairs(prototypes.entity) do
        local t = ent.type
        if t == "assembling-machine" or t == "furnace" or t == "rocket-silo" then
            local cats = ent.crafting_categories
            if cats then
                for cat in pairs(cats) do
                    crafters_by_cat_cache[cat] = crafters_by_cat_cache[cat] or {}
                    table.insert(crafters_by_cat_cache[cat], ent)
                end
            end
        elseif t == "mining-drill" then
            local cats = ent.resource_categories
            if cats then
                for cat in pairs(cats) do
                    miners_by_cat_cache[cat] = miners_by_cat_cache[cat] or {}
                    table.insert(miners_by_cat_cache[cat], ent)
                end
            end
        elseif t == "resource" then
            -- MineableProperties runtime: .products (array of Product), .mining_time,
            -- optional .required_fluid / .fluid_amount. No '.minable' field —
            -- accessing a missing key on a Factorio userdata throws.
            local mp = ent.mineable_properties
            if mp and mp.products then
                for _, p in pairs(mp.products) do
                    resource_cache[p.name] = resource_cache[p.name] or ent
                end
            end
        end
    end
end

function M.rebuild_caches()
    build_caches()
end

local function ensure_caches()
    if not producers_cache then build_caches() end
end

-- ───── picking recipes and machines ─────

local function score_recipe(r, product)
    local n = r.name
    if n:find("recycling", 1, true) then return -100 end
    if n:find("barrel", 1, true) then return -80 end
    -- self-looping recipe (ingredient includes the same product): low priority
    for _, ing in pairs(r.ingredients) do
        if ing.name == product then return -50 end
    end
    if n == product then return 100 end
    if r.main_product and r.main_product.name == product then return 80 end
    return 10
end

local function default_recipe_for(product)
    local ov = defaults.overrides[product]
    if ov == "__raw__" then return nil end
    if ov and prototypes.recipe[ov] then return prototypes.recipe[ov] end
    local prods = producers_cache[product] or {}
    local best, best_s = nil, -math.huge
    for _, r in ipairs(prods) do
        local s = score_recipe(r, product)
        if s > best_s then best, best_s = r, s end
    end
    return best
end

-- Factorio 2.1:
--   crafter prototype:  get_crafting_speed(quality?) — method (crafting speed
--                       scales with Space Age quality tiers, so it's parametric)
--   drill  prototype:   .mining_speed — still a plain read-only field
local function proto_crafting_speed(ent) return ent.get_crafting_speed() end
local function proto_mining_speed(ent)   return ent.mining_speed or 0 end

local function fastest_crafter_for_recipe(recipe)
    -- Factorio 2.1: LuaRecipePrototype.categories is a read-only array of
    -- category strings (replaces the old singular .category). Union all
    -- eligible crafters and take the fastest.
    local best, best_speed = nil, -1
    for _, cat in pairs(recipe.categories or {}) do
        for _, m in ipairs(crafters_by_cat_cache[cat] or {}) do
            local s = proto_crafting_speed(m)
            if s > best_speed then best, best_speed = m, s end
        end
    end
    return best
end

local function fastest_miner_for(resource)
    local cat = resource.resource_category
    local best, best_speed = nil, -1
    for _, d in ipairs(miners_by_cat_cache[cat] or {}) do
        local s = proto_mining_speed(d)
        if s > best_speed then best, best_speed = d, s end
    end
    return best
end

-- ───── product queries used by the GUI picker ─────

function M.has_recipe_or_resource(name)
    ensure_caches()
    if producers_cache[name] then return true end
    if resource_cache[name] then return true end
    if defaults.raw[name] then return true end
    return false
end

-- ───── the solver ─────

-- Factorio 2.1 exposes recipe.get_product_amount(product_index, productivity?) which
-- internally handles independent_probability (the old .probability was removed),
-- extra_count_fraction, ignored_by_productivity, amount_min/amount_max, and the
-- recipe's maximum_productivity cap. We use it instead of reimplementing the math.
local function product_index(recipe, product_name)
    for i, p in pairs(recipe.products) do
        if p.name == product_name then return i, p end
    end
    return nil, nil
end

-- For the fallback mining computation we still need the per-action amount directly.
local function product_base_amount(p)
    if p.amount then return p.amount end
    return ((p.amount_min or 0) + (p.amount_max or 0)) * 0.5
end

local function mine_node(product, rate, resource, machine_totals, raw_totals)
    raw_totals[product] = (raw_totals[product] or 0) + rate

    local mp = resource.mineable_properties
    local per_action = 1
    for _, p in pairs(mp.products or {}) do
        if p.name == product then
            per_action = product_base_amount(p)
            if per_action <= 0 then per_action = 1 end
            break
        end
    end

    local drill = fastest_miner_for(resource)
    local node = {
        name = product, rate = rate, kind = "mine",
        drill = drill, drills_needed = 0,
        fluid_input = nil, children = {}, byproducts = {},
        note = "mining " .. resource.name,
    }
    if drill then
        local per_drill = proto_mining_speed(drill) * per_action / mp.mining_time
        if per_drill > 0 then
            node.drills_needed = rate / per_drill
        end
        machine_totals[drill.name] = (machine_totals[drill.name] or 0) + node.drills_needed
        if mp.required_fluid and mp.fluid_amount and mp.fluid_amount > 0 then
            local fluid_per_mine = mp.fluid_amount / per_action
            node.fluid_input = { name = mp.required_fluid, rate = fluid_per_mine * rate }
        end
    end
    return node
end

local function build(product, rate, path, opts, machine_totals, raw_totals, byproduct_totals)
    if rate <= 0 then
        return { name = product, rate = 0, kind = "raw", note = "zero demand", children = {}, byproducts = {} }
    end

    if defaults.raw[product] then
        raw_totals[product] = (raw_totals[product] or 0) + rate
        return { name = product, rate = rate, kind = "raw", note = "raw (default)", children = {}, byproducts = {} }
    end

    -- Prefer mining when the product is a mineable resource.
    local resource = resource_cache[product]
    local recipe = nil
    if resource then
        return mine_node(product, rate, resource, machine_totals, raw_totals)
    end

    recipe = default_recipe_for(product)
    if not recipe then
        raw_totals[product] = (raw_totals[product] or 0) + rate
        return { name = product, rate = rate, kind = "raw", note = "no recipe", children = {}, byproducts = {} }
    end

    if path[product] then
        raw_totals[product] = (raw_totals[product] or 0) + rate
        return {
            name = product, rate = rate, kind = "raw", recipe = recipe,
            note = "loop broken", children = {}, byproducts = {},
        }
    end

    local prod_idx = product_index(recipe, product)
    if not prod_idx then
        raw_totals[product] = (raw_totals[product] or 0) + rate
        return { name = product, rate = rate, kind = "raw",
                 note = "recipe produces no " .. product, children = {}, byproducts = {} }
    end

    local is_root = (next(path) == nil)

    local machine
    if is_root and opts.root_machine_name and prototypes.entity[opts.root_machine_name] then
        machine = prototypes.entity[opts.root_machine_name]
    else
        machine = fastest_crafter_for_recipe(recipe)
    end
    if not machine then
        raw_totals[product] = (raw_totals[product] or 0) + rate
        return { name = product, rate = rate, kind = "raw",
                 note = "no crafter for " .. recipe.name,
                 children = {}, byproducts = {} }
    end

    local machine_speed = proto_crafting_speed(machine)
    local prod_bonus = 0
    if is_root then
        if opts.root_machine_speed and opts.root_machine_speed > 0 then
            machine_speed = opts.root_machine_speed
        end
        if opts.root_productivity_bonus then
            prod_bonus = opts.root_productivity_bonus
        end
    end

    -- get_product_amount handles: independent_probability, ignored_by_productivity,
    -- extra_count_fraction, amount_min/max, and the recipe's maximum_productivity cap.
    -- If productivity isn't allowed by the recipe's allowed_effects, the cap is 0 and
    -- the method returns the base amount regardless of the passed productivity.
    local output_per_craft = recipe.get_product_amount(prod_idx, prod_bonus)
    local crafts_per_sec = machine_speed / recipe.energy    -- recipe.energy = crafting time
    local output_rate_per_machine = output_per_craft * crafts_per_sec
    local machines_needed = 0
    if output_rate_per_machine > 0 then
        machines_needed = rate / output_rate_per_machine
    end
    machine_totals[machine.name] = (machine_totals[machine.name] or 0) + machines_needed

    local crafts_per_sec_total = 0
    if output_per_craft > 0 then
        crafts_per_sec_total = rate / output_per_craft
    end

    local node = {
        name = product, rate = rate, kind = "craft",
        recipe = recipe, machine = machine, machines_needed = machines_needed,
        crafts_per_sec_each = crafts_per_sec,
        children = {}, byproducts = {},
    }

    -- Byproducts: same method, different product index.
    for i, p in pairs(recipe.products) do
        if p.name ~= product then
            local bp_amount = recipe.get_product_amount(i, prod_bonus)
            if bp_amount > 0 then
                local bp_rate = bp_amount * crafts_per_sec_total
                table.insert(node.byproducts, { name = p.name, rate = bp_rate })
                byproduct_totals[p.name] = (byproduct_totals[p.name] or 0) + bp_rate
            end
        end
    end

    -- Children
    local next_path = {}
    for k, v in pairs(path) do next_path[k] = v end
    next_path[product] = true

    for _, ing in pairs(recipe.ingredients) do
        local ing_rate = ing.amount * crafts_per_sec_total
        local child = build(ing.name, ing_rate, next_path, {
            -- children use their own defaults, not the root's overrides
        }, machine_totals, raw_totals, byproduct_totals)
        table.insert(node.children, child)
    end

    return node
end

function M.solve(product, rate, opts)
    ensure_caches()
    opts = opts or {}
    local machine_totals, raw_totals, byproduct_totals = {}, {}, {}
    local root = build(product, rate, {}, opts, machine_totals, raw_totals, byproduct_totals)
    return {
        root = root,
        machines = machine_totals,
        raws = raw_totals,
        byproducts = byproduct_totals,
    }
end

return M
