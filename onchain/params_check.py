#!/usr/bin/env python3
"""Compare the Yellow Paper's published parameters with a live FLOP chain. Read-only.

The params YAML names, per parameter, the runtime constant or storage item that carries it
(`on_chain:`). This reads them all at one finalized block and compares them with the mirror's
value and, where Appendix A of the hosted edition states one, the hosted value.

  ok         the chain equals the newest published value
  stale-doc  the chain equals the hosted value but not the mirror's (or the reverse)
  differs    the chain equals no published value
  absent     the YAML names a chain item the runtime does not have
  uncompared no numeric value, or a unit/encoding this does not convert
Parameters the YAML marks `source_only` have no chain item and are only counted.

Usage: params_check.py [--rpc URL] [--snapshot F] [--params F] [--hosted F] [--min-compared N] [--json]
Exit: 0 = no differs/absent, 1 = some, 2 = the check broke or compared fewer than --min-compared items.
"""
from __future__ import annotations

import argparse, html, json, os, re, shutil, subprocess, sys, time, urllib.error, urllib.request
from fractions import Fraction
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
HOSTED = "https://flop.finance/intro/yellowpaper/"
RPC = "https://testnet.flop.network/"
MIN_COMPARED = 80  # 95 on 2026-12-08; far fewer means the YAML or the runtime changed shape, not that all is well


def number(x) -> Fraction | None:
    if isinstance(x, bool):
        return None
    try:
        return Fraction(str(x).replace("_", "").replace(",", "").strip())
    except (ValueError, ZeroDivisionError):
        return None


TOKEN = re.compile(r"VFY(?:\s*/\s*([\d_]+))?$")  # "VFY / 50_000_000": the runtime's token unit, floor-divided, in base units


def chain_value(x, e: dict, decimals: int) -> Fraction | None:
    """A published value in the chain's encoding; None if it is not numeric."""
    m = TOKEN.match(str(x).strip())
    if m:
        return Fraction(10**decimals // int((m.group(1) or "1").replace("_", "")))
    v = number(x)
    return None if v is None else to_chain(v, e, decimals)


def entries(doc: dict) -> list[dict]:
    """Every {name, value, ...} mapping, wherever the file nests it."""
    out, stack = [], [doc]
    while stack:
        x = stack.pop()
        if isinstance(x, dict):
            if "name" in x and "value" in x:
                out.append(x)
            stack.extend(x.values())
        elif isinstance(x, list):
            stack.extend(x)
    return sorted(out, key=lambda e: e["name"])


def hosted_values(page: str) -> dict[str, str]:
    """Appendix A rows of the hosted edition: name -> first token of the value cell."""
    out = {}
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", page, re.S):
        c = [html.unescape(re.sub(r"<[^>]+>", "", x)).strip() for x in re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)]
        if len(c) >= 4 and re.fullmatch(r"[a-z][a-z0-9_]+", c[0]) and c[2].startswith("§"):
            m = re.match(r"-?[\d_.]+(?=\s|$)|VFY(?: / [\d_]+)?", c[1])
            if m:
                out[c[0]] = m.group(0)
    return out


def to_chain(v: Fraction, e: dict, decimals: int) -> Fraction:
    oc = e["on_chain"]
    if str(e.get("unit", "")).split("/")[0].strip() == "FLOP" or oc.get("token_units"):
        v *= 10**decimals
    return v * Fraction(str(oc.get("multiplier", 1))) / Fraction(str(oc.get("divisor", 1)))


def compare(doc: dict, hosted: dict[str, str], snap: dict) -> tuple[list[dict], int]:
    dec = int(doc["meta"]["decimals"])
    rows, source_only = [], 0
    for e in entries(doc):
        oc = e.get("on_chain")
        if not isinstance(oc, dict):
            continue
        sites = [("constant", s) for s in oc.get("constants") or []] + [("storage", s) for s in oc.get("storage") or []]
        if not sites:
            source_only += 1
            continue
        for kind, site in sites:
            got = snap["constants" if kind == "constant" else "storage"].get(site.lower())
            raw = oc.get("governed_value", e["value"]) if kind == "storage" else e["value"]
            mv, hv = chain_value(raw, e, dec), chain_value(hosted[e["name"]], e, dec) if e["name"] in hosted else None
            r = {"name": e["name"], "kind": kind, "site": site, "chain": got, "mirror": str(raw), "hosted": hosted.get(e["name"]),
                 "unit": e.get("unit"), "decision": e.get("decision"), "pending": oc.get("pending_upgrade")}
            g = number(got) if got is not None else None
            if got is None:
                r["status"] = "absent"
            elif g is None or mv is None:
                r["status"] = "uncompared"
            else:
                m_ok = g == mv
                h_ok = None if hv is None else g == hv
                r["expect"] = str(hv if hv is not None else mv)
                r["status"] = "ok" if m_ok and h_ok is not False else "stale-doc" if m_ok or h_ok else "differs"
            rows.append(r)
    return rows, source_only


def read(path: str | None, url: str) -> str:
    if path:
        return Path(path).read_text()
    for i in range(4):
        try:
            return urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"}), timeout=60).read().decode()
        except urllib.error.HTTPError as ex:
            if ex.code < 500 and ex.code != 429 or i == 3:
                raise
        except OSError:
            if i == 3:
                raise
        time.sleep(2 * (i + 1))
    raise AssertionError("unreachable")


def main() -> int:
    ap = argparse.ArgumentParser()
    for a in ("rpc", "snapshot", "params", "hosted"):
        ap.add_argument("--" + a, default=RPC if a == "rpc" else None)
    ap.add_argument("--min-compared", type=int, default=MIN_COMPARED)
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()
    doc = yaml.safe_load(read(a.params, "https://raw.githubusercontent.com/flop-labs/yellowpaper/main/params/flop-protocol-params.yaml"))
    hosted = hosted_values(read(a.hosted, HOSTED))
    if len(hosted) < 50:
        raise RuntimeError(f"hosted Appendix A parsed to {len(hosted)} rows: page layout changed?")
    if a.snapshot:
        snap = json.loads(Path(a.snapshot).read_text())
    else:
        st = [s for e in entries(doc) if isinstance(e.get("on_chain"), dict) for s in e["on_chain"].get("storage") or []]
        for _ in range(4):  # a dropped first connection makes polkadot.js exit instead of reconnecting
            p = subprocess.run([os.environ.get("NODE") or shutil.which("node") or "node", "snapshot.mjs", a.rpc, *st], cwd=HERE, capture_output=True, text=True, timeout=180)
            if p.returncode == 0:
                break
        else:
            raise RuntimeError(p.stderr[-400:])
        snap = json.loads(p.stdout.strip().splitlines()[-1])
    rows, so = compare(doc, hosted, snap)
    if a.json:
        print(json.dumps({"snapshot": {k: snap[k] for k in ("block", "hash", "genesis", "spec_name", "spec_version")}, "source_only": so, "rows": rows}, indent=1))
    else:
        n: dict[str, int] = {}
        for r in rows:
            n[r["status"]] = n.get(r["status"], 0) + 1
        print(f"{snap['spec_name']} {snap['spec_version']} block {snap['block']} {snap['hash']}\n{len(rows)} chain items: {n}; {so} parameters have no chain item")
        for r in rows:
            if r["status"] != "ok":
                print(f"{r['status']:10} {r['name']} [{r['unit']}] {r['site']}: chain {r['chain']} | mirror {r['mirror']} hosted {r['hosted']} (expect {r.get('expect')}) {r['decision'] or ''} {'PENDING '+str(r['pending']) if r['pending'] else ''}")
    compared = sum(r["status"] in ("ok", "stale-doc", "differs") for r in rows)
    if compared < a.min_compared:
        raise RuntimeError(f"only {compared} items compared, expected at least {a.min_compared}")
    return int(any(r["status"] in ("differs", "absent") for r in rows))


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as ex:  # any crash is 2: Python's own exit status for one is 1, which here means a mismatch
        print(f"broke: {type(ex).__name__}: {ex}", file=sys.stderr)
        raise SystemExit(2)
