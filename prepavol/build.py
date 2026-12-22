"""Assemble vols, météo et pistes, puis écrit la page."""
import json
from datetime import datetime, timezone
from pathlib import Path

from . import routes
from .airports import AirportIndex

HERE = Path(__file__).parent


def build(flights, days, prefixes, company, ref_dir, wx, site: Path):
    idx = AirportIndex(ref_dir)
    known = routes.load(prefixes, ref_dir)
    wanted = {d.isoformat() for d in days}
    out, used = [], set()
    end = max(datetime(d.year, d.month, d.day, tzinfo=timezone.utc) for d in days).timestamp() + 86400
    for f in flights:
        day = datetime.fromtimestamp(f["t1"], timezone.utc).date().isoformat()
        if day not in wanted:
            continue
        if not f["arr"]:
            if f["t1"] > end - 1800:  # encore en vol à la fin des données
                continue
            f["exp"] = routes.expected(f, known, idx)
            if not f["exp"]:
                continue
        icao = f["arr"] or f["exp"]
        used.add(icao)
        if f["dep"]:
            used.add(f["dep"])
        # Attente « à destination » : dans les 250 NM. Au-delà, c'est en route.
        f["holds"] = [h for h in f["holds"] if h.get("nm", 0) <= 250] if f["arr"] else []
        out.append(f)

    seen = [f for f in out if f["arr"] and not f.get("inferred")]
    wx.prepare({f["arr"] for f in seen}, days)
    events = [(f, ev, ev.get("start") or ev["t"]) for f in seen for ev in f["holds"] + f.get("ga", [])]
    wx.prepare_tafs([(f["arr"], t) for f, _, start in events for t in (f["t0"], start)])
    for f in seen:
        f["metar"] = wx.metar(f["arr"], f["t1"])
    for f, ev, t in events:
        ev["metar"] = wx.metar(f["arr"], t)
        ev["taf_dep"], late = wx.taf(f["arr"], f["t0"]), wx.taf(f["arr"], t)
        if late != ev["taf_dep"]:
            ev["taf_arr"] = late
    out = [{k: v for k, v in f.items() if v not in (None, [], False) and k not in ("last", "hex")} for f in out]
    data = {
        "company": company,
        "built": datetime.now(timezone.utc).isoformat(timespec="minutes"),
        "days": sorted(wanted),
        "airports": {i: {"iata": a.iata, "name": a.name, "city": a.city, "lat": a.lat, "lon": a.lon,
                         "rw": [[r.ident, round(r.lat, 5), round(r.lon, 5), round(r.hdg)] for r in a.runways]}
                     for i in sorted(used) if (a := idx.by_icao.get(i))},
        "flights": out,
    }
    site.mkdir(parents=True, exist_ok=True)
    blob = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    page = (HERE / "page.html").read_text()
    (site / "vols.json").write_text(blob)
    (site / "index.html").write_text(page)
    # Version autonome : un seul fichier, lisible hors ligne.
    (site / "prepa-vol.html").write_text(
        page.replace("/*DONNEES*/null", blob.replace("</", "<\\/")))
    return data
