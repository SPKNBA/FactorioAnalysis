-- In-engine tests for factorio-hud-bridge (run headless via scripts/test_mod.sh).
--
-- Requires the real mod's modules directly, builds a small test world on
-- Nauvis, and checks the solver / research snapshot / entity reading against
-- numbers measured from the engine. Results go to script-output/fhud-test.txt;
-- any line starting with FAIL or ERROR fails the run.

local calc = require("__factorio-hud-bridge__.scripts.calculator")
local tech = require("__factorio-hud-bridge__.scripts.tech")
local context = require("__factorio-hud-bridge__.scripts.context")
local bom = require("__factorio-hud-bridge__.scripts.bom")

local out = {}
local function line(s) out[#out + 1] = s end
local function flush() helpers.write_file("fhud-test.txt", table.concat(out, "\n") .. "\n", false) end
local function ser(x) return serpent.line(x, { comment = false, nocode = true }) end

local function check(cond, label, detail)
    line((cond and "PASS " or "FAIL ") .. label .. ((not cond and detail) and ("  -- " .. detail) or ""))
end
local function near(a, b, rel)
    if a == nil or b == nil then return false end
    return math.abs(a - b) <= (rel or 1e-6) * math.max(1, math.abs(b))
end
local function guarded(label, fn)
    local ok, err = pcall(fn)
    if not ok then line("ERROR " .. label .. ": " .. tostring(err)) end
end

local force, surface
local ent = {}

local function snap_now()
    tech.mark_dirty(force)
    return tech.get(force)
end

-- Solve every item / fluid in both modes; any Lua error is a failure.
local function sweep(label, snap)
    local n, locked_items, errors = 0, 0, 0
    local function one(name)
        if not calc.has_recipe_or_resource(name) then return end
        n = n + 1
        local ok1, sol = pcall(calc.solve, name, 1, { tech = snap })
        local ok2, err2 = pcall(calc.solve, name, 1, {})
        if not ok1 then errors = errors + 1; line("ERROR sweep[" .. label .. "] tech " .. name .. ": " .. tostring(sol)) end
        if not ok2 then errors = errors + 1; line("ERROR sweep[" .. label .. "] ideal " .. name .. ": " .. tostring(err2)) end
        if ok1 and next(sol.locked) then
            locked_items = locked_items + 1
            if label == "all" then line("INFO   still locked in " .. name .. ": " .. ser(sol.locked)) end
            for _, l in pairs(sol.locked) do
                local okU, errU = pcall(function()
                    if l.reason == "recipe" then tech.unlock_for_recipe(force, l.recipe)
                    elseif l.reason == "machine" then tech.unlock_for_entity(force, l.machine)
                    else tech.unlock_for_fluid_mining(force) end
                end)
                if not okU then errors = errors + 1; line("ERROR unlock lookup for " .. name .. ": " .. tostring(errU)) end
            end
        end
    end
    for name in pairs(prototypes.item) do one(name) end
    for name in pairs(prototypes.fluid) do one(name) end
    line(string.format("INFO sweep[%s]: %d products solved, %d with locked inputs, %d errors", label, n, locked_items, errors))
    check(errors == 0, "sweep[" .. label .. "] solves every product without errors")
    return locked_items
end

-- ───── bill of materials helpers ─────

local function same_map(a, b, tol)
    tol = tol or 1e-9
    for k, v in pairs(a) do
        if math.abs(v - (b[k] or 0)) > tol * math.max(1, math.abs(v)) then return false, k end
    end
    for k, v in pairs(b) do
        if math.abs(v - (a[k] or 0)) > tol * math.max(1, math.abs(v)) then return false, k end
    end
    return true
end

local function locked_rates(l)
    local m = {}
    for k, v in pairs(l) do m[k] = v.rate end
    return m
end

-- Structural invariants every product structure must satisfy.
local function bom_invariants(s)
    local pos = {}
    for i, n in ipairs(s.topo) do pos[n] = i end
    if #s.topo ~= #s.order then return "topo has " .. #s.topo .. " of " .. #s.order .. " parts" end
    if s.parts[s.top].llc ~= 0 then return "top llc ~= 0" end
    for _, n in ipairs(s.order) do
        local p = s.parts[n]
        for _, e in ipairs(p.children) do
            if not (e.qty_per > 0 and e.qty_per < math.huge) then return "bad qty_per on " .. n .. "->" .. e.child end
            if not e.cycle then
                if s.parts[e.child].llc <= p.llc then return "llc not increasing on " .. n .. "->" .. e.child end
                if pos[e.child] <= pos[n] then return "topo order broken on " .. n .. "->" .. e.child end
            end
        end
    end
    return nil
end

-- Every product, both modes: the BOM explosion must reproduce calculator.solve
-- exactly wherever the structure has no loops, satisfy its invariants, and
-- serialize cleanly.
local function bom_sweep(label, snap, resources)
    local compared, mismatches, cyclic, cyclic_same, errors = 0, 0, 0, 0, 0
    local function one(name, t, mode)
        local ok, err = pcall(function()
            local s = bom.build(name, { tech = t, expand_locked = (mode == "expanded"), resources = resources })
            local bad = bom_invariants(s)
            if bad then
                errors = errors + 1
                line("FAIL bom invariants [" .. label .. "/" .. mode .. "] " .. name .. ": " .. bad)
            end
            local x = bom.explode(s, 1)
            if mode == "expanded" then         -- no solver equivalent; invariants + export only
                local json = helpers.table_to_json(bom.serialize(s, 1))
                if #json < 10 then error("empty JSON export") end
                return
            end
            local sol = calc.solve(name, 1, { tech = t, resources = resources })
            local same = same_map(x.machines, sol.machines) and same_map(x.raws, sol.raws)
                and same_map(x.byproducts, sol.byproducts) and same_map(locked_rates(x.locked), locked_rates(sol.locked))
            if s.cycles == 0 then
                compared = compared + 1
                if not same then
                    mismatches = mismatches + 1
                    if mismatches <= 5 then
                        line("FAIL bom vs solver [" .. label .. "/" .. mode .. "] " .. name .. ": bom=" .. ser({ x.machines, x.raws })
                            .. " solver=" .. ser({ sol.machines, sol.raws }))
                    end
                end
            else
                cyclic = cyclic + 1
                if same then cyclic_same = cyclic_same + 1 end
            end
            bom.indented(s, 300)
            bom.where_used(s, name)
            bom.perfect_ratio(s)
            bom.output_from_inputs(s, { ["iron-ore"] = 15 })
            -- Factorio refuses calls whose result is discarded, so check the JSON is non-empty.
            local json = helpers.table_to_json(bom.serialize(s, 1))
            if #json < 10 then error("empty JSON export") end
        end)
        if not ok then
            errors = errors + 1
            line("ERROR bom [" .. label .. "/" .. mode .. "] " .. name .. ": " .. tostring(err))
        end
    end
    for _, kind in ipairs({ "item", "fluid" }) do
        for name in pairs(prototypes[kind]) do
            if calc.has_recipe_or_resource(name) then
                one(name, snap, "research")
                one(name, nil, "ideal")
                one(name, snap, "expanded")
            end
        end
    end
    line(string.format("INFO bom sweep[%s]: %d acyclic structures compared, %d mismatches; %d with loops (%d still match); %d errors",
        label, compared, mismatches, cyclic, cyclic_same, errors))
    check(mismatches == 0 and errors == 0, "bom sweep[" .. label .. "]: explosion == solver, invariants hold, no errors")
end

local function export_bom(label, name, opts, demand, extra)
    local s = bom.build(name, opts)
    local t = bom.serialize(s, demand)
    t.label = label
    for k, v in pairs(extra or {}) do t[k] = v end
    helpers.write_file("fhud-test-bom/" .. label .. "__" .. name .. ".json", helpers.table_to_json(t), false)
    return s
end

local function phase_bom_mid()
    local snap = snap_now()

    -- Shared sub-assembly: iron plates go into the inserter directly, via gears and via circuits.
    local s = bom.build("inserter", {})
    local parents = {}
    for _, u in ipairs(bom.where_used(s, "iron-plate")) do parents[u.parent] = true end
    check(parents["inserter"] and parents["iron-gear-wheel"] and parents["electronic-circuit"],
        "where-used: iron plate feeds the inserter, gears and circuits", ser(bom.where_used(s, "iron-plate")))
    local copies = 0
    for _, n in ipairs(s.order) do if n == "iron-plate" then copies = copies + 1 end end
    check(copies == 1, "a shared part is one node (DAG), not copies (tree)")
    check(s.parts["inserter"].llc == 0 and s.parts["iron-plate"].llc == 2 and s.parts["iron-ore"].llc == 3
        and s.parts["copper-ore"].llc == 4, "low-level codes: inserter 0, iron plate 2, iron ore 3, copper ore 4",
        ser({ s.parts["iron-plate"].llc, s.parts["iron-ore"].llc, s.parts["copper-ore"].llc }))
    local rows = bom.indented(s)
    local repeated = false
    for _, r in ipairs(rows) do if r.name == "iron-plate" and r["repeat"] and r.shared then repeated = true end end
    check(rows[1].name == "inserter" and rows[1].depth == 0 and repeated,
        "indented BOM: top first, shared iron plate expanded once then marked repeat")
    export_bom("ideal", "inserter", {}, 2)

    -- Perfect ratio at automation-2: circuits/cables in AM2, plates in stone furnaces.
    local ec = bom.build("electronic-circuit", { tech = snap })
    local pr = bom.perfect_ratio(ec)
    check(pr and pr.demand == 15 and pr.machines["electronic-circuit"] == 10 and pr.machines["copper-cable"] == 15
        and pr.machines["iron-plate"] == 48 and pr.machines["copper-plate"] == 72,
        "perfect ratio: 15 circuits/s = 10 circuit : 15 cable AM2, 48 + 72 stone furnaces", ser(pr))
    local cable_only = bom.build("electronic-circuit", { tech = snap })
    local x1 = bom.explode(cable_only, 1)
    check(near(x1.part_machines["copper-cable"] / x1.part_machines["electronic-circuit"], 1.5),
        "classic 3:2 cable:circuit assembler ratio")
    local out = bom.output_from_inputs(ec, { ["iron-ore"] = 15, ["copper-ore"] = 15 })
    check(near(out.rate, 10) and out.bottleneck == "copper-ore" and near(out.per_input["iron-ore"], 15),
        "bill of inputs: a belt each of iron + copper ore makes 10 circuits/s, copper ore is the bottleneck", ser(out))
    local sample = { supplies = { ["iron-ore"] = 15, ["copper-ore"] = 15 } }
    sample.result = out
    export_bom("mid", "electronic-circuit", { tech = snap }, 15, { sample_inputs = sample })

    -- Red science mBOM (what the HUD's Structure view shows), and collapsing a node.
    local rs = bom.build("automation-science-pack", {})
    local names = {}
    for _, r in ipairs(bom.indented(rs)) do names[#names + 1] = string.rep(" ", r.depth) .. r.name end
    local expect = { "automation-science-pack", " copper-plate", "  copper-ore", " iron-gear-wheel", "  iron-plate", "   iron-ore" }
    check(table.concat(names, "|") == table.concat(expect, "|"), "red science BOM: pack <- copper plate <- ore; pack <- gear <- iron plate <- ore", ser(names))
    local folded = bom.indented(rs, nil, { ["iron-gear-wheel"] = true })
    check(#folded == 4 and folded[4].name == "iron-gear-wheel" and folded[4].collapsed, "collapsing the gear hides its subtree", ser(#folded))

    local n, d = bom.to_fraction(math.pi, 1000)
    check(n == 355 and d == 113, "to_fraction(pi, 1000) = 355/113", ser({ n, d }))
    n, d = bom.to_fraction(2 / 3, 1000)
    check(n == 2 and d == 3, "to_fraction(2/3) = 2/3")

    -- A real loop: a centrifuge running kovarex consumes the U-235 it makes.
    local kv = prototypes.recipe["kovarex-enrichment-process"]
    local ks = bom.build("uranium-235", { root_recipe = kv, root_machine_name = "centrifuge",
                                          root_machine_speed = 1, root_productivity = 0 })
    local kx = bom.explode(ks, 1)
    check(ks.cycles == 1 and near(kx.external["uranium-235"], 40 / 41) and bom_invariants(ks) == nil,
        "kovarex loop detected: 40/41 U-235 per unit is external (loop) supply", ser({ ks.cycles, kx.external }))
    export_bom("ideal", "uranium-235", { root_recipe = kv, root_machine_name = "centrifuge",
                                         root_machine_speed = 1, root_productivity = 0 }, 1)
    export_bom("ideal", "lubricant", {}, 10)
    export_bom("mid", "automation-science-pack", { tech = snap }, 1)
    export_bom("mid", "inserter", { tech = snap }, 1)

    -- The real /fhud-bom code path, through the mod's remote interface.
    local path, msg = remote.call("factorio_hud", "export_bom", "electronic-circuit", 15)
    check(path == "factorio-hud/bom-electronic-circuit.json", "export_bom via remote interface writes the file", msg)
    local bad_path, bad_msg = remote.call("factorio_hud", "export_bom", "not-a-real-item", 1)
    check(bad_path == nil and type(bad_msg) == "string" and bad_msg:find("Usage", 1, true) ~= nil,
        "export_bom rejects unknown items with the usage text", bad_msg)
    local neg_path = remote.call("factorio_hud", "export_bom", "iron-plate", -5)
    check(neg_path == nil, "export_bom rejects a non-positive rate")
    local live_path, live_msg = remote.call("factorio_hud", "send_live", "automation-science-pack", 2)
    check(live_path ~= nil and live_msg:find("live web view", 1, true) ~= nil,
        "send_live writes the export and factorio-hud/live.json", live_msg)

    bom_sweep("mid", snap)
end

local function setup_world()
    force = game.forces.player
    surface = game.surfaces.nauvis
    surface.request_to_generate_chunks({ 0, 0 }, 3)
    surface.force_generate_chunk_requests()
    local tiles = {}
    for x = -60, 60 do for y = -60, 60 do tiles[#tiles + 1] = { name = "refined-concrete", position = { x, y } } end end
    surface.set_tiles(tiles)
    for _, e in pairs(surface.find_entities_filtered{ area = { { -60, -60 }, { 60, 60 } } }) do
        if e.type ~= "character" then e.destroy() end
    end
end

-- ───── phase 1: fresh force, nothing researched ─────
local function phase_fresh()
    local snap = snap_now()
    line("INFO fresh: researched " .. snap.researched .. "/" .. snap.total)
    check(snap.researched == 0, "fresh force has nothing researched")
    check(snap.machines["stone-furnace"] == true, "stone furnace is available from the start")
    check(not snap.machines["assembling-machine-1"], "assembling machine 1 is locked at start")
    check(not snap.machines["electromagnetic-plant"], "EM plant is locked at start")

    -- Gears at start: no assembler yet -> hand-crafting; plates from stone furnaces.
    local sol = calc.solve("iron-gear-wheel", 1, { tech = snap })
    line("INFO fresh gears: " .. ser(sol.machines) .. " locked=" .. ser(sol.locked))
    if snap.enabled["iron-gear-wheel"] then
        check(near(sol.machines["character"], 0.5), "gears at start are hand-crafted (0.5 of your time)", ser(sol.machines))
        check(near(sol.machines["stone-furnace"], 6.4), "2 plates/s needs 6.4 stone furnaces", ser(sol.machines))
        check(near(sol.raws["iron-ore"], 2), "2 iron ore/s raw", ser(sol.raws))
    else
        check(sol.locked["iron-gear-wheel"] ~= nil, "gears locked at start")
    end

    -- Electronic circuits are behind research at the start of 2.x.
    sol = calc.solve("electronic-circuit", 1, { tech = snap })
    if not snap.enabled["electronic-circuit"] then
        local l = sol.locked["electronic-circuit"]
        check(l ~= nil and l.reason == "recipe", "EC is locked by recipe at start", ser(sol.locked))
        local u = l and tech.unlock_for_recipe(force, l.recipe)
        check(u ~= nil, "EC unlock technology found", ser(u))
        line("INFO EC unlocked by: " .. ser(u))
    end

    -- Oil: pumpjack/refinery are behind research.
    sol = calc.solve("petroleum-gas", 10, { tech = snap })
    local pg = sol.locked["petroleum-gas"]
    check(pg ~= nil, "petroleum gas locked at start", ser(sol.locked))
    local u = pg and (pg.reason == "recipe" and tech.unlock_for_recipe(force, pg.recipe) or tech.unlock_for_entity(force, pg.machine))
    check(u ~= nil, "petroleum gas unlock technology found", ser(pg))
    line("INFO petroleum gas: " .. ser(pg) .. " -> " .. ser(u))

    -- Uranium ore needs mining-with-fluid research.
    sol = calc.solve("uranium-ore", 1, { tech = snap })
    local uo = sol.locked["uranium-ore"]
    check(uo ~= nil and uo.reason == "fluid-mining", "uranium ore locked behind fluid mining", ser(sol.locked))
    local uf = tech.unlock_for_fluid_mining(force)
    check(uf ~= nil and uf.missing > 0, "fluid-mining unlock found with prerequisites", ser(uf))

    -- Ideal mode ignores research entirely.
    sol = calc.solve("electronic-circuit", 1, {})
    check(next(sol.locked) == nil, "ideal mode never reports locked inputs", ser(sol.locked))
    check((sol.machines["electromagnetic-plant"] or 0) > 0, "ideal mode picks the EM plant for circuits", ser(sol.machines))

    -- Belt presets in the GUI use belt_speed * 480 items/s.
    local rates = {}
    for _, n in ipairs({ "transport-belt", "fast-transport-belt", "express-transport-belt", "turbo-transport-belt" }) do
        rates[#rates + 1] = prototypes.entity[n].belt_speed * 480
    end
    check(near(rates[1], 15) and near(rates[2], 30) and near(rates[3], 45) and near(rates[4], 60),
        "belt presets: 15 / 30 / 45 / 60 items/s", ser(rates))

    sweep("fresh", snap)
    export_bom("fresh", "electronic-circuit", { tech = snap }, 1)

    -- Nothing researched: red science is locked, but the structure still shows (expand_locked).
    local plain = bom.build("automation-science-pack", { tech = snap })
    local full = export_bom("fresh-expanded", "automation-science-pack", { tech = snap, expand_locked = true }, 1)
    local fx = bom.explode(full, 1)
    check(#plain.order == 1 and #full.order >= 5 and full.parts["automation-science-pack"].kind == "locked"
        and #full.parts["automation-science-pack"].children == 2,
        "locked red science expands to its full structure (copper plate + gear ...)", ser({ #plain.order, #full.order }))
    check(fx.locked["automation-science-pack"] ~= nil and fx.inputs["automation-science-pack"] == nil
        and (fx.raws["iron-ore"] or 0) > 0 and bom_invariants(full) == nil,
        "expanded: still listed as locked, not an outside input; ore demand flows through", ser({ fx.inputs, fx.locked }))
    bom_sweep("fresh", snap)
    export_bom("fresh", "iron-gear-wheel", { tech = snap }, 1)
end

-- ───── phase 2: automation-2 researched ─────
local function phase_mid()
    force.technologies["automation-2"].research_recursive()
    local snap = snap_now()
    line("INFO mid: researched " .. snap.researched .. "/" .. snap.total)
    check(snap.machines["assembling-machine-2"] == true, "assembling machine 2 unlocked")
    check(not snap.machines["assembling-machine-3"], "assembling machine 3 still locked")

    local sol = calc.solve("electronic-circuit", 1, { tech = snap })
    check((sol.machines["assembling-machine-2"] or 0) > 0, "circuits use assembling machine 2", ser(sol.machines))
    check(sol.machines["assembling-machine-3"] == nil and sol.machines["electromagnetic-plant"] == nil,
        "no locked buildings in the circuit chain", ser(sol.machines))
    check(sol.machines["character"] == nil, "no hand-crafting once assemblers exist", ser(sol.machines))

    -- Research productivity: +50% on gears -> 1 gear/s needs 1 / (1.5 * 0.75 / 0.5) AM2.
    force.recipes["iron-gear-wheel"].productivity_bonus = 0.5
    snap = snap_now()
    sol = calc.solve("iron-gear-wheel", 1, { tech = snap })
    check(near(sol.machines["assembling-machine-2"], 1 / (1.5 * 1.5)), "gear research productivity applied", ser(sol.machines))
    check(near(sol.raws["iron-ore"], 2 / 1.5), "productivity reduces ore demand", ser(sol.raws))
    sol = calc.solve("iron-gear-wheel", 1, {})
    check(near(sol.machines["assembling-machine-3"], 0.4), "ideal mode: AM3, no research bonus", ser(sol.machines))
    -- Cap: productivity can't exceed maximum_productivity (+300%).
    force.recipes["iron-gear-wheel"].productivity_bonus = 10
    snap = snap_now()
    sol = calc.solve("iron-gear-wheel", 1, { tech = snap })
    check(near(sol.raws["iron-ore"], 2 / 4), "productivity capped at maximum_productivity", ser(sol.raws))
    force.recipes["iron-gear-wheel"].productivity_bonus = 0
end

-- ───── phase 3: live entities ─────
local function phase_entities()
    -- Assembler with research productivity: entity.productivity_bonus excludes it.
    force.recipes["iron-gear-wheel"].productivity_bonus = 0.25
    local am = surface.create_entity{ name = "assembling-machine-2", position = { 0, 0 }, force = force }
    am.set_recipe("iron-gear-wheel")
    local info = context.describe(am)
    check(info and near(info.prod, 0.25) and near(info.research_prod, 0.25), "AM2 linked prod includes research", ser(info and { info.prod, info.research_prod }))
    check(info and near(info.rate, 1.25 * 0.75 / 0.5), "AM2 gear rate 1.875/s", ser(info and info.rate))
    local snap = snap_now()
    local sol = calc.solve(info.product, info.rate, {
        tech = snap, root_recipe = info.recipe, root_machine_name = info.machine_name,
        root_machine_speed = info.speed, root_productivity = info.prod,
    })
    check(near(sol.machines["assembling-machine-2"], 1), "linked root machine counts exactly 1", ser(sol.machines))
    force.recipes["iron-gear-wheel"].productivity_bonus = 0

    -- Foundry: base +50% productivity, and the chain must use its real recipe.
    local fo = surface.create_entity{ name = "foundry", position = { 10, 0 }, force = force }
    fo.set_recipe("casting-iron")
    info = context.describe(fo)
    check(info and info.product == "iron-plate" and near(info.prod, 0.5), "foundry: casting-iron with +50% base prod", ser(info and { info.product, info.prod }))
    check(info and near(info.rate, 3 * 4 / 3.2), "foundry iron rate 3.75/s", ser(info and info.rate))
    local root_opts = { root_recipe = info.recipe, root_machine_name = info.machine_name,
                        root_machine_speed = info.speed, root_productivity = info.prod }
    sol = calc.solve(info.product, info.rate, root_opts)
    check(near(sol.machines["foundry"] and sol.machines["foundry"] >= 1 and 1 or 0, 1), "foundry chain includes the linked foundry", ser(sol.machines))
    check(sol.machines["stone-furnace"] == nil and sol.machines["electric-furnace"] == nil and sol.machines["steel-furnace"] == nil,
        "foundry chain does not fall back to smelting", ser(sol.machines))
    check((sol.raws["calcite"] or 0) > 0, "molten iron chain needs calcite", ser(sol.raws))
    root_opts.tech = snap
    sol = calc.solve(info.product, info.rate, root_opts)
    check(sol.locked["molten-iron"] ~= nil, "molten iron locked at this research level", ser(sol.locked))

    -- Drill: new + unpowered, so mining_target is nil; fallback finds the ore.
    for x = 20, 26 do for y = -3, 3 do surface.create_entity{ name = "iron-ore", position = { x + 0.5, y + 0.5 }, amount = 50000 } end end
    local dr = surface.create_entity{ name = "electric-mining-drill", position = { 23.5, 0.5 }, force = force }
    force.mining_drill_productivity_bonus = 0.2
    info = context.describe(dr)
    check(info and info.product == "iron-ore", "unpowered drill target found via mining area", ser(info))
    check(info and near(info.rate, 0.5 * 1 / 1 * 1.2), "drill rate includes mining productivity", ser(info and info.rate))
    sol = calc.solve(info.product, info.rate, { root_machine_name = info.machine_name,
        root_machine_speed = info.speed, root_productivity = info.prod })
    check(near(sol.machines["electric-mining-drill"], 1), "linked drill counts exactly 1", ser(sol.machines))
    force.mining_drill_productivity_bonus = 0

    -- Uranium: 1 sulfuric acid per mining cycle (fluid_amount / 10), measured in-engine.
    for x = 30, 36 do for y = -3, 3 do surface.create_entity{ name = "uranium-ore", position = { x + 0.5, y + 0.5 }, amount = 50000 } end end
    local ud = surface.create_entity{ name = "electric-mining-drill", position = { 33.5, 0.5 }, force = force }
    info = context.describe(ud)
    sol = calc.solve(info.product, info.rate, { root_machine_name = info.machine_name,
        root_machine_speed = info.speed, root_productivity = info.prod })
    local acid = sol.root.children[1]
    check(acid and acid.name == "sulfuric-acid" and near(acid.rate, 0.25), "uranium drill needs 0.25 acid/s", ser(acid and { acid.name, acid.rate }))

    -- Pumpjack on a 200% yield well.
    local crude = prototypes.entity["crude-oil"]
    surface.create_entity{ name = "crude-oil", position = { -20.5, -20.5 }, amount = crude.normal_resource_amount * 2 }
    local pj = surface.create_entity{ name = "pumpjack", position = { -20.5, -20.5 }, force = force }
    info = context.describe(pj)
    check(info and info.product == "crude-oil" and near(info.yield, 2) and near(info.rate, 20), "pumpjack at 200% yields 20/s", ser(info and { info.product, info.yield, info.rate }))
    sol = calc.solve(info.product, info.rate, { root_machine_name = info.machine_name,
        root_machine_speed = info.speed, root_productivity = info.prod, root_yield = info.yield })
    check(near(sol.machines["pumpjack"], 1), "linked pumpjack counts exactly 1", ser(sol.machines))

    -- Furnace that will go idle: checked again later via previous_recipe.
    ent.furnace = surface.create_entity{ name = "stone-furnace", position = { 0, 15 }, force = force }
    ent.furnace.insert{ name = "iron-ore", count = 1 }
    ent.furnace.insert{ name = "coal", count = 2 }

    local u = tech.unlock_for_entity(force, "assembling-machine-3")
    check(u ~= nil, "AM3 unlock technology found", ser(u))
end

local function phase_idle_furnace()
    local f = ent.furnace
    local r = f.get_recipe()
    local info = context.describe(f)
    line("INFO idle furnace get_recipe=" .. tostring(r and r.name) .. " info=" .. ser(info and { info.product, info.from_prev, info.error }))
    check(info and info.product == "iron-plate", "idle furnace still reports iron plates (previous recipe)", ser(info))
end

-- ───── phase 4: everything researched ─────
local function phase_all()
    force.research_all_technologies()
    local snap = snap_now()
    -- Infinite technologies never report researched, so this is informational.
    line("INFO all: researched " .. snap.researched .. "/" .. snap.total)
    check(snap.researched > snap.total * 0.8, "nearly every technology researched")
    for _, item in ipairs({ "electronic-circuit", "processing-unit", "low-density-structure", "rocket-part",
                            "holmium-plate", "tungsten-plate", "space-science-pack" }) do
        local sol = calc.solve(item, 1, { tech = snap })
        check(next(sol.locked) == nil, "all researched: " .. item .. " has no locked inputs", ser(sol.locked))
    end
    local sol = calc.solve("electronic-circuit", 1, { tech = snap })
    check((sol.machines["electromagnetic-plant"] or 0) > 0, "all researched: circuits move to the EM plant", ser(sol.machines))
    local locked = sweep("all", snap)
    line("INFO products still showing locked inputs with everything researched: " .. locked)

    for _, item in ipairs({ "space-science-pack", "rocket-part", "processing-unit", "electromagnetic-science-pack" }) do
        export_bom("all", item, { tech = snap }, 1)
    end
    bom_sweep("all", snap)

    -- Rough cost of a deep solve (logged to factorio-current.log).
    local prof = helpers.create_profiler()
    for _ = 1, 20 do calc.solve("space-science-pack", 1, { tech = snap }) end
    prof.stop()
    prof.divide(20)
    log({ "", "fhud-test: solve(space-science-pack) average ", prof })
end

-- ───── phase 5: planets (resources only count where they spawn) ─────
local function part_of(name, item, res)
    return bom.build(name, { resources = res }).parts[item]
end

local function phase_planets()
    local snap = snap_now()
    local nauvis, pn = context.planet_resources(surface)
    check(pn == "nauvis" and nauvis and nauvis["iron-ore"] and nauvis["crude-oil"] and not nauvis["sulfuric-acid-geyser"],
          "Nauvis resources: ores and crude oil, no sulfuric acid geyser", ser(nauvis))
    local vulcanus = context.planet_resources(game.planets["vulcanus"].surface) -- no surface yet: nil -> nauvis
    check(vulcanus == nauvis, "a surface-less lookup plans for Nauvis")
    local vul = {}
    for k in pairs(prototypes.space_location["vulcanus"].map_gen_settings.autoplace_settings["entity"].settings) do
        if prototypes.entity[k] and prototypes.entity[k].type == "resource" then vul[k] = true end
    end
    check(vul["sulfuric-acid-geyser"] and vul["tungsten-ore"] and not vul["iron-ore"], "Vulcanus resources include the acid geyser", ser(vul))

    -- the bug: sulfuric acid shown as mined on Nauvis
    local acid = part_of("sulfuric-acid", "sulfuric-acid", nauvis)
    check(acid.kind == "manufactured" and acid.op.recipe == "sulfuric-acid", "Nauvis: sulfuric acid is made (chemical plant), not mined", ser(acid.op))
    local sol = calc.solve("sulfuric-acid", 10, { tech = snap, resources = nauvis })
    -- everything researched: the cryogenic plant also runs the acid recipe, and is faster
    check(not sol.raws["sulfuric-acid"] and ((sol.machines["chemical-plant"] or 0) + (sol.machines["cryogenic-plant"] or 0)) > 0,
          "Nauvis HUD totals: acid made in a chemical/cryogenic plant, not a raw", ser(sol.machines))
    acid = part_of("sulfuric-acid", "sulfuric-acid", vul)
    check(acid.kind == "mined" and acid.op.resource == "sulfuric-acid-geyser", "Vulcanus: sulfuric acid is pumped from geysers", ser(acid.op))
    local ore = part_of("tungsten-ore", "tungsten-ore", nauvis)
    check(ore.kind == "mined" and ore.note and ore.note:find("imported"), "Nauvis: tungsten ore has no real recipe, so it's mined elsewhere (imported)", ser(ore))
    ore = part_of("iron-ore", "iron-ore", vul)
    check(ore.kind ~= "mined" or (ore.note or ""):find("imported"), "Vulcanus: iron ore isn't mined from a Vulcanus resource", ser(ore.op))
    local ideal = part_of("sulfuric-acid", "sulfuric-acid", nil)
    check(ideal.kind == "mined", "no planet filter keeps the old behaviour (any resource)")
    check(bom.serialize(bom.build("plastic-bar", { resources = nauvis, planet = "nauvis" }), 1).planet == "nauvis",
          "export records the planet")

    bom_sweep("all@nauvis", snap, nauvis)
    bom_sweep("all@vulcanus", snap, vul)
    export_bom("nauvis", "chemical-science-pack", { tech = snap, resources = nauvis, planet = "nauvis" }, 1)
end

script.on_event(defines.events.on_tick, function(event)
    if event.tick == 2 then
        guarded("setup", setup_world)
        guarded("phase_fresh", phase_fresh)
        guarded("phase_mid", phase_mid)
        guarded("phase_bom_mid", phase_bom_mid)
        guarded("phase_entities", phase_entities)
        flush()
    elseif event.tick == 600 then
        guarded("phase_idle_furnace", phase_idle_furnace)
        guarded("phase_all", phase_all)
        guarded("phase_planets", phase_planets)
        line("DONE")
        flush()
    end
end)
