"""setup_notes.py -- what the people (and assistants) of a setup learned about it.

Why this exists (Lukas, 2026-12-08): a student who comes to measure on a setup
gives the work to an AI assistant, and that assistant should start from what
the lab already knows -- the working limits, how long a point takes, the
settings that are standard and why, the traps -- instead of finding them again
the hard way. `describe` already says what each knob IS (unit, live limits,
help). These notes hold what no module can know: the practical side of the
whole setup.

Where: a plain folder `setup_notes/` in the scan server's data folder, on the
setup's own PC. The scan server serves it (verbs get_setup_notes /
add_setup_note), so an assistant pointed at a setup's scan server reads THAT
setup's notes, from whichever PC it runs on. Markdown, so a person reads and
curates the files in any text editor.

    setup_notes/
      SETUP.md                the card: what the setup is, its rules. Written by a PERSON
      limits.md  times.md  settings.md  caveats.md  routines.md     (TOPICS)
      measurements/<type>.md  one playbook per kind of measurement

The rules that keep it trustworthy:

* **Over the wire it is APPEND ONLY.** add() adds a numbered entry at the end
  of a topic file and never changes or removes one; a correction is a new
  entry that says "supersedes #N". Curating (merging, deleting, rewriting) is a
  person's job, in the files themselves.
* **Every entry is stamped** by this file, not by the writer: date, author
  ("assistant" or "person") and basis ("observed" in data, or "stated" by a
  person), plus the evidence the writer names. No PC or user names (shared
  lab files).
* **An entry cannot pretend to be another one.** A line of its text that starts
  with "#" is escaped, so a text cannot open a fake entry with a fake stamp.
* **SETUP.md is never written over the wire.** It is the person's card.
* Sizes are capped: an entry, a title, a topic file (past the cap a topic is
  refused until a person curates it).

Stdlib only, no Qt: the scan server imports it.
"""

from __future__ import annotations

import re
import threading
import time
from pathlib import Path

#: the folder, inside the scan server's data folder
FOLDER = "setup_notes"
#: the card a person writes; read over the wire, never written
CARD = "SETUP.md"
#: what each topic file holds (shown to the assistant, and as the file's header)
TOPICS = {
    "limits": "Practical working limits of the setup and why (what describe's hard "
              "limits do not say: where an instrument misbehaves, what a sample takes).",
    "times": "How long things take: time per point by measurement type and setting, "
             "settle times, cool-down / warm-up, how long a typical scan runs.",
    "settings": "The standard instrument settings used on this setup and why "
                "(time constants, ranges, harmonics, gains...).",
    "caveats": "Traps, each as: symptom -> how to check -> what to do.",
    "routines": "What every scan on this setup must contain (dark records, safe "
                "end states, settings a definition must set) and why.",
}
#: a playbook topic: "measurements/<type>", type = lower-case letters, digits, _ -
PLAYBOOK_RE = re.compile(r"^measurements/([a-z0-9][a-z0-9_-]{0,39})$")
PLAYBOOK_TEXT = ("A playbook for one kind of measurement: purpose, a template "
                 "definition, time per point, checks after the run, analysis.")

AUTHORS = ("assistant", "person")
BASES = ("observed", "stated")
MAX_TITLE = 120
MAX_TEXT = 4000
MAX_EVIDENCE = 300
#: a topic file larger than this takes no more entries (a person curates it)
MAX_FILE = 200_000
#: what one read returns at most (an assistant reads it all)
MAX_READ = 50_000

#: an entry's heading: "### 12. title"
ENTRY_RE = re.compile(r"^### (\d+)\. (.*)$", re.M)

# one lock for every writer in this process: the number of a new entry is
# read from the file, so two adds at once must not both take "13"
_LOCK = threading.Lock()


class NotesError(ValueError):
    """A request the notes cannot take; the message says why."""


def folder(data_dir) -> Path:
    return Path(data_dir) / FOLDER


def topic_path(base: Path, topic: str) -> Path:
    """The file of a topic, by NAME only: no path from the request is ever
    used, so nothing outside the folder can be named."""
    t = str(topic or "").strip()
    if t in ("SETUP", CARD):
        return base / CARD
    if t in TOPICS:
        return base / f"{t}.md"
    m = PLAYBOOK_RE.match(t)
    if m:
        return base / "measurements" / f"{m.group(1)}.md"
    raise NotesError(f"no topic {topic!r}: one of SETUP, {', '.join(TOPICS)}, "
                     f"or measurements/<type> (lower-case letters, digits, _ -)")


def _topic_of(base: Path, p: Path) -> str:
    rel = p.relative_to(base).as_posix()
    return rel[:-3] if rel.endswith(".md") else rel


def _stamp_time(path: Path) -> str:
    try:
        return time.strftime("%Y-%m-%d %H:%M", time.localtime(path.stat().st_mtime))
    except OSError:
        return ""


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def index(data_dir) -> dict:
    """The card in full, and per topic the TITLES of its entries -- enough to
    decide which topic to read (read() gives a topic's text)."""
    base = folder(data_dir)
    card_path = base / CARD
    card = _read_text(card_path)
    cut = len(card) > MAX_READ
    topics = []
    files = [base / f"{t}.md" for t in TOPICS]
    pb = base / "measurements"
    if pb.is_dir():
        files += sorted(p for p in pb.glob("*.md") if PLAYBOOK_RE.match(_topic_of(base, p)))
    latest = _stamp_time(card_path) if card else ""
    for p in files:
        name = _topic_of(base, p)
        about = TOPICS.get(name, PLAYBOOK_TEXT)
        if not p.is_file():
            topics.append({"topic": name, "about": about, "entries": []})
            continue
        text = _read_text(p)
        upd = _stamp_time(p)
        latest = max(latest, upd)
        topics.append({"topic": name, "about": about, "updated": upd,
                       "entries": [f"#{n}. {t.strip()}" for n, t in ENTRY_RE.findall(text)],
                       "bytes": len(text.encode("utf-8"))})
    return {"folder": str(base), "exists": base.is_dir(),
            "card": card[:MAX_READ] + ("\n... (cut)" if cut else ""),
            "card_updated": _stamp_time(card_path) if card else "",
            "updated": latest, "topics": topics}


def read(data_dir, topic: str) -> dict:
    """One topic's whole text (or the card's)."""
    base = folder(data_dir)
    p = topic_path(base, topic)
    if not p.is_file():
        return {"topic": _topic_of(base, p), "text": "", "updated": "",
                "note": "nothing written on this topic yet"}
    text = _read_text(p)
    out = {"topic": _topic_of(base, p), "text": text[:MAX_READ], "updated": _stamp_time(p)}
    if len(text) > MAX_READ:
        out["note"] = f"cut at {MAX_READ} characters: a person should curate this file"
    return out


def _line(s, most: int, what: str) -> str:
    s = " ".join(str(s or "").split())          # one line, no control characters
    if len(s) > most:
        raise NotesError(f"{what} is {len(s)} characters; at most {most}")
    return s


def _body(text) -> str:
    """The entry text: printable, and no line that starts a heading -- an entry
    must not be able to open a fake entry (with a fake stamp) of its own."""
    t = str(text or "").replace("\r\n", "\n").replace("\r", "\n")
    t = "".join(ch for ch in t if ch == "\n" or ch == "\t" or ord(ch) >= 32)
    t = t.strip()
    if not t:
        raise NotesError("the note has no text")
    if len(t) > MAX_TEXT:
        raise NotesError(f"the note is {len(t)} characters; at most {MAX_TEXT} "
                         f"(split it, or put the detail in a measurement playbook)")
    return "\n".join(("\\" + ln) if ln.lstrip().startswith("#") else ln
                     for ln in t.split("\n"))


def add(data_dir, topic: str, title: str, text: str, *, author: str = "person",
        basis: str = "stated", evidence: str = "", supersedes=None,
        now: float | None = None) -> dict:
    """Append one numbered, stamped entry to a topic file. Returns
    {topic, number, entry}. Never writes the card, never changes an entry."""
    base = folder(data_dir)
    p = topic_path(base, topic)
    if p.name == CARD and p.parent == base:
        raise NotesError(f"{CARD} is written by a person, in the file itself; "
                         f"add the fact to one of the topics instead")
    if author not in AUTHORS:
        raise NotesError(f"author must be one of {AUTHORS}")
    if basis not in BASES:
        raise NotesError(f"basis must be one of {BASES} (observed in data, or stated "
                         f"by a person)")
    title = _line(title, MAX_TITLE, "the title")
    if not title:
        raise NotesError("the note needs a title (one line: the fact itself)")
    evidence = _line(evidence, MAX_EVIDENCE, "the evidence")
    body = _body(text)
    sup = None
    if supersedes not in (None, ""):
        try:
            sup = int(supersedes)
        except (TypeError, ValueError):
            raise NotesError("supersedes must be an entry number") from None
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(now if now is not None
                                                          else time.time()))
    name = _topic_of(base, p)
    with _LOCK:
        old = _read_text(p) if p.is_file() else ""
        if len(old.encode("utf-8")) > MAX_FILE:
            raise NotesError(f"{name} is full ({MAX_FILE // 1000} kB): a person should "
                             f"curate {p} before more is added")
        numbers = [int(n) for n, _ in ENTRY_RE.findall(old)]
        n = max(numbers, default=0) + 1
        if sup is not None and sup not in numbers:
            raise NotesError(f"{name} has no entry #{sup} to supersede")
        stamp = f"{when} · {author} ({basis})"
        if sup is not None:
            stamp += f" · supersedes #{sup}"
        if evidence:
            stamp += f" · evidence: {evidence}"
        entry = f"### {n}. {title}\n*{stamp}*\n\n{body}\n"
        p.parent.mkdir(parents=True, exist_ok=True)
        if not old:
            header = TOPICS.get(name, PLAYBOOK_TEXT)
            old = (f"# {name}\n\n{header}\n\nEntries are added at the end and never "
                   f"changed by a program; a person curates this file.\n")
        new = old.rstrip("\n") + "\n\n" + entry
        tmp = p.with_name(p.name + ".tmp")
        tmp.write_text(new, encoding="utf-8")
        tmp.replace(p)                         # all or nothing: never half an entry
    return {"topic": name, "number": n, "entry": entry}


__all__ = ["AUTHORS", "BASES", "CARD", "FOLDER", "MAX_FILE", "MAX_TEXT", "NotesError",
           "PLAYBOOK_RE", "TOPICS", "add", "folder", "index", "read", "topic_path"]
