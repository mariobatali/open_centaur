--!strict
-- Opens the Updates page, or goes to it when it is already open.

tern.command({
	id = "open",
	title = "Updates: Open",
	icon = "download",
	run = function(cx: any)
		for _, pane in cx.session:panes() do
			if pane.block == "updates.page" then
				cx.layout:focus(pane.pane)
				return
			end
		end
		if not cx:new_block("updates.page", nil, "tab") then
			cx:toast("error", "Updates could not open")
		end
	end,
})
