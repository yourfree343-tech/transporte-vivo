// Intermediario propio para Transporte Vivo (Vercel, plan gratuito).
// Lee los feeds de los operadores desde el servidor y los devuelve con permiso CORS.
// Solo admite dominios de la lista fija o que aparezcan en feeds.json de la propia app.
const FIXED = [/(^|\.)renfe\.com$/, /(^|\.)euskadi\.eus$/, /\.amazonaws\.com$/, /(^|\.)emtmalaga\.es$/,
  /(^|\.)optibus\.co$/, /\.supabase\.co$/, /(^|\.)bilbao\.eus$/, /(^|\.)ctb\.eus$/, /(^|\.)fgc\.cat$/, /(^|\.)crtm\.es$/, /(^|\.)opendatasoft\.com$/];
const FEEDS_URL = 'https://yourfree343-tech.github.io/transporte-vivo/feeds.json';
let dyn = { t: 0, hosts: new Set() };

async function feedHosts() {
  if (Date.now() - dyn.t < 10 * 60e3) return dyn.hosts;
  try {
    const r = await fetch(FEEDS_URL, { signal: AbortSignal.timeout(6000) });
    const list = await r.json(); const hosts = new Set();
    for (const f of list) for (const k of ['url', 'tripUpdates', 'alerts']) if (f[k]) { try { hosts.add(new URL(f[k]).hostname); } catch {} }
    dyn = { t: Date.now(), hosts };
  } catch { dyn.t = Date.now() - 9 * 60e3; }
  return dyn.hosts;
}

export default async function handler(req, res) {
  res.setHeader('Access-Control-Allow-Origin', '*');
  res.setHeader('Cache-Control', 'no-store, max-age=0');
  const target = req.query.url;
  let host;
  try { host = new URL(target).hostname; } catch { return res.status(400).send('falta ?url='); }
  if (!FIXED.some(r => r.test(host)) && !(await feedHosts()).has(host)) return res.status(403).send('host no permitido');
  try {
    const r = await fetch(target, { headers: { 'User-Agent': 'TransporteVivo/1.0' }, signal: AbortSignal.timeout(13000) });
    const buf = Buffer.from(await r.arrayBuffer());
    res.setHeader('Content-Type', r.headers.get('content-type') || 'application/octet-stream');
    res.setHeader('CDN-Cache-Control', 'no-store');
    res.setHeader('Vercel-CDN-Cache-Control', 'no-store');
    return res.status(r.status).send(buf);
  } catch (e) {
    return res.status(502).send('el operador no responde');
  }
}
