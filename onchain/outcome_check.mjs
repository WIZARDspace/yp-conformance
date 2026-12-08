// Read-only: what became of the sessions opened on testnet in the last N finalized blocks.
// Usage: node outcome_check.mjs [--blocks 9000] [--mature 3700] [--end BLOCK] [--rpc URL] [--cache FILE]   re-run with the same --cache to resume
// Exit 0 = report printed, 2 = broke or blocks unread.
import { readFileSync, writeFileSync, renameSync, existsSync } from "fs";
import { apply, cohort, outcome, stage, rate, FAILED } from "./outcomes.mjs";
const broke = (why) => { console.error(`broke: ${why}`); process.exit(2); };
process.on("uncaughtException", (e) => broke(e?.message ?? e));
const { ApiPromise, HttpProvider } = await import("@polkadot/api");
const arg = (k, d) => { const i = process.argv.indexOf("--" + k); return i < 0 ? d : process.argv[i + 1]; };
const int = (k, d) => { const v = arg(k, d); if (v !== null && !/^[1-9]\d*$/.test(String(v))) broke(`--${k} must be a positive integer`); return v === null ? null : +v; };
const URL_ = arg("rpc", "https://testnet.flop.network/"), CACHE = arg("cache", null), MATURE = int("mature", 3700), TRIES = Number(process.env.TRIES ?? 8);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
// JSON-RPC batch, with one shared pause when the server says to slow down.
let pauseUntil = 0, slowed = 0;
async function batch(calls) {
  for (let i = 0; ; i++) {
    const w = pauseUntil - Date.now(); if (w > 0) await sleep(w);
    try {
      const r = await fetch(URL_, { method: "POST", headers: { "content-type": "application/json" }, signal: AbortSignal.timeout(45000), body: JSON.stringify(calls.map(([method, params], id) => ({ jsonrpc: "2.0", id, method, params }))) });
      if (r.status === 429) { slowed++; pauseUntil = Date.now() + 15000; throw Error("429"); }
      if (!r.ok) throw Error(`HTTP ${r.status}`);
      const j = await r.json(); if (!Array.isArray(j)) throw Error(j?.error?.message ?? "not a batch reply");
      const out = calls.map(() => undefined); for (const x of j) { if (x.error) throw Error(x.error.message); out[x.id] = x.result; }
      if (out.includes(undefined)) throw Error("short batch"); return out;
    } catch (e) { if (i >= 2 * TRIES) throw e; await sleep(Math.min(20000, 1500 * (i + 1))); }
  }
}
let api; for (let i = 0; !api; i++) {
  const p = new HttpProvider(URL_, {}, 30000), a = new ApiPromise({ provider: p, noInitWarn: true, throwOnConnect: true });
  try { await Promise.race([a.isReadyOrError, sleep(40000).then(() => { throw Error("connect timeout"); })]); api = a; }
  catch (e) { a.disconnect().catch(() => {}); if (i >= TRIES) broke(`could not connect: ${e?.message ?? e}`); await sleep(Math.min(60000, 5000 * 2 ** i)); }
}
const WARM = Number(api.consts.computeChannel.forceOpenAckWindow ?? api.consts.computeChannel.ackWindow ?? 600);
let S = CACHE && existsSync(CACHE) ? JSON.parse(readFileSync(CACHE)) : null;
if (!S) {
  const [fh] = await batch([["chain_getFinalizedHead", []]]), [hd] = await batch([["chain_getHeader", [fh]]]), fin = parseInt(hd.number, 16);
  const end = Math.min(int("end", null) ?? fin, fin); S = { start: Math.max(1, end - int("blocks", 9000) + 1), end, next: null, ch: {} }; S.next = S.start;
}
const spec = async (b) => { const [h] = await batch([["chain_getBlockHash", [b]]]); return (await batch([["state_getRuntimeVersion", [h]]]))[0].specVersion; };
const [s0, s1] = [await spec(S.start - 1), await spec(S.end)];
if (s0 !== s1 || s1 !== api.runtimeVersion.specVersion.toNumber()) broke(`runtime changed in range (${s0} -> ${s1}): use a smaller range`);
const EV = api.query.system.events.key(), T = api.query.system.events.creator.meta.type.asPlain, TN = api.registry.createLookupType(T);
const FLOP = (x) => Number(x.toBigInt() / 10n ** 12n) / 1e6, save = () => { if (CACHE) { writeFileSync(CACHE + ".tmp", JSON.stringify(S)); renameSync(CACHE + ".tmp", CACHE); } };
const STEP = 12, LANES = 2;
async function chunk(a, b) {
  const nums = Array.from({ length: b - a + 1 }, (_, i) => a + i), hs = await batch(nums.map((n) => ["chain_getBlockHash", [n]]));
  const raw = await batch(hs.map((h) => ["state_getStorage", [EV, h]])); const opened = [], rows = [];
  nums.forEach((n, i) => { for (const { event: e } of api.registry.createType(TN, raw[i])) {
    if (e.section !== "computeChannel") continue;
    const f = Object.fromEntries(e.meta.fields.map((x, k) => [x.name.toString(), e.data[k]])); if (!f.channel_id) continue;
    const g = { channel_id: f.channel_id.toHex(), agent: f.agent?.toString(), miner: f.miner?.toString(), escrow: f.escrow ? FLOP(f.escrow) : null, total: f.total ? FLOP(f.total) : null };
    rows.push([n, e.method, g]); if (e.method === "ChannelOpened") opened.push([g.channel_id, hs[i]]);
  } });
  const st = opened.length ? await batch(opened.map(([id, h]) => ["state_getStorage", [api.query.computeChannel.channels.key(id), h]])) : [];
  const dur = {}; opened.forEach(([id], i) => { if (st[i]) dur[id] = api.registry.createType(api.registry.createLookupType(api.query.computeChannel.channels.creator.meta.type.asMap.value), st[i]).sla.maxDuration.toNumber(); });
  return { rows, dur };
}
// Chunks finish out of order but are applied in order, so a resumed run never skips or repeats a block.
let round = 0;
while (S.next <= S.end) {
  const jobs = []; for (let a = S.next; a <= S.end && jobs.length < LANES; a += STEP) jobs.push([a, Math.min(a + STEP - 1, S.end)]);
  const res = await Promise.all(jobs.map(([a, b]) => chunk(a, b))).catch((e) => { save(); broke(`unread from block ${S.next}: ${e.message}`); });
  for (const { rows, dur } of res) { for (const [n, m, f] of rows) apply(S.ch, n, m, f); for (const [id, d] of Object.entries(dur)) if (S.ch[id]) S.ch[id].maxDuration = d; }
  S.next = jobs.at(-1)[1] + 1; if (++round % 10 === 0) { save(); console.error(`at ${S.next} of ${S.end} (slowed ${slowed}x)`); }
}
save();
const all = cohort(S.ch, S.start, S.end, MATURE, WARM), open = all.filter((c) => c.openBlock !== null), P = (r) => `${r.pct === null ? "n/a" : r.pct.toFixed(1) + "%"} failed (${r.bad} of ${r.ok + r.bad}${r.other ? `, ${r.other} undecided` : ""})`;
const tally = (l, f) => l.reduce((t, c) => ((t[f(c)] = (t[f(c)] || 0) + 1), t), {}), group = (l, f) => { const g = {}; for (const c of l) (g[f(c)] ??= []).push(c); return g; };
console.log(`runtime ${s1}, blocks ${S.start}-${S.end}; sessions requested in blocks ${S.start + WARM}-${S.end - MATURE}: ${all.length}`);
console.log("requested:", tally(all, (c) => c.kind), "all outcomes:", tally(all, (c) => outcome(c, S.end)));
console.log("(failed = opened but not paid out; it does not say whose fault)"); console.log(`OPENED SESSIONS ${open.length}: ${P(rate(open, S.end))}`);
const bad = open.filter((c) => FAILED.has(outcome(c, S.end)));
console.log(`escrow: failed ${bad.reduce((a, c) => a + c.escrow, 0).toFixed(1)} FLOP of ${open.filter((c) => outcome(c, S.end) === "settled" || FAILED.has(outcome(c, S.end))).reduce((a, c) => a + c.escrow, 0).toFixed(1)}`);
console.log("failed, furthest stage:", tally(bad, stage)); console.log("settled, furthest stage:", tally(open.filter((c) => outcome(c, S.end) === "settled"), stage));
const late = open.filter((c) => c.end === "settled" && c.maxDuration !== null && c.endBlock > c.openBlock + c.maxDuration).length; console.log(`settled after its lifetime: ${late}`);
const bin = (x, edges, unit) => { const i = edges.findIndex((e) => x <= e); return i < 0 ? `> ${edges.at(-1)} ${unit}` : `<= ${edges[i]} ${unit}`; };
for (const [t, f] of [["opened by", (c) => c.kind], ["escrow", (c) => bin(c.escrow, [0.1, 0.6, 1.5, 3, 10], "FLOP")], ["lifetime", (c) => (c.maxDuration === null ? "unknown" : bin(c.maxDuration, [300, 600, 900, 1200, 3600], "blocks"))]]) for (const [k, l] of Object.entries(group(open, f)).sort()) console.log(`  ${t} ${k}: ${P(rate(l, S.end))}`);
const m = Object.entries(group(open, (c) => c.miner)).map(([k, l]) => [k, l, rate(l, S.end)]), big = m.filter(([, l]) => l.length >= 5);
console.log(`miners ${m.length}, agents ${new Set(open.map((c) => c.agent)).size}; with >= 5 sessions: ${big.length}, of which none failed ${big.filter(([, , r]) => !r.bad).length}, none settled ${big.filter(([, , r]) => !r.ok).length}`);
const rs = big.map(([, , r]) => r.pct).filter((x) => x !== null).sort((a, b) => a - b); if (rs.length) console.log(`median miner (>= 5): ${rs[Math.floor(rs.length / 2)].toFixed(1)}% failed`);
const top = m.sort((a, b) => b[2].bad - a[2].bad).filter((x) => x[2].bad).slice(0, 10); console.log(`top 10 miners by failures hold ${top.reduce((a, x) => a + x[2].bad, 0)} of ${bad.length}`); for (const [k, l, r] of top) console.log(`  ${k} ${P(r)} from ${new Set(l.map((c) => c.agent)).size} agents`);
const ag = Object.values(group(open, (c) => c.agent)).sort((a, b) => b.length - a.length); console.log(`busiest agent: ${ag[0]?.length ?? 0} sessions; one session per agent-miner pair: ${P(rate(Object.values(group(open, (c) => c.agent + c.miner)).map((l) => l[0]), S.end))}`);
process.exit(0);
