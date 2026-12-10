"""Tests for the SF requirement prefix of tools/trace_matrix.py (task SFT0 of
specs/scope-filter). Stdlib unittest only, like test_spec_tools.py:

    python -m unittest discover -s tools/tests

The ids used here (SF91, SF910, ...) are not defined by any real spec, so this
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


class TraceMatrixSFPrefixTest(unittest.TestCase):
    """SFT0: the SF prefix is a requirement id; SFT task ids are not citations of it."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        write(self.root, "specs/README.md", README)
        write(self.root, "specs/alpha/requirements.md", """\
            ## Requirements
            ### SF91 — Heading form
            The helper SHALL do x.
            ### SF910 — Longer id, same prefix
            The helper SHALL do y.
            - **SF92** Bullet form: the helper SHALL do z.
            ### SF93 — Not gated
            Informational only.
            """)
        write(self.root, "go/x_test.go",
              "// SF92 in a file header is not a citation.\n"
              "func TestX(t *testing.T) { // covers SF91; SFT91 is a task id, SF9100 another id\n}\n")
        write(self.root, "python/tests/test_x.py",
              "def test_x():\n    assert 'xSF910' and 'SF910+'  # word-bounded: neither string is a citation\n")
        cases = [
            {"id": "scope_filter.a", "requirement": "SF92", "status": {"go": "pass", "python": "pass"}},
            {"id": "scope_filter.b", "requirement": "SF910", "status": {"go": "pass", "python": "xfail:SFT5"}},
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

    def test_id_pattern_matches_sf_but_not_sft(self) -> None:
        rx = re.compile(rf"^{trace_tool.ID_PATTERN}$")
        for rid, ok in (("SF91", True), ("SF910", True), ("SFT90", False), ("SFT93", False), ("SF", False), ("S91", False)):
            self.assertEqual(bool(rx.match(rid)), ok, rid)

    def test_sf_requirements_parsed(self) -> None:
        reqs = self.reqs()
        self.assertEqual(sorted(reqs), ["SF91", "SF910", "SF92", "SF93"])
        self.assertTrue(reqs["SF91"].shall)
        self.assertTrue(reqs["SF92"].shall)
        self.assertFalse(reqs["SF93"].shall)

    def test_sf_citations_word_bounded(self) -> None:
        reqs = self.reqs()
        self.assertEqual(reqs["SF91"].citations, ["go/x_test.go:2"])  # not "SFT91", not "SF9100"
        self.assertEqual(reqs["SF92"].citations, ["parity:scope_filter.a"])  # the header comment does not count
        self.assertEqual(reqs["SF910"].citations, [])  # an xfail case is not evidence; "xSF910" is no citation

    def test_check_needs_allow_entry_for_uncited_sf(self) -> None:
        code, out = self.run_check()
        self.assertEqual(code, 1)
        self.assertIn("UNCOVERED SF910", out)
        write(self.root, "tools/trace-allow.txt", "SF910 owner task SFT5\n")
        code, out = self.run_check()
        self.assertEqual(code, 0, out)
        write(self.root, "tools/trace-allow.txt", "SF910 owner task SFT5\nSF91 cited now\n")
        code, out = self.run_check()
        self.assertEqual(code, 1)
        self.assertIn("STALE SF91", out)

    def test_sort_key_orders_sf_numerically(self) -> None:
        self.assertEqual(sorted(["SF910", "SF92", "SF91"], key=trace_tool._sort_key), ["SF91", "SF92", "SF910"])


if __name__ == "__main__":
    unittest.main()
