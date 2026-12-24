--!strict
-- Usage History: the long view behind the at-a-glance Usage Limits tab. history.mjs reads the logs the
-- agents already wrote into a ledger that is never trimmed; this half runs it and draws the page.

local ui = tern.ui
local SUMMARY = tern.plugin.data .. "/summary.json"
local OPEN_S, IDLE_S = 5 * 60, 60 * 60 -- how often to read new calls: page open, page closed

local PROVIDERS = {
	{ id = "claude", name = "Claude Code", short = "Claude", icon = "provider-anthropic" },
	{ id = "codex", name = "Codex", short = "Codex", icon = "provider-openai" },
	{ id = "antigravity", name = "Antigravity", short = "Antigravity", icon = "provider-google" },
	{ id = "omp", name = "OMP", short = "OMP", icon = "app-omp" },
}
local STACK = { "codex", "claude", "antigravity", "omp" } -- bottom to top; history.css colours them in this order
local RANGES = { { "24h", "24h" }, { "7d", "7d" }, { "30d", "30d" }, { "90d", "90d" }, { "1y", "1y" }, { "all", "All" } }
local TOP = 10
local NARROW = 80 -- columns; a phone has about 43

local by_id: { [string]: any } = {}
for _, p in PROVIDERS do
	by_id[p.id] = p
end

local pages: { [any]: any } = {}
local doc: any = nil
local busy, failed, last_run = false, nil :: string?, 0

-- Text -----------------------------------------------------------------------

local function commas(s: string): string
	local n
	repeat
		s, n = string.gsub(s, "^(%d+)(%d%d%d)", "%1,%2")
	until n == 0
	return s
end

local function usd(v: number): string
	if v > 0 and v < 0.01 then
		return "<$0.01"
	end
	return "$" .. commas(string.format("%.2f", v))
end

-- 1.90B, 523M, 46.9M, 812k: three figures at most.
local function short(n: number): string
	for _, u in { { 1e9, "B" }, { 1e6, "M" }, { 1e3, "k" } } do
		if n >= u[1] :: number * 0.9995 then
			local v = n / (u[1] :: number)
			return string.format(if v < 9.995 then "%.2f" elseif v < 99.95 then "%.1f" else "%.0f", v) .. (u[2] :: string)
		end
	end
	return tostring(math.floor(n))
end

local function share(part: number, whole: number): string
	return if whole > 0 then string.format("%.1f%%", 100 * part / whole) else "0%"
end

local function count(n: number, one: string): string
	return commas(tostring(n)) .. " " .. one .. (if n == 1 then "" else "s")
end

local function node(kind: string, props: any, kids: any?): any
	return ui.node(kind, props, kids)
end

local function role(n: any, name: string, key: string?): any
	n.p = n.p or {}
	n.p.role, n.p.key = name, key
	return n
end

-- A picture history.mjs drew, sent once per change. Narrow pages use these because the phone app
-- ignores this plugin's style sheet and an older one can't stack bars. Rows there use layout props only.
local function picture(s: any, name: string, alt: string, w: number, h: number): any
	local seen = s.blobs[name]
	if not seen or seen.at ~= doc.updated then
		local ok, id = pcall(function()
			return s.cx:blob(tern.fs.read(tern.plugin.data .. "/pictures/" .. name .. ".png", 256 * 1024), "image/png")
		end)
		seen = { at = doc.updated, id = if ok then id else nil }
		s.blobs[name] = seen
	end
	return node("image", { key = name, blob = seen.id, alt = alt, w = w, h = h })
end

local function dot(s: any, name: string): any
	return picture(s, "dot-" .. name, "", 9, 9)
end

-- Name and detail on the left, amounts on the right edge.
local function pair(key: string, icon: string, title: string, detail: any, main: string, side: string): any
	return role(node("row", { gap = "md", justify = "between" }, {
		node("row", { gap = "md", grow = 1, shrink = 1 }, {
			node("icon", { name = icon }),
			node("col", { gap = "none", shrink = 1 }, { ui.text(ui.span(title, "strong")), detail }),
		}),
		node("col", { gap = "none", align = "end", shrink = 0 }, { ui.text(ui.span(main, "strong")), ui.text(ui.span(side, "muted")) }),
	}), "history-row", key)
end

local function segmented(key: string, items: { any }, active: string): any
	return node("tabs", { key = key, variant = "segmented", items = items, active = active })
end

-- Data -----------------------------------------------------------------------

local function load()
	local ok, d = pcall(function()
		return tern.json.decode(tern.fs.read(SUMMARY, 4 * 1024 * 1024))
	end)
	if ok and type(d) == "table" and d.version == 1 and type(d.ranges) == "table" then
		doc = d
	end
end

local function render()
	for _, page in pages do
		pcall(function() page.cx:render() end)
	end
end

local function scan()
	if busy then
		return
	end
	busy, last_run = true, os.time()
	local ok, why = pcall(tern.process.run, { "node", "--no-warnings", tern.plugin.dir .. "/history.mjs", tern.plugin.data },
		{ cwd = tern.plugin.data, timeout_ms = 10 * 60 * 1000 }, function(r)
			busy = false
			if r.status == 0 then
				failed = nil
				load()
			else
				failed = string.sub(string.match(r.stderr or "", "[^\r\n]+") or "The scan stopped early", 1, 200)
				tern.log.warn("history", failed)
			end
			render()
		end)
	if not ok then
		busy, failed = false, string.sub(tostring(why), 1, 200)
	end
	render()
end

-- Page -----------------------------------------------------------------------

local function provider_row(s: any, p: any, g: any, metric: string, whole: number): any
	local info = by_id[p]
	local main, side = usd(g.usd), short(g.tokens) .. " tokens"
	if metric == "tokens" then
		main, side = side, main
	end
	local about = ui.text(ui.span(share(g[metric], whole) .. " · " .. count(g.sessions, "session"), "muted"))
	return pair(p, info.icon, info.name, if s.narrow then ui.row({ dot(s, p), about }) else role(about, "history-dot-" .. p), main, side)
end

local function chart(s: any, r: any, picked: { any }, metric: string, who: string): (any, string?)
	local bars, unit = if metric == "usd" then "barUsd" else "barTokens", if metric == "usd" then usd else short
	local series = {}
	for _, id in (if who == "all" then STACK else { who }) do
		local values: { any } = {}
		local g
		for _, x in picked do
			if x.id == id then g = x end
		end
		for i in r.bars do
			values[i] = if g then g[bars][i] else 0
		end
		table.insert(series, { label = by_id[id].short, values = values })
	end
	local last, best, sum = 1, 0, 0
	for i in r.bars do
		sum = 0
		for _, s in series do sum += s.values[i] end
		if sum > best then last, best = i, sum end
	end
	local labels = {}
	for i, l in r.bars do labels[i] = l end
	local peak = if best > 0 then "Peak " .. unit(best) .. " · " .. r.bars[last] else nil
	local even = s.shape == "share" and who == "all"
	if even then
		peak = "Each bar is 100% of that " .. (if s.range == "24h" then "hour" elseif #r.bars > 1 and string.find(r.bars[#r.bars], "–", 1, true) then "week" else "day") .. "'s " .. (if metric == "usd" then "cost" else "tokens")
		for i in r.bars do
			sum = 0
			for _, x in series do sum += x.values[i] end
			for _, x in series do x.values[i] = if sum > 0 then math.floor(1000 * x.values[i] / sum + 0.5) / 10 else 0 end
		end
	end
	if s.narrow then
		return picture(s, s.range .. "-" .. who .. "-" .. metric .. (if even then "-share" else ""), "Usage over time. " .. (peak or ""), 1080, 480), peak
	end
	return role(node("chart", {
		kind = "bars", stacked = true, size = "lg", labels = labels, unit = if even then "%" elseif metric == "usd" then "$" else nil, max = if even then 100 else nil, series = series,
	}), if who == "all" then "history-chart" else "history-chart-" .. who, "chart"), peak
end

local function content(s: any): { any }
	local r = doc.ranges[s.range]
	local metric = s.metric
	local picked: { any } = {}
	for _, g in r.providers do
		if s.who == "all" or s.who == g.id then
			table.insert(picked, g)
		end
	end
	if #picked == 0 then
		return { node("empty", { key = "none", icon = "chart", title = "Nothing used in this time",
			text = "Pick a longer range or another app." }) }
	end
	local t = { usd = 0, tokens = 0, input = 0, cached = 0, written = 0, output = 0, reasoning = 0, saved = 0, calls = 0, unpriced = 0, sessions = 0 }
	local parts, days, active, models = { 0, 0, 0, 0 }, {}, 0, {}
	for _, g in picked do
		for k in t do
			t[k] += g[k]
		end
		for i, v in g.parts do
			parts[i] += v
		end
		for _, d in g.days do
			if not days[d] then
				days[d] = true
				active += 1
			end
		end
		for _, m in g.models do
			table.insert(models, { m = m, p = g.id })
		end
	end
	local order = table.clone(picked)
	table.sort(order, function(a, b) return a[metric] > b[metric] end)
	table.sort(models, function(a, b)
		if a.m[metric] ~= b.m[metric] then return a.m[metric] > b.m[metric] end
		return a.m.tokens > b.m.tokens
	end)

	local plot, peak = chart(s, r, picked, metric, s.who)
	local total = if metric == "usd" then usd(t.usd) else short(t.tokens) .. " tokens"
	local about = count(t.sessions, "session") .. " · " .. (if metric == "usd" then "API estimate, not your bill" else count(t.calls, "model call"))
	-- One app alone would always be 100%, so the choice shows for all apps only.
	local shape = if s.who == "all" then segmented("shape", { { id = "amount", label = "Amount" }, { id = "share", label = "Share %" } }, s.shape) else nil
	local spend: { any } = if s.narrow
		then {
			ui.stats({ { label = r.from .. " – " .. r.to, value = total, sub = about } }),
			node("row", { key = "shapes" }, { shape }),
			plot,
			node("row", { key = "ends", justify = "between" }, { ui.text(ui.span(r.from, "muted")), ui.text(ui.span(r.to, "muted")) }),
		}
		else {
			role(ui.text(ui.span(total, "strong")), "history-total", "total"),
			node("row", { key = "about", justify = "between" }, { ui.text(ui.span(about, "muted")), shape }),
			plot,
		}
	if peak then
		table.insert(spend, ui.text(ui.span(peak, "muted")))
	end
	for _, g in order do
		table.insert(spend, provider_row(s, g.id, g, metric, t[metric]))
	end

	local out = {
		ui.card(if s.narrow then (if metric == "usd" then "Cost" else "Tokens") else r.from .. " – " .. r.to, spend, { key = "spend" }),
		ui.stats({
			{ label = "Processed tokens", value = short(t.tokens), sub = if s.range == "24h" then count(t.calls, "model call") else short(t.tokens / math.max(1, active)) .. " per active day" },
			{ label = "Cache savings", value = usd(t.saved), sub = if t.usd > 0 then string.format("%.1fx the cost", t.saved / t.usd) else nil },
			{ label = "Cached input", value = short(t.cached), sub = share(t.cached, t.cached + t.input) .. " of input" },
			{ label = "Uncached input", value = short(t.input), sub = short(t.written) .. " written to cache" },
			{ label = "Output", value = short(t.output), sub = "incl. " .. short(t.reasoning) .. " reasoning" },
			{ label = "Unpriced", value = share(t.unpriced, t.calls), sub = "of calls, not in cost" },
		}),
	}

	local split = parts[1] + parts[2] + parts[3] + parts[4]
	if split > 0 then
		local tokens, names, legend, bar = { "muted", "dim", "accent", "strong" }, { "Input", "Cache read", "Cache write", "Output" }, {}, {}
		for i, v in parts do
			table.insert(bar, { value = v / split, token = tokens[i], label = names[i] })
			local label = ui.text({ ui.span(names[i] .. " ", "muted"), ui.span(usd(v), "strong") })
			table.insert(legend, if s.narrow then ui.row({ dot(s, "part-" .. i), label }) else role(label, "history-part-" .. i, names[i]))
		end
		table.insert(out, ui.card("Cost by type", {
			if s.narrow then picture(s, s.range .. "-" .. s.who .. "-split", "Cost by type", 1080, 24)
				else role(node("meter", { parts = bar, size = "md" }), "history-split", "split"),
			role(node("row", { gap = "lg", wrap = true }, legend), "history-legend", "legend"),
		}, { key = "types" }))
	end

	local list: { any } = {}
	for i, x in models do
		if i > TOP and not s.full then
			break
		end
		local m = x.m
		local cost = if m.unpriced == m.calls then "No price" else usd(m.usd)
		local tok = short(m.tokens) .. " tokens"
		table.insert(list, pair(x.p .. "/" .. m.model, by_id[x.p].icon, m.model,
			ui.text(ui.span(share(m[metric], t[metric]) .. " · " .. by_id[x.p].name, "muted")),
			if metric == "usd" then cost else tok, if metric == "usd" then tok else cost))
	end
	if #models > TOP then
		table.insert(list, ui.button(if s.full then "Show top " .. TOP else "Show all " .. #models, { key = "full", variant = "quiet", actions = { click = "full" } }))
	end
	table.insert(out, ui.card("By model", list, { key = "models" }))
	return out
end

local function view(s: any): any
	s.narrow = s.cx.cols < NARROW
	local who = { { id = "all", label = "All" } }
	for _, p in PROVIDERS do
		table.insert(who, { id = p.id, label = p.short })
	end
	local ranges = {}
	for _, r in RANGES do
		table.insert(ranges, { id = r[1], label = r[2] })
	end
	local status = if busy then (if doc then "Reading new calls…" else "Reading your logs, about a minute the first time…")
		elseif doc then "Since " .. doc.since .. " · updated " .. os.date("%H:%M", doc.updated) else ""
	local buttons = role(ui.row({
		ui.button("Limits", { key = "limits", icon = "gauge", title = "Open Usage Limits", actions = { click = "limits" } }),
		ui.button("Refresh", { key = "refresh", icon = "repeat", keys = if s.narrow then nil else { "r" }, busy = busy, actions = { click = "refresh" } }),
	}), "history-bar", "buttons")
	local metric = segmented("metric", { { id = "usd", label = "Cost" }, { id = "tokens", label = "Tokens" } }, s.metric)
	local range, apps = segmented("range", ranges, s.range), segmented("who", who, s.who)
	-- The phone's title bar already names the page.
	local kids: { any } = if s.narrow
		then {
			ui.text(ui.span(status, "muted")),
			node("row", { key = "head", gap = "sm", justify = "between" }, { metric, buttons }),
			node("row", { key = "ranges" }, { range }),
			node("row", { key = "apps" }, { apps }),
		}
		else {
			role(ui.row({ ui.text({ ui.span("Usage History", "title"), ui.span("   " .. status, "muted") }), buttons }), "history-head", "head"),
			role(ui.row({ metric, range, apps }), "history-bar", "filters"),
		}
	if failed then
		table.insert(kids, ui.card("Couldn't read new calls", { ui.text(failed) }, { key = "failed", tone = "error" }))
	end
	if doc then
		for _, n in content(s) do
			table.insert(kids, n)
		end
		if (doc.skipped or 0) > 0 then
			table.insert(kids, ui.text(ui.span(count(doc.skipped, "log") .. " couldn't be read this time and will be tried again.", "warning")))
		end
	elseif not failed then
		table.insert(kids, node("skeleton", { key = "wait", shape = "card" }))
	end
	return { main = ui.col(kids) }
end

local function saved(): any
	local ok, v = pcall(tern.kv.get, "view")
	v = if ok and type(v) == "table" then v else {}
	return {
		metric = if v.metric == "tokens" then "tokens" else "usd",
		shape = if v.shape == "share" then "share" else "amount",
		range = if type(v.range) == "string" then v.range else "90d",
		who = if by_id[v.who] then v.who else "all",
	}
end

tern.block.define("usage", {
	font = "sans",
	title = function() return "btop" end, -- For the icon; the sessions plugin names the tab.
	init = function(cx)
		local s = saved()
		s.cx, s.blobs = cx, {}
		pages[cx.pane] = s
		load()
		if os.time() - last_run > 60 then
			scan()
		end
		return s
	end,
	unmount = function(s, cx)
		if pages[cx.pane] == s then
			pages[cx.pane] = nil
		end
	end,
	view = view,
	key = function(_s, key)
		if key.ctrl or key.alt or key.meta or (key.text or key.name) ~= "r" then
			return false
		end
		scan()
		return true
	end,
	event = function(s, ev, cx)
		if ev.ev == "select" then
			if ev.item == "usd" or ev.item == "tokens" then
				s.metric = ev.item
			elseif ev.item == "amount" or ev.item == "share" then
				s.shape = ev.item
			elseif ev.item == "all" then
				-- Both strips have an "All"; the strip's node id says which one.
				if string.find(tostring(ev.id), "who", 1, true) then s.who = "all" else s.range = "all" end
			elseif by_id[ev.item] then
				s.who = ev.item
			else
				s.range = ev.item
			end
			s.full = false
			pcall(tern.kv.set, "view", { metric = s.metric, shape = s.shape, range = s.range, who = s.who })
		elseif ev.ev ~= "action" then
			return
		elseif ev.act == "refresh" then
			scan()
		elseif ev.act == "full" then
			s.full = not s.full
		elseif ev.act == "limits" then
			if not pcall(tern.fs.write, tern.plugin.data .. "/../quota/open-usage", tostring(os.time())) then
				cx:toast("error", "Link the AI Quota plugin to see limits")
			end
		end
		cx:render()
	end,
})

-- Keep reading while the page is closed too: Claude Code deletes its logs after 30 days, so the
-- ledger has to see each one before then.
load()
local function tick()
	if os.time() - last_run >= (if next(pages) then OPEN_S else IDLE_S) then
		scan()
	end
	tern.timer(60 * 1000, tick)
end
tern.timer(20 * 1000, tick)
