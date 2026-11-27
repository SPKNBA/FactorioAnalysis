-- Factorio HUD — in-game production-chain panel.
--
-- UI lives in the game: a toggle button in the mod-gui button flow (top-left,
-- next to other mod buttons) opens a draggable panel. The panel follows the
-- crafter/drill under your cursor and shows the full chain + machines needed
-- to feed it at the entity's actual throughput.
--
-- The old external-HUD broadcast (state.json) is still emitted so the Python
-- HUD keeps working too; set BROADCAST_ENABLED to false to stop that writer.

local calculator = require("scripts.calculator")
local gui = require("scripts.gui")

local BROADCAST_ENABLED = true
local BROADCAST_FILE = "factorio-hud/state.json"
local REFRESH_INTERVAL = 15    -- 4 Hz. Cheap; just reads selected/opened.

-- ───── broadcast (legacy external HUD) ─────

local CRAFTING_TYPES = { ["assembling-machine"] = true, ["furnace"] = true, ["rocket-silo"] = true }
local MINING_TYPES = { ["mining-drill"] = true }

local function safe_number(x) if type(x) == "number" then return x end return 0 end

local function module_list(entity)
    local list = {}
    local inv = entity.get_module_inventory and entity.get_module_inventory()
    if not inv then return list end
    for i = 1, #inv do
        local stack = inv[i]
        if stack and stack.valid_for_read then
            list[#list + 1] = { name = stack.name, count = stack.count }
        end
    end
    return list
end

local function recipe_name_of(entity)
    -- 2.1 get_recipe returns (prototype, quality); the first return is the recipe.
    local ok, r = pcall(function() return entity.get_recipe() end)
    if ok and r then return r.name end
    local ok2, prev = pcall(function() return entity.previous_recipe end)
    if ok2 and prev then return prev.name end
    return nil
end

local function entity_payload(entity, opened)
    if not (entity and entity.valid) then return nil end
    local t = entity.type
    if not (CRAFTING_TYPES[t] or MINING_TYPES[t]) then return nil end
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
    if CRAFTING_TYPES[t] then
        p.recipe = recipe_name_of(entity)
        p.crafting_speed = safe_number(entity.crafting_speed)
    elseif MINING_TYPES[t] then
        p.mining_speed = safe_number(entity.mining_speed)
        if entity.mining_target then p.mining_target = entity.mining_target.name end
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

local function setup_all_players()
    for _, player in pairs(game.players) do
        gui.ensure_setup(player)
    end
end

script.on_init(function()
    storage.players = {}
    calculator.rebuild_caches()
    setup_all_players()
end)

script.on_configuration_changed(function()
    storage.players = storage.players or {}
    calculator.rebuild_caches()
    setup_all_players()
end)

script.on_load(function()
    -- No access to game/prototypes here. Caches rebuild lazily on first solve.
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

-- ───── GUI events ─────

script.on_event(defines.events.on_gui_click, function(event)
    gui.on_click(event)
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

-- Refresh when the player opens or closes an entity GUI (immediate response).
script.on_event(defines.events.on_gui_opened, function(event)
    local player = game.get_player(event.player_index)
    if player then gui.refresh(player) end
end)

script.on_event(defines.events.on_gui_closed, function(event)
    local player = game.get_player(event.player_index)
    if player then gui.refresh(player) end
end)

-- Also recompute when a player changes the recipe in a crafter.
script.on_event(defines.events.on_player_selected_area, function(event)
    local player = game.get_player(event.player_index)
    if player then gui.refresh(player) end
end)

-- ───── periodic refresh ─────

script.on_nth_tick(REFRESH_INTERVAL, function()
    for _, player in pairs(game.connected_players) do
        gui.refresh(player)
    end
    broadcast()
end)
