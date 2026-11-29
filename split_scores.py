"""Split SITE/scores.json into parts under the 25 MiB Cloudflare Pages file limit.

scores.json becomes a small index with the same generated_at and window_days, the total, and the
parts in order; each part keeps the full file's header fields and a slice of "endpoints". Leaves a
scores.json that already fits alone. Usage: python3 split_scores.py SITE_DIR
"""

import json
import sys
from pathlib import Path

LIMIT = 20 * 1024 * 1024   # well under Cloudflare's 25 MiB, so a part never crosses it
BOARD = "https://settlewatch.com/"


def split(site):
    site = Path(site)
    path = site / "scores.json"
    if not path.exists() or path.stat().st_size <= LIMIT:
        return 0
    data = json.loads(path.read_text())
    endpoints = data.pop("endpoints", [])
    head = {k: v for k, v in data.items()}
    parts, cur, size = [], [], 0
    for e in endpoints:
        n = len(json.dumps(e, separators=(",", ":"))) + 1
        if cur and size + n > LIMIT:
            parts.append(cur)
            cur, size = [], 0
        cur.append(e)
        size += n
    if cur:
        parts.append(cur)
    (site / "scores").mkdir(exist_ok=True)
    names = []
    for i, chunk in enumerate(parts, 1):
        name = f"scores/part-{i}.json"
        (site / name).write_text(json.dumps({**head, "part": i, "parts": len(parts), "endpoints": chunk},
                                            separators=(",", ":")))
        names.append(BOARD + name)
    path.write_text(json.dumps({**head, "endpoints_total": len(endpoints), "parts": names,
                                "note": "Every endpoint, split into parts to stay under the host's file size limit. "
                                        "Fetch each part and join their endpoints arrays."}, separators=(",", ":")))
    return len(parts)


if __name__ == "__main__":
    n = split(sys.argv[1])
    print(f"scores.json split into {n} parts" if n else "scores.json fits; left as is")
