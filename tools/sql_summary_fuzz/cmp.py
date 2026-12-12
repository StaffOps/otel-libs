"""Compare the four runners' outputs for corpus.json in a work directory (contract task A57).

    python3 tools/sql_summary_fuzz/cmp.py <work-dir>     # exit 1 on any difference
"""

import json
import sys
from pathlib import Path

work = Path(sys.argv[1])
corpus = json.loads((work / "corpus.json").read_text(encoding="utf-8"))
outputs = {k: json.loads((work / f"out.{k}.json").read_text(encoding="utf-8")) for k in ("go", "py", "node", "net")}
diffs = 0
for i, case in enumerate(corpus):
    values = {k: v[i] for k, v in outputs.items()}
    if len(set(values.values())) > 1:
        diffs += 1
        if diffs <= 20:
            print(i, repr(case["q"])[:160], case["s"], values)
print("cases", len(corpus), "diffs", diffs)
sys.exit(1 if diffs else 0)
