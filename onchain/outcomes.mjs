// Pure rules, no network: what became of each compute channel, from its events.
// ch: { kind, agent, miner, escrow (FLOP), reqBlock, openBlock, maxDuration, evidence, toploc, end, endBlock }
//   kind: "force" (force_open) | "offer" (signed offer) | "direct" (open_channel); null fields were not observed.
const ENDS = { Settled: "settled", TimedOutRefunded: "refunded", ForceOpenExpired: "never-acked", FraudUpheld: "fraud", ToplocFraudUpheld: "fraud",
  DegradedRefunded: "refunded-other", ToplocEscalationTimedOut: "refunded-other", UnrecoverableTranscriptVoided: "refunded-other", AuditDataForfeited: "refunded-other" };
export function apply(map, block, name, f) {
  if (!f.channel_id) return;
  const c = (map[f.channel_id] ??= { kind: null, agent: null, miner: null, escrow: null, reqBlock: null, openBlock: null, maxDuration: null, evidence: 0, toploc: 0, forward: false, held: false, end: null, endBlock: null });
  const who = () => { c.agent = f.agent; c.miner = f.miner; c.escrow = f.escrow; };
  if (name === "ForceOpenRequested") { c.kind = "force"; c.reqBlock = block; who(); }
  else if (name === "ChannelOpened") { c.openBlock = block; c.kind ??= "direct"; c.reqBlock ??= block; who(); }
  else if (name === "OfferAccepted") c.kind = "offer";
  else if (name === "ForwardChannelOpened") c.forward = true;
  else if (name === "SessionEvidenceRegistered") c.evidence++;
  else if (name === "ToplocEvidenceSubmitted") c.toploc++;
  else if (name === "EscrowToppedUp") c.escrow = f.total;
  else if (name === "SettlementPosted" || name === "DisputeOpened" || name === "ToplocEscalationOpened") c.held = true; // a claim or verdict is pending, possibly for days
  else if (ENDS[name]) { c.end = ENDS[name]; c.endBlock = block; }
}
// Channels requested in [start, end - mature] whose opening was seen; later ones have not had time to finish.
// The first `warmup` blocks only collect requests: a force-open requested before the range and acked inside it would
// otherwise look like a direct open. warmup must be at least the chain's ack window. Bonded forwards are left out.
export function cohort(map, start, end, mature, warmup) {
  return Object.entries(map).map(([id, c]) => ({ id, ...c })).filter((c) => c.reqBlock !== null && c.reqBlock >= start + warmup && c.reqBlock <= end - mature && !c.forward);
}
export function outcome(c, end) {
  if (c.end) return c.end;
  if (c.openBlock === null) return "never-acked";
  if (c.held) return "held";
  if (c.maxDuration === null) return "unknown";
  return end > c.openBlock + c.maxDuration ? "expired" : "running"; // expired: past its lifetime, not settled, refund not claimed yet
}
// "Failed" means opened but not paid out. It does not say whose fault: an agent that never sent a prompt also ends in a refund.
export const FAILED = new Set(["refunded", "expired", "refunded-other", "fraud"]);
// How far a failed channel got, judged only by what it recorded on chain.
export const stage = (c) => (c.toploc ? "TOPLOC evidence on chain" : c.evidence ? "session evidence registered" : "no evidence on chain");
export function rate(list, end) {
  let ok = 0, bad = 0, other = 0;
  for (const c of list) { const o = outcome(c, end); if (o === "settled") ok++; else if (FAILED.has(o)) bad++; else other++; }
  return { ok, bad, other, pct: ok + bad ? (100 * bad) / (ok + bad) : null };
}
