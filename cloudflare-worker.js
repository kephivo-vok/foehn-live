// Föhn live – Weiterleitung für Minutenwerte des Wetterrings (Cloudflare Worker, kostenlos)
//
// 1. Abruf  https://<name>.workers.dev/live
//    holt die aktuellen Werte aller Wetterring-Stationen bei der Meteobridge und gibt sie an die Seite weiter.
//    Die Meteobridge erlaubt Browsern keinen direkten Abruf; ausserdem bleiben so die Stationskennungen geheim.
//    Antworten werden 50 Sekunden zwischengespeichert: Egal wie viele Leute die Seite offen haben,
//    jede Station wird höchstens etwa einmal pro Minute abgefragt.
//
// 2. Zeitplan (Cron Trigger «*/10 * * * *»)
//    startet alle 10 Minuten den GitHub-Ablauf «Messdaten und Seite», weil GitHub seine eigenen
//    Zeitpläne oft nur etwa einmal pro Stunde ausführt.
//
// Geheime Variablen (Cloudflare: Worker > Settings > Variables and Secrets):
//   WR_TOKENS  gleicher Inhalt wie das GitHub-Secret: station=kennung,station=kennung,...
//   GH_TOKEN   GitHub-Zugangsschlüssel (fine-grained), nur für kephivo-vok/foehn-live, Recht «Actions: Read and write»

const REPO = 'kephivo-vok/foehn-live';
const WORKFLOW = 'daten.yml';
const TPL = '[epoch];[th0temp-act.1:--];[th0hum-act.0:--];[thb0seapress-act.1:--];[wind0avgwind-act.1:--];[wind0wind-act.1:--];[wind0dir-act.0:--];[wind0wind-max10.1:--]';
const CORS = { 'Access-Control-Allow-Origin': '*', 'Access-Control-Allow-Methods': 'GET, OPTIONS' };

function tokens(env) {
  const out = {};
  for (const part of String(env.WR_TOKENS || '').split(',')) {
    const i = part.indexOf('=');
    if (i < 0) continue;
    const id = part.slice(0, i).trim(), tok = part.slice(i + 1).trim();
    if (/^[a-z0-9-]+$/.test(id) && /^[0-9a-f]{32}$/i.test(tok)) out[id] = tok;
  }
  return out;
}

const num = x => { const v = parseFloat(x); return Number.isFinite(v) ? v : null; };

async function station(tok) {
  const url = `https://admin.meteobridge.com/${tok}/public/template.cgi?template=${encodeURIComponent(TPL)}`;
  const r = await fetch(url, { headers: { 'User-Agent': 'wetterring.li foehn-live' }, cf: { cacheTtl: 0 } });
  if (!r.ok) return { err: 'HTTP ' + r.status };
  const b = (await r.text()).trim();
  const c = b.split(';');
  if (c.length < 8 || !/^\d{9,}$/.test(c[0])) return { err: 'keine Werte' };
  // Wind in m/s wie in den gespeicherten Reihen
  return { t: +c[0] * 1000, T: num(c[1]), U: num(c[2]), Q: num(c[3]), FF: num(c[4]), FG: num(c[5]), DD: num(c[6]), FX: num(c[7]) };
}

async function live(env, ctx) {
  const cache = caches.default, key = new Request('https://cache.foehn-live/live');
  const hit = await cache.match(key);
  if (hit) return hit;
  const T = tokens(env), ids = Object.keys(T);
  const res = await Promise.all(ids.map(id => station(T[id]).catch(() => ({ err: 'nicht erreichbar' }))));
  const stations = {};
  ids.forEach((id, i) => { stations[id] = res[i]; });
  const resp = new Response(JSON.stringify({ stand: Date.now(), stations }), {
    headers: { 'Content-Type': 'application/json; charset=utf-8', 'Cache-Control': 'public, max-age=50', ...CORS },
  });
  ctx.waitUntil(cache.put(key, resp.clone()));
  return resp;
}

export default {
  async fetch(request, env, ctx) {
    if (request.method === 'OPTIONS') return new Response(null, { headers: CORS });
    const path = new URL(request.url).pathname;
    if (path === '/live') return live(env, ctx);
    return new Response('Föhn live – Weiterleitung. Minutenwerte unter /live', { headers: { 'Content-Type': 'text/plain; charset=utf-8', ...CORS } });
  },
  async scheduled(event, env, ctx) {
    if (!env.GH_TOKEN) return;
    const r = await fetch(`https://api.github.com/repos/${REPO}/actions/workflows/${WORKFLOW}/dispatches`, {
      method: 'POST',
      headers: { Authorization: `Bearer ${env.GH_TOKEN}`, Accept: 'application/vnd.github+json', 'User-Agent': 'foehn-live-worker', 'Content-Type': 'application/json' },
      body: JSON.stringify({ ref: 'main' }),
    });
    if (!r.ok) console.log('GitHub-Start fehlgeschlagen: HTTP ' + r.status);
  },
};
