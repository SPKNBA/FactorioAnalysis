-- All GUI construction and refresh for the in-game HUD.
--
-- Modes:
--   LINKED  follows the crafter / drill you hover (or have open) and solves the chain
--           needed to keep that machine running at its real throughput.
--   MANUAL  pick a target item + rate yourself (fallback when nothing is hovered).
--
-- "Use my research" (on by default) limits the chain to recipes and buildings the
-- player's force has unlocked, applies research productivity, and lists anything
-- still locked under "Needs research" together with the technology that unlocks it
-- (click it to open the technology tree there).

local mod_gui = require("mod-gui")
local calculator = require("scripts.calculator")
local context = require("scripts.context")
local tech = require("scripts.tech")

local M = {}

-- Bump whenever the panel's element tree changes: panels built by an older
-- version are destroyed and rebuilt on the next refresh.
local LAYOUT = 4

local DEFAULT_PRODUCT = "automation-science-pack"   -- red science

local GREY = "[color=150,150,150]"
local END = "[/color]"
local TAG_LINKED = "[color=255,180,30][font=default-bold]LINKED[/font][/color]  "
local TAG_MANUAL = "[color=180,180,180][font=default-bold]MANUAL[/font][/color]  "

local USE_TECH_TOOLTIP = "On: only recipes and buildings your force has unlocked (hand-crafting until "
    .. "you have assemblers), with your research productivity bonuses. Anything still locked is "
    .. "listed under Needs research.\nOff: theoretical best: every recipe and the fastest "
    .. "building, without research bonuses."

-- ───── per-player state ─────

local function pstate(player)
    storage.players = storage.players or {}
    local s = storage.players[player.index]
    if not s then
        s = {
            shown = true,
            follow = true,
            use_tech = true,
            location = nil,
            manual = { product = DEFAULT_PRODUCT, rate = 1.0, unit = "sec" },
            linked_unit = nil,
            last_key = nil,
            default_v2 = true,
        }
        storage.players[player.index] = s
    end
    if s.use_tech == nil then s.use_tech = true end   -- saves from before 0.4.0
    -- One-time move off the old default (electronic circuits) for existing saves;
    -- an item the player picked themselves is left alone.
    if not s.default_v2 then
        if s.manual.product == "electronic-circuit" then s.manual.product = DEFAULT_PRODUCT end
        s.default_v2 = true
    end
    return s
end

-- ───── formatting ─────

local function fmt_count(n)
    if n == 0 then return "0" end
    if n >= 100 then return string.format("%.0f", n) end
    if n >= 10 then return string.format("%.1f", n) end
    return string.format("%.2f", n)
end

local function fmt_rate(rate_per_sec, unit)
    if unit == "min" then return string.format("%.2f/min", rate_per_sec * 60) end
    return string.format("%.3f/s", rate_per_sec)
end

local function fmt_pct(x)
    return string.format("%+d%%", math.floor(x * 100 + 0.5))
end

local function num_key(x)
    return string.format("%.6g", x or 0)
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

-- Returns a LocalisedString (or plain string). Callers must embed it in a
-- LocalisedString array; never string-concatenate it.
local function display_name_of(name)
    if prototypes.item[name] then return prototypes.item[name].localised_name end
    if prototypes.fluid[name] then return prototypes.fluid[name].localised_name end
    if prototypes.entity[name] then return prototypes.entity[name].localised_name end
    if prototypes.recipe[name] then return prototypes.recipe[name].localised_name end
    return name
end

local function entity_display_name(name)
    if prototypes.entity[name] then return prototypes.entity[name].localised_name end
    return name
end

local function sorted_by_value_desc(map)
    local names = {}
    for n in pairs(map) do names[#names + 1] = n end
    table.sort(names, function(a, b)
        local va, vb = map[a], map[b]
        if type(va) == "table" then va, vb = va.rate, vb.rate end
        if va ~= vb then return va > vb end
        return a < b
    end)
    return names
end

-- ───── belts (for the rate presets) ─────

-- A full belt moves belt_speed * 480 items/s (2 lanes x 8 items/tile x 60 ticks/s);
-- e.g. transport belt 0.03125 -> 15/s. Prototype-derived, so module-local is safe.
local belts_cache = nil

local function belts()
    if not belts_cache then
        belts_cache = {}
        for name, e in pairs(prototypes.entity) do
            if e.type == "transport-belt" and not e.hidden and (e.belt_speed or 0) > 0 then
                belts_cache[#belts_cache + 1] = { name = name, rate = e.belt_speed * 480 }
            end
        end
        table.sort(belts_cache, function(a, b)
            if a.rate ~= b.rate then return a.rate < b.rate end
            return a.name < b.name
        end)
    end
    return belts_cache
end

local function belt_unlocked(name, snap)
    local proto = prototypes.entity[name]
    for _, it in pairs(proto.items_to_place_this or {}) do
        for _, r in ipairs(calculator.producers_of(it.name)) do
            if snap.enabled[r.name] and not calculator.is_recycling(r) then return true end
        end
    end
    return false
end

local function fmt_input(x)
    return string.format("%.6g", x)
end

-- ───── context detection ─────

local function current_entity(player)
    -- Prefer an opened crafter GUI, else the entity under the cursor.
    if player.opened_gui_type == defines.gui_type.entity and player.opened and player.opened.valid then
        local e = player.opened
        if context.CRAFT_TYPES[e.type] or context.MINE_TYPES[e.type] then return e end
    end
    local sel = player.selected
    if sel and sel.valid and (context.CRAFT_TYPES[sel.type] or context.MINE_TYPES[sel.type]) then
        return sel
    end
    return nil
end

-- ───── GUI construction ─────

local function build_top_button(player)
    local flow = mod_gui.get_button_flow(player)
    if flow.fhud_toggle then return end
    flow.add{
        type = "sprite-button",
        name = "fhud_toggle",
        sprite = "item/electronic-circuit",
        tooltip = "Factorio HUD\nShow/hide the production-chain panel.\nFollows whatever crafter you hover; falls back to manual input.",
        style = mod_gui.button_style,
    }
end

local function destroy_panel(player)
    local panel = player.gui.screen.fhud_panel
    if panel and panel.valid then panel.destroy() end
end

local function add_table(parent, name, columns, alignments)
    local t = parent.add{ type = "table", name = name, column_count = columns }
    t.style.horizontally_stretchable = true
    t.style.horizontal_spacing = 12
    for i, a in ipairs(alignments) do t.style.column_alignments[i] = a end
    return t
end

local function build_panel(player)
    destroy_panel(player)
    local st = pstate(player)

    local panel = player.gui.screen.add{
        type = "frame",
        name = "fhud_panel",
        direction = "vertical",
        tags = { layout = LAYOUT },
    }
    panel.location = st.location or { x = 16, y = 96 }
    panel.style.minimal_width = 440
    panel.style.maximal_width = 580

    -- Title bar
    local tb = panel.add{ type = "flow", name = "titlebar", direction = "horizontal" }
    tb.drag_target = panel
    tb.add{ type = "label", caption = "Factorio HUD", style = "frame_title", ignored_by_interaction = true }
    local spacer = tb.add{ type = "empty-widget", style = "draggable_space_header" }
    spacer.style.horizontally_stretchable = true
    spacer.style.height = 24
    spacer.style.right_margin = 4
    spacer.drag_target = panel
    tb.add{
        type = "sprite-button",
        name = "fhud_follow",
        sprite = st.follow and "utility/play" or "utility/stop",
        tooltip = "Follow in-game (auto-switch to the crafter you're hovering)\nClick to toggle",
        style = "frame_action_button",
    }
    tb.add{
        type = "sprite-button",
        name = "fhud_close",
        sprite = "utility/close",
        tooltip = "Close",
        style = "frame_action_button",
    }

    -- Status line: LINKED -> product, or MANUAL
    panel.add{ type = "label", name = "fhud_status", caption = "" }

    -- Research toggle + summary
    local opts = panel.add{ type = "flow", name = "fhud_options", direction = "horizontal" }
    opts.style.vertical_align = "center"
    opts.style.horizontal_spacing = 8
    opts.add{
        type = "checkbox",
        name = "fhud_use_tech",
        state = st.use_tech,
        caption = "Use my research",
        tooltip = USE_TECH_TOOLTIP,
    }
    opts.add{ type = "label", name = "fhud_tech_summary", caption = "" }

    -- Manual-input strip (visible only when not linked)
    local manual = panel.add{
        type = "frame",
        name = "fhud_manual",
        direction = "horizontal",
        style = "subheader_frame",
    }
    manual.style.horizontally_stretchable = true
    manual.add{ type = "label", caption = "Make" }
    local picker = manual.add{
        type = "choose-elem-button",
        name = "fhud_product",
        elem_type = "item",
        item = st.manual.product,
    }
    picker.style.right_margin = 4
    manual.add{ type = "label", caption = "at" }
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
        items = { "/sec", "/min" },
        selected_index = (st.manual.unit == "min") and 2 or 1,
    }
    unit.style.width = 70

    -- Belt presets: one full-belt and one half-belt (single lane) button per belt.
    local bf = panel.add{ type = "flow", name = "fhud_belts", direction = "horizontal" }
    bf.style.vertical_align = "center"
    bf.style.horizontal_spacing = 2
    local function belt_buttons(label, label_tip, kind, factor)
        local l = bf.add{ type = "label", caption = label, tooltip = label_tip }
        l.style.left_margin = 6
        l.style.right_margin = 2
        for _, b in ipairs(belts()) do
            local r = b.rate * factor
            bf.add{
                type = "sprite-button",
                name = "fhud_belt_" .. kind .. "_" .. b.name,
                sprite = "entity/" .. b.name,
                number = r,
                style = "slot_button",
                tooltip = { "", prototypes.entity[b.name].localised_name,
                            string.format(" (%s): %g/s (%g/min)", kind == "full" and "full belt" or "one lane", r, r * 60) },
                tags = { fhud_rate = r },
            }
        end
    end
    belt_buttons("Belt", "Set the target rate to a full belt", "full", 1)
    belt_buttons("½", "Set the target rate to half a belt (one lane)", "half", 0.5)

    -- Results
    local sp = panel.add{
        type = "scroll-pane",
        name = "fhud_scroll",
        vertical_scroll_policy = "auto",
        horizontal_scroll_policy = "never",
    }
    sp.style.maximal_height = 480
    sp.style.horizontally_stretchable = true

    sp.add{ type = "label", name = "fhud_machines_header", caption = "[font=default-bold]Machines needed[/font]" }
    add_table(sp, "fhud_machines", 3, { "left", "right", "right" })

    sp.add{ type = "line", name = "fhud_raws_line", direction = "horizontal" }
    sp.add{ type = "label", name = "fhud_raws_header", caption = "[font=default-bold]Raw inputs[/font]" }
    add_table(sp, "fhud_raws", 2, { "left", "right" })

    sp.add{ type = "line", name = "fhud_byproducts_line", direction = "horizontal" }
    sp.add{ type = "label", name = "fhud_byproducts_header", caption = "[font=default-bold]Byproducts[/font]" }
    add_table(sp, "fhud_byproducts", 2, { "left", "right" })

    sp.add{ type = "line", name = "fhud_locked_line", direction = "horizontal" }
    sp.add{
        type = "label",
        name = "fhud_locked_header",
        caption = "[font=default-bold][color=255,150,60]Needs research[/color][/font]",
        tooltip = "Inputs your force can't make yet at this rate. Click a technology to open it in the technology tree.",
    }
    add_table(sp, "fhud_locked", 3, { "left", "right", "left" })

    return panel
end

-- ───── rendering ─────

local function set_section_visible(scroll, name, visible)
    for _, suffix in ipairs({ "", "_header", "_line" }) do
        local e = scroll[name .. suffix]
        if e then e.visible = visible end
    end
end

local function clear_results(scroll)
    scroll.fhud_machines.clear()
    scroll.fhud_raws.clear()
    scroll.fhud_byproducts.clear()
    scroll.fhud_locked.clear()
    set_section_visible(scroll, "fhud_byproducts", false)
    set_section_visible(scroll, "fhud_locked", false)
end

local function add_label(tbl, caption, tooltip)
    tbl.add{ type = "label", caption = caption, tooltip = tooltip }
end

local function render_machines(tbl, sol)
    tbl.clear()
    local names = sorted_by_value_desc(sol.machines)
    if #names == 0 then
        add_label(tbl, GREY .. "none" .. END)
        add_label(tbl, "")
        add_label(tbl, "")
        return
    end
    for _, name in ipairs(names) do
        local count = sol.machines[name]
        if name == "character" then
            add_label(tbl, { "", "[entity=character] Hand-craft (you)" },
                "No building that can craft this is unlocked yet. The number is how much of your own crafting time it takes.")
            add_label(tbl, fmt_count(count))
            add_label(tbl, "")
        else
            add_label(tbl, { "", entity_icon_tag(name), " ", entity_display_name(name) })
            add_label(tbl, fmt_count(count))
            add_label(tbl, GREY .. string.format("→ %d", math.ceil(count - 1e-6)) .. END,
                "Whole buildings to place")
        end
    end
end

local function render_rates(tbl, map)
    tbl.clear()
    local names = sorted_by_value_desc(map)
    for _, n in ipairs(names) do
        add_label(tbl, { "", item_icon_tag(n), " ", display_name_of(n) })
        add_label(tbl, fmt_rate(map[n], "sec"))
    end
    return #names
end

local function locked_reason_tooltip(l)
    if l.reason == "recipe" and l.recipe and prototypes.recipe[l.recipe] then
        return { "", "Recipe [recipe=" .. l.recipe .. "] ", prototypes.recipe[l.recipe].localised_name, " is not unlocked yet." }
    elseif l.reason == "machine" and l.machine and prototypes.entity[l.machine] then
        return { "", "No unlocked building can make this. Needs [entity=" .. l.machine .. "] ",
                 prototypes.entity[l.machine].localised_name, "." }
    elseif l.reason == "fluid-mining" then
        return "Mining this resource needs a fluid input, which isn't unlocked yet."
    end
    return "Locked."
end

local function render_locked(tbl, sol, force)
    tbl.clear()
    local names = sorted_by_value_desc(sol.locked)
    for i, n in ipairs(names) do
        local l = sol.locked[n]
        local why = locked_reason_tooltip(l)
        add_label(tbl, { "", item_icon_tag(n), " ", display_name_of(n) }, why)
        add_label(tbl, fmt_rate(l.rate, "sec"))

        local unlock = nil
        if l.reason == "recipe" then
            unlock = tech.unlock_for_recipe(force, l.recipe)
        elseif l.reason == "machine" then
            unlock = tech.unlock_for_entity(force, l.machine)
        elseif l.reason == "fluid-mining" then
            unlock = tech.unlock_for_fluid_mining(force)
        end

        local tp = unlock and prototypes.technology[unlock.name]
        if tp then
            local extra = ""
            if unlock.researching then
                extra = string.format("  [color=120,200,255]researching %d%%[/color]", math.floor(unlock.progress * 100))
            elseif unlock.progress > 0 then
                extra = string.format("  %s%d%% done%s", GREY, math.floor(unlock.progress * 100), END)
            end
            if unlock.missing > 0 then
                extra = extra .. string.format("  %s+%d prereq%s%s", GREY, unlock.missing, unlock.missing == 1 and "" or "s", END)
            end
            tbl.add{
                type = "label",
                name = "fhud_tech_" .. i,
                caption = { "", "[technology=" .. unlock.name .. "] ", tp.localised_name, extra },
                tooltip = { "", why, "\n[font=default-semibold]Click to open in the technology tree.[/font]" },
                tags = { fhud_tech = unlock.name },
            }
        else
            add_label(tbl, GREY .. "not unlockable by research" .. END, why)
        end
    end
    return #names
end

local function linked_status(entity, info)
    if info.error then
        return { "", TAG_LINKED, entity_icon_tag(entity.name), " ", entity.localised_name,
                 "\n[color=200,120,120]" .. info.error .. "[/color]" }
    end
    local extras = {}
    if math.abs(info.speed_bonus) > 1e-9 then extras[#extras + 1] = fmt_pct(info.speed_bonus) .. " speed" end
    if info.prod > 1e-9 then
        local s = fmt_pct(info.prod) .. " prod"
        if (info.research_prod or 0) > 1e-9 then s = s .. " (" .. fmt_pct(info.research_prod) .. " research)" end
        extras[#extras + 1] = s
    end
    if info.yield and math.abs(info.yield - 1) > 1e-6 then
        extras[#extras + 1] = string.format("%d%% yield", math.floor(info.yield * 100 + 0.5))
    end
    if info.from_prev then extras[#extras + 1] = "idle, last recipe" end
    local extra_s = (#extras > 0) and ("  ·  " .. table.concat(extras, " · ")) or ""
    local verb = (info.kind == "mine") and "  mining  " or "  →  "
    return { "", TAG_LINKED, entity_icon_tag(entity.name), " ", entity.localised_name,
             verb, item_icon_tag(info.product), " ", display_name_of(info.product),
             "\n   " .. fmt_rate(info.rate, "sec") .. " (" .. fmt_rate(info.rate, "min") .. ")" .. extra_s }
end

local function refresh(player, force_redraw)
    local st = pstate(player)
    if not st.shown then
        destroy_panel(player)
        return
    end

    local panel = player.gui.screen.fhud_panel
    if not (panel and panel.valid and panel.tags.layout == LAYOUT) then
        panel = build_panel(player)
        force_redraw = true
    end

    local force = player.force
    local use_tech = st.use_tech
    local snap = tech.get(force)

    local entity = st.follow and current_entity(player) or nil
    local info = entity and context.describe(entity) or nil

    -- Only rebuild the GUI when something that affects it changed.
    local key
    if info then
        key = table.concat({
            "L", tostring(entity.unit_number), entity.name, info.kind, info.error or "",
            info.product or "", info.recipe and info.recipe.name or "",
            num_key(info.rate), num_key(info.speed), num_key(info.prod),
        }, "|")
    else
        key = table.concat({ "M", st.manual.product or "", num_key(st.manual.rate), st.manual.unit or "sec" }, "|")
    end
    key = key .. "|T" .. (use_tech and "1" or "0") .. "|V" .. snap.version .. "|F" .. force.index
    if use_tech then
        local cur = force.current_research
        if cur then key = key .. "|R" .. cur.name .. ":" .. math.floor(force.research_progress * 20) end
    end
    if not force_redraw and st.last_key == key then return end
    st.last_key = key

    local scroll = panel.fhud_scroll
    local status = panel.fhud_status
    local manual_frame = panel.fhud_manual

    panel.fhud_options.fhud_use_tech.state = use_tech
    if use_tech then
        panel.fhud_options.fhud_tech_summary.caption =
            string.format("%s%d / %d technologies researched%s", GREY, snap.researched, snap.total, END)
    else
        panel.fhud_options.fhud_tech_summary.caption = GREY .. "showing every recipe and building" .. END
    end

    local belt_flow = panel.fhud_belts
    belt_flow.visible = (info == nil)
    if not info then
        local cur = st.manual.rate or 0
        if st.manual.unit == "min" then cur = cur / 60 end
        for _, c in ipairs(belt_flow.children) do
            if c.type == "sprite-button" then
                local belt = c.name:match("^fhud_belt_%a+_(.+)$")
                c.enabled = (not use_tech) or belt_unlocked(belt, snap)
                c.toggled = math.abs((c.tags.fhud_rate or -1) - cur) < 1e-6
            end
        end
    end

    local product, rate
    local solve_opts = { tech = use_tech and snap or nil }

    if info then
        st.linked_unit = entity.unit_number
        manual_frame.visible = false
        status.caption = linked_status(entity, info)
        if info.error then
            clear_results(scroll)
            return
        end
        product, rate = info.product, info.rate
        solve_opts.root_recipe = info.recipe
        solve_opts.root_machine_name = info.machine_name
        solve_opts.root_machine_speed = info.speed
        solve_opts.root_productivity = info.prod
        solve_opts.root_yield = info.yield
    else
        st.linked_unit = nil
        manual_frame.visible = true
        product = st.manual.product
        rate = st.manual.rate or 0
        if st.manual.unit == "min" then rate = rate / 60 end
        status.caption = { "", TAG_MANUAL, item_icon_tag(product), " ", display_name_of(product),
                           "  @  " .. fmt_rate(rate, "sec") .. " (" .. fmt_rate(rate, "min") .. ")" }
    end

    if not product or rate <= 0 or not calculator.has_recipe_or_resource(product) then
        clear_results(scroll)
        return
    end

    local sol = calculator.solve(product, rate, solve_opts)

    render_machines(scroll.fhud_machines, sol)
    render_rates(scroll.fhud_raws, sol.raws)
    local n_bp = render_rates(scroll.fhud_byproducts, sol.byproducts)
    set_section_visible(scroll, "fhud_byproducts", n_bp > 0)
    local n_locked = render_locked(scroll.fhud_locked, sol, force)
    set_section_visible(scroll, "fhud_locked", n_locked > 0)
end

-- ───── public API ─────

function M.ensure_setup(player)
    build_top_button(player)
    refresh(player, true)
end

-- Rebuild the panel from scratch (after a mod update changes its layout).
function M.rebuild(player)
    destroy_panel(player)
    M.ensure_setup(player)
end

function M.refresh(player, force_redraw)
    refresh(player, force_redraw)
end

function M.toggle(player)
    local st = pstate(player)
    st.shown = not st.shown
    if st.shown then
        refresh(player, true)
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
        pstate(player).shown = false
        destroy_panel(player)
    elseif n == "fhud_follow" then
        local st = pstate(player)
        st.follow = not st.follow
        elt.sprite = st.follow and "utility/play" or "utility/stop"
        refresh(player, true)
    elseif n:sub(1, 10) == "fhud_belt_" then
        local r = elt.tags.fhud_rate
        if type(r) == "number" then
            local st = pstate(player)
            st.manual.rate = (st.manual.unit == "min") and r * 60 or r
            local panel = player.gui.screen.fhud_panel
            if panel and panel.valid and panel.fhud_manual then
                panel.fhud_manual.fhud_rate.text = fmt_input(st.manual.rate)
            end
            refresh(player)
        end
    elseif n:sub(1, 10) == "fhud_tech_" then
        local name = elt.tags.fhud_tech
        if type(name) == "string" and prototypes.technology[name] then
            player.open_technology_gui(name)
        end
    end
end

function M.on_checked(event)
    local player = game.get_player(event.player_index)
    if not player then return end
    local elt = event.element
    if not (elt and elt.valid) then return end
    if elt.name == "fhud_use_tech" then
        pstate(player).use_tech = elt.state
        refresh(player, true)
    end
end

function M.on_elem_changed(event)
    local player = game.get_player(event.player_index)
    if not player then return end
    local elt = event.element
    if not (elt and elt.valid) then return end
    if elt.name == "fhud_product" then
        -- elem_type="item": elem_value is the item-name string (or nil if cleared).
        local name = elt.elem_value
        if type(name) == "string" and name ~= "" then
            pstate(player).manual.product = name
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
        pstate(player).manual.rate = tonumber(elt.text) or 0
        refresh(player)
    end
end

function M.on_dropdown(event)
    local player = game.get_player(event.player_index)
    if not player then return end
    local elt = event.element
    if not (elt and elt.valid) then return end
    if elt.name == "fhud_unit" then
        pstate(player).manual.unit = (elt.selected_index == 2) and "min" or "sec"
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
