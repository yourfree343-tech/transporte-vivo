"""Lista las copias públicas del catálogo Mobility Database para España y si tienen servicio hoy y mañana."""
import csv, io, sys, os, re, zipfile, collections, concurrent.futures as cf
sys.argv = [sys.argv[0]]
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import build_data as B
from datetime import datetime, timedelta
rows = list(csv.DictReader(io.StringIO(B.get(B.CATALOG, 120).decode("utf-8"))))
es = [r for r in rows if r.get("location.country_code") == "ES" and r["data_type"] == "gtfs" and r["status"] in ("active", "inactive") and r.get("urls.authentication_type") in ("1", "2")]
hoy = datetime.now(B.TZ).date()
def mira(r):
    try:
        raw = B.get(r["urls.latest"], 200); z = zipfile.ZipFile(io.BytesIO(raw))
        s = [B.active_services(z, hoy + timedelta(days=i)) for i in (0, 1)]
        t = [0, 0]; rts = set()
        for x in B.read_csv(z, "trips.txt"):
            for i in (0, 1):
                if x.get("service_id") in s[i]: t[i] += 1
            if x.get("service_id") in s[0]: rts.add(x["route_id"])
        ty = collections.Counter(x.get("route_type") for x in B.read_csv(z, "routes.txt"))
        ns = sum(1 for _ in B.read_csv(z, "stops.txt"))
        return (r, f"hoy={t[0]} man={t[1]} lineas={len(rts)} paradas={ns} tipos={dict(ty)} KB={len(raw)//1024}")
    except Exception as e: return (r, f"ERROR {str(e)[:80]}")
with cf.ThreadPoolExecutor(4) as ex:
    for r, t in ex.map(mira, es):
        print("NAP|" + "|".join([r["id"], r["provider"][:75], r.get("name", "")[:25] if "Raw data" not in r.get("name", "") else "", r["location.subdivision_name"], r["location.municipality"], r["status"], t, r["location.bounding_box.extracted_on"][:10], r["urls.license"][:70]]), flush=True)
