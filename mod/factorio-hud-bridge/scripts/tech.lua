-- Per-force research snapshot: what the force can actually build and craft.
--
-- The snapshot lives in `storage.tech[force_index]` (plain data only), so every
-- multiplayer peer sees the same thing; it is rebuilt lazily the next time
-- it's read after being marked dirty (research events, periodic refresh, config
-- changes). The solver reads it via opts.tech:
--
--   enabled[recipe]      = true      recipes the force has unlocked
--   recipe_prod[recipe]  = bonus     research productivity (only non-zero entries)
--   machines[entity]     = true      crafters / drills the force can build (its
--                                    placing item has an unlocked recipe) or has built
--   mining_prod                      force mining-drill productivity bonus
--   mining_with_fluid                whether fluid-requiring resources are minable
--   hand_speed                       character crafting speed multiplier
--   researched, total                technology counts for the summary line
--   version                          bumps on every rebuild (GUI redraw key)

local calculator = require("scripts.calculator")

local M = {}

local function store()
    storage.tech = storage.tech or {}
    return storage.tech
end

local function next_version()
    storage.tech_seq = (storage.tech_seq or 0) + 1
    return storage.tech_seq
end

local function build_snapshot(force)
    local enabled, recipe_prod = {}, {}
    for name, r in pairs(force.recipes) do
        if r.enabled then enabled[name] = true end
        local pb = r.productivity_bonus
        if pb and pb ~= 0 then recipe_prod[name] = pb end
    end

    local machines = {}
    local function consider(proto)
        if force.get_entity_count(proto.name) > 0 then
            machines[proto.name] = true
            return
        end
        for _, it in pairs(proto.items_to_place_this or {}) do
            for _, r in ipairs(calculator.producers_of(it.name)) do
                -- Recycling a higher-tier building can yield a lower one; that is
                -- not a real way to obtain it, so it doesn't count as unlocked.
                if enabled[r.name] and not calculator.is_recycling(r) then
                    machines[proto.name] = true
                    return
                end
            end
        end
    end
    local crafters, miners = calculator.all_machines()
    for _, p in ipairs(crafters) do consider(p) end
    for _, p in ipairs(miners) do consider(p) end

    local researched, total = 0, 0
    for _, t in pairs(force.technologies) do
        if not t.prototype.hidden then
            total = total + 1
            if t.researched then researched = researched + 1 end
        end
    end

    return {
        version = next_version(),
        dirty = false,
        enabled = enabled,
        recipe_prod = recipe_prod,
        machines = machines,
        mining_prod = force.mining_drill_productivity_bonus,
        mining_with_fluid = force.mining_with_fluid,
        hand_speed = 1 + force.manual_crafting_speed_modifier,
        researched = researched,
        total = total,
    }
end

function M.get(force)
    local s = store()
    local snap = s[force.index]
    if not snap or snap.dirty then
        snap = build_snapshot(force)
        s[force.index] = snap
    end
    return snap
end

function M.mark_dirty(force)
    if not (force and force.valid) then return end
    local snap = store()[force.index]
    if snap then snap.dirty = true end
end

function M.mark_all_dirty()
    for _, snap in pairs(store()) do snap.dirty = true end
end

function M.forget(force_index)
    store()[force_index] = nil
end

function M.reset()
    storage.tech = {}
end

-- ───── "what do I research to unlock this?" ─────
-- Static recipe -> technology maps come from prototypes, so they are safe as
-- module-local caches.

local recipe_unlockers = nil        -- recipe name -> { tech name, ... }
local fluid_mining_unlockers = nil  -- { tech name, ... }

local function build_unlock_maps()
    recipe_unlockers, fluid_mining_unlockers = {}, {}
    for tname, t in pairs(prototypes.technology) do
        for _, eff in pairs(t.effects) do
            if eff.type == "unlock-recipe" then
                local list = recipe_unlockers[eff.recipe]
                if not list then
                    list = {}
                    recipe_unlockers[eff.recipe] = list
                end
                list[#list + 1] = tname
            elseif eff.type == "mining-with-fluid" then
                fluid_mining_unlockers[#fluid_mining_unlockers + 1] = tname
            end
        end
    end
end

function M.rebuild_static()
    build_unlock_maps()
end

local function ensure_static()
    if not recipe_unlockers then build_unlock_maps() end
end

-- Unresearched technologies that must be finished before `tech_name`.
local function missing_prerequisites(techs, tech_name)
    local count, seen, stack = 0, {}, { tech_name }
    while #stack > 0 do
        local t = techs[table.remove(stack)]
        if t then
            for pname, pt in pairs(t.prerequisites) do
                if not seen[pname] then
                    seen[pname] = true
                    if not pt.researched then
                        count = count + 1
                        stack[#stack + 1] = pname
                    end
                end
            end
        end
    end
    return count
end

-- Picks the cheapest still-unresearched technology among `names`.
-- Returns { name, missing, researching, progress, enabled } or nil.
local function best_technology(force, names)
    if not names or #names == 0 then return nil end
    local techs = force.technologies
    local best, best_rank, best_missing = nil, math.huge, 0
    local seen = {}
    for _, n in ipairs(names) do
        if not seen[n] then
            seen[n] = true
            local t = techs[n]
            if t and not t.researched then
                local missing = missing_prerequisites(techs, n)
                local rank = missing + ((t.enabled or t.visible_when_disabled) and 0 or 10000)
                if rank < best_rank then
                    best, best_rank, best_missing = t, rank, missing
                end
            end
        end
    end
    if not best then return nil end

    local cur = force.current_research
    local researching = cur ~= nil and cur.name == best.name
    local progress = researching and force.research_progress or (best.saved_progress or 0)
    return {
        name = best.name,
        missing = best_missing,
        researching = researching,
        progress = progress,
        enabled = best.enabled,
    }
end

function M.unlock_for_recipe(force, recipe_name)
    ensure_static()
    if not recipe_name then return nil end
    return best_technology(force, recipe_unlockers[recipe_name])
end

function M.unlock_for_entity(force, entity_name)
    ensure_static()
    local proto = entity_name and prototypes.entity[entity_name]
    if not proto then return nil end
    local names = {}
    for _, it in pairs(proto.items_to_place_this or {}) do
        for _, r in ipairs(calculator.producers_of(it.name)) do
            if not calculator.is_recycling(r) then
                for _, tn in ipairs(recipe_unlockers[r.name] or {}) do
                    names[#names + 1] = tn
                end
            end
        end
    end
    return best_technology(force, names)
end

function M.unlock_for_fluid_mining(force)
    ensure_static()
    return best_technology(force, fluid_mining_unlockers)
end

return M
