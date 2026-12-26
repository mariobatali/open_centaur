-- Run with `node test.mjs`, which puts a stub `tern` and the real limits.luau + window.luau in front
-- of this file. `h` is the harness. `at(day, hour, minute)` is a December 2026 time on this machine's
-- clock, worked out by node, so the Luau date code is checked against something else.

local failures = 0
local function check(name: string, ok: any)
	if not ok then
		failures += 1
		print("FAIL " .. name)
	end
end

local NOON = at(23, 12, 0)

-- Real messages, copied from session logs in December 2026.
local CLAUDE_5H = "You've hit your 5-hour limit · resets 12:40pm (America/Los_Angeles)"
local CLAUDE_WEEK = "You've hit your weekly limit · resets Dec 28, 9am (America/Los_Angeles)"
local CLAUDE_WEEK_SOON = "You've hit your weekly limit · resets 9am (America/Los_Angeles)"
local CLAUDE_WEEK_AT_1240 = "You've hit your weekly limit · resets 12:40pm (America/Los_Angeles)"
local CODEX = "You’ve hit your usage limit. Upgrade to Pro (https://chatgpt.com/explore/pro), visit https://chatgpt.com/settings/usage to purchase more credits or try again at "
local CODEX_5H = CODEX .. "6:06 PM."
local CODEX_WEEK = CODEX .. "Dec 26th, 2026 3:55 PM."

local function reading(five: number, five_at: number, week: number, week_at: number): any
	return { { label = "5h", used = five, resets = five_at }, { label = "7d", used = week, resets = week_at } }
end
local USED_5H = reading(1, at(23, 12, 40), 0.4, at(28, 9, 0))
local USED_WEEK = reading(0.3, at(23, 12, 40), 0.99, at(28, 9, 0))
local ROOM = reading(0.6, at(23, 12, 40), 0.4, at(28, 9, 0))

-- limits.luau ------------------------------------------------------------------------------------

check("time: 5h", limits.inline_reset(CLAUDE_5H, NOON) == at(23, 12, 40))
check("time: week", limits.inline_reset(CLAUDE_WEEK, NOON) == at(28, 9, 0))
check("time: codex 5h", limits.inline_reset(CODEX_5H, NOON) == at(23, 18, 6))
check("time: codex week", limits.inline_reset(CODEX_WEEK, NOON) == at(26, 15, 55))
check("time: past is tomorrow's", limits.inline_reset("resets 9am", NOON) == at(24, 9, 0))
check("time: none", limits.inline_reset("all done", NOON) == nil)

check("auto: 5h", limits.auto_reset("claude", CLAUDE_5H, USED_5H, NOON) == at(23, 12, 40))
check("auto: spaces around it are fine", limits.auto_reset("claude", CLAUDE_5H .. "\n", USED_5H, NOON) == at(23, 12, 40))
local CLAUDE_5H_ACP = CLAUDE_5H .. "\nRequest failed -32003\n" .. CLAUDE_5H .. " · 51m 27s · 08:27 PM"
local CLAUDE_5H_ACP_SHORT = CLAUDE_5H .. " Request failed -32003 " .. CLAUDE_5H .. " · 2.7s · 08:56 PM"
local CLAUDE_5H_ERR_ONLY = "Request failed -32003 " .. CLAUDE_5H .. " · 2.7s · 08:56 PM"
check("auto: Tern ACP error + footer", limits.auto_reset("claude", CLAUDE_5H_ACP, USED_5H, NOON) == at(23, 12, 40))
check("auto: Tern ACP short duration footer", limits.auto_reset("claude", CLAUDE_5H_ACP_SHORT, USED_5H, NOON) == at(23, 12, 40))
check("auto: Tern ACP error-only + footer", limits.auto_reset("claude", CLAUDE_5H_ERR_ONLY, USED_5H, NOON) == at(23, 12, 40))
check("auto: prose inside fake footer still rejected", limits.auto_reset("claude", CLAUDE_5H .. " · 2.7s · I switched models · 08:56 PM", USED_5H, NOON) == nil)
check("auto: prose before Request failed still rejected", limits.auto_reset("claude", "The banner says: " .. CLAUDE_5H .. " Request failed -32003 " .. CLAUDE_5H, USED_5H, NOON) == nil)
check("provider: --typed=claude beats handoff prompt mentioning gemini",
	provider_of("Opus 5.6", "tern acp '--typed=claude' --model opus 'Take over chat gemini-10cd212a'") == "claude")
check("provider: --typed=agy beats handoff prompt mentioning codex and claude",
	provider_of("Gemini Neon", "tern acp '--typed=agy' --model gemini-4-neon 'Take over chat codex-123 and claude-456'") == "antigravity")
check("provider: model beats prompt without --typed",
	provider_of("Opus 5.6", "claude 'Take over chat gemini-10cd212a'") == "claude")
check("short_model: model beats handoff prompt mentioning codex",
	short_model("Opus 5.6", "tern acp '--typed=claude' 'Take over chat codex-123'") == "opus")
check("auto: another provider's error", limits.auto_reset("codex", CLAUDE_5H, USED_5H, NOON) == nil)
check("auto: Gemini never", limits.auto_reset("antigravity", CLAUDE_5H, USED_5H, NOON) == nil)
check("auto: provider unknown", limits.auto_reset(nil, CLAUDE_5H, USED_5H, NOON) == nil)
for _, windows in { reading(1, at(23, 12, 28), 1, at(23, 12, 40)), reading(1, at(23, 12, 40), 1, at(23, 12, 28)) } do
	check("auto: the latest of two used-up windows", limits.auto_reset("claude", CLAUDE_WEEK_AT_1240, windows, NOON) == at(23, 12, 40))
end
check("auto: week", limits.auto_reset("claude", CLAUDE_WEEK, USED_WEEK, NOON) == at(28, 9, 0))
check("auto: week, on its last day", limits.auto_reset("claude", CLAUDE_WEEK_SOON, reading(0, at(24, 1, 0), 1, at(24, 9, 0)), NOON) == at(24, 9, 0))
check("auto: codex 5h", limits.auto_reset("codex", CODEX_5H, reading(0.99, at(23, 18, 6), 0.5, at(26, 15, 55)), NOON) == at(23, 18, 6))
check("auto: codex week", limits.auto_reset("codex", CODEX_WEEK, reading(0.2, at(23, 18, 6), 1, at(26, 15, 55)), NOON) == at(26, 15, 55))
check("auto: a used-up 5h window doesn't answer for the week", limits.auto_reset("claude", CLAUDE_WEEK, USED_5H, NOON) == nil)
check("auto: not while there is room", limits.auto_reset("claude", CLAUDE_5H, ROOM, NOON) == nil)
check("auto: not without a reading", limits.auto_reset("claude", CLAUDE_5H, nil, NOON) == nil)
check("auto: an old stop is not today's", limits.auto_reset("claude", "You've hit your 5-hour limit · resets 3:10am (America/Los_Angeles)", USED_5H, NOON) == nil)
for _, prose in {
	"Usage limit reached is the label I added. The demo resets 12:40pm.",
	"Fixed the usage limit bar. It resets 12:40pm.",
	"You've hit your 5-hour limit · resets 12:40pm (America/Los_Angeles) is what it printed, so I switched models.",
	"The banner now says: You've hit your 5-hour limit · resets 12:40pm (America/Los_Angeles)",
	"You've hit your usage limit. You can switch accounts now or try again at 12:40 PM.",
	"Which option should I use? The other tab printed:\n" .. CLAUDE_5H,
	CLAUDE_5H .. "\n\nI switched models and finished the job.",
	"",
} do
	for _, provider in { "claude", "codex" } do
		check("auto: prose is not a stop: " .. prose, limits.auto_reset(provider, prose, USED_5H, NOON) == nil)
	end
end

check("auto: the latest, also when the error names the earlier one", limits.auto_reset("claude", CLAUDE_5H, reading(1, at(23, 12, 40), 1, at(23, 12, 50)), NOON) == at(23, 12, 50))
check("auto: never before the time in the error", limits.auto_reset("claude", CLAUDE_WEEK_AT_1240, reading(1, at(23, 12, 28), 0.85, at(23, 12, 40)), NOON) == at(23, 12, 40))

check("manual: used-up window first", limits.manual_reset(nil, USED_WEEK, false, NOON) == at(28, 9, 0))
check("manual: else the soonest", limits.manual_reset(CLAUDE_WEEK, ROOM, false, NOON) == at(23, 12, 40))
check("manual: else the text", limits.manual_reset(CLAUDE_5H, nil, false, NOON) == at(23, 12, 40))
check("manual: Gemini ignores the other pool", limits.manual_reset(nil, { { label = "Claude/GPT 5h", used = 1, resets = at(23, 13, 0) } }, true, NOON) == nil)

-- window.luau ------------------------------------------------------------------------------------

local function read_usage(windows: any)
	h.files[QUOTA_FILE] = { claude = { reading = { windows = windows } } }
	quota_cache.mtime_check = 0
end

local function start(auto: boolean, windows: any)
	h.reset(NOON)
	last_quota_refresh_req, quota_cache.mtime_check, quota_cache.doc = 0, 0, nil
	schedule.auto, schedule.items, schedule.handled = false, {}, {}
	table.clear(asked)
	read_usage(windows)
	h.request({ op = "auto", on = auto })
	h.tick()
end

-- The chat stopped on its 5-hour limit and a resume is armed for 12:41:30.
local function stopped()
	start(true, USED_5H)
	h.agent(1, "idle", CLAUDE_5H)
	h.tick()
	check("armed", schedule.items["1"] and schedule.items["1"].at == at(23, 12, 40) + 90)
end

start(false, USED_5H)
h.agent(1, "idle", CLAUDE_5H)
h.run_until(at(23, 13, 0))
check("off: nothing is sent", #h.asked == 0)

stopped()
h.run_until(at(23, 12, 41))
check("on: waits for the reset", #h.asked == 0)
h.run_until(at(23, 12, 43))
check("on: sends continue", #h.asked == 1 and h.asked[1] == "1:continue")
read_usage(USED_5H)
h.run_until(at(25, 13, 0))
check("on: only once while the same error stays on screen, for days", #h.asked == 1)

stopped()
h.run_until(at(23, 12, 43))
h.agent(1, "working", "Carrying on.")
h.tick()
local LATER = "You've hit your 5-hour limit · resets 5:40pm (America/Los_Angeles)"
read_usage(reading(1, at(23, 17, 40), 0.6, at(28, 9, 0)))
h.agent(1, "idle", LATER)
h.run_until(at(23, 17, 43))
check("on: a second stop is resumed too", #h.asked == 2)

-- After the reset the usage reading no longer shows the window as used up, so a stop that is dropped
-- in those 90 seconds can't be armed again.
for name, glitch in {
	["blank"] = function() h.agent(1, "idle", nil) end,
	["missing"] = function() h.agents = {} end,
} do
	for _, moment in { 30, 89 } do
		stopped()
		h.run_until(at(23, 12, 40) + moment)
		glitch()
		h.run_until(h.now + 25)
		check("on: nothing sent while " .. name, #h.asked == 0)
		h.agent(1, "idle", CLAUDE_5H)
		h.run_until(at(23, 12, 50))
		check("on: still resumed after being " .. name .. " for a moment", #h.asked == 1)
	end
	stopped()
	glitch()
	h.run_until(at(23, 14, 0))
	check("on: given up when " .. name .. " for good", schedule.items["1"] == nil and #h.asked == 0)
end

-- Everything the owner or the chat can do between arming and sending.
local changes: { [string]: () -> () } = {
	["finished with other work"] = function() h.agent(1, "idle", "Done with your new request.") end,
	["finished, talking about limits"] = function() h.agent(1, "idle", "Fixed the usage limit bar.") end,
	["asks the owner something"] = function() h.agent(1, "waiting_input", CLAUDE_5H) end,
	["became a delegate"] = function() h.files[DELEGATE_PANES .. "1.json"] = "{}" end,
	["closed"] = function() h.agents = {} end,
	["exited"] = function() h.agent(1, "exited", CLAUDE_5H) end,
	["auto switched off"] = function() h.request({ op = "auto", on = false }) end,
	["cancelled"] = function() h.request({ op = "cancel", pane = "1" }) end,
	["cancelled while missing from the list"] = function()
		h.agents = {}
		h.tick()
		h.request({ op = "cancel", pane = "1" })
		h.tick()
		h.agent(1, "idle", CLAUDE_5H)
	end,
}
for name, change in changes do
	stopped()
	change()
	h.run_until(at(24, 13, 0))
	check("on: nothing sent after: " .. name, #h.asked == 0)
	stopped()
	h.run_until(at(23, 12, 40) + 89)
	change()
	h.run_until(at(24, 13, 0))
	check("on: nothing sent after, at the last second: " .. name, #h.asked == 0)
end

for _, op in { "ask", "interrupt", "stop" } do
	stopped()
	h.run_until(at(23, 12, 40) + 88)
	h.agents = {}
	h.tick()
	h.request({ op = op, pane = "1", text = "do other task" })
	h.run_until(at(23, 12, 43))
	h.agent(1, "idle", CLAUDE_5H)
	h.run_until(at(24, 13, 0))
	check("on: " .. op .. " counts while the chat is missing from the list", #h.asked == 0)
end

stopped()
h.run_until(at(23, 12, 40) + 89)
h.request({ op = "ask", pane = "1", text = "do other task" })
h.run_until(at(24, 13, 0))
check("on: the owner's own message on the due tick wins", #h.asked == 1 and h.asked[1] == "1:do other task")

stopped()
h.run_until(at(23, 12, 40) + 80)
h.list_fails = true
h.run_until(at(23, 12, 50))
check("on: nothing sent while Tern can't list the chats", #h.asked == 0)
h.list_fails = false
h.agent(1, "idle", "Done with your new request.")
h.run_until(at(23, 13, 0))
check("on: nothing sent when the list is back and the chat has moved on", #h.asked == 0)

for _, op in { "cancel", "now" } do
	for name, glitch in {
		["an empty message"] = function() h.agent(1, "idle", nil) end,
		["an extra line break"] = function() h.agent(1, "idle", CLAUDE_5H .. "\n") end,
		["a delivery error"] = function() h.agents[1].delivery_error = "input not ready" end,
	} do
		stopped()
		h.request({ op = op, pane = "1" })
		h.tick()
		glitch()
		h.tick()
		h.agent(1, "idle", CLAUDE_5H)
		h.run_until(at(24, 13, 0))
		check("on: " .. op .. " still counts after " .. name, #h.asked == (if op == "now" then 1 else 0))
	end
end

stopped()
h.request({ op = "cancel", pane = "1" })
h.tick()
h.reload(schedule, load_schedule)
h.run_until(at(24, 13, 0))
check("on: a cancel survives a reload", #h.asked == 0)

stopped()
h.reload(schedule, load_schedule)
h.run_until(at(23, 12, 43))
check("on: an armed resume survives a reload", #h.asked == 1)

start(true, USED_5H)
h.files[SCHEDULE_FILE] = { auto = true, items = { ["1"] = { at = NOON + 60, msg = "old" } } }
schedule.items = {}
load_schedule()
h.agent(1, "idle", "Finished.")
h.run_until(at(23, 13, 0))
check("on: entries from an older version are dropped", #h.asked == 0)

start(true, ROOM)
h.agent(1, "idle", CLAUDE_5H)
h.tick()
check("on: asks for a newer reading", h.files[QUOTA_REFRESH_FILE] ~= nil and schedule.items["1"] == nil)
read_usage(USED_5H)
h.run_until(at(23, 12, 43))
check("on: then resumes", #h.asked == 1)

start(true, ROOM)
h.agent(1, "idle", CLAUDE_5H)
local asks = 0
for _ = 1, 600 do
	h.run_until(h.now + 20)
	if h.files[QUOTA_REFRESH_FILE] then
		asks += 1
		h.files[QUOTA_REFRESH_FILE] = nil
	end
end
check("on: an old stopped tab doesn't cause endless refreshes", asks > 0 and asks <= REFRESH_TRIES)

for _, op in { { op = "arm_in", seconds = 600 }, { op = "arm" } } do
	start(false, USED_5H)
	h.agent(1, "idle", CLAUDE_5H)
	h.tick()
	h.request({ op = op.op, pane = "1", seconds = op.seconds })
	h.run_until(at(23, 12, 43))
	check("manual: " .. op.op .. " works on quota-stopped chat with auto off", #h.asked == 1)
end
-- Counterfactual: normal finished or waiting chats (even prose mentioning quota!) cannot be armed or resumed.
for _, st in { "idle", "waiting_input" } do
	for _, msg in { "Finished the task cleanly.", "Fixed the usage limit bar; nothing left to push." } do
		for _, op in { { op = "arm" }, { op = "arm_in", seconds = 600 }, { op = "now" } } do
			start(false, USED_5H)
			h.agent(1, st, msg)
			h.tick()
			check("not limited on normal prose: " .. st, h.kv.agents.list[1].limited == false)
			h.request({ op = op.op, pane = "1", seconds = op.seconds })
			h.run_until(at(23, 13, 0))
			check("manual: " .. op.op .. " refused on normal " .. st .. " chat", schedule.items["1"] == nil and #h.asked == 0)
		end
	end
end
-- Manual schedule also clears if the chat moves on from its quota stop before reset.
start(false, USED_5H)
h.agent(1, "idle", CLAUDE_5H)
h.tick()
h.request({ op = "arm", pane = "1" })
h.tick()
check("manual: armed while limited", schedule.items["1"] ~= nil)
h.agent(1, "idle", "All done after switching accounts.")
h.run_until(at(23, 13, 0))
check("manual: cleared once chat moved on", schedule.items["1"] == nil and #h.asked == 0)

start(true, USED_5H)
h.agent(1, "idle", CLAUDE_5H)
h.tick()
h.request({ op = "now", pane = "1" })
h.run_until(at(24, 13, 0))
check("manual: Resume now sends once and auto leaves it", #h.asked == 1)

-- live tab name sync -----------------------------------------------------------------------------
start(false, ROOM)
h.tabs = {
	{ id = 10, session = 1, position = 1, pane = 1, panes = 1, name = "●2 ✗1  PENTA: victory" },
	{ id = 20, session = 1, position = 2, pane = 2, panes = 2, name = "Split tab" },
}
h.panes = { { pane = 1, tab = 10 }, { pane = 2, tab = 20 } }
h.agents = {
	{ pane = 1, state = "idle", last_message = "Ready.", command = "agy", model = "gemini-4-neon", cwd = "x" },
	{ pane = 2, state = "idle", last_message = "Ready.", command = "claude", model = "opus", cwd = "x" },
}
h.tick()
check("tab_name: synced and tally stripped", h.kv.agents.list[1].tab_name == "PENTA: victory")
check("tab_name: split tab stays nil", h.kv.agents.list[2].tab_name == nil)
h.tabs[1].name = "🛠️ centaur dev"
h.tick()
check("tab_name: rename propagates immediately", h.kv.agents.list[1].tab_name == "🛠️ centaur dev")

-- pinned pages -----------------------------------------------------------------------------------

local function tab_order(blocks: { string }): string
	h.reset(NOON)
	h.tabs, h.panes, h.moves = {}, {}, 0
	for i, block in blocks do
		local split = string.sub(block, 1, 1) == "+"
		table.insert(h.tabs, { id = i * 10, session = 1, position = i, pane = i, panes = if split then 2 else 1 })
		table.insert(h.panes, { pane = i, block = if split then string.sub(block, 2) else block })
	end
	h.tick()
	h.tick()
	local ids = {}
	for _, t in h.tabs do table.insert(ids, tostring(t.id)) end
	return table.concat(ids, " ") .. " / " .. h.moves
end
h.reset(NOON + 100)
h.files["data/pages/extra.json"] = { block = "extra.page", name = "Extra" }
pages_at = 0
h.files["data/pages/broken.json"] = { block = 5 }
h.tick()
check("pin: another plugin's page joins", table.concat(PINNED, " ") == "inbox.inbox quota.usage history.usage extra.page" and NAMES[4] == "Extra")
check("start: only inside the workspace", safe_start_cwd("C:\\Work") and safe_start_cwd("c:/work/centaur"))
check("start: nowhere else", not safe_start_cwd("C:\\") and not safe_start_cwd("C:\\workshop") and not safe_start_cwd("C:\\work\\..\\x")
	and not safe_start_cwd("C:\\work\\.git") and not safe_start_cwd("C:\\work\\Personal"))
check("pin: pages go on top in order", tab_order({ "", "extra.page", "history.usage", "", "quota.usage", "inbox.inbox" }) == "60 50 30 20 10 40 / 4")
check("pin: nothing moves once in order", tab_order({ "inbox.inbox", "quota.usage", "" }) == "10 20 30 / 0")
check("pin: a missing page leaves no gap", tab_order({ "", "extra.page" }) == "20 10 / 1")
tab_order({ "inbox.inbox", "quota.usage", "history.usage", "", "+extra.page" })
h.tabs[3].name = "my graph"
h.files["data/waiting"] = "2"
h.tick()
local names = {}
for _, t in h.tabs do table.insert(names, t.name or "-") end
check("pin: names, a count, and the owner's own name kept", table.concat(names, "|") == "Sessions (2)|Usage Limits|my graph|-|-")
h.files["data/waiting"] = "0"
h.tick()
check("pin: the count goes away", h.tabs[1].name == "Sessions")
check("pin: a split tab stays put", tab_order({ "", "+quota.usage", "inbox.inbox" }) == "30 10 20 / 1")

print(if failures == 0 then "all passed" else failures .. " failed")
if failures > 0 then
	error("tests failed")
end
