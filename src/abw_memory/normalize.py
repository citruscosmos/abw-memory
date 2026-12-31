"""Name normalization and text tokenization.

One set of functions is used both when writing and when looking up, so that
the two sides can never drift apart.
"""

from __future__ import annotations

import re
import unicodedata

# Honorifics and job titles that follow a Japanese name. A name with one of
# these removed is only a weak clue: "田中さん" may be any Tanaka.
_HONORIFICS = (
    "さん", "様", "さま", "氏", "君", "くん", "ちゃん", "殿", "先生", "教授",
    "社長", "会長", "専務", "常務", "部長", "次長", "課長", "係長", "主任", "店長", "代表",
)
_CORP = (
    "株式会社", "有限会社", "合同会社", "合資会社", "合名会社", "一般社団法人", "一般財団法人",
    "(株)", "(有)", "(同)", "inc.", "inc", "co.,ltd.", "co.,ltd", "co., ltd.", "ltd.", "ltd",
    "k.k.", "kk", "llc", "corp.", "corp", "gmbh",
)
_DASHES = "‐‑‒–—―−ｰ－"
_CJK = (
    r"぀-ゟ"  # hiragana
    r"゠-ヿ"  # katakana (includes the long-vowel mark)
    r"㐀-䶿一-鿿豈-﫿"  # ideographs
    r"々〆"  # 々 〆
)
_TOKEN_RE = re.compile(rf"[{_CJK}]+|[a-z0-9_]+")
_CJK_RE = re.compile(rf"^[{_CJK}]+$")


def fold(text: str) -> str:
    """NFKC, lower case, unified dashes, collapsed whitespace."""
    text = unicodedata.normalize("NFKC", text or "")
    for ch in _DASHES:
        text = text.replace(ch, "-")
    return re.sub(r"\s+", " ", text.casefold()).strip()


def key(text: str) -> str:
    """Matching key for a name: folded, with all whitespace removed."""
    return fold(text).replace(" ", "")


def bare_key(text: str) -> str:
    """Key with honorifics, titles and corporate forms removed.

    Only for collecting candidates. Never decides a match on its own.
    """
    k = fold(text)
    for c in _CORP:
        k = k.replace(c, " ")
    k = k.replace(" ", "")
    changed = True
    while changed:
        changed = False
        for h in _HONORIFICS:
            if k.endswith(h) and len(k) > len(h):
                k = k[: -len(h)]
                changed = True
    return k


def is_cjk(token: str) -> bool:
    return bool(_CJK_RE.match(token))


def tokens(text: str) -> list[str]:
    """Runs of CJK characters and runs of ASCII letters/digits, after folding."""
    return _TOKEN_RE.findall(fold(text))


def index_terms(text: str) -> tuple[str, str]:
    """Text for the two full-text columns: (bigrams, unigrams).

    FTS5 has no Japanese word segmentation, and its trigram tokenizer cannot
    match two-character words. So CJK runs are cut into overlapping bigrams
    (and single characters, in a second column) before they are stored.
    """
    bi: list[str] = []
    uni: list[str] = []
    for tok in tokens(text):
        if is_cjk(tok):
            uni.extend(tok)
            bi.extend(tok[i : i + 2] for i in range(len(tok) - 1))
        else:
            bi.append(tok)
            uni.append(tok)
    return " ".join(bi), " ".join(uni)


def fts_query(text: str, any_term: bool = False) -> str | None:
    """Build an FTS5 MATCH expression from a free-text query.

    Each whitespace-separated word must match (AND) unless ``any_term``.
    Returns None when the query holds nothing searchable.
    """
    parts: list[str] = []
    for word in fold(text).split(" "):
        sub: list[str] = []
        for tok in _TOKEN_RE.findall(word):
            if not is_cjk(tok):
                sub.append(f'bi : "{tok}"')
            elif len(tok) == 1:
                sub.append(f'uni : "{tok}"')
            else:
                grams = " ".join(tok[i : i + 2] for i in range(len(tok) - 1))
                sub.append(f'bi : "{grams}"')
        if sub:
            parts.append("(" + " AND ".join(sub) + ")")
    if not parts:
        return None
    return (" OR " if any_term else " AND ").join(parts)
