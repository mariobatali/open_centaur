-- Runs plugin/window.luau against a made-up Tern window. test_plugin.py puts the plugin's own text
-- in `load_plugin`, so calling it again is what a reload does.
local real_print = print
local h: any = {}
local function copy(v: any): any
	if type(v) ~= "table" then
		return v
	end
	local out = {}
	for k, x in v do
		out[k] = copy(x)
	end
	return out
end

local function tab_with(pane: number): (any, number?)
	for i, t in h.tabs do
		if table.find(t.blocks, pane) then
			return t, i
		end
	end
	return nil, nil
end
local function take_out(pane: number)
	local t, i = tab_with(pane)
	if t then
		table.remove(t.blocks, table.find(t.blocks, pane))
		if #t.blocks == 0 then
			table.remove(h.tabs, i)
		end
	end
	h.deck[pane] = nil
end
local function new_tab(pane: number, session: number, name: string?): number
	h.last_tab += 1
	table.insert(h.tabs, { id = h.last_tab, session = session, name = name, title = "", blocks = { pane } })
	return h.last_tab
end

local cx: any = {
	agents = {
		list = function()
			local out = {}
			for pane, state in h.agents do
				table.insert(out, { pane = pane, state = state, command = h.argv[pane] })
			end
			return out
		end,
	},
	toast = function() end,
	session = {
		tabs = function()
			local out = {}
			for i, t in h.tabs do
				local tab = copy(t)
				tab.position, tab.panes, tab.blocks = i, #t.blocks, nil
				table.insert(out, tab)
			end
			return out
		end,
		panes = function()
			local out = {}
			for pane in h.titles do
				table.insert(out, { pane = pane })
			end
			return out
		end,
		pane = function(_, pane)
			return h.titles[pane] and { title = h.titles[pane], parked = h.deck[pane] ~= nil }
		end,
		tab_of = function(_, pane)
			local t = tab_with(pane)
			return t and t.id
		end,
		focused = function()
			return h.focused
		end,
	},
	layout = {
		park = function(_, pane)
			if h.refuses then
				return false, "no"
			end
			local session = tab_with(pane).session
			take_out(pane)
			h.deck[pane] = session
			return true
		end,
		move_to_new_tab = function(_, pane, session)
			local t = tab_with(pane)
			local home = session or (t and t.session) or h.deck[pane]
			take_out(pane)
			return new_tab(pane, home)
		end,
		close = function(_, pane)
			take_out(pane)
			h.titles[pane] = nil
		end,
		color_tab = function(_, id, color)
			for _, t in h.tabs do
				if t.id == id then
					t.color = color
				end
			end
		end,
		order_tab = function(_, id, position)
			for i, t in h.tabs do
				if t.id == id then
					table.insert(h.tabs, position, table.remove(h.tabs, i))
					return
				end
			end
		end,
		focus = function(_, pane)
			h.focused = pane
		end,
	},
}

local os = {
	time = function()
		return h.now
	end,
}
local tern: any = {
	plugin = { dir = "C:/orch/plugin" },
	getenv = function() end,
	json = { encode = copy, decode = copy },
	fs = {
		exists = function(p)
			return h.files[p] ~= nil
		end,
		list = function(dir)
			local out = {}
			for path in h.files do
				if string.sub(path, 1, #dir + 1) == dir .. "/" then
					table.insert(out, string.sub(path, #dir + 2))
				end
			end
			return out
		end,
		read = function(p)
			return if type(h.files[p]) == "table" then "json:" .. p else h.files[p]
		end,
		write = function(p, v)
			h.files[p] = v
		end,
		remove = function(p)
			h.files[p] = nil
		end,
	},
	kv = {
		get = function(k)
			return copy(h.kv[k])
		end,
		set = function(k, v)
			h.kv[k] = copy(v)
		end,
	},
	log = { warn = function(...) table.insert(h.warnings, table.concat({ ... }, " ")) end, info = function() end },
	chrome = {
		tab_title = function(f)
			h.title = f
		end,
		refresh = function() end,
	},
	timer = function(_, f)
		h.tick = f
	end,
	on = function(event, f)
		h.on[event] = f
	end,
	command = function(c)
		h.commands[c.id] = c.run
	end,
}
tern.json.decode = function(raw)
	return copy(h.files[string.sub(raw, 6)])
end

local load_plugin = function() --[[PLUGIN]] end

local LEAD = 10
local function record(pane: number, status: string, turn: number?)
	h.files[`C:/orch/.state/panes/{pane}.json`] = {
		delegate_id = `claude-{pane}`,
		pane = pane,
		parent_pane = LEAD,
		provider = "claude",
		label = `job {pane}`,
		status = status,
		turn = turn or 1,
		created_at = pane,
	}
end
-- A delegate as `tern new tab` opens it, in the session the window shows.
local function spawn(pane: number)
	new_tab(pane, 1, "↳ ● job")
	h.titles[pane] = `claude-{pane} · job {pane}`
	record(pane, "running")
end
local function reload()
	h.on, h.commands = {}, {}
	load_plugin()
	h.on.window_start(cx)
end
local function seconds(n: number)
	for _ = 1, n do
		h.now += 1
		h.tick(cx)
	end
end
local function titles(): string
	local out = {}
	for i, t in cx.session.tabs() do
		table.insert(out, h.title(t) or t.name or "?")
	end
	return table.concat(out, " | ")
end
local function cards(): string
	local out = {}
	for pane in h.deck do
		table.insert(out, pane)
	end
	table.sort(out)
	return table.concat(out, " ")
end
local function start(lead_session: number?)
	h = { agents = {}, argv = {}, tabs = {}, deck = {}, titles = { [LEAD] = "chat" }, files = {}, kv = {}, warnings = {}, on = {}, commands = {}, now = 100, last_tab = 0, focused = LEAD }
	new_tab(LEAD, lead_session or 1, "lead")
	reload()
end

local failures = 0
local function check(name: string, got: any, want: any)
	if got ~= want then
		failures += 1
		real_print(`FAIL {name}: got "{got}", want "{want}"`)
	end
end

-- Ten delegates add no tab, and the lead's own title counts them.
start()
for pane = 20, 29 do
	spawn(pane)
end
seconds(1)
check("ten are cards", titles(), "●10  lead")
check("the deck", cards(), "20 21 22 23 24 25 26 27 28 29")
record(20, "completed")
record(21, "failed")
seconds(2)
check("states are counted", titles(), "●8 ✗1 ✓1  lead")
seconds(12)
check("a done card closes, a failed one stays", titles(), "●8 ✗1  lead")
check("the lead keeps its color", h.tabs[1].color, nil)

-- Another tab opening at the same moment makes Tern bring a parked pane back.
start()
spawn(20)
seconds(1)
cx.layout:move_to_new_tab(20)
seconds(1)
check("parked again", titles(), "●1  lead")

-- One the owner takes out beside the lead stays there, and the tab stays the lead's.
start()
spawn(20)
spawn(21)
seconds(4)
h.deck[20] = nil
table.insert(h.tabs[1].blocks, 20)
seconds(3)
check("out beside the lead", titles(), "●1  lead")
reload()
seconds(3)
check("still out after a reload", titles(), "●1  lead")
record(20, "completed")
seconds(20)
check("open while in view", #h.tabs[1].blocks, 2)
new_tab(50, 1, "other")
h.titles[50] = "other"
h.focused = 50
seconds(12)
check("closed once out of view", #h.tabs[1].blocks, 1)

-- One taken out into its own tab is drawn under the lead, as tabs always were.
start()
spawn(20)
seconds(4)
cx.layout:move_to_new_tab(20)
seconds(3)
check("a tab again", titles(), "lead | └ ● claude · job 20")

-- The tab the owner is looking at is left alone, also after they leave it.
start()
spawn(20)
h.focused = 20
seconds(1)
h.focused = LEAD
seconds(2)
check("in view", titles(), "lead | └ ● claude · job 20")

-- Tern lists a new pane before its tab.
start()
h.titles[20] = "claude-20 · job 20"
record(20, "running")
seconds(1)
spawn(20)
seconds(1)
check("a card once it has a tab", titles(), "●1  lead")

-- `delegate_stop` ends the program and drops the record. Tern keeps showing the card.
start()
spawn(20)
spawn(21)
seconds(1)
h.files["C:/orch/.state/panes/20.json"] = nil
h.files["C:/orch/.state/jobs/claude-20/shutdown"] = ""
h.files["C:/orch/.state/panes/21.json"] = nil -- gone for some other reason: not ours to close
seconds(1)
check("a stopped card goes", cards(), "21")

-- One that fails at once is a card like the rest.
start()
spawn(20)
record(20, "failed")
seconds(1)
check("failed at once", titles(), "✗1  lead")

-- A pane that isn't provably the delegate's is never moved.
start()
spawn(20)
h.titles[20] = "vim"
seconds(3)
check("not ours", cards(), "")

-- Its title says only "claude" after a reload: the command it was opened with still names it.
start()
spawn(20)
h.titles[20], h.agents[20], h.argv[20] = "claude", "working", "python -m worker .state/jobs/claude-20/turn-1"
reload()
seconds(1)
check("known by its command", titles(), "●1  lead")

start()
h.refuses = true
spawn(20)
seconds(2)
check("refused", titles(), "lead | └ ● claude · job 20")
check("refused, said once", #h.warnings, 1)

-- Each session has its own deck.
start(2)
spawn(20)
seconds(1)
check("the lead's session", h.deck[20], 2)

-- Turned off, the cards come out and new ones stay tabs. Turned on, they go back.
start()
spawn(20)
spawn(21)
seconds(1)
h.commands["toggle-cards"](cx)
spawn(22)
seconds(1)
check("as tabs", titles(), "lead | ├ ● claude · job 20 | ├ ● claude · job 21 | └ ● claude · job 22")
reload()
seconds(1)
check("remembered", cards(), "")
h.commands["toggle-cards"](cx)
check("as cards", titles(), "●3  lead")

-- A chat moved to another lead: its old tab becomes a card of the new one, once its answer is out.
local function hand_over(old: number, new: number)
	h.titles[new] = `chat {new}`
	new_tab(new, 1, `lead {new}`)
	h.files[`C:/orch/.state/moved/{old}.json`] = { pane = old, to = new, chat = "claude-1", at = h.now }
end
start()
spawn(20)
seconds(1)
h.agents[LEAD] = "working"
hand_over(LEAD, 30)
seconds(3)
check("still answering", titles(), "●1  lead | lead 30")
check("not moved away yet", h.focused, LEAD)
h.agents[LEAD] = "idle"
seconds(1)
check("a card, and its helper is counted on the new tab", titles(), "●1 ↩1  lead 30")
check("the owner follows", h.focused, 30)
seconds(4)
hand_over(30, 40)
h.focused = 40
seconds(4)
check("moved on again", titles(), "●1 ↩2  lead 40")
reload()
seconds(1)
check("the same after a reload", titles(), "●1 ↩2  lead 40")
cx.layout:close(30)
seconds(1)
check("the one between is closed, the first still counts", titles(), "●1 ↩1  lead 40")
cx.layout:move_to_new_tab(LEAD)
h.tabs[#h.tabs].name = "lead"
seconds(3)
check("taken out, it stays out with its helper", titles(), "lead 40 | ●1  lead")

start()
spawn(20)
hand_over(LEAD, 30)
seconds(4)
cx.layout:close(LEAD)
seconds(1)
check("the old lead is closed, its helper is still counted", titles(), "●1  lead 30")

-- The owner is elsewhere: nothing pulls them away. And an old note moves nothing.
start()
new_tab(50, 1, "other")
h.titles[50] = "other"
h.focused = 50
hand_over(LEAD, 30)
seconds(1)
check("not pulled away", h.focused, 50)
check("parked behind their back", titles(), "other | ↩1  lead 30")
start()
hand_over(LEAD, 30)
h.now += 4000
seconds(2)
check("an old note", titles(), "lead | lead 30")

-- The new lead's tab is gone: the old one is left alone.
start()
hand_over(LEAD, 30)
cx.layout:close(30)
seconds(2)
check("nobody took over", titles(), "lead")

-- What is saved about panes that are gone goes too.
start()
spawn(20)
seconds(1)
record(20, "completed")
seconds(15)
spawn(21)
seconds(1)
local kept = 0
for _ in h.kv.placed do
	kept += 1
end
check("saved for live panes only", kept, 1)

-- Nested plugin also parks delegates written by an older sibling standalone tern_orchestrator.
tern.plugin.dir = "C:/ws/open_centaur/tern-orchestrator/plugin"
start()
h.titles[25] = "↳ ● claude · legacy (claude-25)"
h.files["C:/ws/tern_orchestrator/.state/panes/25.json"] = {
	delegate_id = "claude-25",
	pane = 25,
	parent_pane = LEAD,
	provider = "claude",
	label = "legacy",
	status = "running",
	turn = 1,
	created_at = 25,
}
new_tab(25, 1)
h.on.pane_created({}, cx)
seconds(1)
check("sibling state parked", cards(), "25")
check("sibling state tallied", titles(), "●1  lead")
tern.plugin.dir = "C:/orch/plugin"

real_print(if failures == 0 then "ok" else `{failures} failed`)
