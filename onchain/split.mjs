// Pure rules, no network. R12.1a / D-0545 profile 1, exact integer split of a payable (all BigInt base units).
export function split(payable) {
  const validatorGross = (payable * 150n) / 1000n, audit = (payable * 10000n) / 1000000n;
  return { miner: payable - validatorGross, standard: validatorGross - audit, audit };
}
// One settlement -> { status: "ok" | "differs" | "unchecked", why }.
// s: { cooperative, feeProfile, escrow, tariff, minerPaid, burned, standard, audit } with null for what was not observed.
// Cooperative close: payable = the whole escrow (R12.1a, F.3). Unilateral close: payable = the stored tariff P (R12.1d).
export function judge(s) {
  if (s.feeProfile !== 1) return { status: "unchecked", why: `fee profile ${s.feeProfile}` };
  if (s.escrow === null) return { status: "unchecked", why: "channel not in parent-block state" };
  const payable = s.cooperative ? s.escrow : s.tariff;
  if (payable === null) return { status: "unchecked", why: "unilateral close without a stored tariff" };
  if (payable > s.escrow) return { status: "differs", why: `payable ${payable} > escrow ${s.escrow}` };
  const e = split(payable), bad = [];
  if (s.minerPaid !== e.miner) bad.push(`miner ${s.minerPaid} != ${e.miner}`);
  if ((s.standard ?? 0n) !== e.standard) bad.push(`validator ${s.standard} != ${e.standard}`);
  if ((s.audit ?? 0n) !== e.audit) bad.push(`audit ${s.audit} != ${e.audit}`);
  if (s.burned !== 0n) bad.push(`burned ${s.burned} != 0`);
  return bad.length ? { status: "differs", why: bad.join("; ") } : { status: "ok", why: "" };
}
// Exit status: 2 = blocks unread, or fewer than half the settlements (or none) could be checked; 1 = a mismatch; 0 = all checked match.
export function exitCode(rows, unread) {
  const checked = rows.filter((r) => r.status !== "unchecked").length;
  if (unread || !checked || checked * 2 < rows.length) return 2;
  return rows.some((r) => r.status === "differs") ? 1 : 0;
}
