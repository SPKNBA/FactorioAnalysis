-- Product structure: a multi-level bill of materials (BOM) for one top item.
--
-- Manufacturing model (MRP-style):
--   part       an item master entry: one per item/fluid, however many parents use it
--              kind = "manufactured" | "mined" | "raw" | "locked"
--   edge       a BOM line parent -> child with qty_per = child units consumed per
--              1 unit of parent produced (productivity already applied)
--   op         the routing for a manufactured/mined part: recipe (or resource),
--              machine (work center), speed, productivity, output per cycle and
--              rate_per_machine (units/s one machine produces); byproducts are
--              co-products per unit of the part
--   llc        low-level code: the deepest level a part appears at. Exploding in
--              llc order means every part's gross requirement is complete (all its
--              parents have contributed) before it is passed on to its children
--
-- The structure is a DAG ("gozinto graph"): shared sub-assemblies are one node
-- with several parents, not copies. Recipe loops (kovarex, cracking, ...) are
-- detected while building; the closing edge is flagged cycle = true and its
-- demand is reported as external supply instead of being recursed into. A
-- future flow engine (LP) can resolve those loops properly.
--
-- The structure is rate-independent. explode(s, demand) turns it into
-- requirements for a given output rate; explode(s, 1) gives the ratios per 1/s.
--
--   build(top, opts)        opts: same as calculator.solve (tech, root_recipe,
--                           root_machine_name, root_machine_speed,
--                           root_productivity, root_yield, resources)
--                           plus planet = name, recorded in the export
--   explode(s, demand)      -> { requirements, machines, part_machines, raws,
--                                byproducts, locked, external, inputs }
--   where_used(s, name)     -> { {parent, qty_per}, ... }   (single-level implosion)
--   indented(s, max_rows)   -> rows for an indented BOM view
--   perfect_ratio(s, opts)  -> smallest output rate at which every production step
--                              runs a whole number of machines (e.g. 3 cable : 2 circuit)
--   output_from_inputs(s, supplies)
--                           -> max output rate from a bill of inputs + the bottleneck
--   serialize(s, demand)    -> plain table for helpers.table_to_json (schema 1)
--
-- src/factorio_hud/bom.py mirrors this module for offline analysis and checks
-- its numbers against the exported JSON (scripts/check_bom.py).

local calculator = require("scripts.calculator")

local M = {}

M.SCHEMA = 1

local function part_type(name)
    if prototypes.fluid[name] then return "fluid" end
    return "item"
end

-- ───── build ─────

function M.build(top, opts)
    opts = opts or {}
    local tech = opts.tech
    -- expand_locked: keep building below a locked part with the recipe / building it
    -- would use once researched (marked kind = "locked"), so the whole structure shows.
    local expand = opts.expand_locked == true
    local parts, order, on_stack = {}, {}, {}
    local s = { top = top, parts = parts, order = order, use_research = tech ~= nil, cycles = 0, planet = opts.planet }

    local function new_part(name)
        local p = { name = name, type = part_type(name), kind = "raw", llc = 0, children = {}, parents = {} }
        parts[name] = p
        order[#order + 1] = name
        return p
    end

    local function lock_info(reason, recipe, machine)
        return { reason = reason, recipe = recipe and recipe.name or nil, machine = machine and machine.name or nil }
    end

    local function lock(p, reason, recipe, machine)
        p.kind = "locked"
        p.lock = lock_info(reason, recipe, machine)
    end

    local visit -- forward

    local function link(parent, child_name, qty)
        if qty <= 0 then return end
        local edge = { child = child_name, qty_per = qty }
        if on_stack[child_name] then
            edge.cycle = true
            s.cycles = s.cycles + 1
        else
            visit(child_name, false)
            local cp = parts[child_name]
            cp.parents[#cp.parents + 1] = { parent = parent.name, qty_per = qty }
        end
        parent.children[#parent.children + 1] = edge
    end

    local function mined(p, resource, is_root)
        local mp = resource.mineable_properties
        local per_action = 0
        for _, pr in pairs(mp.products or {}) do
            if pr.name == p.name then
                per_action = calculator.expected_amount(pr)
                break
            end
        end
        if per_action <= 0 then per_action = 1 end

        local needs_fluid = mp.required_fluid ~= nil and (mp.fluid_amount or 0) > 0
        local pending = nil
        if tech and needs_fluid and not tech.mining_with_fluid then
            if not expand then
                lock(p, "fluid-mining")
                return
            end
            pending = lock_info("fluid-mining")
        end

        local drill, speed, prod
        local root = is_root and opts.root_machine_name and prototypes.entity[opts.root_machine_name]
        if root and root.type == "mining-drill" then
            drill = root
            speed = opts.root_machine_speed or root.mining_speed or 0
            prod = opts.root_productivity or 0
            per_action = per_action * (opts.root_yield or 1)
        else
            local hint
            drill, speed, prod, hint = calculator.pick_drill(resource, tech)
            if not drill and tech and hint and expand then
                pending = pending or lock_info("machine", nil, hint)
                drill, speed, prod = calculator.pick_drill(resource, nil)
            end
            if not drill then
                if tech and hint then
                    lock(p, "machine", nil, hint)
                else
                    p.note = "no drill for " .. resource.name
                end
                return
            end
            if tech then prod = prod + (tech.mining_prod or 0) end
            if prod < 0 then prod = 0 end
        end

        local out = per_action * (1 + prod)
        p.kind = "mined"
        p.op = {
            resource = resource.name, machine = drill.name, speed = speed, productivity = prod,
            cycle_time = (speed > 0) and (mp.mining_time / speed) or 0,
            output_per_cycle = out,
            rate_per_machine = speed * out / mp.mining_time,
            byproducts = {},
        }
        if pending then
            p.kind = "locked"
            p.lock = pending
        end
        if needs_fluid then
            link(p, mp.required_fluid, (mp.fluid_amount / 10) / out)
        end
    end

    visit = function(name, is_root)
        if parts[name] then return end
        local p = new_part(name)
        if calculator.is_default_raw(name) then
            p.note = "raw (default)"
            return
        end
        on_stack[name] = true

        local recipe, hint
        local pending = nil
        if is_root and opts.root_recipe then
            recipe = opts.root_recipe
        else
            local resource, imported
            resource, recipe, hint, imported = calculator.pick_source(name, tech, opts.resources)
            if resource then
                mined(p, resource, is_root)
                if imported and p.kind == "mined" then p.note = "not on this planet (imported)" end
                on_stack[name] = nil
                return
            end
        end

        if not recipe and hint and expand then
            pending = lock_info("recipe", hint)
            recipe = hint
        end
        if not recipe then
            if hint then lock(p, "recipe", hint) else p.note = "no recipe" end
            on_stack[name] = nil
            return
        end
        local idx = calculator.product_index(recipe, name)
        if not idx then
            p.note = "recipe " .. recipe.name .. " produces no " .. name
            on_stack[name] = nil
            return
        end

        local machine, speed, prod
        local root_machine = is_root and opts.root_machine_name and prototypes.entity[opts.root_machine_name]
        if root_machine and calculator.CRAFTER_TYPES[root_machine.type] then
            machine = root_machine
            speed = opts.root_machine_speed or (root_machine.get_crafting_speed() or 0)
            prod = opts.root_productivity or 0
        else
            local machine_prod, mhint
            machine, speed, machine_prod, mhint = calculator.pick_crafter(recipe, tech)
            if not machine and tech and mhint and expand then
                pending = pending or lock_info("machine", recipe, mhint)
                machine, speed, machine_prod = calculator.pick_crafter(recipe, nil)
            end
            if not machine then
                if tech and mhint then
                    lock(p, "machine", recipe, mhint)
                else
                    p.note = "no crafter for " .. recipe.name
                end
                on_stack[name] = nil
                return
            end
            local research_prod = 0
            if tech and machine.type ~= "character" then research_prod = tech.recipe_prod[recipe.name] or 0 end
            prod = calculator.clamp_productivity(recipe, machine_prod + research_prod)
        end

        local out = recipe.get_product_amount(idx, prod)
        if out <= 0 or recipe.energy <= 0 or speed <= 0 then
            p.note = "recipe " .. recipe.name .. " yields nothing usable"
            on_stack[name] = nil
            return
        end

        p.kind = pending and "locked" or "manufactured"
        p.lock = pending
        p.op = {
            recipe = recipe.name, machine = machine.name, speed = speed, productivity = prod,
            cycle_time = recipe.energy / speed,
            output_per_cycle = out,
            rate_per_machine = out * speed / recipe.energy,
            byproducts = {},
        }
        for i, pr in pairs(recipe.products) do
            if pr.name ~= name then
                local a = recipe.get_product_amount(i, prod)
                if a > 0 then p.op.byproducts[#p.op.byproducts + 1] = { name = pr.name, per_unit = a / out } end
            end
        end
        for _, ing in pairs(recipe.ingredients) do
            link(p, ing.name, ing.amount / out)
        end
        on_stack[name] = nil
    end

    visit(top, true)

    -- Low-level codes + topological order (Kahn) over the non-cycle edges.
    local indeg = {}
    for name, p in pairs(parts) do indeg[name] = #p.parents end
    local topo, queue, head = {}, { top }, 1
    while queue[head] do
        local name = queue[head]
        head = head + 1
        topo[#topo + 1] = name
        local p = parts[name]
        for _, e in ipairs(p.children) do
            if not e.cycle then
                local c = parts[e.child]
                if p.llc + 1 > c.llc then c.llc = p.llc + 1 end
                indeg[e.child] = indeg[e.child] - 1
                if indeg[e.child] == 0 then queue[#queue + 1] = e.child end
            end
        end
    end
    s.topo = topo
    local depth = 0
    for _, p in pairs(parts) do if p.llc > depth then depth = p.llc end end
    s.depth = depth
    return s
end

-- ───── explosion (requirements for a demand) ─────

function M.explode(s, demand)
    local req, external = { [s.top] = demand }, {}
    for _, name in ipairs(s.topo) do
        local q = req[name] or 0
        for _, e in ipairs(s.parts[name].children) do
            local add = q * e.qty_per
            if e.cycle then
                external[e.child] = (external[e.child] or 0) + add
            else
                req[e.child] = (req[e.child] or 0) + add
            end
        end
    end

    local machines, part_machines, raws, byproducts, locked = {}, {}, {}, {}, {}
    for name, q in pairs(req) do
        local p = s.parts[name]
        if p.kind == "manufactured" or p.kind == "mined" then
            local op = p.op
            if op.rate_per_machine > 0 then
                local m = q / op.rate_per_machine
                machines[op.machine] = (machines[op.machine] or 0) + m
                part_machines[name] = m
            end
            if p.kind == "mined" then raws[name] = (raws[name] or 0) + q end
            for _, bp in ipairs(op.byproducts) do
                byproducts[bp.name] = (byproducts[bp.name] or 0) + q * bp.per_unit
            end
        elseif p.kind == "locked" then
            locked[name] = { rate = q, reason = p.lock.reason, recipe = p.lock.recipe, machine = p.lock.machine }
            local op = p.op            -- expanded (expand_locked): what it will take once researched
            if op and op.rate_per_machine > 0 then
                local m = q / op.rate_per_machine
                machines[op.machine] = (machines[op.machine] or 0) + m
                part_machines[name] = m
                for _, bp in ipairs(op.byproducts) do
                    byproducts[bp.name] = (byproducts[bp.name] or 0) + q * bp.per_unit
                end
                if op.resource then raws[name] = (raws[name] or 0) + q end
            end
        else
            raws[name] = (raws[name] or 0) + q
        end
    end
    -- Demand on a loop-closing edge has to come from outside the structure.
    for name, q in pairs(external) do raws[name] = (raws[name] or 0) + q end

    -- Bill of inputs: everything that has to enter the structure from outside.
    local inputs = {}
    for name, q in pairs(raws) do inputs[name] = q end
    for name, l in pairs(locked) do
        -- a dead-end locked part must come from outside; an expanded one is made from its children
        if #s.parts[name].children == 0 and not s.parts[name].op then
            inputs[name] = (inputs[name] or 0) + l.rate
        end
    end

    return {
        requirements = req, machines = machines, part_machines = part_machines, raws = raws,
        byproducts = byproducts, locked = locked, external = external, inputs = inputs,
    }
end

-- ───── ratios ─────

-- Best rational approximation n/d of x >= 0 with d <= max_den, from continued-
-- fraction convergents. Mirrored exactly in src/factorio_hud/bom.py.
local function to_fraction(x, max_den)
    local h_prev, h, k_prev, k = 0, 1, 1, 0
    local v = x
    for _ = 1, 64 do
        local a = math.floor(v)
        local h_next, k_next = a * h + h_prev, a * k + k_prev
        if k_next > max_den then break end
        h_prev, h, k_prev, k = h, h_next, k, k_next
        local frac = v - a
        if math.abs(x - h / k) <= 1e-9 * math.max(1, x) or frac < 1e-12 then break end
        v = 1 / frac
    end
    if k == 0 or math.abs(x - h / k) > 1e-6 * math.max(1, x) then return nil end
    return h, k
end
M.to_fraction = to_fraction

local function gcd(a, b)
    while b ~= 0 do a, b = b, a % b end
    return a
end

-- Smallest output rate at which every production step runs a whole number of
-- machines. With machines-per-1/s m_i = n_i/d_i (lowest terms) the answer is
-- lcm(d_i) / gcd(n_i). Hand-crafting steps are skipped; mining steps only with
-- opts.include_mined. Returns nil (plus the offending part) when some step has
-- no fraction with denominator <= opts.max_den (default 1000) or it gets huge.
function M.perfect_ratio(s, opts)
    opts = opts or {}
    local max_den = opts.max_den or 1000
    local x = M.explode(s, 1)
    local steps, L, G = {}, 1, 0
    for _, name in ipairs(s.topo) do
        local p = s.parts[name]
        local m = x.part_machines[name]
        if m and m > 1e-12 and p.op.machine ~= "character"
            and (p.kind == "manufactured" or (opts.include_mined and p.kind == "mined")) then
            local n, d = to_fraction(m, max_den)
            if not n or n == 0 then return nil, name end
            steps[#steps + 1] = { part = name, machine = p.op.machine, n = n, d = d }
            L = L / gcd(L, d) * d
            G = gcd(G, n)
            if L > 1e9 then return nil, name end
        end
    end
    if #steps == 0 or G == 0 then return nil end
    local machines, machine_of = {}, {}
    for _, st in ipairs(steps) do
        machines[st.part] = (L / st.d) * (st.n / G)
        machine_of[st.part] = st.machine
    end
    return { demand = L / G, demand_num = L, demand_den = G, machines = machines, machine_of = machine_of }
end

-- Bill of inputs -> output: the highest rate of the top item the given supplies
-- support, and which input runs out first. Inputs missing from `supplies` are
-- treated as unlimited and listed in `unconstrained`.
function M.output_from_inputs(s, supplies)
    local per_unit = M.explode(s, 1).inputs
    local rate, bottleneck, per_input, unconstrained = nil, nil, {}, {}
    for name, u in pairs(per_unit) do
        if u > 0 then
            local have = supplies[name]
            if have then
                local r = have / u
                per_input[name] = r
                if rate == nil or r < rate or (r == rate and name < bottleneck) then
                    rate, bottleneck = r, name
                end
            else
                unconstrained[#unconstrained + 1] = name
            end
        end
    end
    table.sort(unconstrained)
    return { rate = rate, bottleneck = bottleneck, per_input = per_input, unconstrained = unconstrained }
end

-- ───── views ─────

function M.where_used(s, name)
    local p = s.parts[name]
    if not p then return {} end
    local list = {}
    for _, u in ipairs(p.parents) do list[#list + 1] = { parent = u.parent, qty_per = u.qty_per } end
    return list
end

-- Indented (multi-level) BOM from the top. ext_qty = units per 1 unit of top along
-- that path. A shared part is fully expanded the first time and marked
-- repeat = true (children omitted) after that, like "see above" on a printed BOM.
-- `collapsed` (optional set of part names) stops expansion below those parts;
-- their rows get collapsed = true.
function M.indented(s, max_rows, collapsed)
    max_rows = max_rows or 500
    local rows, expanded = {}, {}
    local function walk(name, depth, qty_per, ext, cycle)
        if #rows >= max_rows then return end
        local p = s.parts[name]
        local row = { depth = depth, name = name, kind = p.kind, qty_per = qty_per, ext_qty = ext,
                      shared = #p.parents > 1, cycle = cycle or nil, has_children = #p.children > 0 }
        rows[#rows + 1] = row
        if cycle then return end
        if expanded[name] then
            if #p.children > 0 then row["repeat"] = true end
            return
        end
        if collapsed and collapsed[name] and #p.children > 0 then
            row.collapsed = true
            return
        end
        expanded[name] = true
        for _, e in ipairs(p.children) do
            walk(e.child, depth + 1, e.qty_per, ext * e.qty_per, e.cycle)
        end
    end
    walk(s.top, 0, 1, 1, false)
    return rows
end

-- ───── export ─────

local function sorted_names(map)
    local names = {}
    for n in pairs(map) do names[#names + 1] = n end
    table.sort(names)
    return names
end

function M.serialize(s, demand)
    local parts = {}
    for _, name in ipairs(s.order) do
        local p = s.parts[name]
        local children = {}
        for _, e in ipairs(p.children) do
            children[#children + 1] = { child = e.child, qty_per = e.qty_per, cycle = e.cycle or false }
        end
        parts[#parts + 1] = {
            name = p.name, type = p.type, kind = p.kind, llc = p.llc,
            op = p.op, lock = p.lock, note = p.note, children = children,
        }
    end
    local out = {
        schema = M.SCHEMA, top = s.top, use_research = s.use_research, planet = s.planet,
        depth = s.depth, cycles = s.cycles, topo = s.topo, parts = parts,
    }
    local function pack(x, d)
        return {
            demand = d, order = sorted_names(x.requirements),
            requirements = x.requirements, machines = x.machines, part_machines = x.part_machines,
            raws = x.raws, byproducts = x.byproducts, locked = x.locked, external = x.external,
            inputs = x.inputs,
        }
    end
    out.ratios = pack(M.explode(s, 1), 1)
    if demand then out.explosion = pack(M.explode(s, demand), demand) end
    out.perfect_ratio = M.perfect_ratio(s)
    return out
end

return M
