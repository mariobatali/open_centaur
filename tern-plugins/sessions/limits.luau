-- Quota-limit detection and reset times. Pure functions, so limits_test.luau can cover them.
--
-- Two levels, on purpose:
--   * `is_limited` is loose: it only decides whether a card offers "Resume at reset".
--   * `auto_reset` is strict: it lets auto-continue type into a chat by itself, so a reply that
--     merely talks about limits ("fixed the usage limit bar") must never pass.

local M = {}

local LIMIT_PATTERNS = {
	"usage limit",
	"weekly limit",
	"5-hour limit",
	"5h limit",
	"session limit",
	"daily limit",
	"spending limit",
	"usage cap",
	"hit your limit",
	"hit the limit",
	"hit your weekly",
	"hit your session",
	"rate limit",
	"limit reached",
	"reached your limit",
	"out of quota",
	"quota exceeded",
	"exceeded your quota",
	"quota exhausted",
	"too many requests",
	"out of credits",
	"insufficient credits",
	"resource_exhausted",
	"resource exhausted",
	"model capacity exhausted",
}

-- Stricter patterns used on the tail of long messages (> 900 bytes) so normal
-- prose mentioning limits never false-triggers while mid-turn cutoffs still match.
local TAIL_LIMIT_PATTERNS = {
	"you've hit your",
	"you\xe2\x80\x99ve hit your",
	"hit your weekly",
	"hit your usage",
	"usage limit",
	"weekly limit",
	"5-hour limit",
	"session limit",
	"limit reached",
	"reached your limit",
	"quota exceeded",
	"exceeded your quota",
	"quota exhausted",
	"rate limit exceeded",
	"too many requests",
	"resource_exhausted",
	"model capacity exhausted",
	"insufficient credits",
}

local EXHAUSTED = 0.98
local SAME_TIME_S = 15 * 60

local MONTHS = {
	jan = 1, feb = 2, mar = 3, apr = 4, may = 5, jun = 6,
	jul = 7, aug = 8, sep = 9, oct = 10, nov = 11, dec = 12,
}

local function matches_any(hay: string, patterns: { string }): boolean
	for _, pat in patterns do
		if string.find(hay, pat, 1, true) then
			return true
		end
	end
	return false
end

function M.is_limited(text: string?, delivery_error: string?): boolean
	if delivery_error and delivery_error ~= "" then
		if matches_any(string.lower(delivery_error), LIMIT_PATTERNS) then
			return true
		end
	end
	if not text or text == "" then
		return false
	end
	if #text <= 900 then
		local head = string.lower(string.sub(text, 1, 240))
		if matches_any(head, LIMIT_PATTERNS) then
			return true
		end
		local tail = string.lower(string.sub(text, math.max(1, #text - 359)))
		return matches_any(tail, LIMIT_PATTERNS)
	end
	-- Long mid-turn reply that ended with a quota error at the very bottom.
	local tail = string.lower(string.sub(text, math.max(1, #text - 299)))
	return matches_any(tail, TAIL_LIMIT_PATTERNS)
end

-- "resets Dec 21, 9am", "resets 9:30am", "try again at Dec 21st, 2026 1:56 AM" and
-- "try again at 6:06 PM" -> future unix seconds.
function M.inline_reset(text: string?, now: number): number?
	if not text or text == "" then
		return nil
	end
	local tail = string.lower(string.sub(text, math.max(1, #text - 359)))
	local t = os.date("*t", now) :: any
	for _, lead in { "resets%s+", "try again at%s+" } do
		local mon_s, day_s, h_s, min_s, half =
			string.match(tail, lead .. "(%a%a%a)%s+(%d+)%a*,?%s*%d*%s*a?t?%s+(%d+):?(%d*)%s*([ap]m)")
		if mon_s and MONTHS[mon_s] then
			local at = {
				year = t.year,
				month = MONTHS[mon_s],
				day = tonumber(day_s),
				hour = (tonumber(h_s) :: number) % 12 + (if half == "pm" then 12 else 0),
				min = tonumber(min_s) or 0,
				sec = 0,
			} :: any
			local epoch = os.time(at)
			if epoch < now - 180 * 86400 then
				at.year += 1
				epoch = os.time(at)
			end
			if epoch > now then
				return epoch
			end
		end
		local h2, min2, half2 = string.match(tail, lead .. "a?t?%s*(%d+):?(%d*)%s*([ap]m)")
		if h2 and half2 then
			local epoch = os.time({
				year = t.year,
				month = t.month,
				day = t.day,
				hour = (tonumber(h2) :: number) % 12 + (if half2 == "pm" then 12 else 0),
				min = tonumber(min2) or 0,
				sec = 0,
			} :: any)
			if epoch <= now then
				epoch += 86400
			end
			return epoch
		end
	end
	return nil
end

local function is_other_pool(w: any, gemini: boolean): boolean
	return gemini and string.find(tostring(w.label or ""), "Claude/GPT", 1, true) ~= nil
end

-- Each CLI's own words. A stop is a message of its own: that held for all 71 stops in the session
-- logs up to December 2026, so an error quoted at the end of a reply is never one. Gemini's wording
-- isn't known yet, so its chats are never continued automatically.
local STOPS: { [string]: string } = {
	-- You've hit your 5-hour limit · resets 12:40pm (America/Los_Angeles)
	claude = "^you've hit your [%w%-]+ limit \xc2\xb7 resets [%w ,:]+%([%w_/]+%)$",
	-- You’ve hit your usage limit. Upgrade to Pro (…), visit … or try again at 6:06 PM.
	codex = "^you've hit your usage limit%. [^\r\n]*https://chatgpt%.com/[^\r\n]* or try again at [%w ,:]+%.$",
}

local function is_tern_stat(seg: string): boolean
	if string.match(seg, "^%d+%.?%d*[hms]$") or string.match(seg, "^%d+m%s+%d+%.?%d*s$") or string.match(seg, "^%d+h%s+%d+m$") then
		return true
	end
	if string.match(seg, "^%d+%.?%d*[kmbt]?%s+tok$") or string.match(seg, "^%d+%.?%d*%s+tok/s$") then
		return true
	end
	if string.match(seg, "^%$%d+%.?%d*%s+this%s+turn$") then
		return true
	end
	return false
end

-- Tern ACP appends a turn-stats footer ("· 51m 27s · 08:27 PM") to last_message.
local function strip_tern_footer(line: string): string
	local head = string.match(line, "^(.-)%s+\xc2\xb7%s+%d%d:%d%d%s+[ap]m$")
	if not head then
		return line
	end
	local stripped = false
	while true do
		local before, seg = string.match(head, "^(.-)%s+\xc2\xb7%s+([^\xc2\xb7]+)$")
		if not before or not seg or not is_tern_stat(seg) then
			break
		end
		head = before
		stripped = true
	end
	return if stripped then head else line
end

local function stop_line(provider: string?, text: string?): string?
	local pattern = if provider then STOPS[provider] else nil
	if not pattern then
		return nil
	end
	local line = string.gsub(string.lower(text or ""), "\xe2\x80\x99", "'")
	line = string.gsub(line, "%s+", " ")
	line = string.match(line, "^%s*(.-)%s*$") or ""
	if line == "" or #line > 700 then
		return nil
	end
	line = strip_tern_footer(line)
	local before, after = string.match(line, "^(.-)%s+request failed %-?%d+%s+(.+)$")
	if before and after then
		if string.match(before, pattern) and string.match(after, pattern) then
			return after
		end
		return nil
	end
	local only_err = string.match(line, "^request failed %-?%d+%s+(.+)$")
	if only_err then
		return if string.match(only_err, pattern) then only_err else nil
	end
	return if string.match(line, pattern) then line else nil
end

function M.is_stop(provider: string?, text: string?): boolean
	return stop_line(provider, text) ~= nil
end

-- When auto-continue may resume this chat, or nil. The time in the error has to be the reset of a
-- window the usage reading shows as used up. That held for all ten Codex stops in December 2026, and
-- it rules out old stops and a reading from the wrong window. The latest of those times counts.
function M.auto_reset(provider: string?, text: string?, windows: any, now: number): number?
	local line = stop_line(provider, text)
	local said = if line then M.inline_reset(line, now) else nil
	if not said or type(windows) ~= "table" then
		return nil
	end
	local at: number? = nil
	for _, w in windows do
		if
			type(w) == "table"
			and type(w.resets) == "number"
			and type(w.used) == "number"
			and w.used >= EXHAUSTED
			and w.resets > now
			and math.abs(w.resets - said) <= SAME_TIME_S
		then
			at = math.max(at or said, w.resets)
		end
	end
	return at
end

-- The reset offered on a card, for the owner to schedule by hand: the latest used-up window, else the
-- soonest reset, else the time in the text.
function M.manual_reset(text: string?, windows: any, gemini: boolean, now: number): number?
	local exhausted, soonest = nil, nil
	if type(windows) == "table" then
		for _, w in windows do
			if type(w) == "table" and type(w.resets) == "number" and w.resets > now and not is_other_pool(w, gemini) then
				if type(w.used) == "number" and w.used >= EXHAUSTED then
					exhausted = math.max(exhausted or 0, w.resets)
				end
				soonest = math.min(soonest or math.huge, w.resets)
			end
		end
	end
	return exhausted or soonest or M.inline_reset(text, now)
end

return M
