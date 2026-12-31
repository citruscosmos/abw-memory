"""The date of what a chunk of a decision list or a log tells about.

L is the date in the log's file name (the day the log was started). In this order:
  1. the date at the head of the item ("2026-01-15: ..."); in a log also "01-15 ...", read with the year of L
  2. a log: the first date in the text on or after L (a long log also tells about later days)
  3. a log: L
  4. others: a date in parentheses, then the first date in the text
  5. none
A date before L is not used for a log: it usually belongs to a file name or a document the text points at.
"""

from __future__ import annotations

import re

DATE = r"(20\d{2}-\d{2}-\d{2})"


def choose(text: str, source: str) -> str | None:
    flat = re.sub(r"^(?:[-*+]|\d+[.)])\s+", "", re.sub(r"\s+", " ", text).strip())  # without the list mark
    log = re.search(r"/log/" + DATE + "_", "/" + source)
    start = log.group(1) if log else None
    m = re.match(r"^\**" + DATE, flat)
    if m:
        return m.group(1)
    m = re.match(r"^\**(\d{2})-(\d{2})[ ：:]", flat)
    if start and m:
        return f"{start[:4]}-{m.group(1)}-{m.group(2)}"
    if start:
        return next((d for d in re.findall(DATE, flat) if start <= d), start)
    return next(iter(re.findall(r"[（(]" + DATE, flat) + re.findall(DATE, flat)), None)
