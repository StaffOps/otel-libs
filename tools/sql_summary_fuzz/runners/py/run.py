import json
import sys

sys.path.insert(0, "/w/py")
from _sql_summary import _summarize  # noqa: E402  (staged copy of the helper module)

cases = json.load(open("/w/corpus.json", encoding="utf-8"))
json.dump([_summarize(c["q"], c["s"]) for c in cases], open("/w/out.py.json", "w", encoding="utf-8"), ensure_ascii=False)
