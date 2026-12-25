// Reads local session logs to summarize per-session context & token usage for
// Tern's Session Manager. Read-only, local files only; never opens credentials
// or touches the network.
//
// Outputs JSON:
// {
//   "codex_by_cwd": { "<norm_cwd>": { at, context_tokens, context_window, context_pct, total_tokens, turns } },
//   "claude_by_cwd": { "<norm_cwd>": { at, context_tokens, output_tokens, total_tokens, turns } },
//   "delegates_by_pane": { "<pane>": { delegate_id, provider, model, effort, label, status, turn, total_tokens, input_tokens, output_tokens, branch } }
// }
import fs from "node:fs";
import os from "node:os";
import path from "node:path";

const CODEX_HOME = process.env.CODEX_HOME || path.join(os.homedir(), ".codex");
const CLAUDE_HOME = process.env.CLAUDE_CONFIG_DIR || path.join(os.homedir(), ".claude");
const HERE = path.dirname(new URL(import.meta.url).pathname.replace(/^\/([A-Za-z]:)/, "$1"));
const NESTED_ORCH_STATE = path.resolve(HERE, "..", "..", "tern-orchestrator", ".state");
const LEGACY_ORCH_STATE = path.resolve(HERE, "..", "..", "..", "tern_orchestrator", ".state");
const ORCH_STATE =
	process.env.TERN_ORCH_HOME ||
	(fs.existsSync(NESTED_ORCH_STATE) ? NESTED_ORCH_STATE : LEGACY_ORCH_STATE);

const MAX_AGE_MS = 48 * 3600 * 1000;
const CHUNK = 512 * 1024;
const HEAD_BYTES = 4096;

function normCwd(p) {
	if (typeof p !== "string" || !p) return "";
	return p.replace(/\//g, "\\").replace(/\\+$/, "").toLowerCase();
}

function* walkFiles(dir, matchFn, maxDepth = 4, depth = 0) {
	if (depth > maxDepth) return;
	let entries;
	try {
		entries = fs.readdirSync(dir, { withFileTypes: true });
	} catch {
		return;
	}
	for (const e of entries) {
		const full = path.join(dir, e.name);
		if (e.isDirectory()) {
			yield* walkFiles(full, matchFn, maxDepth, depth + 1);
		} else if (matchFn(e.name)) {
			yield full;
		}
	}
}

function extractHeadCwd(file) {
	const fd = fs.openSync(file, "r");
	try {
		const buf = Buffer.alloc(HEAD_BYTES);
		const n = fs.readSync(fd, buf, 0, buf.length, 0);
		const text = buf.subarray(0, n).toString("utf8");
		const m = text.match(/"cwd"\s*:\s*"((?:\\.|[^"\\])+)"/);
		if (!m) return "";
		try {
			return normCwd(JSON.parse(`"${m[1]}"`));
		} catch {
			return "";
		}
	} finally {
		fs.closeSync(fd);
	}
}

function readTailLines(file, maxBytes = CHUNK) {
	const fd = fs.openSync(file, "r");
	try {
		const size = fs.fstatSync(fd).size;
		const start = Math.max(0, size - maxBytes);
		const buf = Buffer.alloc(size - start);
		const n = fs.readSync(fd, buf, 0, buf.length, start);
		let text = buf.subarray(0, n).toString("utf8");
		if (start > 0) {
			const nl = text.indexOf("\n");
			if (nl >= 0) text = text.slice(nl + 1);
		}
		return text.split("\n");
	} finally {
		fs.closeSync(fd);
	}
}

function scanCodex() {
	const byCwd = {};
	const files = [];
	const now = Date.now();
	for (const file of walkFiles(path.join(CODEX_HOME, "sessions"), (n) => n.startsWith("rollout-") && n.endsWith(".jsonl"), 4)) {
		try {
			const mtime = fs.statSync(file).mtimeMs;
			if (now - mtime <= MAX_AGE_MS) files.push({ file, mtime });
		} catch {}
	}
	files.sort((a, b) => b.mtime - a.mtime);

	for (const { file, mtime } of files.slice(0, 40)) {
		try {
			const cwd = extractHeadCwd(file);
			if (!cwd) continue;
			if (byCwd[cwd] && byCwd[cwd].at >= mtime / 1000) continue;

			const lines = readTailLines(file);
			let info = null;
			let at = mtime / 1000;
			let turns = 0;
			for (let i = lines.length - 1; i >= 0; i--) {
				const ln = lines[i];
				if (!ln) continue;
				if (ln.includes('"agent_message"')) turns++;
				if (!info && ln.includes('"total_token_usage"')) {
					try {
						const ev = JSON.parse(ln);
						if (ev?.type === "event_msg" && ev?.payload?.type === "token_count" && ev?.payload?.info?.total_token_usage) {
							info = ev.payload.info;
							const ts = Date.parse(ev.timestamp);
							if (Number.isFinite(ts)) at = ts / 1000;
						}
					} catch {}
				}
			}
			if (!info) continue;
			const lastIn = Number(info.last_token_usage?.input_tokens || 0);
			const ctxWin = Number(info.model_context_window || 0);
			const totalTok = Number(info.total_token_usage?.total_tokens || 0);
			const ctxPct = ctxWin > 0 && lastIn > 0 ? Math.min(100, Math.round((lastIn / ctxWin) * 100)) : null;
			byCwd[cwd] = {
				at,
				context_tokens: lastIn || null,
				context_window: ctxWin || null,
				context_pct: ctxPct,
				total_tokens: totalTok || null,
				turns: turns || null,
			};
		} catch {}
	}
	return byCwd;
}

function scanClaude() {
	const byCwd = {};
	const files = [];
	const now = Date.now();
	for (const file of walkFiles(path.join(CLAUDE_HOME, "projects"), (n) => n.endsWith(".jsonl"), 3)) {
		try {
			const mtime = fs.statSync(file).mtimeMs;
			if (now - mtime <= MAX_AGE_MS) files.push({ file, mtime });
		} catch {}
	}
	files.sort((a, b) => b.mtime - a.mtime);

	for (const { file, mtime } of files.slice(0, 40)) {
		try {
			const lines = readTailLines(file);
			let cwd = "";
			let lastCtx = 0;
			let outSum = 0;
			let turns = 0;
			let at = mtime / 1000;
			for (let i = lines.length - 1; i >= 0; i--) {
				const ln = lines[i];
				if (!ln) continue;
				if (!cwd && ln.includes('"cwd"')) {
					try {
						const ev = JSON.parse(ln);
						if (typeof ev?.cwd === "string" && ev.cwd) cwd = normCwd(ev.cwd);
					} catch {}
				}
				if (ln.includes('"usage"')) {
					try {
						const ev = JSON.parse(ln);
						if (!cwd && typeof ev?.cwd === "string" && ev.cwd) cwd = normCwd(ev.cwd);
						const u = ev?.message?.usage;
						if (u && typeof u === "object") {
							const inp =
								Number(u.input_tokens || 0) +
								Number(u.cache_read_input_tokens || 0) +
								Number(u.cache_creation_input_tokens || 0);
							const out = Number(u.output_tokens || 0);
							if (inp > 0 || out > 0) {
								turns++;
								outSum += out;
								if (!lastCtx && inp > 0) {
									lastCtx = inp;
									const ts = Date.parse(ev.timestamp);
									if (Number.isFinite(ts)) at = ts / 1000;
								}
							}
						}
					} catch {}
				}
			}
			if (!cwd || (!lastCtx && !outSum)) continue;
			if (byCwd[cwd] && byCwd[cwd].at >= at) continue;
			byCwd[cwd] = {
				at,
				context_tokens: lastCtx || null,
				output_tokens: outSum || null,
				total_tokens: lastCtx + outSum || null,
				turns: turns || null,
			};
		} catch {}
	}
	return byCwd;
}

function scanDelegates() {
	const byPane = {};
	const panesDir = path.join(ORCH_STATE, "panes");
	let entries;
	try {
		entries = fs.readdirSync(panesDir, { withFileTypes: true });
	} catch {
		return byPane;
	}
	for (const e of entries) {
		if (!e.isFile() || !e.name.endsWith(".json")) continue;
		try {
			const rec = JSON.parse(fs.readFileSync(path.join(panesDir, e.name), "utf8"));
			if (!rec?.delegate_id || rec.pane == null) continue;
			const jobDir = path.join(ORCH_STATE, "jobs", rec.delegate_id);
			let inTok = 0;
			let outTok = 0;
			let totalTok = 0;
			const turn = Number(rec.turn || 1);
			for (let t = 1; t <= turn; t++) {
				const resPath = path.join(jobDir, `turn-${t}`, "result.json");
				try {
					const res = JSON.parse(fs.readFileSync(resPath, "utf8"));
					const u = res?.usage;
					if (u && typeof u === "object") {
						const i = Number(u.input_tokens || 0) + Number(u.cached_input_tokens || 0) + Number(u.cache_read_input_tokens || 0);
						const o = Number(u.output_tokens || 0);
						inTok += i;
						outTok += o;
						totalTok += Number(u.total_tokens || i + o);
					}
				} catch {}
			}
			let branch = null;
			try {
				const job = JSON.parse(fs.readFileSync(path.join(jobDir, "job.json"), "utf8"));
				branch = job?.worktree?.branch || null;
			} catch {}
			byPane[String(rec.pane)] = {
				delegate_id: rec.delegate_id,
				provider: rec.provider || null,
				model: rec.model || null,
				effort: rec.effort || null,
				label: rec.label || null,
				status: rec.status || null,
				turn,
				input_tokens: inTok || null,
				output_tokens: outTok || null,
				total_tokens: totalTok || null,
				branch,
			};
		} catch {}
	}
	return byPane;
}

console.log(
	JSON.stringify({
		codex_by_cwd: scanCodex(),
		claude_by_cwd: scanClaude(),
		delegates_by_pane: scanDelegates(),
	}),
);
