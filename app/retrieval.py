"""Tiny BM25-ish retriever over the SOP corpus. No heavy dependencies on purpose -
setup speed matters more than sophistication at this scale."""
import math
import re
from pathlib import Path
from typing import List, Optional, Tuple

SOP_DIR = Path(__file__).parent / "data" / "sops"
STOP = set("the a an and or of to for is are on in it if you your we our with that this be as at by not no".split())

_docs: List[dict] = []


def _tok(text: str) -> List[str]:
    return [w for w in re.findall(r"[a-z0-9_]+", text.lower()) if w not in STOP and len(w) > 2]


def load():
    _docs.clear()
    for p in sorted(SOP_DIR.glob("*.md")):
        add_doc(p.stem, p.read_text(encoding="utf-8"))


def add_doc(name: str, text: str):
    """Also used by the SOP flywheel when an escalation writes a new runbook."""
    _docs[:] = [d for d in _docs if d["name"] != name]
    toks = _tok(text)
    tf = {}
    for t in toks:
        tf[t] = tf.get(t, 0) + 1
    title = text.strip().splitlines()[0].lstrip("# ").strip() if text.strip() else name
    cat = ""
    m = re.search(r"^Category:\s*(\S+)", text, re.M)
    if m:
        cat = m.group(1)
    _docs.append({"name": name, "title": title, "category": cat, "tf": tf, "len": len(toks), "text": text})


def search(query: str) -> Tuple[Optional[dict], float]:
    """Returns (best_doc, normalised_score 0..1)."""
    if not _docs:
        return None, 0.0
    q = _tok(query)
    if not q:
        return None, 0.0
    N = len(_docs)
    avg = sum(d["len"] for d in _docs) / N
    k1, b = 1.5, 0.75
    best, best_score = None, 0.0
    for d in _docs:
        score = 0.0
        for t in set(q):
            n_t = sum(1 for dd in _docs if t in dd["tf"])
            if not n_t:
                continue
            idf = math.log(1 + (N - n_t + 0.5) / (n_t + 0.5))
            f = d["tf"].get(t, 0)
            if not f:
                continue
            score += idf * (f * (k1 + 1)) / (f + k1 * (1 - b + b * d["len"] / avg))
        if score > best_score:
            best, best_score = d, score
    # normalise against query length so the number means something across tickets
    norm = min(1.0, best_score / (len(set(q)) * 1.5)) if best_score else 0.0
    return best, round(norm, 3)


load()
