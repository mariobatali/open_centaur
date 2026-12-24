--!strict
-- Updates: shows what `centaur updates` finds, and runs it every few hours. Claude Code, Codex and
-- Antigravity are updated here, only while idle where that matters (updates.py decides). Tern on a
-- phone can't be reached, so its button opens the download on the device that tapped it.

local ui = tern.ui
local EVERY_S = 3 * 60 * 60
local APPLY_MAX_S = 30 * 60

local pages: { [any]: any } = {}
local checking = false

local function get(key: string, kind: string): any
	local ok, v = pcall(tern.kv.get, key)
	return if ok and type(v) == kind then v else nil
end
local function set(key: string, value: any)
	pcall(tern.kv.set, key, value)
end
local function auto(): boolean
	return get("auto", "boolean") ~= false
end
-- Saved, because an update outlives a reload of this plugin and must not be started twice.
local function applying(): boolean
	return os.time() - (get("applying", "number") or 0) < APPLY_MAX_S
end

local function render()
	for _, cx in pages do
		cx:render()
	end
end

-- Through the owner's shell, as in a tab: Tern's own PATH can lack what the shell's startup file adds.
local function shell(line: string): { string }
	if tern.runtime.os == "windows" then
		return { "pwsh", "-NoLogo", "-Command", line .. "; exit $LASTEXITCODE" }
	end
	return { tern.getenv("SHELL") or "/bin/sh", "-lc", line }
end

local function centaur(args: string, timeout_s: number, done: (string?, string?) -> ())
	local ok, why = pcall(tern.process.run, shell("centaur updates " .. args),
		{ cwd = tern.plugin.data, timeout_ms = timeout_s * 1000 }, function(r)
			if r.status == 0 then
				done(r.stdout, nil)
			else
				done(nil, string.sub(string.match(r.stderr or "", "[^\r\n]+") or "it stopped early", 1, 200))
			end
		end)
	if not ok then
		done(nil, string.sub(tostring(why), 1, 200))
	end
end

local function check(after: (() -> ())?)
	if checking then
		return
	end
	checking = true
	render()
	centaur("--json", 90, function(out, why)
		checking = false
		local ok, apps = pcall(tern.json.decode, string.match(out or "", "%[{.*}%]") or "") -- a startup file may print too
		local good = out and ok and type(apps) == "table"
		if good then
			set("apps", apps)
		end
		set("failed", if good then nil else why or "the answer couldn't be read")
		set("checked", os.time())
		render()
		if after and good then
			after()
		end
	end)
end

local function apply(ids: { string })
	if applying() then
		return
	end
	set("applying", os.time())
	render()
	local args = "--apply"
	for _, id in ids do
		args ..= " " .. string.gsub(id, "%W", "")
	end
	centaur(args, APPLY_MAX_S, function(out, why)
		set("applying", nil)
		set("said", os.date("%b %d, %H:%M") .. "\n" .. (if out then (string.gsub(out, "\r", "")) else "Not updated: " .. tostring(why)))
		check()
	end)
end

local function wants_update(app: any): boolean
	return app.can_update == true and app.behind ~= false
end

local function row(app: any): any
	local have, latest = app.have or "", app.latest or ""
	local text = if app.behind and have ~= "" then `{have} → {latest}` elseif app.behind then latest else have
	if app.behind == false then
		text ..= " · up to date"
	end
	local kids = {
		ui.text({ ui.span(app.name, "strong"), ui.span("  " .. text, if app.behind then "warning" else "muted") }),
	}
	if (app.note or "") ~= "" then
		table.insert(kids, ui.text(ui.span(app.note, "muted")))
	end
	if app.behind and (app.link or "") ~= "" then
		table.insert(kids, ui.button("Download on this phone", { key = "get", icon = "download", variant = "primary", actions = { click = "get" } }))
	elseif app.can_update and app.behind ~= false then
		local label = if app.behind then "Update" else "Check and update"
		table.insert(kids, ui.button(label, { key = "up", disabled = applying(), actions = { click = "up:" .. app.id } }))
	end
	return ui.card(nil, kids, { key = app.id })
end

local function view(): any
	local at = get("checked", "number")
	local status = if checking then "Checking…" elseif applying() then "Updating…" elseif at then os.date("Checked %b %d, %H:%M", at) else ""
	local kids = {
		ui.text({ ui.span("Updates", "title"), ui.span("   " .. status, "muted") }),
		ui.node("row", { key = "bar", gap = "sm" }, {
			ui.button("Check now", { key = "check", busy = checking, actions = { click = "check" } }),
			ui.button(if auto() then "Automatic: on" else "Automatic: off", {
				key = "auto", on = auto(), title = "Update Claude Code, Codex and Antigravity by themselves while idle", actions = { click = "auto" },
			}),
		}),
	}
	local failed = get("failed", "string")
	if failed then
		table.insert(kids, ui.card("Couldn't check", { ui.text(failed) }, { key = "failed", tone = "error" }))
	end
	for _, app in get("apps", "table") or {} do
		table.insert(kids, row(app))
	end
	local said = get("said", "string")
	if said then
		table.insert(kids, ui.card("Last update", { ui.text(said) }, { key = "said" }))
	end
	return { main = ui.col(kids) }
end

tern.block.define("page", {
	font = "sans",
	title = function() return "brew" end, -- For the icon; window.luau names the tab.
	init = function(cx)
		pages[cx.pane] = cx
		if os.time() - (get("checked", "number") or 0) > 60 then
			check()
		end
		return {}
	end,
	unmount = function(_s, cx)
		if pages[cx.pane] == cx then
			pages[cx.pane] = nil
		end
	end,
	view = view,
	event = function(_s, ev, cx)
		if ev.ev ~= "action" then
			return
		end
		local act = tostring(ev.act)
		if act == "check" then
			check()
		elseif act == "auto" then
			set("auto", not auto())
		elseif act == "get" then
			for _, app in get("apps", "table") or {} do
				if app.id == "phone" and string.match(app.link or "", "^https://") then
					cx:open(app.link)
					cx:toast("info", "Downloading in the browser", "Open the file to install it, then open Tern again")
				end
			end
		elseif string.sub(act, 1, 3) == "up:" then
			apply({ string.sub(act, 4) })
		end
		cx:render()
	end,
})

local function tick()
	-- Its own clock: opening the page checks too, and must not put this off.
	if not checking and os.time() - (get("rounds", "number") or 0) >= EVERY_S then
		set("rounds", os.time())
		check(function()
			for _, app in get("apps", "table") or {} do
				if auto() and wants_update(app) then
					apply({}) -- all of them that are idle
					return
				end
			end
		end)
	end
	tern.timer(60 * 1000, tick)
end
tern.timer(30 * 1000, tick)
-- The callback of an update that was running went with the old plugin.
tern.on("process_exit", function()
	if applying() then
		set("applying", nil)
		check()
	end
end)
