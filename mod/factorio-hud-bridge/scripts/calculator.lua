-- Production-chain calculator. Walks prototypes.recipe + prototypes.entity.
--
-- solve(product, rate, opts) -> {
--   root       = node tree,
--   machines   = { [entity_name] = count },   -- "character" means hand-crafting
--   raws       = { [item_or_fluid] = rate },
--   byproducts = { [item_or_fluid] = rate },
--   locked     = { [item_or_fluid] = { rate, reason, recipe, machine } },
-- }
--
-- opts:
--   tech               research snapshot from scripts/tech.lua; nil = ignore research
--                      (every recipe and machine allowed, no research bonuses)
--   root_recipe        LuaRecipePrototype the linked root machine actually runs
--   root_machine_name  entity prototype name of the linked root machine
--   root_machine_speed effective crafting / mining speed of the root machine
--   root_productivity  total productivity of the root machine (already capped)
--   root_yield         multiplier on the root drill's per-cycle output (infinite resources)
--   resources          set { [resource entity name] = true } that spawn on the player's planet
--                      (context.planet_resources); nil = any resource. A product whose resource
--                      isn't on this planet is made from its recipe instead (sulfuric acid on
--                      Nauvis), and only shown as mined (imported) when nothing else makes it.
--
-- locked[x].reason is one of:
--   "recipe"       no unlocked recipe makes x            (.recipe = best locked candidate)
--   "machine"      recipe/resource is fine but no unlocked building can run it
--                                                        (.machine = best locked building)
--   "fluid-mining" x is a resource that needs mining-with-fluid research
--
-- Engine facts this relies on (measured on 2.1.25 — see tests/fhud-test):
--   * recipe.get_product_amount(i, prod) applies probabilities and
--     ignored_by_productivity but NOT allowed_effects and NOT the
--     maximum_productivity cap, so callers do both.
--   * A machine's base effect (foundry / EM plant +50%) only counts when the recipe
--     allows productivity; research productivity is added on top of machine effects.
--   * Mining with a required fluid uses fluid_amount / 10 per mining cycle;
--     productivity bonus output needs no extra fluid.

local defaults = require("scripts.defaults")

local M = {}

local CRAFTER_TYPES = { ["assembling-machine"] = true, ["furnace"] = true, ["rocket-silo"] = true }
M.CRAFTER_TYPES = CRAFTER_TYPES

local MAX_DEPTH = 40
local LOW_SCORE = -80   -- recycling / barrel recipes: only used when nothing else makes the product

-- ───── caches (derived from prototypes only, so module-local is desync-safe) ─────

local producers_cache = nil        -- product -> { LuaRecipePrototype, ... }
local crafters_by_cat_cache = nil  -- crafting category -> { LuaEntityPrototype, ... }
local miners_by_cat_cache = nil    -- resource category -> { LuaEntityPrototype, ... }
local resource_cache = nil         -- product -> { resource LuaEntityPrototype, ... }
local all_crafters = nil           -- every non-hidden crafting machine prototype
local all_miners = nil             -- every non-hidden mining drill prototype

local function build_caches()
    producers_cache, crafters_by_cat_cache, miners_by_cat_cache, resource_cache = {}, {}, {}, {}
    all_crafters, all_miners = {}, {}

    for _, recipe in pairs(prototypes.recipe) do
        for _, prod in pairs(recipe.products) do
            local list = producers_cache[prod.name]
            if not list then
                list = {}
                producers_cache[prod.name] = list
            end
            list[#list + 1] = recipe
        end
    end

    for _, ent in pairs(prototypes.entity) do
        local t = ent.type
        if CRAFTER_TYPES[t] and not ent.hidden then
            all_crafters[#all_crafters + 1] = ent
            for cat in pairs(ent.crafting_categories or {}) do
                local list = crafters_by_cat_cache[cat]
                if not list then
                    list = {}
                    crafters_by_cat_cache[cat] = list
                end
                list[#list + 1] = ent
            end
        elseif t == "mining-drill" and not ent.hidden then
            all_miners[#all_miners + 1] = ent
            for cat in pairs(ent.resource_categories or {}) do
                local list = miners_by_cat_cache[cat]
                if not list then
                    list = {}
                    miners_by_cat_cache[cat] = list
                end
                list[#list + 1] = ent
            end
        elseif t == "resource" then
            local mp = ent.mineable_properties
            if mp and mp.minable and mp.products then
                for _, p in pairs(mp.products) do
                    local list = resource_cache[p.name]
                    if not list then
                        list = {}
                        resource_cache[p.name] = list
                    end
                    list[#list + 1] = ent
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

function M.producers_of(name)
    ensure_caches()
    return producers_cache[name] or {}
end

function M.all_machines()
    ensure_caches()
    return all_crafters, all_miners
end

function M.has_recipe_or_resource(name)
    ensure_caches()
    return producers_cache[name] ~= nil or resource_cache[name] ~= nil or defaults.raw[name] == true
end

-- ───── small shared helpers ─────

function M.is_recycling(recipe)
    for _, c in pairs(recipe.categories) do
        if c == "recycling" then return true end
    end
    return recipe.name:find("recycling", 1, true) ~= nil
end

function M.allows_productivity(recipe)
    local ae = recipe.allowed_effects
    return ae ~= nil and ae.productivity == true
end

function M.clamp_productivity(recipe, p)
    if p < 0 then return 0 end
    local cap = recipe.maximum_productivity
    if cap and p > cap then return cap end
    return p
end

-- Average amount of one Product per action (2.1 splits the old .probability into
-- independent_probability and a shared_probability range).
function M.expected_amount(p)
    local a = p.amount
    if a == nil then a = ((p.amount_min or 0) + (p.amount_max or 0)) * 0.5 end
    local prob = p.independent_probability or 1
    local sp = p.shared_probability
    if sp and sp.max and sp.min then prob = prob * (sp.max - sp.min) end
    return a * prob + (p.extra_count_fraction or 0)
end

local function base_effect(machine)
    -- effect_receiver only exists on crafters, drills, labs, agricultural towers.
    local ok, er = pcall(function() return machine.effect_receiver end)
    if ok and er and er.base_effect then return er.base_effect end
    return {}
end

local function product_index(recipe, product_name)
    for i, p in pairs(recipe.products) do
        if p.name == product_name then return i end
    end
    return nil
end

local function copy_path(path, add)
    local p = {}
    for k, v in pairs(path) do p[k] = v end
    p[add] = true
    return p
end

-- ───── picking recipes ─────

local function score_recipe(r, product)
    local n = r.name
    -- self-looping recipe (ingredient includes the same product): low priority
    local self_loop = false
    for _, ing in pairs(r.ingredients) do
        if ing.name == product then
            self_loop = true
            break
        end
    end
    -- Recycling an item back into itself (holmium-ore-recycling) is never a source;
    -- real recycling sources (scrap-recycling -> holmium ore) rank above it.
    if n:find("recycling", 1, true) then return self_loop and -150 or -100 end
    if n:find("barrel", 1, true) then return -80 end
    if self_loop then return -50 end
    if n == product then return 100 end
    if r.main_product and r.main_product.name == product then return 80 end
    return 10
end

local function recipe_usable(recipe, tech)
    return tech == nil or tech.enabled[recipe.name] == true
end

-- Returns (recipe, nil) when a usable recipe exists, (nil, hint) when every real
-- recipe is still locked (hint = the one to research), or (nil, nil) when nothing
-- makes the product at all.
local function choose_recipe(product, tech)
    local ov = defaults.overrides[product]
    if ov == "__raw__" then return nil, nil end

    local first_locked_pref = nil
    if type(ov) == "table" then
        for _, rn in ipairs(ov) do
            local r = prototypes.recipe[rn]
            if r then
                if recipe_usable(r, tech) then return r, nil end
                first_locked_pref = first_locked_pref or r
            end
        end
    end

    local best, best_s = nil, -math.huge            -- usable, normal score
    local best_low, best_low_s = nil, -math.huge    -- usable, recycling/barrel
    local locked, locked_s = nil, -math.huge        -- locked, normal score
    local locked_low, locked_low_s = nil, -math.huge
    for _, r in ipairs(producers_cache[product] or {}) do
        local s = score_recipe(r, product)
        local low = s <= LOW_SCORE
        if recipe_usable(r, tech) then
            if low then
                if s > best_low_s then best_low, best_low_s = r, s end
            elseif s > best_s then
                best, best_s = r, s
            end
        else
            if low then
                if s > locked_low_s then locked_low, locked_low_s = r, s end
            elseif s > locked_s then
                locked, locked_s = r, s
            end
        end
    end

    if best then return best, nil end
    -- Prefer "research the real recipe" over emptying barrels / recycling.
    local hint = first_locked_pref or locked
    if hint then return nil, hint end
    if best_low then return best_low, nil end
    return nil, locked_low
end

-- Where a product comes from: (resource, nil, nil, imported) to mine it, or
-- (nil, recipe, hint) to craft it (see choose_recipe for recipe/hint).
-- `allowed` = resources on the player's planet (nil = any). A resource from another
-- planet is only used when no real recipe exists (iron ore on Vulcanus), and then
-- `imported` is true.
local function choose_source(product, tech, allowed)
    local list = resource_cache[product]
    local elsewhere = nil
    if list then
        if allowed == nil then return list[1], nil, nil, false end
        for _, r in ipairs(list) do
            if allowed[r.name] then return r, nil, nil, false end
        end
        elsewhere = list[1]
    end
    local recipe, hint = choose_recipe(product, tech)
    if elsewhere then
        local cand = recipe or hint
        if not cand or score_recipe(cand, product) <= LOW_SCORE then
            return elsewhere, nil, nil, true
        end
    end
    return nil, recipe, hint
end

-- ───── picking machines ─────

local function crafter_stats(m, allow_prod)
    local be = base_effect(m)
    local speed = (m.get_crafting_speed() or 0) * (1 + (be.speed or 0))
    local prod = allow_prod and (be.productivity or 0) or 0
    return speed * (1 + prod), speed, prod
end

-- Returns (machine, speed, machine_productivity, nil) or (nil, 0, 0, hint_machine).
-- With research on and no building unlocked yet, falls back to hand-crafting.
local function choose_crafter(recipe, tech)
    local allow_prod = M.allows_productivity(recipe)
    local best, best_tp, best_speed, best_prod = nil, -1, 0, 0
    local hint, hint_tp = nil, -1
    local seen = {}
    for _, cat in pairs(recipe.categories) do
        for _, m in ipairs(crafters_by_cat_cache[cat] or {}) do
            if not seen[m.name] then
                seen[m.name] = true
                local tp, speed, prod = crafter_stats(m, allow_prod)
                if tp > hint_tp then hint, hint_tp = m, tp end
                if (tech == nil or tech.machines[m.name]) and tp > best_tp then
                    best, best_tp, best_speed, best_prod = m, tp, speed, prod
                end
            end
        end
    end
    if best then return best, best_speed, best_prod, nil end

    if tech then
        local ch = prototypes.entity["character"]
        if ch then
            local cats = ch.crafting_categories or {}
            for _, cat in pairs(recipe.categories) do
                if cats[cat] then
                    return ch, (ch.get_crafting_speed() or 1) * (tech.hand_speed or 1), 0, nil
                end
            end
        end
    end
    return nil, 0, 0, hint
end

local function drill_stats(d)
    local be = base_effect(d)
    local speed = (d.mining_speed or 0) * (1 + (be.speed or 0))
    local prod = be.productivity or 0
    return speed * (1 + prod), speed, prod
end

local function choose_drill(resource, tech)
    local best, best_tp, best_speed, best_prod = nil, -1, 0, 0
    local hint, hint_tp = nil, -1
    for _, d in ipairs(miners_by_cat_cache[resource.resource_category] or {}) do
        local tp, speed, prod = drill_stats(d)
        if tp > hint_tp then hint, hint_tp = d, tp end
        if (tech == nil or tech.machines[d.name]) and tp > best_tp then
            best, best_tp, best_speed, best_prod = d, tp, speed, prod
        end
    end
    if best then return best, best_speed, best_prod, nil end
    return nil, 0, 0, hint
end

-- ───── the solver ─────

local function raw_leaf(totals, product, rate, note)
    totals.raws[product] = (totals.raws[product] or 0) + rate
    return { name = product, rate = rate, kind = "raw", note = note, children = {}, byproducts = {} }
end

local function locked_leaf(totals, product, rate, reason, recipe, machine)
    local l = totals.locked[product]
    if not l then
        l = {
            rate = 0,
            reason = reason,
            recipe = recipe and recipe.name or nil,
            machine = machine and machine.name or nil,
        }
        totals.locked[product] = l
    end
    l.rate = l.rate + rate
    return { name = product, rate = rate, kind = "locked", reason = reason, children = {}, byproducts = {} }
end

local build -- forward declaration (mine_node recurses into it for mining fluids)

local function mine_node(product, rate, resource, depth, path, opts, totals)
    local tech = opts.tech
    local mp = resource.mineable_properties

    local per_action = 0
    for _, p in pairs(mp.products or {}) do
        if p.name == product then
            per_action = M.expected_amount(p)
            break
        end
    end
    if per_action <= 0 then per_action = 1 end

    local needs_fluid = mp.required_fluid ~= nil and (mp.fluid_amount or 0) > 0
    if tech and needs_fluid and not tech.mining_with_fluid then
        return locked_leaf(totals, product, rate, "fluid-mining", nil, nil)
    end

    local drill, speed, prod
    local root = depth == 0 and opts.root_machine_name and prototypes.entity[opts.root_machine_name]
    if root and root.type == "mining-drill" then
        drill = root
        speed = opts.root_machine_speed or root.mining_speed or 0
        prod = opts.root_productivity or 0
        per_action = per_action * (opts.root_yield or 1)
    else
        local hint
        drill, speed, prod, hint = choose_drill(resource, tech)
        if not drill then
            if tech and hint then return locked_leaf(totals, product, rate, "machine", nil, hint) end
            return raw_leaf(totals, product, rate, "no drill for " .. resource.name)
        end
        if tech then prod = prod + (tech.mining_prod or 0) end
        if prod < 0 then prod = 0 end
    end

    totals.raws[product] = (totals.raws[product] or 0) + rate
    local per_drill = speed * per_action / mp.mining_time * (1 + prod)
    local drills_needed = 0
    if per_drill > 0 then drills_needed = rate / per_drill end
    totals.machines[drill.name] = (totals.machines[drill.name] or 0) + drills_needed

    local node = {
        name = product, rate = rate, kind = "mine",
        resource = resource.name, machine = drill.name, machines_needed = drills_needed,
        children = {}, byproducts = {},
    }

    if needs_fluid then
        local cycles_per_sec = rate / (per_action * (1 + prod))
        local fluid_rate = cycles_per_sec * mp.fluid_amount / 10
        node.children[1] = build(mp.required_fluid, fluid_rate, depth + 1, copy_path(path, product), opts, totals)
    end
    return node
end

build = function(product, rate, depth, path, opts, totals)
    if rate <= 0 then
        return { name = product, rate = 0, kind = "raw", note = "zero demand", children = {}, byproducts = {} }
    end
    if defaults.raw[product] then
        return raw_leaf(totals, product, rate, "raw (default)")
    end

    local tech = opts.tech
    local is_root = depth == 0

    local recipe, hint_recipe
    if is_root and opts.root_recipe then
        -- Linked machine: it is already built and running this exact recipe.
        recipe = opts.root_recipe
    else
        local resource
        resource, recipe, hint_recipe = choose_source(product, tech, opts.resources)
        if resource then
            return mine_node(product, rate, resource, depth, path, opts, totals)
        end
    end

    if not recipe then
        if hint_recipe then return locked_leaf(totals, product, rate, "recipe", hint_recipe, nil) end
        return raw_leaf(totals, product, rate, "no recipe")
    end
    if path[product] or depth >= MAX_DEPTH then
        return raw_leaf(totals, product, rate, "loop broken")
    end

    local prod_idx = product_index(recipe, product)
    if not prod_idx then
        return raw_leaf(totals, product, rate, "recipe produces no " .. product)
    end

    local machine, speed, total_prod
    local root_machine = is_root and opts.root_machine_name and prototypes.entity[opts.root_machine_name]
    if root_machine and CRAFTER_TYPES[root_machine.type] then
        machine = root_machine
        speed = opts.root_machine_speed or (root_machine.get_crafting_speed() or 0)
        total_prod = opts.root_productivity or 0
    else
        local machine_prod, hint
        machine, speed, machine_prod, hint = choose_crafter(recipe, tech)
        if not machine then
            if tech and hint then return locked_leaf(totals, product, rate, "machine", recipe, hint) end
            return raw_leaf(totals, product, rate, "no crafter for " .. recipe.name)
        end
        local research_prod = 0
        if tech and machine.type ~= "character" then
            research_prod = tech.recipe_prod[recipe.name] or 0
        end
        total_prod = M.clamp_productivity(recipe, machine_prod + research_prod)
    end

    local output_per_craft = recipe.get_product_amount(prod_idx, total_prod)
    local crafts_per_sec_each = 0
    if recipe.energy > 0 then crafts_per_sec_each = speed / recipe.energy end
    local per_machine = output_per_craft * crafts_per_sec_each
    local machines_needed = 0
    if per_machine > 0 then machines_needed = rate / per_machine end
    totals.machines[machine.name] = (totals.machines[machine.name] or 0) + machines_needed

    local crafts_total = 0
    if output_per_craft > 0 then crafts_total = rate / output_per_craft end

    local node = {
        name = product, rate = rate, kind = "craft",
        recipe = recipe.name, machine = machine.name, machines_needed = machines_needed,
        productivity = total_prod,
        children = {}, byproducts = {},
    }

    for i, p in pairs(recipe.products) do
        if p.name ~= product then
            local bp_rate = recipe.get_product_amount(i, total_prod) * crafts_total
            if bp_rate > 0 then
                node.byproducts[#node.byproducts + 1] = { name = p.name, rate = bp_rate }
                totals.byproducts[p.name] = (totals.byproducts[p.name] or 0) + bp_rate
            end
        end
    end

    local next_path = copy_path(path, product)
    for _, ing in pairs(recipe.ingredients) do
        local child = build(ing.name, ing.amount * crafts_total, depth + 1, next_path, opts, totals)
        node.children[#node.children + 1] = child
    end

    return node
end

-- ───── selection primitives (shared with scripts/bom.lua) ─────

function M.pick_recipe(product, tech)
    ensure_caches()
    return choose_recipe(product, tech)
end

function M.pick_crafter(recipe, tech)
    ensure_caches()
    return choose_crafter(recipe, tech)
end

function M.pick_drill(resource, tech)
    ensure_caches()
    return choose_drill(resource, tech)
end

-- First resource that yields `product` (any planet).
function M.resource_for(product)
    ensure_caches()
    local list = resource_cache[product]
    return list and list[1] or nil
end

-- See choose_source: (resource, nil, nil, imported) or (nil, recipe, hint).
function M.pick_source(product, tech, allowed)
    ensure_caches()
    return choose_source(product, tech, allowed)
end

function M.is_default_raw(product)
    return defaults.raw[product] == true
end

M.product_index = product_index

function M.solve(product, rate, opts)
    ensure_caches()
    opts = opts or {}
    local totals = { machines = {}, raws = {}, byproducts = {}, locked = {} }
    local root = build(product, rate, 0, {}, opts, totals)
    return {
        root = root,
        machines = totals.machines,
        raws = totals.raws,
        byproducts = totals.byproducts,
        locked = totals.locked,
    }
end

return M
