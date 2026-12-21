#!/usr/bin/env python3
"""Live price data per category and facet landing -> site_cache `cdata:<cat id>` / `cdata:f:<facet slug>` (read by categoryView).

    kategorie-data.py <staging|production> [--apply]

Runs in the nightly static build (scripts/static/site.json "import", after the finalize step) over the local SQLite state
(STATIC_DB); without STATIC_DB it falls back to the workspace shim tmp/alkoholicky/d1.sh.

Per category: offers/products, price from / median / to, cheapest products, price per litre (from the volume in the name), price per 100 ml of pure alcohol
(spirits only), the shops with the most lowest prices, biggest discounts, most popular products, update stamp. Computed once a night in Python
from one pass over the catalogue (no per-request queries); only the changed cache rows are written (D1 write budget).
"""
import json, os, re, statistics, subprocess, sys, pathlib, datetime, hashlib

ROOT = pathlib.Path('/home/kenny/ai')
D1 = ROOT / 'tmp/alkoholicky/d1.sh'
STATIC_DB = os.environ.get('STATIC_DB')
if STATIC_DB:
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent / 'static'))
    import d1local
ENV = sys.argv[1] if len(sys.argv) > 1 else 'staging'
APPLY = '--apply' in sys.argv
q = lambda s: "'" + str(s).replace("'", "''") + "'"


def d1(sql):
    if STATIC_DB: return d1local.query(sql)
    r = subprocess.run([str(D1), ENV, sql], capture_output=True, text=True)
    try: return json.loads(r.stdout)[0]['results']
    except Exception: sys.exit('D1 error: ' + (r.stdout + r.stderr)[-400:])


def litres(name):
    n = name.lower().replace(',', '.').replace('\xa0', ' ')
    if re.search(r'\d\s*[x×]\s*\d', n): return None                      # multi-packs (6×0,5 l)
    m = re.search(r'(\d+(?:\.\d+)?)\s*(l|litr)\b', n)
    if m: v = float(m.group(1))
    else:
        m = re.search(r'(\d+(?:\.\d+)?)\s*(cl|ml)\b', n)
        if not m: return None
        v = float(m.group(1)) / (100 if m.group(2) == 'cl' else 1000)
    return v if 0.03 <= v <= 5 else None


def abv(name):
    m = re.search(r'(\d{1,2}(?:[.,]\d)?)\s*%', name)
    v = float(m.group(1).replace(',', '.')) if m else 0
    return v if 1 <= v <= 96 else 0


prods = d1("SELECT id, slug, name, min_price, best_domain, shop_count, disc_pct, pop, brand_id, primary_cat FROM products WHERE status = 'publish' AND offer_count > 0 AND min_price >= 20")
by_id = {p['id']: p for p in prods}
for p in prods:
    p['l'] = litres(p['name']); p['a'] = abv(p['name'])
cats = d1("SELECT id, slug FROM categories WHERE count_total >= 5 AND noindex = 0")
members = {}
for r in d1("SELECT cat_id, product_id FROM cat_products WHERE product_id IN (SELECT id FROM products WHERE status = 'publish' AND offer_count > 0 AND min_price >= 20)"):
    if r['product_id'] in by_id: members.setdefault(r['cat_id'], []).append(by_id[r['product_id']])
facets = d1("SELECT slug, base_slug, qs FROM facet_pages WHERE noindex = 0")
cat_id = {c['slug']: c['id'] for c in cats}
fmt = lambda p: {'s': p['slug'], 'n': re.sub(r'\s+', ' ', p['name']).strip(), 'p': round(p['min_price']), 'd': p['best_domain'], 'k': p['shop_count']}


def summarize(items, minimum=5):
    if len(items) < minimum: return None
    prices = sorted(p['min_price'] for p in items)
    # standard bottles only (0,35 l and more) for the "cheapest" lists: a 0,04 l miniature is no answer to "cheapest rum"
    vol = [p for p in items if p['l'] and p['l'] >= 0.35 and p['min_price'] / p['l'] >= 40]
    # spirit categories: a gin & tonic can or a 5 % "rum" premix is no answer to "cheapest gin" (21. 12. 2026)
    strong = [p for p in vol if p['a'] >= 30]
    std = strong if len(strong) >= 5 and len(strong) >= len(vol) / 2 else vol or items
    out = {'n': len(items), 'lo': round(prices[0]), 'med': round(statistics.median(prices)), 'hi': round(prices[int(len(prices) * 0.95)]),  # hi = 95th percentile (the feeds hold junk prices)
           'cheapest': [fmt(p) for p in sorted(std, key=lambda p: p['min_price'])[:5]]}
    if len(vol) >= 5:
        ranked = sorted(vol, key=lambda p: p['min_price'] / p['l'])
        out['ppl'] = [dict(fmt(p), l=round(p['min_price'] / p['l'])) for p in ranked[:8]]
        out['ppl_med'] = round(statistics.median(p['min_price'] / p['l'] for p in vol))
    spirits = [p for p in vol if p['a'] >= 30]
    if len(spirits) >= 8:
        out['ppa'] = [dict(fmt(p), a=round(p['min_price'] / (p['l'] * 10 * p['a'] / 100), 1)) for p in sorted(spirits, key=lambda p: p['min_price'] / (p['l'] * p['a']))[:5]]
    shops = {}
    for p in items: shops[p['best_domain']] = shops.get(p['best_domain'], 0) + 1
    out['shops'] = [{'d': d, 'n': n} for d, n in sorted(shops.items(), key=lambda x: -x[1])[:5]]
    out['deals'] = [dict(fmt(p), x=p['disc_pct']) for p in sorted([p for p in items if p['disc_pct'] >= 10], key=lambda p: -p['disc_pct'])[:4]]
    out['top'] = [fmt(p) for p in sorted(items, key=lambda p: -p['pop'])[:10]]
    return out


rows = {}
SHOPISH = ('warehouse-1',)
brand_meta = {r['id']: r for r in d1("SELECT id, slug, name FROM brands WHERE noindex = 0") if not r['slug'].endswith('-cz') and r['slug'] not in SHOPISH}
for c in cats:
    its = list({p['id']: p for p in members.get(c['id'], [])}.values())  # cat_products can hold duplicate rows
    s = summarize(its)
    if s:
        cnt = {}
        for p in its:
            if p['brand_id'] in brand_meta: cnt[p['brand_id']] = cnt.get(p['brand_id'], 0) + 1
        bt = [(bid, n) for bid, n in sorted(cnt.items(), key=lambda x: -x[1]) if n >= 3][:12]
        if len(its) >= 20 and len(bt) >= 4: s['bt'] = [{'s': brand_meta[bid]['slug'], 'n': brand_meta[bid]['name'], 'c': n} for bid, n in bt]  # popular brands -> internal links to the brand pages
        rows[f"cdata:{c['id']}"] = s
for f in facets:
    base = cat_id.get(f['base_slug'])
    if not base: continue
    items = members.get(base, [])
    qs = dict(x.split('=', 1) for x in f['qs'].split('&') if '=' in x)
    if 'max_price' in qs: items = [p for p in items if p['min_price'] <= float(qs['max_price'])]
    if 'min_price' in qs: items = [p for p in items if p['min_price'] >= float(qs['min_price'])]
    if 'sleva' in qs: items = [p for p in items if p['disc_pct'] >= 10]
    if 'znacka' in qs:
        bid = d1(f"SELECT id FROM brands WHERE slug = {q(qs['znacka'])}")
        items = [p for p in items if bid and p['brand_id'] == bid[0]['id']]
    s = summarize(items)
    if s: rows[f"cdata:f:{f['slug']}"] = s
# per brand (brand pages): the same summary + the categories the brand is sold in
cat_by_id = {c['id']: c['slug'] for c in cats}
cat_name = {r['id']: r['name'] for r in d1("SELECT id, name FROM categories WHERE count_total >= 5 AND noindex = 0")}
brand_items = {}
brand_top = {}
for r in d1("SELECT brand_id, product_id FROM brand_products"):
    if r['product_id'] in by_id: brand_items.setdefault(r['brand_id'], []).append(by_id[r['product_id']])
for bid, items in brand_items.items():
    s = summarize(items, 3)
    if not s: continue
    counts = {}
    for p in items: counts[p['primary_cat']] = counts.get(p['primary_cat'], 0) + 1
    s['cats'] = [{'s': cat_by_id[c], 'n': cat_name.get(c, cat_by_id[c]), 'c': n} for c, n in sorted(counts.items(), key=lambda x: -x[1]) if c in cat_by_id][:5]
    rows[f'cdata:b:{bid}'] = s
    brand_top[bid] = (max(counts, key=counts.get), len({p['id'] for p in items}))
# similar brands: same main category, biggest range first (internal links between brand pages)
by_cat = {}
for bid, (tc, n) in brand_top.items():
    if bid in brand_meta and n >= 5: by_cat.setdefault(tc, []).append((n, bid))
for tc in by_cat: by_cat[tc].sort(reverse=True)
for bid, (tc, n) in brand_top.items():
    sim = [i for _, i in by_cat.get(tc, []) if i != bid][:6]
    if bid in brand_meta and len(sim) >= 3 and f'cdata:b:{bid}' in rows: rows[f'cdata:b:{bid}']['sim'] = [{'s': brand_meta[i]['slug'], 'n': brand_meta[i]['name']} for i in sim]
now = datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%M:%S')
cur = {r['key']: r['value'] for r in d1("SELECT key, value FROM site_cache WHERE key LIKE 'cdata:%'")}
stamp = datetime.date.today().isoformat()
strip = lambda j: re.sub(r',"u":"[0-9-]+"', '', j)
todo = []
for k, v in rows.items():
    j = json.dumps(v, ensure_ascii=False, separators=(',', ':'))
    if cur.get(k) is None or strip(cur[k]) != j: todo.append((k, j[:-1] + f',"u":"{stamp}"' + '}'))
print(f'{len(rows)} category/landing/brand rows, {len(todo)} changed')
for k, v in todo[:3]: print('  ', k, v[:200])
if APPLY and todo:
    for i in range(0, len(todo), 40):
        sql = '\n'.join(f"INSERT INTO site_cache (key, value, updated_at) VALUES ({q(k)}, {q(v)}, {q(now)}) ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at;" for k, v in todo[i:i + 40])
        if STATIC_DB:
            d1local.query(sql); continue
        f = ROOT / f'tmp/alkoholicky/kategorie-data-{ENV}.sql'; f.write_text(sql)
        for attempt in range(4):  # Cloudflare file upload for D1 sometimes answers InternalError: retry
            r = subprocess.run([str(D1), ENV, '--file', str(f)], capture_output=True, text=True)
            if '"success": true' in r.stdout: break
            import time; time.sleep(5 * (attempt + 1))
        else: sys.exit('FAILED ' + r.stdout[-300:])
    print('applied')
