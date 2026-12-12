"""Tests for the MG requirement prefix of tools/trace_matrix.py (task MT0 of
specs/mongodb-instrumentation). Stdlib unittest only, like test_spec_tools.py:

    python -m unittest discover -s tools/tests

The ids used here (MG91, MG910, ...) are not defined by any real spec, so this
file cites no real requirement.
"""

from __future__ import annotations

import contextlib
import io
import json
import re
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TOOLS))

import trace_matrix as trace_tool  # noqa: E402

README = """\
# Specs

1. [`alpha/`](alpha/) — **active**.
"""


def write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text), encoding="utf-8")


class TraceMatrixMGPrefixTest(unittest.TestCase):
    """MT0: the MG prefix is a requirement id; MT task ids and MG-D design ids are not citations of it."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        write(self.root, "specs/README.md", README)
        write(self.root, "specs/alpha/requirements.md", """\
            ## Requirements
            ### MG91 — Heading form
            The helper SHALL do x.
            ### MG910 — Longer id, same prefix
            The helper SHALL do y.
            - **MG92** Bullet form: the helper SHALL do z.
            ### MG93 — Not gated
            Informational only.
            """)
        write(self.root, "go/x_test.go",
              "// MG92 in a file header is not a citation.\n"
              "func TestX(t *testing.T) { // covers MG91; MT91 is a task id, MG-D91 a design id, MG9100 another id\n}\n")
        write(self.root, "python/tests/test_x.py",
              "def test_x():\n    assert 'xMG910' and 'MG910+'  # word-bounded: neither string is a citation\n")
        cases = [
            {"id": "mongo.a", "requirement": "MG92", "status": {"go": "pass", "python": "pass"}},
            {"id": "mongo.b", "requirement": "MG910", "status": {"go": "pass", "python": "xfail:MT5"}},
        ]
        write(self.root, "parity/cases.json", json.dumps({"cases": cases}))

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def reqs(self):
        reqs = trace_tool.parse_requirements(self.root)
        trace_tool.collect_citations(self.root, reqs)
        return reqs

    def run_check(self) -> tuple[int, str]:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = trace_tool.main(["--root", str(self.root), "--check"])
        return code, buf.getvalue()

    def test_id_pattern_matches_mg_but_not_mt_or_design_ids(self) -> None:
        rx = re.compile(rf"^{trace_tool.ID_PATTERN}$")
        for rid, ok in (("MG91", True), ("MG910", True), ("MT90", False), ("MT9", False), ("MG-D8", False),
                        ("MG", False), ("M91", False), ("G91", True)):
            self.assertEqual(bool(rx.match(rid)), ok, rid)

    def test_mg_requirements_parsed(self) -> None:
        reqs = self.reqs()
        self.assertEqual(sorted(reqs), ["MG91", "MG910", "MG92", "MG93"])
        self.assertTrue(reqs["MG91"].shall)
        self.assertTrue(reqs["MG92"].shall)
        self.assertFalse(reqs["MG93"].shall)

    def test_mg_citations_word_bounded(self) -> None:
        reqs = self.reqs()
        self.assertEqual(reqs["MG91"].citations, ["go/x_test.go:2"])  # not "MT91", "MG-D91" or "MG9100"
        self.assertEqual(reqs["MG92"].citations, ["parity:mongo.a"])  # the header comment does not count
        self.assertEqual(reqs["MG910"].citations, [])  # an xfail case is not evidence; "xMG910" is no citation

    def test_check_needs_allow_entry_for_uncited_mg(self) -> None:
        code, out = self.run_check()
        self.assertEqual(code, 1)
        self.assertIn("UNCOVERED MG910", out)
        write(self.root, "tools/trace-allow.txt", "MG910 owner task MT5\n")
        code, out = self.run_check()
        self.assertEqual(code, 0, out)
        write(self.root, "tools/trace-allow.txt", "MG910 owner task MT5\nMG91 cited now\n")
        code, out = self.run_check()
        self.assertEqual(code, 1)
        self.assertIn("STALE MG91", out)

    def test_sort_key_orders_mg_numerically(self) -> None:
        self.assertEqual(sorted(["MG910", "MG92", "MG91"], key=trace_tool._sort_key), ["MG91", "MG92", "MG910"])


if __name__ == "__main__":
    unittest.main()
