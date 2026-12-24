// Usage History: keeps every model call the local agents logged in one SQLite ledger, and writes
// the summary the Tern page draws. Reads only files already on this PC, never credentials or
// prompts, and never deletes: a call stays after Claude Code, Codex or Antigravity drop their logs.
//
//   node history.mjs DIR    update DIR/ledger.db, then DIR/summary.json
//
// The counting rules follow T3 Code's Usage page, so the two agree on the same days.
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import zlib from 'node:zlib';
import { DatabaseSync } from 'node:sqlite';
import { pathToFileURL } from 'node:url';

export const PROVIDERS = ['codex', 'claude', 'antigravity', 'omp'];
export const RANGES = ['24h', '7d', '30d', '90d', '1y', 'all'];
const RATES_URL = 'https://raw.githubusercontent.com/BerriAI/litellm/main/model_prices_and_context_window.json';
const DAY = 86_400_000, HOUR = 3_600_000;
const int = (v) => (Number.isFinite(v) && v > 0 ? Math.trunc(v) : 0);
const time = (v) => { const t = Date.parse(v); return Number.isFinite(t) ? t : null; };

// Ledger ---------------------------------------------------------------------

export function openLedger(file) {
	const db = new DatabaseSync(file);
	db.exec(`PRAGMA journal_mode = WAL; PRAGMA busy_timeout = 20000;
		CREATE TABLE IF NOT EXISTS calls (
			id TEXT PRIMARY KEY, provider TEXT NOT NULL, ts INTEGER NOT NULL, model TEXT NOT NULL,
			session TEXT NOT NULL, input INTEGER NOT NULL, cached INTEGER NOT NULL, written INTEGER NOT NULL,
			written1h INTEGER NOT NULL, output INTEGER NOT NULL, reasoning INTEGER NOT NULL,
			speed TEXT NOT NULL, usd REAL, mq INTEGER NOT NULL, tq INTEGER NOT NULL) WITHOUT ROWID;
		CREATE TABLE IF NOT EXISTS alias (k TEXT PRIMARY KEY, id TEXT NOT NULL) WITHOUT ROWID;
		CREATE INDEX IF NOT EXISTS alias_id ON alias (id);
		CREATE TABLE IF NOT EXISTS files (path TEXT PRIMARY KEY, stamp TEXT NOT NULL, pos INTEGER NOT NULL) WITHOUT ROWID;
		CREATE TABLE IF NOT EXISTS agy_models (id INTEGER PRIMARY KEY, name TEXT);
		CREATE TABLE IF NOT EXISTS rates (model TEXT PRIMARY KEY, rate TEXT NOT NULL) WITHOUT ROWID;
		CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT NOT NULL) WITHOUT ROWID;`);
	return db;
}

// Copies of one call (a resumed or forked session, a streamed message) merge: the largest counts win.
function writer(db) {
	const put = db.prepare(`INSERT INTO calls VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT (id) DO UPDATE SET
		model = CASE WHEN excluded.mq > mq THEN excluded.model ELSE model END, mq = max(mq, excluded.mq),
		ts = CASE WHEN excluded.tq > tq OR (excluded.tq = tq AND excluded.ts < ts) THEN excluded.ts ELSE ts END,
		tq = max(tq, excluded.tq), input = max(input, excluded.input), cached = max(cached, excluded.cached),
		written = max(written, excluded.written), written1h = max(written1h, excluded.written1h),
		output = max(output, excluded.output), reasoning = max(reasoning, excluded.reasoning),
		usd = CASE WHEN usd IS NULL THEN excluded.usd ELSE max(usd, coalesce(excluded.usd, usd)) END`);
	const save = (c) => put.run(c.id, c.provider, c.ts, c.model, c.session, c.input, c.cached, c.written,
		c.written1h ?? 0, c.output, c.reasoning, c.speed ?? 'standard', c.usd ?? null, c.mq ?? 4, c.tq ?? 2);
	const find = db.prepare('SELECT id FROM alias WHERE k = ?');
	const link = db.prepare('INSERT OR REPLACE INTO alias VALUES (?, ?)');
	const read = db.prepare('SELECT * FROM calls WHERE id = ?');
	const drop = db.prepare('DELETE FROM calls WHERE id = ?');
	const move = db.prepare('UPDATE alias SET id = ? WHERE id = ?');
	// Antigravity names one call by up to three ids, and not every copy carries all of them.
	const saveKeyed = (c, keys) => {
		const ids = [...new Set(keys.map((k) => find.get(k)?.id).filter(Boolean))];
		const id = ids[0] ?? c.id;
		for (const other of ids.slice(1)) {
			const old = read.get(other);
			if (old) save({ ...old, id });
			drop.run(other);
			move.run(id, other);
		}
		save({ ...c, id });
		for (const k of keys) link.run(k, id);
	};
	return { save, saveKeyed };
}

// Claude Code ----------------------------------------------------------------

const claudeTotals = (u) => ({
	input: int(u.input_tokens), cached: int(u.cache_read_input_tokens), written: int(u.cache_creation_input_tokens),
	written1h: Math.min(int(u.cache_creation?.ephemeral_1h_input_tokens), int(u.cache_creation_input_tokens)),
	output: int(u.output_tokens), reasoning: Math.min(int(u.output_tokens), int(u.output_tokens_details?.thinking_tokens)),
});

export function claudeCalls(line, where) {
	let r;
	try { r = JSON.parse(line); } catch { return []; }
	const m = r?.message, u = m?.usage, ts = time(r?.timestamp);
	if (r?.type !== 'assistant' || !u || ts === null || !m.model || m.model === '<synthetic>') return [];
	const key = m.id || r.requestId ? `claude:${m.id ?? ''}:${r.requestId ?? ''}` : `claude:${where}`;
	const base = { provider: 'claude', ts, session: r.sessionId ?? '', speed: u.speed === 'fast' ? 'fast' : 'standard' };
	const calls = [{ ...base, id: key, model: m.model, ...claudeTotals(u), usd: Number.isFinite(r.costUSD) ? r.costUSD : null }];
	for (const [i, it] of (Array.isArray(u.iterations) ? u.iterations : []).entries()) {
		if (it?.type === 'advisor_message' && it.model && it.model !== '<synthetic>') {
			calls.push({ ...base, id: `${key}:advisor:${i}`, model: it.model, ...claudeTotals(it) });
		}
	}
	return calls;
}

function readClaude(file, from, save) {
	const buf = readFrom(file, from);
	const end = buf.lastIndexOf(10) + 1; // a line still being written waits for the next scan
	for (let at = buf.indexOf('"usage"'); at !== -1 && at < end;) {
		const start = buf.lastIndexOf(10, at) + 1, stop = buf.indexOf(10, at);
		for (const c of claudeCalls(buf.toString('utf8', start, stop), `${path.basename(file)}:${from + start}`)) save(c);
		at = buf.indexOf('"usage"', stop);
	}
	return from + end;
}

function readFrom(file, from) {
	const fd = fs.openSync(file, 'r');
	try {
		const buf = Buffer.alloc(Math.max(0, fs.fstatSync(fd).size - from));
		let n = 0;
		while (n < buf.length) {
			const got = fs.readSync(fd, buf, n, buf.length - n, from + n);
			if (!got) break;
			n += got;
		}
		return buf.subarray(0, n);
	} finally { fs.closeSync(fd); }
}

// Codex ----------------------------------------------------------------------

const FIELDS = ['input_tokens', 'cached_input_tokens', 'cache_write_input_tokens', 'output_tokens', 'reasoning_output_tokens', 'total_tokens'];
function codexUsage(u) {
	if (typeof u?.input_tokens !== 'number' || typeof u.output_tokens !== 'number') return null;
	const v = Object.fromEntries(FIELDS.map((f) => [f, u[f] ?? (f === 'total_tokens' ? u.input_tokens + u.output_tokens : 0)]));
	const good = FIELDS.every((f) => Number.isSafeInteger(v[f]) && v[f] >= 0) && v.cached_input_tokens + v.cache_write_input_tokens <= v.input_tokens
		&& v.reasoning_output_tokens <= v.output_tokens && v.total_tokens >= v.input_tokens + v.output_tokens;
	return good ? v : null;
}
const same = (a, b) => FIELDS.every((f) => a[f] === b[f]);
const plus = (a, b) => Object.fromEntries(FIELDS.map((f) => [f, (a?.[f] ?? 0) + b[f]]));
const speedOf = (tier) => (tier === 'priority' || tier === 'fast' ? 'fast' : tier === 'ultrafast' ? 'ultrafast' : 'standard');

const codexCall = (session, ts, model, speed, u, key) => ({
	id: key ?? `codex:${session}:${ts}:${FIELDS.map((f) => u[f]).join('.')}`,
	provider: 'codex', ts, model, session, speed,
	input: u.input_tokens - u.cached_input_tokens - u.cache_write_input_tokens, cached: u.cached_input_tokens,
	written: u.cache_write_input_tokens, output: u.output_tokens, reasoning: u.reasoning_output_tokens,
});

// One rollout file. Older ones only log running totals (token_count); newer ones log each request
// (token_usage_record), and then the running totals beside it must not count again. A forked or
// spawned session starts with a copy of its parent's log, written within a second: skip that part.
export function codexReader(save) {
	let model = '', speed = 'standard', session = '', meta = false, total = null, last = null, ledger = false;
	let copying = false, copiedAt = 0;
	const isCopy = (ts) => {
		if (!copying) return false;
		if (ts - copiedAt < 1000) { copiedAt = ts; return true; }
		copying = false; last = null;
		return false;
	};
	return (line) => {
		let r;
		try { r = JSON.parse(line); } catch { return; }
		const p = r?.payload, ts = time(r?.timestamp);
		if (!p) return;
		if (r.type === 'session_meta') {
			if (meta) return;
			meta = true;
			session = p.id ?? p.session_id ?? '';
			if (ts !== null && (typeof p.forked_from_id === 'string' || typeof p.source?.subagent?.thread_spawn?.parent_thread_id === 'string')) {
				copying = true; copiedAt = ts;
			}
		} else if (r.type === 'turn_context') {
			ledger = false;
			if (typeof p.model === 'string') model = p.model;
		} else if (r.type === 'token_usage_record') {
			const u = codexUsage(p.usage);
			if (ts === null || !u || !model || isCopy(ts) || !p.response_id) return;
			ledger = true;
			total = plus(total, u);
			save(codexCall(session, ts, model, speed, u, JSON.stringify(['codex', session, p.response_id])));
		} else if (p.type === 'thread_settings_applied') {
			speed = speedOf(p.thread_settings?.service_tier);
		} else if (p.type === 'token_count' && p.info && ts !== null && model) {
			const u = codexUsage(p.info.last_token_usage), sum = codexUsage(p.info.total_token_usage), before = total;
			if (sum) total = sum;
			const sig = u && JSON.stringify(u);
			if (isCopy(ts)) { last = sig; return; }
			if (ledger || !u || u.input_tokens + u.output_tokens === 0) return;
			// The same reading is logged again when only the limits changed.
			if (sum ? before && same(sum, before) : sig === last) return;
			last = sig;
			save(codexCall(session, ts, model, speed, u));
		}
	};
}

const CODEX_LINE = /"(token_count|token_usage_record|turn_context|thread_settings_applied|session_meta)"/;
function readCodex(file, save) {
	const raw = fs.readFileSync(file);
	const buf = file.endsWith('.zst') ? zlib.zstdDecompressSync(raw) : raw;
	const feed = codexReader(save);
	for (let start = 0; start < buf.length;) {
		let stop = buf.indexOf(10, start);
		if (stop === -1) stop = buf.length;
		if (CODEX_LINE.test(buf.latin1Slice(start, Math.min(stop, start + 300)))) feed(buf.toString('utf8', start, stop));
		start = stop + 1;
	}
}

// Antigravity ----------------------------------------------------------------

// Its conversation databases hold protobuf; these are the few fields that carry usage.
export function fields(b) {
	const out = new Map();
	let n = 0;
	const varint = () => {
		let v = 0n;
		for (let s = 0n; s < 70n; s += 7n) {
			const x = b[n++];
			if (x === undefined) throw new Error('truncated protobuf');
			v |= BigInt(x & 127) << s;
			if (x < 128) return Number(v);
		}
		throw new Error('bad protobuf varint');
	};
	while (n < b.length) {
		const tag = varint(), field = Math.floor(tag / 8), wire = tag % 8;
		let v;
		if (wire === 0) v = varint();
		else if (wire === 1 || wire === 5 || wire === 2) {
			const len = wire === 2 ? varint() : wire === 1 ? 8 : 4;
			if (len > b.length - n) throw new Error('truncated protobuf');
			v = wire === 2 ? b.subarray(n, n + len) : undefined;
			n += len;
		} else throw new Error('unsupported protobuf');
		if (v === undefined) continue;
		if (out.has(field)) out.get(field).push(v); else out.set(field, [v]);
	}
	return out;
}
const num = (m, f) => (typeof m.get(f)?.[0] === 'number' ? m.get(f)[0] : 0);
const sub = (m, f) => { const v = m.get(f)?.[0]; return v instanceof Uint8Array ? fields(v) : new Map(); };
const str = (m, f) => { const v = m.get(f)?.[0]; return v instanceof Uint8Array ? Buffer.from(v).toString('utf8').trim() : ''; };
const stamp = (m) => (num(m, 1) > 0 ? num(m, 1) * 1000 + Math.floor(num(m, 2) / 1e6) : null);

const AGY_MODELS = {
	246: 'gemini-2.5-pro', 312: 'gemini-2.5-flash', 330: 'gemini-2.5-flash-lite', 333: 'claude-sonnet-4-5', 334: 'claude-sonnet-4-5',
	1016: 'gemini-3.1-pro', 1018: 'gemini-3-flash-preview', 1020: 'gemini-3.5-flash-medium', 1026: 'claude-opus-4-6', 1035: 'claude-sonnet-4-6',
	1036: 'gemini-3.1-pro', 1037: 'gemini-3.1-pro', 1047: 'gemini-3-flash-preview', 1084: 'gemini-3-flash-preview', 1071: 'gemini-3.6-flash-high',
	1072: 'gemini-3.6-flash-medium', 1073: 'gemini-3.6-flash-low', 1132: 'gemini-3.5-flash-high', 1133: 'gemini-3.5-flash-high',
	1187: 'gemini-3.5-flash-extra-low', 1196: 'gemini-3.6-flash', 1266: 'gemini-3.6-flash', 1298: 'gemini-3.7-flash-high',
	1299: 'gemini-3.7-flash-medium', 1300: 'gemini-3.7-flash-low', 1301: 'gemini-3.7-flash-tiered', 1318: 'gemini-3.8-flash-high',
	1319: 'gemini-3.8-flash-medium', 1320: 'gemini-3.8-flash-low', 1322: 'gemini-3.8-flash-tiered', 1402: 'claude-opus-5-5',
	1417: 'gemini-4-argon', 1418: 'gemini-4-argon', 1419: 'gemini-4-argon', 1427: 'gemini-4-carbon', 1437: 'gemini-4-carbon',
	1525: 'gemini-4-hydrogen', 1526: 'gemini-4-hydrogen', 1527: 'gemini-4-hydrogen', 1532: 'gemini-4-neon', 1533: 'gemini-4-neon',
	1537: 'gemini-pro-orchestrator-neon', 1667: 'gemini-pro-orchestrator', 1669: 'gemini-4-hydrogen-orchestrator', 1681: 'gemini-pro-orchestrator-argon',
};
function agyName(s) {
	const t = s.toLowerCase().replace(/\s*\(([^)]*)\)\s*$/, '-$1').replace(/\s+/g, '-');
	return t.startsWith('claude-') ? t.replace(/^claude-(\d+(?:\.\d+)?)-(sonnet|opus|haiku)/, 'claude-$2-$1').replaceAll('.', '-') : t;
}
const concrete = (m) => /^(?:gemini-\d|claude-(?:sonnet|opus|haiku)-\d|gpt-)/.test(m) && !/^gemini-3-flash-(?:agent(?:-[ab])?|[ab])$/.test(m);

// The model whose price applies: Antigravity's names carry effort and trial suffixes.
export function rateModel(provider, model) {
	if (provider === 'omp') return model.slice(model.lastIndexOf('/') + 1);
	if (provider !== 'antigravity') return model;
	if (/^gemini-3-flash-(?:agent(?:-[ab])?|[ab])$/.test(model)) return 'gemini-3.5-flash';
	const special = { 'gemini-3.7-flash-safety-le': 'gemini-3.7-flash', 'gemini-pro-orchestrator-neon': 'gemini-4-neon',
		'gemini-pro-orchestrator-argon': 'gemini-4-argon', 'gemini-pro-orchestrator-g1-pro': 'gemini-4-argon', 'gemini-pro-orchestrator': 'gemini-4-carbon' }[model];
	if (special) return special;
	const t = model.startsWith('gemini-') && model.endsWith('-h') ? model.slice(0, -2)
		: model.replace(/-(?:extra-low|low|medium|high|tiered|control|thinking|agent|orchestrator|trial|n|r)$/, '');
	return t === 'gemini-3-flash' ? 'gemini-3-flash-preview' : t;
}

// One row of gen_metadata (a generation) or steps (a step): who answered, when, and its token counts.
function agyRow(data, step) {
	const root = fields(data), m = step ? root : sub(root, 1), info = step ? sub(m, 24) : m;
	const usages = [m.get(step ? 9 : 4)?.[0]].filter((v) => v instanceof Uint8Array).map(fields);
	for (const retry of m.get(step ? 28 : 17) ?? []) {
		const u = retry instanceof Uint8Array ? fields(retry).get(2)?.[0] : undefined;
		if (u instanceof Uint8Array) usages.push(fields(u));
	}
	const names = [str(info, step ? 12 : 19), str(info, step ? 8 : 21)].map(agyName);
	return {
		model: names.find(concrete) ?? names.find((n) => n && !/^model[_-]/.test(n)) ?? '',
		modelId: num(info, step ? 1 : 3) || (usages[0] ? num(usages[0], 1) : 0),
		ts: step ? stamp(sub(m, 8)) ?? stamp(sub(m, 1)) : stamp(sub(sub(m, 9), 4)), usages,
	};
}

export function readAntigravity(file, mtime) {
	const db = new DatabaseSync(file, { readOnly: true });
	try {
		db.exec('PRAGMA busy_timeout = 500; BEGIN');
		const tables = new Set(db.prepare("SELECT name FROM sqlite_master WHERE type = 'table'").all().map((t) => t.name));
		const rows = (table, col, step) => (tables.has(table) ? db.prepare(`SELECT idx, ${col} AS data FROM ${table} ORDER BY idx`).all() : [])
			.filter((r) => r.data instanceof Uint8Array).map((r) => ({ idx: r.idx, ...agyRow(r.data, step) }));
		const gens = rows('gen_metadata', 'data', false), steps = rows('steps', 'metadata', true);
		let started = null;
		if (tables.has('trajectory_metadata_blob')) {
			for (const t of db.prepare('SELECT data FROM trajectory_metadata_blob').all()) started ??= t.data ? stamp(sub(fields(t.data), 2)) : null;
		}
		const session = path.basename(file, '.db'), byIdx = new Map(gens.map((g) => [g.idx, g])), models = new Map(), calls = [];
		for (const e of [...gens, ...steps]) if (e.modelId && concrete(e.model)) models.set(e.modelId, e.model);
		for (const [kind, list] of [['step', steps], ['generation', gens]]) for (const [i, e] of list.entries()) for (const [j, u] of e.usages.entries()) {
			const modelId = num(u, 1) || e.modelId, fits = (x) => modelId === 0 || x.modelId === modelId;
			const gen = kind === 'step' ? byIdx.get(e.idx) : undefined;
			const model = fits(e) && e.model ? e.model : gen && fits(gen) ? gen.model : '';
			const output = Math.max(num(u, 3), num(u, 9) + num(u, 10));
			const c = { provider: 'antigravity', session, model, modelId, input: num(u, 2), cached: num(u, 5), written: num(u, 4), output,
				reasoning: Math.min(output, num(u, 9)), ts: e.ts ?? started ?? Math.trunc(mtime), tq: e.ts !== null ? 2 : started !== null ? 1 : 0 };
			if (c.input + c.cached + c.written + output === 0) continue;
			const keys = [11, 12, 7].flatMap((f) => (str(u, f) ? [`antigravity:${f}:${str(u, f)}`] : []));
			calls.push({ call: { ...c, id: keys[0] ?? `antigravity:${session}:${kind}:${i}:${j}` }, keys });
		}
		return { calls, models };
	} finally { db.close(); }
}

// Scan -----------------------------------------------------------------------

function* walk(dir) {
	let list;
	try { list = fs.readdirSync(dir, { withFileTypes: true }); } catch { return; }
	for (const e of list) {
		const p = path.join(dir, e.name);
		if (e.isDirectory()) yield* walk(p); // links aren't directories here, so they are never followed
		else if (e.isFile()) yield p;
	}
}
const stampOf = (f) => { try { const s = fs.statSync(f); return s.size ? `${s.size}:${s.mtimeMs}` : '-'; } catch { return '-'; } };

export function sources(home = os.homedir()) {
	const t3 = path.join(home, '.t3', 'userdata'), agy = ['antigravity', 'antigravity-cli', 'antigravity-ide'].map((d) => path.join(home, '.gemini', d));
	try { for (const p of fs.readdirSync(path.join(t3, 'providers', 'antigravity'))) agy.push(path.join(t3, 'providers', 'antigravity', p, 'antigravity-acp')); } catch { /* no T3 */ }
	return {
		claude: [path.join(home, '.claude', 'projects')],
		codex: [path.join(home, '.codex', 'sessions'), path.join(home, '.codex', 'archived_sessions'), path.join(t3, 'usage', 'codex-samples')],
		antigravity: agy.map((d) => path.join(d, 'conversations')),
		omp: path.join(home, '.omp', 'stats.db'),
	};
}

export function scan(db, src = sources()) {
	const { save, saveKeyed } = writer(db), skipped = [];
	const seen = db.prepare('SELECT stamp, pos FROM files WHERE path = ?'), mark = db.prepare('INSERT OR REPLACE INTO files VALUES (?, ?, ?)');
	const each = (file, stamp, read) => {
		const old = seen.get(file);
		if (old?.stamp === stamp) return;
		db.exec('BEGIN IMMEDIATE');
		try {
			mark.run(file, stamp, read(old) ?? 0);
			db.exec('COMMIT');
		} catch (e) {
			db.exec('ROLLBACK');
			skipped.push(`${path.basename(file)}: ${e.message}`);
		}
	};
	for (const dir of src.claude) for (const f of walk(dir)) if (f.endsWith('.jsonl')) {
		each(f, stampOf(f), (old) => readClaude(f, old && old.pos <= fs.statSync(f).size ? old.pos : 0, save));
	}
	for (const dir of src.codex) for (const f of walk(dir)) if (/\.jsonl(\.zst)?$/.test(f)) each(f, stampOf(f), () => readCodex(f, save));

	const known = new Map(db.prepare('SELECT id, name FROM agy_models').all().map((r) => [r.id, r.name]));
	const learn = db.prepare('INSERT OR REPLACE INTO agy_models VALUES (?, ?)');
	const read = [];
	for (const dir of src.antigravity) for (const f of walk(dir)) if (f.endsWith('.db')) {
		const stamp = `${stampOf(f)}/${stampOf(`${f}-wal`)}`;
		if (seen.get(f)?.stamp === stamp) continue;
		let got;
		try { got = readAntigravity(f, fs.statSync(f).mtimeMs); } catch (e) { skipped.push(`${path.basename(f)}: ${e.message}`); continue; }
		for (const [id, name] of got.models) {
			const was = known.get(id);
			// Two different models under one id: neither names a call that lacks its own name.
			const now = was === undefined ? name : was === null || rateModel('antigravity', was) !== rateModel('antigravity', name) ? null : was;
			if (now !== was) { known.set(id, now); learn.run(id, now); }
		}
		read.push({ f, stamp, got });
	}
	for (const { f, stamp, got } of read) each(f, stamp, () => {
		for (const { call, keys } of got.calls) {
			const { modelId, ...c } = call, own = concrete(c.model) ? c.model : '';
			const learned = known.get(modelId), fixed = learned === null ? undefined : AGY_MODELS[modelId];
			c.model = own || learned || fixed || c.model || (modelId ? `antigravity-model-${modelId}` : 'antigravity-unknown');
			c.mq = own ? 4 : learned ? 3 : fixed ? 2 : 1;
			if (keys.length) saveKeyed(c, keys); else save(c);
		}
	});

	if (fs.existsSync(src.omp)) each(src.omp, `${stampOf(src.omp)}/${stampOf(`${src.omp}-wal`)}`, () => {
		const omp = new DatabaseSync(src.omp, { readOnly: true });
		try {
			for (const m of omp.prepare(`SELECT session_file, entry_id, provider, model, timestamp, input_tokens i, output_tokens o,
				cache_read_tokens r, cache_write_tokens w, cost_total usd, cost_unpriced u FROM messages WHERE total_tokens > 0`).all()) {
				const local = m.provider === 'llama.cpp';
				save({ id: `omp:${path.basename(m.session_file)}:${m.entry_id}`, provider: 'omp', ts: m.timestamp, session: path.basename(m.session_file),
					model: m.model.slice(m.model.lastIndexOf('/') + 1), input: m.i, cached: m.r, written: m.w, output: m.o, reasoning: 0,
					usd: local ? 0 : m.u || !m.usd ? null : m.usd });
			}
		} finally { omp.close(); }
	});
	return skipped;
}

// Prices ---------------------------------------------------------------------

// LiteLLM's public price list, cut to what is needed: base, long-context and fast rates per token.
export function parseRates(doc) {
	const read = (e, tail, base, out) => {
		const get = (k) => (Number.isFinite(e[k + tail]) ? e[k + tail] : null);
		const i = get('input_cost_per_token'), o = get('output_cost_per_token') ?? out ?? null;
		if (i === null || o === null) return null;
		const cache = (k, f, or = i) => get(k) ?? (base && base.i > 0 ? (base[f] / base.i) * i : or);
		const w = cache('cache_creation_input_token_cost', 'w');
		return { i, o, r: cache('cache_read_input_token_cost', 'r'), w, w1: cache('cache_creation_input_token_cost_above_1hr', 'w1', w) };
	};
	const speeds = (e, base, tail) => {
		const x = e.provider_specific_entry?.fast;
		return { ...base, fast: x > 0 ? Object.fromEntries(Object.entries(base).map(([k, v]) => [k, v * x])) : read(e, `${tail}_priority`, base),
			ultrafast: read(e, `${tail}_ultrafast`, base) };
	};
	const all = new Map(), alias = new Map(), first = new Set(['anthropic', 'deepseek', 'gemini', 'meta', 'mistral', 'openai', 'xai']);
	for (const [name, e] of Object.entries(doc)) {
		const base = e && typeof e === 'object' ? read(e, '') : null;
		if (!base) continue;
		const tiers = [...new Set(Object.keys(e).map((k) => /^input_cost_per_token_above_(\d{1,7})k_tokens/.exec(k)?.[1]).filter(Boolean))]
			.map((k) => ({ over: k * 1000, rate: speeds(e, read(e, `_above_${k}k_tokens`, base, base.o) ?? base, `_above_${k}k_tokens`) }))
			.sort((a, b) => b.over - a.over);
		all.set(name.trim().toLowerCase(), { ...speeds(e, base, ''), tiers });
	}
	for (const [name, rate] of all) { // "gemini/gemini-4-neon" also answers to "gemini-4-neon", the maker's own price first
		const cut = name.lastIndexOf('/'), bare = cut === -1 ? name.replace(/^anthropic\./, '') : name.slice(cut + 1);
		if (bare === name || all.has(bare)) continue;
		const own = cut !== -1 && first.has(name.slice(0, name.indexOf('/')));
		if (!alias.has(bare) || (own && !alias.get(bare).own)) alias.set(bare, { rate, own });
	}
	for (const [bare, { rate }] of alias) all.set(bare, rate);
	return all;
}

// Prices are kept in the ledger, so a model that leaves the public list keeps its last known price.
export async function updateRates(db, { fetcher = fetch, fallback = path.join(os.homedir(), '.t3', 'userdata', 'usage-model-rates.json') } = {}) {
	const at = Number(db.prepare("SELECT v FROM meta WHERE k = 'rates_at'").get()?.v ?? 0);
	const used = db.prepare('SELECT DISTINCT provider, model FROM calls').all().map((r) => rateModel(r.provider, r.model).toLowerCase());
	const have = new Set(db.prepare('SELECT model FROM rates').all().map((r) => r.model));
	const missing = used.filter((m) => !have.has(m)).sort().join();
	const asked = db.prepare("SELECT v FROM meta WHERE k = 'rates_missing'").get()?.v ?? '';
	if (Date.now() - at < DAY && missing === asked) return;
	let doc;
	try {
		const res = await fetcher(RATES_URL, { signal: AbortSignal.timeout(20_000) });
		if (!res.ok) throw new Error(`HTTP ${res.status}`);
		doc = await res.json();
	} catch (e) {
		if (have.size) return;
		doc = JSON.parse(fs.readFileSync(fallback, 'utf8')).document;
	}
	const rates = parseRates(doc), put = db.prepare('INSERT OR REPLACE INTO rates VALUES (?, ?)'), meta = db.prepare('INSERT OR REPLACE INTO meta VALUES (?, ?)');
	db.exec('BEGIN IMMEDIATE');
	for (const m of new Set(used)) if (rates.has(m)) put.run(m, JSON.stringify(rates.get(m)));
	const left = db.prepare('SELECT model FROM rates').all().map((r) => r.model);
	meta.run('rates_at', String(Date.now()));
	meta.run('rates_missing', used.filter((m) => !left.includes(m)).sort().join());
	db.exec('COMMIT');
}

// What one call would have cost through the API, split by kind of token.
export function price(c, rate) {
	if (!rate) return c.usd === null ? null : { usd: c.usd, saved: 0, parts: null };
	const tier = rate.tiers.find((t) => c.input + c.cached + c.written > t.over)?.rate;
	const r = c.speed === 'standard' ? tier ?? rate : tier?.[c.speed] ?? rate[c.speed] ?? tier ?? rate;
	const w1 = Math.min(c.written1h, c.written);
	const parts = [c.input * r.i, c.cached * r.r, (c.written - w1) * r.w + w1 * r.w1, c.output * r.o];
	const sum = parts[0] + parts[1] + parts[2] + parts[3], saved = c.cached * (r.i - r.r);
	if (c.usd === null) return { usd: sum, saved, parts };
	return sum > 0 ? { usd: c.usd, saved, parts: parts.map((p) => (p * c.usd) / sum) } : { usd: c.usd, saved, parts: null };
}

// Summary --------------------------------------------------------------------

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const dayStart = (t) => { const d = new Date(t); d.setHours(0, 0, 0, 0); return d.getTime(); };
const addDays = (t, n) => { const d = new Date(t); d.setDate(d.getDate() + n); return d.getTime(); };
const name = (t) => { const d = new Date(t); return `${MONTHS[d.getMonth()]} ${d.getDate()}`; };

// Bars for a range: hours for a day, days up to about four months, then weeks, then months.
export function bars(range, now, oldest) {
	const today = dayStart(now), out = [];
	if (range === '24h') {
		const last = new Date(now).setMinutes(0, 0, 0);
		for (let i = 23; i >= 0; i--) { const t = last - i * HOUR; out.push({ from: t, label: `${new Date(t).getHours() % 12 || 12} ${new Date(t).getHours() < 12 ? 'AM' : 'PM'}` }); }
		return out;
	}
	const span = { '7d': 7, '30d': 30, '90d': 90, '1y': 365 }[range] ?? Math.max(1, Math.round((today - dayStart(oldest)) / DAY) + 1);
	const from = addDays(today, 1 - span);
	if (span <= 120) for (let i = 0; i < span; i++) out.push({ from: addDays(from, i) });
	else if (span <= 740) {
		// Whole weeks counted back from today; the first one may be short.
		for (let t = addDays(today, -6); ; t = addDays(t, -7)) { out.unshift({ from: Math.max(t, from) }); if (t <= from) break; }
	} else {
		const d = new Date(from);
		out.push({ from });
		for (let m = 1; ; m++) { const t = new Date(d.getFullYear(), d.getMonth() + m, 1).getTime(); if (t > today) break; out.push({ from: t }); }
		return out.map((b) => ({ ...b, label: `${MONTHS[new Date(b.from).getMonth()]} ${new Date(b.from).getFullYear()}` }));
	}
	return out.map((b, i) => {
		const end = addDays(out[i + 1]?.from ?? addDays(today, 1), -1);
		return { ...b, label: end > b.from ? `${name(b.from)} – ${name(end)}` : name(b.from) };
	});
}

export function summarize(db, now = Date.now()) {
	const rates = new Map(db.prepare('SELECT model, rate FROM rates').all().map((r) => [r.model, JSON.parse(r.rate)]));
	const calls = db.prepare('SELECT * FROM calls WHERE ts <= ? ORDER BY ts').all(now + HOUR);
	const oldest = calls[0]?.ts ?? now, sets = RANGES.map((range) => {
		const b = bars(range, now, oldest);
		return { range, bars: b, providers: new Map(), at: 0 };
	});
	const rateOf = new Map(), days = new Map();
	for (const c of calls) {
		const key = `${c.provider}\0${c.model}`;
		if (!rateOf.has(key)) rateOf.set(key, rates.get(rateModel(c.provider, c.model).toLowerCase()));
		const p = price(c, rateOf.get(key)), tokens = c.input + c.cached + c.written + c.output;
		const slot = Math.floor(c.ts / 900_000); // every time zone's midnight is on a quarter hour
		if (!days.has(slot)) days.set(slot, dayStart(c.ts));
		for (const s of sets) {
			if (c.ts < s.bars[0].from) continue;
			while (s.at + 1 < s.bars.length && c.ts >= s.bars[s.at + 1].from) s.at++;
			let g = s.providers.get(c.provider);
			if (!g) s.providers.set(c.provider, g = { usd: 0, tokens: 0, input: 0, cached: 0, written: 0, output: 0, reasoning: 0, saved: 0, calls: 0, unpriced: 0,
				parts: [0, 0, 0, 0], sessions: new Set(), days: new Set(), models: new Map(), barUsd: s.bars.map(() => 0), barTokens: s.bars.map(() => 0) });
			let m = g.models.get(c.model);
			if (!m) g.models.set(c.model, m = { usd: 0, tokens: 0, unpriced: 0, calls: 0 });
			for (const k of ['input', 'cached', 'written', 'output', 'reasoning']) g[k] += c[k];
			g.calls++; m.calls++; g.tokens += tokens; m.tokens += tokens; g.barTokens[s.at] += tokens;
			g.sessions.add(c.session); g.days.add(days.get(slot));
			if (!p) { g.unpriced++; m.unpriced++; continue; }
			g.usd += p.usd; m.usd += p.usd; g.saved += p.saved; g.barUsd[s.at] += p.usd;
			p.parts?.forEach((v, i) => { g.parts[i] += v; });
		}
	}
	const cents = (v) => Math.round(v * 10_000) / 10_000;
	return {
		version: 1, updated: Math.floor(now / 1000), since: name(oldest) + `, ${new Date(oldest).getFullYear()}`,
		ranges: Object.fromEntries(sets.map((s) => [s.range, {
			bars: s.bars.map((b) => b.label), from: s.range === '24h' ? s.bars[0].label : name(s.bars[0].from) + (now - s.bars[0].from > 330 * DAY ? `, ${new Date(s.bars[0].from).getFullYear()}` : ''),
			to: s.range === '24h' ? 'Now' : name(now),
			providers: PROVIDERS.filter((p) => s.providers.has(p)).map((id) => {
				const g = s.providers.get(id);
				return { ...g, id, usd: cents(g.usd), saved: cents(g.saved), parts: g.parts.map(cents), sessions: g.sessions.size,
					days: [...g.days].map((d) => Math.round((d - dayStart(oldest)) / DAY)), barUsd: g.barUsd.map(cents),
					models: [...g.models].map(([model, m]) => ({ model, ...m, usd: cents(m.usd) })) };
			}),
		}])),
	};
}

// Pictures for phones --------------------------------------------------------

// The phone app draws neither stacked bars nor this plugin's colours, so narrow pages show the
// same chart as a PNG. Sixteen flat colours keep each one to a few kilobytes.
const INK = [[0, 0, 0, 0], [128, 132, 142, 60], [128, 132, 142, 130], [230, 230, 227, 255], [217, 119, 87, 255], [139, 122, 209, 255], [47, 168, 159, 255],
	[160, 163, 172, 255], [98, 101, 111, 255], [203, 205, 211, 255], [245, 246, 248, 255]];
const COLOR = { codex: 3, claude: 4, antigravity: 5, omp: 6 }, PARTS = [7, 8, 9, 10];

export function png(w, h, px) {
	const chunk = (type, data) => {
		const body = Buffer.concat([Buffer.from(type), data]), out = Buffer.alloc(body.length + 8);
		out.writeUInt32BE(data.length); body.copy(out, 4); out.writeUInt32BE(zlib.crc32(body), body.length + 4);
		return out;
	};
	const head = Buffer.alloc(13), rows = Buffer.alloc((w + 1) * h);
	head.writeUInt32BE(w); head.writeUInt32BE(h, 4); head.set([8, 3, 0, 0, 0], 8);
	for (let y = 0; y < h; y++) rows.set(px.subarray(y * w, (y + 1) * w), y * (w + 1) + 1);
	return Buffer.concat([Buffer.from([137, 80, 78, 71, 13, 10, 26, 10]), chunk('IHDR', head), chunk('PLTE', Buffer.from(INK.flatMap((c) => c.slice(0, 3)))),
		chunk('tRNS', Buffer.from(INK.map((c) => c[3]))), chunk('IDAT', zlib.deflateSync(rows, { level: 6 })), chunk('IEND', Buffer.alloc(0))]);
}

function canvas(w, h) {
	const px = new Uint8Array(w * h);
	return { px, png: () => png(w, h, px), box(x0, y0, x1, y1, ink) { for (let y = Math.max(0, y0); y < Math.min(h, y1); y++) px.fill(ink, y * w + Math.max(0, x0), y * w + Math.min(w, x1)); },
		// Clears what lies outside a rounded corner; dx and dy point from the corner into the shape.
		round(x, y, r, dx, dy) { for (let i = 0; i < r; i++) for (let j = 0; j < r; j++) if ((r - i - 0.5) ** 2 + (r - j - 0.5) ** 2 > r * r) {
			const cx = dx > 0 ? x + i : x - 1 - i, cy = dy > 0 ? y + j : y - 1 - j;
			if (cy >= 0 && cy < h) px[cy * w + cx] = 0;
		} } };
}

// Each entry of stacks is one bar: [ink, value] from the bottom up. With even, every bar is 100%.
export function drawBars(stacks, even = false, w = 1080, h = 480) {
	const c = canvas(w, h), base = h - 3, sums = stacks.map((s) => s.reduce((n, [, v]) => n + v, 0)), top = Math.max(...sums), step = w / stacks.length;
	const gap = Math.min(12, Math.max(3, Math.round(step * 0.2))), tall = base - 6;
	for (const [i, s] of stacks.entries()) {
		const x0 = Math.round(i * step + gap / 2), x1 = Math.max(x0 + 2, Math.round((i + 1) * step - gap / 2));
		let sum = 0, y = base;
		for (const [ink, v] of s) {
			if (!(v > 0)) continue;
			sum += v;
			const to = Math.min(y, base - Math.round((sum / (even ? sums[i] : top)) * tall));
			c.box(x0, to, x1, y, ink);
			y = to;
		}
		const r = Math.min(9, Math.floor((x1 - x0) / 2), base - y);
		if (r > 1) { c.round(x0, y, r, 1, 1); c.round(x1, y, r, -1, 1); }
	}
	for (const g of [1, 2 / 3, 1 / 3]) { // grid behind the bars
		const y = base - Math.round(g * tall);
		for (let x = 0; x < w; x++) for (let k = 0; k < 2; k++) if (!c.px[(y + k) * w + x]) c.px[(y + k) * w + x] = 1;
	}
	c.box(0, base, w, h, 2);
	return c.png();
}

export function drawSplit(parts, w = 1080, h = 24) {
	const c = canvas(w, h), sum = parts.reduce((a, b) => a + b, 0);
	let at = 0;
	for (const [i, v] of parts.entries()) {
		const x0 = Math.round((at / sum) * w);
		at += v;
		c.box(x0 ? x0 + 4 : 0, 0, Math.round((at / sum) * w), h, PARTS[i]);
	}
	for (const [x, dx] of [[0, 1], [w, -1]]) { c.round(x, 0, h / 2, dx, 1); c.round(x, h, h / 2, dx, -1); }
	return c.png();
}

function drawDot(ink) {
	const c = canvas(36, 36);
	c.box(0, 0, 36, 36, ink);
	for (const [x, dx] of [[0, 1], [36, -1]]) for (const [y, dy] of [[0, 1], [36, -1]]) c.round(x, y, 18, dx, dy);
	return c.png();
}

export function pictures(summary) {
	const out = new Map(Object.entries(COLOR).map(([id, ink]) => [`dot-${id}`, drawDot(ink)]));
	for (const [i, ink] of PARTS.entries()) out.set(`dot-part-${i + 1}`, drawDot(ink));
	for (const [range, r] of Object.entries(summary.ranges)) for (const who of ['all', ...r.providers.map((p) => p.id)]) {
		const list = r.providers.filter((p) => who === 'all' || p.id === who);
		if (!list.length) continue;
		for (const [metric, key] of [['usd', 'barUsd'], ['tokens', 'barTokens']]) {
			const stacks = r.bars.map((_, i) => list.map((p) => [COLOR[p.id], p[key][i]]));
			out.set(`${range}-${who}-${metric}`, drawBars(stacks));
			if (who === 'all') out.set(`${range}-${who}-${metric}-share`, drawBars(stacks, true));
		}
		const parts = [0, 1, 2, 3].map((i) => list.reduce((n, p) => n + p.parts[i], 0));
		if (parts.some((v) => v > 0)) out.set(`${range}-${who}-split`, drawSplit(parts));
	}
	return out;
}

async function main([dir]) {
	if (!dir) throw new Error('usage: node history.mjs DIR');
	fs.mkdirSync(dir, { recursive: true });
	const db = openLedger(path.join(dir, 'ledger.db')), t0 = Date.now();
	const skipped = scan(db);
	await updateRates(db);
	const out = path.join(dir, 'summary.json');
	const summary = summarize(db), art = path.join(dir, 'pictures');
	fs.mkdirSync(art, { recursive: true });
	for (const [file, data] of pictures(summary)) fs.writeFileSync(path.join(art, `${file}.png`), data);
	fs.writeFileSync(`${out}.tmp`, JSON.stringify({ ...summary, skipped: skipped.length }));
	fs.renameSync(`${out}.tmp`, out);
	const { n } = db.prepare('SELECT count(*) n FROM calls').get();
	db.close();
	console.log(JSON.stringify({ calls: n, ms: Date.now() - t0, skipped }));
}
if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
	main(process.argv.slice(2)).catch((e) => { console.error(e.message); process.exitCode = 1; });
}
