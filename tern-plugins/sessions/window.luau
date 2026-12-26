-- Session Manager, window half (runs in the desktop Tern window).
--
-- Only a window half can read live agent state (`cx.agents:list()`) and send
-- messages to agents (`cx.agents:ask`), while the host half renders the
-- Sessions block (desktop + phone). So:
--   * this half publishes a live snapshot to `tern.kv` ("agents");
--   * the host block and other clients write requests into `<data>/requests/`;
--   * this half owns the resume schedule (`<data>/resume.json`) and, once a
--     scheduled/armed agent's quota resets (or timer fires), sends "continue".
--
-- Reset times come from the AI Quota plugin (`plugin-data/quota/kv.json`) or
-- the error text (see limits.luau).

local limits = require("./limits")

local HEARTBEAT_MS = 4000
local MAX_TEXT = 280
local RESUME_TEXT = "continue"
local RESET_SLACK_S = 90 -- wait past the reset before sending "continue"
local UNKNOWN_RETRY_S = 30 * 60 -- retry interval if reset time is unknown
local RETRY_S = 30 -- input not ready: retry this often...
local GIVE_UP_S = 30 * 60 -- ...for at most this long past due time

local DATA = tern.plugin.data
local REQUESTS = DATA .. "/requests"
local REQUEST_OPEN = DATA .. "/open-request"
local SCHEDULE_FILE = DATA .. "/resume.json"
local QUOTA_FILE = DATA .. "/../quota/kv.json"
local QUOTA_REFRESH_FILE = DATA .. "/../quota/refresh-request"
local QUOTA_OPEN_FILE = DATA .. "/../quota/open-usage"
-- tern-orchestrator's record of each delegate tab. Its lead decides what happens after a failure.
-- REPO_ROOT is open_centaur (`tern-plugins/sessions` -> up 2); WORKSPACE is its parent (up 3).
local PLUGIN_DIR = string.gsub(tern.plugin.dir, "\\", "/")
local REPO_ROOT = string.match(PLUGIN_DIR, "^(.+)/[^/]+/[^/]+$") or ""
local WORKSPACE = string.match(PLUGIN_DIR, "^(.+)/[^/]+/[^/]+/[^/]+$") or ""
local DELEGATE_PANES = REPO_ROOT .. "/tern-orchestrator/.state/panes/"
local LEGACY_DELEGATE_PANES = WORKSPACE .. "/tern_orchestrator/.state/panes/"

local function is_delegate_pane(key: string): boolean
	return tern.fs.exists(DELEGATE_PANES .. key .. ".json")
		or tern.fs.exists(LEGACY_DELEGATE_PANES .. key .. ".json")
end

local last_sig = ""
local last_write = 0
local last_quota_refresh_req = 0

-- Manual arming by default (`auto = false`).
-- items: { [pane_key] = { at = number, armed = number, estimated = boolean?, auto = boolean?, tries_after = number?, msg = string? } }
-- handled: { [pane_key] = { msg = string, at = number } }, the stop auto-continue is finished with,
-- because it was resumed or cancelled. Forgotten once the chat has moved on.
local HANDLED_KEEP_S = 8 * 24 * 3600 -- longer than the longest quota window
local schedule = { auto = false, items = {}, handled = {} }

local function str(v: any): string?
	if type(v) == "string" and v ~= "" then
		return v
	end
	return nil
end

local function utf8_cut(s: string, n: number): string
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

local function one_line(s: string?): string?
	if not s then
		return nil
	end
	local flat = string.gsub(s, "%s+", " ")
	flat = string.gsub(flat, "^ ", "")
	return utf8_cut(flat, MAX_TEXT)
end

---------------------------------------------------------------------------
-- Schedule persistence (this half is the only writer of resume.json)
---------------------------------------------------------------------------

local function load_schedule()
	local ok, text = pcall(tern.fs.read, SCHEDULE_FILE, 256 * 1024)
	if not ok then
		return
	end
	local okj, doc = pcall(tern.json.decode, text)
	if okj and type(doc) == "table" then
		schedule.auto = doc.auto == true
		for key, it in if type(doc.items) == "table" then doc.items else {} do
			if type(it) == "table" and type(it.auto) == "boolean" then -- older files don't say who armed it
				schedule.items[key] = it
			end
		end
		for key, done in if type(doc.handled) == "table" then doc.handled else {} do
			if type(done) == "table" and os.time() - (tonumber(done.at) or 0) < HANDLED_KEEP_S then
				schedule.handled[key] = done
			end
		end
	end
end

local function save_schedule()
	pcall(tern.fs.write, SCHEDULE_FILE, tern.json.encode(schedule))
end

load_schedule()

---------------------------------------------------------------------------
-- Provider and model names
---------------------------------------------------------------------------

local function provider_from_text(s: string): string?
	if string.find(s, "codex", 1, true) or string.find(s, "gpt", 1, true) or string.find(s, "astra", 1, true) then
		return "codex"
	end
	if string.find(s, "gemini", 1, true) or string.find(s, "agy", 1, true) or string.find(s, "neon", 1, true)
		or string.find(s, "hydrogen", 1, true) or string.find(s, "carbon", 1, true) or string.find(s, "helium", 1, true)
	then
		return "antigravity"
	end
	if string.find(s, "claude", 1, true) or string.find(s, "opus", 1, true) or string.find(s, "sonnet", 1, true)
		or string.find(s, "haiku", 1, true) or string.find(s, "fable", 1, true)
	then
		return "claude"
	end
	return nil
end

-- Check Tern ACP's `--typed=<cli>` flag first, then the reported model, and only fall back to the
-- full command line so handoff prompts ("Take over chat gemini-...") never override the real CLI.
local function provider_of(model: string?, command: string?): string?
	local cmd = string.lower(command or "")
	local typed = string.match(cmd, "%-%-typed=([%w_%-]+)")
	if typed then
		local p = provider_from_text(typed)
		if p then
			return p
		end
	end
	local m = string.lower(model or "")
	if m ~= "" then
		local p = provider_from_text(m)
		if p then
			return p
		end
	end
	return provider_from_text(cmd)
end

local function short_model_from_text(s: string): string?
	if string.find(s, "astra", 1, true) or string.find(s, "codex", 1, true) then
		return "astra"
	elseif string.find(s, "neon", 1, true) then
		return "neon"
	elseif string.find(s, "helium", 1, true) then
		return "helium"
	elseif string.find(s, "opus", 1, true) or string.find(s, "claude", 1, true) then
		return "opus"
	elseif string.find(s, "glimmer", 1, true) then
		return "glimmer"
	elseif string.find(s, "omp", 1, true) then
		return "omp"
	end
	return nil
end

local function short_model(model: string?, command: string?): string?
	local m = string.lower(model or "")
	if m ~= "" then
		local sm = short_model_from_text(m)
		if sm then
			return sm
		end
	end
	local cmd = string.lower(command or "")
	local typed = string.match(cmd, "%-%-typed=([%w_%-]+)")
	if typed then
		local sm = short_model_from_text(typed)
		if sm then
			return sm
		end
	end
	return short_model_from_text(cmd) or model or command
end

local function is_gemini(provider: string?, model: string?): boolean
	local m = string.lower(model or "")
	return provider == "antigravity" and not string.find(m, "claude", 1, true) and not string.find(m, "gpt", 1, true)
end

local quota_cache = { mtime_check = 0, doc = nil }

local function quota_doc(force: boolean?)
	local now = os.time()
	if not force and now - quota_cache.mtime_check < 15 and quota_cache.doc then
		return quota_cache.doc
	end
	quota_cache.mtime_check = now
	local ok, text = pcall(tern.fs.read, QUOTA_FILE, 512 * 1024)
	if ok then
		local okj, doc = pcall(tern.json.decode, text)
		if okj and type(doc) == "table" then
			quota_cache.doc = doc
		end
	end
	return quota_cache.doc
end

local function request_quota_refresh()
	local now = os.time()
	if now - last_quota_refresh_req < 60 then
		return
	end
	last_quota_refresh_req = now
	pcall(tern.fs.write, QUOTA_REFRESH_FILE, tostring(now))
end

local function windows_of(provider: string?): any
	local doc = if provider then quota_doc(false) else nil
	local entry = if doc then doc[provider] else nil
	return if type(entry) == "table" and type(entry.reading) == "table" then entry.reading.windows else nil
end

---------------------------------------------------------------------------
-- Snapshot for the host block (and other clients)
---------------------------------------------------------------------------

local last_list = {}
local list_fresh = false -- whether last_list is from this tick
local transcript_cache: { [string]: { at: number, turns: number?, chars: number? } } = {}

local function arm(pane_key: string, at: number, msg: string?, estimated: boolean?, auto: boolean?)
	schedule.items[pane_key] = {
		at = at,
		armed = os.time(),
		msg = msg,
		estimated = estimated == true,
		auto = auto == true,
	}
	save_schedule()
end

-- This stop is dealt with: auto-continue must not touch the chat again until it has moved on.
local function finish_stop(pane_key: string, msg: string?)
	local it = schedule.items[pane_key]
	schedule.items[pane_key] = nil
	msg = msg or (if it then it.msg else nil)
	if msg then
		schedule.handled[pane_key] = { msg = msg, at = os.time() }
	end
	save_schedule()
end

-- Tells one reply from the next: its length and its end, where a stop's reset time is.
local function said_last(a: any): string?
	local text = string.match(str(a.last_message) or "", "^%s*(.-)%s*$") or ""
	if text == "" then
		return nil
	end
	local tail = string.gsub(string.sub(text, -200), "^[\x80-\xBF]+", "")
	return #text .. ":" .. tail
end

-- A reading can be from just before the stop. Ask for a newer one a few times, not forever: an old
-- stopped tab never matches again.
local REFRESH_TRIES = 5
local asked: { [string]: { msg: string?, tries: number, at: number } } = {}

local function refresh_for_stop(key: string, msg: string?, now: number)
	local seen = asked[key]
	if not seen or seen.msg ~= msg then
		seen = { msg = msg, tries = 0, at = 0 }
		asked[key] = seen
	end
	if seen.tries < REFRESH_TRIES and now - seen.at >= 60 then
		seen.tries, seen.at = seen.tries + 1, now
		request_quota_refresh()
	end
end

-- Whether auto-continue may type into this chat at all right now. Checked when a resume is armed and
-- again at the moment it is sent, because hours pass in between.
local function auto_allowed(key: string, a: any): boolean
	return schedule.auto
		and str(a.state) == "idle"
		and not str(a.delivery_error)
		and not is_delegate_pane(key)
end

-- Live Tern tab names for single-pane tabs, stripping any Delegate Tabs card-tally prefix ("●2 ✗1  name").
local function clean_tab_name(name: string?): string?
	local s = str(name)
	if not s then
		return nil
	end
	local head, rest = string.match(s, "^(.-)  (.+)$")
	if head and rest then
		-- Only strip when the prefix consists purely of card-tally marks, digits, and spaces.
		local stripped = head
		for _, mark in { "●", "◌", "✗", "?", "■", "✓", "↩" } do
			stripped = string.gsub(stripped, mark, "")
		end
		if string.match(stripped, "^[%d%s]+$") then
			s = rest
		end
	end
	return str(string.match(s, "^%s*(.-)%s*$"))
end

local function live_tab_names(cx: any): { [number]: string }
	local out: { [number]: string } = {}
	if not cx or not cx.session then
		return out
	end
	local ok_t, tabs = pcall(function()
		return cx.session:tabs()
	end)
	if not ok_t or type(tabs) ~= "table" then
		return out
	end
	local by_tab: { [number]: string } = {}
	for _, tab in tabs do
		if type(tab) == "table" and tab.panes == 1 then
			local label = clean_tab_name(tab.name)
			if label then
				if tab.pane ~= nil then
					out[tab.pane] = label
				end
				if tab.id ~= nil then
					by_tab[tab.id] = label
				end
			end
		end
	end
	local ok_p, panes = pcall(function()
		return cx.session:panes()
	end)
	if ok_p and type(panes) == "table" then
		for _, pane in panes do
			if type(pane) == "table" and pane.pane ~= nil and pane.tab ~= nil and by_tab[pane.tab] then
				out[pane.pane] = by_tab[pane.tab]
			end
		end
	end
	return out
end

local function is_agent_limited(a: any): boolean
	local state = str(a.state) or "unknown"
	if state == "working" then
		return false
	end
	local raw, deliv_err = str(a.last_message), str(a.delivery_error)
	if deliv_err and limits.is_limited(nil, deliv_err) then
		return true
	end
	local provider = provider_of(str(a.model), str(a.command))
	if provider == "claude" or provider == "codex" then
		return limits.is_stop(provider, raw)
	end
	return limits.is_limited(raw, nil)
end

local function omp_stats(cx: any, pane: number, state: string, model: string?, command: string?): (number?, number?)
	local s = string.lower((model or "") .. " " .. (command or ""))
	if not string.find(s, "omp", 1, true) and not string.find(s, "glimmer", 1, true) then
		return nil, nil
	end
	local key = tostring(pane)
	local now = os.time()
	local cached = transcript_cache[key]
	if cached and (now - cached.at) < 10 then
		return cached.turns, cached.chars
	end
	local ok, msgs = pcall(function()
		return cx.agents:transcript(pane, { last = 200 })
	end)
	if not ok or type(msgs) ~= "table" or #msgs == 0 then
		transcript_cache[key] = { at = now, turns = nil, chars = nil }
		return nil, nil
	end
	local turns, chars = 0, 0
	for _, m in msgs do
		if type(m) == "table" then
			if m.role == "assistant" then
				turns += 1
			end
			if type(m.text) == "string" then
				chars += #m.text
			end
		end
	end
	transcript_cache[key] = { at = now, turns = turns, chars = chars }
	return turns, chars
end

local function publish(cx: any, force: boolean?)
	list_fresh = false
	if not cx or not cx.agents then
		return
	end
	local ok, list = pcall(function()
		return cx.agents:list()
	end)
	if not ok or type(list) ~= "table" then
		return
	end
	last_list, list_fresh = list, true
	local out = {}
	local sig = { if schedule.auto then "A" else "a" }
	local now = os.time()
	local tab_names = live_tab_names(cx)
	local seen_panes: { [string]: boolean } = {}
	for _, a in list do
		if type(a) == "table" and a.pane ~= nil then
			local key = tostring(a.pane)
			seen_panes[key] = true
			local raw = str(a.last_message)
			local deliv_err = str(a.delivery_error)
			local last = one_line(deliv_err or raw)
			local model, command = str(a.model), str(a.command)
			local state = str(a.state) or "unknown"
			local limited = is_agent_limited(a)
			local provider = provider_of(model, command)
			local windows = windows_of(provider)
			local reset = if limited then limits.manual_reset(deliv_err or raw, windows, is_gemini(provider, model), now) else nil

			local it, done, said = schedule.items[key], schedule.handled[key], said_last(a)
			if done and (state == "working" or (said and done.msg ~= said)) then
				schedule.handled[key], done = nil, nil
				save_schedule()
			end
			if it and it.auto and ((said and it.msg ~= said) or not auto_allowed(key, a)) then
				-- The owner moved this chat on, or switched auto-continue off.
				schedule.items[key], it = nil, nil
				save_schedule()
			elseif it and not it.auto and (state == "working" or not limited or (said and it.msg ~= said)) then
				-- A manual resume schedule only stays armed while the chat is still stopped on that quota error.
				schedule.items[key], it = nil, nil
				save_schedule()
			end
			if limited and not reset then
				request_quota_refresh()
			elseif limited and it and it.estimated == true and reset then
				-- Tighten an estimated retry once a real reset time arrives.
				arm(key, reset + RESET_SLACK_S, it.msg, false, it.auto)
			end
			if limited and not it and not done and auto_allowed(key, a) and limits.is_stop(provider, raw) then
				local at = limits.auto_reset(provider, raw, windows, now)
				if at then
					arm(key, at + RESET_SLACK_S, said, false, true)
				else
					refresh_for_stop(key, said, now)
				end
			end

			local turns, chars = omp_stats(cx, a.pane, state, model, command)
			local tab_name = tab_names[a.pane]
			it = schedule.items[key]
			local item = {
				pane = a.pane,
				state = state,
				tab_name = tab_name,
				last = last,
				model = model,
				short_model = short_model(model, command),
				command = command,
				cwd = str(a.cwd),
				limited = limited,
				provider = provider,
				reset = reset,
				resume_at = if it and type(it.at) == "number" then it.at else nil,
				resume_estimated = if it then (it.estimated == true) else nil,
				omp_turns = turns,
				omp_chars = chars,
			}
			table.insert(out, item)
			table.insert(
				sig,
				key .. ":" .. state .. ":" .. (if limited then "L" else "n") .. ":" .. (tab_name or "") .. ":" .. (last or "") .. ":" .. tostring(item.resume_at) .. ":" .. tostring(reset)
			)
		end
	end
	for k in transcript_cache do
		if not seen_panes[k] then
			transcript_cache[k] = nil
		end
	end
	local s = table.concat(sig, "|")
	if force or s ~= last_sig or (now - last_write) * 1000 >= HEARTBEAT_MS then
		last_sig = s
		last_write = now
		pcall(tern.kv.set, "agents", { at = now, auto = schedule.auto, list = out })
	end
end

---------------------------------------------------------------------------
-- Requests from the host block and other clients (one JSON file each)
---------------------------------------------------------------------------

local function find_agent(pane_key: string)
	for _, a in last_list do
		if type(a) == "table" and tostring(a.pane) == pane_key then
			return a
		end
	end
	return nil
end

local function resume_now(cx: any, pane_key: string): boolean
	local a = find_agent(pane_key)
	if not a then
		return false
	end
	local ok = pcall(function()
		cx.agents:ask(a.pane, RESUME_TEXT)
	end)
	return ok
end

local ALLOWED_START_COMMANDS = {
	["agy"] = true,
	["agy --mode auto"] = true,
	["codex"] = true,
	["codex --yolo"] = true,
	["claude"] = true,
	["omp"] = true,
}

local function safe_start_cwd(cwd: string?): boolean
	if not cwd or #cwd < 3 or #cwd > 260 then
		return false
	end
	local norm = string.lower(string.gsub(cwd, "/", "\\"))
	local root = string.lower(string.gsub(WORKSPACE, "/", "\\"))
	if root == "" then
		return false
	end
	if norm ~= root and string.sub(norm, 1, #root + 1) ~= root .. "\\" then
		return false
	end
	if string.find(norm, "..", 1, true) or string.find(norm, "\0", 1, true) then
		return false
	end
	for seg in string.gmatch(string.sub(norm, #root + 2), "[^\\]+") do
		if seg == "" or string.sub(seg, 1, 1) == "." or string.sub(seg, 1, 8) == "personal" or seg == "_scratch" or seg == "_toolchains" then
			return false
		end
	end
	return true
end

local function handle_requests(cx: any)
	local okl, names = pcall(tern.fs.list, REQUESTS)
	if not okl or type(names) ~= "table" then
		return
	end
	for _, name in names do
		local path = REQUESTS .. "/" .. name
		local okr, text = pcall(tern.fs.read, path, 16 * 1024)
		pcall(tern.fs.remove, path)
		local okj, req = false, nil
		if okr then
			okj, req = pcall(tern.json.decode, text)
		end
		if okj and type(req) == "table" then
			local key = tostring(req.pane or "")
			local a = find_agent(key)
			if req.op == "ask" or req.op == "interrupt" or req.op == "stop" then
				local it = schedule.items[key]
				if it and it.auto then -- the owner is busy with this chat, even if it is missing right now
					finish_stop(key, if a then said_last(a) else nil)
				end
			end
			if req.op == "ask" and a and str(req.text) then
				local ok = pcall(function()
					cx.agents:ask(a.pane, req.text)
				end)
				if not ok then
					cx:toast("warning", "Send failed", "The agent's input isn't ready.")
				end
			elseif req.op == "interrupt" and a then
				local ok = pcall(function()
					cx.agents:interrupt(a.pane)
				end)
				if not ok then
					cx:toast("warning", "Couldn't interrupt agent")
				end
			elseif req.op == "stop" and a then
				local ok = pcall(function()
					cx.agents:stop(a.pane)
				end)
				if not ok then
					cx:toast("warning", "Couldn't stop agent")
				end
			elseif req.op == "start" and str(req.cwd) and str(req.prompt) then
				local cmd = str(req.command)
				if safe_start_cwd(req.cwd) and (cmd == nil or ALLOWED_START_COMMANDS[cmd]) then
					local ok = pcall(function()
						cx.agents:start({ prompt = req.prompt, cwd = req.cwd, command = cmd })
					end)
					if not ok then
						cx:toast("warning", "Couldn't start agent")
					end
				else
					cx:toast("warning", "Blocked invalid start request")
				end
			elseif req.op == "auto" then
				schedule.auto = req.on == true
				save_schedule()
				publish(cx, true)
			elseif req.op == "arm" and a then
				if not is_agent_limited(a) then
					cx:toast("info", "Not quota-limited", "Only sessions stopped by quota can be scheduled.")
				else
					local model = str(a.model)
					local provider = provider_of(model, str(a.command))
					local raw = str(a.delivery_error) or str(a.last_message)
					local reset = limits.manual_reset(raw, windows_of(provider), is_gemini(provider, model), os.time())
					if reset then
						arm(key, reset + RESET_SLACK_S, said_last(a), false)
					else
						request_quota_refresh()
						arm(key, os.time() + UNKNOWN_RETRY_S, said_last(a), true)
					end
					publish(cx, true)
				end
			elseif req.op == "arm_in" and a then
				if not is_agent_limited(a) then
					cx:toast("info", "Not quota-limited", "Only sessions stopped by quota can be scheduled.")
				else
					local secs = tonumber(req.seconds) or 1800
					secs = math.clamp(secs, 60, 24 * 3600)
					arm(key, os.time() + secs, said_last(a), false)
					publish(cx, true)
				end
			elseif req.op == "cancel" then
				finish_stop(key, if a then said_last(a) else nil)
				publish(cx, true)
			elseif req.op == "now" and a then
				if not is_agent_limited(a) and not schedule.items[key] then
					cx:toast("info", "Not quota-limited", "Open the tab directly to reply to a finished session.")
				else
					finish_stop(key, said_last(a))
					if not resume_now(cx, key) then
						cx:toast("warning", "Couldn't resume yet", "The agent's input isn't ready.")
					end
					publish(cx, true)
				end
			end
		end
	end
end

---------------------------------------------------------------------------
-- The scheduler
---------------------------------------------------------------------------

local function run_schedule(cx: any)
	if not list_fresh then
		return -- never type into a chat on old information
	end
	local now = os.time()
	local changed = false
	for key, it in schedule.items do
		local a = find_agent(key)
		if it.auto and not (a and (said_last(a) or str(a.state) == "exited")) then
			-- Missing or blank, usually for a moment. Wait until it can be checked again, but not for good.
			if now - it.at > GIVE_UP_S then
				schedule.items[key] = nil
				changed = true
			end
		elseif not a or str(a.state) == "exited" then
			schedule.items[key] = nil
			changed = true
		elseif type(it.at) == "number" and now >= it.at and (not it.tries_after or now >= it.tries_after) then
			if str(a.state) == "working" or not is_agent_limited(a) or (it.msg and it.msg ~= said_last(a)) or (it.auto and not auto_allowed(key, a)) then
				schedule.items[key] = nil
				changed = true
			elseif resume_now(cx, key) then
				finish_stop(key, said_last(a))
				changed = true
				local tab_names = live_tab_names(cx)
				local name = tab_names[a.pane] or short_model(str(a.model), str(a.command)) or "Agent"
				if not cx:notify({ title = "Resumed " .. name, body = "Sent \"" .. RESUME_TEXT .. "\".", id = "resume-" .. key, pane = a.pane }) then
					cx:toast("success", "Resumed " .. name, "Sent \"" .. RESUME_TEXT .. "\".")
				end
			elseif now - it.at > GIVE_UP_S then
				schedule.items[key] = nil
				changed = true
				cx:toast("warning", "Gave up resuming an agent", "Its input never became ready.")
			else
				it.tries_after = now + RETRY_S
				changed = true
			end
		end
	end
	if changed then
		save_schedule()
		publish(cx, true)
	end
end

---------------------------------------------------------------------------
-- Wiring & commands
---------------------------------------------------------------------------

local function open_sessions(cx: any)
	for _, pane in cx.session:panes() do
		if pane.block == "inbox.inbox" then
			cx.layout:focus(pane.pane)
			return
		end
	end
	if cx:new_block("inbox.inbox", nil, "tab") == nil then
		cx:toast("error", "Session Manager is not loaded on this host")
	end
end

local function open_usage(cx: any)
	for _, pane in cx.session:panes() do
		if pane.block == "quota.usage" then
			cx.layout:focus(pane.pane)
			return
		end
	end
	local ok = pcall(tern.fs.write, QUOTA_OPEN_FILE, tostring(os.time()))
	if not ok then
		cx:toast("error", "AI Quota plugin is not linked")
	end
end

-- The owner's pages stay on top of each session's tabs, in this order. Tabs with splits are left alone.
-- Tern picks a tab's icon from its page's title and has none for plugins, so each page is titled after a
-- program with a fitting icon (htop, k9s, btop) and the name people see is put on the tab here.
local PINNED = { "inbox.inbox", "quota.usage", "history.usage" }
local NAMES = { "Sessions", "Usage Limits", "Usage History" }

-- Another plugin's page joins them by writing pages/<id>.json here: { "block": "id.block", "name": "Name" }.
local pages_at = 0
local function read_pages()
	if os.time() - pages_at < 10 then
		return
	end
	pages_at = os.time()
	local ok, files = pcall(tern.fs.list, DATA .. "/pages")
	if not ok or type(files) ~= "table" then
		return
	end
	table.sort(files)
	for _, file in files do
		local okp, page = pcall(function() return tern.json.decode(tern.fs.read(DATA .. "/pages/" .. file, 1024)) end)
		if okp and type(page) == "table" and type(page.block) == "string" and type(page.name) == "string"
			and not table.find(PINNED, page.block) then
			table.insert(PINNED, page.block)
			table.insert(NAMES, page.name)
		end
	end
end

-- The Sessions page leaves how many chats need the owner in this file.
local function waiting(): string
	local ok, count = pcall(tern.fs.read, DATA .. "/waiting")
	return if ok and tonumber(count) and tonumber(count) > 0 then " (" .. count .. ")" else ""
end

local function pin_pages(cx: any)
	read_pages()
	local page = {}
	for _, pane in cx.session:panes() do
		page[pane.pane] = table.find(PINNED, pane.block)
	end
	local sessions = {}
	for _, tab in cx.session:tabs() do
		sessions[tab.session] = sessions[tab.session] or {}
		table.insert(sessions[tab.session], tab)
	end
	for _, tabs in sessions do
		table.sort(tabs, function(a, b) return a.position < b.position end)
		local pinned = {}
		for i, tab in tabs do
			local rank = if tab.panes == 1 then page[tab.pane] else nil
			if rank then
				table.insert(pinned, { tab = tab, rank = rank, at = i })
			end
		end
		table.sort(pinned, function(a, b) return if a.rank == b.rank then a.at < b.at else a.rank < b.rank end)
		for i, p in pinned do
			if tabs[i] ~= p.tab then
				table.remove(tabs, table.find(tabs, p.tab))
				table.insert(tabs, i, p.tab)
				cx.layout:order_tab(p.tab.id, i)
			end
		end
		for _, p in pinned do
			local base, name = NAMES[p.rank], p.tab.name or ""
			local want = if p.rank == 1 then base .. waiting() else base
			-- A name the owner typed stays.
			if name ~= want and (name == "" or string.sub(name, 1, #base) == base) then
				cx.layout:name_tab(p.tab.id, want)
			end
		end
	end
end

local function tick(cx: any)
	tern.timer(500, tick)
	if not cx then
		return
	end
	pcall(pin_pages, cx)
	pcall(publish, cx, false)
	pcall(handle_requests, cx)
	pcall(run_schedule, cx)
	if tern.fs.exists(REQUEST_OPEN) then
		pcall(tern.fs.remove, REQUEST_OPEN)
		pcall(open_sessions, cx)
	end
	local open_in = DATA .. "/open-inbox"
	if tern.fs.exists(open_in) then
		pcall(tern.fs.remove, open_in)
		pcall(open_sessions, cx)
	end
	local open_us = DATA .. "/open-usage"
	if tern.fs.exists(open_us) then
		pcall(tern.fs.remove, open_us)
		pcall(open_usage, cx)
	end
end

tern.on("window_start", function(cx)
	pcall(tern.fs.mkdir, REQUESTS)
	pcall(publish, cx, true)
end)

tern.on("agent_state", function(_ev, cx)
	pcall(publish, cx, false)
end)

tern.on("agent_finished", function(_ev, cx)
	pcall(publish, cx, false)
end)

pcall(tern.fs.mkdir, REQUESTS)
tern.timer(500, tick)

tern.command({
	id = "open",
	title = "Session Manager: Open Sessions",
	icon = "inbox",
	run = open_sessions,
})

tern.command({
	id = "toggle_auto",
	title = "Session Manager: Toggle Auto-continue on quota reset",
	icon = "clock",
	run = function(cx)
		schedule.auto = not schedule.auto
		save_schedule()
		publish(cx, true)
		cx:toast(
			"info",
			if schedule.auto
				then "Auto-continue ON: quota-limited turns will resume at reset"
				else "Auto-continue OFF: manual arming per session"
		)
	end,
})
