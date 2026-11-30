#!/usr/bin/env python3
"""Genera los horarios del día (y la lista final de feeds) para Transporte Vivo.

Lee feeds.base.json, descubre los feeds del País Vasco (Open Data Euskadi),
descarga el GTFS estático de cada operador y escribe en <salida>/:
  feeds.json                         lista final que usa la web
  data/<feed>/meta.json              líneas y paradas
  data/<feed>/t/<n>.json             viajes de hoy: paradas y horas (por fragmentos)
  data/<feed>/s/<n>.json             salidas de hoy por parada (por fragmentos)
Uso: python3 tools/build_data.py <carpeta_salida>
"""
import csv, io, json, os, re, sys, zipfile, zlib, urllib.request
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

OUT = sys.argv[1] if len(sys.argv) > 1 else "_site"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TZ = ZoneInfo("Europe/Madrid")
UA = {"User-Agent": "TransporteVivo/1.0 (+github pages)"}
MAX_ZIP = 300 * 1024 * 1024
PALETTE = ["#0d9488", "#9333ea", "#c2410c", "#0369a1", "#be123c", "#4d7c0f", "#a16207", "#1d4ed8", "#db2777", "#047857"]

def get(url, timeout=300):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read(MAX_ZIP)

def log(*a): print(*a, flush=True)

# ---------- descubrimiento: Open Data Euskadi ----------
def walk_urls(obj, acc):
    if isinstance(obj, dict):
        for v in obj.values(): walk_urls(v, acc)
    elif isinstance(obj, list):
        for v in obj: walk_urls(v, acc)
    elif isinstance(obj, str) and obj.startswith("http"):
        acc.append(obj)
    return acc

def slug_from(url):
    m = re.search(r"/moveuskadi/([^/]+)/", url)
    return m.group(1).lower() if m else None

def discover_euskadi(existing_urls, base_feeds):
    found = []
    try:
        rt = walk_urls(json.loads(get("https://opendata.euskadi.eus/transport/moveuskadi/data-index-gtfs-rt.json", 60)), [])
    except Exception as e:
        log("Euskadi RT: sin índice:", e); return found
    try:
        full = walk_urls(json.loads(get("https://opendata.euskadi.eus/transport/moveuskadi/data-index.json", 60)), [])
    except Exception as e:
        log("Euskadi GTFS: sin índice:", e); full = []
    zips = {}
    for u in full:
        if u.lower().endswith(".zip") and "gtfs" in u.lower():
            s = slug_from(u)
            if s and s not in zips: zips[s] = u
    norm = lambda x: re.sub(r"[^a-z0-9]", "", x.lower())
    base_by = {norm(f["id"]): f for f in base_feeds}
    seen = {}
    for i, u in enumerate(sorted(set(rt))):
        low = u.lower()
        if not low.endswith(".pb") or "vehicle" not in low or u in existing_urls: continue
        s = slug_from(u) or f"euskadi{i}"
        if norm(s) in base_by:  # ya lo tenemos: solo le añadimos los horarios
            b = base_by[norm(s)]
            if not b.get("gtfs") and zips.get(s): b["gtfs"] = zips[s]
            continue
        seen[s] = seen.get(s, 0) + 1
        fid = f"eus-{s}" if seen[s] == 1 else f"eus-{s}-{seen[s]}"
        name = s.replace("_", " ").replace("-", " ").title()
        if seen[s] > 1:
            extra = re.sub(r"(gtfsrt_|_?vehicle_?positions?|\.pb)", "", u.rsplit("/", 1)[-1], flags=re.I).replace(s, "").strip("_- ")
            name += f" {extra.replace('_', ' ').title() or seen[s]}"
        typ = "tren" if "euskotren" in s or "renfe" in s else "tranvia" if "tran" in s else "metro" if "metro" in s else "bus"
        found.append({"id": fid, "name": f"{name} (Euskadi)", "type": typ, "color": PALETTE[len(found) % len(PALETTE)],
                      "format": "pb", "url": u, "gtfs": zips.get(s) if seen[s] == 1 else None,
                      "shareTimetable": f"eus-{s}" if seen[s] > 1 else None, "interval": 30, "auto": True})
    log(f"Euskadi: {len(found)} feeds nuevos")
    return found

# ---------- descubrimiento: FGC (Opendatasoft) ----------
FGC = "https://dadesobertes.fgc.cat/api/explore/v2.1/catalog/datasets/"
def ods_files(dataset):
    urls = []
    for path in ("/attachments", "/records?limit=20", "/exports/json?limit=20"):
        try: urls += walk_urls(json.loads(get(FGC + dataset + path, 60)), [])
        except Exception as e: log(f"FGC {dataset}{path}: {e}")
    return urls

def discover_fgc(feed):
    urls = ods_files("vehicle-positions-gtfs_realtime")
    pb = [u for u in urls if re.search(r"(\.pb|/files/|download)", u, re.I)]
    if pb: feed["url"] = pb[0]
    g = [u for u in ods_files("gtfs") + ods_files("google_transit") if u.lower().endswith(".zip") or "/files/" in u]
    if g and not feed.get("gtfs"): feed["gtfs"] = g[0]
    log(f"FGC: tiempo real {'sí' if feed.get('url') else 'no'} · horarios {'sí' if feed.get('gtfs') else 'no'}")

# ---------- descubrimiento: catálogo Mobility Database (solo España, sin registro) ----------
CATALOG = "https://files.mobilitydatabase.org/feeds_v2.csv"
SKIP_PROVIDERS = re.compile(r"renfe|r[ée]gion occitanie|consorcio regional de transportes de madrid crtm (commuter|light rail|intercity|madrid city)|empresa municipal de transportes de madrid", re.I)
def fold(x):
    import unicodedata
    return "".join(c for c in unicodedata.normalize("NFD", x or "") if unicodedata.category(c) != "Mn").lower()
def slug(x): return re.sub(r"[^a-z0-9]+", "-", fold(x)).strip("-")[:40]
def short_name(provider):
    p = re.sub(r"\s*\(.*?\)", "", provider or "").strip()
    p = re.sub(r"\s+(S\.?A\.?U?\.?|S\.L\.?)$", "", p).strip()
    return p[:48]

NICE = {"tld-4324": "EMT Palma", "mdb-795": "EMT València", "mdb-2141": "TIB Mallorca", "tld-767": "Guaguas Municipales (Las Palmas de G.C.)",
        "mdb-787": "TITSA Tenerife", "mdb-892": "AMB Barcelona (bus)", "mdb-2926": "Autobusos interurbans de Catalunya", "mdb-1870": "Bus interurbano Comunitat Valenciana",
        "tld-4890": "Rober Granada", "mdb-1003": "TRAM Barcelona (Baix Llobregat)", "mdb-1004": "TRAM Barcelona (Besòs)", "mdb-1039": "TRAM Alicante",
        "mdb-3645": "iryo", "mdb-3522": "Los Reginas (ferry Santander)", "mdb-3081": "Reus Transport", "mdb-1316": "La Burundesa", "mdb-3508": "ArroyoBus (Valladolid)",
        "mdb-3648": "Laguna de Duero (bus)", "mdb-3640": "Zaratán (bus)", "mdb-3181": "Río Shopping Bus (Valladolid)", "mdb-3455": "RíoBUS"}

def discover_catalog(existing):
    try: rows = list(csv.DictReader(io.StringIO(get(CATALOG, 120).decode("utf-8"))))
    except Exception as e: log("Catálogo:", e); return []
    es = [r for r in rows if r.get("location.country_code") == "ES" and r.get("status") == "active" and (r.get("urls.authentication_type") or "0") == "0"]
    rt = {}
    for r in es:
        if r.get("data_type") == "gtfs_rt" and r.get("static_reference"):
            for ref in r["static_reference"].split("|"):
                d = rt.setdefault(ref.strip(), {})
                for et in (r.get("entity_type") or "").split("|"):
                    d[et.strip()] = r.get("urls.direct_download")
    base_names = [fold(re.sub(r"\(.*?\)", "", f.get("name", ""))) for f in existing]
    names = list(base_names)
    urls = {f.get("gtfs") for f in existing} | {f.get("url") for f in existing}
    out = []
    for r in es:
        if r.get("data_type") != "gtfs": continue
        prov, url = r.get("provider") or "", r.get("urls.direct_download") or ""
        if not url or url in urls or SKIP_PROVIDERS.search(prov): continue
        stop = {"empresa", "municipal", "de", "del", "transportes", "transports", "consorcio", "la", "el", "area", "s.a", "sa", "sl", "autobuses", "autobusos", "urbanos", "urbans", "transporte", "interurbanos", "interurbans", "intercity", "generalitat", "regional", "bus", "tren", "metro"}
        sig = [w for w in re.findall(r"[a-z0-9]+", fold(short_name(prov))) if w not in stop]
        key = sig[0] if sig else ""
        if len(key) > 3 and any(re.search(r"\b" + re.escape(key) + r"\b", n) for n in base_names): continue   # ya lo tenemos (p. ej. Bizkaibus de Euskadi)
        frt = rt.get(r["id"], {})
        if frt.get("vp") and frt["vp"] in urls: continue
        muni = r.get("location.municipality") or ""
        nice = NICE.get(r["id"]) or (short_name(prov) + (f" ({muni})" if muni and fold(muni) not in fold(prov) and len(short_name(prov).split()) <= 3 else ""))
        f = {"id": "mdb-" + slug(nice), "name": nice,
             "type": "auto", "color": PALETTE[len(out) % len(PALETTE)], "format": "pb" if frt.get("vp") else "none", "gtfs": url, "source": r["id"], "lazy": True}
        if frt.get("vp"): f["url"] = frt["vp"]; f["interval"] = 30
        if frt.get("tu"): f["tripUpdates"] = frt["tu"]
        if frt.get("sa"): f["alerts"] = frt["sa"]
        if any(x["id"] == f["id"] for x in out): f["id"] += "-" + r["id"].split("-")[-1]
        out.append(f); names.append(fold(f["name"]))
    # posiciones en directo cuyo horario no es abierto (p. ej. AUCORSA Córdoba)
    statics = {r["id"] for r in es if r.get("data_type") == "gtfs"}
    for ref, d in rt.items():
        if ref in statics or not d.get("vp") or d["vp"] in urls or not d["vp"].startswith("http") or "#" in d["vp"]: continue
        r = next((x for x in es if x.get("urls.direct_download") == d["vp"]), None)
        if not r or SKIP_PROVIDERS.search(r.get("provider") or ""): continue
        if any(f.get("url") == d["vp"] for f in out): continue
        if any(fold(short_name(r["provider"])).split(" ")[0] in n for n in base_names): continue
        muni = r.get("location.municipality") or ""
        nm = {"mdb-3625": "AUCORSA Córdoba"}.get(r["id"]) or (short_name(r["provider"]) + (f" ({muni})" if muni else ""))
        out.append({"id": "mdb-" + slug(nm), "name": nm, "type": "bus",
                    "color": PALETTE[len(out) % len(PALETTE)], "format": "pb", "url": d["vp"], "tripUpdates": d.get("tu"), "alerts": d.get("sa"), "interval": 30})
    log(f"Catálogo: {len(out)} operadores nuevos de España")
    return out

# ---------- GTFS ----------
def clean(x):
    # nombres de Renfe con relleno interno: "Guadalajara        -Chamartín" -> "Guadalajara - Chamartín"
    x = re.sub(r"\s{2,}-\s*", " - ", x or "")
    x = re.sub(r"\s+", " ", x).strip()
    # nombres en MAYÚSCULAS (Metro de Madrid): "PLAZA DE CASTILLA" -> "Plaza de Castilla"
    if len(x) > 3 and x.upper() == x and re.search(r"[A-ZÁÉÍÓÚÑ]{3}", x):
        small = {"de", "del", "la", "las", "el", "los", "y", "e", "a", "en"}
        w = [p.capitalize() if i == 0 or p.lower() not in small else p.lower() for i, p in enumerate(x.lower().split(" "))]
        x = " ".join(w)
        x = re.sub(r"\b(T\d|Ii|Iii|Iv)\b", lambda m: m.group(1).upper(), x)
        x = re.sub(r"([-(/])(\w)", lambda m: m.group(1) + m.group(2).upper(), x)
    return x

def secs(t):
    try:
        h, m, s = t.strip().split(":"); return int(h) * 3600 + int(m) * 60 + int(s)
    except Exception: return None

def read_csv(z, name):
    names = {n.split("/")[-1].lower(): n for n in z.namelist()}
    if name not in names: return
    with z.open(names[name]) as f:
        for row in csv.DictReader(io.TextIOWrapper(f, encoding="utf-8-sig", errors="replace")):
            # Renfe rellena los campos con espacios: se limpian claves y valores
            yield {(k or "").strip(): (v.strip() if isinstance(v, str) else v) for k, v in row.items()}

def active_services(z, day):
    ymd, wd = day.strftime("%Y%m%d"), ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"][day.weekday()]
    act = set()
    for r in read_csv(z, "calendar.txt"):
        if r.get("start_date", "0") <= ymd <= r.get("end_date", "99999999") and r.get(wd) == "1": act.add(r["service_id"])
    for r in read_csv(z, "calendar_dates.txt"):
        if r.get("date") == ymd:
            (act.add if r.get("exception_type") == "1" else act.discard)(r["service_id"])
    return act

def bucket(key, n): return zlib.crc32(key.encode()) % max(n, 1)

SEARCH = []

def build_feed(feed, outdir):
    raw = get(feed["gtfs"])
    z = zipfile.ZipFile(io.BytesIO(raw))
    today = datetime.now(TZ).date()
    services = active_services(z, today)
    stale = None
    if not services and feed.get("allowStale"):
        wd = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"][today.weekday()]
        ends = []
        for r in read_csv(z, "calendar.txt"):
            if r.get(wd) == "1": services.add(r["service_id"]); ends.append(r.get("end_date", ""))
        stale = max(ends) if ends else "?"
        log(f"  {feed['id']}: calendario caducado ({stale}); se usa el patrón de los {wd}")
    routes = {}
    for r in read_csv(z, "routes.txt"):
        col = (r.get("route_color") or "").strip()
        routes[r["route_id"]] = [clean(r.get("route_short_name", "")), clean(r.get("route_long_name", "")),
                                 ("#" + col) if re.fullmatch(r"[0-9A-Fa-f]{6}", col) else None, r.get("route_type", "")]
    trips = {}
    for r in read_csv(z, "trips.txt"):
        if r.get("service_id") in services:
            trips[r["trip_id"]] = [r.get("route_id"), clean(r.get("trip_headsign", "")), r.get("trip_short_name", "").strip()]
    stoptimes = {}
    for r in read_csv(z, "stop_times.txt"):
        tid = r.get("trip_id")
        if tid not in trips: continue
        t = secs(r.get("departure_time") or r.get("arrival_time") or "")
        if t is None: continue
        stoptimes.setdefault(tid, []).append((int(r.get("stop_sequence") or 0), r["stop_id"], t))
    # horarios por frecuencia (metro): "un tren cada X min entre A y B" → un viaje por cada paso
    headway = {}
    freqs = [] if feed.get("stopsOnly") else list(read_csv(z, "frequencies.txt"))
    if freqs:
        templates = set()
        for r in freqs:
            tid = r.get("trip_id")
            if tid not in stoptimes: continue
            st0 = sorted(stoptimes[tid]); t0 = st0[0][2]
            a, b, h = secs(r.get("start_time", "")), secs(r.get("end_time", "")), int(float(r.get("headway_secs") or 0))
            if a is None or b is None or h <= 0: continue
            templates.add(tid)
            for start in range(a, b, h):
                nid = f"{tid}@{start}"
                stoptimes[nid] = [(q, sid, t - t0 + start) for q, sid, t in st0]
                trips[nid] = list(trips[tid]); headway[nid] = h
        for tid in templates: stoptimes.pop(tid, None)
        log(f"  {feed['id']}: frecuencias expandidas → {len(headway)} viajes")
    used = set()
    for tid, lst in stoptimes.items():
        lst.sort(); used.update(s for _, s, _ in lst)
    stops = {}
    for r in read_csv(z, "stops.txt"):
        if r["stop_id"] in used:
            try: stops[r["stop_id"]] = [clean(r.get("stop_name", "")), round(float(r["stop_lat"]), 5), round(float(r["stop_lon"]), 5)]
            except Exception: pass
    total = sum(len(v) for v in stoptimes.values())
    n = 0 if feed.get("stopsOnly") else max(1, -(-total // 15000))
    tsh = [dict() for _ in range(max(n, 1))]; ssh = [dict() for _ in range(max(n, 1))]
    for tid, lst in ([] if feed.get("stopsOnly") else stoptimes.items()):
        rid, head, short = trips[tid]
        if not head and lst: head = stops.get(lst[-1][1], [""])[0]
        rec = [rid, head, short, [[s, t] for _, s, t in lst]] + ([headway[tid]] if tid in headway else [])
        tsh[bucket(tid, n)][tid] = rec
        # alias por número de tren (p. ej. "#23526") para cuando el tiempo real usa otro id de viaje
        num = short or (re.findall(r"\d{4,6}", tid) or [None])[0]
        if num: tsh[bucket("#" + num, n)].setdefault("#" + num, tid)
        for i, (_, s, t) in enumerate(lst):
            if i == len(lst) - 1: continue  # última parada: no es una salida
            ssh[bucket(s, n)].setdefault(s, []).append([t, tid, rid, head] + ([headway[tid]] if tid in headway else []))
    for d in ssh:
        for v in d.values(): v.sort()
    base = os.path.join(outdir, "data", feed["id"])
    os.makedirs(os.path.join(base, "t"), exist_ok=True)
    os.makedirs(base, exist_ok=True); os.makedirs(os.path.join(base, "s"), exist_ok=True)
    used_routes = {k: v for k, v in routes.items() if any(t[0] == k for t in trips.values())}
    # trazado de cada línea: el viaje con más paradas, con su shape si existe
    best = {}
    for tid, lst in stoptimes.items():
        rid = trips[tid][0]
        if rid not in best or len(lst) > len(stoptimes[best[rid]]): best[rid] = tid
    shape_of = {}
    if best:
        want = set(best.values())
        for r in read_csv(z, "trips.txt"):
            if r.get("trip_id") in want and r.get("shape_id"): shape_of[r["trip_id"]] = r["shape_id"]
    shapes = {}
    if shape_of:
        need = set(shape_of.values())
        for r in read_csv(z, "shapes.txt"):
            sid = r.get("shape_id")
            if sid in need:
                try: shapes.setdefault(sid, []).append((int(float(r.get("shape_pt_sequence") or 0)), float(r["shape_pt_lat"]), float(r["shape_pt_lon"])))
                except Exception: pass
    lines = {}
    for rid, tid in best.items():
        pts = None
        sh = shapes.get(shape_of.get(tid))
        if sh and len(sh) > 1:
            sh.sort(); step = max(1, len(sh) // 200); pts = [[round(a, 5), round(b, 5)] for _, a, b in sh[::step]] + [[round(sh[-1][1], 5), round(sh[-1][2], 5)]]
        else:
            pts = [stops[sid][1:] for _, sid, _ in stoptimes[tid] if sid in stops]
        if len(pts) > 1: lines[rid] = pts
    os.makedirs(os.path.join(outdir, "data", feed["id"]), exist_ok=True)
    dump(os.path.join(outdir, "data", feed["id"], "lines.json"), lines)
    dump(os.path.join(base, "meta.json"), {"date": today.isoformat(), "buckets": n, "routes": used_routes, "stops": stops})
    for i in range(n if n else 0):
        dump(os.path.join(base, "t", f"{i}.json"), tsh[i]); dump(os.path.join(base, "s", f"{i}.json"), ssh[i])
    if feed.get("type") == "auto":
        import collections
        cnt = collections.Counter(str(used_routes[k][3]) for k in used_routes)
        top = cnt.most_common(1)[0][0] if cnt else "3"
        feed["type"] = {"0": "tranvia", "1": "metro", "2": "tren", "3": "bus", "4": "ferry", "5": "tranvia", "7": "tren", "11": "bus", "12": "tren"}.get(top) or ("tren" if top.startswith("1") else "bus")
    lats = [v[1] for v in stops.values()]; lons = [v[2] for v in stops.values()]
    for sid, v in stops.items(): SEARCH.append([v[0], feed["id"], sid, v[1], v[2]])
    info = {"date": today.isoformat(), "trips": len(stoptimes), "stops": len(stops), "buckets": n, "lines": len(lines)}
    if feed.get("stopsOnly"): info["stopsOnly"] = True
    if lats: info["bbox"] = [round(min(lats), 3), round(min(lons), 3), round(max(lats), 3), round(max(lons), 3)]
    info["kb"] = round(sum(os.path.getsize(os.path.join(dp, fn)) for dp, _, fns in os.walk(base) for fn in fns) / 1024)
    if stale: info["stale"] = stale
    return info

def dump(path, obj):
    with open(path, "w", encoding="utf-8") as f: json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))

def main():
    base = json.load(open(os.path.join(ROOT, "feeds.base.json"), encoding="utf-8"))
    feeds = [f for f in base if f.get("enabled", True)]
    for f in feeds:
        if f.get("discover") == "fgc":
            try: discover_fgc(f)
            except Exception as e: log("FGC:", e)
    feeds += discover_euskadi({f.get("url") for f in feeds}, feeds)
    feeds += discover_catalog(feeds)
    os.makedirs(OUT, exist_ok=True)
    for f in feeds:
        if not f.get("gtfs"): continue
        try:
            info = build_feed(f, OUT); f["timetable"] = info
            log(f"✓ {f['id']}: {info['trips']} viajes hoy, {info['stops']} paradas")
        except Exception as e:
            log(f"✗ {f['id']}: {e}")
    by_id = {f["id"]: f for f in feeds}
    for f in feeds:
        src = by_id.get(f.get("shareTimetable") or "")
        if src and src.get("timetable"): f["timetable"] = dict(src["timetable"], source=src["id"])
        f.pop("shareTimetable", None)
    for f in feeds: f.pop("gtfs", None); f.pop("discover", None)
    feeds = [f for f in feeds if f.get("url") or f.get("timetable")]
    for f in feeds:
        if f.get("type") == "auto": f["type"] = "bus"
    dump(os.path.join(OUT, "feeds.json"), feeds)
    # índice ligero para buscar paradas de toda España sin cargar cada red
    os.makedirs(os.path.join(OUT, "data"), exist_ok=True)
    dump(os.path.join(OUT, "data", "search.json"), SEARCH)
    log(f"índice de búsqueda: {len(SEARCH)} paradas, {os.path.getsize(os.path.join(OUT, 'data', 'search.json')) // 1024} KB")
    log(f"feeds.json con {len(feeds)} operadores")
    try:
        m = json.load(open(os.path.join(OUT, "data", "renfe-cercanias", "meta.json"), encoding="utf-8"))
        log(f"control: Cercanías tiene {len(m['routes'])} líneas en el horario")
    except Exception: pass

if __name__ == "__main__":
    main()
