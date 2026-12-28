"""The live bot runs Python 3.11; this PC runs 3.13, which accepts f-strings 3.11 refuses (2026-12-27: wrong_pdf.py would
not have loaded). Every slack_qa file is checked two ways: by a real 3.11 compile when one is available (env PY311, or
python3.11 on PATH), and always by reading the f-string tokens. ast.parse(feature_version=(3, 11)) does NOT catch it."""
import io
import os
import pathlib
import shutil
import subprocess
import sys
import tokenize

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
FILES = sorted(p for p in ROOT.rglob("*.py") if ".state" not in p.parts)


def old_fstring_faults(src: str) -> list[int]:
    """Lines whose f-string uses what only 3.12+ allows: a backslash, comment, line break or the outer quote inside {}."""
    start = getattr(tokenize, "FSTRING_START", None)
    bad, stack = [], []                                   # stack: [quote, braces open, start line]
    for t in tokenize.generate_tokens(io.StringIO(src).readline):
        if stack:
            quote, depth, line = stack[-1]
            inside = len(stack) > 1 or depth > 0
            if inside and ("\\" in t.string or t.type == tokenize.COMMENT
                           or (t.type in (tokenize.STRING, start) and t.string.lstrip("rRbBfFuU").startswith(quote))
                           or (len(quote) == 1 and t.start[0] != line)):
                bad.append(t.start[0])
        if t.type == start:
            stack.append([t.string.lstrip("rRbBfF"), 0, t.start[0]])
        elif stack and t.type == tokenize.FSTRING_END:
            stack.pop()
        elif stack and t.type == tokenize.OP and t.string in "{}":
            stack[-1][1] += 1 if t.string == "{" else -1
    return sorted(set(bad))


@pytest.mark.skipif(sys.version_info < (3, 12), reason="on 3.11 or older, importing the files is the check")
def test_no_fstring_that_python_311_refuses():
    assert old_fstring_faults('x = f"a {re(rf\'\\\\s\')} b"\n') == [1]          # the check sees the fault it is for
    found = {p.name: old_fstring_faults(p.read_text(encoding="utf-8-sig")) for p in FILES}
    assert not {k: v for k, v in found.items() if v}


def test_every_file_compiles_on_a_real_python_311():
    exe = os.environ.get("PY311") or shutil.which("python3.11")
    if not exe:
        pytest.skip("no Python 3.11 here: set PY311 to its python.exe")
    code = ("import sys\nfor f in sys.argv[1:]:\n    compile(open(f, encoding='utf-8-sig').read(), f, 'exec')\n"
            "print(sys.version_info[:2])")
    r = subprocess.run([exe, "-I", "-c", code, *map(str, FILES)], capture_output=True, text=True)
    assert r.returncode == 0 and "(3, 11)" in r.stdout, r.stderr[-600:]
