"""Tests for ypc.py. Run: python3 -m unittest -v test_ypc (stdlib only, no network)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import ypc

MIRROR = """\
> Published mirror — 0.5.0 (draft). This file is generated.

# FLOP Yellow Paper

## 8. Vesting

- **R8.7 — Unlock credit.** Credit **MUST** accrue only from settled payouts (D-0517).

- **R8.8.** Credit stays per account; see R8.7 and R8.9.

```text
F_eff ≈ 2 · P_active · N
```

## 1.1 Glossary

| Term | Meaning |
|---|---|
| Escrow | the channel deposit `E` |

## 12. Sessions

- **R12.9 — Retention.** Retention `W` **MUST** exceed `D + 2·R`; settle pays `P ≤ E`, and the
  tariff `B_k(τ) = c_k × τ` holds for slot `k` with `c_k` bytes; the stake `stake_i × (1.1 if i ∈ W)`.

- **R12.10 — Escrow.** The escrow **MUST** hold `W + B_k`.

## Appendix A — Parameter Reference

| Name | Value | Unit |
|---|---|---|
| <a id="param-audit_fee_split_ppm"></a>`audit_fee_split_ppm` | 10_000 | ppm |
| `model_hash` | measured dm-verity root | §3.3 |

## Appendix G — Extrinsic Index

| Extrinsic | Pallet |
|---|---|
| claim_vested() | airdrop_vesting |

## Appendix H — Status

| Requirement | Status |
|---|---|
| Payout atomicity | PARTIAL |
"""

HOSTED = """\
<html><body><nav>Overview Roles ▾ Miner</nav><main>
<h1>FLOP Yellow Paper</h1>
<h2>8. Vesting</h2>
<ul>
<li><strong>R8.7 — Unlock credit.</strong> Credit <strong>MUST</strong> accrue from settled payouts and block rewards (D-0517, D-0599).</li>
<li><strong>R8.8.</strong> Credit stays per account; see R8.7 and R8.9.</li>
</ul>
<pre>F_eff ≈ 2 · P_active · N</pre>
<h2>Appendix A — Parameter Reference</h2>
<table><tr><th>Name</th><th>Value</th><th>Unit</th></tr>
<tr><td><code>audit_fee_split_ppm</code></td><td>10_000</td><td>ppm</td></tr>
<tr><td><code>inference_fee_miner_share_ppt</code></td><td>850</td><td>ppt</td></tr>
<tr><td><code>model_hash</code></td><td>measured dm-verity root</td><td>§3.3</td></tr>
</table>
<h2>Appendix G — Extrinsic Index</h2>
<table><tr><th>Extrinsic</th><th>Pallet</th><th>Origin</th></tr>
<tr><td>claim_vested()</td><td>airdrop_vesting</td><td>beneficiary (signed); vesting schedule must have matured past the cliff block</td></tr>
</table>
<h2>Appendix H — Status</h2>
<table><tr><th>Requirement</th><th>Status</th><th>Code path</th></tr>
<tr><td>Payout atomicity</td><td>PARTIAL</td><td>compute-channel payout_settlement; resolve_unrecoverable_transcript_inner; runtime cooperative_work_credit tests · #2375</td></tr>
</table>
<p>A paragraph that exists only on the site.</p>
</main></body></html>
"""

PARAMS = """\
parameters:
  - name: audit_fee_split_ppm
    value: 10_000
    unit: ppm
reference:
  - { name: protocol_upgrade_approval, value: 67 }
"""

DECISIONS = "## D-0517 — Unlock credit\n\ntext\n"


def fixture(root: Path, mirror=MIRROR, hosted=HOSTED) -> Path:
    (root / "decisions").mkdir(parents=True, exist_ok=True)
    (root / "yellowpaper.md").write_text(mirror)
    (root / "hosted.html").write_text(hosted)
    (root / "params.yaml").write_text(PARAMS)
    (root / "decisions" / "v0.5.md").write_text(DECISIONS)
    return root


def findings(mirror=MIRROR, hosted=HOSTED) -> list[ypc.Finding]:
    with tempfile.TemporaryDirectory() as d:
        os.environ["YPC_FIXTURE"] = str(fixture(Path(d), mirror, hosted))
        try:
            ypc.FIXTURE = os.environ["YPC_FIXTURE"]
            return ypc.run_checks(ypc.fetch())
        finally:
            ypc.FIXTURE = None
            del os.environ["YPC_FIXTURE"]


def kinds(fs, kind):
    return [f for f in fs if f.kind == kind]


class Checks(unittest.TestCase):
    def setUp(self):
        self.fs = findings()

    def test_changed_rule_is_paired_and_diffed(self):
        drift = kinds(self.fs, "drift")
        self.assertEqual(len(drift), 1, [f.summary for f in drift])
        self.assertTrue(drift[0].summary.startswith("R8.7 "))
        self.assertIn("block rewards", drift[0].detail)

    def test_unchanged_rule_and_code_block_are_not_reported(self):
        text = " ".join(f.summary + f.detail for f in self.fs)
        self.assertNotIn("R8.8 ", " ".join(f.summary for f in kinds(self.fs, "drift")))
        self.assertNotIn("P_active", text)

    def test_banner_and_navigation_are_ignored(self):
        text = " ".join(f.detail for f in self.fs)
        self.assertNotIn("Published mirror", text)
        self.assertNotIn("▾", text)

    def test_hosted_only_paragraph_and_row(self):
        only = [f.detail for f in kinds(self.fs, "drift-only")]
        self.assertIn("A paragraph that exists only on the site.", only)
        self.assertTrue(any(d.startswith("inference_fee_miner_share_ppt 850") for d in only), only)

    def test_extra_column_is_grouped_not_itemized(self):
        cols = kinds(self.fs, "drift-columns")
        self.assertEqual(len(cols), 1)
        self.assertIn("Appendix G", cols[0].summary)
        self.assertNotIn("claim_vested", " ".join(f.detail for f in kinds(self.fs, "drift-only")))

    def test_appendix_h_tracker_column_is_expected(self):
        self.assertNotIn("Payout atomicity", " ".join(f.summary + f.detail for f in self.fs))
        self.assertFalse([f for f in kinds(self.fs, "drift-columns") if "Appendix H" in f.summary])

    def test_undefined_decision_only_in_hosted(self):
        und = kinds(self.fs, "decision-undef")
        self.assertEqual([f.summary.split(":")[0] for f in und], ["hosted"])
        self.assertIn("D-0599", und[0].summary)

    def test_undefined_rule_reference(self):
        und = sorted(f.summary for f in kinds(self.fs, "rule-undef"))
        self.assertEqual(und, ["hosted: R8.9 referenced, never defined", "mirror: R8.9 referenced, never defined"])

    def test_rule_defined_mid_paragraph_is_defined(self):
        mirror = MIRROR.replace("see R8.7 and R8.9.", "see R8.7 and R8.9. R8.9. Defined inline here.")
        self.assertEqual(
            [f.summary for f in kinds(findings(mirror=mirror), "rule-undef")],
            ["hosted: R8.9 referenced, never defined"],
        )

    def test_formula_symbols_without_a_gloss(self):
        und = kinds(self.fs, "symbol-undef")
        self.assertEqual(len(und), 1, [f.summary for f in und])
        # D and R are never glossed; W is named in the rule, E in the §1.1 glossary, B_k and τ are
        # defined by the rule itself, i is the index of stake_i, P is glossed nowhere either.
        self.assertIn("`D`, `P`, `R` used in a formula", und[0].summary)
        self.assertTrue(und[0].summary.startswith("R12.9 "))  # R12.10 uses B_k, defined in its section

    def test_parameter_row_missing_from_yaml_but_not_summary_rows(self):
        und = [f.summary for f in kinds(self.fs, "param-undef")]
        self.assertEqual(und, ["hosted: Appendix A row `inference_fee_miner_share_ppt` is not a params YAML name"])

    def test_identical_editions_give_no_drift(self):
        same = findings(
            hosted=HOSTED.replace(
                "accrue from settled payouts and block rewards (D-0517, D-0599)",
                "accrue only from settled payouts (D-0517)",
            )
        )
        self.assertEqual(kinds(same, "drift"), [], [f.detail for f in kinds(same, "drift")])

    def test_wrong_value_is_reported_for_both_editions(self):
        fs = findings(
            mirror=MIRROR.replace("## Appendix A", "The earmark is `audit_fee_split_ppm` = 2%.\n\n## Appendix A"),
            hosted=HOSTED.replace(
                "<h2>Appendix A", "<p>The earmark is <code>audit_fee_split_ppm</code> = 2%.</p><h2>Appendix A"
            ),
        )
        self.assertEqual(sorted(f.summary.split(":")[0] for f in kinds(fs, "value-mismatch")), ["hosted", "mirror"])
        self.assertEqual(kinds(self.fs, "value-mismatch"), [])

    def test_keys_are_stable(self):
        self.assertEqual(sorted(f.key for f in self.fs), sorted(f.key for f in findings()))


VALUE_YAML = """\
meta:
  block_time_seconds: 1
parameters:
  - name: channel_ack_window_blocks
    value: 600
    unit: blocks
  - name: miner_share_ppt
    value: 750
    unit: parts-per-thousand
  - name: validator_attestation_threshold
    value: 666_666_666
    unit: perbill-parts
reference:
  - { name: protocol_upgrade_enactment_timelock, value: 1_209_600, unit: blocks, note: "14 d" }
  - { name: fip_decision_deposit, value: "RATIFY", unit: FLOP, note: "TBD" }
"""


class Values(unittest.TestCase):
    def check(self, line: str) -> list[ypc.Finding]:
        vals, block_s = ypc.yaml_values(VALUE_YAML)
        return ypc.values("mirror", ypc.markdown_blocks(line + "\n"), vals, block_s)

    def test_yaml_both_entry_styles(self):
        vals, block_s = ypc.yaml_values(VALUE_YAML)
        self.assertEqual(vals["channel_ack_window_blocks"], ("600", "blocks"))
        self.assertEqual(vals["protocol_upgrade_enactment_timelock"], ("1_209_600", "blocks"))
        self.assertEqual(block_s, 1)

    def test_restatements_in_other_units_agree(self):
        for line in [
            "ack window ([`channel_ack_window_blocks`](#param-channel_ack_window_blocks) = 600)",
            "split `miner_share_ppt` = 75% miners · rest",
            "threshold [`validator_attestation_threshold`](#x) = 2/3, root-governable",
            "timelock `protocol_upgrade_enactment_timelock` = 14 d before enactment",
            "deposit `fip_decision_deposit` = 5 FLOP placeholder",  # YAML says RATIFY: not comparable
        ]:
            self.assertEqual(self.check(line), [], line)

    def test_wrong_restatements_are_flagged(self):
        for line, shown in [
            ("ack window (`channel_ack_window_blocks` = 900)", "= 900"),
            ("split `miner_share_ppt` = 85% miners", "= 85%"),
            ("timelock `protocol_upgrade_enactment_timelock` = 7 d", "= 7d"),
            ("threshold `validator_attestation_threshold` = 1/2", "= 1/2"),
        ]:
            found = self.check(line)
            self.assertEqual(len(found), 1, line)
            self.assertIn(shown, found[0].summary)


ISSUES = [
    ypc.Issue(162, "erratum: R1.2a coupling", "open", "WIZARDspace", "R1.2a uses n_max and R undefined"),
    ypc.Issue(
        165,
        "edition drift",
        "open",
        "Tayadesu",
        "D-0525 85/15; inference_fee_miner_share_ppt\nINV-M06 burn leg",
        [("Tayadesu", "D-0525 85/15; inference_fee_miner_share_ppt"), ("WIZARDspace", "INV-M06 burn leg")],
    ),
    ypc.Issue(99, "unrelated", "closed", "someone", "R1.2a mentioned in passing; D-05250 only; xn_max no"),
]


class Duplicates(unittest.TestCase):
    def test_specific_terms_decide_and_rule_ids_only_rank(self):
        f = ypc.Finding("symbol-undef", "R1.2a", "R1.2a (mirror L203): `R`, `n_max` used in a formula", "")
        self.assertEqual(ypc.search_terms(f), ({"n_max"}, {"R1.2a"}))
        out = ypc.seen_in(f, ISSUES)
        self.assertTrue(out.startswith("mentioned in #162"), out)
        self.assertNotIn("#99", out)  # mentions R1.2a, but not n_max (and xn_max is not n_max)

    def test_decision_and_invariant_ids_match_exactly(self):
        d = ypc.Finding("decision-undef", "x", "hosted: D-0525 cited 10x, no `## D-0525` in decisions/", "")
        self.assertIn("#165", ypc.seen_in(d, ISSUES))
        self.assertNotIn("#99", ypc.seen_in(d, ISSUES))  # D-05250 is a different id
        inv = ypc.Finding("drift", "INV-M06", "INV-M06 (mirror L1972): hosted text differs", "[-x-]{+burn+}")
        self.assertEqual(ypc.seen_in(inv, ISSUES), "mentioned in #165 (open; INV-M06 by @WIZARDspace)")
        self.assertIn("D-0525 by @Tayadesu", ypc.seen_in(d, ISSUES))  # credit goes to who wrote it

    def test_money_impact_searches_vector_ids(self):
        f = ypc.Finding(
            "money-impact",
            "R12.1d",
            "R12.1d differs in hosted from b03378c, which official "
            "force-dust (landed), cooperative-1000 (pending) were written against",
            "",
        )
        self.assertEqual(ypc.search_terms(f)[0], {"force-dust", "cooperative-1000"})

    def test_no_match_and_rule_id_only_say_so(self):
        f = ypc.Finding("symbol-undef", "R1.2a", "R1.2a (mirror L203): `v_turn` used in a formula", "")
        self.assertEqual(ypc.seen_in(f, ISSUES), "no issue mentions v_turn (2 mention R1.2a)")
        short = ypc.Finding("symbol-undef", "R1.2a", "R1.2a (mirror L203): `T`, `n` used in a formula", "")
        self.assertTrue(ypc.seen_in(short, ISSUES).startswith("rule id only"))
        bare = ypc.Finding(
            "drift", "H.4", "H.4 Primitives (mirror L3804): hosted text differs", "[-drew,-]{+drew and+}"
        )
        self.assertEqual(ypc.seen_in(bare, ISSUES), "no searchable term (check by hand)")


class MoneyImpact(unittest.TestCase):
    BASE = "b" * 40

    def impact(self, mirror: str, hosted: str, packs: list[dict]) -> list[ypc.Finding]:
        with tempfile.TemporaryDirectory() as d:
            root = fixture(Path(d), mirror, hosted)
            (root / "money").mkdir()
            (root / "money" / "packs.json").write_text(json.dumps(packs))
            (root / "money" / f"{self.BASE}.md").write_text(MIRROR)  # the vectors were written at MIRROR
            ypc.FIXTURE = str(root)
            try:
                src = ypc.fetch()
                return ypc.money_impact(src, ypc.markdown_blocks(src.mirror_md), ypc.html_blocks(src.hosted_html))
            finally:
                ypc.FIXTURE = None

    def test_vectors_on_a_changed_rule_are_named(self):
        packs = [
            {"corpus": "official", "rule": "R8.7", "vectors": ["force-dust (landed)"], "baseline": self.BASE},
            {"corpus": "official", "rule": "R8.7", "vectors": ["force-full (landed)"], "baseline": self.BASE},
            {"corpus": "official", "rule": "R8.8", "vectors": ["unchanged (landed)"], "baseline": self.BASE},
        ]
        fs = self.impact(MIRROR, HOSTED, packs)
        self.assertEqual(len(fs), 1, [f.summary for f in fs])  # R8.7 changed in hosted only; R8.8 did not
        self.assertIn("R8.7 differs in hosted", fs[0].summary)
        self.assertIn("force-dust (landed), force-full (landed)", fs[0].summary)
        self.assertIn("block rewards", fs[0].detail)

    def test_change_in_main_and_removed_rule(self):
        mirror = MIRROR.replace("Credit stays per account", "Credit moves between accounts")
        packs = [{"corpus": "mine", "rule": "R8.8", "vectors": ["#80"], "baseline": self.BASE}]
        fs = self.impact(mirror, HOSTED.replace("<li><strong>R8.8.</strong>", "<li><strong>Gone.</strong>"), packs)
        summaries = sorted(f.summary for f in fs)
        self.assertEqual(len(summaries), 2, summaries)
        self.assertTrue(summaries[0].startswith("R8.8 differs in main from bbbbbbb"), summaries)
        self.assertTrue(summaries[1].startswith("R8.8 is gone from hosted; mine #80 depend on it"), summaries)

    def test_wired_into_run_checks(self):
        with tempfile.TemporaryDirectory() as d:
            root = fixture(Path(d))
            (root / "money").mkdir()
            pack = {"corpus": "official", "rule": "R8.7", "vectors": ["v (landed)"], "baseline": self.BASE}
            (root / "money" / "packs.json").write_text(json.dumps([pack]))
            (root / "money" / f"{self.BASE}.md").write_text(MIRROR)
            ypc.FIXTURE = str(root)
            try:
                self.assertEqual(len(kinds(ypc.run_checks(ypc.fetch()), "money-impact")), 1)
            finally:
                ypc.FIXTURE = None

    def test_rule_absent_at_baseline_is_skipped(self):
        packs = [{"corpus": "mine", "rule": "R99.1", "vectors": ["#1"], "baseline": self.BASE}]
        self.assertEqual(self.impact(MIRROR, HOSTED, packs), [])


STATUS_MD = """\
## Appendix E — Open Specification Items

**E.27 — Session max-duration extension + re-attestation cadence wiring `[PARTIAL]`.** Bound specified.

**E.53 — Re-execution checker lane `[PLANNED]`.** Not shipped.

**E.31 — DA-loss terminal settlement split `[TBD]`.** Open.

**E.60 — Fee router `[PARTIAL]`.** Some of it.

### H.5 HTLC, invariants, sessions

| Requirement / mechanism | Status |
|---|---|
| Session re-attestation cadence + max-duration extension | PLANNED |
| Tier 3 re-execution / dispute game | PARTIAL: slashing LIVE; independent re-execution lane PLANNED (E.53) |
| Terminal DA-loss settlement split | LIVE |
| Settlement fee routing | LIVE (E.60) |
"""


class Statuses(unittest.TestCase):
    def test_mismatches_and_their_exceptions(self):
        got = sorted(f.summary for f in ypc.statuses("mirror", ypc.markdown_blocks(STATUS_MD)))
        self.assertEqual(len(got), 2, got)
        # E.27: title match, PARTIAL vs PLANNED. E.60: cited, its clause says LIVE.
        self.assertTrue(got[0].startswith("mirror: E.27 ") and got[0].endswith("says PLANNED"), got)
        self.assertTrue(got[1].startswith("mirror: E.60 ") and got[1].endswith("says LIVE"), got)
        # Not flagged: E.53's own clause says PLANNED (the row headline PARTIAL covers more),
        # and E.31 is [TBD], a spec tag that is not compared with implementation status.

    def test_wired_for_both_editions(self):
        hosted_h = (
            "<h3>H.5 HTLC</h3><table><tr><th>Requirement / mechanism</th><th>Status</th></tr>"
            "<tr><td>Settlement fee routing</td><td>LIVE (E.60)</td></tr></table>"
            "<p><strong>E.60 — Fee router <code>[PARTIAL]</code>.</strong> Some.</p></main>"
        )
        fs = findings(mirror=MIRROR + "\n" + STATUS_MD, hosted=HOSTED.replace("</main>", hosted_h))
        editions = sorted({f.summary.split(":")[0] for f in kinds(fs, "status-mismatch")})
        self.assertEqual(editions, ["hosted", "mirror"])

    def test_hosted_table_cells_are_kept(self):
        html = (
            "<main><h3>H.5 HTLC</h3><table><tr><th>Requirement / mechanism</th><th>Status</th><th>Code path</th></tr>"
            "<tr><td>Settlement fee routing</td><td>LIVE</td><td>router · E.60</td></tr></table>"
            "<p><strong>E.60 — Fee router <code>[PARTIAL]</code>.</strong> Some.</p></main>"
        )
        got = [f.summary for f in ypc.statuses("hosted", ypc.html_blocks(html))]
        self.assertEqual(len(got), 1, got)
        self.assertIn("says LIVE", got[0])


class Main(unittest.TestCase):
    def run_main(self, root: Path, fixture_dir: Path, now: str | None = None) -> subprocess.CompletedProcess:
        env = dict(
            os.environ,
            YPC_FIXTURE=str(fixture_dir),
            YPC_STATE=str(root / "state"),
            YPC_ALERT=str(root / "alert"),
            YPC_REPORTS=str(root / "reports"),
            YPC_OFFLINE=str(root / "offline"),
        )
        env.pop("YPC_NOW", None)
        if now:
            env["YPC_NOW"] = now
        return subprocess.run(
            [sys.executable, "-I", str(HERE / "ypc.py")], env=env, capture_output=True, text=True, check=False
        )

    def test_baseline_then_quiet_then_new_finding(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            fx = fixture(root / "fx")
            first = self.run_main(root, fx)
            self.assertEqual(first.returncode, 1, first.stderr)
            self.assertIn("baseline", (root / "alert").read_text())
            self.assertTrue((root / "reports" / "latest.md").exists())
            self.assertEqual(self.run_main(root, fx).returncode, 0)  # nothing new: silent
            before = (root / "alert").read_text()
            fixture(fx, hosted=HOSTED.replace("</main>", "<p>R12.1a — A new fee split (D-0525).</p></main>"))
            third = self.run_main(root, fx)
            self.assertEqual(third.returncode, 1)
            added = (root / "alert").read_text()[len(before) :]
            self.assertIn("NEW drift-only", added)
            self.assertIn("no issue mentions D-0525", added)  # the fixture has no issues.json: an empty index
            self.assertIn("NEW decision-undef: hosted: D-0525", added)
            data = json.loads((root / "reports" / "latest.json").read_text())
            self.assertTrue(any(f["new"] for f in data["findings"]))

    def test_failed_duplicate_lookup_still_alerts(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            fx = fixture(root / "fx")
            self.run_main(root, fx)
            fixture(fx, hosted=HOSTED.replace("</main>", "<p>New text citing D-0525.</p></main>"))
            (fx / "issues.json").write_text("not json")
            r = self.run_main(root, fx)
            self.assertEqual(r.returncode, 1, r.stderr)
            alert = (root / "alert").read_text()
            self.assertIn("NEW decision-undef: hosted: D-0525", alert)
            self.assertIn("duplicate check failed", alert)

    def test_offline_is_quiet_then_alerts_once_then_recovers(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            fx = fixture(root / "fx")
            self.run_main(root, fx)  # baseline
            before = (root / "alert").read_text()
            (fx / "offline").write_text("")
            for at, code in [("2026-10-17T02:37:01Z", 3), ("2026-10-17T05:37:01Z", 3)]:
                self.assertEqual(self.run_main(root, fx, now=at).returncode, code)
            self.assertEqual((root / "alert").read_text(), before)  # a few hours offline: silent
            self.assertEqual(self.run_main(root, fx, now="2026-10-17T08:37:01Z").returncode, 3)
            self.assertEqual(self.run_main(root, fx, now="2026-10-17T09:37:01Z").returncode, 3)
            added = (root / "alert").read_text()[len(before) :]
            self.assertEqual(added.count("OFFLINE for 6 h (since 2026-10-17T02:37:01Z)"), 1, added)
            self.assertNotIn("CHECK BROKE", added)
            (fx / "offline").unlink()
            self.assertEqual(self.run_main(root, fx, now="2026-10-17T10:37:01Z").returncode, 0)
            self.assertIn("Back online after 8 h", (root / "alert").read_text())
            self.assertFalse((root / "offline").exists())

    def test_short_outage_recovers_silently(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            fx = fixture(root / "fx")
            self.run_main(root, fx)
            before = (root / "alert").read_text()
            (fx / "offline").write_text("")
            self.run_main(root, fx, now="2026-10-17T02:37:01Z")
            (fx / "offline").unlink()
            self.assertEqual(self.run_main(root, fx, now="2026-10-17T03:37:01Z").returncode, 0)
            self.assertEqual((root / "alert").read_text(), before)

    def test_broken_source_exits_2_and_alerts(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            r = self.run_main(root, root / "missing")
            self.assertEqual(r.returncode, 2)
            self.assertIn("CHECK BROKE", (root / "alert").read_text())
            self.assertFalse((root / "state").exists())


if __name__ == "__main__":
    unittest.main()
