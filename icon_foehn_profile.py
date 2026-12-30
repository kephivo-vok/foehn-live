#!/usr/bin/env python3
"""
icon_foehn_profile.py – Höhenwind-Profil über Balzers aus ICON-CH1-EPS bzw. ICON-CH2-EPS (MeteoSchweiz Open Data)

Lädt nach jedem neuen Modelllauf den Wind (U, V) des Kontrolllaufs auf allen 80 Modellflächen,
schneidet die Gitterzelle über Balzers heraus, rechnet die Werte auf feste Höhen über Meer um
und schreibt eine kleine JSON-Datei für foehn-live.html. Die Föhnmächtigkeit bestimmt die Seite selbst.

Installation (Python ≥ 3.10):
    python3 -m venv /opt/foehn && /opt/foehn/bin/pip install meteodata-lab
Aufruf:
    /opt/foehn/bin/python icon_foehn_profile.py --out /var/www/wetterring/foehn-profile.json
Cron (ICON-CH1 läuft alle 3 h und ist rund 2 h später verfügbar; das Skript überspringt bekannte Läufe):
    25 * * * *  /opt/foehn/bin/python /opt/foehn/icon_foehn_profile.py --out /var/www/wetterring/foehn-profile.json >> /var/log/foehn-profile.log 2>&1

Zusätzlich entsteht foehn-section.json: Querschnitt Lugano – San Bernardino – Chur – Rheintal – Bodensee
mit Wind und potenzieller Temperatur (θ) bis 6000 m für jede Vorhersagestunde.

Datenmenge: pro Vorhersagestunde je eine Datei für U, V, T und P mit allen Modellflächen (je bis knapp 180 MB).
Mit --no-theta nur U und V (halbe Menge, dann ohne θ und ohne Querschnitt).
Für 0–33 h sind das einige GB pro Lauf. Mit --leads lässt sich das verkleinern, z. B. --leads 0-24 oder 0-33:3.
Mit --modell ch2 dasselbe für ICON-CH2 (2,1 km, alle 6 Stunden, bis 120 h) für die Mittelfrist; Werte auf 1 Nachkommastelle.
Quelle: MeteoSchweiz (Open Government Data).
"""
from __future__ import annotations

import argparse
import datetime as dt
import gc
import json
import logging
import math
import os
import re
import sys
import tempfile
import time
from functools import partial
from pathlib import Path

import numpy as np

# Modelle von MeteoSchweiz: ICON-CH1 (1 km, alle 3 h, 33 h) und ICON-CH2 (2,1 km, alle 6 h, 120 h)
MODELLE = {
    "ch1": {"name": "ICON-CH1", "collection": "ogd-forecasting-icon-ch1", "leads": "0-33", "dec": 2},
    "ch2": {"name": "ICON-CH2", "collection": "ogd-forecasting-icon-ch2", "leads": "0-120", "dec": 1},
}
MODELL = "ICON-CH1"
COLLECTION = "ogd-forecasting-icon-ch1"
COLLECTION_ID = "ch.meteoschweiz." + COLLECTION
VERTICAL_ASSET = "vertical_constants_icon-ch1-eps.grib2"
DEC = 2                                             # Nachkommastellen in den JSON-Dateien


def modell_setzen(key: str) -> None:
    """Modell wählen (ch1 oder ch2): Sammlung, vertikale Konstanten, Rundung."""
    global MODELL, COLLECTION, COLLECTION_ID, VERTICAL_ASSET, DEC
    m = MODELLE[key]
    MODELL, COLLECTION, DEC = m["name"], m["collection"], m["dec"]
    COLLECTION_ID = "ch.meteoschweiz." + COLLECTION
    VERTICAL_ASSET = f"vertical_constants_{COLLECTION.split('-', 2)[2]}-eps.grib2"
SITE = {"name": "Balzers", "lat": 47.0665, "lon": 9.5030}
HEIGHTS = list(range(500, 5001, 250))          # Zielhöhen in m ü. M.
# Orte für den Modellniederschlag (Föhntyp: trocken / feucht / Dimmer / Güller)
PRECIP_POINTS = {
    "balzers":       ("Balzers", 47.0665, 9.5030),
    "chur":          ("Chur", 46.8706, 9.5308),
    "vals":          ("Vals (Nordseite Kamm)", 46.6278, 9.1887),
    "ilanz":         ("Ilanz (Surselva, Nordseite Kamm)", 46.7745, 9.2045),
    "sanbernardino": ("S. Bernardino (Südseite Kamm)", 46.4635, 9.1847),
    "grono":         ("Grono (Misox)", 46.2551, 9.1638),
    "stgallen":      ("St. Gallen", 47.4255, 9.3985),
}
# Querschnitt Lugano – San Bernardino – Chur – Rheintal – Bodensee (Wegpunkte, alle SECTION_STEP km eine Säule).
# Die Wegpunkte folgen den Tälern und Pässen, durch die die Luft strömt (Monte Ceneri, Misox, San-Bernardino-Pass,
# Rheinwald, Schams, Viamala, Domleschg, Rheintal), damit die Säulen im Tal stehen und nicht an Bergflanken.
TRANSECT = [
    ("Lugano", 46.004, 8.960), ("Monte Ceneri", 46.141, 8.913), ("Bellinzona", 46.195, 9.023),
    ("Castione", 46.227, 9.045), ("Grono", 46.250, 9.158), ("Mesocco", 46.394, 9.233),
    ("S. Bernardino", 46.463, 9.185), ("San-Bernardino-Pass", 46.496, 9.171), ("Hinterrhein", 46.533, 9.200),
    ("Splügen", 46.551, 9.322), ("Andeer", 46.603, 9.426), ("Thusis", 46.697, 9.440),
    ("Rothenbrunnen", 46.769, 9.428), ("Reichenau", 46.823, 9.409), ("Chur", 46.850, 9.530),
    ("Landquart", 46.967, 9.556), ("Bad Ragaz", 47.003, 9.502), ("Balzers", 47.066, 9.503),
    ("Vaduz", 47.141, 9.521), ("Oberriet", 47.322, 9.566), ("Widnau", 47.405, 9.633),
    ("St. Margrethen", 47.452, 9.637), ("Altenrhein", 47.484, 9.567), ("Bodensee", 47.530, 9.600),
]
SECTION_STEP = 2.5                                   # km zwischen den Säulen
SECTION_HEIGHTS = list(range(200, 6001, 200))        # m ü. M.
# Luftdruck auf Meereshöhe für die Druckdifferenz Lugano – Zürich
PRESSURE_POINTS = {"lugano": (46.004, 8.960), "zuerich": (47.378, 8.566)}
log = logging.getLogger("foehn-profile")


# ----------------------------------------------------------------------------- reine Rechenfunktionen (testbar)
def parse_leads(text: str) -> list[int]:
    """'0-33' → 0..33, '0-33:3' → 0,3,…,33, '0,1,2,6' → Liste."""
    out: list[int] = []
    for part in text.split(","):
        m = re.fullmatch(r"(\d+)(?:-(\d+)(?::(\d+))?)?", part.strip())
        if not m:
            raise ValueError(f"ungültige Vorhersagestunden: {part}")
        a = int(m.group(1)); b = int(m.group(2) or a); s = int(m.group(3) or 1)
        out.extend(range(a, b + 1, s))
    return sorted(set(out))


def nearest_cell(lat: np.ndarray, lon: np.ndarray, plat: float, plon: float) -> tuple[int, float]:
    """Index der nächsten Gitterzelle und Distanz in km (lat/lon in Grad)."""
    k = math.cos(math.radians(plat))
    d2 = (lat - plat) ** 2 + ((lon - plon) * k) ** 2
    i = int(np.nanargmin(d2))
    return i, float(math.sqrt(d2[i]) * 111.2)


def full_level_heights(hhl_col: np.ndarray) -> np.ndarray:
    """HHL (81 Halbflächen, oben→unten) → Höhe der 80 Vollflächen (Mittel benachbarter Halbflächen)."""
    h = np.asarray(hhl_col, dtype=float)
    return 0.5 * (h[:-1] + h[1:])


def to_heights(values: np.ndarray, hfl: np.ndarray, ground: float, targets: list[int]) -> list[float | None]:
    """Werte der Modellflächen linear auf feste Höhen über Meer interpolieren. Unter Grund → None."""
    order = np.argsort(hfl)
    z, v = hfl[order], np.asarray(values, dtype=float)[order]
    out: list[float | None] = []
    for t in targets:
        if t < ground or t > z[-1] or not np.isfinite(v).all():
            out.append(None)
        elif t <= z[0]:
            out.append(round(float(v[0]), DEC))          # zwischen Boden und unterster Vollfläche
        else:
            out.append(round(float(np.interp(t, z, v)), DEC))
    return out


def sample_transect(way: list, step_km: float) -> list[dict]:
    """Punkte entlang der Wegpunkte im Abstand step_km; mit Distanz ab Start und Namen der Wegpunkte."""
    def km(a, b):
        k = math.cos(math.radians((a[1] + b[1]) / 2))
        return math.hypot((b[1] - a[1]) * 111.2, (b[2] - a[2]) * 111.2 * k)
    pts, d0 = [], 0.0
    for i in range(len(way) - 1):
        a, b = way[i], way[i + 1]
        L = km(a, b); n = max(1, int(round(L / step_km)))
        for j in range(n):
            f = j / n
            pts.append({"d": round(d0 + f * L, 2), "lat": a[1] + f * (b[1] - a[1]), "lon": a[2] + f * (b[2] - a[2]),
                        "name": a[0] if j == 0 else None})
        d0 += L
    last = way[-1]
    pts.append({"d": round(d0, 2), "lat": last[1], "lon": last[2], "name": last[0]})
    return pts


def theta_k(T: np.ndarray, P: np.ndarray) -> np.ndarray:
    """Potenzielle Temperatur in K aus T (K) und p (Pa)."""
    return np.asarray(T, dtype=float) * (100000.0 / np.asarray(P, dtype=float)) ** 0.286


def columns(da, idxs: list[int]) -> np.ndarray:
    """Säulen mehrerer Zellen als Array (Flächen × Punkte), sortiert nach Modellfläche."""
    sub = da.isel(cell=idxs)
    for d in list(sub.dims):
        if d not in ("z", "cell"):
            sub = sub.isel({d: 0})
    sub = sub.transpose("z", "cell")
    z = np.asarray(sub["z"].values, dtype=float)
    return np.asarray(sub.values, dtype=float)[np.argsort(z)]


def ref_time_from_url(url: str) -> dt.datetime:
    m = re.search(r"-(\d{12})-\d+-", url)
    if not m:
        raise ValueError(f"Kein Referenzzeitpunkt in {url}")
    return dt.datetime.strptime(m.group(1), "%Y%m%d%H%M").replace(tzinfo=dt.timezone.utc)


def column(da, idx: int) -> tuple[np.ndarray, np.ndarray]:
    """Säule einer Gitterzelle als (z-Werte, Werte), sortiert nach Modellfläche."""
    col = da.isel(cell=idx)
    for d in list(col.dims):
        if d != "z":
            col = col.isel({d: 0})
    # Bodenfelder (z. B. TOT_PREC) haben nur einen Wert, oft mit skalarer z-Koordinate: immer als 1-D-Feld behandeln
    z = np.atleast_1d(np.asarray(col["z"].values if "z" in col.coords else np.arange(1, col.size + 1), dtype=float))
    vals = np.atleast_1d(np.asarray(col.values, dtype=float))
    o = np.argsort(z)
    return z[o], vals[o]


# ----------------------------------------------------------------------------- Zugriff auf MeteoSchweiz
def _ogd():
    from meteodatalab import ogd_api  # erst hier laden, damit die Rechenfunktionen ohne Bibliothek testbar sind
    return ogd_api


def latest_ref_time(max_lead: int) -> dt.datetime:
    ogd = _ogd()
    req = ogd.Request(collection=COLLECTION, variable="U", reference_datetime="latest",
                      perturbed=False, horizon=dt.timedelta(hours=max_lead))
    urls = ogd.get_asset_urls(req)
    if not urls:
        raise RuntimeError(f"Kein {MODELL}-Lauf gefunden")
    return ref_time_from_url(urls[0])


STOERUNG = 75          # Rückgabewert, wenn MeteoSchweiz nicht erreichbar ist (der Workflow versucht es später erneut)
_stoerung_gesehen = False


def ist_stoerung(e: BaseException) -> bool:
    """True, wenn der Fehler eine Störung des MeteoSchweiz-Servers oder des Netzes ist (kein Programmfehler)."""
    seen = set()
    while e is not None and id(e) not in seen:
        seen.add(id(e))
        resp = getattr(e, "response", None)
        code = getattr(resp, "status_code", None)
        if code is not None and (code >= 500 or code == 429):
            return True
        name = type(e).__name__
        if name in ("ConnectionError", "Timeout", "ReadTimeout", "ConnectTimeout", "ChunkedEncodingError",
                    "RemoteDisconnected", "ProtocolError", "MaxRetryError", "NewConnectionError", "URLError",
                    "TimeoutError", "ConnectionResetError", "ConnectionRefusedError", "socket.gaierror", "gaierror"):
            return True
        txt = str(e)
        if any(t in txt for t in ("Service Unavailable", "Bad Gateway", "Gateway Time", " 503", " 502", " 504",
                                   "Temporary failure in name resolution", "Max retries exceeded")):
            return True
        e = e.__cause__ or e.__context__
    return False


def load_field(var: str, ref: dt.datetime, lead: int, tries: int = 3):
    ogd = _ogd()
    req = ogd.Request(collection=COLLECTION, variable=var, reference_datetime=ref,
                      perturbed=False, horizon=dt.timedelta(hours=lead))
    for k in range(tries):
        try:
            return ogd.get_from_ogd(req)
        except Exception as e:  # Netz- oder Serverfehler: erneut versuchen
            global _stoerung_gesehen
            if ist_stoerung(e):
                _stoerung_gesehen = True
            if k == tries - 1:
                raise
            wait = 20 * (k + 1)
            log.warning("%s +%dh: %s – neuer Versuch in %ds", var, lead, e, wait)
            time.sleep(wait)


def load_hhl():
    """Höhe der Halbflächen (HHL) aus den vertikalen Konstanten, inkl. lat/lon."""
    ogd = _ogd()
    from meteodatalab import data_source, grib_decoder
    url = ogd.get_collection_asset_url(COLLECTION_ID, VERTICAL_ASSET)
    geo = partial(ogd._geo_coords, collection=ogd.Collection(COLLECTION))
    ds = grib_decoder.load(data_source.URLDataSource(urls=[url]), {"param": ["HHL"]}, geo_coords=geo)
    return ds["HHL"]


# ----------------------------------------------------------------------------- Hauptablauf
def write_json(path: Path, data: dict) -> None:
    """Atomar schreiben: die Seite liest nie eine halbe Datei."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".foehn-", suffix=".json")
    with os.fdopen(fd, "w") as f:
        json.dump(data, f, separators=(",", ":"))
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def run(out: Path, leads: list[int], force: bool, site: dict, loaders=None,
        section_out: Path | None = None, with_theta: bool = True) -> dict:
    if not with_theta:
        section_out = None
    L = loaders or {"ref": latest_ref_time, "field": load_field, "hhl": load_hhl}
    ref = L["ref"](max(leads))
    ref_iso = ref.strftime("%Y-%m-%dT%H:%MZ")
    if out.exists() and not force:
        try:
            old = json.loads(out.read_text())
            if old.get("ref_time") == ref_iso and old.get("complete"):
                log.info("Lauf %s ist schon verarbeitet – nichts zu tun", ref_iso)
                return old
        except Exception:
            pass
    log.info("Verarbeite %s Lauf %s, Stunden %s–%s", MODELL, ref_iso, leads[0], leads[-1])

    hhl = L["hhl"]()
    idx, dist = nearest_cell(np.asarray(hhl["lat"].values), np.asarray(hhl["lon"].values), site["lat"], site["lon"])
    _, hhl_col = column(hhl, idx)
    hfl = full_level_heights(hhl_col)
    ground = float(np.nanmin(hhl_col))
    log.info("Gitterzelle %d, %.2f km vom Ort, Modellboden %.0f m ü. M.", idx, dist, ground)

    plat, plon = np.asarray(hhl["lat"].values), np.asarray(hhl["lon"].values)
    pidx = {k: nearest_cell(plat, plon, la, lo)[0] for k, (_, la, lo) in PRECIP_POINTS.items()}
    qidx = {k: nearest_cell(plat, plon, la, lo)[0] for k, (la, lo) in PRESSURE_POINTS.items()}
    pmsl = {k: [] for k in PRESSURE_POINTS}
    # Querschnitt: Zellen und Höhen der Vollflächen pro Säule
    sec_pts = sample_transect(TRANSECT, SECTION_STEP) if section_out else []
    sec_idx = [nearest_cell(plat, plon, q["lat"], q["lon"])[0] for q in sec_pts]
    if sec_pts:
        hh = columns(hhl, sec_idx)                       # 81 × Punkte
        sec_hfl = 0.5 * (hh[:-1] + hh[1:]); sec_ground = np.nanmin(hh, axis=0)
        for q, g in zip(sec_pts, sec_ground):
            q["ground"] = round(float(g))
    times, U, V, TH = [], [], [], []
    S_U, S_V, S_TH = [], [], []
    acc = {k: [] for k in PRECIP_POINTS}
    for lead in leads:
        try:
            cols, sec = {}, {}
            for var in (("U", "V", "T", "P") if with_theta else ("U", "V")):
                try:
                    da = L["field"](var, ref, lead)
                except Exception as e:
                    if var in ("U", "V"):
                        raise
                    log.warning("  +%02dh ohne %s: %s", lead, var, e); continue
                if lead == leads[0] and var == "U":   # Gitter der Wetterdaten mit den Konstanten abgleichen
                    j, d2 = nearest_cell(np.asarray(da["lat"].values), np.asarray(da["lon"].values), site["lat"], site["lon"])
                    if j != idx:
                        raise RuntimeError(f"Gitter passt nicht zu den Konstanten ({j} statt {idx})")
                z, vals = column(da, idx)
                if len(vals) != len(hfl):
                    raise RuntimeError(f"{var}: {len(vals)} Flächen, erwartet {len(hfl)}")
                cols[var] = vals
                if sec_idx:
                    sec[var] = columns(da, sec_idx)
                del da; gc.collect()
            try:                                           # Niederschlag: aufsummiert seit Modellstart (kg/m² = mm)
                tp = L["field"]("TOT_PREC", ref, lead)
                pv = {k: round(float(column(tp, i)[1][0]), 2) for k, i in pidx.items()}
                del tp; gc.collect()
            except Exception as e:
                log.warning("  +%02dh ohne Niederschlag: %s", lead, e)
                pv = {k: None for k in PRECIP_POINTS}
            for k in PRECIP_POINTS:
                acc[k].append(pv[k])
            try:                                           # PMSL in Pa → hPa
                ps = L["field"]("PMSL", ref, lead)
                qv = {k: round(float(column(ps, i)[1][0]) / 100, 2) for k, i in qidx.items()}
                del ps; gc.collect()
            except Exception as e:
                log.warning("  +%02dh ohne Luftdruck: %s", lead, e)
                qv = {k: None for k in PRESSURE_POINTS}
            for k in PRESSURE_POINTS:
                pmsl[k].append(qv[k])
            times.append((ref + dt.timedelta(hours=lead)).strftime("%Y-%m-%dT%H:%MZ"))
            U.append(to_heights(cols["U"], hfl, ground, HEIGHTS))
            V.append(to_heights(cols["V"], hfl, ground, HEIGHTS))
            has_th = "T" in cols and "P" in cols
            TH.append(to_heights(theta_k(cols["T"], cols["P"]), hfl, ground, HEIGHTS) if has_th else [None] * len(HEIGHTS))
            if sec_idx:
                su, sv, st = [], [], []
                th_sec = theta_k(sec["T"], sec["P"]) if "T" in sec and "P" in sec else None
                for i in range(len(sec_idx)):
                    g = float(sec_ground[i]); hf = sec_hfl[:, i]
                    su.append(to_heights(sec["U"][:, i], hf, g, SECTION_HEIGHTS))
                    sv.append(to_heights(sec["V"][:, i], hf, g, SECTION_HEIGHTS))
                    st.append(to_heights(th_sec[:, i], hf, g, SECTION_HEIGHTS) if th_sec is not None else [None] * len(SECTION_HEIGHTS))
                S_U.append(su); S_V.append(sv); S_TH.append(st)
            log.info("  +%02dh fertig", lead)
        except Exception as e:
            log.error("  +%02dh übersprungen: %s", lead, e)

    result = {
        "source": f"MeteoSchweiz {MODELL}-EPS, Kontrolllauf (Open Government Data)",
        "model": MODELL,
        "ref_time": ref_iso,
        "created": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "complete": len(times) == len(leads),
        "site": {**site, "cell": idx, "cell_dist_km": round(dist, 2), "ground_m": round(ground)},
        "heights": HEIGHTS, "times": times, "u": U, "v": V, "theta": TH,
        "pmsl": pmsl,
        "prec": {"names": {k: v[0] for k, v in PRECIP_POINTS.items()}, "acc": acc,
                 "info": "Niederschlag in mm, aufsummiert seit Modellstart; Rate = Differenz zweier Zeiten"},
        "units": {"heights": "m ü. M.", "u": "m/s (nach Osten)", "v": "m/s (nach Norden)", "theta": "K"},
    }
    if not times:
        raise RuntimeError("Keine Vorhersagestunde konnte verarbeitet werden")
    write_json(out, result)
    if sec_pts and S_U:
        section = {"source": result["source"], "model": MODELL, "ref_time": ref_iso, "created": result["created"],
                   "complete": result["complete"], "points": sec_pts, "heights": SECTION_HEIGHTS,
                   "times": times, "u": S_U, "v": S_V, "theta": S_TH,
                   "units": {"d": "km ab Lugano", "heights": "m ü. M.", "u": "m/s", "v": "m/s", "theta": "K"}}
        write_json(section_out, section)
        log.info("Querschnitt geschrieben: %s (%d Säulen)", section_out, len(sec_pts))
    log.info("Geschrieben: %s (%d Zeiten, vollständig: %s)", out, len(times), result["complete"])
    return result


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__.split("\n")[1])
    p.add_argument("--out", default="foehn-profile.json", type=Path)
    p.add_argument("--modell", default="ch1", choices=sorted(MODELLE), help="ch1 (Standard) oder ch2")
    p.add_argument("--leads", default=None, help="Vorhersagestunden, z. B. 0-33, 0-24 oder 0-33:3 (Standard je Modell)")
    p.add_argument("--force", action="store_true", help="auch bereits verarbeitete Läufe neu rechnen")
    p.add_argument("--lat", type=float, default=SITE["lat"]); p.add_argument("--lon", type=float, default=SITE["lon"])
    p.add_argument("--name", default=SITE["name"])
    p.add_argument("--section-out", type=Path, default=None,
                   help="Querschnitt Lugano–Bodensee hierhin schreiben (Standard: foehn-section.json neben --out)")
    p.add_argument("--no-theta", action="store_true",
                   help="ohne Temperatur und Druck: kein θ, kein Querschnitt, halbe Datenmenge")
    a = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    modell_setzen(a.modell)
    try:
        import earthkit.data as ekd
        ekd.config.set("cache-policy", "temporary")         # Downloads in ein temporäres Verzeichnis, danach weg
    except Exception:
        pass
    sec = a.section_out or a.out.with_name("foehn-section.json")
    try:
        run(a.out, parse_leads(a.leads or MODELLE[a.modell]["leads"]), a.force, {"name": a.name, "lat": a.lat, "lon": a.lon},
            section_out=sec, with_theta=not a.no_theta)
    except Exception as e:
        if ist_stoerung(e) or _stoerung_gesehen:
            # Kein Programmfehler: MeteoSchweiz liefert gerade nicht. Die bisherigen Modelldaten bleiben unverändert,
            # der Zeitplan startet den Lauf in rund 20 Minuten erneut.
            log.warning("MeteoSchweiz nicht erreichbar (%s: %s) – später erneut versuchen.", type(e).__name__, str(e)[:200])
            return STOERUNG
        raise
    return 0


if __name__ == "__main__":
    sys.exit(main())
