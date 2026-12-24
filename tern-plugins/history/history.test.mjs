import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import test from 'node:test';
import zlib from 'node:zlib';
import { DatabaseSync } from 'node:sqlite';
import { bars, claudeCalls, codexReader, drawBars, openLedger, parseRates, pictures, price, rateModel, scan, summarize, updateRates } from './history.mjs';

function ledger(t) {
	const d = fs.mkdtempSync(path.join(os.tmpdir(), 'history-')), db = openLedger(path.join(d, 'ledger.db'));
	t.after(() => { db.close(); fs.rmSync(d, { recursive: true, force: true }); });
	return { d, db };
}
const src = (d) => ({ claude: [path.join(d, 'claude')], codex: [path.join(d, 'codex'), path.join(d, 'archive')], antigravity: [path.join(d, 'agy')], omp: path.join(d, 'stats.db') });
const all = (db) => db.prepare('SELECT * FROM calls ORDER BY ts, id').all();
const at = (s) => new Date(Date.UTC(2026, 11, 1, 12, 0, s)).toISOString();

const claude = (id, s, usage, extra = {}) => JSON.stringify({ type: 'assistant', timestamp: at(s), requestId: `req_${id}`, sessionId: 's1', message: { id, model: 'claude-opus-5-6', usage }, ...extra }) + '\n';

test('Claude: streamed copies count once, a half-written line waits, deleted logs stay', (t) => {
	const { d, db } = ledger(t);
	fs.mkdirSync(path.join(d, 'claude', 'p'), { recursive: true });
	const log = path.join(d, 'claude', 'p', 'a.jsonl');
	const next = claude('m2', 9, { input_tokens: 1, output_tokens: 2 });
	fs.writeFileSync(log, claude('m1', 1, { input_tokens: 10, cache_read_input_tokens: 100, output_tokens: 1 })
		+ claude('m1', 2, { input_tokens: 10, cache_read_input_tokens: 100, output_tokens: 50 }) + next.slice(0, 80));
	scan(db, src(d));
	assert.deepEqual(all(db).map((c) => [c.input, c.cached, c.output]), [[10, 100, 50]]);
	fs.appendFileSync(log, next.slice(80));
	scan(db, src(d));
	assert.equal(all(db).length, 2);
	// A resumed session copies old messages into a new file.
	fs.copyFileSync(log, path.join(d, 'claude', 'p', 'b.jsonl'));
	scan(db, src(d));
	assert.equal(all(db).length, 2);
	fs.rmSync(path.join(d, 'claude'), { recursive: true });
	scan(db, src(d));
	assert.equal(all(db).length, 2, 'calls outlive the log');
});

test('Claude: notices without a real model are skipped, advisor calls count', () => {
	assert.equal(claudeCalls(claude('x', 1, { input_tokens: 1 }, { message: { model: '<synthetic>', usage: {} } })).length, 0);
	const c = claudeCalls(claude('x', 1, { input_tokens: 1, output_tokens: 1, iterations: [{ type: 'advisor_message', model: 'claude-haiku-5-5', input_tokens: 7, output_tokens: 3 }] }));
	assert.deepEqual(c.map((x) => [x.model, x.input]), [['claude-opus-5-6', 1], ['claude-haiku-5-5', 7]]);
});

const usage = (i, c, o) => ({ input_tokens: i, cached_input_tokens: c, output_tokens: o, total_tokens: i + o });
const line = (s, type, payload) => JSON.stringify({ timestamp: at(s), type, payload });
const count = (s, last, total) => line(s, 'event_msg', { type: 'token_count', info: { last_token_usage: last, total_token_usage: total } });
const feed = (lines) => { const out = []; const f = codexReader((c) => out.push(c)); lines.forEach(f); return out; };

test('Codex: repeated readings, forked history and per-request records never count twice', () => {
	const meta = line(0, 'session_meta', { id: 's' }), turn = line(1, 'turn_context', { model: 'gpt-6.3-astra' });
	const twice = feed([meta, turn, count(2, usage(100, 40, 5), usage(100, 40, 5)), count(3, usage(100, 40, 5), usage(100, 40, 5)), count(4, usage(10, 0, 1), usage(110, 40, 6))]);
	assert.deepEqual(twice.map((c) => [c.input, c.cached, c.output]), [[60, 40, 5], [10, 0, 1]]);
	const fork = feed([line(0, 'session_meta', { id: 'f', forked_from_id: 's' }), line(0, 'turn_context', { model: 'm' }), count(0, usage(100, 0, 5), usage(100, 0, 5)), count(9, usage(20, 0, 2), usage(120, 0, 7))]);
	assert.deepEqual(fork.map((c) => c.input), [20]);
	const both = feed([meta, turn, line(2, 'token_usage_record', { response_id: 'r1', usage: usage(30, 10, 3) }), count(2, usage(30, 10, 3), usage(30, 10, 3))]);
	assert.deepEqual(both.map((c) => [c.id, c.input]), [['["codex","s","r1"]', 20]]);
});

test('Codex: a log that is compressed and archived later is the same log', (t) => {
	const { d, db } = ledger(t);
	const text = [line(0, 'session_meta', { id: 's' }), line(1, 'turn_context', { model: 'm' }), count(2, usage(100, 40, 5), usage(100, 40, 5))].join('\n');
	fs.mkdirSync(path.join(d, 'codex')); fs.mkdirSync(path.join(d, 'archive'));
	fs.writeFileSync(path.join(d, 'codex', 'r.jsonl'), text);
	scan(db, src(d));
	fs.writeFileSync(path.join(d, 'archive', 'r.jsonl.zst'), zlib.zstdCompressSync(Buffer.from(text)));
	scan(db, src(d));
	assert.equal(all(db).length, 1);
});

// A tiny protobuf writer: numbers, strings and nested messages.
const varint = (n) => { const o = []; do { o.push((n % 128) | (n > 127 ? 128 : 0)); n = Math.floor(n / 128); } while (n); return Buffer.from(o); };
const pb = (o) => Buffer.concat(Object.entries(o).map(([f, v]) => {
	if (typeof v === 'number') return Buffer.concat([varint(f * 8), varint(v)]);
	const b = typeof v === 'string' ? Buffer.from(v) : pb(v);
	return Buffer.concat([varint(f * 8 + 2), varint(b.length), b]);
}));

test('Antigravity: a call logged as a step and as a generation is one call', (t) => {
	const { d, db } = ledger(t);
	fs.mkdirSync(path.join(d, 'agy'));
	const agy = new DatabaseSync(path.join(d, 'agy', 'c1.db'));
	agy.exec('CREATE TABLE gen_metadata (idx INTEGER, data BLOB); CREATE TABLE steps (idx INTEGER, metadata BLOB)');
	const when = Date.UTC(2026, 11, 1) / 1000;
	agy.prepare('INSERT INTO gen_metadata VALUES (0, ?)').run(pb({ 1: { 3: 1532, 4: { 1: 1532, 2: 500, 3: 20, 5: 900, 12: 'B' }, 9: { 4: { 1: when } }, 19: 'gemini-4-neon' } }));
	agy.prepare('INSERT INTO steps VALUES (0, ?)').run(pb({ 8: { 1: when }, 9: { 1: 1532, 2: 500, 5: 900, 9: 12, 10: 18, 11: 'A', 12: 'B' } }));
	agy.close();
	scan(db, src(d));
	assert.deepEqual(all(db).map((c) => [c.model, c.ts, c.input, c.cached, c.output, c.reasoning]), [['gemini-4-neon', when * 1000, 500, 900, 30, 12]]);
	assert.equal(rateModel('antigravity', 'gemini-pro-orchestrator-neon'), 'gemini-4-neon');
	assert.equal(rateModel('antigravity', 'gemini-4-argon-trial'), 'gemini-4-argon');
});

const LIST = { 'anthropic/m': { input_cost_per_token: 2, output_cost_per_token: 10, cache_read_input_token_cost: 0.2, cache_creation_input_token_cost: 2.5,
	input_cost_per_token_above_200k_tokens: 4, output_cost_per_token_above_200k_tokens: 20 }, 'other/m': { input_cost_per_token: 9, output_cost_per_token: 9 } };
const call = (o) => ({ input: 0, cached: 0, written: 0, written1h: 0, output: 0, speed: 'standard', usd: null, ...o });

test('prices: the maker comes first, long prompts cost more, reported cost wins, unknown is not free', () => {
	const m = parseRates(LIST).get('m');
	assert.deepEqual(price(call({ input: 10, cached: 100, written: 4, output: 1 }), m).parts, [20, 20, 10, 10]);
	assert.equal(price(call({ input: 10, cached: 100 }), m).saved, 180);
	assert.equal(price(call({ input: 200_001 }), m).usd, 800_004);
	assert.equal(price(call({ input: 200_000 }), m).usd, 400_000);
	assert.equal(price(call({ input: 10, usd: 5 }), m).usd, 5);
	assert.equal(price(call({ input: 10 }), undefined), null);
});

test('a price that leaves the public list is kept', async (t) => {
	const { db } = ledger(t);
	db.prepare("INSERT INTO calls VALUES ('a','claude',1,'m','s',1,0,0,0,0,0,'standard',NULL,4,2)").run();
	const get = (doc) => async () => ({ ok: true, json: async () => doc });
	await updateRates(db, { fetcher: get(LIST) });
	db.exec("DELETE FROM meta");
	await updateRates(db, { fetcher: get({}) });
	assert.equal(JSON.parse(db.prepare("SELECT rate FROM rates WHERE model = 'm'").get().rate).i, 2);
});

test('bars cover each range without gaps, and totals match them', (t) => {
	const now = new Date(2026, 11, 24, 9, 30).getTime(), old = new Date(2024, 0, 15).getTime();
	assert.deepEqual(['24h', '7d', '30d', '90d', '1y'].map((r) => bars(r, now, old).length), [24, 7, 30, 90, 53]);
	assert.equal(bars('7d', now, old)[0].label, 'Dec 18');
	assert.equal(bars('all', now, now - 5 * 86_400_000).length, 6);
	assert.equal(bars('all', now, old).at(-1).label, 'Dec 2026');
	for (const r of ['1y', 'all']) { const b = bars(r, now, old).map((x) => x.from); assert.deepEqual(b, [...new Set(b)].sort((x, y) => x - y)); }
	const { d, db } = ledger(t);
	const put = db.prepare("INSERT INTO calls VALUES (?,?,?,'m',?,10,0,0,0,0,0,'standard',?,4,2)");
	put.run('a', 'claude', now - 3_600_000, 's1', 1); put.run('b', 'claude', now - 40 * 86_400_000, 's1', 2); put.run('c', 'omp', now - 400 * 86_400_000, 's2', 4);
	const s = summarize(db, now), sum = (r) => s.ranges[r].providers.reduce((n, p) => n + p.usd, 0);
	assert.deepEqual(['24h', '30d', '90d', '1y', 'all'].map(sum), [1, 1, 3, 3, 7]);
	for (const r of Object.values(s.ranges)) for (const p of r.providers) assert.equal(p.barUsd.reduce((a, b) => a + b, 0), p.usd);
});

test('phone pictures: one per range, app and measure, with bar heights that match the numbers', () => {
	const p = (id, barUsd) => ({ id, barUsd, barTokens: barUsd, parts: [1, 1, 0, 2] });
	const art = pictures({ ranges: { '7d': { bars: ['a', 'b'], providers: [p('codex', [1, 0]), p('claude', [1, 1])] }, '24h': { bars: ['a'], providers: [] } } });
	assert.deepEqual([...art.keys()].filter((k) => !k.startsWith('dot-')), ['7d-all-usd', '7d-all-usd-share', '7d-all-tokens', '7d-all-tokens-share', '7d-all-split', '7d-codex-usd', '7d-codex-tokens', '7d-codex-split', '7d-claude-usd', '7d-claude-tokens', '7d-claude-split']);
	const heights = (even) => {
		const file = drawBars([[[3, 1], [4, 1]], [[4, 1]], [[4, 0]]], even, 300, 109), at = file.indexOf('IDAT');
		const px = zlib.inflateSync(file.subarray(at + 4, at + 4 + file.readUInt32BE(at - 4)));
		const column = (x, ink) => Array.from({ length: 109 }, (_, y) => px[y * 301 + 1 + x]).filter((v) => v === ink).length;
		return [column(50, 3), column(50, 4), column(150, 3), column(150, 4), column(250, 4)];
	};
	assert.deepEqual(heights(false), [50, 50, 0, 50, 0]);
	assert.deepEqual(heights(true), [50, 50, 0, 100, 0], 'shares fill the height, an empty day stays empty');
});
