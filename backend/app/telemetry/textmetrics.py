"""Word and character error rates against a human-verified transcript.

Characters are counted as grapheme clusters (a consonant with its vowel signs and viramas is
one unit), so Indic scripts aren't penalised per combining mark.
"""

import re
import unicodedata


def _norm(text: str) -> str:
    """Lowercase, punctuation and symbols to spaces (₹ kept). Vowel signs and viramas are
    combining marks, not punctuation: they stay."""
    text = unicodedata.normalize("NFC", text).lower()
    text = "".join(" " if unicodedata.category(ch)[0] in "PS" and ch != "₹" else ch
                   for ch in text)
    return re.sub(r"\s+", " ", text).strip()


def graphemes(text: str) -> list[str]:
    """Split into user-perceived characters: base + combining marks (Mn/Mc) + ZWJ/ZWNJ."""
    out: list[str] = []
    for ch in text:
        cat = unicodedata.category(ch)
        if out and (cat in ("Mn", "Mc", "Me") or ch in "‌‍"
                    or (out[-1] and out[-1][-1] in "्্੍્୍்"
                        "్್്")):
            out[-1] += ch
        else:
            out.append(ch)
    return out


def _distance(a: list[str], b: list[str]) -> int:
    prev = list(range(len(b) + 1))
    for i, x in enumerate(a, 1):
        cur = [i]
        for j, y in enumerate(b, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (x != y)))
        prev = cur
    return prev[-1]


def wer(reference: str, hypothesis: str) -> float:
    r, h = _norm(reference).split(), _norm(hypothesis).split()
    return _distance(r, h) / len(r) if r else float(bool(h))


def cer(reference: str, hypothesis: str) -> float:
    r = [g for g in graphemes(_norm(reference)) if g != " "]
    h = [g for g in graphemes(_norm(hypothesis)) if g != " "]
    return _distance(r, h) / len(r) if r else float(bool(h))
