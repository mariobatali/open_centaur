// Prints the newest rate-limit reading Codex has already written to its local
// session logs, as {"reading": {...} | null}. Reads only `token_count` events
// from rollout-*.jsonl; never opens auth.json and never touches the network.
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

const HOME = process.env.CODEX_HOME || path.join(os.homedir(), ".codex");
const MAX_AGE_MS = 8 * 24 * 3600 * 1000; // older than the 7d window: useless
const CHUNK = 1 << 20;

function* rollouts(dir) {
	let entries;
	try {
		entries = fs.readdirSync(dir, { withFileTypes: true });
	} catch {
		return;
	}
	for (const e of entries) {
		const p = path.join(dir, e.name);
		if (e.isDirectory()) yield* rollouts(p);
		else if (e.name.startsWith("rollout-") && e.name.endsWith(".jsonl")) yield p;
	}
}

// A reading, or null. Runs on other providers (ollama, ...) write null windows,
// and other limit_ids ("premium", per-model limits) aren't the plan's 5h/7d.
function parse(line) {
	if (!line.includes('"rate_limits"')) return null;
	let ev;
	try {
		ev = JSON.parse(line);
	} catch {
		return null;
	}
	const p = ev.payload;
	if (ev.type !== "event_msg" || p?.type !== "token_count") return null;
	const rl = p.rate_limits;
	if (!rl || (rl.limit_id ?? "codex") !== "codex") return null;
	const windows = [rl.primary, rl.secondary].filter((w) => typeof w?.used_percent === "number");
	if (!windows.length) return null;
	return { at: Date.parse(ev.timestamp) / 1000, plan: rl.plan_type ?? null, windows };
}

// The file's last reading, scanning backwards so a 50 MB log costs one chunk.
function lastReading(file) {
	const fd = fs.openSync(file, "r");
	try {
		let end = fs.fstatSync(fd).size;
		let carry = Buffer.alloc(0); // start of a line whose head is in an earlier chunk
		while (end > 0) {
			const start = Math.max(0, end - CHUNK);
			const head = Buffer.alloc(end - start);
			const n = fs.readSync(fd, head, 0, head.length, start);
			const buf = Buffer.concat([head.subarray(0, n), carry]);
			const cut = start === 0 ? -1 : buf.indexOf(10);
			if (start > 0 && cut < 0) {
				carry = buf;
			} else {
				const lines = buf.subarray(cut + 1).toString("utf8").split("\n");
				for (let i = lines.length - 1; i >= 0; i--) {
					const r = parse(lines[i]);
					if (r) return r;
				}
				carry = buf.subarray(0, cut + 1);
			}
			end = start;
		}
		return null;
	} finally {
		fs.closeSync(fd);
	}
}

let best = null;
for (const root of ["sessions", "archived_sessions"]) {
	for (const file of rollouts(path.join(HOME, root))) {
		try {
			if (Date.now() - fs.statSync(file).mtimeMs > MAX_AGE_MS) continue;
			const r = lastReading(file);
			if (r && (!best || r.at > best.at)) best = r;
		} catch {
			// moved or locked while we looked: the next poll sees it
		}
	}
}
console.log(JSON.stringify({ reading: best }));
