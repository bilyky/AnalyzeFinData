"""Earnings press-release labels: the value objects and the pure rules (R&D #98 Part B). No I/O.

Moved as-is from ``aether/earnings_8k.py`` (#329): the exhibit choice, the text cleanup, the answer
parser, the queue (``due``) and its progress counters. The use case (``earnings_app.LabelReleases``)
does the fetching, asking and writing through the ports.

Labels are written before any outcome is looked at, and the study never re-labels: a prompt change
is a new PROMPT_VERSION, recorded on every row. The prompt carries only the press-release text,
not the ticker or the filing date, so the model can't answer from memory of the outcome.
"""
from __future__ import annotations

import datetime
import html as _html
import json
import re
from dataclasses import asdict, dataclass, fields

PROMPT_VERSION = "v1"
TEXT_CHARS = 6000
MIN_TEXT_CHARS = 200                         # less than this is not a press release
RECENT_DAYS = 10
BACKFILL_FROM = "2021-01-01"
MAX_TRIES = 3
MAX_TRANSIENT = 10                           # transient failures before a report is left out
DEFAULT_MAX = 50
COUNTED = {"fetch_failed", "unparsed"}       # failures that use up a try (a block, outage or 5xx/timeout doesn't)
FINAL = {"ok", "no_exhibit"}
STOPPING = {"sec_blocked", "ai_skipped"}     # nothing learned about the report: write nothing, end the run
RESULTS = {"beat", "miss", "inline", "unclear"}
GUIDANCE = {"raised", "lowered", "maintained", "none", "unclear"}

# How a SEC request ended, as the FilingSource port reports it.
FETCH_OK, FETCH_MISSING, FETCH_TRANSIENT, FETCH_BLOCKED = "ok", "missing", "transient", "blocked"

SYSTEM = (
    "You read a company's quarterly earnings press release and label it. Answer with one JSON object and nothing "
    'else: {"results": "beat"|"miss"|"inline"|"unclear", "guidance": "raised"|"lowered"|"maintained"|"none"|'
    '"unclear", "tone": -2|-1|0|1|2}. results: whether reported results beat, missed or met expectations or the '
    "company's prior outlook, as stated or clearly implied in the text; \"unclear\" if the text doesn't say. guidance: "
    "how the company changed its forward outlook versus its previous one; \"none\" if it gives no outlook. tone: the "
    "overall tone of management's statements, -2 very negative to +2 very positive. Use only the text provided."
)

_EX99 = re.compile(r"ex[-_]?99", re.I)
_HINT = re.compile(r"press|release|earn|result", re.I)


@dataclass(frozen=True)
class EarningsEvent:
    """One earnings report (an SEC 8-K item 2.02 filing) of one symbol."""
    sym: str
    cik: int
    accession: str
    filed: str
    first_session: str | None = None
    primary_doc: str | None = None

    @classmethod
    def from_history(cls, sym: str, cik: int, ev: dict) -> "EarningsEvent":
        return cls(sym, cik, ev.get("accession"), ev.get("filed"), ev.get("first_session"), ev.get("primary_doc"))


@dataclass(frozen=True)
class ReleaseLabel:
    """The three labels of one press release."""
    results: str
    guidance: str
    tone: int


@dataclass(frozen=True)
class FetchResult:
    """What a SEC request returned and how it ended (FETCH_*). ``data`` is None unless status is FETCH_OK."""
    data: object
    status: str


@dataclass(frozen=True)
class LabelAnswer:
    """The labeller's answer: the model's text, or None with the skip reason."""
    text: str | None
    provider: str | None = None
    model: str | None = None
    skipped: str | None = None


@dataclass(frozen=True)
class LabelRecord:
    """One row of the labels file. The row shape is the one #329 wrote: the base keys always, the
    rest only when set."""
    sym: str | None = None
    cik: int | None = None
    accession: str | None = None
    filed: str | None = None
    first_session: str | None = None
    prompt_version: str | None = None
    labeled_at: str | None = None
    doc: str | None = None
    pick_rank: int | None = None
    chars: int | None = None
    provider: str | None = None
    model: str | None = None
    results: str | None = None
    guidance: str | None = None
    tone: int | None = None
    status: str | None = None
    detail: str | None = None

    _BASE = ("sym", "cik", "accession", "filed", "first_session", "prompt_version", "labeled_at")

    @classmethod
    def start(cls, event: EarningsEvent, labeled_at: str) -> "LabelRecord":
        return cls(sym=event.sym, cik=event.cik, accession=event.accession, filed=event.filed,
                   first_session=event.first_session, prompt_version=PROMPT_VERSION, labeled_at=labeled_at)

    @classmethod
    def from_dict(cls, d: dict) -> "LabelRecord":
        names = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in (d or {}).items() if k in names})

    def to_dict(self) -> dict:
        return {k: v for k, v in asdict(self).items() if k in self._BASE or v is not None}


def pick_exhibit(items: list, primary: str | None) -> str | None:
    """The press-release document among a filing's files (EDGAR index.json 'item' list), or None."""
    picked = pick_exhibit_ranked(items, primary)
    return picked[0] if picked else None


def pick_exhibit_ranked(items: list, primary: str | None) -> tuple | None:
    """(name, rank): rank 2 = an exhibit-99 name, 1 = a press/release/earnings name, 0 = the largest other document."""
    cands = []
    for it in items or []:
        name = it.get("name") or ""
        low = name.lower()
        if not low.endswith((".htm", ".html", ".txt")) or name == primary or "-index" in low:
            continue
        if re.fullmatch(r"\d{10}-\d{2}-\d{6}\.txt", name):       # the whole submission as one file
            continue
        try:
            size = int(it.get("size") or 0)
        except (TypeError, ValueError):
            size = 0
        rank = 2 if _EX99.search(name) else 1 if _HINT.search(name) else 0
        cands.append((rank, size, name))
    if not cands:
        return None
    rank, size, name = max(cands)
    return (name, rank) if rank > 0 or size > 0 else None


def html_to_text(raw: str) -> str:
    t = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", raw or "")
    t = re.sub(r"(?i)<br\s*/?>|</(p|div|tr|li|h[1-6])>", "\n", t)
    t = _html.unescape(re.sub(r"<[^>]+>", " ", t))
    t = re.sub(r"[ \t\xa0]+", " ", t)
    return "\n".join(x.strip() for x in t.splitlines() if x.strip())


def parse_label(text: str | None) -> ReleaseLabel | None:
    """The three labels from a model answer, or None when it isn't one valid JSON object."""
    if not text:
        return None
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return None
    try:
        d = json.loads(m.group(0))
    except ValueError:
        return None
    results, guidance, tone = str(d.get("results", "")).lower(), str(d.get("guidance", "")).lower(), d.get("tone")
    try:
        tone = int(tone)
    except (TypeError, ValueError):
        return None
    if results not in RESULTS or guidance not in GUIDANCE or not -2 <= tone <= 2:
        return None
    return ReleaseLabel(results, guidance, tone)


def failure_status(fetch_status: str) -> str:
    """The row status for a document SEC didn't return: a block or a temporary failure is not the document's fault."""
    if fetch_status == FETCH_BLOCKED:
        return "sec_blocked"
    return "fetch_failed" if fetch_status == FETCH_MISSING else "fetch_transient"


def progress(records) -> tuple[set, dict]:
    """(accessions that are done, {accession: failed tries}) for the current PROMPT_VERSION."""
    done, tries = set(), {}
    for r in records:
        if r.prompt_version != PROMPT_VERSION:
            continue
        if r.status in FINAL:
            done.add(r.accession)
        elif r.status in COUNTED:
            tries[r.accession] = tries.get(r.accession, 0) + 1
    return done, tries


def transient_tries(records) -> dict:
    """{accession: fetch_transient rows} for the current PROMPT_VERSION."""
    out = {}
    for r in records:
        if r.prompt_version == PROMPT_VERSION and r.status == "fetch_transient":
            out[r.accession] = out.get(r.accession, 0) + 1
    return out


def due(history: dict, records, today: str) -> list:
    """EarningsEvents to label this run, in order: recent reports newest first, then the backfill oldest first.
    Within each group, reports with transient failures come after the rest; MAX_TRANSIENT of them leaves one out."""
    done, tries = progress(records)
    transient = transient_tries(records)
    recent_from = (datetime.date.fromisoformat(today) - datetime.timedelta(days=RECENT_DAYS)).isoformat()
    recent, backfill = [], []
    for sym, v in (history.get("symbols") or {}).items():
        for ev in v.get("events", []):
            acc = ev.get("accession")
            if not acc or acc in done or tries.get(acc, 0) >= MAX_TRIES or transient.get(acc, 0) >= MAX_TRANSIENT:
                continue
            row = EarningsEvent.from_history(sym, v["cik"], ev)
            if row.filed >= recent_from:
                recent.append(row)
            elif row.filed >= BACKFILL_FROM:
                backfill.append(row)
    recent.sort(key=lambda r: r.filed, reverse=True)
    backfill.sort(key=lambda r: (r.filed, r.sym))
    recent.sort(key=lambda r: transient.get(r.accession, 0) > 0)          # stable: order kept within each part
    backfill.sort(key=lambda r: transient.get(r.accession, 0) > 0)
    return recent + backfill


def exit_code(summary: dict) -> int:
    """1 when the run stopped (SEC block, AI outage) without labelling anything, so the task audit sees it."""
    return 1 if summary.get("stopped") and not summary.get("by_status", {}).get("ok") else 0
