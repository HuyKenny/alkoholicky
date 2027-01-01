#!/usr/bin/env python3
"""Nightly refresh of the CJ offers (feed 'CjProducts') of existing products.

These offers came from WordPress (Content Egg) and no importer refreshed them: on 1. 1. 2027 they still showed the prices of
25. 10. 2026 (a 30 % sale of Bottles & Stories), 122 products had such an offer as the cheapest one. Now every offer is looked up
by its CJ product id (unique_id = <id>-<advertiser>[-<gtin>]) and its price, sale price, stock and links are updated.
An offer the shop no longer lists is switched off. A failed lookup changes nothing: engine.ts finalizeDay() hides CJ offers
not confirmed for STALE_DAYS and recomputes the products.

    STATIC_DB=data/state.db CJ_API_KEY=… CJ_CID=… python3 scripts/cj-nabidky.py [--dry]

The log is public: counts only."""
import json
import os
import re
import sqlite3
import sys
import time
import urllib.error
import urllib.request
from collections import Counter
from datetime import datetime, timezone
from urllib.parse import urlparse

DRY = '--dry' in sys.argv
KEY, CID = os.environ.get('CJ_API_KEY'), os.environ.get('CJ_CID')
PAUSE = 3  # seconds between requests
BUDGET_S = int(os.environ.get('CJ_BUDGET_S', '900'))
CLICK_HOSTS = {'www.anrdoezrs.net', 'www.dpbolvw.net', 'www.jdoqocy.com', 'www.kqzyfj.com', 'www.tkqlhce.com'}
if not KEY or not CID:
    sys.exit('CJ_API_KEY / CJ_CID missing')


def query(q, tries=3):
    for n in range(tries):
        try:
            req = urllib.request.Request('https://ads.api.cj.com/query', data=json.dumps({'query': q}).encode(),
                                         headers={'Authorization': 'Bearer ' + KEY, 'Content-Type': 'application/json'})
            d = json.load(urllib.request.urlopen(req, timeout=40))
            if d.get('errors') or not d.get('data'):
                return None
            return d['data']
        except (urllib.error.URLError, TimeoutError, ValueError, ConnectionError):
            if n < tries - 1:
                time.sleep(5 * (n + 1))
    return None


def words(title):
    return ' '.join(re.sub(r'["\\]', ' ', title).split())


def host(u):
    return (urlparse(u).hostname or '').removeprefix('www.')


def amount(m):
    try:
        return float(m['amount']) if m else 0.0
    except (KeyError, TypeError, ValueError):
        return 0.0


def in_window(p, now):
    try:
        at = lambda s: datetime.fromisoformat(s.replace('Z', '+00:00'))
        a, b = p.get('salePriceEffectiveDateStart'), p.get('salePriceEffectiveDateEnd')
        return (not a or at(a) <= now) and (not b or at(b) >= now)
    except (ValueError, TypeError):
        return False


db = sqlite3.connect(os.environ.get('STATIC_DB', 'data/state.db'))
# visible offers + those checked or hidden in the last 30 days (they come back once the shop lists them or CJ answers again);
# not the ~1 000 switched off before this script existed. The longest unchecked first: a refused run continues the next night.
offers = db.execute("""SELECT id, unique_id, title, domain, price, target_url, active FROM offers WHERE feed = 'CjProducts'
    AND (active = 1 OR updated_at >= strftime('%Y-%m-%d', 'now', '-30 days')) ORDER BY updated_at, active DESC, id""").fetchall()
c, start, fails, jobs = Counter(), time.time(), 0, []
for o in offers:
    m, pid = re.match(r'(.+?)-(\d{6,8})(?:-\d{8,14})?$', o[1]), re.search(r'click-(\d+)-', o[5])
    if m and pid:
        jobs.append((*o, m[1], m[2], pid[1]))
    else:
        c['odd id'] += 1


def ask(fields, adv, extra, limit, offset=0):
    return query('{r:shoppingProducts(companyId:"%s",partnerIds:["%s"],currency:"CZK",limit:%d,offset:%d%s){%s}}' % (CID, adv, limit, offset, extra, fields))


def items(pub):
    return ('resultList{id title link price{amount} salePrice{amount} salePriceEffectiveDateStart salePriceEffectiveDateEnd availability '
            'linkCode(pid:"%s"){clickUrl}}' % pub)


def catalogue(adv, pub):
    """{id: product} of a whole small shop, None = big shop, False = CJ failed."""
    r = ask('totalCount', adv, '', 1)
    if not r:
        return False
    total, out = r['r']['totalCount'], {}
    if total > 3000:
        return None
    for off in range(0, total, 1000):
        time.sleep(PAUSE)
        r = ask(items(pub), adv, '', 1000, off)
        if not r:
            return False
        out.update({x['id']: x for x in r['r']['resultList']})
    # an empty or cut-off answer must not switch the whole shop off
    return out if total and len(out) >= total * 0.95 else False


# small shops: the whole catalogue in one to three requests; big shops: one search per offer. CJ refuses fast series of requests.
found = {}
for adv in dict.fromkeys(j[8] for j in jobs):
    fails = 0
    mine = [j for j in jobs if j[8] == adv]
    cat = catalogue(adv, mine[0][9]) if time.time() - start < BUDGET_S else False
    time.sleep(PAUSE)
    if cat is None:
        for j in mine:
            if fails >= 3 or time.time() - start > BUDGET_S:
                break
            r = ask(items(j[9]), adv, ',keywords:[%s]' % json.dumps(words(j[2]), ensure_ascii=False), 100)
            fails = 0 if r else fails + 1
            if r:
                found[j[0]] = next((x for x in r['r']['resultList'] if x['id'] == j[7]), None)
            time.sleep(PAUSE if r else 20)  # refused: give CJ a longer break
    elif cat is False:
        time.sleep(20)
    elif cat:
        found.update({j[0]: cat.get(j[7]) for j in mine})
now = datetime.now(timezone.utc)
stamp = now.strftime('%Y-%m-%dT%H:%M:%SZ')
for oid, uid, title, domain, old, target, active, item, adv, pub in jobs:
    if oid not in found:
        c['not checked'] += 1
        continue
    p = found[oid]
    if p is None:
        c['gone'] += active
        db.execute('UPDATE offers SET active = 0, updated_at = ? WHERE id = ?', (stamp, oid))
        continue
    full, sale = amount(p['price']), amount(p['salePrice'])
    price = sale if 0 < sale < full and in_window(p, now) else full
    click = (p.get('linkCode') or {}).get('clickUrl') or ''
    if price <= 0 or host(p['link']).split('.')[-2:] != domain.split('.')[-2:] or urlparse(click).hostname not in CLICK_HOSTS or f'click-{pub}-' not in click:
        c['rejected'] += active
        db.execute('UPDATE offers SET active = 0, updated_at = ? WHERE id = ?', (stamp, oid))
        continue
    stock = 1 if re.sub(r'[\s_-]+', '', (p.get('availability') or '').lower()) == 'instock' else -1
    c['confirmed'] += 1
    c['price changed'] += abs(price - old) >= 1
    c['switched on'] += not active
    c['sold out'] += stock < 0
    db.execute('UPDATE offers SET title = ?, price = ?, price_old = ?, stock = ?, target_url = ?, orig_url = ?, updated_at = ?, active = 1 WHERE id = ?',
               (p['title'].strip(), price, full if price < full else 0, stock, click, p['link'], stamp, oid))
if DRY:
    db.rollback()
else:
    db.commit()
db.close()
print(f'CJ offers: {len(offers)} in {time.time() - start:.0f} s, {dict(c)}{" (dry run)" if DRY else ""}')
