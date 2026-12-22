#!/usr/bin/env python3
"""Genera los horarios del día (y la lista final de feeds) para Transporte Vivo.

Lee feeds.base.json, descubre los feeds del País Vasco (Open Data Euskadi),
descarga el GTFS estático de cada operador y escribe en <salida>/:
  feeds.json                         lista final que usa la web
  data/<feed>/meta.json              líneas, paradas y días disponibles
  data/<feed>/<día>/t/<n>.json       viajes de ese día: paradas y horas (por fragmentos)
  data/<feed>/<día>/s/<n>.json       salidas de ese día por parada (por fragmentos)
Se generan hoy y mañana: GitHub lanza la tarea nocturna con horas de retraso y así nunca falta el día en curso.
Uso: python3 tools/build_data.py <carpeta_salida>
"""
import collections, csv, hashlib, io, json, os, re, sys, tempfile, time, zipfile, zlib, urllib.error, urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

OUT = sys.argv[1] if len(sys.argv) > 1 else "_site"
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TZ = ZoneInfo("Europe/Madrid")
UA = {"User-Agent": "TransporteVivo/1.0 (+github pages)"}
MAX_ZIP = 300 * 1024 * 1024
PALETTE = ["#0d9488", "#9333ea", "#c2410c", "#0369a1", "#be123c", "#4d7c0f", "#a16207", "#1d4ed8", "#db2777", "#047857"]

def get(url, timeout=300):
    # fallos pasajeros (corte de red, 5xx): tres intentos
    for i in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=timeout) as r: return r.read(MAX_ZIP)
        except urllib.error.HTTPError as e:
            if e.code < 500 or i == 2: raise
        except Exception as e:
            if i == 2 or "CERTIFICATE" in str(e): raise
        time.sleep(4 * (i + 1))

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

# Copias que el catálogo aloja en abierto (sin registro) de datos del Punto de Acceso Nacional y de TMB
NICE_NAP = {"mdb-2680": "Funicular de Artxanda", "mdb-2712": "Samar (Guadalajara, Teruel y Madrid)", "mdb-2713": "AUCORSA Córdoba", "mdb-2714": "Bus urbano de Cáceres",
    "mdb-2718": "Autobuses La Unión", "mdb-2719": "Villavesa Pamplona", "mdb-2721": "Consorcios de Transporte de Andalucía", "mdb-2722": "Fred. Olsen (ferry Canarias)",
    "mdb-2723": "Bus urbano de Toledo", "mdb-2724": "Irunbus", "mdb-2726": "Lurraldebus Tolosaldea", "mdb-2729": "Tranvía de Murcia", "mdb-2730": "AUVASA Valladolid",
    "mdb-2731": "Lurraldebus Ekialdebus", "mdb-2732": "Lurraldebus Goierrialdea", "mdb-2736": "La Guipuzcoana", "mdb-2748": "Autobuses de Cantabria", "mdb-2749": "Bus de Sitges y Garraf",
    "mdb-2750": "Pujol (Costa Brava)", "mdb-2751": "Bus urbano de Girona", "mdb-2752": "Autocares Rías Baixas", "mdb-2753": "Autobusos de Lleida", "mdb-2754": "Moventis Casas (Maresme)",
    "mdb-2755": "Moventis Sarbus (Vallès)", "mdb-2756": "Euskotren bus", "mdb-2757": "Lurraldebus Buruntzaldea", "mdb-2758": "Bus urbano de Tolosa", "mdb-2760": "Bus de Lasarte",
    "mdb-2761": "Direxis Masats", "mdb-2762": "TUS Santander", "mdb-2763": "TIB Menorca", "mdb-2764": "Moventis Sarfa (Costa Brava)", "mdb-2765": "Bus urbano de Ciudad Real",
    "mdb-2767": "Bus urbano de A Coruña", "mdb-2768": "Bus urbano de Mataró", "mdb-2770": "TUSSAM Sevilla", "mdb-2771": "Bus urbano de Castelló", "mdb-2772": "Bus urbano de Ávila",
    "mdb-2773": "Bus urbano de Zaragoza", "mdb-2774": "Autocares Baraza", "mdb-2775": "Direxis TGO", "mdb-2776": "Pesa", "mdb-2777": "EMT Tarragona", "mdb-2778": "Autocares Rodil",
    "mdb-2779": "Autocorb", "mdb-2780": "Autocares Costa", "mdb-2781": "Metro de Sevilla", "mdb-2782": "EMT Palma (bus)", "mdb-2784": "Metro de Granada", "mdb-2785": "Ouigo",
    "mdb-2786": "Autocares Viagón", "mdb-2787": "Álvarez Viajeros", "mdb-2795": "Ancebus", "mdb-2797": "Bus de Ibiza", "mdb-2798": "Bus urbano de Fuengirola", "mdb-2801": "Tranvía de Zaragoza",
    "mdb-2804": "Bus urbano de Ourense", "mdb-2805": "Cots Alsina", "mdb-2806": "Eixbus", "mdb-2808": "La Veloz (Zaragoza-Belchite)", "mdb-2811": "Interbus Madrid-Ciudad Real",
    "mdb-2814": "Baleària (ferry)", "mdb-2815": "Bus de San Vicente del Raspeig", "mdb-2816": "Bus urbano de Segovia", "mdb-2818": "Bus urbano de Soria", "mdb-2819": "Bus urbano de Huesca",
    "mdb-2821": "Autobuses de Galicia (Xunta)", "mdb-2822": "Bus urbano de Alicante", "mdb-2823": "Bus urbano de Salamanca", "mdb-2824": "Alavabus", "mdb-2825": "ALSA",
    "mdb-2827": "Consorcio de Transportes de Asturias", "mdb-2828": "Bus urbano de Murcia"}
# aviones, o la suma de redes que ya están por separado
NAP_SKIP = {"mdb-2727", "mdb-2796", "mdb-2826", "mdb-2832", "mdb-2682", "mdb-2766"}
NAP_LAST = ["mdb-2773", "mdb-2827", "mdb-2721", "mdb-2821", "mdb-2825"]  # los que abarcan varias redes van al final: solo aportan lo que falte
item = lambda u: (re.search(r"items/([0-9a-f]{32})", u or "") or [None, re.sub(r"^https?://(www\.)?", "", u or "")])[1]

def discover_nap(rows, rt, urls):
    out = []
    es = [r for r in rows if r.get("location.country_code") == "ES" and r.get("data_type") == "gtfs" and r.get("status") in ("active", "inactive")
          and r.get("urls.authentication_type") in ("1", "2") and r.get("urls.latest") and r["id"] not in NAP_SKIP]
    es.sort(key=lambda r: NAP_LAST.index(r["id"]) if r["id"] in NAP_LAST else -1)
    for r in es:
        nm = NICE_NAP.get(r["id"]) or short_name(r.get("provider"))
        tmb = r["id"] == "mdb-2359"
        f = {"id": "mdb-" + slug(nm), "name": nm, "type": "auto", "color": PALETTE[len(out) % len(PALETTE)], "format": "none", "gtfs": r["urls.latest"],
             "source": r["id"], "lazy": True, "dedupe": True, "via": "TMB" if tmb else "Punto de Acceso Nacional", "version": (r.get("location.bounding_box.extracted_on") or "")[:10]}
        d = rt.get(r["id"], {})
        if d.get("vp") and d["vp"] not in urls: f.update(format="pb", url=d["vp"], interval=30)
        if f.get("url") or not d.get("vp"):
            if d.get("tu"): f["tripUpdates"] = d["tu"]
            if d.get("sa"): f["alerts"] = d["sa"]
        if tmb:
            out.append(dict(f, id="tmb-metro", name="Metro de Barcelona (TMB)", color="#dc0d0f", routeTypes=["1", "7"], dedupe=False))
            f.update(id="tmb-bus", name="Autobuses de Barcelona (TMB)", routeTypes=["3"], dedupe=False)
        out.append(f)
    return out

def discover_catalog(existing):
    try: rows = list(csv.DictReader(io.StringIO(get(CATALOG, 120).decode("utf-8"))))
    except Exception as e: log("Catálogo:", e); return []
    # copia de respaldo para cada fuente: si el operador no responde, se usa la última que guardó el catálogo
    copies = {item(r["urls.direct_download"]): r["urls.latest"] for r in rows if r.get("urls.latest") and r.get("urls.direct_download")}
    for f in existing:
        if f.get("gtfs") and copies.get(item(f["gtfs"])): f["mirror"] = copies[item(f["gtfs"])]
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
             "type": "auto", "color": PALETTE[len(out) % len(PALETTE)], "format": "pb" if frt.get("vp") else "none", "gtfs": url, "mirror": r.get("urls.latest") or None, "source": r["id"], "lazy": True}
        if frt.get("vp"): f["url"] = frt["vp"]; f["interval"] = 30
        if frt.get("tu"): f["tripUpdates"] = frt["tu"]
        if frt.get("sa"): f["alerts"] = frt["sa"]
        if any(x["id"] == f["id"] for x in out): f["id"] += "-" + r["id"].split("-")[-1]
        out.append(f); names.append(fold(f["name"]))
    nap = discover_nap(rows, rt, urls)
    ids = {f["id"] for f in out} | {f["id"] for f in existing}
    out += [f if f["id"] not in ids else dict(f, id=f["id"] + "-" + f["source"].split("-")[-1]) for f in nap]
    # posiciones en directo cuyo horario no es abierto (p. ej. AUCORSA Córdoba)
    statics = {r["id"] for r in es if r.get("data_type") == "gtfs"} | {f["source"] for f in nap}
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

SEARCH = {}
SEEN = set()     # huella de cada viaje ya publicado, para no repetir el mismo autobús en dos redes
TMP = tempfile.mkdtemp()

def cached(url): return os.path.join(TMP, hashlib.sha1(url.encode()).hexdigest())
def fetch_zip(feed):
    """Descarga el horario; si el operador falla, usa la copia del catálogo abierto."""
    err = None
    for k in ("gtfs", "mirror"):
        u = feed.get(k)
        if not u: continue
        p = cached(u)
        try:
            if not os.path.exists(p):
                raw = get(u); zipfile.ZipFile(io.BytesIO(raw)).namelist()
                with open(p + ".tmp", "wb") as f: f.write(raw)
                os.replace(p + ".tmp", p)
            if k == "mirror":
                log(f"  {feed['id']}: el operador falla ({err}); se usa la copia del catálogo"); feed["fromMirror"] = True
            return p
        except Exception as e: err = err or e
    raise err or ValueError("sin dirección")

def easter(y):
    a, b, c = y % 19, y // 100, y % 100
    h = (19 * a + b - b // 4 - (b - (b + 8) // 25 + 1) // 3 + 15) % 30
    l = (32 + 2 * (b % 4) + 2 * (c // 4) - h - c % 4) % 7
    m = (a + 11 * h + 22 * l) // 451
    return date(y, (h + l - 7 * m + 114) // 31, (h + l - 7 * m + 114) % 31 + 1)
def is_holiday(d):
    # festivos nacionales y de la Comunidad de Madrid: en horarios de referencia se usa el patrón de domingo
    return (d.day, d.month) in {(1, 1), (6, 1), (1, 5), (2, 5), (15, 8), (12, 10), (1, 11), (6, 12), (8, 12), (25, 12)} or d in (easter(d.year) - timedelta(days=2), easter(d.year) - timedelta(days=3))

def pattern_services(z, day):
    names = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
    wd = names[6 if is_holiday(day) else day.weekday()]
    act, ends = set(), []
    for r in read_csv(z, "calendar.txt"):
        if r.get(wd) == "1": act.add(r["service_id"]); ends.append(r.get("end_date", ""))
    return act, (max(ends) if ends else "?")

def build_feed(feed, outdir):
    z = zipfile.ZipFile(fetch_zip(feed))
    today = datetime.now(TZ).date()
    days = [today + timedelta(days=i) for i in (-1, 0, 1)]   # ayer solo hace falta por los viajes que acaban de madrugada
    stale, svc = None, {}
    for d in days: svc[d] = active_services(z, d)
    if feed.get("allowStale") and not (svc[days[1]] or svc[days[2]]):
        for d in days: svc[d], stale = pattern_services(z, d)
        log(f"  {feed['id']}: calendario caducado ({stale}); se usa el patrón de cada día de la semana")
    allsvc = set().union(*svc.values())
    types = feed.get("routeTypes")
    routes = {}
    for r in read_csv(z, "routes.txt"):
        if types and r.get("route_type") not in types: continue
        col = (r.get("route_color") or "").strip()
        routes[r["route_id"]] = [clean(r.get("route_short_name", "")), clean(r.get("route_long_name", "")),
                                 ("#" + col) if re.fullmatch(r"[0-9A-Fa-f]{6}", col) else None, r.get("route_type", "")]
    trips, trip_svc, shape_id = {}, {}, {}
    for r in read_csv(z, "trips.txt"):
        if r.get("service_id") in allsvc and r.get("route_id") in routes:
            tid = r["trip_id"]
            trips[tid] = [r.get("route_id"), clean(r.get("trip_headsign", "")), (r.get("trip_short_name") or "").strip()]
            trip_svc[tid] = r["service_id"]
            if r.get("shape_id"): shape_id[tid] = r["shape_id"]
    stoptimes = {}
    for r in read_csv(z, "stop_times.txt"):
        tid = r.get("trip_id")
        if tid not in trips: continue
        t = secs(r.get("departure_time") or r.get("arrival_time") or "")
        stoptimes.setdefault(tid, []).append((int(r.get("stop_sequence") or 0), r["stop_id"], t))
    # muchos operadores solo dan hora en algunas paradas: las intermedias se reparten entre las dos horas oficiales (así lo indica el estándar GTFS)
    interp = 0
    for tid, lst in stoptimes.items():
        lst.sort(key=lambda x: x[0])
        known = [i for i, x in enumerate(lst) if x[2] is not None]
        if len(known) == len(lst): continue
        interp += 1; out = []
        for a, b in zip(known, known[1:]):
            for i in range(a, b): out.append((lst[i][0], lst[i][1], round(lst[a][2] + (lst[b][2] - lst[a][2]) * (i - a) / (b - a))))
        stoptimes[tid] = out + ([lst[known[-1]]] if known else [])
    stoptimes = {k: v for k, v in stoptimes.items() if len(v) > 1}
    # horarios por frecuencia (metro): "un tren cada X min entre A y B" → un viaje por cada paso
    headway = {}
    freqs = [] if feed.get("stopsOnly") else list(read_csv(z, "frequencies.txt"))
    if freqs:
        templates = set()
        for r in freqs:
            tid = r.get("trip_id")
            if tid not in stoptimes: continue
            st0 = stoptimes[tid]; t0 = st0[0][2]
            a, b, h = secs(r.get("start_time", "")), secs(r.get("end_time", "")), int(float(r.get("headway_secs") or 0))
            if a is None or b is None or h <= 0: continue
            templates.add(tid)
            for start in range(a, b, h):
                nid = f"{tid}@{start}"
                stoptimes[nid] = [(q, sid, t - t0 + start) for q, sid, t in st0]
                trips[nid] = trips[tid]; headway[nid] = h; trip_svc[nid] = trip_svc[tid]
                if tid in shape_id: shape_id[nid] = shape_id[tid]
        for tid in templates: stoptimes.pop(tid, None)
        log(f"  {feed['id']}: frecuencias expandidas → {len(headway)} viajes")
    allstops = {}
    for r in read_csv(z, "stops.txt"):
        try: la, lo = float(r["stop_lat"]), float(r["stop_lon"])
        except Exception: continue
        if la and lo: allstops[r["stop_id"]] = [clean(r.get("stop_name", "")), round(la, 5), round(lo, 5)]
    main_svc = svc[days[1]] | svc[days[2]]
    current = {tid for tid in stoptimes if trip_svc[tid] in main_svc}
    # huella: hora y zona (~1 km) de salida y de llegada
    def sig(tid):
        lst = stoptimes[tid]; a, b = allstops.get(lst[0][1]), allstops.get(lst[-1][1])
        return (lst[0][2], lst[-1][2], round(a[1], 2), round(a[2], 2), round(b[1], 2), round(b[2], 2)) if a and b else None
    sigs = {} if feed.get("stopsOnly") else {tid: sig(tid) for tid in current}
    if feed.get("dedupe") and sigs:
        dup = {tid for tid, x in sigs.items() if x in SEEN}
        if len(dup) > 0.5 * len(sigs): raise ValueError(f"repetido: {len(dup)} de {len(sigs)} viajes ya están en otra red")
        if dup:
            log(f"  {feed['id']}: {len(dup)} de {len(sigs)} viajes ya estaban en otra red; se quitan")
            for tid in dup: stoptimes.pop(tid, None); current.discard(tid)
    if not current: raise ValueError("sin servicio hoy ni mañana en el horario publicado")
    SEEN.update(x for tid, x in sigs.items() if tid in current and x)
    used = {s for tid in stoptimes for _, s, _ in stoptimes[tid]}
    stops = {k: v for k, v in allstops.items() if k in used}
    base = os.path.join(outdir, "data", feed["id"]); os.makedirs(base, exist_ok=True)
    # si la red no tiene datos en directo por viaje, los identificadores largos sobran: se acortan y la descarga pesa mucho menos
    short_ids = not feed.get("url") and not feed.get("tripUpdates")
    name = {tid: format(i, "x") for i, tid in enumerate(stoptimes)} if short_ids else {tid: tid for tid in stoptimes}
    info_days, kb = {}, 0
    for i in (1, 2):
        day, prev = days[i], days[i - 1]
        table = {name[tid]: (tid, stoptimes[tid], 0) for tid in stoptimes if trip_svc[tid] in svc[day]}
        n_today = len(table)
        if feed.get("stopsOnly"): info_days[day.isoformat()] = [0, n_today]; continue
        # viajes de ayer que siguen en marcha pasada la medianoche
        for tid in stoptimes:
            if trip_svc[tid] in svc[prev] and stoptimes[tid][-1][2] > 86400:
                table[name[tid] if name[tid] not in table else name[tid] + "~"] = (tid, stoptimes[tid], 86400)
        total = sum(len(v[1]) for v in table.values()); n = max(1, -(-total // 15000))
        tsh = [dict() for _ in range(n)]; ssh = [dict() for _ in range(n)]
        for key, (tid, lst, off) in table.items():
            rid, head, short = trips[tid]; hw = [headway[tid]] if tid in headway else []
            if not head: head = stops.get(lst[-1][1], [""])[0]
            tsh[bucket(key, n)][key] = [rid, head, short, [[s, t - off] for _, s, t in lst]] + hw
            # alias por número de tren (p. ej. "#23526") para cuando el tiempo real usa otro id de viaje
            num = short or (re.findall(r"\d{4,6}", tid) or [None])[0]
            if num and not off and not short_ids: tsh[bucket("#" + num, n)].setdefault("#" + num, key)
            for _, s, t in lst[:-1]:  # la última parada no es una salida
                if t >= off: ssh[bucket(s, n)].setdefault(s, []).append([t - off, key, rid, head] + hw)
        for d in ssh:
            for v in d.values(): v.sort(key=lambda x: (x[0], x[1]))
        dd = os.path.join(base, day.isoformat())
        for k in "ts": os.makedirs(os.path.join(dd, k), exist_ok=True)
        size = 0
        for q in range(n):
            for k, sh in (("t", tsh), ("s", ssh)):
                f = os.path.join(dd, k, f"{q}.json"); dump(f, sh[q]); size += os.path.getsize(f)
        kb = max(kb, round(size / 1024)); info_days[day.isoformat()] = [n, n_today]
    live = {trips[tid][0] for tid in stoptimes}
    used_routes = {k: v for k, v in routes.items() if k in live}
    # trazado de cada línea: el viaje con más paradas, con su shape si existe
    best = {}
    for tid, lst in stoptimes.items():
        rid = trips[tid][0]
        if rid not in best or len(lst) > len(stoptimes[best[rid]]): best[rid] = tid
    shapes, need = {}, {shape_id[t] for t in best.values() if t in shape_id}
    if need:
        for r in read_csv(z, "shapes.txt"):
            if r.get("shape_id") in need:
                try: shapes.setdefault(r["shape_id"], []).append((int(float(r.get("shape_pt_sequence") or 0)), float(r["shape_pt_lat"]), float(r["shape_pt_lon"])))
                except Exception: pass
    lines = {}
    for rid, tid in best.items():
        sh = shapes.get(shape_id.get(tid))
        if sh and len(sh) > 1:
            sh.sort(); step = max(1, len(sh) // 200); pts = [[round(a, 5), round(b, 5)] for _, a, b in sh[::step]] + [[round(sh[-1][1], 5), round(sh[-1][2], 5)]]
        else: pts = [stops[sid][1:] for _, sid, _ in stoptimes[tid] if sid in stops]
        if len(pts) > 1: lines[rid] = pts
    dump(os.path.join(base, "lines.json"), lines)
    dump(os.path.join(base, "meta.json"), {"days": {d: v[0] for d, v in info_days.items()}, "routes": used_routes, "stops": stops})
    if feed.get("type") == "auto":
        top = (collections.Counter(str(v[3]) for v in used_routes.values()).most_common(1) or [("3", 0)])[0][0]
        kind = {"0": "tranvia", "1": "metro", "2": "tren", "3": "bus", "4": "ferry", "5": "tranvia", "7": "tren", "11": "bus", "12": "tren"}
        feed["type"] = kind.get(top) or ("alta-velocidad" if top == "101" else "tranvia" if top.startswith("9") else "tren" if top.startswith("1") else "bus")
    SEARCH[feed["id"]] = [[v[0], sid, v[1], v[2]] for sid, v in stops.items()]
    lats = sorted(v[1] for v in stops.values()); lons = sorted(v[2] for v in stops.values())
    info = {"days": info_days, "stops": len(stops), "lines": len(lines), "kb": kb, "bbox": [round(lats[0], 3), round(lons[0], 3), round(lats[-1], 3), round(lons[-1], 3)]}
    if lons[len(lons) // 2] < -13: info["tz"] = "Atlantic/Canary"
    if feed.get("stopsOnly"): info["stopsOnly"] = True
    if stale: info["stale"] = stale
    if interp > 0.02 * len(trips): info["interp"] = True
    if feed.get("via"): info["via"], info["version"] = feed["via"], feed.get("version")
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
    def pre(f):   # descargas en paralelo; los fallos se cuentan al procesar cada red
        try: fetch_zip(dict(f))
        except Exception: pass
    with ThreadPoolExecutor(6) as ex: list(ex.map(pre, [f for f in feeds if f.get("gtfs") and f.get("id") != "tmb-bus"]))
    for f in feeds:
        if not f.get("gtfs"): continue
        try:
            info = build_feed(f, OUT); f["timetable"] = info
            log(f"✓ {f['id']}: {' / '.join(str(v[1]) for v in info['days'].values())} viajes hoy/mañana, {info['stops']} paradas, {info['kb']} KB{' [' + f['type'] + ']' if f.get('dedupe') else ''}{' [COPIA]' if f.get('fromMirror') else ''}")
        except Exception as e:
            log(f"✗ {f['id']}: {e}")
    by_id = {f["id"]: f for f in feeds}
    for f in feeds:
        src = by_id.get(f.get("shareTimetable") or "")
        if src and src.get("timetable"): f["timetable"] = dict(src["timetable"], source=src["id"])
        f.pop("shareTimetable", None)
    for f in feeds:
        for k in ("gtfs", "discover", "mirror", "fromMirror", "dedupe", "routeTypes", "via", "version"): f.pop(k, None)
    feeds = [f for f in feeds if f.get("url") or f.get("timetable")]
    for f in feeds:
        if f.get("type") == "auto": f["type"] = "bus"
    dump(os.path.join(OUT, "feeds.json"), feeds)
    # índice ligero para buscar paradas de toda España sin cargar cada red
    os.makedirs(os.path.join(OUT, "data"), exist_ok=True)
    dump(os.path.join(OUT, "data", "search.json"), SEARCH)
    log(f"índice de búsqueda: {sum(map(len, SEARCH.values()))} paradas, {os.path.getsize(os.path.join(OUT, 'data', 'search.json')) // 1024} KB")
    log(f"feeds.json con {len(feeds)} operadores")
    ok = {f["id"] for f in feeds if f.get("timetable")}
    if len(ok) < 80 or not {"renfe-cercanias", "metro-madrid"} <= ok:
        log(f"Solo hay horarios de {len(ok)} redes: no se publica y sigue la versión anterior, que ya trae el día siguiente"); sys.exit(1)
    tot = sum(os.path.getsize(os.path.join(dp, fn)) for dp, _, fns in os.walk(OUT) for fn in fns)
    log(f"tamaño total de la web: {tot // 1048576} MB")
    try:
        m = json.load(open(os.path.join(OUT, "data", "renfe-cercanias", "meta.json"), encoding="utf-8"))
        log(f"control: Cercanías tiene {len(m['routes'])} líneas en el horario")
    except Exception: pass

if __name__ == "__main__":
    main()
