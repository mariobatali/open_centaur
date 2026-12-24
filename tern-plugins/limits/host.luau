--!strict
-- AI Quota: one widget each for omp pass (Stencil), Claude, Codex and Antigravity.
--
-- Subscription safety: numbers come only from the vendors' own CLIs or from
-- logs they already wrote. Quota polls don't read credentials or call vendor APIs.
--   omp pass     omp usage --provider stencil --json
--   Claude       claude -p "/usage"   (answered locally: 0 turns, 0 tokens)
--   Codex        ~/.codex rollout logs, via codex_limits.mjs
--   Antigravity  agy usage --json
--
-- This is the host half, so one poller serves every window.

type Window = { label: string, used: number, resets: number?, resets_text: string? }
type Reading = { at: number, windows: { Window } }
type Provider = {
	id: string,
	name: string,
	icon: string,
	argv: { string },
	source: string,
	parse: (stdout: string) -> (Reading?, string?),
	reading: Reading?,
	err: string?,
	busy: boolean,
	halted: boolean,
	tried: number, -- when it was last asked, whether or not it answered
}

local POLL_S = 5 * 60
local TIMEOUT_MS = 60 * 1000
local WARN, BAD = 0.75, 0.9

-- Time -----------------------------------------------------------------------

local MONTHS = { Jan = 1, Feb = 2, Mar = 3, Apr = 4, May = 5, Jun = 6, Jul = 7, Aug = 8, Sep = 9, Oct = 10, Nov = 11, Dec = 12 }

-- "2026-12-12T23:22:58Z" -> epoch. Tern's os.time reads a table as local time.
local function from_iso(s: string?): number?
	local y, mo, d, h, mi, sec = string.match(s or "", "^(%d+)-(%d+)-(%d+)T(%d+):(%d+):(%d+)")
	if not y then
		return nil
	end
	local as_local = os.time({ year = tonumber(y), month = tonumber(mo), day = tonumber(d), hour = tonumber(h), min = tonumber(mi), sec = tonumber(sec), isdst = false } :: any)
	local utc = os.date("!*t", as_local) :: any
	utc.isdst = false
	return as_local + (as_local - os.time(utc))
end

-- "Dec 12, 2:20pm" -> epoch. Claude prints this machine's zone and no year.
local function from_claude(s: string): number?
	local mon, day, h, rest, half = string.match(s, "^(%a%a%a) (%d+),? a?t? ?(%d+)(:?%d*)([ap]m)")
	if not mon or not MONTHS[mon] then
		return nil
	end
	local now = os.time()
	local hour = (tonumber(h) :: number) % 12 + (if half == "pm" then 12 else 0)
	local t = os.date("*t", now) :: any
	local at = { year = t.year, month = MONTHS[mon], day = tonumber(day), hour = hour, min = tonumber(string.sub(rest, 2)) or 0, sec = 0 } :: any
	local epoch = os.time(at)
	if epoch < now - 180 * 86400 then -- "Jan 2" read in December
		at.year += 1
		epoch = os.time(at)
	end
	return epoch
end

local function span(seconds: number): string
	local m = math.max(0, seconds) // 60
	if m < 1 then
		return "<1m"
	elseif m < 60 then
		return `{m}m`
	elseif m < 1440 then
		return `{m // 60}h {m % 60}m`
	end
	return `{m // 1440}d {m % 1440 // 60}h`
end

-- "4:32 PM", with the weekday when it isn't within a day.
local function clock(epoch: number): string
	local far = epoch - os.time() > 86400
	local s = os.date(if far then "%a %I:%M %p" else "%I:%M %p", epoch) :: string
	return (string.gsub(string.gsub(s, "^0", ""), " 0", " "))
end

-- Parsers --------------------------------------------------------------------

local function first_line(s: string): string
	return string.sub(string.match(s, "[^\r\n]+") or "no output", 1, 160)
end

local claude: Provider

local function parse_claude(stdout: string): (Reading?, string?)
	local doc = tern.json.decode(stdout)
	if doc.local_command ~= "usage" then
		-- A Claude that stopped answering /usage itself would spend quota on
		-- every poll. Stop until the user presses Refresh.
		claude.halted = true
		return nil, "/usage wasn't answered locally; polling stopped"
	end
	local windows: { Window } = {}
	for line in string.gmatch(doc.result or "", "[^\r\n]+") do
		local what, pct, tail = string.match(line, "^Current (.-): ([%d%.]+)%% used(.*)$")
		if what then
			local model = string.match(what, "^week %((.+)%)$")
			local label = if what == "session" then "5h" elseif model == nil or model == "all models" then "7d" else `7d {model}`
			local when = string.match(tail, "resets (.+)$")
			when = when and string.gsub(when, "%s*%b()%s*$", "")
			table.insert(windows, {
				label = label,
				used = (tonumber(pct) or 0) / 100,
				resets = when and from_claude(when),
				resets_text = when,
			})
		end
	end
	if #windows == 0 then
		return nil, first_line(doc.result or "")
	end
	return { at = os.time(), windows = windows }, nil
end

local function parse_codex(stdout: string): (Reading?, string?)
	local r = tern.json.decode(stdout).reading
	if r == nil then
		return nil, "No limits in Codex's logs from the last 8 days"
	end
	local windows: { Window } = {}
	for _, w in r.windows do
		local mins = w.window_minutes or 0
		local label = if mins >= 1440 then `{mins // 1440}d` else `{mins // 60}h`
		table.insert(windows, { label = label, used = w.used_percent / 100, resets = w.resets_at })
	end
	return { at = r.at, windows = windows }, nil
end

local function parse_agy(stdout: string): (Reading?, string?)
	local doc = tern.json.decode(stdout)
	local data = doc.command and doc.command.data
	local windows: { Window } = {}
	for _, group in (data and data.groups) or {} do
		local gemini = string.find(group.name, "Gemini", 1, true) ~= nil
		for _, key in { "5h", "weekly" } do
			for _, b in group.buckets or {} do
				-- agy leaves remaining_fraction out when it doesn't know.
				if b.window == key and b.remaining_fraction then
					local label = if key == "5h" then "5h" else "7d"
					table.insert(windows, {
						label = if gemini then label else `Claude/GPT {label}`,
						used = 1 - b.remaining_fraction,
						resets = from_iso(b.reset_time),
					})
				end
			end
		end
	end
	if #windows == 0 then
		return nil, "agy reported no metered limits"
	end
	return { at = os.time(), windows = windows }, nil
end

local function parse_stencil(stdout: string): (Reading?, string?)
	local doc = tern.json.decode(stdout)
	local rep = nil
	for _, r in doc.reports or {} do
		if r.provider == "stencil" then
			rep = r
			break
		end
	end
	if rep == nil then
		return nil, "No Stencil (omp pass) account found"
	end
	local windows: { Window } = {}
	for _, lim in rep.limits or {} do
		local wid = (lim.window and lim.window.id) or (lim.scope and lim.scope.windowId) or lim.id
		local label = if wid == "5h" then "5h" elseif wid == "7d" then "7d" else tostring(wid)
		local used = if lim.amount and lim.amount.usedFraction ~= nil then lim.amount.usedFraction else ((lim.amount and lim.amount.used) or 0) / 100
		local resets_ms = lim.window and lim.window.resetsAt
		table.insert(windows, {
			label = label,
			used = used,
			resets = if resets_ms then math.floor(resets_ms / 1000) else nil,
		})
	end
	if #windows == 0 then
		return nil, "omp usage reported no stencil windows"
	end
	local at_ms = rep.fetchedAt or doc.generatedAt
	return { at = if at_ms then math.floor(at_ms / 1000) else os.time(), windows = windows }, nil
end

-- Providers ------------------------------------------------------------------

local function provider(id: string, name: string, icon: string, source: string, argv: { string }, parse: any): Provider
	return { id = id, name = name, icon = icon, argv = argv, parse = parse, source = source, busy = false, halted = false, tried = 0 }
end

-- Claude's installer puts it in ~/.local/bin, which a daemon started before the
-- install (or from a desktop launcher) doesn't have on its PATH.
local function claude_exe(): string
	local home = tern.getenv("USERPROFILE") or tern.getenv("HOME") or ""
	local exe = home .. "/.local/bin/claude" .. (if tern.runtime.os == "windows" then ".exe" else "")
	return if tern.fs.exists(exe) then exe else "claude"
end

claude = provider("claude", "Claude", "provider-anthropic", "claude /usage", {
	claude_exe(), "-p", "/usage", "--output-format", "json",
	"--no-session-persistence", "--safe-mode", "--tools", "",
	"--max-budget-usd", "0.01", -- a backstop; /usage itself costs nothing
}, parse_claude)

local function agy_argv(): { string }
	if tern.runtime.os == "windows" then
		local script = string.gsub(tern.plugin.dir .. "/agy_usage.ps1", "/", "\\")
		return { "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script }
	end
	return { "agy", "--settings", '{"modelProvider":""}', "usage", "--json" }
end

local providers: { Provider } = {
	provider("stencil", "omp pass", "gauge", "omp usage (stencil)", { "omp", "usage", "--provider", "stencil", "--json" }, parse_stencil),
	claude,
	provider("codex", "Codex", "provider-openai", "logs, as Codex runs", { "node", tern.plugin.dir .. "/codex_limits.mjs" }, parse_codex),
	-- settings.json here says modelProvider "gemini" (an API key), which has no
	-- plan quota to report. --settings lasts for this one call and is not saved.
	-- On Windows, agy_usage.ps1 wraps agy in a hidden ConPTY so its internal
	-- console allocation never flashes a Windows Terminal window on screen.
	provider("antigravity", "Antigravity", "provider-google", "agy usage", agy_argv(), parse_agy),
}

local ui = tern.ui
-- pane -> state object; a pane id survives Restart, so callbacks check identity.
local running = {}

local function with(node, props)
	local p = node.p or {}
	for k, v in props do
		p[k] = v
	end
	node.p = p
	return node
end

local function alive(state): boolean
	if running[state.cx.pane] ~= state then
		return false
	end
	for _, p in tern.pane.list() do
		if p.pane == state.cx.pane then
			return true
		end
	end
	running[state.cx.pane] = nil
	return false
end

local function usage_open(): boolean
	for _, state in running do
		if alive(state) then return true end
	end
	return false
end

local function render_all()
	local list = {}
	for _, st in running do
		table.insert(list, st)
	end
	for _, st in list do
		if alive(st) then
			pcall(function()
				st.cx:render()
			end)
		end
	end
	pcall(tern.chrome.refresh)
end

local function ago(t: number?): string
	if not t then
		return ""
	end
	local s = math.max(0, os.time() - t)
	if s < 60 then
		return s .. "s"
	elseif s < 3600 then
		return s // 60 .. "m"
	elseif s < 86400 then
		return s // 3600 .. "h"
	end
	return s // 86400 .. "d"
end

local function clip(s: string?, n: number): string
	if not s or s == "" then
		return ""
	end
	if #s <= n then
		return s
	end
	-- Cut on a UTF-8 boundary: back up past continuation bytes (0x80-0xBF).
	local cut = n
	while cut > 0 do
		local b = string.byte(s, cut + 1)
		if not b or b < 0x80 or b >= 0xC0 then
			break
		end
		cut -= 1
	end
	return string.sub(s, 1, cut) .. "…"
end


-- Polling --------------------------------------------------------------------

local function settle(p: Provider, reading: Reading?, err: string?)
	p.busy = false
	p.err = err
	if reading then
		p.reading = reading
		tern.kv.set(p.id, { polled = os.time(), reading = reading })
	end
	render_all()
end

local function poll(p: Provider)
	if p.busy then
		return
	end
	p.busy = true
	p.tried = os.time()
	render_all()
	-- Not the plugin folder: Tern reloads the plugin when a file there changes.
	local ok, why = pcall(tern.process.run, p.argv, { cwd = tern.plugin.data, timeout_ms = TIMEOUT_MS }, function(r)
		if r.timed_out then
			return settle(p, nil, "Timed out")
		elseif r.status ~= 0 then
			return settle(p, nil, first_line(if r.stderr ~= "" then r.stderr else r.stdout))
		end
		local parsed, reading, err = pcall(p.parse, r.stdout)
		if not parsed then
			tern.log.warn(p.id, reading)
			return settle(p, nil, "Couldn't read its output")
		end
		settle(p, reading, err)
	end)
	if not ok then
		settle(p, nil, first_line(tostring(why)))
	end
end

-- For polls nobody pressed a button for. A failing provider counts as asked too, or every request
-- from Session Manager would ask it again.
local AUTO_POLL_MIN_S = 60

local function auto_poll(p: Provider)
	if not p.halted and os.time() - p.tried >= AUTO_POLL_MIN_S then
		poll(p)
	end
end

local function keep_polling(p: Provider, delay_s: number)
	tern.timer(delay_s * 1000, function()
		auto_poll(p)
		keep_polling(p, POLL_S)
	end)
end

-- Views ----------------------------------------------------------------------

local function percent(used: number): string
	return `{math.floor(used * 100 + 0.5)}%`
end

-- Figure spaces, as wide as a digit, so the meters line up.
local function pad(s: string): string
	return string.rep("\u{2007}", 5 - #s) .. s
end

local function meter(used: number): string
	local full = math.clamp(math.floor(used * 10 + 0.5), 0, if used < 0.995 then 9 else 10)
	return string.rep("▰", full) .. string.rep("▱", 10 - full)
end

local function tone(used: number): string?
	return if used >= BAD then "error" elseif used >= WARN then "warn" else nil
end

-- Past its reset a window's old number is wrong and the new one is unknown.
local function expired(w: Window): boolean
	return w.resets ~= nil and os.time() >= w.resets
end

-- Two short rows each: the card is narrow and cuts long text off.
local function add_window(card: { any }, w: Window)
	if expired(w) then
		table.insert(card, { label = w.label, text = "no reading since reset", tone = "muted" })
		table.insert(card, { label = "was reset", text = clock(w.resets :: number), tone = "muted" })
		return
	end
	table.insert(card, { label = w.label, text = meter(w.used) .. pad(percent(w.used)), tone = tone(w.used) })
	local when = if w.resets then `{clock(w.resets)} · in {span(w.resets - os.time())}` else w.resets_text
	if when then
		table.insert(card, { label = "resets", text = when, tone = "muted" })
	end
end

local function view(p: Provider): any
	local card, parts, worst = {}, {}, nil :: number?
	local r = p.reading
	if r then
		for _, w in r.windows do
			add_window(card, w)
			if w.label == "5h" or w.label == "7d" then -- the pill: the plan's own two
				local gone = expired(w)
				table.insert(parts, `{w.label} {if gone then "–" else percent(w.used)}`)
				if not gone then
					worst = math.max(worst or 0, w.used)
				end
			end
		end
	end
	if p.err then
		table.insert(card, { label = "Error", text = p.err, tone = "error" })
	end
	table.insert(card, { label = "Source", text = p.source, tone = "muted" })
	local age = if r then `{span(os.time() - r.at)} ago` else "never"
	table.insert(card, {
		id = "refresh",
		label = "Updated",
		text = age,
		tone = "muted",
		actions = {
			{ id = "refresh", label = if p.busy then "Refreshing…" else "Refresh" },
			{ id = "open_usage", label = "Usage Limits" },
		},
	})
	return {
		text = if #parts > 0 then table.concat(parts, " · ") elseif p.busy then "…" else "n/a",
		value = worst,
		tone = if p.err or worst == nil then "muted" else tone(worst),
		card = card,
	}
end

for _, p in providers do
	tern.chrome.widget(p.id, {
		name = `{p.name} quota`,
		description = `{p.name} 5h and 7d limits, with reset times`,
		icon = p.icon,
		styles = { "ring", "bar", "text" },
		render = function()
			return view(p)
		end,
	})
end

-- Machine resources ----------------------------------------------------------

local monitor = string.gsub(tern.plugin.dir .. "/sys_monitor.ps1", "/", "\\")
local function run_monitor(action: string, done: (any, string?) -> ())
	local argv = { "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", monitor, "-Action", action }
	local timeout = if action == "metrics" then 10000 else 15000
	local ok, why = pcall(tern.process.run, argv, { cwd = tern.plugin.data, timeout_ms = timeout }, function(r)
		local parsed, doc = pcall(tern.json.decode, r.stdout)
		if r.timed_out then
			done(nil, "System monitor timed out")
		elseif r.status ~= 0 or not parsed or type(doc) ~= "table" then
			done(nil, first_line(r.stderr ~= "" and r.stderr or "Invalid system monitor response"))
		elseif doc.ok == false then
			done(nil, doc.error or "Command failed")
		else
			done(doc, nil)
		end
	end)
	if not ok then done(nil, first_line(tostring(why))) end
end

local metrics = { data = {} :: any, at = nil :: number?, err = nil :: string?, busy = false, pending = false }
local function poll_metrics()
	if metrics.busy then return end
	metrics.busy = true
	run_monitor("metrics", function(doc, err)
		metrics.busy = false
		metrics.err = err
		if doc then
			metrics.data = doc
			metrics.at = os.time()
		end
		render_all()
		if metrics.pending then
			metrics.pending = false
			if usage_open() then poll_metrics() end
		end
	end)
end

-- Coalesce actions arriving during a sample into one fresh post-action sample.
local function refresh_metrics()
	if not usage_open() then return end
	if metrics.busy then metrics.pending = true else poll_metrics() end
end

local function line(value: string, style: string, key: string)
	return with(ui.text(ui.span(value, style)), { key = key })
end

local function card(title: string, meta: string, body: {any}, key: string)
	return with(ui.card({ ui.span(title, "strong") }, body, {
		icon = "gauge", meta = { ui.span(meta, "muted") },
	}), { key = key })
end

local function bar(key: string, value: number, bad: number)
	return ui.node("meter", { key = key, value = math.clamp(value, 0, 1), size = "md",
		thresholds = { warn = WARN, bad = bad } })
end

local function resources_card()
	local m = metrics.data
	local body = {}
	local function number_text(n: any): string
		return if type(n) == "number" then string.format("%.1f", n) else "—"
	end
	local function resource(label: string, used: any, total: any, memory: boolean, extra: string)
		local value = if memory then number_text(used) .. " / " .. number_text(total) .. " GB" .. extra
			else number_text(used) .. "%"
		table.insert(body, with(ui.text({ ui.span(label, "strong"), ui.span("   " .. value, "muted") }), { key = label }))
		if type(used) == "number" and type(total) == "number" and total > 0 then
			table.insert(body, bar(label .. "-meter", used / total, BAD))
		end
	end
	local cpu_extra = if type(m.cpu_temp_c) == "number" then string.format(" · %.0f°C", m.cpu_temp_c) else ""
	resource("CPU", m.cpu_pct, 100, false, cpu_extra)
	resource("RAM", m.ram_used_gb, m.ram_total_gb, true, "")
	local gpu_parts = {}
	if type(m.gpu_temp_c) == "number" then
		table.insert(gpu_parts, string.format("%.0f°C", m.gpu_temp_c))
	end
	if type(m.gpu_hotspot_c) == "number" then
		table.insert(gpu_parts, string.format("hot %.0f°C", m.gpu_hotspot_c))
	end
	local gpu_extra = if #gpu_parts > 0 then (" · " .. table.concat(gpu_parts, " · ")) else ""
	resource("GPU", m.gpu_pct, 100, false, gpu_extra)
	local vram_parts = {}
	if type(m.shared_gb) == "number" and m.shared_gb >= 0.5 then
		table.insert(vram_parts, string.format("+ %.1fG shared", m.shared_gb))
	end
	if type(m.gpu_mem_temp_c) == "number" then
		table.insert(vram_parts, string.format("%.0f°C", m.gpu_mem_temp_c))
	end
	local shared = if #vram_parts > 0 then (" · " .. table.concat(vram_parts, " · ")) else ""
	resource("VRAM", m.vram_used_gb, m.vram_total_gb, true, shared)
	if metrics.err then table.insert(body, line(metrics.err, "error", "error")) end
	local meta = if metrics.at then "updated " .. ago(metrics.at) .. " ago" else "Checking…"
	if type(m.gpu_name) == "string" then meta = string.gsub(m.gpu_name, "^AMD Radeon ", "") .. " · " .. meta end
	return card("Machine Resources", meta, body, "machine")
end

local function button(label: string, action: string, variant: string, key: string, disabled: boolean)
	return ui.button(label, { key = key, variant = variant, size = "md", disabled = disabled, actions = { click = action } })
end

-- Extra cards ---------------------------------------------------------------
-- Another plugin can add cards to this page, such as controls for a local model. It writes EXTRA_FILE:
--   { at = os.time(), nodes = { tern.ui nodes }, toast = { id, kind, title, detail? }? }
-- and gets a button's action back in EXTRA_ACTION as { act, value }. See README.md.

local EXTRA_FILE = tern.plugin.data .. "/extra.json"
local EXTRA_ACTION = tern.plugin.data .. "/extra-action"
local EXTRA_MAX_AGE_S = 180
local extra = { raw = "", doc = nil :: any, toast = nil :: any }

local function send_extra(act: string, value: string?)
	pcall(tern.fs.write, EXTRA_ACTION, tern.json.encode({ act = act, value = value or "" }))
end

local function extra_nodes(): { any }
	local doc = extra.doc
	return if doc and os.time() - doc.at < EXTRA_MAX_AGE_S then doc.nodes else {}
end

-- Returns whether the cards changed.
local function read_extra(): boolean
	local ok, raw = pcall(tern.fs.read, EXTRA_FILE, 256 * 1024)
	if not ok or raw == extra.raw then
		return false
	end
	local okj, doc = pcall(tern.json.decode, raw)
	if not okj or type(doc) ~= "table" or type(doc.at) ~= "number" or type(doc.nodes) ~= "table" then
		return false -- caught halfway through a write
	end
	local first = extra.raw == ""
	extra.raw, extra.doc = raw, doc
	local toast = doc.toast
	if type(toast) == "table" and toast.id ~= extra.toast then
		extra.toast = toast.id
		if not first then
			for _, state in running do
				pcall(function() state.cx:toast(toast.kind, toast.title, toast.detail) end)
				break
			end
			refresh_metrics() -- the action may have moved memory
		end
	end
	return true
end

local function watch_extra()
	if not usage_open() then
		return
	end
	tern.timer(500, watch_extra)
	if read_extra() then
		render_all()
	end
end

-- Usage ---------------------------------------------------------------------

local function quota_card(p: Provider)
	local body = {}
	local reading = p.reading
	local worst = 0
	if reading then
		for i, w in reading.windows do
			local key = p.id .. i
			if expired(w) then
				table.insert(body, line(w.label .. " · reset " .. clock(w.resets :: number) .. ", awaiting reading", "muted", key))
			else
				worst = math.max(worst, w.used)
				local style = if w.used >= BAD then "error" elseif w.used >= WARN then "warning" else "muted"
				table.insert(body, with(ui.text({
					ui.span(w.label, "strong"), ui.span("   " .. percent(w.used) .. " used", style),
				}), { key = key }))
				table.insert(body, bar(key .. "m", w.used, BAD))
				local reset = if w.resets then clock(w.resets) .. " · in " .. span(w.resets - os.time()) else w.resets_text
				if reset then table.insert(body, line("resets " .. reset, "dim", key .. "r")) end
			end
		end
	end
	if p.err then table.insert(body, line(p.err, "error", "error")) end
	local meta = if reading then "updated " .. ago(reading.at) .. " ago" else "No reading yet"
	if p.busy then meta = "Refreshing… · " .. meta end
	return with(card(p.name, meta, body, p.id), {
		tone = if worst >= BAD then "error" elseif worst >= WARN then "warning" else nil,
	})
end

local function usage_view()
	local kids = {
		with(ui.row({
			line("Usage Limits", "strong", "title"),
			with(ui.row({
				button("History", "history", "default", "history", false),
				button("Refresh", "refresh=all", "default", "refresh", false),
			}), { key = "header-buttons" }),
		}), { key = "header", role = "usage-header" }),
		resources_card(),
	}
	for _, node in extra_nodes() do
		table.insert(kids, node)
	end
	table.insert(kids, with(line("AI Quotas", "strong", "quotas"), { role = "usage-section" }))
	for _, id in { "claude", "codex", "antigravity", "stencil" } do
		for _, p in providers do
			if p.id == id then table.insert(kids, quota_card(p)) end
		end
	end
	return ui.col(kids)
end

local function refresh_all()
	for _, p in providers do
		p.halted = false
		poll(p)
	end
	refresh_metrics()
	send_extra("refresh")
end

-- One timer for all panes, only while one is open.
local usage_timer: any = nil
local function schedule()
	if usage_timer then usage_timer:cancel() end
	usage_timer = tern.timer(5000, function()
		usage_timer = nil
		if usage_open() then
			poll_metrics()
			schedule()
		else
			metrics.pending = false
		end
	end)
end

tern.block.define("usage", {
	font = "sans",
	init = function(cx, _args, _saved)
		local first = not usage_open()
		local state = { cx = cx }
		running[cx.pane] = state
		read_extra()
		if first then
			schedule()
			watch_extra()
		end
		poll_metrics()
		send_extra("refresh")
		return state
	end,
	unmount = function(state, cx)
		if running[cx.pane] ~= state then return end
		running[cx.pane] = nil
		if not usage_open() then
			metrics.pending = false
		end
	end,
	title = function() return "k9s" end, -- For the icon; the sessions plugin names the tab.
	view = function() return { main = ui.col({ usage_view() }) } end,
	key = function(state, key)
		if key.ctrl or key.alt or key.meta or (key.text or key.name) ~= "r" then return false end
		if alive(state) then refresh_all() end
		return true
	end,
	event = function(state, ev, cx)
		if ev.ev ~= "action" or not alive(state) then return end
		if ev.act == "refresh" then
			refresh_all()
		elseif ev.act == "history" then
			local ok = pcall(tern.fs.write, tern.plugin.data .. "/../history/open", tostring(os.time()))
			if not ok then cx:toast("error", "Link Usage History to open its tab") end
		else
			send_extra(tostring(ev.act), tostring(ev.value or ""))
		end
	end,
})

tern.on("widget_action", function(ev, cx)
	for _, p in providers do
		if p.id == ev.widget then
			if ev.act == "open_usage" then
				pcall(tern.fs.write, tern.plugin.data .. "/open-usage", tostring(os.time()))
				return
			elseif ev.act == "refresh" then
				p.halted = false
				poll(p)
			end
		end
	end
end)

-- Start from the last readings, so a reload neither blanks the bar nor polls early.
for _, p in providers do
	local ok, saved = pcall(tern.kv.get, p.id)
	local wait = 0
	if ok and saved then
		p.reading, p.tried = saved.reading, tonumber(saved.polled) or 0
		wait = math.clamp(POLL_S - (os.time() - saved.polled), 0, POLL_S)
	end
	keep_polling(p, wait)
end

-- The sessions plugin asks for fresh readings by writing this file. A provider that was
-- halted stays halted: only the Refresh button here may start it again.
local REFRESH_FILE = tern.plugin.data .. "/refresh-request"

local function watch_refresh()
	tern.timer(5000, watch_refresh)
	if not tern.fs.exists(REFRESH_FILE) then
		return
	end
	pcall(tern.fs.remove, REFRESH_FILE)
	for _, p in providers do
		auto_poll(p)
	end
end
tern.timer(5000, watch_refresh)

local function tick() -- countdowns and ages
	render_all()
	tern.timer(60000, tick)
end
tern.timer(60000, tick)
