// Cost-report analysis and charts, shared by the Costs page and the dashboard deck.
// Pure functions: they turn the parsed report tables into numbers and HTML/SVG strings.
const Cost = (() => {
const esc = s => String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split(" ");
const MON = MONTHS.map(m => m[0].toUpperCase() + m.slice(1));
const DOW = /^(mon|tue|wed|thu|fri|sat|sun)[a-z]*\.?,?\s/i;
function parseDay(c) {
  c = String(c || "").trim();
  let m = c.match(/^(\d{4})-(\d{2})-(\d{2})/); if (m) return { d: new Date(+m[1], +m[2] - 1, +m[3]), label: MON[+m[2] - 1] + " " + +m[3] };
  m = c.replace(DOW, "").match(/^([A-Za-z]{3})[a-z]*\.?\s+(\d{1,2})(?:,?\s+(\d{4}))?$/);
  if (m && MONTHS.includes(m[1].toLowerCase())) return { d: null, label: m[1].slice(0, 1).toUpperCase() + m[1].slice(1, 3).toLowerCase() + " " + +m[2] };
  m = c.replace(DOW, "").match(/^(\d{1,2})\s+([A-Za-z]{3})[a-z]*\.?(?:\s+\d{4})?$/);
  if (m && MONTHS.includes(m[2].toLowerCase())) return { d: null, label: m[2].slice(0, 1).toUpperCase() + m[2].slice(1, 3).toLowerCase() + " " + +m[1] };
  m = c.match(/^(\d{1,2})[\/.-](\d{1,2})(?:[\/.-](\d{2,4}))?$/); if (m) return { d: null, label: m[1] + "/" + m[2] };
  if (/^(mon|tue|wed|thu|fri|sat|sun)[a-z]*$/i.test(c)) return { d: null, label: c.slice(0, 3) };
  return null;
}
const isDelta = h => /%|change|diff|delta|growth|vs\.?\s|versus|increase|prev|trend|wow|mom/i.test(h || "");
const isCostHead = h => /cost|amount|spend|usd|\$|charge|total|price|bill/i.test(h || "");
const isTotalRow = l => /^\s*(grand\s+)?total\b|^\s*sum\b|^\s*all (services|accounts)\b/i.test(l || "");
function currency(t) {
  const s = [...t.headers, ...t.rows.slice(0, 6).flat()].join(" ");
  const m = s.match(/[$€£¥]/); if (m) return m[0];
  return /USD/i.test(s) ? "$" : "";
}
function fmt(v, cur, compact) {
  const a = Math.abs(v), s = a >= 1e6 && compact ? (a / 1e6).toFixed(1) + "M" : a >= 1e4 && compact ? (a / 1e3).toFixed(1) + "K"
    : a.toLocaleString(undefined, { minimumFractionDigits: a < 100 && a % 1 ? 2 : 0, maximumFractionDigits: a < 100 ? 2 : 0 });
  return (v < 0 ? "-" : "") + cur + s;
}
function analyse(t) {
  const n = t.rows.length, w = t.headers.length;
  const numCols = [];
  for (let j = 0; j < w; j++) { const k = t.nums.filter(r => r[j] != null).length; if (k >= Math.max(1, n * 0.6)) numCols.push(j); }
  const labelCol = [...Array(w).keys()].find(j => !numCols.includes(j)) ?? 0;
  const valCols = numCols.filter(j => j !== labelCol);
  const out = { t, cur: currency(t), labelCol, valCols, kind: "plain", rows: [], total: null };
  if (!valCols.length) return out;
  const dateHeads = valCols.filter(j => parseDay(t.headers[j]));
  const dateRows = t.rows.filter(r => parseDay(r[labelCol])).length;
  const pctCol = j => /%/.test(t.headers[j] || "") || t.rows.filter(r => /%\s*$/.test(r[j] || "")).length > n / 2;
  const money = valCols.filter(j => !isDelta(t.headers[j]) && !pctCol(j));
  const delta = valCols.find(j => isDelta(t.headers[j]) || pctCol(j));
  const sumAbs = j => t.nums.reduce((s, r, i) => s + (isTotalRow(t.rows[i][labelCol]) ? 0 : Math.abs(r[j] || 0)), 0);
  const val = money.find(j => isCostHead(t.headers[j])) ?? money.sort((a, b) => sumAbs(b) - sumAbs(a))[0] ?? valCols[0];
  out.val = val; out.delta = delta;
  const rows = [];
  t.rows.forEach((r, i) => { const o = { label: r[labelCol] || "(blank)", v: t.nums[i][val], d: delta != null ? t.nums[i][delta] : null, i };
    if (isTotalRow(o.label)) out.total = o; else if (o.v != null) rows.push(o); });
  out.rows = rows;
  if (dateHeads.length >= 3) { out.kind = "matrix"; out.dateCols = dateHeads; }
  else if (dateRows >= Math.max(2, n * 0.6)) out.kind = "series";
  else if (rows.length) out.kind = "ranking";
  return out;
}
function summarise(items) {   // KPI tiles + plain-words lines from every table
  const k = [], say = []; let cur = "";
  for (const a of items) { cur = cur || a.cur; }
  const main = items.find(a => a.kind === "ranking" && a.rows.length > 1) || items.find(a => a.kind === "series") || items.find(a => a.kind === "matrix");
  const ser = items.find(a => a.kind === "series");
  const mx = items.find(a => a.kind === "matrix");
  if (main || ser || mx) {
    const base = main && main.kind !== "matrix" ? main : (ser || main);
    const rows = base.kind === "matrix" ? null : base.rows;
    const total = base.total?.v ?? (rows ? rows.reduce((s, r) => s + r.v, 0) : null);
    if (total != null) { k.push(["Total in this report", fmt(total, cur), base.total ? "from the report's own total row" : "added up from the table", "var(--cy)"]); say.push(`The report adds up to <b>${esc(fmt(total, cur))}</b>.`); }
    if (base.kind === "ranking" && rows.length) { const top = [...rows].sort((a, b) => b.v - a.v)[0], tot = rows.reduce((s, r) => s + r.v, 0) || 1;
      k.push(["Biggest cost", esc(top.label), `${fmt(top.v, cur)} · ${(top.v / tot * 100).toFixed(0)}% of the total`, "var(--mg)"]);
      say.push(`<b>${esc(top.label)}</b> costs the most: ${esc(fmt(top.v, cur))}, ${(top.v / tot * 100).toFixed(0)}% of the total.`);
      const top3 = [...rows].sort((a, b) => b.v - a.v).slice(0, 3); if (rows.length > 3) say.push(`The top 3 (${top3.map(r => esc(r.label)).join(", ")}) make up ${(top3.reduce((s, r) => s + r.v, 0) / tot * 100).toFixed(0)}% of the cost.`);
      const up = rows.filter(r => r.d != null && r.d > 0).sort((a, b) => b.d - a.d)[0], dn = rows.filter(r => r.d != null && r.d < 0).sort((a, b) => a.d - b.d)[0];
      if (up) { k.push(["Biggest increase", esc(up.label), `+${up.d}% against the earlier period`, "var(--red)"]); say.push(`<b>${esc(up.label)}</b> went up the most (+${up.d}%). Worth a look.`); }
      if (dn) say.push(`${esc(dn.label)} came down the most (${dn.d}%).`);
    }
  }
  if (ser && ser.rows.length) { const r = ser.rows, tot = r.reduce((s, x) => s + x.v, 0), avg = tot / r.length, hi = [...r].sort((a, b) => b.v - a.v)[0];
    k.push(["Average per day", fmt(avg, cur), `over ${r.length} days`, "var(--lime)"]); k.push(["Highest day", esc(parseDay(hi.label)?.label || hi.label), fmt(hi.v, cur), "var(--amb)"]);
    say.push(`The busiest day was <b>${esc(parseDay(hi.label)?.label || hi.label)}</b> at ${esc(fmt(hi.v, cur))}, against an average of ${esc(fmt(avg, cur))}.`);
    const half = Math.floor(r.length / 2); if (half >= 2) { const a = r.slice(0, half).reduce((s, x) => s + x.v, 0) / half, b = r.slice(-half).reduce((s, x) => s + x.v, 0) / half;
      if (a > 0) { const ch = (b - a) / a * 100; say.push(Math.abs(ch) < 3 ? "Daily cost is steady." : `Daily cost is ${ch > 0 ? "rising" : "falling"}: the last ${half} days average ${Math.abs(ch).toFixed(0)}% ${ch > 0 ? "more" : "less"} than the first ${half}.`); } } }
  if (mx) { const cols = mx.dateCols, sums = cols.map(j => mx.rows.reduce((s, r) => s + (mx.t.nums[r.i][j] || 0), 0)), hi = sums.indexOf(Math.max(...sums));
    if (!ser) { k.push(["Average per day", fmt(sums.reduce((a, b) => a + b, 0) / sums.length, cur), `over ${sums.length} days`, "var(--lime)"]);
      k.push(["Highest day", esc(parseDay(mx.t.headers[cols[hi]])?.label || mx.t.headers[cols[hi]]), fmt(sums[hi], cur), "var(--amb)"]); } }
  return { k: k.slice(0, 5), say };
}

// ============================================================ charts (strings)
const COL = { cy: "#1be7ff", mg: "#ff2bd6", amb: "#ffb020", lime: "#7dff6a", red: "#ff3b5c" };
function colChart(points, cur, hiIdx, aria) {          // points: [{label, v}]
  const W = 760, Hh = 270, L = 12, R = 12, T = 28, B = 40, n = points.length, bw = (W - L - R) / n, mxv = Math.max(...points.map(p => p.v), 1);
  const avg = points.reduce((s, p) => s + p.v, 0) / n, y = v => T + (Hh - T - B) * (1 - v / mxv), step = Math.ceil(n / 16);
  let s = `<svg viewBox="0 0 ${W} ${Hh}" role="img" aria-label="${esc(aria || "Cost per day")}"><defs><linearGradient id="gb" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="${COL.cy}"/><stop offset="1" stop-color="${COL.cy}" stop-opacity=".25"/></linearGradient>
    <linearGradient id="gm" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="${COL.mg}"/><stop offset="1" stop-color="${COL.mg}" stop-opacity=".25"/></linearGradient></defs>`;
  for (let g = 0; g <= 4; g++) { const v = mxv * g / 4, yy = y(v); s += `<line x1="${L}" x2="${W - R}" y1="${yy}" y2="${yy}" stroke="#1be7ff22"/>` + (g ? `<text x="${L + 2}" y="${yy - 3}" fill-opacity=".6">${esc(fmt(v, cur, true))}</text>` : ""); }
  points.forEach((p, i) => { const x = L + i * bw + bw * .14, w = bw * .72, yy = y(p.v);
    s += `<rect x="${x}" y="${yy}" width="${w}" height="${Math.max(1, Hh - B - yy)}" fill="url(#${i === hiIdx ? "gm" : "gb"})" stroke="${i === hiIdx ? COL.mg : COL.cy}" stroke-width="1"><title>${esc(p.label)}: ${esc(fmt(p.v, cur))}</title></rect>`;
    if (n <= 16) s += `<text x="${x + w / 2}" y="${yy - 5}" text-anchor="middle" style="fill:#e9fdff">${esc(fmt(p.v, cur, true))}</text>`;
    if (i % step === 0) s += `<text x="${x + w / 2}" y="${Hh - B + 16}" text-anchor="middle">${esc(p.label)}</text>`; });
  s += `<line x1="${L}" x2="${W - R}" y1="${y(avg)}" y2="${y(avg)}" stroke="${COL.amb}" stroke-dasharray="6 4"/><text x="${W - R}" y="${y(avg) - 5}" text-anchor="end" style="fill:${COL.amb}">average ${esc(fmt(avg, cur, true))}</text></svg>`;
  return s;
}
function spark(vs, color) {
  const W = 150, Hh = 26, mx = Math.max(...vs, 1), mn = Math.min(...vs, 0), n = vs.length;
  const pts = vs.map((v, i) => `${(i / Math.max(1, n - 1) * (W - 4) + 2).toFixed(1)},${(Hh - 3 - (v - mn) / ((mx - mn) || 1) * (Hh - 6)).toFixed(1)}`).join(" ");
  return `<svg viewBox="0 0 ${W} ${Hh}"><polyline points="${pts}" fill="none" stroke="${color || COL.cy}" stroke-width="1.6"/></svg>`;
}
function hBars(rows, cur, limit) {
  const sorted = [...rows].sort((a, b) => b.v - a.v), tot = sorted.reduce((s, r) => s + Math.max(0, r.v), 0) || 1;
  let show = sorted.slice(0, limit); const rest = sorted.slice(limit);
  if (rest.length) show.push({ label: `${rest.length} other${rest.length > 1 ? "s" : ""}`, v: rest.reduce((s, r) => s + r.v, 0), d: null, other: true });
  const mx = Math.max(...show.map(r => r.v), 1);
  return show.map(r => `<div class="hb"><div class="lbl" title="${esc(r.label)}">${esc(r.label)}</div>
      <div class="trk"><i style="width:${Math.max(0.5, r.v / mx * 100)}%${r.other ? ";background:#6b7f95" : ""}"></i></div>
      <div class="val">${esc(fmt(r.v, cur))} <small>${(Math.max(0, r.v) / tot * 100).toFixed(0)}%</small>${r.d != null ? `<span class="chip ${r.d > 0 ? "up" : r.d < 0 ? "down" : ""}" title="Change against the earlier period">${r.d > 0 ? "▲ +" : r.d < 0 ? "▼ " : ""}${r.d}%</span>` : ""}</div></div>`).join("");
}
function sectionFor(a, idx) {
  const t = a.t, vh = t.headers[a.val] || "Amount", lh = t.headers[a.labelCol] || "Item";
  let body = "", title = `${vh} by ${lh}`;
  if (a.kind === "series") {
    const pts = a.rows.map(r => ({ label: parseDay(r.label)?.label || r.label, v: r.v })); const hi = pts.reduce((b, p, i) => p.v > pts[b].v ? i : b, 0);
    title = `${vh} per day`; body = `<div class="chart">${colChart(pts, a.cur, hi)}</div>`;
  } else if (a.kind === "matrix") {
    const cols = a.dateCols, pts = cols.map(j => ({ label: parseDay(t.headers[j])?.label || t.headers[j], v: a.rows.reduce((s, r) => s + (t.nums[r.i][j] || 0), 0) }));
    const hi = pts.reduce((b, p, i) => p.v > pts[b].v ? i : b, 0), mxv = Math.max(...a.rows.map(r => cols.reduce((s, j) => s + (t.nums[r.i][j] || 0), 0)), 1);
    title = `${lh} per day`;
    body = `<div class="chart">${colChart(pts, a.cur, hi)}</div><table class="mx"><tr><th>${esc(lh)}</th><th>Trend</th><th>Total</th></tr>` + [...a.rows].map(r => ({ r, vs: cols.map(j => t.nums[r.i][j] || 0) }))
      .sort((x, y) => y.vs.reduce((s, v) => s + v, 0) - x.vs.reduce((s, v) => s + v, 0)).slice(0, 15).map(({ r, vs }) => `<tr><td>${esc(r.label)}</td><td>${spark(vs)}</td><td>${esc(fmt(vs.reduce((s, v) => s + v, 0), a.cur))}</td></tr>`).join("") + "</table>";
  } else if (a.kind === "ranking") {
    body = hBars(a.rows, a.cur, 12);
  } else return "";
  const raw = `<details><summary>Show the original table</summary><div class="raw"><table><tr>${t.headers.map(h => `<th>${esc(h)}</th>`).join("")}</tr>${t.rows.map(r => `<tr>${r.map(c => `<td>${esc(c)}</td>`).join("")}</tr>`).join("")}</table></div></details>`;
  return `<div class="tcard sect"><div class="thead"><b>${esc(title)}</b> <span class="mut">(${a.rows.length} ${a.rows.length === 1 ? "row" : "rows"})</span></div><div class="tbody">${body}${raw}</div></div>`;
}

// ============================================================ who is going up or down
let NAMES = {};
const setNames = m => { NAMES = m || {}; };
const shown = l => { const id = (String(l).match(/\b\d{12}\b/) || [])[0]; return id && NAMES[id] && !String(l).includes(NAMES[id]) ? `${NAMES[id]} (${id})` : String(l); };
const avg = a => a.reduce((s, v) => s + v, 0) / (a.length || 1);
function entities(items) {
  // the table that best lists the accounts (or services): account-like heading first, then day-by-day tables, then rankings
  const score = a => (/account/i.test(a.t.headers[a.labelCol] || "") ? 100 : 0) + (a.kind === "matrix" ? 20 : 0) + (a.kind === "ranking" ? 10 : 0) + Math.min(a.rows.length, 9);
  const a = items.filter(x => (x.kind === "matrix" || x.kind === "ranking") && x.rows.length).sort((p, q) => score(q) - score(p))[0];
  if (a) {
    const ents = a.rows.map(r => { const vs = a.kind === "matrix" ? a.dateCols.map(j => a.t.nums[r.i][j] || 0) : null;
      return { label: r.label, shown: shown(r.label), total: vs ? vs.reduce((s, v) => s + v, 0) : r.v, series: vs, delta: r.d }; });
    return { what: a.t.headers[a.labelCol] || "Item", cur: a.cur, ents, totalRow: a.kind === "ranking" ? a.total?.v ?? null : null,
      days: a.kind === "matrix" ? a.dateCols.map(j => parseDay(a.t.headers[j])?.label || a.t.headers[j]) : null };
  }
  const s = items.find(x => x.kind === "series" && x.rows.length);
  if (s) { const vs = s.rows.map(r => r.v); return { what: "Usage", cur: s.cur, ents: [{ label: "All usage", shown: "All usage", total: vs.reduce((p, v) => p + v, 0), series: vs, delta: null }], totalRow: null,
      days: s.rows.map(r => parseDay(r.label)?.label || r.label) }; }
  return null;
}
function movers(items, prevItems) {
  const cur = entities(items); if (!cur) return null;
  const prev = prevItems ? entities(prevItems) : null;
  const pm = new Map((prev?.ents || []).map(e => [e.label.toLowerCase(), e.total]));
  const list = cur.ents.map(e => {
    let before = null, src = "";
    if (e.delta != null && e.delta > -100) { before = e.total / (1 + e.delta / 100); src = "the report's own comparison"; }
    else if (pm.get(e.label.toLowerCase()) > 0) { before = pm.get(e.label.toLowerCase()); src = "the previous report"; }
    else if (e.series && e.series.length >= 4) { const h = Math.floor(e.series.length / 2), a = avg(e.series.slice(0, h)); if (a > 0) { before = a * e.series.length; src = "the start of the period"; } }
    const diff = before != null ? e.total - before : null, pct = before > 0 ? diff / before * 100 : null;
    const dir = before == null ? "unknown" : (pct != null && Math.abs(pct) < 3) || Math.abs(diff) < 0.5 ? "flat" : diff > 0 ? "up" : "down";
    return { ...e, before, diff, pct, dir, src };
  });
  list.sort((a, b) => Math.abs(b.diff ?? 0) - Math.abs(a.diff ?? 0));
  const known = list.filter(x => x.before != null), now = known.reduce((s, x) => s + x.total, 0), was = known.reduce((s, x) => s + x.before, 0);
  return { what: cur.what, cur: cur.cur, list, total: cur.totalRow ?? cur.ents.reduce((s, e) => s + e.total, 0),
    pct: was > 0 ? (now - was) / was * 100 : null, diff: known.length ? now - was : null, days: cur.days,
    sources: [...new Set(known.map(x => x.src))] };
}
function accountsHtml(m, hist) {
  if (!m) return "";
  // weekly points per account from the reports kept so far (oldest first)
  const hents = (hist || []).map(r => { try { return entities(r.tables.map(analyse)); } catch (e) { return null; } });
  const weekly = label => hents.map(e => e?.ents.find(x => x.label.toLowerCase() === label.toLowerCase())?.total ?? null).filter(v => v != null);
  const cnt = d => m.list.filter(x => x.dir === d).length, mx = Math.max(...m.list.map(x => Math.abs(x.diff ?? 0)), 1);
  const badge = x => x.dir === "up" ? `<span class="bdg up">▲ Up</span>` : x.dir === "down" ? `<span class="bdg down">▼ Down</span>` : x.dir === "flat" ? `<span class="bdg flat">→ Steady</span>` : `<span class="bdg unk" title="No earlier figure to compare with yet">? New</span>`;
  const rows = m.list.map(x => { const w = weekly(x.label), col = x.dir === "up" ? COL.red : x.dir === "down" ? COL.lime : COL.cy;
    return `<tr data-dir="${x.dir}"><td class="al" title="${esc(x.shown)}">${esc(x.shown)}</td><td>${badge(x)}</td>
      <td class="chg ${x.dir}">${x.diff == null ? "-" : `${x.diff > 0 ? "+" : "-"}${esc(fmt(Math.abs(x.diff), m.cur))}<small>${x.pct != null ? (x.pct > 0 ? "+" : "") + x.pct.toFixed(0) + "%" : "new"}</small>`}
        ${x.diff == null ? "" : `<div class="dbar"><i style="width:${Math.max(2, Math.abs(x.diff) / mx * 100)}%"></i></div>`}</td>
      <td>${esc(fmt(x.total, m.cur))}</td><td>${x.series ? spark(x.series, col) : ""}</td><td>${w.length > 1 ? spark(w, col) : '<span class="mut">-</span>'}</td></tr>`; }).join("");
  const b = (k, l, n) => `<button data-acf="${k}" class="${k === "all" ? "on" : ""}">${l} <span class="mut">${n}</span></button>`;
  return `<div class="tcard sect" id="accts"><div class="thead"><b>Accounts: is the cost going up or down?</b> <span class="mut">(${m.list.length} ${esc(m.what.toLowerCase())}s${m.sources.length ? " · compared with " + m.sources.map(esc).join(" and ") : ""})</span>
    <span class="sp afilt">${b("all", "All", m.list.length)}${b("up", "▲ Going up", cnt("up"))}${b("down", "▼ Going down", cnt("down"))}${b("flat", "→ Steady", cnt("flat"))}</span></div>
    <div class="tbody"><table class="acct"><tr><th class="al">${esc(m.what)}</th><th>Direction</th><th>Change</th><th>This period</th><th>Daily trend</th><th>Weekly trend</th></tr>${rows}</table>
    <div class="mut" style="font-size:12px;margin-top:6px">Sorted by the size of the change. Steady means within 3%. The weekly trend needs two or more reports.</div></div></div>`;
}
function moverSentences(m) {
  if (!m) return [];
  const say = [], up = m.list.filter(x => x.dir === "up"), down = m.list.filter(x => x.dir === "down"), c = m.cur;
  if (m.pct != null) say.push(Math.abs(m.pct) < 3 ? "Overall cost is steady compared with the earlier period." : `Overall cost is <b>${m.pct > 0 ? "up" : "down"} ${Math.abs(m.pct).toFixed(0)}%</b> (${m.diff > 0 ? "+" : "-"}${esc(fmt(Math.abs(m.diff), c))}).`);
  if (up.length) say.push(`Going up: ${up.slice(0, 3).map(x => `<b>${esc(x.shown)}</b> (+${esc(fmt(x.diff, c))}${x.pct != null ? ", +" + x.pct.toFixed(0) + "%" : ""})`).join(", ")}.`);
  if (down.length) say.push(`Going down: ${down.slice(0, 3).map(x => `<b>${esc(x.shown)}</b> (-${esc(fmt(Math.abs(x.diff), c))}${x.pct != null ? ", " + x.pct.toFixed(0) + "%" : ""})`).join(", ")}.`);
  return say;
}
// ============================================================ trend over the reports received so far
function historyHtml(hist) {   // hist: reports, oldest first
  if (!hist || hist.length < 2) return `<div class="tcard sect"><div class="thead"><b>Trend over the weeks</b></div><div class="tbody mut" style="font-size:13px">${hist?.length || 0} report${hist?.length === 1 ? "" : "s"} kept so far. The week-by-week trend appears once a second report email has been loaded; each new email adds one point.</div></div>`;
  const ents = hist.map(r => entities(r.tables.map(analyse)));
  const cur = ents.find(e => e)?.cur || "", labels = hist.map(r => { const d = new Date((r.received || r.saved) * 1000); return d.toLocaleDateString([], { month: "short", day: "numeric" }); });
  const totals = ents.map(e => e ? (e.totalRow ?? e.ents.reduce((s, x) => s + x.total, 0)) : 0);
  const last = ents[ents.length - 1]; if (!last) return "";
  const top = [...last.ents].sort((a, b) => b.total - a.total).slice(0, 6), palette = [COL.cy, COL.mg, COL.amb, COL.lime, COL.red, "#8b5cf6"];
  const series = top.map(t => ({ name: t.shown || t.label, vs: ents.map(e => e?.ents.find(x => x.label.toLowerCase() === t.label.toLowerCase())?.total ?? null) }));
  const W = 760, Hh = 250, L = 52, R = 14, T = 16, B = 30, mx = Math.max(1, ...series.flatMap(s => s.vs.filter(v => v != null))), n = hist.length;
  const x = i => L + (n === 1 ? 0 : i / (n - 1) * (W - L - R)), y = v => T + (Hh - T - B) * (1 - v / mx);
  let svg = `<svg viewBox="0 0 ${W} ${Hh}" role="img" aria-label="Cost per ${esc(last.what.toLowerCase())} across reports">`;
  for (let g = 0; g <= 4; g++) { const v = mx * g / 4; svg += `<line x1="${L}" x2="${W - R}" y1="${y(v)}" y2="${y(v)}" stroke="#1be7ff22"/><text x="${L - 6}" y="${y(v) + 4}" text-anchor="end">${esc(fmt(v, cur, true))}</text>`; }
  labels.forEach((l, i) => { svg += `<text x="${x(i)}" y="${Hh - 8}" text-anchor="middle">${esc(l)}</text>`; });
  series.forEach((s, k) => { const pts = s.vs.map((v, i) => v == null ? null : [x(i), y(v)]).filter(Boolean);
    svg += `<polyline points="${pts.map(p => p.join(",")).join(" ")}" fill="none" stroke="${palette[k]}" stroke-width="2"/>` + pts.map((p, i) => `<circle cx="${p[0]}" cy="${p[1]}" r="3" fill="${palette[k]}"><title>${esc(s.name)}</title></circle>`).join(""); });
  svg += "</svg>";
  const legend = series.map((s, k) => { const v = s.vs.filter(q => q != null), f = v[0], l = v[v.length - 1], up = v.length > 1 && l > f * 1.03, dn = v.length > 1 && l < f * 0.97;
    return `<span class="lg"><i style="background:${palette[k]}"></i>${esc(s.name)} <b style="color:${up ? "var(--red)" : dn ? "var(--lime)" : "inherit"}">${up ? "▲" : dn ? "▼" : "→"}</b></span>`; }).join("");
  const bars = colChart(totals.map((v, i) => ({ label: labels[i], v })), cur, totals.indexOf(Math.max(...totals)), "Total per report");
  return `<div class="tcard sect"><div class="thead"><b>Trend over the weeks</b> <span class="mut">(${hist.length} reports)</span></div><div class="tbody">
    <h4 style="margin:0 0 4px;font-size:13px">Total per report</h4><div class="chart">${bars}</div>
    <h4 style="margin:14px 0 4px;font-size:13px">Biggest ${esc(last.what.toLowerCase())}s, report by report</h4><div class="chart">${svg}</div><div class="legend">${legend}</div></div></div>`;
}
// ============================================================ one number for the dashboard deck
function headline(report, prevReport) {
  if (!report?.tables?.length) return null;
  const items = report.tables.map(analyse), m = movers(items, prevReport ? prevReport.tables.map(analyse) : null);
  if (!m) return null;
  const up = m.list.filter(x => x.dir === "up")[0];
  const when = report.received || report.saved, ageDays = when ? Math.floor((Date.now() / 1000 - when) / 86400) : 0;
  return { total: m.total, cur: m.cur, pct: m.pct, diff: m.diff, topUp: up ? { label: up.shown, diff: up.diff } : null, ageDays,
    title: report.title, when, level: ageDays > 10 ? "warn" : m.pct == null ? "" : m.pct > 10 ? "bad" : m.pct > 3 ? "warn" : "ok" };
}
function renderReport(r, hist, prev) {
  const items = (r.tables || []).map(analyse), sm = summarise(items), mv = movers(items, prev ? prev.tables.map(analyse) : null);
  const say = [...moverSentences(mv), ...sm.say.filter(x => !/^The report adds up/.test(x) || !mv)];
  const charts = items.map(sectionFor).join("");
  return (sm.k.length ? `<div class="kpis">${sm.k.map(([l, v, s, c]) => `<div style="--c:${c}"><i>${l}</i><b>${v}</b><span>${s}</span></div>`).join("")}</div>` : "")
    + (say.length ? `<ul class="plain">${say.map(x => `<li>${x}</li>`).join("")}</ul>` : "")
    + accountsHtml(mv, hist) + historyHtml(hist)
    + (charts || `<div class="tcard sect"><div class="tbody mut">No tables with numbers were found in this email, so there is nothing to chart. The text of the email is below.</div></div>`)
    + (r.text ? `<div class="tcard sect"><div class="thead"><b>Email text</b></div><div class="tbody"><details><summary>Show</summary><pre style="white-space:pre-wrap;font-size:12px">${esc(r.text)}</pre></details></div></div>` : "");
}
return { analyse, summarise, movers, entities, headline, renderReport, parseDay, fmt, esc, setNames };
})();
