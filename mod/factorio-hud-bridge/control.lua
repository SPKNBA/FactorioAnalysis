-- Factorio HUD: in-game production-chain panel.
--
-- UI lives in the game: a toggle button in the mod-gui button flow (top-left,
-- next to other mod buttons) opens a draggable panel. The panel follows the
-- crafter/drill under your cursor and shows the full chain + machines needed
-- to feed it at the entity's actual throughput, limited to what your force has
-- researched (toggleable).
--
-- The old external-HUD broadcast (state.json) is still emitted so the Python
-- HUD keeps working too; set BROADCAST_ENABLED to false to stop that writer.

local bom = require("scripts.bom")
local calculator = require("scripts.calculator")
local context = require("scripts.context")
local gui = require("scripts.gui")
local tech = require("scripts.tech")

local BROADCAST_ENABLED = true
local BROADCAST_FILE = "factorio-hud/state.json"
local REFRESH_INTERVAL = 15       -- 4 Hz; the GUI only redraws when its inputs change
local TECH_RECHECK_INTERVAL = 3600 -- re-read research once a minute (script-driven unlocks)

-- ───── broadcast (legacy external HUD) ─────

local function safe_number(x) if type(x) == "number" then return x end return 0 end

local function module_list(entity)
    local list = {}
    local inv = entity.get_module_inventory()
    if not inv then return list end
    for i = 1, #inv do
        local stack = inv[i]
        if stack and stack.valid_for_read then
            list[#list + 1] = { name = stack.name, count = stack.count }
        end
    end
    return list
end

local function entity_payload(entity, opened)
    if not (entity and entity.valid) then return nil end
    local t = entity.type
    if not (context.CRAFT_TYPES[t] or context.MINE_TYPES[t]) then return nil end
    local p = {
        name = entity.name, type = t,
        unit_number = entity.unit_number,
        surface = entity.surface.name,
        speed_bonus = safe_number(entity.speed_bonus),
        productivity_bonus = safe_number(entity.productivity_bonus),
        consumption_bonus = safe_number(entity.consumption_bonus),
        modules = module_list(entity),
        opened = opened or false,
    }
    if context.CRAFT_TYPES[t] then
        local rp = context.recipe_of(entity)
        p.recipe = rp and rp.name or nil
        p.crafting_speed = safe_number(entity.crafting_speed)
    else
        p.mining_speed = safe_number(context.drill_speed(entity))
        local target = context.drill_target(entity)
        if target then p.mining_target = target.name end
    end
    return p
end

local last_broadcast_json = nil

local function broadcast()
    if not BROADCAST_ENABLED then return end
    local state = { version = 1, tick = game.tick, context = "none" }
    local player = game.players[1]
    if player and player.connected then
        local sel, opened = nil, false
        if player.opened_gui_type == defines.gui_type.entity and player.opened and player.opened.valid then
            sel, opened = player.opened, true
        elseif player.selected then
            sel = player.selected
        end
        if sel then
            local payload = entity_payload(sel, opened)
            if payload then
                state.context = "entity"
                state.entity = payload
            end
        end
    end
    local jok, json = pcall(function() return helpers.table_to_json(state) end)
    if not jok then return end
    if json == last_broadcast_json then return end
    last_broadcast_json = json
    helpers.write_file(BROADCAST_FILE, json, false)
end

-- ───── init ─────

script.on_init(function()
    storage.players = {}
    tech.reset()
    calculator.rebuild_caches()
    tech.rebuild_static()
    for _, player in pairs(game.players) do gui.ensure_setup(player) end
end)

script.on_configuration_changed(function()
    storage.players = storage.players or {}
    -- Prototypes (recipes, machines, technologies) may have changed: start over.
    tech.reset()
    calculator.rebuild_caches()
    tech.rebuild_static()
    for _, player in pairs(game.players) do gui.rebuild(player) end
end)

script.on_event(defines.events.on_player_created, function(event)
    local player = game.get_player(event.player_index)
    if player then gui.ensure_setup(player) end
end)

script.on_event(defines.events.on_player_joined_game, function(event)
    local player = game.get_player(event.player_index)
    if player then gui.ensure_setup(player) end
end)

script.on_event(defines.events.on_player_removed, function(event)
    if storage.players then storage.players[event.player_index] = nil end
end)

script.on_event(defines.events.on_player_changed_force, function(event)
    local player = game.get_player(event.player_index)
    if player then gui.refresh(player, true) end
end)

-- ───── research tracking ─────

script.on_event({ defines.events.on_research_finished, defines.events.on_research_reversed }, function(event)
    tech.mark_dirty(event.research.force)
end)

script.on_event({ defines.events.on_technology_effects_reset, defines.events.on_force_reset }, function(event)
    tech.mark_dirty(event.force)
end)

script.on_event(defines.events.on_forces_merged, function(event)
    tech.forget(event.source_index)
    tech.mark_dirty(event.destination)
end)

script.on_nth_tick(TECH_RECHECK_INTERVAL, function()
    tech.mark_all_dirty()
end)

-- ───── GUI events ─────

script.on_event(defines.events.on_gui_click, function(event)
    gui.on_click(event)
end)

script.on_event(defines.events.on_gui_checked_state_changed, function(event)
    gui.on_checked(event)
end)

script.on_event(defines.events.on_gui_switch_state_changed, function(event)
    gui.on_switch(event)
end)

script.on_event(defines.events.on_gui_elem_changed, function(event)
    gui.on_elem_changed(event)
end)

script.on_event(defines.events.on_gui_text_changed, function(event)
    gui.on_text_changed(event)
end)

script.on_event(defines.events.on_gui_selection_state_changed, function(event)
    gui.on_dropdown(event)
end)

script.on_event(defines.events.on_gui_location_changed, function(event)
    gui.on_location_changed(event)
end)

-- Respond immediately to hovering / opening a machine instead of waiting for the tick.
script.on_event({
    defines.events.on_selected_entity_changed,
    defines.events.on_gui_opened,
    defines.events.on_gui_closed,
}, function(event)
    local player = game.get_player(event.player_index)
    if player then gui.refresh(player) end
end)

-- ───── BOM export (feeds offline analysis / a future flow engine) ─────

local BOM_USAGE = "Usage: /fhud-bom <item-or-fluid-name> [rate per second]   e.g. /fhud-bom electronic-circuit 15"

-- Builds and writes the export. Returns (path, message) or (nil, message).
-- Uses the player's "Use my research" setting (research on when there's no player).
local function export_bom(name, rate, player)
    rate = rate or 1
    if type(name) ~= "string" or not (prototypes.item[name] or prototypes.fluid[name])
        or type(rate) ~= "number" or rate <= 0 then
        return nil, BOM_USAGE
    end
    local st = player and storage.players and storage.players[player.index]
    local use_tech = not (st and st.use_tech == false)
    local force = player and player.force or game.forces.player
    local s = bom.build(name, { tech = use_tech and tech.get(force) or nil })
    local path = "factorio-hud/bom-" .. name .. ".json"
    helpers.write_file(path, helpers.table_to_json(bom.serialize(s, rate)), false, player and player.index or nil)
    return path, string.format("[Factorio HUD] %s: %d parts, %d levels, %d loop(s), %s research -> script-output/%s",
        name, #s.order, s.depth + 1, s.cycles, use_tech and "using your" or "ignoring", path)
end

commands.add_command("fhud-bom",
    "<item-or-fluid> [rate per second]  Export the bill of materials (part structure, ratios, "
        .. "where-used, requirements) to script-output/factorio-hud/bom-<name>.json",
    function(cmd)
        local player = cmd.player_index and game.get_player(cmd.player_index) or nil
        local args = {}
        for w in string.gmatch(cmd.parameter or "", "%S+") do args[#args + 1] = w end
        local _, msg = export_bom(args[1], tonumber(args[2] or "1"), player)
        if player then player.print(msg) else game.print(msg) end
    end)

-- For other mods, the console and a future flow engine:
--   remote.call("factorio_hud", "export_bom", name, rate?, player_index?) -> path?, message
remote.add_interface("factorio_hud", {
    export_bom = function(name, rate, player_index)
        local player = player_index and game.get_player(player_index) or nil
        return export_bom(name, rate, player)
    end,
})

-- ───── periodic refresh ─────
-- Catches recipe / module / beacon changes on the hovered machine. Cheap: the
-- panel only redraws when the computed key changes.

script.on_nth_tick(REFRESH_INTERVAL, function()
    for _, player in pairs(game.connected_players) do
        gui.refresh(player)
    end
    broadcast()
end)
