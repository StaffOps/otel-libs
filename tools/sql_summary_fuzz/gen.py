"""Seeded input generator for the SQL query summary differential run (contract task A57).

Writes a JSON list of {"q": text, "s": db.system.name} to --out: every query of
parity/sql-query-summary.json, --count random concatenations of SQL fragments
over every dialect, and the length-limit cases (255 code points, the 65 536
cap) with BMP and astral characters. The same seed gives the same corpus.

    python3 tools/sql_summary_fuzz/gen.py --out /tmp/corpus.json [--count 60000] [--seed 5703]
"""

from __future__ import annotations

import argparse
import json
import random
from pathlib import Path

FRAGMENTS = [
    "SELECT", "select", "INSERT", "INTO", "UPDATE", "DELETE", "FROM", "JOIN", "USING", "WHERE", "WITH", "AS",
    "CREATE", "TABLE", "USER", "ROLE", "OR", "REPLACE", "DROP", "IF", "EXISTS", "TRUNCATE", "CALL", "EXEC",
    "EXECUTE", "MERGE", "DO", "ON", "CONFLICT", "KEY", "FOR", "THEN", "VALUES", "SET", "BEGIN", "EXPLAIN",
    "LATERAL", "ONLY", "MATERIALIZED", "VIEW", "UNION", "ALL", "DISTINCT", "BY", "AND", "IN", "PRAGMA", "ATTACH",
    "DETACH", "IGNORE", "ROLLBACK", "START", "t", "orders", "s.t", "merge", "update", "(update", "(delete",
    '"Q"', '"a""b"', "`bq`", "[br]", "[a]]b]", "'s'", "'it''s'", "'a\\'b'", "'x\\y'", "E'x\\'y'", "e'z'",
    '"m\\"q"', "$$body$$", "$tag$ x $tag$", "$ação$ y $ação$", "$1", "$a", "$", "12", "1.5e3",
    "--c\n", "-- c", "--x", "#h\n", "/* c */", "/* /* n */ */", "/*", "*/", "\\", ";", "(", ")", ",", ".", "*",
    "=", "+", "fn(", "é", "名前", "\U0001F600", " ", "﻿", "x$y", "_u", "\n", "\t", " ", " ", " ",
]
SYSTEMS = ["postgresql", "mysql", "other_sql", "mariadb", "microsoft.sql_server", "sqlite", None]


def generate(vectors: dict, count: int, seed: int) -> list[dict]:
    rnd = random.Random(seed)
    cases = []
    for v in vectors["summaries"]:
        query = "".join(t * n for t, n in v["repeat"]) if "repeat" in v else v["query"]
        cases.append({"q": query, "s": v["system"]})
    for _ in range(count):
        q = "".join(rnd.choice(FRAGMENTS) + (" " if rnd.random() < 0.5 else "") for _ in range(rnd.randint(1, 30)))
        if rnd.random() < 0.05:
            q = "﻿" + q
        cases.append({"q": q, "s": rnd.choice(SYSTEMS)})
    for n in range(240, 262):
        for ch in ("a", "é", "\U0001F600"):
            cases.append({"q": "SELECT * FROM " + ch * n + " JOIN b", "s": "postgresql"})
            cases.append({"q": "SELECT * FROM a JOIN " + ch * n, "s": "postgresql"})
    for n in (65530, 65535, 65536, 65537):
        for ch in ("a", "\U0001F600"):
            cases.append({"q": "SELECT * FROM t /*" + ch * (n - 27) + "*/ JOIN u", "s": "postgresql"})
    return cases


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    default = Path(__file__).resolve().parent.parent.parent / "parity" / "sql-query-summary.json"
    parser.add_argument("--vectors", default=str(default))
    parser.add_argument("--out", required=True)
    parser.add_argument("--count", type=int, default=60000)
    parser.add_argument("--seed", type=int, default=5703)
    args = parser.parse_args()
    cases = generate(json.loads(Path(args.vectors).read_text(encoding="utf-8")), args.count, args.seed)
    Path(args.out).write_text(json.dumps(cases, ensure_ascii=False), encoding="utf-8")
    print(len(cases))


if __name__ == "__main__":
    main()
