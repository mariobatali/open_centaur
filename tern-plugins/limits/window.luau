--!strict
-- Minimal desktop window helper for Usage Limits: opens or focuses its tab.

local OPEN_FILE = tern.plugin.data .. "/open-usage"

local function open_usage(cx: any)
	for _, pane in cx.session:panes() do
		if pane.block == "quota.usage" then
			cx.layout:focus(pane.pane)
			return
		end
	end
	if cx:new_block("quota.usage", nil, "tab") == nil then
		cx:toast("error", "Usage Limits could not open")
	end
end

tern.command({
	id = "open_usage",
	title = "Usage Limits: Open",
	icon = "gauge",
	run = open_usage,
})

local function watch_open(cx: any)
	if tern.fs.exists(OPEN_FILE) then
		pcall(tern.fs.remove, OPEN_FILE)
		pcall(open_usage, cx)
	end
end

tern.on("window_start", function(cx)
	watch_open(cx)
end)

-- A timer fires once, so each look sets the next one.
local function keep_watching(cx: any)
	tern.timer(1000, keep_watching)
	watch_open(cx)
end
tern.timer(1000, keep_watching)
