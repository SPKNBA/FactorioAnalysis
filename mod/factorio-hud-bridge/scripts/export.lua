-- Writing product-structure exports (JSON) for the Python side.
--
--   write(name, rate, player, extra) -> path?, message
--     extra.root   root overrides for a linked machine:
--                  { recipe = <recipe name>, machine = <entity name>, speed, productivity, yield }
--     extra.live   also write factorio-hud/live.json (picked up by `python -m factorio_hud.liveview`)
--     extra.source free-form label shown on the web page ("hud button", "hotkey", "command")
--
-- Uses the player's "Use my research" setting (research on when there's no player).

local bom = require("scripts.bom")
local context = require("scripts.context")
local tech = require("scripts.tech")

local M = {}

M.USAGE = "Usage: /fhud-bom <item-or-fluid-name> [rate per second]   e.g. /fhud-bom electronic-circuit 15"
M.LIVE_FILE = "factorio-hud/live.json"

function M.write(name, rate, player, extra)
    extra = extra or {}
    rate = rate or 1
    if type(name) ~= "string" or not (prototypes.item[name] or prototypes.fluid[name])
        or type(rate) ~= "number" or rate <= 0 then
        return nil, M.USAGE
    end
    local st = player and storage.players and storage.players[player.index]
    local use_tech = not (st and st.use_tech == false)
    local force = player and player.force or game.forces.player

    -- expand_locked: show the whole structure even where research is missing.
    local surface = player and player.surface or game.surfaces["nauvis"]
    local resources, planet = context.planet_resources(surface)
    local opts = { tech = use_tech and tech.get(force) or nil, expand_locked = true,
                   resources = resources, planet = planet }
    local root = extra.root
    if root then
        opts.root_recipe = root.recipe and prototypes.recipe[root.recipe] or nil
        opts.root_machine_name = root.machine
        opts.root_machine_speed = root.speed
        opts.root_productivity = root.productivity
        opts.root_yield = root.yield
    end

    local s = bom.build(name, opts)
    local t = bom.serialize(s, rate)
    t.sent = {
        tick = game.tick,
        source = extra.source or "command",
        machine = root and root.machine or nil,
        recipe = root and root.recipe or nil,
        player = player and player.name or nil,
    }
    local json = helpers.table_to_json(t)
    local path = "factorio-hud/bom-" .. name .. ".json"
    local for_player = player and player.index or nil
    helpers.write_file(path, json, false, for_player)
    if extra.live then helpers.write_file(M.LIVE_FILE, json, false, for_player) end

    return path, string.format("[Factorio HUD] %s @ %g/s on %s: %d parts, %d levels, %d loop(s), %s research -> %s",
        name, rate, planet, #s.order, s.depth + 1, s.cycles, use_tech and "using your" or "ignoring",
        extra.live and "live web view" or ("script-output/" .. path))
end

return M
