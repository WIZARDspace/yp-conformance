#!/usr/bin/env python3
"""Yellow Paper conformance agent: edition drift + cross-reference checks.

Reads, never writes, anything upstream:
  - mirror:   flop-labs/yellowpaper@main  (yellowpaper.md, params YAML, decisions/*.md)
  - hosted:   https://flop.finance/intro/yellowpaper/

Checks (each finding carries a stable key, so a finding is alerted once):
  drift            a block (paragraph, list item, table row) whose text differs between the
                   hosted edition and the mirror, paired with its nearest counterpart
  drift-only       a block present in one edition with no counterpart in the other
  drift-columns    per section: table rows the hosted edition only extends (extra columns)
  decision-undef   a D-id cited by an edition but defined by no `## D-xxxx` heading in decisions/
  param-undef      a parameter-table row in an edition whose name is not in the params YAML
  rule-undef       an R-id referenced in an edition but never defined there ("Rn.m — ")
  symbol-undef     a symbol in a rule's formula (mirror) glossed neither in that rule, its section,
                   nor §1.1/§1.2; where else it is glossed is listed, since that may be another meaning
  status-mismatch  an Appendix E item tagged [PARTIAL]/[PLANNED] whose Appendix H row (citing it, or with a
                   near-identical title) gives a different implementation status
  money-impact     a rule that money-path vectors (official corpus, ~/flop-money-path-corpus) depend
                   on, whose text in main or hosted differs from the commit the vectors were written at
  value-mismatch   a restated parameter value ("`name` = 600", "= 7 d", "= 75%") that disagrees with
                   the params YAML, the document's machine-checkable numeric contract

Output: reports/latest.md + reports/latest.json every run; NEW findings are appended to
~/YELLOWPAPER-ALERT.txt. Nothing is posted anywhere: findings are leads to verify by hand.

Testing: YPC_FIXTURE=<dir> reads yellowpaper.md, hosted.html, params.yaml and decisions/*.md
from <dir> instead of the network; YPC_STATE / YPC_ALERT / YPC_REPORTS redirect the outputs.

Exit: 0 = nothing new, 1 = new findings, 2 = the check itself broke, 3 = offline (alerted only after
OFFLINE_ALERT_HOURS without a successful run).
"""

from __future__ import annotations

import datetime as dt
import difflib
import hashlib
import html
import json
import os
import re
import socket
import subprocess
import sys
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass
from fractions import Fraction
from html.parser import HTMLParser
from pathlib import Path

REPO = "flop-labs/yellowpaper"
HOSTED_URL = "https://flop.finance/intro/yellowpaper/"
HERE = Path(__file__).resolve().parent

STATE = Path(os.environ.get("YPC_STATE", Path.home() / ".yp-conformance.state"))
ALERT = Path(os.environ.get("YPC_ALERT", Path.home() / "YELLOWPAPER-ALERT.txt"))
REPORTS = Path(os.environ.get("YPC_REPORTS", HERE / "reports"))
FIXTURE = os.environ.get("YPC_FIXTURE")
OFFLINE = Path(os.environ.get("YPC_OFFLINE", Path.home() / ".yp-conformance.offline"))
OFFLINE_ALERT_HOURS = 6  # a sleep or a short outage stays quiet; a day without checks does not

RULE_DEF = re.compile(r"\b(R\d+\.\d+[a-z]?) — ")
RULE_DEF_START = re.compile(r"^(R\d+\.\d+[a-z]?)(?: —|\.? )")  # "R3.4a. …", "R1.2a — …", table cell
RULE_DEF_INLINE = re.compile(r"(?:[.:;]\s)(R\d+\.\d+[a-z]?)\. (?=[A-Z])")  # "… prose. R7.1b. An …"
RULE_REF = re.compile(r"\bR\d+\.\d+[a-z]?\b")
DECISION = re.compile(r"\bD-0\d{3}\b")
INVARIANT = re.compile(r"\bINV-[A-Z]*\d+\b")
IDENT = re.compile(r"^[a-z][a-z0-9_]*_[a-z0-9_]+$")
PAIR_MIN = 0.6  # below this similarity two blocks are reported as unrelated, not as an edit


# --- sources ------------------------------------------------------------------------------


@dataclass
class Sources:
    mirror_md: str
    hosted_html: str
    params_yaml: str
    decisions: dict[str, str]
    mirror_sha: str


def gh_raw(path: str, ref: str) -> str:
    out = subprocess.run(
        ["gh", "api", "-H", "Accept: application/vnd.github.raw", f"repos/{REPO}/contents/{path}?ref={ref}"],
        check=False,
        capture_output=True,
        text=True,
        timeout=120,
    )
    if out.returncode != 0:
        raise RuntimeError(f"gh api {path}: {out.stderr.strip()[:200]}")
    return out.stdout


def gh_json(path: str):
    out = subprocess.run(["gh", "api", path], check=False, capture_output=True, text=True, timeout=120)
    if out.returncode != 0:
        raise RuntimeError(f"gh api {path}: {out.stderr.strip()[:200]}")
    return json.loads(out.stdout)


def fetch() -> Sources:
    if FIXTURE:
        d = Path(FIXTURE)
        if (d / "offline").exists():  # tests: stand in for a dropped network
            raise RuntimeError("gh api repos/flop-labs/yellowpaper/commits/main: error connecting to api.github.com")
        return Sources(
            (d / "yellowpaper.md").read_text(),
            (d / "hosted.html").read_text(),
            (d / "params.yaml").read_text(),
            {p.name: p.read_text() for p in sorted((d / "decisions").glob("*.md"))},
            "fixture",
        )
    sha = gh_json(f"repos/{REPO}/commits/main")["sha"]
    names = [e["name"] for e in gh_json(f"repos/{REPO}/contents/decisions?ref={sha}") if e["name"].endswith(".md")]
    req = urllib.request.Request(HOSTED_URL, headers={"User-Agent": "Mozilla/5.0 (yp-conformance)"})
    with urllib.request.urlopen(req, timeout=60) as r:
        hosted = r.read().decode("utf-8")
    return Sources(
        gh_raw("yellowpaper.md", sha),
        hosted,
        gh_raw("params/flop-protocol-params.yaml", sha),
        {n: gh_raw(f"decisions/{n}", sha) for n in names},
        sha,
    )


# --- blocks -------------------------------------------------------------------------------


@dataclass
class Block:
    text: str  # normalized, comparable across editions
    where: str  # nearest heading, for the reader
    kind: str  # "p", "li", "tr", "h"
    line: int = 0  # mirror line number (0 for hosted)
    raw: str = ""  # mirror markdown, code spans intact (for the symbol check)


def norm(t: str) -> str:
    t = re.sub(r"<[^>]+>", " ", t)  # inline HTML in the markdown (anchors in generated tables)
    t = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", t)  # markdown links -> text
    t = html.unescape(t)
    t = re.sub(r"[`*\\]", "", t)  # underscores stay: they are identifiers here, never emphasis
    t = t.replace("“", '"').replace("”", '"').replace("‘", "'").replace("’", "'")
    t = re.sub(r"\s+", " ", t).strip()
    return t.strip("|").strip()


def markdown_blocks(md: str) -> list[Block]:
    blocks: list[Block] = []
    where, buf, kind, start, fence = "", [], "p", 0, False

    def flush():
        nonlocal buf
        text = norm(" ".join(buf))
        if text and not re.fullmatch(r"[-:| ]+", text):
            blocks.append(Block(text, where, kind, start, " ".join(buf)))
        buf = []

    mermaid = False
    for n, raw in enumerate(md.split("\n"), 1):
        line = raw.rstrip()
        if line.lstrip().startswith("```"):
            flush()
            if not fence:
                mermaid = "mermaid" in line
                kind, start = "p", n + 1
            fence = not fence
            continue
        if fence:  # a code block is one block; mermaid is skipped (hosted renders it as SVG)
            if not mermaid:
                buf.append(line)
            continue
        line = re.sub(r"^\s*>\s?", "", line)  # blockquote marker
        if not line.strip():
            flush()
            continue
        if re.match(r"^#{1,6} ", line):
            flush()
            where = norm(line.lstrip("#"))
            blocks.append(Block(where, where, "h", n))
            continue
        if line.lstrip().startswith("|"):
            flush()
            cells = [norm(c) for c in line.strip().strip("|").split("|")]
            text = " ".join(c for c in cells if c)
            if text and not re.fullmatch(r"[-: ]+", text):
                blocks.append(Block(text, where, "tr", n, line))
            continue
        if re.match(r"^\s*(?:[-*+]|\d+\.) ", line) and not line.startswith("    "):
            flush()
            kind, start = "li", n
            buf.append(re.sub(r"^\s*(?:[-*+]|\d+\.) ", "", line))
            continue
        if not buf:
            kind, start = "p", n
        buf.append(line)
    flush()
    return blocks


class _HTMLBlocks(HTMLParser):
    BLOCK = frozenset({"p", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "dt", "dd", "blockquote", "pre"})
    SKIP = frozenset({"script", "style", "svg", "nav", "head"})

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.blocks: list[Block] = []
        self.buf: list[str] = []
        self.stack: list[str] = []
        self.skip = 0
        self.where = ""
        self.cells: list[str] | None = None

    def _flush(self, tag: str | None):
        text = norm("".join(self.buf))
        self.buf = []
        if not text:
            return
        if tag and tag[0] == "h" and tag[1:].isdigit():
            self.where = text
            self.blocks.append(Block(text, text, "h"))
        else:
            self.blocks.append(Block(text, self.where, "li" if tag == "li" else "p"))

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self.skip += 1
            return
        if self.skip:
            return
        if tag == "tr":
            self._flush(self.stack[-1] if self.stack else None)
            self.cells = []
        elif tag in ("td", "th") and self.cells is not None:
            self.buf = []
        elif tag in self.BLOCK:
            self._flush(self.stack[-1] if self.stack else None)
            self.stack.append(tag)
        elif tag == "br":
            self.buf.append(" ")

    def handle_endtag(self, tag):
        if tag in self.SKIP:
            self.skip = max(0, self.skip - 1)
            return
        if self.skip:
            return
        if tag in ("td", "th") and self.cells is not None:
            self.cells.append(norm("".join(self.buf)))
            self.buf = []
        elif tag == "tr" and self.cells is not None:
            text = " ".join(c for c in self.cells if c)
            if text:
                self.blocks.append(Block(text, self.where, "tr", raw="| " + " | ".join(self.cells) + " |"))
            self.cells = None
        elif tag in self.BLOCK and self.stack and self.stack[-1] == tag:
            self._flush(tag)
            self.stack.pop()

    def handle_data(self, data):
        if not self.skip:
            self.buf.append(data)


def html_blocks(page: str) -> list[Block]:
    main = re.search(r"(?is)<main[^>]*>(.*)</main>", page)
    p = _HTMLBlocks()
    p.feed(main.group(1) if main else page)
    p._flush(None)
    return p.blocks


# --- checks -------------------------------------------------------------------------------


@dataclass
class Finding:
    kind: str
    where: str
    summary: str
    detail: str
    key: str = ""

    def __post_init__(self):
        if not self.key:
            basis = f"{self.kind}|{self.summary}|{self.detail}"
            self.key = hashlib.sha256(basis.encode()).hexdigest()[:16]


def word_diff(a: str, b: str) -> str:
    aw, bw = a.split(), b.split()
    parts = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, aw, bw, autojunk=False).get_opcodes():
        if op == "equal":
            continue
        old, new = " ".join(aw[i1:i2]), " ".join(bw[j1:j2])
        parts.append(f"[-{old}-]{{+{new}+}}" if old and new else (f"[-{old}-]" if old else f"{{+{new}+}}"))
    return " ".join(parts)


def _label(b: Block) -> str:
    rid = RULE_DEF_START.match(b.text) or RULE_DEF.search(b.text) or re.match(rf"({INVARIANT.pattern})", b.text)
    base = rid.group(1) if rid else (b.where[:60] or "(top)")
    return f"{base} (mirror L{b.line})" if b.line else base


# Blocks that differ between editions by construction, not by content. Each entry says why.
IGNORE = [
    re.compile(r"^Published mirror — "),  # the mirror's own generated-file banner
    re.compile(r"▾"),  # the site's navigation menu
    re.compile(r"^FLOP Network · (Yellow Paper|Project intro)"),  # site header and footer
    re.compile(r"^Contents$"),  # the site's table-of-contents label
]


# The mirror banner: "Appendix H's `Code path · tracker` column is removed" at publish time.
H_SECTION = re.compile(r"^(Appendix H\b|H\.\d)")


def ckey(text: str) -> str:
    """Comparison key: case, whitespace and punctuation are rendering, not content."""
    return re.sub(r"[\W_]+", "", text.lower())


def drift(mirror: list[Block], hosted: list[Block]) -> list[Finding]:
    keep = lambda b: b.kind != "h" and not any(p.search(b.text) for p in IGNORE)
    m_keys = {ckey(b.text) for b in mirror}
    h_keys = {ckey(b.text) for b in hosted}
    m_only = [b for b in mirror if ckey(b.text) not in h_keys and keep(b)]
    h_only = [b for b in hosted if ckey(b.text) not in m_keys and keep(b)]
    findings: list[Finding] = []
    extended: dict[str, list[str]] = {}  # section -> rows whose hosted text only appends
    used: set[int] = set()
    for m in m_only:
        mk = ckey(m.text)
        best, score = None, 0.0
        for i, h in enumerate(h_only):
            if i in used or h.kind != m.kind:
                continue
            if h.kind == "tr" and ckey(h.text).startswith(mk):  # same row plus extra columns
                best, score = i, 1.0
                break
            mr, hr = RULE_DEF_START.match(m.text), RULE_DEF_START.match(h.text)
            if mr and hr and mr.group(1) == hr.group(1):  # the same rule, however much it changed
                best, score = i, 1.0
                break
            sm = difflib.SequenceMatcher(None, m.text, h.text, autojunk=False)
            if sm.real_quick_ratio() < PAIR_MIN or sm.quick_ratio() < PAIR_MIN:
                continue
            r = sm.ratio()
            if r > score:
                best, score = i, r
        if best is None or score < PAIR_MIN:
            findings.append(Finding("drift-only", _label(m), f"{_label(m)}: in mirror only", m.text[:600]))
            continue
        used.add(best)
        h = h_only[best]
        if m.kind == "tr" and ckey(h.text).startswith(mk):
            if not H_SECTION.match(m.where):  # the mirror drops Appendix H's tracker column by design
                extended.setdefault(m.where, []).append(" ".join(m.text.split()[:6]))
            continue
        findings.append(
            Finding("drift", _label(m), f"{_label(m)}: hosted text differs from mirror", word_diff(m.text, h.text))
        )
    for i, h in enumerate(h_only):
        if i not in used:
            findings.append(Finding("drift-only", _label(h), f"{_label(h)}: in hosted only", h.text[:600]))
    for where, rows in extended.items():
        findings.append(
            Finding(
                "drift-columns",
                where,
                f"{where[:60]}: {len(rows)} table rows carry extra trailing text (columns) in hosted only",
                "; ".join(rows)[:600],
            )
        )
    return findings


def defined_decisions(decisions: dict[str, str]) -> set[str]:
    return {m.group(1) for t in decisions.values() for m in re.finditer(r"(?m)^#{2,4} (D-0\d{3})\b", t)}


def yaml_params(text: str) -> set[str]:
    return set(re.findall(r"(?m)^\s*-\s*(?:\{\s*)?name:\s*([a-z][a-z0-9_]*)", text))


def xref(edition: str, blocks: list[Block], decisions: set[str], params: set[str]) -> list[Finding]:
    out: list[Finding] = []
    text = "\n".join(b.text for b in blocks)
    for d in sorted(set(DECISION.findall(text)) - decisions):
        where = next(_label(b) for b in blocks if d in b.text)
        n = sum(b.text.count(d) for b in blocks)
        out.append(Finding("decision-undef", where, f"{edition}: {d} cited {n}x, no `## {d}` in decisions/", where))
    defined = set(RULE_DEF.findall(text)) | set(RULE_DEF_INLINE.findall(text))
    defined |= {m.group(1) for b in blocks if (m := RULE_DEF_START.match(b.text))}
    for r in sorted(set(RULE_REF.findall(text)) - defined):
        where = next(_label(b) for b in blocks if re.search(rf"\b{re.escape(r)}\b", b.text))
        out.append(Finding("rule-undef", where, f"{edition}: {r} referenced, never defined", where))
    flagged: set[str] = set()
    for b in blocks:  # Appendix A is the parameter reference; other tables are wire formats
        if b.kind != "tr" or not b.where.startswith("Appendix A"):
            continue
        cells = b.text.split(" ")
        first, value = cells[0], (cells[1] if len(cells) > 1 else "")
        # A parameter row's second cell is a value or an on-chain name, never a prose word
        # (summary tables in Appendix A start "`model_hash` measured …").
        if re.fullmatch(r"[a-z-]+|Value|/|\(.*", value):
            continue
        if IDENT.match(first) and first not in params and first not in flagged:
            flagged.add(first)
            out.append(
                Finding(
                    "param-undef",
                    _label(b),
                    f"{edition}: Appendix A row `{first}` is not a params YAML name",
                    b.text[:300],
                )
            )
    return out


SPAN = re.compile(r"`([^`]+)`")
FORMULA_OP = re.compile(r"[=<>≤≥+·×⌈⌊/∑≔−]")
SYMBOL = re.compile(r"(?<![\w.])([A-Za-zα-ωΑ-Ω](?:_[A-Za-z0-9]+)*)(?![\w(])")
SYMBOL_DEF = re.compile(r"^([A-Za-zα-ω](?:_[A-Za-z0-9]+)*)(?:\(([^)]*)\))?\s*[=≔]")
FUNCS = {"log", "min", "max", "floor", "ceil", "sum", "mod", "len", "u32", "u64", "u128"}
# A span that names rather than computes: a symbol, a ratio (`p/q`), or an interval (`[S_k, S_k + L_k)`).
NAMING = re.compile(r"^(?:[^\s=<>≤≥≔≠+·×/⌈⌊]+(?:/[^\s=<>≤≥≔≠+·×/⌈⌊]+)?|[\[(][^=<>≤≥≔≠]*[\])])$")
CENTRAL = ("1.1 ", "1.2 ")  # the glossary and the clocks table; 1.3 is acronyms, not symbols


def _symbols(span: str) -> set[str]:
    return {s for s in SYMBOL.findall(span) if s.lower() not in FUNCS and len(s) <= 12 and s[0] not in "Σ∑"}


def symbols(blocks: list[Block]) -> list[Finding]:
    """A symbol counts as glossed where a short non-relational code span names it ("rent rate `p/q`",
    "setup fee `F`"), or where the rule itself defines it (`B_sk = …`, `R_sk(τ) = …`)."""
    named: dict[str, set[int]] = {}
    for i, b in enumerate(blocks):
        for span in SPAN.findall(b.raw):
            names = _symbols(span)
            if m := SYMBOL_DEF.match(span.strip()):  # `B_sk = …` glosses B_sk for its whole section
                named.setdefault(m.group(1), set()).add(i)
            if len(names) <= 2 and NAMING.match(span.strip()):
                for s in names:
                    named.setdefault(s, set()).add(i)
    out: list[Finding] = []
    for i, b in enumerate(blocks):
        rule = RULE_DEF_START.match(b.text) or RULE_DEF.search(b.text)
        if not rule or not b.raw:
            continue
        used, local = set(), set()
        for span in SPAN.findall(b.raw):
            if m := SYMBOL_DEF.match(span.strip()):
                local |= {m.group(1)} | _symbols(m.group(2) or "")  # a definition binds its arguments
            if FORMULA_OP.search(span):
                used |= {s for s in _symbols(span) if not (len(s) == 1 and s.islower() and f"_{s}" in b.raw)}
        sec = lambda j: blocks[j].where
        bad = sorted(
            s
            for s in used - local
            if not any(j == i or sec(j) == b.where or sec(j).startswith(CENTRAL) for j in named.get(s, ()))
        )
        if bad:
            elsewhere = "; ".join(
                f"`{s}` glossed in: {', '.join(sorted({sec(j)[:50] for j in named[s]})[:3])}" for s in bad if s in named
            )
            syms = ", ".join(f"`{s}`" for s in bad)
            out.append(
                Finding(
                    "symbol-undef",
                    _label(b),
                    f"{_label(b)}: {syms} used in a formula with no gloss in the rule, its section, or §1.1/§1.2",
                    elsewhere or "glossed nowhere in the document",
                )
            )
    return out


def yaml_values(text: str) -> tuple[dict[str, tuple[str, str]], int]:
    """name -> (value, unit) from both YAML entry styles, plus meta.block_time_seconds."""
    vals: dict[str, tuple[str, str]] = {}
    for m in re.finditer(r"(?ms)^  - name: ([a-z0-9_]+)\n(.*?)(?=^  - |^[a-z])", text):
        v = re.search(r"(?m)^    value: *([^\n#]+)", m.group(2))
        u = re.search(r"(?m)^    unit: *([^\n#]+)", m.group(2))
        if v:
            vals[m.group(1)] = (v.group(1).strip(), u.group(1).strip() if u else "")
    for m in re.finditer(r"\{\s*name:\s*([a-z0-9_]+),\s*value:\s*([^,]+),\s*unit:\s*([^,}]+)", text):
        vals[m.group(1)] = (m.group(2).strip(), m.group(3).strip())
    bt = re.search(r"(?m)^\s*block_time_seconds:\s*([0-9]+)", text)
    return vals, int(bt.group(1)) if bt else 1


VALUE = re.compile(
    r"`?([a-z][a-z0-9_]+)`?\]?(?:\(#[^)]*\))?\s*(?:=|≔)\s*\*{0,2}~?"
    r"(-?[0-9][0-9,_]*(?:\.[0-9]+)?(?:/[0-9]+)?)\s*(%|×|(?:ppm|ppt|FLOP|blocks?|min|s|d|days|h)\b)?"
)
TIME_S = {"s": 1, "min": 60, "h": 3600, "d": 86400, "days": 86400}
SCALE = {"ppt": 1000, "parts-per-thousand": 1000, "ppm": 10**6, "perbill": 10**9, "percent": 100}


def _number(s: str) -> Fraction:
    s = s.replace(",", "").replace("_", "")
    if "/" in s:
        a, b = s.split("/")
        return Fraction(a) / Fraction(b)
    return Fraction(s)


def to_yaml_units(text_num: str, text_unit: str, yaml_unit: str, block_s: int) -> Fraction:
    """Convert a restated value into the YAML's unit: 75% -> 750 ppt, 2/3 -> perbill, 7 d -> blocks."""
    v, u, yu = _number(text_num), text_unit or "", yaml_unit.lower()
    for key, full in SCALE.items():
        if key in yu:
            if u == "%":
                return v * full / 100
            if u in ("", "×") and v <= 10 and full != 100:  # a ratio: 2/3, 1.1×
                return v * full
            return v
    if "block" in yu and u in TIME_S:
        return v * TIME_S[u] / block_s
    return v


def values(edition: str, blocks: list[Block], vals: dict[str, tuple[str, str]], block_s: int) -> list[Finding]:
    out: list[Finding] = []
    for b in blocks:
        for m in VALUE.finditer(b.raw or b.text):
            name, num, unit = m.group(1), m.group(2), m.group(3) or ""
            if name not in vals:
                continue
            yv, yu = vals[name]
            try:
                stated, canon = to_yaml_units(num, unit, yu, block_s), _number(yv.strip("\"'"))
            except (ValueError, ZeroDivisionError):
                continue  # a YAML value such as "RATIFY" has nothing to compare against
            if abs(stated - canon) > max(1, abs(canon) / 10**6):
                summary = f"{edition}: {_label(b)} states `{name}` = {num}{unit}; params YAML has {yv} {yu}"
                out.append(Finding("value-mismatch", _label(b), summary.rstrip(), b.text[:300]))
    return out


# --- money-rule impact --------------------------------------------------------------------

CORPUS_README = Path(os.environ.get("YPC_CORPUS", Path.home() / "flop-money-path-corpus" / "README.md"))
CACHE = Path(os.environ.get("YPC_CACHE", Path.home() / ".cache" / "yp-conformance"))
ID_START = re.compile(r"^(R\d+\.\d+[a-z]?|E\.\d+)(?: —|\.? )")


@dataclass
class Pack:
    corpus: str  # which corpus the vectors belong to
    rule: str  # one rule the vectors depend on
    vectors: list[str]
    baseline: str  # full mirror sha the vectors were written against


def rule_texts(blocks: list[Block]) -> dict[str, str]:
    """Rule or E-item id -> the text of the block that defines it (the first block starting with the id)."""
    out: dict[str, str] = {}
    for b in blocks:
        m = ID_START.match(b.text)
        if m and b.kind != "h" and m.group(1) not in out:
            out[m.group(1)] = b.text
    return out


def packs_live() -> list[Pack]:
    packs: list[Pack] = []
    # The official corpus: each vector lists its requirements. Its own `source` pin is an internal
    # flop-core commit, so the public baseline is the mirror commit that last published the file.
    base = gh_json(f"repos/{REPO}/commits?path=evidence/money-path-v1.json&per_page=1")[0]["sha"]
    ev = json.loads(gh_raw("evidence/money-path-v1.json", base))
    by_rule: dict[str, list[str]] = {}
    for v in ev["vectors"]:
        for r in v.get("decision", {}).get("requirements", []):
            by_rule.setdefault(r, []).append(f"{v['id']} ({v['status']})")
    packs += [Pack("official money-path-v1", r, vs, base) for r, vs in sorted(by_rule.items())]
    # The user's corpus: README pins one mirror commit and maps each pack to its rules.
    if CORPUS_README.exists():
        readme = CORPUS_README.read_text()
        pin = re.search(r"flop-labs/yellowpaper@([0-9a-f]{7,40})", readme)
        if pin:
            full = gh_json(f"repos/{REPO}/commits/{pin.group(1)}")["sha"]
            for pack, rules in re.findall(r"(?m)^\| (#\d+) \| ([^|]+) \|", readme):
                for r in sorted(set(RULE_REF.findall(rules))):
                    packs.append(Pack("flop-money-path-corpus", r, [pack], full))
    return packs


def baseline_md(sha: str) -> str:
    """The mirror's yellowpaper.md at a commit; commits never change, so it is cached on disk for good."""
    p = CACHE / f"{sha}.md"
    if not p.exists():
        CACHE.mkdir(parents=True, exist_ok=True)
        p.write_text(gh_raw("yellowpaper.md", sha))
    return p.read_text()


def money_impact(src: Sources, mb: list[Block], hb: list[Block]) -> list[Finding]:
    if FIXTURE:
        d = Path(FIXTURE) / "money"
        if not d.exists():
            return []
        packs = [Pack(**p) for p in json.loads((d / "packs.json").read_text())]
        load = lambda sha: (d / f"{sha}.md").read_text()
    else:
        packs, load = packs_live(), baseline_md
    now = {"main": rule_texts(mb), "hosted": rule_texts(hb)}
    bases: dict[str, dict[str, str]] = {}
    grouped: dict[tuple[str, str, str, str], list[str]] = {}
    for p in packs:
        if p.baseline not in bases:
            bases[p.baseline] = rule_texts(markdown_blocks(load(p.baseline)))
        grouped.setdefault((p.corpus, p.rule, p.baseline, ""), []).extend(p.vectors)
    out: list[Finding] = []
    for (corpus, rule, base, _), vectors in grouped.items():
        old = bases[base].get(rule)
        if old is None:
            continue  # the rule is not defined at the baseline either: nothing to compare
        for edition, texts in now.items():
            if edition == "main" and base == src.mirror_sha:
                continue
            new = texts.get(rule)
            who = f"{corpus} {', '.join(vectors)}"
            if new is None:
                out.append(
                    Finding("money-impact", rule, f"{rule} is gone from {edition}; {who} depend on it", old[:300])
                )
            elif ckey(new) != ckey(old):
                summary = f"{rule} differs in {edition} from {base[:7]}, which {who} were written against"
                out.append(Finding("money-impact", rule, summary, word_diff(old, new)[:600]))
    return out


# --- Appendix E vs Appendix H status ---------------------------------------------------------

E_ITEM = re.compile(r"^(E\.\d+) — (.*?)\s*\[(TBD|RATIFY|PARTIAL|PLANNED)\]")
H_STATUS = re.compile(r"^\**(LIVE|PARTIAL|PLANNED|GAP|REMOVED|DECIDED|PENDING|PROPOSED)\b")
# How much is built. E's TBD/RATIFY tags are about the spec, not the code, so they are not compared:
# "mechanics LIVE, spec TBD" is consistent.
BUILT = {"PLANNED": 0, "GAP": 0, "PARTIAL": 1, "LIVE": 2}
STOP = {"the", "and", "for", "with", "not", "yet", "per", "its"}


def _words(s: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]+", s.lower()) if len(w) > 2 and w not in STOP}


def statuses(edition: str, blocks: list[Block]) -> list[Finding]:
    items = {}
    for b in blocks:
        if m := E_ITEM.match(b.text):
            items[m.group(1)] = (m.group(2).rstrip(" .`"), m.group(3))
    rows = []
    for b in blocks:
        if b.kind != "tr" or not H_SECTION.match(b.where) or not b.raw:
            continue
        cells = [c.strip() for c in b.raw.strip().strip("|").split("|")]
        status = next((c for c in cells[1:] if H_STATUS.match(c)), "")
        if status:
            rows.append((cells[0], status, b))
    out: list[Finding] = []
    for eid, (title, tag) in items.items():
        if tag not in BUILT:
            continue
        for req, status, b in rows:
            cites = re.search(rf"(?<![\w.]){re.escape(eid)}(?![\d])", b.raw) is not None
            tw, rw = _words(title), _words(req)
            if not cites and len(tw & rw) / max(1, len(tw | rw)) < 0.4:
                continue  # neither cites the item nor shares most of its title
            word = H_STATUS.match(status).group(1)  # the row's headline status
            if cites:  # a row covering several parts states the cited part's own status in its clause
                for clause in re.split(r";", " ".join(c for c in b.raw.strip().strip("|").split("|")[1:])):
                    if re.search(rf"(?<![\w.]){re.escape(eid)}(?![\d])", clause):
                        own = re.findall(r"\b(LIVE|PARTIAL|PLANNED|GAP)\b", clause)
                        word = own[0] if own else word
                        break
            if word in BUILT and BUILT[word] != BUILT[tag]:
                out.append(
                    Finding(
                        "status-mismatch",
                        _label(b),
                        f"{edition}: {eid} '{title[:60]}' is [{tag}] but Appendix H '{req[:60]}' says {word}",
                        status[:300],
                    )
                )
    return out


def run_checks(src: Sources) -> list[Finding]:
    mb, hb = markdown_blocks(src.mirror_md), html_blocks(src.hosted_html)
    decisions, params = defined_decisions(src.decisions), yaml_params(src.params_yaml)
    vals, block_s = yaml_values(src.params_yaml)
    return (
        drift(mb, hb)
        + xref("mirror", mb, decisions, params)
        + xref("hosted", hb, decisions, params)
        + symbols(mb)
        + values("mirror", mb, vals, block_s)
        + values("hosted", hb, vals, block_s)
        + money_impact(src, mb, hb)
        + statuses("mirror", mb)
        + statuses("hosted", hb)
    )


# --- state, report, alert -----------------------------------------------------------------


def now() -> str:
    return os.environ.get("YPC_NOW") or dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


NETWORK = re.compile(
    r"error connecting|could not resolve|name resolution|network is unreachable|timed? ?out|connection (refused|reset)"
    r"|no route to host|urlopen error",
    re.IGNORECASE,
)


def is_offline(e: Exception) -> bool:
    if isinstance(e, (urllib.error.URLError, socket.timeout, ConnectionError, subprocess.TimeoutExpired)):
        return True
    return NETWORK.search(str(e)) is not None


def _hours(a: str, b: str) -> float:
    fmt = "%Y-%m-%dT%H:%M:%SZ"
    return (dt.datetime.strptime(b, fmt) - dt.datetime.strptime(a, fmt)).total_seconds() / 3600


def offline(stamp: str, e: Exception) -> int:
    """Log every offline run; alert once, and only when the outage has lasted OFFLINE_ALERT_HOURS."""
    st = json.loads(OFFLINE.read_text()) if OFFLINE.exists() else {"since": stamp, "alerted": False}
    gone = _hours(st["since"], stamp)
    if not st["alerted"] and gone >= OFFLINE_ALERT_HOURS:
        with ALERT.open("a") as fh:
            fh.write(
                f"\n== {stamp} yp-conformance\nOFFLINE for {gone:.0f} h (since {st['since']}): no checks have run. "
                f"Last error: {str(e)[:160]}\n"
            )
        st["alerted"] = True
    OFFLINE.write_text(json.dumps(st) + "\n")
    print(f"{stamp} offline ({gone:.1f} h): {str(e)[:120]}", file=sys.stderr)
    return 3


def back_online(stamp: str) -> None:
    if not OFFLINE.exists():
        return
    st = json.loads(OFFLINE.read_text())
    if st.get("alerted"):
        with ALERT.open("a") as fh:
            fh.write(
                f"\n== {stamp} yp-conformance\nBack online after {_hours(st['since'], stamp):.0f} h; checks resumed.\n"
            )
    OFFLINE.unlink()


def report(findings: list[Finding], new: set[str], src: Sources, stamp: str, dup: dict[str, str] | None = None) -> None:
    dup = dup or {}
    REPORTS.mkdir(parents=True, exist_ok=True)
    data = {
        "at": stamp,
        "mirror": src.mirror_sha,
        "hosted": HOSTED_URL,
        "findings": [asdict(f) | {"new": f.key in new, "seen_in": dup.get(f.key, "")} for f in findings],
    }
    (REPORTS / "latest.json").write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n")
    lines = [f"# Yellow Paper conformance — {stamp}", "", f"mirror `{src.mirror_sha[:12]}` vs hosted {HOSTED_URL}", ""]
    by: dict[str, list[Finding]] = {}
    for f in findings:
        by.setdefault(f.kind, []).append(f)
    for kind, fs in by.items():
        lines += [f"## {kind} ({len(fs)})", ""]
        for f in fs:
            lines.append(f"- {'**NEW** ' if f.key in new else ''}{f.summary}  `{f.key}`")
            if f.detail and f.detail != f.where:
                lines.append(f"  - {f.detail[:700]}")
            if dup.get(f.key):
                lines.append(f"  - duplicate check: {dup[f.key]}")
        lines.append("")
    lines.append("Leads only: verify each against both editions before citing it anywhere.")
    (REPORTS / "latest.md").write_text("\n".join(lines) + "\n")


# --- duplicate check ----------------------------------------------------------------------


@dataclass
class Issue:
    number: int
    title: str
    state: str
    author: str
    text: str  # title + body + every comment
    parts: list[tuple[str, str]] | None = None  # (who wrote it, text): the body, then each comment

    def by(self, term: str) -> list[str]:
        """Who wrote a mention of term, in thread order, so credit goes to the right person."""
        who = [a for a, t in (self.parts or [(self.author, self.text)]) if _mentions(t, term)]
        return list(dict.fromkeys(who))


def fetch_issues() -> list[Issue]:
    """Every issue (no PRs) with all comments folded in: one index, matched locally."""
    if FIXTURE:
        p = Path(FIXTURE) / "issues.json"
        return [Issue(**i) for i in json.loads(p.read_text())] if p.exists() else []

    def lines(path: str, jq: str) -> list[dict]:
        out = subprocess.run(
            ["gh", "api", path, "--paginate", "--jq", jq], check=False, capture_output=True, text=True, timeout=180
        )
        if out.returncode != 0:
            raise RuntimeError(f"gh api {path}: {out.stderr.strip()[:200]}")
        return [json.loads(x) for x in out.stdout.splitlines() if x.strip()]

    issues = lines(
        f"repos/{REPO}/issues?state=all&per_page=100",
        '.[]|select(.pull_request==null)|{n:.number,t:.title,b:(.body//""),s:.state,u:.user.login}',
    )
    comments = lines(
        f"repos/{REPO}/issues/comments?per_page=100",
        '.[]|{n:(.issue_url|split("/")|last|tonumber),b:(.body//""),u:.user.login}',
    )
    extra: dict[int, list[tuple[str, str]]] = {}
    for c in comments:
        extra.setdefault(c["n"], []).append((c["u"], c["b"]))
    out = []
    for i in issues:
        parts = [(i["u"], i["t"] + "\n" + i["b"]), *extra.get(i["n"], [])]
        out.append(Issue(i["n"], i["t"], i["s"], i["u"], "\n".join(t for _, t in parts), parts))
    return out


CHANGED = re.compile(r"\{\+(.*?)\+\}|\[-(.*?)-\]")


def search_terms(f: Finding) -> tuple[set[str], set[str]]:
    """(specific, context). A specific term (symbol, D-id, parameter) decides a match; a rule id only ranks it,
    because R12.1a-style ids appear in dozens of unrelated issues."""
    text = f.summary
    if f.kind == "drift":  # only the changed words of a drift say what is new
        text += " " + " ".join(a or b for a, b in CHANGED.findall(f.detail))
    elif f.kind == "drift-only":
        text += " " + f.detail
    specific = set(DECISION.findall(text)) | set(INVARIANT.findall(text)) | set(re.findall(r"\bE\.\d+\b", f.summary))
    if f.kind == "money-impact":  # the vector ids are what a thread about these vectors would name
        specific |= set(re.findall(r"([a-z0-9]+(?:-[a-z0-9]+)+) \((?:landed|pending)\)", f.summary))
    for span in SPAN.findall(f.summary):
        specific |= {t for t in re.findall(r"[A-Za-z][A-Za-z0-9_]*", span) if "_" in t or len(t) >= 4}
    if f.kind.startswith("drift"):
        specific |= set(re.findall(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b", text))
    return specific, set(RULE_REF.findall(f.summary))


def _mentions(text: str, term: str) -> bool:
    return re.search(rf"(?<![\w.]){re.escape(term)}(?![\w])", text) is not None


def seen_in(f: Finding, issues: list[Issue], limit: int = 4) -> str:
    specific, context = search_terms(f)
    if not specific and not context:
        return "no searchable term (check by hand)"
    scored = []
    for i in issues:
        hit_s = sorted(t for t in specific if _mentions(i.text, t))
        hit_c = sorted(t for t in context if _mentions(i.text, t))
        if hit_s or (not specific and hit_c):
            scored.append((len(hit_s), len(hit_c), i, hit_s + hit_c))
    if not scored:
        terms = ", ".join(sorted(specific or context))
        ctx = sum(1 for i in issues if any(_mentions(i.text, t) for t in context))
        return f"no issue mentions {terms}" + (f" ({ctx} mention {', '.join(sorted(context))})" if ctx else "")
    scored.sort(key=lambda s: (-s[0], -s[1], -s[2].number))

    def credit(i: Issue, hits: list[str]) -> str:
        return ", ".join(f"{t} by {'/'.join('@' + a for a in i.by(t)[:2])}" for t in hits)

    shown = [f"#{i.number} ({i.state}; {credit(i, hits)})" for _, _, i, hits in scored[:limit]]
    more = f" +{len(scored) - limit} more" if len(scored) > limit else ""
    lead = "mentioned in " if specific else "rule id only (no specific term to search), in "
    return lead + "; ".join(shown) + more


def main() -> int:
    stamp = now()
    try:
        src = fetch()
        findings = run_checks(src)
    except Exception as e:  # noqa: BLE001 -- a broken check must be loud, not silent
        if is_offline(e):  # no network is not a broken check: stay quiet unless it lasts
            return offline(stamp, e)
        with ALERT.open("a") as fh:
            fh.write(f"\n== {stamp} yp-conformance\nCHECK BROKE: {type(e).__name__}: {e}\n")
        print(f"{stamp} broke: {e}", file=sys.stderr)
        return 2
    back_online(stamp)
    first_run = not STATE.exists()
    seen = set(json.loads(STATE.read_text())["seen"]) if not first_run else set()
    new = {f.key for f in findings} - seen
    dup: dict[str, str] = {}
    if new and not first_run:  # the index costs ~7 s and ~10 API calls, so only when there is news
        try:
            issues = fetch_issues()
            dup = {f.key: seen_in(f, issues) for f in findings if f.key in new}
        except Exception as e:  # noqa: BLE001 -- a failed lookup must not suppress the alert itself
            dup = {k: f"duplicate check failed: {type(e).__name__}: {e}"[:200] for k in new}
    report(findings, new, src, stamp, dup)
    STATE.write_text(json.dumps({"seen": sorted(seen | new), "at": stamp, "mirror": src.mirror_sha}) + "\n")
    print(f"{stamp} mirror={src.mirror_sha[:7]} findings={len(findings)} new={len(new)} first_run={first_run}")
    if not new:
        return 0
    with ALERT.open("a") as fh:
        if first_run:
            fh.write(
                f"\n== {stamp} yp-conformance baseline\n{len(findings)} findings recorded as the baseline; "
                f"see {REPORTS / 'latest.md'}. Only NEW findings alert from here on.\n"
            )
        else:
            fh.write(f"\n== {stamp} yp-conformance (mirror {src.mirror_sha[:7]})\n")
            for f in findings:
                if f.key in new:
                    fh.write(f"NEW {f.kind}: {f.summary}\n")
                    if dup.get(f.key):
                        fh.write(f"    {dup[f.key]}\n")
            fh.write(f"  report: {REPORTS / 'latest.md'}\n")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
