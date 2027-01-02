// "Is today's price worth it?" from our own price history (finalizeDay, after the day's price_history row).
// price_history keeps only the days the daily minimum changed; here it is expanded into a day-by-day series for
// the last 180 days. Per live product: usual price (median of the last 90 days), the lowest price and its day,
// how long we have tracked it and on how many days it was as cheap or cheaper than today. Verdict:
//   kup    today ≤ 92 % of the usual price, or the lowest of 180 days and below the usual price
//   pockej today ≥ 108 % of the usual price
//   bezne  otherwise
//   ''     no verdict shown (short history, or a price that looks like an offer of another bottle)
// Guards against false lows: a day under half the 180-day median is left out (offers of a different bottle paired
// before the bottle-size check of 21. 12.), and "kup" needs the best offer's title to name the product.

const DAY = 86400_000;
const iso = (t: number) => new Date(t).toISOString().slice(0, 10);

const STOP = new Set('l cl ml vol gb le hola lahev bottle v darkove baleni balenie kazeta karton tuba gift box sada set sklenicemi sklenice sklenickami sklo pohare darcekove s se a the of de and y yo let leta lety e shop'.split(' '));
const tokens = (s: string) => (s.toLowerCase().normalize('NFKD').replace(/[^\x00-\x7f]/g, '').match(/[a-z0-9]+/g) ?? [])
  .filter((t) => t.length > 1 && !STOP.has(t) && !/^\d+(l|cl|ml|yo|y|x)?$/.test(t));
/** at least 60 % of the product name's words are in the offer title and only one side has extra words
 *  (strict on purpose: a miss only drops the verdict) */
export function sameBottle(name: string, title: string): boolean {
  const a = new Set(tokens(name));
  if (!a.size) return true;
  const b = new Set(tokens(title));
  let hit = 0;
  for (const t of a) if (b.has(t)) hit++;
  // words on both sides that the other lacks = another variant (Green vs Black Edition, Camus vs Segonzac)
  const aOnly = [...a].some((t) => !b.has(t)), bOnly = [...b].some((t) => !a.has(t));
  return hit / a.size >= 0.6 && !(aOnly && bOnly);
}

const median = (xs: number[]) => {
  const s = [...xs].sort((a, b) => a - b);
  const m = s.length >> 1;
  return s.length % 2 ? s[m]! : (s[m - 1]! + s[m]!) / 2;
};

export interface PriceStat { id: number; verdict: '' | 'kup' | 'bezne' | 'pockej'; usual: number; low: number; lowDay: string; high: number; known: number; window: number; cheaper: number; save: number }

export function priceStat(id: number, today: string, current: number, hist: Array<[string, number]>, name: string, bestTitle: string): PriceStat | null {
  if (!hist.length || current <= 0) return null;
  const t1 = Date.parse(today);
  const known = Math.round((t1 - Date.parse(hist[0]![0])) / DAY);
  const series: Array<[string, number]> = [];
  let i = 0; let v: number | null = null;
  for (let k = 180; k >= 0; k--) { // 180 past days + today
    const d = iso(t1 - k * DAY);
    while (i < hist.length && hist[i]![0] <= d) v = hist[i++]![1];
    if (d === today) series.push([d, current]);
    else if (v !== null) series.push([d, v]);
  }
  if (series.length < 30 || known < 30) return null;
  const m180 = median(series.map((s) => s[1]));
  const clean = series.filter((s) => s[1] >= 0.5 * m180);
  const from90 = iso(t1 - 89 * DAY);
  const last90 = clean.filter((s) => s[0] >= from90).map((s) => s[1]);
  if (last90.length < 30) return null;
  const usual = Math.round(median(last90));
  let low = Infinity; let lowDay = ''; let hi = 0;
  for (const [d, p] of clean) {
    if (p <= low) { low = p; lowDay = d; } // the latest day at the lowest price
    if (p > hi) hi = p;
  }
  // days before today: as cheap or cheaper than today (dearer today: strictly cheaper)
  let verdict: PriceStat['verdict'] = 'bezne';
  if (current < 0.5 * usual) verdict = '';
  else if ((current <= 0.92 * usual || (current <= low && current < 0.98 * usual)) && hi > low) verdict = sameBottle(name, bestTitle) ? 'kup' : '';
  else if (current >= 1.08 * usual) verdict = 'pockej';
  const past = clean.filter((c) => c[0] < today);
  const cheaper = past.filter((c) => (verdict === 'pockej' ? c[1] < current : c[1] <= current)).length;
  return { id, verdict, usual, low: Math.round(low), lowDay, high: Math.round(hi), known, window: past.length, cheaper, save: Math.max(0, Math.round(usual - current)) };
}

// homepage: also at most 25 % above the window's lowest (a reseller-only price can sit under a usual price that is itself inflated)
/** Recomputes price_stats for every live product; returns the ids worth buying today (largest saving first). */
export async function rebuildPriceStats(db: D1Database, day: string): Promise<{ rows: number; kup: number; pockej: number; stock: number; buy: Array<{ id: number; c: number; usual: number; save: number }> }> {
  // rebuilt whole every night, so the table is simply recreated (no migrations for new columns)
  await db.prepare('DROP TABLE IF EXISTS price_stats').run();
  await db.prepare(`CREATE TABLE price_stats (product_id INTEGER PRIMARY KEY, verdict TEXT NOT NULL, usual REAL NOT NULL, low REAL NOT NULL,
    low_day TEXT NOT NULL, high REAL NOT NULL, known_days INTEGER NOT NULL, window_days INTEGER NOT NULL, cheaper_days INTEGER NOT NULL, save REAL NOT NULL)`).run();
  const all = async <T>(sql: string) => (await db.prepare(sql).all<T>()).results;
  const live = `p.status = 'publish' AND p.offer_count > 0 AND p.min_price > 0`;
  const [prods, hist] = await Promise.all([
    all<{ id: number; price: number; name: string; title: string | null; c: number; card: number; na: number }>(`WITH RECURSIVE na(id) AS (SELECT id FROM categories WHERE slug = 'nealko' OR slug LIKE '%nealko%' UNION SELECT c.id FROM categories c JOIN na ON c.parent = na.id)
      SELECT p.id, p.min_price AS price, p.name, o.title, p.primary_cat AS c,
        (p.noindex = 0 AND p.in_stock = 1 AND p.image <> '') AS card,
        (p.primary_cat IN (SELECT id FROM na) OR p.name LIKE '%nealko%') AS na
      FROM products p LEFT JOIN offers o ON o.id = p.best_offer_id WHERE ${live}`),
    all<{ p: number; d: string; v: number }>(`SELECT h.product_id AS p, h.day AS d, h.min_price AS v FROM price_history h
      JOIN products p ON p.id = h.product_id WHERE ${live} ORDER BY h.product_id, h.day`),
  ]);
  const byP = new Map<number, Array<[string, number]>>();
  for (const r of hist) (byP.get(r.p) ?? byP.set(r.p, []).get(r.p)!).push([r.d, r.v]);
  const stats: PriceStat[] = [];
  const buy: Array<{ id: number; c: number; usual: number; save: number }> = [];
  let kup = 0, pockej = 0, stock = 0;
  for (const p of prods) {
    if (p.card && !p.na) stock++;
    const s = priceStat(p.id, day, p.price, byP.get(p.id) ?? [], p.name, p.title ?? '');
    if (!s) continue;
    stats.push(s);
    if (s.verdict === 'kup') { kup++; if (p.card && !p.na && s.save >= 0.1 * s.usual && p.price <= 1.25 * s.low) buy.push({ id: p.id, c: p.c, usual: s.usual, save: s.save }); }
    if (s.verdict === 'pockej') pockej++;
  }
  const stmts: D1PreparedStatement[] = [];
  for (let i = 0; i < stats.length; i += 10) {
    const part = stats.slice(i, i + 10);
    stmts.push(db.prepare(`INSERT INTO price_stats VALUES ${part.map(() => '(?,?,?,?,?,?,?,?,?,?)').join(',')}`)
      .bind(...part.flatMap((s) => [s.id, s.verdict, s.usual, s.low, s.lowDay, s.high, s.known, s.window, s.cheaper, s.save])));
  }
  for (let i = 0; i < stmts.length; i += 50) await db.batch(stmts.slice(i, i + 50));
  buy.sort((a, b) => b.save - a.save);
  return { rows: stats.length, kup, pockej, stock, buy };
}
