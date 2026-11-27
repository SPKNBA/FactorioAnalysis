-- All GUI construction and refresh for the in-game HUD.
--
-- The HUD has two modes:
--   LINKED  — follows player.selected; shows the chain to feed that entity at
--             its actual effective throughput (base speed * modules * beacons * research,
--             productivity bonus applied to its own recipe).
--   MANUAL  — pick a target item + rate yourself. Fallback when no entity under cursor.

local mod_gui = require("mod-gui")
local calculator = require("scripts.calculator")

local M = {}

-- Which entity types count as "focusable" crafters/miners.
local CRAFT_TYPES = {
    ["assembling-machine"] = true,
    ["furnace"] = true,
    ["rocket-silo"] = true,
}
local MINE_TYPES = {
    ["mining-drill"] = true,
}

-- ───── per-player state helpers ─────

local function pstate(player)
    storage.players = storage.players or {}
    local s = storage.players[player.index]
    if not s then
        s = {
            shown = true,
            follow = true,
            location = nil,
            manual = {
                product = "electronic-circuit",
                rate = 1.0,
                unit = "sec",
            },
            linked_unit = nil,
        }
        storage.players[player.index] = s
    end
    return s
end

-- ───── formatting helpers ─────

local function fmt_count(n)
    if n == 0 then return "0" end
    if n >= 100 then return string.format("%.0f", n) end
    if n >= 10  then return string.format("%.1f", n) end
    return string.format("%.2f", n)
end

local function fmt_rate(rate_per_sec, unit)
    if unit == "min" then return string.format("%.2f/min", rate_per_sec * 60) end
    return string.format("%.3f/s", rate_per_sec)
end

local function item_icon_tag(name)
    if prototypes.item[name] then return "[item=" .. name .. "]" end
    if prototypes.fluid[name] then return "[fluid=" .. name .. "]" end
    if prototypes.recipe[name] then return "[recipe=" .. name .. "]" end
    if prototypes.entity[name] then return "[entity=" .. name .. "]" end
    return ""
end

local function entity_icon_tag(name)
    if prototypes.entity[name] then return "[entity=" .. name .. "]" end
    return ""
end

local function display_name_of(name)
    -- Always returns a LocalisedString (table) or a plain string — never both;
    -- callers must put it inside a LocalisedString array, not string-concat it.
    if prototypes.item[name]   then return prototypes.item[name].localised_name   end
    if prototypes.fluid[name]  then return prototypes.fluid[name].localised_name  end
    if prototypes.entity[name] then return prototypes.entity[name].localised_name end
    if prototypes.recipe[name] then return prototypes.recipe[name].localised_name end
    return name
end

local function entity_display_name(name)
    if prototypes.entity[name] then return prototypes.entity[name].localised_name end
    return name
end

-- ───── context detection ─────

local function current_context(player)
    -- Prefer an opened crafter GUI, else the entity under the cursor.
    local sel = player.selected
    if player.opened_gui_type == defines.gui_type.entity and player.opened and player.opened.valid then
        local e = player.opened
        if CRAFT_TYPES[e.type] or MINE_TYPES[e.type] then
            return e, true  -- opened = true
        end
    end
    if sel and sel.valid and (CRAFT_TYPES[sel.type] or MINE_TYPES[sel.type]) then
        return sel, false
    end
    return nil, false
end

-- ───── GUI construction ─────

local function build_top_button(player)
    local flow = mod_gui.get_button_flow(player)
    if flow.fhud_toggle then return end
    flow.add{
        type = "sprite-button",
        name = "fhud_toggle",
        sprite = "item/electronic-circuit",
        tooltip = {"", "Factorio HUD\nShow/hide the production-chain panel.\nFollows whatever crafter you hover; falls back to manual input."},
        style = mod_gui.button_style,
    }
end

local function destroy_panel(player)
    local panel = player.gui.screen.fhud_panel
    if panel and panel.valid then panel.destroy() end
end

local function build_panel(player)
    destroy_panel(player)
    local st = pstate(player)

    local panel = player.gui.screen.add{
        type = "frame",
        name = "fhud_panel",
        direction = "vertical",
        style = "frame",
    }
    if st.location then
        panel.location = st.location
    else
        panel.location = {x = 16, y = 96}
    end
    panel.style.minimal_width = 420
    panel.style.maximal_width = 520

    -- Title bar
    local tb = panel.add{type = "flow", name = "titlebar", direction = "horizontal"}
    tb.drag_target = panel
    tb.add{type = "label", caption = "[font=default-bold]Factorio HUD[/font]", style = "frame_title", ignored_by_interaction = true}
    local spacer = tb.add{type = "empty-widget", style = "draggable_space_header"}
    spacer.style.horizontally_stretchable = true
    spacer.style.height = 24
    spacer.style.right_margin = 4
    spacer.drag_target = panel
    tb.add{
        type = "sprite-button",
        name = "fhud_follow",
        sprite = st.follow and "utility/play" or "utility/stop",
        tooltip = {"", "Follow in-game (auto-switch to the crafter you're hovering)\nClick to " .. (st.follow and "pause" or "resume")},
        style = "frame_action_button",
    }
    tb.add{
        type = "sprite-button",
        name = "fhud_close",
        sprite = "utility/close",
        tooltip = "Close",
        style = "frame_action_button",
    }

    -- Status line — shows "LINKED → recipe" or "MANUAL"
    panel.add{
        type = "label",
        name = "fhud_status",
        caption = "",
    }

    -- Manual-input strip (visible only when not linked)
    local manual = panel.add{
        type = "frame",
        name = "fhud_manual",
        direction = "horizontal",
        style = "subheader_frame",
    }
    manual.style.horizontally_stretchable = true
    manual.add{type = "label", caption = "Make"}
    local picker = manual.add{
        type = "choose-elem-button",
        name = "fhud_product",
        elem_type = "item",
        item = st.manual.product,
    }
    picker.style.right_margin = 4
    manual.add{type = "label", caption = "at"}
    local rate = manual.add{
        type = "textfield",
        name = "fhud_rate",
        text = tostring(st.manual.rate),
        numeric = true,
        allow_decimal = true,
        allow_negative = false,
    }
    rate.style.width = 60
    local unit = manual.add{
        type = "drop-down",
        name = "fhud_unit",
        items = {"/sec", "/min"},
        selected_index = (st.manual.unit == "min") and 2 or 1,
    }
    unit.style.width = 70

    -- Chain output: scroll pane with two sub-sections
    local sp = panel.add{
        type = "scroll-pane",
        name = "fhud_scroll",
        direction = "vertical",
        vertical_scroll_policy = "auto",
        horizontal_scroll_policy = "never",
    }
    sp.style.maximal_height = 460
    sp.style.horizontally_stretchable = true

    sp.add{type = "label", name = "fhud_machines_header", caption = "[font=default-bold]Machines needed[/font]"}
    local mt = sp.add{
        type = "table",
        name = "fhud_machines",
        column_count = 3,
        draw_horizontal_lines = false,
        draw_vertical_lines = false,
    }
    mt.style.horizontally_stretchable = true
    mt.style.column_alignments[1] = "left"
    mt.style.column_alignments[2] = "right"
    mt.style.column_alignments[3] = "left"

    sp.add{type = "line", direction = "horizontal"}
    sp.add{type = "label", name = "fhud_raws_header", caption = "[font=default-bold]Raw inputs[/font]"}
    local rt = sp.add{
        type = "table",
        name = "fhud_raws",
        column_count = 2,
        draw_horizontal_lines = false,
    }
    rt.style.column_alignments[1] = "left"
    rt.style.column_alignments[2] = "right"

    sp.add{type = "label", name = "fhud_byproducts_header", caption = "[font=default-bold]Byproducts[/font]"}
    local bt = sp.add{
        type = "table",
        name = "fhud_byproducts",
        column_count = 2,
        draw_horizontal_lines = false,
    }
    bt.style.column_alignments[1] = "left"
    bt.style.column_alignments[2] = "right"

    return panel
end

-- ───── refresh ─────

local function fill_table(table_elt, rows)
    -- Each cell in a row may be a string or a LocalisedString (array). Both are
    -- accepted as a label caption; the important thing is we never string-concat
    -- a LocalisedString above — we always build the array here.
    table_elt.clear()
    for _, row in ipairs(rows) do
        for i = 1, #row do
            table_elt.add{type = "label", caption = row[i]}
        end
    end
end

local function refresh(player)
    local st = pstate(player)
    if not st.shown then
        destroy_panel(player)
        return
    end

    local panel = player.gui.screen.fhud_panel
    if not (panel and panel.valid) then
        panel = build_panel(player)
    end

    local scroll = panel.fhud_scroll
    local status = panel.fhud_status
    local manual_frame = panel.fhud_manual

    -- Decide context
    local entity, opened = current_context(player)
    local use_linked = st.follow and entity ~= nil

    local target_product, target_rate, root_machine_name, root_machine_speed, root_prod = nil, 0, nil, nil, 0

    if use_linked then
        st.linked_unit = entity.unit_number
        root_machine_name = entity.name
        local prod = 0
        if entity.productivity_bonus ~= nil then prod = entity.productivity_bonus end

        if CRAFT_TYPES[entity.type] then
            -- get_recipe exists on assembling-machine / furnace / rocket-silo.
            -- previous_recipe exists on furnaces only, so pcall-wrap it.
            local recipe = entity.get_recipe()
            if not recipe then
                local ok, prev = pcall(function() return entity.previous_recipe end)
                if ok and prev then recipe = prev end
            end
            if not recipe then
                status.caption = {"", "[color=255,180,30][font=default-bold]LINKED[/font][/color]  ",
                                  entity_icon_tag(entity.name), " ", entity.localised_name,
                                  "\n[color=200,120,120]No recipe set[/color]"}
                scroll.fhud_machines.clear()
                scroll.fhud_raws.clear()
                scroll.fhud_byproducts.clear()
                manual_frame.visible = false
                return
            end
            -- 2.1: LuaEntity.get_recipe() returns (LuaRecipePrototype, LuaQualityPrototype?)
            -- — the first return is the prototype directly, no LuaRecipe wrapper.
            local rp = recipe
            if rp.main_product then
                target_product = rp.main_product.name
            elseif rp.products[1] then
                target_product = rp.products[1].name
            end
            if not target_product then return end
            root_machine_speed = entity.crafting_speed
            root_prod = prod

            -- Find the product's index so we can ask the recipe for its effective
            -- per-craft output given productivity. get_product_amount(i, productivity?)
            -- handles probability, ignored_by_productivity, extra_count_fraction, and
            -- the recipe's own maximum_productivity cap.
            local prod_idx = nil
            for i, pr in pairs(rp.products) do
                if pr.name == target_product then prod_idx = i; break end
            end
            local per_craft = prod_idx and rp.get_product_amount(prod_idx, prod) or 0
            local crafts_per_sec = entity.crafting_speed / rp.energy
            target_rate = per_craft * crafts_per_sec

            local extras = {}
            if prod > 0 then extras[#extras+1] = string.format("+%d%% prod", math.floor(prod * 100 + 0.5)) end
            local speed_bonus = entity.speed_bonus or 0
            if speed_bonus > 0 then extras[#extras+1] = string.format("+%d%% speed", math.floor(speed_bonus * 100 + 0.5)) end
            local extra_s = (#extras > 0) and ("  ·  " .. table.concat(extras, " · ")) or ""

            status.caption = {"", "[color=255,180,30][font=default-bold]LINKED[/font][/color]  ",
                              entity_icon_tag(entity.name), " ", entity.localised_name,
                              "  →  ", item_icon_tag(target_product), " ", display_name_of(target_product),
                              string.format("\n   %s", fmt_rate(target_rate, "sec")),
                              string.format(" (%s)", fmt_rate(target_rate, "min")),
                              extra_s}
        else
            -- Mining drill
            local target = entity.mining_target
            if not target then
                status.caption = {"", "[color=255,180,30][font=default-bold]LINKED[/font][/color]  ",
                                  entity_icon_tag(entity.name), " ", entity.localised_name,
                                  "\n[color=200,120,120]No resource in range[/color]"}
                scroll.fhud_machines.clear()
                scroll.fhud_raws.clear()
                scroll.fhud_byproducts.clear()
                manual_frame.visible = false
                return
            end
            -- The resource name is the product (iron-ore, copper-ore, etc.)
            local target_name = target.name
            target_product = target_name
            local mp = target.prototype.mineable_properties
            local per_action = 1
            for _, pr in pairs(mp.products or {}) do
                if pr.name == target_name then
                    per_action = pr.amount or (((pr.amount_min or 0) + (pr.amount_max or 0)) * 0.5) or 1
                    break
                end
            end
            -- live LuaEntity.mining_speed still exists in 2.1; prototype path would
            -- need entity.prototype.get_mining_speed(entity.quality) now.
            local eff_speed = entity.mining_speed
            target_rate = eff_speed * per_action / mp.mining_time
            status.caption = {"", "[color=255,180,30][font=default-bold]LINKED[/font][/color]  ",
                              entity_icon_tag(entity.name), " ", entity.localised_name,
                              "  mining  ", item_icon_tag(target_name), " ", display_name_of(target_name),
                              string.format("\n   %s (%s)", fmt_rate(target_rate, "sec"), fmt_rate(target_rate, "min"))}
            root_machine_name = nil  -- mining doesn't need machine override
        end

        manual_frame.visible = false
    else
        st.linked_unit = nil
        manual_frame.visible = true
        target_product = st.manual.product
        local base_rate = st.manual.rate or 0
        if st.manual.unit == "min" then
            target_rate = base_rate / 60
        else
            target_rate = base_rate
        end
        local disp = display_name_of(target_product)
        status.caption = {"", "[color=180,180,180][font=default-bold]MANUAL[/font][/color]  ",
                          item_icon_tag(target_product), " ", disp,
                          string.format("  @  %s", fmt_rate(target_rate, "sec")),
                          string.format(" (%s)", fmt_rate(target_rate, "min"))}
    end

    if not target_product or target_rate <= 0 or not calculator.has_recipe_or_resource(target_product) then
        scroll.fhud_machines.clear()
        scroll.fhud_raws.clear()
        scroll.fhud_byproducts.clear()
        return
    end

    local sol = calculator.solve(target_product, target_rate, {
        root_machine_name = root_machine_name,
        root_machine_speed = root_machine_speed,
        root_productivity_bonus = root_prod,
    })

    -- Machines table: icon+name / count / (empty third col kept for future per-machine throughput)
    local rows = {}
    local names = {}
    for name in pairs(sol.machines) do names[#names+1] = name end
    table.sort(names, function(a, b) return sol.machines[a] > sol.machines[b] end)
    for _, name in ipairs(names) do
        local count = sol.machines[name]
        table.insert(rows, {
            {"", entity_icon_tag(name), " ", entity_display_name(name)},
            fmt_count(count),
            "",
        })
    end
    fill_table(scroll.fhud_machines, rows)

    -- Raws table
    local raw_rows = {}
    local raw_names = {}
    for n in pairs(sol.raws) do raw_names[#raw_names+1] = n end
    table.sort(raw_names, function(a, b) return sol.raws[a] > sol.raws[b] end)
    for _, n in ipairs(raw_names) do
        table.insert(raw_rows, {
            {"", item_icon_tag(n), " ", display_name_of(n)},
            fmt_rate(sol.raws[n], "sec"),
        })
    end
    fill_table(scroll.fhud_raws, raw_rows)

    -- Byproducts
    local bp_rows = {}
    local bp_names = {}
    for n in pairs(sol.byproducts) do bp_names[#bp_names+1] = n end
    table.sort(bp_names, function(a, b) return sol.byproducts[a] > sol.byproducts[b] end)
    for _, n in ipairs(bp_names) do
        table.insert(bp_rows, {
            {"", item_icon_tag(n), " ", display_name_of(n)},
            fmt_rate(sol.byproducts[n], "sec"),
        })
    end
    fill_table(scroll.fhud_byproducts, bp_rows)
    scroll.fhud_byproducts_header.visible = (#bp_rows > 0)
    scroll.fhud_byproducts.visible = (#bp_rows > 0)
end

-- ───── public API ─────

function M.ensure_setup(player)
    build_top_button(player)
    local st = pstate(player)
    if st.shown and not (player.gui.screen.fhud_panel and player.gui.screen.fhud_panel.valid) then
        build_panel(player)
    end
    refresh(player)
end

function M.refresh(player)
    refresh(player)
end

function M.toggle(player)
    local st = pstate(player)
    st.shown = not st.shown
    if st.shown then
        if not (player.gui.screen.fhud_panel and player.gui.screen.fhud_panel.valid) then
            build_panel(player)
        end
        refresh(player)
    else
        destroy_panel(player)
    end
end

function M.on_click(event)
    local player = game.get_player(event.player_index)
    if not player then return end
    local elt = event.element
    if not (elt and elt.valid) then return end
    local n = elt.name

    if n == "fhud_toggle" then
        M.toggle(player)
    elseif n == "fhud_close" then
        local st = pstate(player)
        st.shown = false
        destroy_panel(player)
    elseif n == "fhud_follow" then
        local st = pstate(player)
        st.follow = not st.follow
        elt.sprite = st.follow and "utility/play" or "utility/stop"
        refresh(player)
    end
end

function M.on_elem_changed(event)
    local player = game.get_player(event.player_index)
    if not player then return end
    local elt = event.element
    if not (elt and elt.valid) then return end
    if elt.name == "fhud_product" then
        local st = pstate(player)
        -- elem_type="item": elem_value is the item-name string (or nil if cleared).
        local name = elt.elem_value
        if type(name) == "string" and name ~= "" then
            st.manual.product = name
        end
        refresh(player)
    end
end

function M.on_text_changed(event)
    local player = game.get_player(event.player_index)
    if not player then return end
    local elt = event.element
    if not (elt and elt.valid) then return end
    if elt.name == "fhud_rate" then
        local st = pstate(player)
        local v = tonumber(elt.text) or 0
        st.manual.rate = v
        refresh(player)
    end
end

function M.on_dropdown(event)
    local player = game.get_player(event.player_index)
    if not player then return end
    local elt = event.element
    if not (elt and elt.valid) then return end
    if elt.name == "fhud_unit" then
        local st = pstate(player)
        st.manual.unit = (elt.selected_index == 2) and "min" or "sec"
        refresh(player)
    end
end

function M.on_location_changed(event)
    local player = game.get_player(event.player_index)
    if not player then return end
    local elt = event.element
    if not (elt and elt.valid) then return end
    if elt.name == "fhud_panel" then
        pstate(player).location = elt.location
    end
end

return M
