#!/usr/bin/env python3
"""No network. Run: python3 test_onchain.py (the split tests need node)."""
import json, os, shutil, subprocess, tempfile, unittest
from pathlib import Path
import sys
sys.path.insert(0, str(Path(__file__).resolve().parent))
import params_check as pc

def run(entry, chain, hosted=None, kind="constants"):
    doc = {"meta": {"decimals": 18}, "parameters": [{"name": "p_x", **entry}]}
    snap = {"constants": {}, "storage": {}}
    if chain is not None:
        snap[kind]["a.b"] = chain
    return pc.compare(doc, {"p_x": hosted} if hosted else {}, snap)[0][0]["status"]

C = {"constants": ["A.B"]}
class Params(unittest.TestCase):
    def test_equal(self): self.assertEqual(run({"value": 600, "unit": "blocks", "on_chain": C}, "600"), "ok")
    def test_differs(self): self.assertEqual(run({"value": 600, "unit": "blocks", "on_chain": C}, "601"), "differs")
    def test_absent(self): self.assertEqual(run({"value": 600, "unit": "blocks", "on_chain": C}, None), "absent")
    def test_flop_scaled(self): self.assertEqual(run({"value": 96, "unit": "FLOP", "on_chain": C}, str(96 * 10**18)), "ok")
    def test_flop_unscaled_differs(self): self.assertEqual(run({"value": 96, "unit": "FLOP", "on_chain": C}, "96"), "differs")
    def test_multiplier(self): self.assertEqual(run({"value": 20, "unit": "percent", "on_chain": {**C, "multiplier": 10000000}}, "200000000"), "ok")
    def test_hosted_newer(self): self.assertEqual(run({"value": 999_999, "unit": "G_n/s", "on_chain": C}, "10000000", "10_000_000"), "stale-doc")
    def test_both_wrong(self): self.assertEqual(run({"value": 1, "unit": "x", "on_chain": C}, "3", "2"), "differs")
    def test_hosted_wrong(self): self.assertEqual(run({"value": 3, "unit": "x", "on_chain": C}, "3", "2"), "stale-doc")
    def test_token_expr(self): self.assertEqual(run({"value": "VFY / 30_240_000", "unit": "FLOP per G_n", "on_chain": C}, "33068783068"), "ok")
    def test_text(self): self.assertEqual(run({"value": "n/a", "unit": "x", "on_chain": C}, "3"), "uncompared")
    def test_governed_storage(self):
        e = {"value": 5, "unit": "x", "on_chain": {"storage": ["A.B"], "governed_value": 7}}
        self.assertEqual(run(e, "7", kind="storage"), "ok")
    def test_hosted_row(self):
        page = "<tr><td>p_x</td><td><code>VFY / 5</code> base</td><td>§1</td><td>D</td></tr><tr><td>p_y</td><td>6_0 blocks</td><td>§1</td><td></td></tr>"
        self.assertEqual(pc.hosted_values(page), {"p_x": "VFY / 5", "p_y": "6_0"})

NODE = os.environ.get("NODE") or shutil.which("node")
@unittest.skipUnless(NODE, "node not found")
class Split(unittest.TestCase):
    def judge(self, **o):
        # a real settlement with rounding dust: testnet block 1014025, channel 0xa3630c41…
        s = {"cooperative": True, "feeProfile": 1, "escrow": "926233304158604181n", "tariff": "null", "minerPaid": "787298308534813554n", "burned": "0n", "standard": "129672662582204586n", "audit": "9262333041586041n", **o}
        js = "{" + ",".join(f"{k}:{json.dumps(v) if not isinstance(v, str) else v}" for k, v in s.items()) + "}"
        p = subprocess.run([NODE, "--input-type=module", "-e", f'import {{judge}} from "./split.mjs"; console.log(judge({js}).status)'], cwd=Path(__file__).parent, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout.strip()
    def test_real(self): self.assertEqual(self.judge(), "ok")
    def test_one_atom_miner(self): self.assertEqual(self.judge(minerPaid="787298308534813555n"), "differs")
    def test_one_atom_audit(self): self.assertEqual(self.judge(audit="9262333041586042n"), "differs")
    def test_missing_validator(self): self.assertEqual(self.judge(standard="null"), "differs")
    def test_burn(self): self.assertEqual(self.judge(burned="1n"), "differs")
    def test_legacy_profile(self): self.assertEqual(self.judge(feeProfile=0), "unchecked")
    def test_unilateral_uses_tariff(self): self.assertEqual(self.judge(cooperative=False, tariff="926233304158604181n", escrow="2000000000000000000n"), "ok")
    def test_unilateral_no_tariff(self): self.assertEqual(self.judge(cooperative=False), "unchecked")
    def test_payable_over_escrow(self): self.assertEqual(self.judge(cooperative=False, tariff="926233304158604182n"), "differs")

class ParamsExit(unittest.TestCase):
    """The exit status is what a script trusts: 0 only if enough was compared, 1 only for a real mismatch."""
    def run_main(self, yaml_text, chain="600", n=90):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            (d / "p.yaml").write_text(yaml_text)
            (d / "h.html").write_text("".join(f"<tr><td>h_{'a' * i}</td><td>1</td><td>§1</td><td></td></tr>" for i in range(1, 61)))
            (d / "s.json").write_text(json.dumps({"block": 1, "hash": "0x", "genesis": "0x", "spec_name": "x", "spec_version": 1, "storage": {}, "constants": {f"a.b{i}": chain for i in range(n)}}))
            return subprocess.run([sys.executable, "params_check.py", "--params", d / "p.yaml", "--hosted", d / "h.html", "--snapshot", d / "s.json"], cwd=Path(pc.__file__).parent, capture_output=True, text=True).returncode
    def doc(self, key="on_chain", value="600", n=90):
        return "meta: {decimals: 18}\nparameters:\n" + "".join(f"- {{name: p{i}, value: {value}, unit: x, {key}: {{constants: [A.B{i}]}}}}\n" for i in range(n))
    def test_match(self): self.assertEqual(self.run_main(self.doc()), 0)
    def test_mismatch(self): self.assertEqual(self.run_main(self.doc(), chain="601"), 1)
    def test_key_renamed(self): self.assertEqual(self.run_main(self.doc(key="onchain")), 2)
    def test_all_text(self): self.assertEqual(self.run_main(self.doc(value="unstated")), 2)
    def test_too_few(self): self.assertEqual(self.run_main(self.doc(n=79)), 2)
    def test_empty_yaml(self): self.assertEqual(self.run_main(""), 2)

@unittest.skipUnless(NODE, "node not found")
class SettleExit(unittest.TestCase):
    def code(self, statuses, unread=0):
        rows = json.dumps([{"status": s} for s in statuses])
        p = subprocess.run([NODE, "--input-type=module", "-e", f'import {{exitCode}} from "./split.mjs"; console.log(exitCode({rows}, {unread}))'], cwd=Path(__file__).parent, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        return int(p.stdout)
    def test_all_ok(self): self.assertEqual(self.code(["ok", "ok"]), 0)
    def test_mismatch(self): self.assertEqual(self.code(["ok", "differs"]), 1)
    def test_few_unchecked(self): self.assertEqual(self.code(["ok", "ok", "unchecked"]), 0)
    def test_all_unchecked(self): self.assertEqual(self.code(["unchecked"] * 3), 2)
    def test_most_unchecked(self): self.assertEqual(self.code(["ok", "unchecked", "unchecked"]), 2)
    def test_none(self): self.assertEqual(self.code([]), 2)
    def test_unread(self): self.assertEqual(self.code(["ok"], unread=1), 2)

@unittest.skipUnless(NODE and (Path(__file__).parent / "node_modules").is_dir(), "run npm install first")
class SettleRun(unittest.TestCase):
    def rc(self, *a):
        return subprocess.run([NODE, "settle_check.mjs", "--rpc", "http://127.0.0.1:9", *a], cwd=Path(__file__).parent, capture_output=True, timeout=120).returncode
    def test_bad_blocks(self):
        for v in ("abc", "0", "-5", "1.5"):
            self.assertEqual(self.rc("--blocks", v), 2, v)
    def test_blocks_without_value(self): self.assertEqual(self.rc("--blocks"), 2)
    def test_unreachable_rpc(self): self.assertEqual(self.rc("--blocks", "5"), 2)

if __name__ == "__main__":
    unittest.main()
