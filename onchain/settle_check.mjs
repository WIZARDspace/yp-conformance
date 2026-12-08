// Read-only: check every settlement in the last N finalized blocks against R12.1a (85/15 split, 1% audit from the validator leg, no burn).
// Usage: node settle_check.mjs [--blocks 500] [--rpc URL] [--end BLOCK]     exit 0 = all match, 1 = a mismatch,
// 2 = broke, blocks unread, or too few settlements checked
const broke = (why) => { console.error(`broke: ${why}`); process.exit(2); };
process.on("uncaughtException", (e) => broke(e?.message ?? e)); // Node's own exit status for a crash is 1, which here means a mismatch
process.on("exit", (c) => { if (c === 13) { console.error("broke: could not connect"); process.exitCode = 2; } }); // polkadot.js gave up: await never settled
const { ApiPromise, HttpProvider } = await import("@polkadot/api");
const { judge, exitCode } = await import("./split.mjs");
const arg = (k, d) => { const i = process.argv.indexOf("--" + k); return i < 0 ? d : process.argv[i + 1]; };
const int = (k, d) => { const v = arg(k, d); if (v !== null && !/^[1-9]\d*$/.test(String(v))) broke(`--${k} must be a positive integer`); return v === null ? null : +v; };
const N = int("blocks", 500), END = int("end", null);
const api = await ApiPromise.create({ provider: new HttpProvider(arg("rpc", "https://testnet.flop.network/"), {}, 30000), noInitWarn: true });
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const retry = async (f) => { for (let i = 0; ; i++) try { return await f(); } catch (e) { if (i >= 5) throw e; await sleep(1500 * (i + 1)); } };
const fin = (await retry(async () => api.rpc.chain.getHeader(await api.rpc.chain.getFinalizedHead()))).number.toNumber();
const end = Math.min(END ?? fin, fin), start = Math.max(1, end - N + 1);
const spec = async (b) => (await retry(async () => api.rpc.state.getRuntimeVersion(await api.rpc.chain.getBlockHash(b)))).specVersion.toNumber();
const [s0, s1] = [await spec(start - 1), await spec(end)];
if (s0 !== s1 || s1 !== api.runtimeVersion.specVersion.toNumber()) { console.error(`runtime changed in range (${s0} -> ${s1}): use a smaller range`); process.exit(2); }
const q = api.query.computeChannel, E = api.events.computeChannel, rows = [], unread = [];
const obj = (ev) => Object.fromEntries(ev.meta.fields.map((f, i) => [f.name.toString(), ev.data[i]]));
async function block(b) {
  const h = await api.rpc.chain.getBlockHash(b), evs = (await api.query.system.events.at(h)).map((e) => e.event);
  const settled = evs.filter((e) => E.Settled.is(e)); if (!settled.length) return [];
  const parent = await api.rpc.chain.getBlockHash(b - 1), out = [];
  const amount = (K, id) => { const m = evs.filter((e) => K.is(e)).map(obj).filter((o) => o.channel_id.toHex() === id); return m.length ? m.reduce((a, o) => a + o.amount.toBigInt(), 0n) : null; };
  for (const ev of settled) {
    const o = obj(ev), id = o.channel_id.toHex();
    const [c, fp, tp] = await Promise.all([q.channels.at(parent, id), q.channelFeeProfiles.at(parent, id), q.settlementTariffPay.at(parent, id)]);
    const tv = tp.isSome === undefined ? tp : tp.isSome ? tp.unwrap() : null;
    const s = { cooperative: o.cooperative.isTrue, feeProfile: +fp.toString(), escrow: c.isSome ? c.unwrap().escrow.toBigInt() : null, tariff: tv?.toBigInt ? tv.toBigInt() : null,
      minerPaid: o.miner_paid.toBigInt(), burned: o.burned.toBigInt(), standard: amount(E.ValidatorFeeAccrued, id), audit: amount(E.AuditFeeEarmarked, id) };
    out.push({ block: b, id, ...s, ...judge(s) });
  }
  return out;
}
let next = start;
await Promise.all(Array.from({ length: 6 }, async () => { while (next <= end) { const b = next++; try { rows.push(...(await retry(() => block(b)))); } catch (e) { unread.push(b); } } }));
const n = {}, why = {}; let paid = 0n;
for (const r of rows) { const k = `${r.cooperative ? "cooperative" : "unilateral"} ${r.status}`; n[k] = (n[k] || 0) + 1; if (r.status === "unchecked") why[r.why] = (why[r.why] || 0) + 1; paid += r.minerPaid; }
console.log(`${api.runtimeVersion.specName} ${s1} blocks ${start}-${end}: ${rows.length} settlements, miners paid ${Number(paid / 10n ** 14n) / 1e4} FLOP`, n, Object.keys(why).length ? why : "");
for (const r of rows.filter((r) => r.status === "differs")) console.log(`DIFFERS block ${r.block} ${r.id}: ${r.why}`);
if (unread.length) console.log(`UNREAD ${unread.length} blocks: ${unread.slice(0, 10)}`);
const checked = rows.filter((r) => r.status !== "unchecked").length;
if (!checked || checked * 2 < rows.length) console.log(`TOO FEW CHECKED: ${checked} of ${rows.length}`);
process.exit(exitCode(rows, unread.length));
