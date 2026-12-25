// Tests limits.luau and window.luau outside Tern: node test.mjs
// Needs the `luau` runner (github.com/luau-lang/luau releases) on PATH, or its path in LUAU.
import { execFileSync } from "node:child_process";
import { mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { fileURLToPath } from "node:url";

const here = fileURLToPath(new URL(".", import.meta.url));
const read = (name) => readFileSync(join(here, name), "utf8").replace(/\r\n/g, "\n");

const harness = String.raw`
local h = { now = 0, files = {}, asked = {}, agents = {}, timers = {}, handlers = {}, seq = 0 }
-- Tern's os works in local time. The luau runner reads tables as UTC, so shift it here.
local real_os = os
local os = {
	time = function(t) return if t then real_os.time(t) + UTC_BEHIND_S else h.now end,
	date = function(f, t) return real_os.date("!" .. f, t - UTC_BEHIND_S) end,
}
local function at(day, hour, min) return TIMES[day .. "-" .. hour] + min * 60 end
local function copy(v)
	if type(v) ~= "table" then return v end
	local out = {}
	for k, x in v do out[k] = copy(x) end
	return out
end
local cx = {
	agents = {
		list = function() if h.list_fails then error("busy") end return h.agents end,
		ask = function(_, pane, text) table.insert(h.asked, pane .. ":" .. text) end,
	},
	notify = function() return true end,
	toast = function() end,
	session = {
		tabs = function() return h.tabs or {} end,
		panes = function() return h.panes or {} end,
	},
	layout = {
		name_tab = function(_, id, name)
			for _, t in h.tabs do if t.id == id then t.name = name end end
		end,
		order_tab = function(_, id, position)
			h.moves += 1
			local from
			for i, t in h.tabs do if t.id == id then from = i end end
			table.insert(h.tabs, position, table.remove(h.tabs, from))
			for i, t in h.tabs do t.position = i end
		end,
	},
}
local tern = {
	plugin = { data = "data", dir = "C:\\work\\centaur\\tern-plugins\\sessions" },
	json = { encode = copy, decode = copy },
	fs = {
		exists = function(p) return h.files[p] ~= nil end,
		read = function(p) if h.files[p] == nil then error("missing") end return h.files[p] end,
		write = function(p, v) h.files[p] = v end,
		remove = function(p) h.files[p] = nil end,
		mkdir = function() end,
		list = function(dir)
			local out = {}
			for p in h.files do
				if string.sub(p, 1, #dir + 1) == dir .. "/" then table.insert(out, string.sub(p, #dir + 2)) end
			end
			return out
		end,
	},
	kv = { set = function(k, v) h.kv = h.kv or {}; h.kv[k] = copy(v) end },
	timer = function(_, f) h.next = f end,
	on = function() end,
	command = function() end,
}
function h.request(req) h.seq += 1; h.files["data/requests/" .. h.seq .. ".json"] = req end
function h.agent(pane, state, text)
	h.agents = { { pane = pane, state = state, last_message = text, command = "claude", model = "opus", cwd = "x" } }
end
function h.tick() h.now += 1; h.next(cx) end
function h.run_until(t)
	while h.now < t do
		h.now = math.min(t, h.now + 20)
		h.next(cx)
	end
end
function h.reload(schedule, load)
	schedule.auto, schedule.items, schedule.handled = false, {}, {}
	load()
end
function h.reset(now) h.now = now; h.files = {}; h.asked = {}; h.agents = {} end
`;

// December 2026 in this machine's time zone, from node rather than Luau.
const times = [];
for (let day = 23; day <= 28; day++)
	for (let hour = 0; hour < 24; hour++) times.push(`["${day}-${hour}"]=${new Date(2026, 11, day, hour).getTime() / 1000}`);

const source = [
	`local UTC_BEHIND_S = ${new Date(2026, 11, 23).getTimezoneOffset() * 60}\nlocal TIMES = {${times.join(",")}}`,
	harness,
	`local limits = (function()\n${read("limits.luau")}\nend)()`,
	read("window.luau").replace('local limits = require("./limits")\n', ""),
	read("window_test.luau"),
].join("\n");

const dir = mkdtempSync(join(tmpdir(), "tern-inbox-"));
try {
	writeFileSync(join(dir, "bundle.luau"), source);
	process.stdout.write(execFileSync(process.env.LUAU || "luau", [join(dir, "bundle.luau")], { encoding: "utf8" }));
} catch (e) {
	process.stdout.write((e.stdout || "") + (e.stderr || e.message));
	process.exitCode = 1;
} finally {
	rmSync(dir, { recursive: true, force: true });
}
