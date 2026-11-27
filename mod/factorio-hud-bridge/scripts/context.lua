-- Reading live entities: what a crafter or drill is producing, and how fast.
--
-- 2.1 facts (verified against the bundled runtime-api.json and measured in-engine):
--   * LuaEntity.get_recipe() returns (LuaRecipe?, LuaQualityPrototype?) — the
--     force's runtime recipe, not the prototype. Use .prototype for the static data.
--   * LuaEntity.previous_recipe (furnaces only) is a RecipeIDAndQualityIDPair table.
--   * LuaEntity.productivity_bonus covers modules, beacons and the machine's base
--     effect but NOT recipe research productivity (LuaRecipe.productivity_bonus).
--     For drills it does include the force's mining productivity.
--   * LuaEntity has no mining_speed; effective = prototype.mining_speed * (1 + speed_bonus).
--   * A freshly built or unpowered drill reports mining_target = nil until its first
--     mining cycle, so fall back to the resources under its mining area.

local calculator = require("scripts.calculator")

local M = {}

M.CRAFT_TYPES = calculator.CRAFTER_TYPES
M.MINE_TYPES = { ["mining-drill"] = true }

local function to_recipe_prototype(rid)
    if rid == nil then return nil end
    if type(rid) == "string" then return prototypes.recipe[rid] end
    local ok, kind = pcall(function() return rid.object_name end)
    if not ok then return nil end
    if kind == "LuaRecipe" then return rid.prototype end
    if kind == "LuaRecipePrototype" then return rid end
    return nil
end

-- Returns (LuaRecipePrototype, force LuaRecipe, from_previous) or nil.
function M.recipe_of(entity)
    local ok, r = pcall(function() return entity.get_recipe() end)
    if ok and r then return r.prototype, r, false end
    if entity.type == "furnace" then
        local ok2, prev = pcall(function() return entity.previous_recipe end)
        if ok2 and prev then
            local proto = to_recipe_prototype(prev.name)
            if proto then return proto, entity.force.recipes[proto.name], true end
        end
    end
    return nil, nil, false
end

-- Resources that spawn on the surface's planet, as a set for calculator opts.resources.
-- Measured in-engine (2.1.25): planet.prototype.map_gen_settings.autoplace_settings.entity
-- lists them, e.g. nauvis = iron/copper ore, coal, stone, crude oil, uranium ore;
-- vulcanus = calcite, coal, sulfuric-acid-geyser, tungsten ore.
-- Surfaces without a planet (space platforms) plan for Nauvis.
-- Returns (set or nil = no filtering, planet name). Cached per planet: it only depends
-- on prototypes, so a module-local cache is desync-safe.
local planet_cache = {}

function M.planet_resources(surface)
    local planet = surface and surface.valid and surface.planet or nil
    local name = planet and planet.name or "nauvis"
    local hit = planet_cache[name]
    if hit ~= nil then return hit or nil, name end

    local proto = planet and planet.prototype or prototypes.space_location[name]
    local mgs = proto and proto.map_gen_settings
    local es = mgs and mgs.autoplace_settings and mgs.autoplace_settings["entity"]
    local set, n = {}, 0
    for res in pairs(es and es.settings or {}) do
        local p = prototypes.entity[res]
        if p and p.type == "resource" then
            set[res] = true
            n = n + 1
        end
    end
    if n == 0 then set = nil end              -- unknown planet / modded map gen: don't filter
    planet_cache[name] = set or false
    return set, name
end

function M.drill_speed(entity)
    return (entity.prototype.mining_speed or 0) * (1 + (entity.speed_bonus or 0))
end

function M.drill_target(entity)
    local t = entity.mining_target
    if t and t.valid then return t end
    local cats = entity.prototype.resource_categories or {}
    local found = entity.surface.find_entities_filtered{ area = entity.mining_area, type = "resource" }
    local counts, best, best_n = {}, nil, 0
    for _, r in pairs(found) do
        if cats[r.prototype.resource_category] then
            local n = (counts[r.name] or 0) + 1
            counts[r.name] = n
            if n > best_n then best, best_n = r, n end
        end
    end
    return best
end

-- Describes what a crafter / drill is doing. Returns nil for other entity types.
--   craft: { kind, product, rate, recipe, machine_name, speed, prod, research_prod,
--            speed_bonus, from_prev }
--   mine:  { kind, product, rate, resource, machine_name, speed, prod, speed_bonus, yield }
--   either may instead carry { kind, error = "..." }.
function M.describe(entity)
    local t = entity.type
    if M.CRAFT_TYPES[t] then
        local rp, force_recipe, from_prev = M.recipe_of(entity)
        if not rp then return { kind = "craft", error = "No recipe set" } end

        local product = nil
        local main = rp.main_product
        if main then
            product = main.name
        elseif rp.products[1] then
            product = rp.products[1].name
        end
        if not product then return { kind = "craft", recipe = rp, error = "Recipe has no products" } end

        local idx = nil
        for i, p in pairs(rp.products) do
            if p.name == product then
                idx = i
                break
            end
        end

        local machine_prod = 0
        if calculator.allows_productivity(rp) then machine_prod = entity.productivity_bonus or 0 end
        local research_prod = force_recipe and force_recipe.productivity_bonus or 0
        local prod = calculator.clamp_productivity(rp, machine_prod + research_prod)
        local speed = entity.crafting_speed
        local per_craft = idx and rp.get_product_amount(idx, prod) or 0
        local rate = 0
        if rp.energy > 0 then rate = per_craft * speed / rp.energy end

        return {
            kind = "craft", product = product, rate = rate, recipe = rp,
            machine_name = entity.name, speed = speed, prod = prod,
            research_prod = research_prod, speed_bonus = entity.speed_bonus or 0,
            from_prev = from_prev,
        }
    elseif M.MINE_TYPES[t] then
        local target = M.drill_target(entity)
        if not target then return { kind = "mine", error = "No resource in range" } end
        local rproto = target.prototype
        local mp = rproto.mineable_properties
        local first = mp.products and mp.products[1]
        if not first then return { kind = "mine", error = "Resource yields nothing" } end

        -- Infinite resources (crude oil, …) produce in proportion to their yield.
        local yield = 1
        if rproto.infinite_resource and (rproto.normal_resource_amount or 0) > 0 then
            yield = target.amount / rproto.normal_resource_amount
        end
        local per_action = calculator.expected_amount(first) * yield
        local speed = M.drill_speed(entity)
        local prod = math.max(0, entity.productivity_bonus or 0)
        local rate = speed * per_action / mp.mining_time * (1 + prod)

        return {
            kind = "mine", product = first.name, rate = rate, resource = rproto,
            machine_name = entity.name, speed = speed, prod = prod,
            speed_bonus = entity.speed_bonus or 0, yield = yield,
        }
    end
    return nil
end

return M
