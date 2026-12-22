"""Tests for the MQ requirement prefix of tools/trace_matrix.py (task MX0 of
specs/messaging-instrumentation). Stdlib unittest only, like test_spec_tools.py:

    python -m unittest discover -s tools/tests

The ids used here (MQ91, MQ910, ...) are not defined by any real spec, so this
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


class TraceMatrixMQPrefixTest(unittest.TestCase):
    """MX0: the MQ prefix is a requirement id; MX task ids and MQ-D design ids are not citations of it."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        write(self.root, "specs/README.md", README)
        write(self.root, "specs/alpha/requirements.md", """\
            ## Requirements
            ### MQ91 — Heading form
            The helper SHALL do x.
            ### MQ910 — Longer id, same prefix
            The helper SHALL do y.
            - **MQ92** Bullet form: the helper SHALL do z.
            ### MQ93 — Not gated
            Informational only.
            """)
        write(self.root, "go/x_test.go",
              "// MQ92 in a file header is not a citation.\n"
              "func TestX(t *testing.T) { // covers MQ91; MX91 is a task id, MQ-D91 a design id, MQ9100 another id\n}\n")
        write(self.root, "python/tests/test_x.py",
              "def test_x():\n    assert 'xMQ910' and 'MQ910+'  # word-bounded: neither string is a citation\n")
        cases = [
            {"id": "kafka.a", "requirement": "MQ92", "status": {"go": "pass", "python": "pass"}},
            {"id": "amqp.b", "requirement": "MQ910", "status": {"go": "pass", "python": "xfail:MX8"}},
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

    def test_id_pattern_matches_mq_but_not_mx_or_design_ids(self) -> None:
        rx = re.compile(rf"^{trace_tool.ID_PATTERN}$")
        for rid, ok in (("MQ91", True), ("MQ910", True), ("MX90", False), ("MX5", False), ("MQ-D21", False),
                        ("MQ", False), ("Q91", False), ("MG91", True), ("R91", True)):
            self.assertEqual(bool(rx.match(rid)), ok, rid)

    def test_mq_requirements_parsed(self) -> None:
        reqs = self.reqs()
        self.assertEqual(sorted(reqs), ["MQ91", "MQ910", "MQ92", "MQ93"])
        self.assertTrue(reqs["MQ91"].shall)
        self.assertTrue(reqs["MQ92"].shall)
        self.assertFalse(reqs["MQ93"].shall)

    def test_mq_citations_word_bounded(self) -> None:
        reqs = self.reqs()
        self.assertEqual(reqs["MQ91"].citations, ["go/x_test.go:2"])  # not "MX91", "MQ-D91" or "MQ9100"
        self.assertEqual(reqs["MQ92"].citations, ["parity:kafka.a"])  # the header comment does not count
        self.assertEqual(reqs["MQ910"].citations, [])  # an xfail case is not evidence; "xMQ910" is no citation

    def test_check_needs_allow_entry_for_uncited_mq(self) -> None:
        code, out = self.run_check()
        self.assertEqual(code, 1)
        self.assertIn("UNCOVERED MQ910", out)
        write(self.root, "tools/trace-allow.txt", "MQ910 owner task MX8\n")
        code, out = self.run_check()
        self.assertEqual(code, 0, out)
        write(self.root, "tools/trace-allow.txt", "MQ910 owner task MX8\nMQ91 cited now\n")
        code, out = self.run_check()
        self.assertEqual(code, 1)
        self.assertIn("STALE MQ91", out)

    def test_sort_key_orders_mq_numerically(self) -> None:
        self.assertEqual(sorted(["MQ910", "MQ92", "MQ91"], key=trace_tool._sort_key), ["MQ91", "MQ92", "MQ910"])


if __name__ == "__main__":
    unittest.main()
