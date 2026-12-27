#!/usr/bin/env python3
"""alkoholicky.cz — Google Search demand per product page into product_signals (static build, 27. 12. 2026).

    STATIC_DB=data/state.db MIRROR_DIR=<dir with gsc-signaly.json> python3 scripts/gsc-signaly-import.py [--file <json>]

The JSON comes from Malina (bin/alkoholicky-feed-mirror.py → encrypted release asset gsc-signaly.json.enc, the
workflow decrypts it into $MIRROR_DIR): {"end": day, "pages": {"/<slug>/": {"d28": [impr, clicks], "d90": [impr, clicks]}}}.

- impressions / gsc_clicks = last 28 days (popularity ranking in facets.ts, as the old Malina gsc-signaly.py did)
- searched = 1 once a product page had a Google click or >= SEARCHED_IMPR impressions in 90 days; it stays 1, so a page
  that loses its last offer keeps its index (views.ts productView, sitemap.ts) instead of flapping as impressions fade.
No file (Malina mirror failed) → nothing changes.
"""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "static"))
import d1local  # noqa: E402

SEARCHED_IMPR = 30
args = sys.argv[1:]
src = Path(args[args.index("--file") + 1]) if "--file" in args else Path(os.environ.get("MIRROR_DIR", "/nonexistent")) / "gsc-signaly.json"
if not src.exists():
    print(f"gsc-signaly-import: {src} missing, product_signals unchanged")
    sys.exit(0)
data = json.loads(src.read_text())
pages = data.get("pages", {})

cols = {r["name"] for r in d1local.query("PRAGMA table_info(product_signals)")}
if "searched" not in cols:
    d1local.query("ALTER TABLE product_signals ADD COLUMN searched INTEGER NOT NULL DEFAULT 0")
slug_id = {r["slug"]: r["id"] for r in d1local.query("SELECT id, slug FROM products WHERE status = 'publish'")}

rows = []
for path, v in pages.items():
    slug = path.strip("/")
    pid = slug_id.get(slug)
    if not pid or "/" in slug:
        continue
    i28, c28 = v.get("d28", [0, 0])
    i90, c90 = v.get("d90", [0, 0])
    rows.append((pid, i28, c28, 1 if (c90 >= 1 or i90 >= SEARCHED_IMPR) else 0))

day = data.get("end", "")
con = d1local._con()
con.execute("BEGIN")
con.execute("UPDATE product_signals SET impressions = 0, gsc_clicks = 0")
con.executemany("""INSERT INTO product_signals (product_id, impressions, gsc_clicks, updated_at, searched) VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(product_id) DO UPDATE SET impressions = excluded.impressions, gsc_clicks = excluded.gsc_clicks,
                   updated_at = excluded.updated_at, searched = MAX(product_signals.searched, excluded.searched)""",
                [(pid, i, c, day, s) for pid, i, c, s in rows])
con.execute("COMMIT")
n_s = d1local.query("SELECT COUNT(*) AS n FROM product_signals WHERE searched = 1")[0]["n"]
n_off = d1local.query("""SELECT COUNT(*) AS n FROM product_signals g JOIN products p ON p.id = g.product_id WHERE g.searched = 1
                         AND p.status = 'publish' AND p.offer_count = 0""")[0]["n"]
print(f"gsc-signaly-import: {len(rows)} product pages with data (to {day}), searched {n_s}, of them without an offer {n_off}")
