# yp-conformance

Checks the FLOP Yellow Paper against itself and against the live testnet
([`onchain/`](#live-chain-checks-onchain)), and alerts when something new turns up in the paper. It is
read-only: it never posts anything. A finding is a lead to verify by hand before citing it.

It compares the hosted edition (https://flop.finance/intro/yellowpaper/) with the mirror
`flop-labs/yellowpaper@main` (`yellowpaper.md`, `params/flop-protocol-params.yaml`,
`decisions/*.md`).

| kind | finds |
|---|---|
| `drift` | a paragraph, list item or table row whose text differs between the editions (word diff) |
| `drift-only` | a block present in one edition with no counterpart in the other |
| `drift-columns` | per section, table rows the hosted edition only extends (extra columns) |
| `decision-undef` | a `D-xxxx` cited by an edition with no `## D-xxxx` heading in `decisions/` |
| `param-undef` | an Appendix A parameter row whose name is not in the params YAML |
| `rule-undef` | an `Rn.m` referenced in an edition but never defined there |
| `status-mismatch` | an Appendix E item tagged `[PARTIAL]`/`[PLANNED]` whose Appendix H row (one citing it, or with a near-identical title) gives a different implementation status. A row covering several parts is read at the clause that cites the item. `[TBD]`/`[RATIFY]` are spec tags and are not compared |
| `money-impact` | a rule that money-path vectors depend on (the official `evidence/money-path-v1.json`, by each vector's requirements, and [flop-money-path-corpus](https://github.com/WIZARDspace/flop-money-path-corpus), by its README table, if checked out at `~/flop-money-path-corpus` or `$YPC_CORPUS`) whose text in `main` or hosted differs from the commit the vectors were written at. Baselines are cached in `~/.cache/yp-conformance/` |
| `value-mismatch` | a restated parameter value (`` `name` = 600 ``, `= 7 d`, `= 75%`, `= 2/3`) that disagrees with the params YAML once units are converted (1 block = `block_time_seconds`) |
| `symbol-undef` | a symbol in a rule's formula (mirror) glossed neither in that rule, its section, nor §1.1/§1.2; other glosses are listed, since they may carry another meaning (R1.2a's `R` vs §1.3's shard count) |

**Duplicate check.** When a run has new findings, the agent indexes every yellowpaper issue
and comment (~10 API calls, ~7 s) and appends to each alert where its specific terms
(symbols, D-ids, INV-ids, parameter names) are already mentioned, credited to whoever wrote
them: `mentioned in #165 (open; INV-M06 by @WIZARDspace)`. Rule ids alone only rank a match,
since they appear in many unrelated issues; a finding with nothing specific says
`rule id only` or `no searchable term`. A failed lookup is noted and never suppresses the alert.

Comparison ignores case, whitespace and punctuation. It skips mermaid diagrams, the site's
navigation and banners (the `IGNORE` list in `ypc.py`, one reason per entry), and Appendix H's
`Code path · tracker` column, which the mirror removes by design.

## Requirements

- Python 3.11+ (stdlib only, nothing to install)
- [`gh`](https://cli.github.com/), authenticated (`gh auth login`); it reads the public mirror through the GitHub API

## Running

```sh
python3 -I ypc.py           # live: fetch, check, report, alert on NEW findings
python3 -I test_ypc.py      # 33 tests, stdlib only, no network
```

- Each run writes `reports/latest.md` and `reports/latest.json`.
- Findings not seen in an earlier run (`~/.yp-conformance.state`) are appended to
  `~/YELLOWPAPER-ALERT.txt`.
- The first run records a baseline and does not itemise it.
- Exit codes: 0 = nothing new, 1 = new findings, 2 = the check broke, 3 = offline. A broken check
  writes `CHECK BROKE` to the alert file at once. No network (sleep, an outage) is logged only;
  it alerts `OFFLINE for N h` once after 6 hours, and `Back online` when checks resume.

`YPC_FIXTURE=<dir>` reads `yellowpaper.md`, `hosted.html`, `params.yaml` and `decisions/*.md`
from a directory instead of the network. `YPC_STATE`, `YPC_ALERT`, `YPC_REPORTS`, `YPC_OFFLINE`,
`YPC_CORPUS` and `YPC_CACHE` redirect the files it reads and writes.

## Live chain checks (`onchain/`)

Does the running testnet do what the Yellow Paper says? All are read-only and need no key or FLOP.

```sh
cd onchain && npm install && pip install pyyaml
python3 params_check.py                 # published parameters vs runtime constants, at one finalized block
node settle_check.mjs --blocks 600      # every settlement vs R12.1a's exact 85/15 split and 1% audit earmark
node outcome_check.mjs --cache c.json   # share of opened sessions that were not paid out, and how far they got
python3 test_onchain.py                 # tests, no network
```

`params_check.py` uses the chain item each parameter names under `on_chain:` in the params YAML. Its checks
stop there: parameters marked `source_only` are counted, not checked. `settle_check.mjs` recomputes each payout
from the escrow (cooperative close) or the stored tariff (unilateral close). It does not check refunds, or that
the claimed work was done. Both exit 0 only
if enough was checked and it all matched, 1 on a mismatch, and 2 if the check broke or could not check enough.

`outcome_check.mjs` is a measurement, not a pass/fail check: it exits 0 once the report is printed and 2 if it broke.
A session counts as failed if it opened but was not paid out, whoever was at fault. The default 9,000 blocks take
about half an hour on the public RPC; re-run with the same `--cache` to resume.

## Schedule

Hourly from cron, for example:

```cron
37 * * * * /usr/bin/python3 -I /path/to/yp-conformance/ypc.py >> /path/to/yp-conformance/cron.log 2>&1
```

## Not covered yet

- Symbols glossed only in prose without backticks ("the foreign duration") still flag: a lead, not a verdict.
- Contradictions in meaning between a normative section and an informative appendix (#161's class)
  need a reader. Only the measurable slice (restated values) is automated.
- Values restated without `=` ("**7 days** ([`channel_dispute_window_blocks`])") are not checked.
- Recomputing vectors under a changed rule: `money-impact` says which vectors rest on changed text;
  the new expected balances are still worked out by hand (flop-money-path-corpus).

## License

MIT, see `LICENSE`.
