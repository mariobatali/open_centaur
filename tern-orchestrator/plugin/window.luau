--!strict
-- Delegate Tabs: keeps MCP delegates with their originating orchestrator tab.
--
-- Reads per-pane metadata written by tern_orchestrator under <state_home>/panes/<pane>.json.
-- A new delegate becomes a card in Tern's parked panes instead of a tab, and the parent tab's
-- title counts its cards. A chat moved to another lead (<state_home>/moved/<pane>.json) becomes a
-- card of the tab that took it over. With cards turned off, or once the owner takes one out into a tab:
--   - moves delegates into the parent's session (without stealing focus) if needed,
--   - orders delegate tabs immediately after their parent tab in creation order,
--   - applies a matching tab color to the parent tab and its child delegate tabs
--     (and clears an auto-assigned parent color once its last delegate closes),
--   - draws tree connectors (`├` / `└`) and live status marks in delegate tab titles.

type TabColor = "red" | "orange" | "yellow" | "green" | "teal" | "blue" | "purple" | "pink"

type PaneRecord = {
	delegate_id: string,
	pane: number,
	parent_pane: number?,
	provider: string,
	model: string?,
	effort: string?,
	label: string,
	status: string,
	turn: number,
	created_at: number?,
	-- Optional (newer records): identify the worker process that owns the pane.
	worker_pid: number?,
	worker_gen: string?,
	state_dir: string,
}

type Ownership = "owned" | "stale" | "uncertain"

type DoneMark = {
	delegate_id: string,
	turn: number,
	since: number,
}

type ChildView = {
	record: PaneRecord,
	parent_tab: number,
	is_last: boolean,
}

local PALETTE: { TabColor } = { "teal", "blue", "purple", "orange", "green", "pink" }

local STATUS_MARK: { [string]: string } = {
	starting = "◌",
	running = "●",
	completed = "✓",
	failed = "✗",
	stopped = "■",
	lost = "?",
}
local MOVED_MARK = "↩"
local MARK_ORDER = { "●", "◌", "✗", "?", "■", "✓", MOVED_MARK }

local function state_dirs(): { string }
	local env_home = tern.getenv("TERN_ORCH_HOME")
	if env_home and env_home ~= "" then
		return { env_home }
	end
	local root = string.gsub(tern.plugin.dir, "[/\\]plugin[/\\]?$", "")
	local primary = root .. "/.state"
	local dirs = { primary }
	-- When bundled inside open_centaur/tern-orchestrator, also watch a sibling standalone
	-- tern_orchestrator/.state so chats opened before migrating still park and tally cleanly.
	local parent = string.gsub(root, "[/\\][^/\\]+[/\\]?$", "")
	local grand = string.gsub(parent, "[/\\][^/\\]+[/\\]?$", "")
	if grand ~= "" and grand ~= parent then
		local sibling = grand .. "/tern_orchestrator/.state"
		if sibling ~= primary then
			table.insert(dirs, sibling)
		end
	end
	return dirs
end

local STATE_DIRS = state_dirs()

local AUTO_CLOSE_DELAY_S = tonumber(tern.getenv("TERN_ORCH_AUTO_CLOSE_S") or "") or 10
local SETTLE_S = 2
local MOVE_WITHIN_S = 3600 -- pane ids can come back after a restart, so an old note moves nothing
local auto_close_enabled = AUTO_CLOSE_DELAY_S > 0
do
	local ok_kv, saved = pcall(tern.kv.get, "auto_close")
	if ok_kv and type(saved) == "boolean" then
		auto_close_enabled = saved
	end
end

local cards_enabled = true
do
	local ok_kv, saved = pcall(tern.kv.get, "cards")
	if ok_kv and type(saved) == "boolean" then
		cards_enabled = saved
	end
end

-- Cached state used by the pure tab_title formatter and cleanup logic.
local child_views: { [number]: ChildView } = {} -- tab_id -> ChildView
local tallies: { [number]: string } = {} -- parent_tab_id -> its cards, like "●2 ✓1"
local spots: { [number]: number } = {} -- pane_id -> its tab, 0 for a card
local parked_at: { [number]: number } = {} -- pane_id -> when it became a card
local moved: { [number]: number } = {} -- pane_id of a parked or closed old lead -> the pane that took over
local moved_seen = ""
local pane_records: { [number]: PaneRecord } = {} -- pane_id -> PaneRecord
local non_delegate_panes: { [number]: number } = {} -- pane_id -> miss count (re-checked a few times for spawn race)
local done_since: { [number]: DoneMark } = {} -- pane_id -> (delegate, turn, since) completed & unfocused
local verified: { [number]: string } = {} -- pane_id -> delegate_id whose worker was seen live in that pane
local pending: { [number]: boolean } = {} -- pane_id -> has a record but ownership not yet confirmed
local auto_colored_parents: { [number]: TabColor } = {} -- parent_tab_id -> color we assigned
local parent_colors: { [number]: TabColor } = {} -- parent_tab_id -> group color
local next_color_idx = 1
local syncing = false
local scheduled_fast = false
local poll_started = false

local function file_exists(path: string): boolean
	local ok, yes = pcall(tern.fs.exists, path)
	return ok and yes == true
end

local function read_json_file(path: string, max_bytes: number): any
	if not file_exists(path) then
		return nil
	end
	local ok_read, raw = pcall(tern.fs.read, path, max_bytes)
	if not ok_read or type(raw) ~= "string" or raw == "" then
		return nil
	end
	local ok_json, doc = pcall(tern.json.decode, raw)
	if not ok_json then
		return nil
	end
	return doc
end

local function opt_number(v: any): number?
	return if type(v) == "number" then v else nil
end

local function opt_string(v: any): string?
	return if type(v) == "string" then v else nil
end

-- Parse and validate a pane record; malformed or foreign files yield nil instead of crashing.
local function read_record(pane_id: number): PaneRecord?
	local doc: any = nil
	local found_dir: string? = nil
	for _, dir in STATE_DIRS do
		doc = read_json_file(`{dir}/panes/{pane_id}.json`, 16384)
		if type(doc) == "table" then
			found_dir = dir
			break
		end
	end
	if type(doc) ~= "table" or not found_dir then
		return nil
	end
	local id, provider, label, status, turn = doc.delegate_id, doc.provider, doc.label, doc.status, doc.turn
	-- delegate_id is used to build file paths: only allow plain id characters.
	if type(id) ~= "string" or string.match(id, "^[%w_%-]+$") == nil then
		return nil
	end
	if type(provider) ~= "string" or type(label) ~= "string" or type(status) ~= "string" then
		return nil
	end
	if type(turn) ~= "number" or turn < 1 or turn % 1 ~= 0 then
		return nil
	end
	if doc.pane ~= nil and doc.pane ~= pane_id then
		return nil -- the file name and its contents disagree
	end
	return {
		delegate_id = id,
		pane = pane_id,
		parent_pane = opt_number(doc.parent_pane),
		provider = provider,
		model = opt_string(doc.model),
		effort = opt_string(doc.effort),
		label = label,
		status = status,
		turn = turn,
		created_at = opt_number(doc.created_at),
		worker_pid = opt_number(doc.worker_pid),
		worker_gen = opt_string(doc.worker_gen),
		state_dir = found_dir,
	}
end

local function mentions(hay: string?, needle: string): boolean
	return type(hay) == "string" and needle ~= "" and string.find(hay, needle, 1, true) ~= nil
end

-- The command an agent pane was opened with. A delegate's names its job folder, whatever the title says by now.
local function agent_command(cx: any, pane_id: number): string?
	local ok, agents = pcall(function()
		return cx.agents:list()
	end)
	if ok and type(agents) == "table" then
		for _, agent in agents do
			if agent.pane == pane_id then
				return opt_string(agent.command)
			end
		end
	end
	return nil
end

-- Does the live pane really run (or did it run) this delegate's worker? Pane ids can be reused
-- after a Tern restart, so a record alone is never proof.
--   "stale":     worker.json contradicts the record (another worker/pane owns the delegate now)
--   "owned":     live metadata (title, tab name, command line, the agent's own command) names this delegate
--   "uncertain": neither; never group or close it
local function ownership(cx: WindowCx, pane_id: number, rec: PaneRecord): Ownership
	local worker = read_json_file(`{rec.state_dir}/jobs/{rec.delegate_id}/worker.json`, 4096)
	if type(worker) == "table" and rec.worker_pid ~= nil then
		-- Only records written by a live worker carry worker_pid, so a mismatch is a real
		-- contradiction (not the gap between `tern new tab` and the worker starting).
		local wpid = opt_number(worker.pid)
		local wpane = opt_number(worker.pane)
		local wgen = opt_string(worker.gen) or opt_string(worker.worker_gen)
		if wpid ~= nil and wpid ~= rec.worker_pid then
			return "stale"
		end
		if wpane ~= nil and wpane ~= pane_id then
			return "stale"
		end
		if wgen ~= nil and rec.worker_gen ~= nil and wgen ~= rec.worker_gen then
			return "stale"
		end
	end
	if verified[pane_id] == rec.delegate_id then
		return "owned"
	end
	local info = cx.session:pane(pane_id)
	if not info then
		return "uncertain"
	end
	local id = rec.delegate_id
	local compact_title = `{rec.provider} · {rec.label}`
	local tab_name: string? = nil
	local tab_id = cx.session:tab_of(pane_id)
	if tab_id then
		for _, t in cx.session:tabs() do
			if t.id == tab_id then
				tab_name = t.name
				break
			end
		end
	end
	local running_line = if info.running then info.running.line else nil
	local last_line = if info.last then info.last.line else nil
	local owned = mentions(info.title, id)
		or mentions(tab_name, id)
		or mentions(info.program, id)
		or mentions(running_line, id)
		or mentions(last_line, id)
		or mentions(info.title, compact_title)
		or mentions(tab_name, compact_title)
		or mentions(agent_command(cx, pane_id), id)
	if owned then
		verified[pane_id] = id
		return "owned"
	end
	return "uncertain"
end

local function drop_stale_record(pane_id: number, rec: PaneRecord)
	verified[pane_id] = nil
	pending[pane_id] = nil
	done_since[pane_id] = nil
	-- Re-read so we never delete a record that was just rewritten for a different delegate.
	local now_rec = read_record(pane_id)
	if now_rec and now_rec.delegate_id == rec.delegate_id and now_rec.turn == rec.turn then
		pcall(tern.fs.remove, `{now_rec.state_dir}/panes/{pane_id}.json`)
		tern.log.info(`orchestrator: removed stale pane record {pane_id} ({rec.delegate_id})`)
	end
end

local function pick_color(used: { [TabColor]: boolean }): TabColor
	for offset = 0, #PALETTE - 1 do
		local idx = ((next_color_idx - 1 + offset) % #PALETTE) + 1
		local c = PALETTE[idx]
		if not used[c] then
			next_color_idx = (idx % #PALETTE) + 1
			return c
		end
	end
	local c = PALETTE[next_color_idx]
	next_color_idx = (next_color_idx % #PALETTE) + 1
	return c
end

local function index_tabs(cx: WindowCx): { [number]: TabInfo }
	local by_id: { [number]: TabInfo } = {}
	for _, t in cx.session:tabs() do
		by_id[t.id] = t
	end
	return by_id
end

-- "<delegate>/<pane>" of delegates already made a card, or left in the tab the owner opened. Each is
-- placed once, so one the owner takes out of the deck stays out. Saved, because a reload forgets.
local function placed_keys(): { [string]: boolean }
	local keys: { [string]: boolean } = {}
	local ok_kv, saved = pcall(tern.kv.get, "placed")
	if ok_kv and type(saved) == "table" then
		for key in saved :: { [any]: any } do
			if type(key) == "string" then
				keys[key] = true
			end
		end
	end
	return keys
end

local function place_key(pane_id: number, rec: PaneRecord): string
	return `{rec.delegate_id}/{pane_id}`
end

local function pane_record_exists(pane: string): boolean
	for _, dir in STATE_DIRS do
		if file_exists(`{dir}/panes/{pane}.json`) then
			return true
		end
	end
	return false
end

local function set_placed(pane_id: number, rec: PaneRecord, yes: boolean)
	local keys = placed_keys()
	for key in keys do
		local pane = string.match(key, "/(%d+)$")
		if pane == nil or not pane_record_exists(pane) then
			keys[key] = nil
		end
	end
	keys[place_key(pane_id, rec)] = if yes then true else nil
	pcall(tern.kv.set, "placed", keys)
end

local function shut_down(rec: PaneRecord): boolean
	return file_exists(`{rec.state_dir}/jobs/{rec.delegate_id}/shutdown`)
end

-- Who leads a pane's delegates now: its chat may have been moved on, more than once.
local function lead_of(pane_id: number?): number?
	local steps = 0
	while pane_id and moved[pane_id] and steps < 20 do
		pane_id = moved[pane_id]
		steps += 1
	end
	return pane_id
end

local function agent_busy(cx: any, pane_id: number): boolean
	local ok, agents = pcall(function()
		return cx.agents:list()
	end)
	if ok and type(agents) == "table" then
		for _, agent in agents do
			if agent.pane == pane_id then
				return agent.state == "working" or agent.state == "waiting_input"
			end
		end
	end
	return false
end

-- Parks an old lead's tab once its last answer is out. Returns true when there is nothing more to do.
local function park_old_lead(cx: WindowCx, old: number, new: number): boolean
	local info = cx.session:pane(old)
	if info and info.parked then
		local since = parked_at[old] or os.time()
		parked_at[old] = since
		return os.time() - since >= SETTLE_S
	end
	local tab_id = cx.session:tab_of(old)
	local tab = if tab_id then index_tabs(cx)[tab_id] else nil
	if not tab or agent_busy(cx, old) then
		return false
	end
	if tab.panes > 1 then
		return true
	end
	local ok, parked, why = pcall(function(): (boolean, string?)
		local focused = cx.session:focused()
		if focused and cx.session:tab_of(focused) == tab_id then
			cx.layout:focus(new) -- the owner follows the chat
		end
		return cx.layout:park(old)
	end)
	if ok and parked then
		parked_at[old] = os.time()
		return false
	end
	tern.log.warn(`orchestrator: moved chat {old} stays a tab:`, tostring(if ok then why else parked))
	return true
end

-- Reads the notes chat_handoff leaves. Returns true when a lead's cards have changed.
local function sync_moved(cx: WindowCx, live: { [number]: boolean }): boolean
	local next_moved: { [number]: number } = {}
	local function moved_on(pane_id: number): boolean
		for _, dir in STATE_DIRS do
			if file_exists(`{dir}/moved/{pane_id}.json`) then
				return true
			end
		end
		return false
	end
	for _, dir in STATE_DIRS do
		local moved_dir = dir .. "/moved"
		local ok, files = pcall(tern.fs.list, moved_dir)
		for _, file in if ok and type(files) == "table" then files else {} do
			local old = tonumber(string.match(tostring(file), "^(%d+)%.json$") or "")
			local path = `{moved_dir}/{file}`
			local doc = if old then read_json_file(path, 4096) else nil
			if not old or type(doc) ~= "table" or type(doc.to) ~= "number" or type(doc.at) ~= "number" then
				continue
			end
			local late = os.time() - doc.at > MOVE_WITHIN_S
			if not live[old] then
				if live[doc.to] or moved_on(doc.to) then
					next_moved[old] = doc.to -- closed, but its delegates still have a lead
				elseif late then
					pcall(tern.fs.remove, path)
				end
				continue
			end
			if live[doc.to] and not doc.placed and not late and cards_enabled and park_old_lead(cx, old, doc.to) then
				doc.placed = true
				pcall(tern.fs.write, path, tern.json.encode(doc))
			end
			if (live[doc.to] or moved_on(doc.to)) and not cx.session:tab_of(old) then
				next_moved[old] = doc.to
			end
		end
	end
	moved = next_moved
	local seen = {}
	for old in moved do
		table.insert(seen, `{old}{if live[old] then "" else "x"}>{cx.session:tab_of(lead_of(old) :: number) or 0}`)
	end
	table.sort(seen)
	local now = table.concat(seen, " ")
	local changed = now ~= moved_seen
	moved_seen = now
	return changed
end

-- The session a delegate has to move to first: its parent's, when that is another one.
local function parent_session(cx: WindowCx, rec: PaneRecord, tab: TabInfo): number?
	local lead = lead_of(rec.parent_pane)
	local parent_tab_id = if lead then cx.session:tab_of(lead) else nil
	local parent_tab = if parent_tab_id then index_tabs(cx)[parent_tab_id] else nil
	return if parent_tab and parent_tab.session ~= tab.session then parent_tab.session else nil
end

-- Turns a delegate's new background tab into a card, once. If Tern refuses, it stays a tab.
local function make_card(cx: WindowCx, pane_id: number, rec: PaneRecord)
	if not cards_enabled or placed_keys()[place_key(pane_id, rec)] then
		return
	end
	local info = cx.session:pane(pane_id)
	if info and info.parked then
		-- When another tab opens at the same moment, Tern brings the pane back. Watch until it stays.
		local since = parked_at[pane_id] or os.time()
		parked_at[pane_id] = since
		if os.time() - since >= SETTLE_S then
			set_placed(pane_id, rec, true)
		end
		return
	end
	local tab_id = cx.session:tab_of(pane_id)
	local tab = if tab_id then index_tabs(cx)[tab_id] else nil
	if not tab then
		return -- Tern lists a new pane a moment before its tab: try again
	end
	local focused = cx.session:focused()
	local in_view = focused ~= nil and cx.session:tab_of(focused) == tab_id
	if tab.panes > 1 or in_view then
		set_placed(pane_id, rec, true)
		return
	end
	local ok, parked, why = pcall(function(): (boolean, string?)
		local session = parent_session(cx, rec, tab)
		if session then -- each session has its own deck
			cx.layout:move_to_new_tab(pane_id, session, { focus = false })
		end
		return cx.layout:park(pane_id)
	end)
	if ok and parked then
		parked_at[pane_id] = os.time()
	else
		tern.log.warn(`orchestrator: {rec.delegate_id} stays a tab:`, tostring(if ok then why else parked))
		set_placed(pane_id, rec, true)
	end
end

local function tally_text(counts: { [string]: number }): string
	local parts: { string } = {}
	for _, mark in MARK_ORDER do
		if counts[mark] then
			table.insert(parts, `{mark}{counts[mark]}`)
		end
	end
	return table.concat(parts, " ")
end

local function sync_tabs(cx: WindowCx, force_scan: boolean?)
	if syncing then
		return
	end
	syncing = true

	local ok, err = pcall(function()
		local panes = cx.session:panes()
		local live_set: { [number]: boolean } = {}
		local fresh_records: { [number]: PaneRecord } = {}
		local changed = force_scan == true

		for _, p in panes do
			live_set[p.pane] = true
		end
		if sync_moved(cx, live_set) then
			changed = true
		end

		for _, p in panes do
			local pid = p.pane
			local prev_rec = pane_records[pid]
			local misses = non_delegate_panes[pid] or 0
			-- Always re-read known delegate panes (for live status updates), panes whose ownership
			-- is still unconfirmed, and newly seen panes (for the first ~3 polls to cover the race
			-- between `tern new tab` and pane JSON write).
			if force_scan or prev_rec ~= nil or pending[pid] or misses < 3 then
				local rec = read_record(pid)
				if rec then
					non_delegate_panes[pid] = nil
					if verified[pid] ~= nil and verified[pid] ~= rec.delegate_id then
						verified[pid] = nil -- the pane now claims another delegate: verify afresh
					end
					local verdict = ownership(cx, pid, rec)
					if verdict == "owned" then
						pending[pid] = nil
						fresh_records[pid] = rec
						make_card(cx, pid, rec)
						local spot = cx.session:tab_of(pid) or 0
						if
							prev_rec == nil
							or spots[pid] ~= spot
							or prev_rec.status ~= rec.status
							or prev_rec.label ~= rec.label
							or prev_rec.parent_pane ~= rec.parent_pane
							or prev_rec.delegate_id ~= rec.delegate_id
							or prev_rec.turn ~= rec.turn
						then
							changed = true
						end
						spots[pid] = spot
					elseif verdict == "stale" then
						drop_stale_record(pid, rec)
						non_delegate_panes[pid] = 3 -- stop rescanning until a new record shows up on force_scan
						if prev_rec ~= nil then
							changed = true
						end
					else
						-- Not provably ours yet (worker still starting, or a reused pane id): keep
						-- re-reading, but never group or close it.
						pending[pid] = true
						if prev_rec ~= nil then
							changed = true
						end
					end
				else
					if prev_rec and not cx.session:tab_of(pid) and shut_down(prev_rec) then
						-- `delegate_stop` closed it, but `tern close` leaves a parked pane's card.
						pcall(function()
							cx.layout:close(pid)
						end)
						changed = true
					end
					pending[pid] = nil
					non_delegate_panes[pid] = misses + 1
				end
			end
		end

		-- Prune closed panes from caches and mark changed if a tracked delegate disappeared.
		for pid in non_delegate_panes do
			if not live_set[pid] then
				non_delegate_panes[pid] = nil
			end
		end
		for pid in verified do
			if not live_set[pid] then
				verified[pid] = nil
			end
		end
		for pid in pending do
			if not live_set[pid] then
				pending[pid] = nil
			end
		end
		for pid in pane_records do
			if not live_set[pid] then
				changed = true
				spots[pid] = nil
				parked_at[pid] = nil
			end
		end

		pane_records = fresh_records

		if not changed then
			return
		end

		local tabs_by_id = index_tabs(cx)

		-- Group live child delegate panes by their originating parent tab.
		local groups: { [number]: { { pane: number, tab: number, rec: PaneRecord } } } = {}
		local orphan_views: { [number]: ChildView } = {}
		local counts: { [number]: { [string]: number } } = {}

		for pane_id, rec in fresh_records do
			local child_tab_id = cx.session:tab_of(pane_id)
			local child_tab = if child_tab_id then tabs_by_id[child_tab_id] else nil
			local lead = lead_of(rec.parent_pane)
			local parent_tab_id = if lead then cx.session:tab_of(lead) else nil
			if not child_tab_id then -- a card
				if parent_tab_id then
					local mark = STATUS_MARK[rec.status] or "●"
					local count = counts[parent_tab_id] or {}
					count[mark] = (count[mark] or 0) + 1
					counts[parent_tab_id] = count
				end
			elseif child_tab_id == parent_tab_id or (child_tab and child_tab.panes > 1) then
				-- Taken out beside its parent or into another shared tab, which keeps its own name.
				continue
			elseif parent_tab_id then
				local parent_tab = tabs_by_id[parent_tab_id]
				-- If delegate landed in another session, move it into parent's session without stealing focus.
				if parent_tab and child_tab and child_tab.session ~= parent_tab.session then
					local moved_tab = cx.layout:move_to_new_tab(pane_id, parent_tab.session, { focus = false })
					if moved_tab then
						child_tab_id = moved_tab
						tabs_by_id = index_tabs(cx)
					end
				end
				if not groups[parent_tab_id] then
					groups[parent_tab_id] = {}
				end
				table.insert(groups[parent_tab_id], { pane = pane_id, tab = child_tab_id, rec = rec })
			else
				orphan_views[child_tab_id] = {
					record = rec,
					parent_tab = 0,
					is_last = true,
				}
			end
		end

		for old in moved do
			local tab_id = cx.session:tab_of(lead_of(old) :: number)
			if tab_id and live_set[old] then
				local count = counts[tab_id] or {}
				count[MOVED_MARK] = (count[MOVED_MARK] or 0) + 1
				counts[tab_id] = count
			end
		end

		-- Track colors currently used by active parent groups.
		local used_colors: { [TabColor]: boolean } = {}
		for ptab, c in parent_colors do
			if groups[ptab] then
				used_colors[c] = true
			end
		end

		local next_views: { [number]: ChildView } = {}
		for tid, v in orphan_views do
			next_views[tid] = v
		end

		-- Attach each group: color parent + children, and order children right after parent.
		for parent_tab_id, members in groups do
			table.sort(members, function(a, b)
				local ta = a.rec.created_at or 0
				local tb = b.rec.created_at or 0
				if ta ~= tb then
					return ta < tb
				end
				return a.pane < b.pane
			end)

			local parent_tab = tabs_by_id[parent_tab_id]
			if parent_tab then
				local group_color = parent_tab.color or parent_colors[parent_tab_id]
				if not group_color then
					group_color = pick_color(used_colors)
					auto_colored_parents[parent_tab_id] = group_color
					pcall(function()
						cx.layout:color_tab(parent_tab_id, group_color)
					end)
				end
				parent_colors[parent_tab_id] = group_color
				used_colors[group_color] = true

				for idx, member in members do
					local mtab = tabs_by_id[member.tab]
					if mtab and mtab.color ~= group_color then
						pcall(function()
							cx.layout:color_tab(member.tab, group_color)
						end)
					end
					local ptab_now = tabs_by_id[parent_tab_id]
					local ctab_now = tabs_by_id[member.tab]
					if ptab_now and ctab_now and ptab_now.session == ctab_now.session then
						local desired = ptab_now.position + idx
						if ctab_now.position ~= desired then
							local target_pos = if ctab_now.position < ptab_now.position
								then ptab_now.position + idx - 1
								else desired
							pcall(function()
								cx.layout:order_tab(member.tab, target_pos)
							end)
							tabs_by_id = index_tabs(cx)
						end
					end
					next_views[member.tab] = {
						record = member.rec,
						parent_tab = parent_tab_id,
						is_last = idx == #members,
					}
				end
			end
		end

		-- Clean up auto-assigned colors on parent tabs whose delegates are all closed.
		for ptab, color in auto_colored_parents do
			if not groups[ptab] then
				local tab_info = tabs_by_id[ptab]
				if tab_info and tab_info.color == color then
					pcall(function()
						cx.layout:color_tab(ptab, nil)
					end)
				end
				auto_colored_parents[ptab] = nil
				parent_colors[ptab] = nil
			end
		end
		for ptab in parent_colors do
			if not groups[ptab] then
				parent_colors[ptab] = nil
			end
		end

		child_views = next_views
		local next_tallies: { [number]: string } = {}
		for ptab, count in counts do
			next_tallies[ptab] = tally_text(count)
		end
		tallies = next_tallies
		tern.chrome.refresh()
	end)

	syncing = false
	if not ok then
		tern.log.warn("orchestrator sync_tabs failed:", tostring(err))
	end
end

local function schedule_sync(delay_ms: number)
	tern.timer(delay_ms, function(cx)
		if cx then
			sync_tabs(cx)
		end
	end)
end

local function schedule_debounced()
	if scheduled_fast then
		return
	end
	scheduled_fast = true
	tern.timer(120, function(cx)
		scheduled_fast = false
		if cx then
			sync_tabs(cx)
		end
	end)
end

-- Clip to at most max_bytes without splitting a UTF-8 sequence (backs off continuation bytes).
local function clip_utf8(s: string, max_bytes: number): string
	if #s <= max_bytes then
		return s
	end
	local cut = max_bytes
	local back = 0
	while cut > 0 and back < 3 do
		local nxt = string.byte(s, cut + 1)
		if nxt == nil or nxt < 0x80 or nxt > 0xBF then
			break
		end
		cut -= 1
		back += 1
	end
	return string.sub(s, 1, cut)
end

-- Pure tab title formatter: nested tree connectors + live status mark for delegate tabs, and a
-- count of its cards before a parent's own name, where a long name can't cut it off.
tern.chrome.tab_title(function(tab: TabInfo): string?
	local view = child_views[tab.id]
	if not view then
		local tally = tallies[tab.id]
		local name = if tab.name and tab.name ~= "" then tab.name else tab.title
		return if tally and name and name ~= "" then `{tally}  {name}` else nil
	end
	local rec = view.record
	local mark = STATUS_MARK[rec.status] or "●"
	local branch = if view.parent_tab == 0 then "" elseif view.is_last then "└ " else "├ "
	local label = rec.label
	if #label > 34 then
		label = clip_utf8(label, 33) .. "…"
	end
	return `{branch}{mark} {rec.provider} · {label}`
end)

local function close_delegate_pane(cx: WindowCx, pane_id: number, rec: PaneRecord)
	done_since[pane_id] = nil
	verified[pane_id] = nil
	pcall(tern.fs.write, `{rec.state_dir}/jobs/{rec.delegate_id}/shutdown`, "")
	pcall(tern.fs.remove, `{rec.state_dir}/panes/{pane_id}.json`)
	pcall(function()
		cx.layout:close(pane_id)
	end)
end

local function next_turn_queued(rec: PaneRecord): boolean
	return file_exists(`{rec.state_dir}/jobs/{rec.delegate_id}/turn-{rec.turn + 1}/spec.json`)
end

-- Last-moment checks before a raw close: fresh record from disk, same delegate and turn, an
-- allowed finished status, not focused, no follow-up turn queued, and live ownership.
local function safe_to_close(
	cx: WindowCx,
	pane_id: number,
	rec: PaneRecord,
	allowed: { [string]: boolean }
): boolean
	if cx.session:focused() == pane_id then
		return false
	end
	local fresh = read_record(pane_id)
	if not fresh then
		return false
	end
	if not allowed[fresh.status] or fresh.delegate_id ~= rec.delegate_id or fresh.turn ~= rec.turn then
		return false
	end
	if next_turn_queued(fresh) then
		return false
	end
	local verdict = ownership(cx, pane_id, fresh)
	if verdict == "stale" then
		drop_stale_record(pane_id, fresh)
		return false
	end
	return verdict == "owned"
end

local COMPLETED_ONLY: { [string]: boolean } = { completed = true }
local FINISHED: { [string]: boolean } = { completed = true, failed = true, stopped = true }

local function check_auto_close(cx: WindowCx)
	if not auto_close_enabled or AUTO_CLOSE_DELAY_S <= 0 then
		table.clear(done_since)
		return
	end
	local focused = cx.session:focused()
	local shown_tab = if focused then cx.session:tab_of(focused) else nil
	local now = os.time()
	for pid in done_since do
		if not pane_records[pid] then
			done_since[pid] = nil
		end
	end
	local to_close: { { pane: number, rec: PaneRecord } } = {}
	for pane_id, rec in pane_records do
		if rec.status == "completed" then
			if focused == pane_id or (shown_tab and cx.session:tab_of(pane_id) == shown_tab) then
				-- User is reading this delegate, or has it beside its parent: pause until they leave.
				done_since[pane_id] = nil
			else
				local mark = done_since[pane_id]
				if not mark or mark.delegate_id ~= rec.delegate_id or mark.turn ~= rec.turn then
					-- New delegate in this pane, or a follow-up turn finished: restart the countdown.
					done_since[pane_id] = { delegate_id = rec.delegate_id, turn = rec.turn, since = now }
				elseif now - mark.since >= AUTO_CLOSE_DELAY_S then
					table.insert(to_close, { pane = pane_id, rec = rec })
				end
			end
		else
			done_since[pane_id] = nil
		end
	end
	for _, item in to_close do
		if safe_to_close(cx, item.pane, item.rec, COMPLETED_ONLY) then
			close_delegate_pane(cx, item.pane, item.rec)
		else
			done_since[item.pane] = nil
		end
	end
end

local function start_poll()
	if poll_started then
		return
	end
	poll_started = true
	local function tick(cx: WindowCx?)
		if cx then
			sync_tabs(cx, false)
			check_auto_close(cx)
		end
		tern.timer(900, tick)
	end
	tern.timer(900, tick)
end

-- Window lifecycle hooks.
tern.on("window_start", function(cx)
	sync_tabs(cx, true)
	check_auto_close(cx)
	start_poll()
end)

tern.on("focus", function(_ev, cx)
	check_auto_close(cx)
end)

tern.on("pane_created", function(_ev, cx)
	sync_tabs(cx, true)
	-- Retry briefly to cover the window between `tern new tab` and `jobs.py` writing the pane JSON.
	schedule_sync(250)
	schedule_sync(800)
end)

tern.on("tab_created", function(_ev, cx)
	sync_tabs(cx, true)
	schedule_sync(250)
end)

tern.on("pane_closed", function(_ev, cx)
	sync_tabs(cx, true)
end)

tern.on("tab_closed", function(_ev, cx)
	sync_tabs(cx, true)
end)

tern.on("title", function(_ev, _cx)
	schedule_debounced()
end)

tern.on("agent_state", function(_ev, _cx)
	schedule_debounced()
end)

tern.on("agent_finished", function(_ev, _cx)
	schedule_debounced()
end)

-- Palette commands.
tern.command({
	id = "regroup",
	title = "Re-group delegate tabs",
	icon = "branch",
	run = function(cx)
		sync_tabs(cx, true)
		cx:toast("info", "Delegate tabs synced")
	end,
})

tern.command({
	id = "focus-parent",
	title = "Focus parent orchestrator tab",
	icon = "branch",
	run = function(cx)
		local pane = cx.session:focused()
		if not pane then
			return
		end
		local rec = pane_records[pane] or read_record(pane)
		local lead = if rec then lead_of(rec.parent_pane) else moved[pane]
		if lead and cx.session:tab_of(lead) then
			cx.layout:focus(lead)
		else
			cx:toast("info", "Not on a delegate tab with an open parent")
		end
	end,
})

tern.command({
	id = "close-finished",
	title = "Close finished delegate tabs",
	icon = "check",
	run = function(cx)
		sync_tabs(cx, true)
		local focused = cx.session:focused()
		local focused_tab = if focused then cx.session:tab_of(focused) else nil
		local closed = 0
		for pane_id, rec in pane_records do
			local done = rec.status == "completed" or rec.status == "failed" or rec.status == "stopped"
			if done then
				local parent_tab = if rec.parent_pane then cx.session:tab_of(rec.parent_pane) else nil
				local matches_focus = (focused_tab == nil) or (parent_tab == focused_tab) or (cx.session:tab_of(pane_id) == focused_tab)
				if matches_focus and safe_to_close(cx, pane_id, rec, FINISHED) then
					close_delegate_pane(cx, pane_id, rec)
					closed += 1
				end
			end
		end
		if closed == 0 then
			-- Fallback: close any finished delegate tab in the window.
			for pane_id, rec in pane_records do
				if FINISHED[rec.status] and safe_to_close(cx, pane_id, rec, FINISHED) then
					close_delegate_pane(cx, pane_id, rec)
					closed += 1
				end
			end
		end
		cx:toast("info", if closed > 0 then `Closed {closed} finished delegate tab(s)` else "No finished delegate tabs")
	end,
})

tern.command({
	id = "toggle-cards",
	title = "Toggle delegates as cards or tabs",
	icon = "branch",
	run = function(cx)
		cards_enabled = not cards_enabled
		pcall(tern.kv.set, "cards", cards_enabled)
		for pane_id, rec in pane_records do
			if cards_enabled then
				set_placed(pane_id, rec, false)
			elseif cx.session:tab_of(pane_id) == nil then
				pcall(function()
					cx.layout:move_to_new_tab(pane_id, nil, { focus = false })
				end)
			end
		end
		sync_tabs(cx, true)
		cx:toast("info", if cards_enabled then "Delegates open as cards (Parked panes)" else "Delegates open as tabs")
	end,
})

tern.command({
	id = "toggle-auto-close",
	title = "Toggle auto-close finished delegate tabs",
	icon = "check",
	run = function(cx)
		auto_close_enabled = not auto_close_enabled
		pcall(tern.kv.set, "auto_close", auto_close_enabled)
		if not auto_close_enabled then
			table.clear(done_since)
		end
		cx:toast(
			"info",
			if auto_close_enabled
				then `Auto-close enabled ({AUTO_CLOSE_DELAY_S}s after completion)`
				else "Auto-close disabled (tabs stay open)"
		)
	end,
})

start_poll()
