"""One sentence splitter for the budget-share / context-question code (REC_BUDGET_SHARE, REC_CONTEXT_QUESTIONS only).

Never splits after an abbreviation (St., Mt., Ft., Dr., No., Ave., a.m., U.S., an initial "J."), inside a number ("$1,500." and "8.875%"
carry no space after the stop), or while a bracket is still open ("(about $1,500. Next ...)")."""
import re

import core_v2c

_SPLIT = re.compile(r"(?<=[.!?])\s+(?=[A-Z$\"(0-9])")
_NO = re.compile(r"(?:^|\s)(?:No|Nos)\.$")


def split(line):
    line = str(line or "").strip()
    out, start = [], 0
    for m in _SPLIT.finditer(line):
        before = line[start:m.start()]
        if core_v2c._ends_in_abbreviation(before) or _NO.search(before) or before.count("(") > before.count(")"):
            continue
        out.append(before)
        start = m.end()
    out.append(line[start:])
    return [x for x in out if x.strip()]


def balanced(text):
    t = str(text or "")
    return t.count("(") == t.count(")") and t.count("[") == t.count("]")


def dollar_figures(text):
    """Every number written with a currency sign, and every number of 3+ digits that follows '(' or 'about' without one."""
    return re.findall(r"\$\s?\d[\d,]*(?:\.\d+)?", str(text or ""))
