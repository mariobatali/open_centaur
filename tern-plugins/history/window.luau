--!strict
-- Opens the Usage History page, or goes to it when it is already open.

local function open(cx: any)
	for _, pane in cx.session:panes() do
		if pane.block == "history.usage" then
			cx.layout:focus(pane.pane)
			return
		end
	end
	if not cx:new_block("history.usage", nil, "tab") then
		cx:toast("error", "Usage History could not open")
	end
end

tern.command({ id = "open", title = "Usage History: Open", icon = "chart", run = open })

-- A block can't open tabs itself, so the Usage Limits tab's History button leaves this file.
local signal = tern.plugin.data .. "/open"
local function watch(cx: any)
	if tern.fs.exists(signal) and pcall(tern.fs.remove, signal) then
		open(cx)
	end
	tern.timer(750, watch)
end
tern.timer(750, watch)
