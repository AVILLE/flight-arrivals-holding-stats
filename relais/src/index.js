// Relais du direct : garde la clé adsb.lol, espace les requêtes et mémorise le dernier relevé de chaque terrain.
//   GET  /dernier/SBGR              dernier relevé enregistré (public)
//   GET  /meteo/SBGR                METAR et TAF (public, gardé 3 min)
//   GET  /zone/SBGR?lat=&lon=&r=    avions autour du terrain (code requis)
//   GET  /trace/e48abc              trajectoire du jour d'un avion (code requis)
//   PUT  /dernier/SBGR              enregistre un relevé (code requis)
//   GET  /etat                      vérifie le code, donne l'usage de la clé
import {DurableObject} from 'cloudflare:workers';

// La clé gratuite autorise 20 requêtes / 30 s, 120 / min, 300 / h, 1 000 / jour, et peut être révoquée après
// des refus répétés. On reste en dessous, en laissant de quoi lancer aussi le Direct depuis GitHub.
const WINDOWS = [[30, 16], [60, 60], [3600, 230], [86400, 850]];
const MAX_BODY = 1_500_000;

export class Garde extends DurableObject {
  constructor(ctx, env) {
    super(ctx, env);
    this.bad = new Map();
    ctx.blockConcurrencyWhile(async () => {
      this.sent = (await ctx.storage.get('sent')) || [];
      this.until = (await ctx.storage.get('until')) || 0;
      this.strikes = (await ctx.storage.get('strikes')) || 0;
      this.probe = 0;
    });
  }

  // Autorise une requête, ou dit combien de secondes attendre.
  async take() {
    const now = Date.now() / 1000;
    if (this.until > now) return {wait: Math.ceil(this.until - now), refus: true};
    // Après un refus, une seule requête d'essai à la fois tant que l'API n'a pas répondu normalement.
    if (this.strikes && now - this.probe < 30) return {wait: 30, refus: true};
    this.sent = this.sent.filter(t => now - t < 86400);
    let wait = 0;
    for (const [span, most] of WINDOWS) {
      const t = this.sent.at(-most);
      if (t !== undefined && now - t < span) wait = Math.max(wait, span - (now - t));
    }
    if (wait) return {wait: Math.ceil(wait)};
    if (this.strikes) this.probe = now;
    this.sent.push(now);
    await this.ctx.storage.put('sent', this.sent);
    return {wait: 0};
  }

  // Refus de l'API malgré tout : plus rien ne part avant la fin du délai demandé, doublé à chaque nouveau refus.
  async refused(seconds) {
    const now = Date.now() / 1000;
    if (this.until <= now) {  // sinon : requêtes parties ensemble, un seul refus compté
      this.strikes++;
      this.until = now + Math.min(86400, Math.max(30, seconds || 60) * 2 ** (this.strikes - 1));
      await this.ctx.storage.put({until: this.until, strikes: this.strikes});
    }
    return Math.ceil(this.until - now);
  }

  async accepted() {
    if (!this.strikes || this.until > Date.now() / 1000) return;
    this.strikes = 0;
    await this.ctx.storage.put('strikes', 0);
  }

  // adsb.fi : une requête par seconde au plus ; après un échec, on s'en passe 5 min.
  second() {
    if (Date.now() < (this.fiAt || 0)) return false;
    this.fiAt = Date.now() + 1500;
    return true;
  }
  secondFailed() {
    this.fiAt = Date.now() + 300e3;
  }

  usage() {
    const now = Date.now() / 1000, n = s => this.sent.filter(t => now - t < s).length;
    return {heure: [n(3600), 230], jour: [n(86400), 850]};
  }

  // Au plus 10 codes faux par heure et par adresse.
  locked(ip) {
    const l = (this.bad.get(ip) || []).filter(t => Date.now() - t < 3600e3);
    l.length ? this.bad.set(ip, l) : this.bad.delete(ip);
    return l.length >= 10;
  }
  wrong(ip) {
    this.bad.set(ip, [...(this.bad.get(ip) || []), Date.now()]);
  }

  async last(icao) {
    return (await this.ctx.storage.get('r:' + icao)) || null;
  }
  async keep(icao, body) {
    await this.ctx.storage.put('r:' + icao, body);
  }
}

async function same(a, b) {
  const h = async s => new Uint8Array(await crypto.subtle.digest('SHA-256', new TextEncoder().encode(s)));
  const [x, y] = [await h(a), await h(b)];
  return x.reduce((d, v, i) => d | v ^ y[i], 0) === 0;
}

const reply = (data, status = 200, more = {}) => new Response(typeof data === 'string' ? data : JSON.stringify(data),
  {status, headers: {'content-type': 'application/json; charset=utf-8', 'cache-control': 'no-store', ...more}});

async function upstream(env, garde, path) {
  const {wait, refus} = await garde.take();
  if (wait) return reply({error: refus ? 'refus' : 'cadence', wait}, 429);
  let r;
  try {
    r = await fetch((env.API || 'https://api.adsb.lol') + path, {
      headers: {'x-api-key': env.ADSBLOL_KEY, 'user-agent': 'prepa-vol-relais/1.0'}, signal: AbortSignal.timeout(25000)});
  } catch {
    return reply({error: 'adsb.lol ne répond pas'}, 502);
  }
  if (r.status === 429) return reply({error: 'refus', wait: await garde.refused(+r.headers.get('retry-after'))}, 429);
  if (r.status === 401 || r.status === 403) return reply({error: 'Clé adsb.lol refusée : vérifiez le secret ADSBLOL_KEY'}, 502);
  if (r.status < 500) await garde.accepted();
  if (r.status === 404) return reply('null');
  if (!r.ok) return reply({error: `adsb.lol : erreur ${r.status}`}, 502);
  return new Response(r.body, {headers: {'content-type': 'application/json', 'cache-control': 'no-store'}});
}

// Second réseau, pour les terrains mal captés par adsb.lol. Usage personnel, source citée dans la page.
async function second(env, garde, lat, lon, r) {
  if (!(await garde.second())) return null;
  try {
    const x = await fetch(`${env.API2 || 'https://opendata.adsb.fi/api'}/v3/lat/${lat.toFixed(4)}/lon/${lon.toFixed(4)}/dist/${Math.round(r)}`,
      {headers: {'user-agent': 'prepa-vol-relais/1.0'}, signal: AbortSignal.timeout(8000)});
    if (!x.ok) throw x.status;
    return (await x.json()).ac || [];
  } catch {
    await garde.secondFailed();
    return null;
  }
}

// Réunit les deux réseaux sans doublon : un avion = un identifiant OACI, et un seul par indicatif.
// Vu des deux côtés, on garde la position la plus récente ; `src: 'fi'` marque ceux qu'adsb.lol ne voit pas.
export function merge(first, extra) {
  const age = a => a.seen_pos ?? 1e9, call = a => (a.flight || '').trim(), out = new Map(first.map(a => [a.hex, a]));
  const calls = new Map(first.filter(a => a.lat != null && age(a) <= 60 && call(a)).map(a => [call(a), a.hex]));
  for (const b of extra) {
    if (b.lat == null) continue;
    const a = out.get(b.hex);
    if (a) {
      if (a.lat == null || age(b) + 2 < age(a)) out.set(b.hex, {...a, ...b, flight: call(b) ? b.flight : a.flight});
    } else if (!b.hex.startsWith('~') && !calls.has(call(b))) {
      out.set(b.hex, {...b, src: 'fi'});
      if (call(b)) calls.set(call(b), b.hex);
    }
  }
  return [...out.values()];
}

async function weather(env, icao, ctx) {
  const key = new Request(`https://cache.relais/meteo/${icao}`), hit = await caches.default.match(key);
  if (hit) return new Response(hit.body, hit);
  const api = env.METEO || 'https://aviationweather.gov/api/data/';
  const ask = async q => {
    try {
      const r = await fetch(api + q, {headers: {'user-agent': 'prepa-vol-relais/1.0'}, signal: AbortSignal.timeout(12000)});
      return r.status === 200 ? JSON.parse(await r.text() || '[]') : r.status === 204 ? [] : null;
    } catch {
      return null;
    }
  };
  const [m, t] = await Promise.all([ask(`metar?ids=${icao}&format=json&hours=13`), ask(`taf?ids=${icao}&format=json`)]);
  const out = reply({metar: (m || []).map(x => [x.obsTime, x.rawOb]).sort((a, b) => a[0] - b[0]),
    taf: (t || []).map(x => [Math.floor(Date.parse(x.issueTime) / 1000), x.rawTAF]).sort((a, b) => a[0] - b[0])});
  if (m && t) {
    out.headers.set('cache-control', 'public, max-age=180');
    ctx.waitUntil(caches.default.put(key, out.clone()));
  }
  return out;
}

async function route(req, env, ctx) {
  const url = new URL(req.url), [, what, arg = ''] = url.pathname.split('/');
  const garde = env.GARDE.get(env.GARDE.idFromName('unique'));
  const icao = /^[A-Z0-9]{3,4}$/.test(arg) ? arg : null;
  if (req.method === 'GET' && what === 'dernier' && icao) return reply((await garde.last(icao)) || 'null');
  if (req.method === 'GET' && what === 'meteo' && icao) return weather(env, icao, ctx);
  if (!['zone', 'trace', 'dernier', 'etat'].includes(what)) return reply({error: 'Adresse inconnue'}, 404);

  if (!env.CODE || !env.ADSBLOL_KEY) return reply({error: 'Relais incomplet : ajoutez les secrets CODE et ADSBLOL_KEY'}, 503);
  const ip = req.headers.get('cf-connecting-ip') || '?';
  if (await garde.locked(ip)) return reply({error: 'Trop de codes faux, réessayez dans une heure'}, 403);
  if (!(await same(req.headers.get('x-code') || '', env.CODE))) {
    if (req.headers.get('x-code')) await garde.wrong(ip);
    return reply({error: 'code'}, 401);
  }

  if (req.method === 'GET' && what === 'etat') return reply(await garde.usage());
  if (req.method === 'GET' && what === 'zone' && icao) {
    const [lat, lon, r] = ['lat', 'lon', 'r'].map(k => parseFloat(url.searchParams.get(k)));
    if (!(Math.abs(lat) <= 90 && Math.abs(lon) <= 180 && r > 0 && r <= 250)) return reply({error: 'Zone invalide'}, 400);
    const [main, extra] = await Promise.all([upstream(env, garde, `/v2/point/${lat.toFixed(4)}/${lon.toFixed(4)}/${Math.round(r)}`),
      r <= 100 ? second(env, garde, lat, lon, r) : null]);
    if (!main.ok || !extra) return main;
    const d = (await main.json()) || {}, ac = merge(d.ac || [], extra);
    return reply({...d, ac, fi: ac.filter(a => a.src).length});
  }
  if (req.method === 'GET' && what === 'trace' && /^[0-9a-f]{6}$/.test(arg)) return upstream(env, garde, `/1/trace/full/${arg}`);
  if (req.method === 'PUT' && what === 'dernier' && icao) {
    const body = await req.text();
    let d;
    try { d = JSON.parse(body); } catch { d = null; }
    if (body.length > MAX_BODY || !d || d.icao !== icao || !Array.isArray(d.f) || !(Math.abs(d.t1 - Date.now() / 1000) < 900)) return reply({error: 'Relevé invalide'}, 400);
    await garde.keep(icao, body);
    return reply({ok: true});
  }
  return reply({error: 'Demande invalide'}, 400);
}

export default {
  async fetch(req, env, ctx) {
    const from = req.headers.get('origin'), ok = from === env.ORIGINE || (env.TEST && from);
    const cors = ok ? {'access-control-allow-origin': from, 'vary': 'origin'} : {'vary': 'origin'};
    if (req.method === 'OPTIONS') {
      return new Response(null, {status: 204, headers: {...cors, 'access-control-allow-methods': 'GET, PUT',
        'access-control-allow-headers': 'x-code, content-type', 'access-control-max-age': '86400'}});
    }
    let res;
    try {
      res = await route(req, env, ctx);
    } catch (e) {
      console.error(e);
      res = reply({error: 'Erreur du relais'}, 500);
    }
    res = new Response(res.body, res);
    for (const [k, v] of Object.entries(cors)) res.headers.set(k, v);
    return res;
  },
};
