-- Session Manager, host half: the `inbox` block shown on desktop and phone.
--
-- One-stop view of all ongoing agents, live context/token stats, provider quota
-- strip, and manual or automatic mid-turn resume scheduling.
-- Keeps plugin id "inbox", block id "inbox", tern.kv "agents", and
-- `<data>/requests/` compatible with other clients.

local ui = tern.ui

local POLL_MS = 2000
local STATS_POLL_MS = 15000
local STALE_S = 20
local MAX_LINE = 160

local RANK = { waiting_input = 1, limited = 2, working = 3, idle = 4, unknown = 5 }
local LABEL = { waiting_input = "Needs you", limited = "Out of quota", working = "Working", idle = "Done", unknown = "Agent" }
local TONE = { waiting_input = "warning", limited = "error", working = "accent", idle = "muted", unknown = "muted" }
local ICON = { waiting_input = "bell", limited = "clock", working = "play", idle = "check", unknown = "bot" }
local PROVIDER_NAME = { codex = "Codex", claude = "Claude", antigravity = "Gemini" }

local REQUESTS = tern.plugin.data .. "/requests"
local QUOTA_FILE = tern.plugin.data .. "/../quota/kv.json"
local QUOTA_REFRESH_FILE = tern.plugin.data .. "/../quota/refresh-request"
local QUOTA_OPEN_FILE = tern.plugin.data .. "/../quota/open-usage"
local STATS_SCRIPT = string.gsub(tern.plugin.dir .. "/session_stats.mjs", "/", "\\")

local req_seq = 0
local running = {}
local session_stats = { data = nil :: any, busy = false, at = 0 }

local function request(cx, req)
	req_seq += 1
	local ok = pcall(function()
		tern.fs.mkdir(REQUESTS)
		tern.fs.write(REQUESTS .. "/" .. os.time() .. "-" .. req_seq .. ".json", tern.json.encode(req))
	end)
	if not ok then
		cx:toast("error", "Couldn't reach the desktop half")
	end
end

local function when(t: number?): string
	if not t or t <= 0 then
		return "unknown"
	end
	local d = t - os.time()
	if d < 20 * 3600 then
		return (string.gsub(os.date("%I:%M %p", t), "^0", ""))
	elseif d < 6 * 86400 then
		return (string.gsub(os.date("%a %I:%M %p", t), " 0", " "))
	end
	return (string.gsub(os.date("%b %d", t), " 0", " "))
end

local function span(seconds: number): string
	local m = math.max(0, seconds) // 60
	if m < 1 then
		return "<1m"
	elseif m < 60 then
		return m .. "m"
	elseif m < 1440 then
		return (m // 60) .. "h " .. (m % 60) .. "m"
	end
	return (m // 1440) .. "d " .. ((m % 1440) // 60) .. "h"
end

local function fmt_tok(n: any): string?
	if type(n) ~= "number" or n <= 0 then
		return nil
	end
	if n >= 1000000 then
		return string.format("%.2fM", n / 1000000)
	elseif n >= 1000 then
		return string.format("%.0fk", n / 1000)
	end
	return tostring(math.floor(n + 0.5))
end

local function norm_cwd(cwd: string?): string
	if type(cwd) ~= "string" or cwd == "" then
		return ""
	end
	local s = string.gsub(cwd, "/", "\\")
	s = string.gsub(s, "\\+$", "")
	return string.lower(s)
end

local function repo_name(cwd: string?): string?
	if type(cwd) ~= "string" or cwd == "" then
		return nil
	end
	local s = string.gsub(cwd, "/", "\\")
	s = string.gsub(s, "\\+$", "")
	return string.match(s, "([^\\]+)$")
end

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
	if state.timer then
		state.timer:cancel()
		state.timer = nil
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
end

local function ago(t: number?): string
	if not t then
		return ""
	end
	local s = math.max(0, os.time() - t)
	if s < 60 then
		return "now"
	elseif s < 3600 then
		return (s // 60) .. "m"
	elseif s < 86400 then
		return (s // 3600) .. "h"
	end
	return (s // 86400) .. "d"
end

local function clip(s: string?, n: number): string
	if not s or s == "" then
		return ""
	end
	if #s <= n then
		return s
	end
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

local function short_name(title: string?, command: string?, model: string?): string
	local t = title or ""
	t = string.gsub(t, "^%s+", "")
	if t == "" then
		t = command or model or "agent"
	end
	return clip(t, 48)
end

---------------------------------------------------------------------------
-- Async local session stats (Codex/Claude context + tokens, delegate turns)
---------------------------------------------------------------------------

local function poll_session_stats()
	if session_stats.busy or not tern.fs.exists(STATS_SCRIPT) then
		return
	end
	session_stats.busy = true
	local ok = pcall(tern.process.run, { "node", STATS_SCRIPT }, { cwd = tern.plugin.data, timeout_ms = 8000 }, function(res)
		session_stats.busy = false
		if res.status == 0 and type(res.stdout) == "string" and res.stdout ~= "" then
			local okj, doc = pcall(tern.json.decode, res.stdout)
			if okj and type(doc) == "table" then
				session_stats.data = doc
				session_stats.at = os.time()
				render_all()
			end
		end
	end)
	if not ok then
		session_stats.busy = false
	end
end

local function stats_loop()
	tern.timer(STATS_POLL_MS, function()
		if next(running) ~= nil then
			poll_session_stats()
		end
		stats_loop()
	end)
end

tern.timer(500, poll_session_stats)
stats_loop()

local function metrics_line(a): string?
	local parts = {}
	local data = session_stats.data
	if type(data) == "table" then
		local del = type(data.delegates_by_pane) == "table" and data.delegates_by_pane[tostring(a.pane)] or nil
		if type(del) == "table" then
			if type(del.turn) == "number" then
				table.insert(parts, "delegate turn " .. tostring(del.turn))
			end
			if type(del.effort) == "string" and del.effort ~= "" then
				table.insert(parts, del.effort)
			end
			local tot = fmt_tok(del.total_tokens)
			if tot then
				table.insert(parts, tot .. " tok")
			end
			if type(del.branch) == "string" and del.branch ~= "" then
				table.insert(parts, del.branch)
			end
			if #parts > 0 then
				return table.concat(parts, " · ")
			end
		end
		local nc = norm_cwd(a.cwd)
		if nc ~= "" then
			if a.provider == "codex" and type(data.codex_by_cwd) == "table" then
				local c = data.codex_by_cwd[nc]
				if type(c) == "table" then
					local ctx = fmt_tok(c.context_tokens)
					local win = fmt_tok(c.context_window)
					if type(c.context_pct) == "number" and ctx and win then
						table.insert(parts, string.format("ctx %d%% (%s/%s)", c.context_pct, ctx, win))
					elseif ctx then
						table.insert(parts, "ctx " .. ctx)
					end
					local tot = fmt_tok(c.total_tokens)
					if tot then
						table.insert(parts, tot .. " tok")
					end
				end
			elseif a.provider == "claude" and type(data.claude_by_cwd) == "table" then
				local c = data.claude_by_cwd[nc]
				if type(c) == "table" then
					local ctx = fmt_tok(c.context_tokens)
					if ctx then
						table.insert(parts, "ctx " .. ctx)
					end
					local tot = fmt_tok(c.total_tokens)
					if tot then
						table.insert(parts, tot .. " tok")
					end
					if type(c.turns) == "number" and c.turns > 0 then
						table.insert(parts, tostring(c.turns) .. " turns")
					end
				end
			end
		end
	end
	if #parts == 0 and type(a.omp_turns) == "number" and a.omp_turns > 0 then
		table.insert(parts, tostring(a.omp_turns) .. " turns")
		if type(a.omp_chars) == "number" and a.omp_chars > 0 then
			local approx = fmt_tok(a.omp_chars / 4)
			if approx then
				table.insert(parts, "~" .. approx .. " ctx tok")
			end
		end
	end
	return if #parts > 0 then table.concat(parts, " · ") else nil
end

---------------------------------------------------------------------------
-- Live quota strip (read-only from the limits plugin's kv.json)
---------------------------------------------------------------------------

local function read_quota()
	local ok, text = pcall(tern.fs.read, QUOTA_FILE, 512 * 1024)
	if not ok then
		return nil
	end
	local okj, doc = pcall(tern.json.decode, text)
	return if okj and type(doc) == "table" then doc else nil
end

local function quota_strip(doc)
	if type(doc) ~= "table" then
		return nil
	end
	local now = os.time()
	local chips = {}
	for _, spec in {
		{ id = "codex", name = "Codex" },
		{ id = "claude", name = "Claude" },
		{ id = "antigravity", name = "Gemini" },
	} do
		local entry = doc[spec.id]
		local windows = if type(entry) == "table" and type(entry.reading) == "table" then entry.reading.windows else nil
		if type(windows) == "table" then
			local worst_used = -1
			local worst_label = ""
			local worst_reset: number? = nil
			for _, w in windows do
				if type(w) == "table" and type(w.used) == "number" then
					local lbl = tostring(w.label or "")
					local skip = spec.id == "antigravity" and string.find(lbl, "Claude/GPT", 1, true) ~= nil
					local past = type(w.resets) == "number" and now >= w.resets
					if not skip and not past and w.used > worst_used then
						worst_used = w.used
						worst_label = lbl
						worst_reset = if type(w.resets) == "number" then w.resets else nil
					end
				end
			end
			if worst_used >= 0 then
				local pct_i = math.floor(worst_used * 100 + 0.5)
				local txt = spec.name .. " " .. worst_label .. " " .. tostring(pct_i) .. "%"
				if pct_i >= 95 and worst_reset then
					txt = txt .. " · " .. when(worst_reset)
				end
				local tone = if pct_i >= 95 then "error" elseif pct_i >= 75 then "warning" else "neutral"
				table.insert(chips, with(ui.badge(txt, tone), { key = "q-" .. spec.id, actions = { click = "usage=open" } }))
			end
		end
	end
	if #chips == 0 then
		return nil
	end
	return with(ui.row(chips), { key = "quota-strip", role = "quota-strip" })
end

---------------------------------------------------------------------------
-- Agent snapshot & UI
---------------------------------------------------------------------------

local function refresh(state)
	local panes = {}
	for _, p in tern.pane.list() do
		panes[p.pane] = p
	end
	local okv, snap = pcall(tern.kv.get, "agents")
	if not okv then
		snap = nil
	end
	local at = if type(snap) == "table" and type(snap.at) == "number" then snap.at else nil
	state.stale = at == nil or (os.time() - at) > STALE_S
	state.auto = type(snap) == "table" and snap.auto == true
	state.quota = read_quota() or state.quota

	local agents = {}
	local seen = {}
	if type(snap) == "table" and type(snap.list) == "table" then
		for _, a in snap.list do
			local pane = if type(a) == "table" then a.pane else nil
			local info = if pane ~= nil then panes[pane] else nil
			if info and pane ~= state.cx.pane and not seen[pane] then
				seen[pane] = true
				local st = if a.limited == true then "limited" elseif RANK[a.state] then a.state else "unknown"
				local prev = state.since[pane]
				if not prev or prev.state ~= st then
					state.since[pane] = { state = st, t = os.time() }
				end
				table.insert(agents, {
					pane = pane,
					state = st,
					name = short_name(info.title, a.command, a.short_model or a.model),
					last = a.last,
					model = a.short_model or a.model,
					cwd = a.cwd or info.cwd,
					since = state.since[pane].t,
					provider = a.provider,
					reset = if type(a.reset) == "number" then a.reset else nil,
					resume_at = if type(a.resume_at) == "number" then a.resume_at else nil,
					resume_estimated = a.resume_estimated == true,
					omp_turns = a.omp_turns,
					omp_chars = a.omp_chars,
				})
			end
		end
	end
	for pane in state.since do
		if not seen[pane] then
			state.since[pane] = nil
		end
	end
	table.sort(agents, function(x, y)
		if RANK[x.state] ~= RANK[y.state] then
			return RANK[x.state] < RANK[y.state]
		end
		return (x.since or 0) > (y.since or 0)
	end)
	state.agents = agents
end

local function poll(state)
	if not alive(state) or state.timer then
		return
	end
	state.timer = tern.timer(POLL_MS, function()
		if not alive(state) then
			return
		end
		state.timer = nil
		pcall(refresh, state)
		state.cx:render()
		poll(state)
	end)
end

local function jump(state, pane, cx, window)
	local argv = { "tern", "focus", tostring(pane) }
	if type(window) == "string" then
		argv = { "tern", "focus", "--window", window, tostring(pane) }
	end
	local ok, err = pcall(function()
		tern.process.run(argv, { timeout_ms = 8000 }, function(result, _)
			if result.status ~= 0 and alive(state) then
				state.cx:toast("error", "Couldn't jump to that session", clip(result.stderr, 120))
			end
		end)
	end)
	if not ok then
		cx:toast("error", "Couldn't run tern focus", clip(tostring(err), 120))
	end
end

local function open_usage(state, cx, window)
	for _, p in tern.pane.list() do
		if p.program == "quota.usage" then
			jump(state, p.pane, cx, window)
			return
		end
	end
	local ok = pcall(tern.fs.write, QUOTA_OPEN_FILE, tostring(os.time()))
	if not ok then
		pcall(tern.fs.write, tern.plugin.data .. "/open-usage", tostring(os.time()))
	end
	cx:toast("info", "Opening Usage Limits…")
end

local shown_waiting: number? = nil

local function counts(agents)
	local c = { waiting_input = 0, limited = 0, working = 0, idle = 0, unknown = 0, armed = 0 }
	for _, a in agents do
		c[a.state] = (c[a.state] or 0) + 1
		if a.resume_at then
			c.armed += 1
		end
	end
	return c
end

local function chip(label: string, act: string, tone: string, key: string)
	return with(ui.badge(label, tone), { actions = { click = act }, key = key })
end

-- Action row underneath a session card (sibling so tapping buttons never jumps).
local function action_row(a)
	local p = tostring(a.pane)
	local kids = {}
	if a.resume_at then
		local est = if a.resume_estimated then "~" else ""
		local eta = span(a.resume_at - os.time())
		table.insert(kids, with(ui.text(ui.span("⏰ resumes " .. est .. when(a.resume_at) .. " (" .. eta .. ")", "accent")), { key = "when" }))
		table.insert(kids, chip("Resume now", "now=" .. p, "neutral", "now"))
		table.insert(kids, chip("Cancel", "cancel=" .. p, "neutral", "cancel"))
	elseif a.state == "limited" then
		table.insert(kids, chip("Resume at reset", "arm=" .. p, "accent", "arm"))
		table.insert(kids, chip("Resume now", "now=" .. p, "neutral", "now"))
	elseif a.state == "waiting_input" or a.state == "idle" then
		table.insert(kids, chip("Continue", "now=" .. p, "neutral", "now"))
		if a.reset then
			table.insert(kids, chip("At reset (" .. when(a.reset) .. ")", "arm=" .. p, "neutral", "arm"))
		end
		table.insert(kids, chip("In 30m", "arm30=" .. p, "neutral", "arm30"))
	else
		return nil
	end
	return with(ui.row(kids), { key = "r" .. p, role = "session-actions" })
end

local function card_for(a, stale)
	local meta_parts = {}
	if type(a.model) == "string" and a.model ~= "" then
		table.insert(meta_parts, a.model)
	end
	local repo = repo_name(a.cwd)
	if repo then
		table.insert(meta_parts, repo)
	end
	if stale then
		table.insert(meta_parts, "last seen " .. LABEL[a.state])
	elseif a.state == "limited" then
		local pname = PROVIDER_NAME[a.provider] or "Quota"
		local reset_txt = if a.reset then (when(a.reset) .. " · in " .. span(a.reset - os.time())) else "unknown"
		table.insert(meta_parts, pname .. " resets " .. reset_txt)
	else
		table.insert(meta_parts, LABEL[a.state] .. " · " .. ago(a.since))
	end

	local body = {}
	local mline = metrics_line(a)
	if mline then
		table.insert(body, with(ui.text(ui.span(mline, "dim")), { key = "m" }))
	end
	local line = clip(a.last, MAX_LINE)
	if line ~= "" then
		table.insert(body, with(ui.text(ui.span(line, if a.state == "idle" then "muted" else nil)), { key = "l" }))
	end
	local card = ui.card({ ui.span(a.name, "strong") }, body, {
		icon = ICON[a.state],
		meta = { ui.span(table.concat(meta_parts, " · "), "muted") },
	})
	return with(card, {
		key = "a" .. tostring(a.pane),
		tone = TONE[a.state],
		actions = { click = "open=" .. tostring(a.pane) },
		role = "card-" .. a.state,
	})
end

local function view(state)
	local kids = {}
	local c = counts(state.agents)
	local summary = {}
	if c.waiting_input > 0 then
		table.insert(summary, ui.span(c.waiting_input .. " need you", "warning strong"))
	end
	if c.limited > 0 then
		table.insert(summary, ui.span((if #summary > 0 then "  ·  " else "") .. c.limited .. " out of quota", "error strong"))
	end
	if c.working > 0 then
		table.insert(summary, ui.span((if #summary > 0 then "  ·  " else "") .. c.working .. " working", "accent"))
	end
	if c.idle > 0 then
		table.insert(summary, ui.span((if #summary > 0 then "  ·  " else "") .. c.idle .. " done", "muted"))
	end
	if #summary == 0 then
		table.insert(summary, ui.span("No agents running", "muted"))
	end

	table.insert(
		kids,
		with(
			ui.row({
				with(ui.text(summary), { key = "s" }),
				with(
					ui.row({
						chip("Refresh", "refresh=all", "neutral", "ref"),
						chip("Usage ›", "usage=open", "neutral", "go"),
					}),
					{ key = "hdr-btns" }
				),
			}),
			{ key = "summary", role = "inbox-summary" }
		)
	)

	local qstrip = quota_strip(state.quota)
	if qstrip then
		table.insert(kids, qstrip)
	end

	if state.stale then
		table.insert(
			kids,
			with(ui.text(ui.span("Session states are paused: open Tern on the PC to refresh them.", "warning")), {
				key = "stale",
			})
		)
	end

	for _, a in state.agents do
		table.insert(kids, card_for(a, state.stale))
		if not state.stale then
			local row = action_row(a)
			if row then
				table.insert(kids, row)
			end
		end
	end

	local footer = {}
	if not state.stale then
		table.insert(
			footer,
			chip(
				if state.auto then "Auto-continue: on" else "Auto-continue: off (manual)",
				"auto=" .. (if state.auto then "0" else "1"),
				if state.auto then "accent" else "neutral",
				"auto"
			)
		)
		if c.armed > 0 then
			table.insert(footer, with(ui.badge("⏰ " .. tostring(c.armed) .. " scheduled", "accent"), { key = "armed-count" }))
		end
	end
	table.insert(kids, with(ui.row(footer), { key = "footer", role = "inbox-footer" }))
	return ui.col(kids)
end

tern.block.define("inbox", {
	font = "sans",
	init = function(cx, _args, _saved)
		local previous = running[cx.pane]
		if previous and previous.timer then
			previous.timer:cancel()
		end
		local state = { cx = cx, agents = {}, since = {}, quota = read_quota(), stale = false, auto = false, timer = nil }
		running[cx.pane] = state
		refresh(state)
		poll(state)
		poll_session_stats()
		return state
	end,

	title = function(state)
		local c = counts(state.agents)
		local urgent = if state.stale then 0 else c.waiting_input + c.limited
		if urgent ~= shown_waiting and pcall(tern.fs.write, tern.plugin.data .. "/waiting", tostring(urgent)) then
			shown_waiting = urgent
		end
		return "htop" -- For the icon; window.luau names the tab.
	end,

	view = function(state, _cx)
		return { main = ui.col({ view(state) }) }
	end,

	key = function(state, key, cx)
		if key.ctrl or key.alt or key.meta then
			return false
		end
		local k = key.text or key.name
		if k == "r" then
			refresh(state)
			poll_session_stats()
			pcall(tern.fs.write, QUOTA_REFRESH_FILE, tostring(os.time()))
			return true
		end
		local n = tonumber(k)
		if n and n >= 1 and n <= 9 and state.agents[n] then
			jump(state, state.agents[n].pane, cx, nil)
			return true
		end
		return false
	end,

	event = function(state, ev, cx)
		if ev.ev ~= "action" or not ev.value then
			return
		end
		if ev.act == "open" then
			jump(state, ev.value, cx, ev.window)
		elseif ev.act == "usage" then
			open_usage(state, cx, ev.window)
		elseif ev.act == "refresh" then
			refresh(state)
			poll_session_stats()
			pcall(tern.fs.write, QUOTA_REFRESH_FILE, tostring(os.time()))
			cx:render()
		elseif ev.act == "arm" or ev.act == "cancel" or ev.act == "now" then
			request(cx, { op = ev.act, pane = ev.value })
			cx:toast(
				"info",
				if ev.act == "arm"
					then "Scheduled resume at quota reset"
					elseif ev.act == "cancel" then "Scheduled resume cancelled"
					else "Sending continue…"
			)
		elseif ev.act == "arm30" then
			request(cx, { op = "arm_in", pane = ev.value, seconds = 1800 })
			cx:toast("info", "Scheduled continue in 30m")
		elseif ev.act == "auto" then
			local turning_on = ev.value == "1"
			request(cx, { op = "auto", on = turning_on })
			cx:toast(
				"info",
				if turning_on
					then "Auto-continue ON for quota-limited sessions"
					else "Auto-continue OFF (manual arming)"
			)
		end
	end,
})
