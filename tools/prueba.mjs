// Prueba completa en un iPhone simulado contra la web recién generada (o URL en $WEB)
import { webkit, devices } from 'playwright';
const WEB = process.env.WEB || 'http://localhost:8080/';
const b = await webkit.launch(); const ctx = await b.newContext({ ...devices['iPhone 13'], serviceWorkers: 'block', timezoneId: 'Europe/Madrid', locale: 'es-ES' }); const pg = await ctx.newPage();
let bad = 0; const ck = (ok, t, x = '') => { if (!ok) bad++; console.log(ok ? 'OK  ' : 'MAL ', t, x); };
pg.on('pageerror', e => { if (!/access control/.test(e.message)) ck(false, 'ERROR JS', e.message); });
let kb = 0; pg.on('response', async r => { if (r.url().startsWith(WEB)) kb += (await r.body().catch(() => '')).length / 1024; });
await pg.goto(WEB, { waitUntil: 'load' }); await pg.waitForTimeout(20000);
const st = await pg.evaluate(() => ({ feeds: feeds.size, vivos: vehicles.size, ver: $('ver').innerText, metas: [...feeds.keys()].filter(k => TT.stopsOf(k)).length, malos: [...feeds.values()].filter(f => f.status.ok === false).map(f => f.id + ': ' + f.status.error), porRed: Object.fromEntries([...feeds.values()].map(f => [f.id, countFor(f.id)]).filter(x => x[1])) }));
console.log(JSON.stringify(st), 'KB sin comprimir', Math.round(kb)); ck(st.feeds > 80, 'operadores', st.feeds); ck(st.vivos > 300, 'vehículos', st.vivos);
await pg.screenshot({ path: 'c1-inicio.jpg', type: 'jpeg', quality: 45, scale: 'css' });
const buscar = async (q, re) => { await pg.tap('#q'); await pg.fill('#q', q); await pg.waitForTimeout(q === 'Garena' ? 6000 : 700); const t = await pg.evaluate(() => $('results').innerText); ck(re.test(t), 'buscar ' + q, JSON.stringify(t.slice(0, 160))); };
await buscar('Garena', /La Garena/); await pg.screenshot({ path: 'c2-buscar.jpg', type: 'jpeg', quality: 45, scale: 'css' });
await buscar('plaza cataluña', /TMB|Catalunya/i); await buscar('Zocodover', /Zocodover/i); await buscar('Sagrada Familia', /Sagrada/i); await buscar('c2', /C2/);
console.log('ms por tecla', await pg.evaluate(() => { const t = performance.now(); for (let i = 0; i < 5; i++) doSearch(); return Math.round((performance.now() - t) / 5); }));
await pg.evaluate(() => { q.value = ''; doSearch(); q.blur(); document.body.classList.remove('searching'); });
const parada = async (fid, re, shot) => {
  const n = await pg.evaluate(async ([fid, re]) => { const md = await TT.ensure(fid); if (!md) return null; const sid = Object.keys(md.stops).find(k => new RegExp(re, 'i').test(md.stops[k][0])); if (!sid) return ''; selectStation(fid, sid, true); return md.stops[sid][0]; }, [fid, re]);
  await pg.waitForTimeout(9000); const t = await pg.evaluate(() => $('detail').innerText.replace(/\n+/g, ' | ')); ck(n && /\d\d:\d\d/.test(t), `parada ${fid} ${n}`, t.slice(0, 260)); if (shot) await pg.screenshot({ path: shot, type: 'jpeg', quality: 45, scale: 'css' });
};
await parada('metro-madrid', 'plaza de castilla', 'c3-metro.jpg'); await parada('emt-madrid', '^cibeles'); await parada('tmb-metro', 'sagrada', 'c4-bcn.jpg'); await parada('mdb-bus-urbano-de-toledo', 'zocodover');
await parada('mdb-tussam-sevilla', 'prado'); await parada('mdb-guaguas-municipales-las-palmas-de-g-c', 'teatro'); await parada('mdb-titsa-tenerife', 'intercambiador'); await parada('mdb-alsa', 'estaci');
for (const c of ['4_12', '4_1', '6_72', '8_06002']) console.log('directo CRTM', c, await pg.evaluate(async c => { const t = performance.now(); const r = await fetch('https://transporte-vivo.vercel.app/api/proxy?url=' + encodeURIComponent(`https://www.crtm.es/widgets/api/GetStopsTimes.php?codStop=${c}&type=1&orderBy=2&stopTimesByIti=3`)).then(async r => r.status + ' ' + (await r.text()).slice(0, 160)).catch(e => String(e)); return Math.round(performance.now() - t) + ' ms ' + r; }, c));
console.log('hora península / Canarias', await pg.evaluate(() => [fmtT(nowSec('metro-madrid')), fmtT(nowSec('mdb-guaguas-municipales-las-palmas-de-g-c'))].join(' / ')));
const viaje = async (a, z, la, lo, max, shot) => {
  const t0 = Date.now(); await pg.evaluate(([a, z, la, lo]) => { Planner.state.from = Planner.state.to = null; map.setView([la, lo], 12, { animate: false }); Planner.setFrom(a); Planner.setTo(z); return 0; }, [a, z, la, lo]);
  await pg.waitForFunction(() => $('detail').querySelector('.it') || /No encuentro/.test($('detail').innerText), null, { timeout: 90000 }).catch(() => {});
  const r = await pg.evaluate(() => [$('detail').innerText.replace(/\n+/g, ' ').slice(0, 330), Planner.state.from?.name, Planner.state.to?.name]); const m = r[0].match(/→ \d\d:\d\d (?:(\d+) h )?(\d+) min/);
  const d = m ? (+m[1] || 0) * 60 + +m[2] : null; ck(d && d <= max, `trayecto ${a} → ${z}: ${d} min, calculado en ${Math.round((Date.now() - t0) / 1000)} s`, JSON.stringify(r)); if (shot) await pg.screenshot({ path: shot, type: 'jpeg', quality: 45, scale: 'css' });
};
await viaje('Sol', 'Leganés', 40.42, -3.7, 60, 'c5-ruta.jpg'); await viaje('La Garena', 'Tribunal', 40.48, -3.39, 100); await viaje('Plaza de Castilla', 'Atocha', 40.42, -3.7, 60);
await viaje('Sagrada Família', 'Aeroport T1', 41.39, 2.16, 120); await viaje('Toledo', 'Sol', 39.86, -4.02, 200); await viaje('Prado de San Sebastián', 'Santa Justa', 37.38, -5.98, 60); await viaje('Xàtiva', 'Universitat Politècnica', 39.2, -0.45, 130);
await pg.evaluate(() => { select(null); map.setView([41.3874, 2.17], 13, { animate: false }); SHEET.set('peek'); }); await pg.waitForTimeout(8000); await pg.screenshot({ path: 'c6-mapa-bcn.jpg', type: 'jpeg', quality: 45, scale: 'css' });
await pg.evaluate(() => { SHEET.set('full'); $('body').scrollTop = 330; }); await pg.waitForTimeout(1200); await pg.screenshot({ path: 'c7-operadores.jpg', type: 'jpeg', quality: 45, scale: 'css' });
await pg.evaluate(() => { $('theme').click(); SHEET.set('peek'); map.setView([40.42, -3.7], 12, { animate: false }); }); await pg.waitForTimeout(5000); await pg.screenshot({ path: 'c8-noche.jpg', type: 'jpeg', quality: 45, scale: 'css' });
console.log(bad ? `FALLOS: ${bad}` : 'TODO BIEN'); 
import { readFileSync, readdirSync } from 'node:fs';
if (process.env.CAPTURAS) for (const f of readdirSync('.').filter(x => /^c\d.*jpg$/.test(x))) { const t = readFileSync(f).toString('base64'); for (let i = 0; i < t.length; i += 4000) console.log(`IMG ${f} ${t.slice(i, i + 4000)}`); }
await b.close();
