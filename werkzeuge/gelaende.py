#!/usr/bin/env python3
"""Echtes Geländeprofil entlang des Querschnitts Lugano – Bodensee aus dem Höhenmodell von swisstopo.

Fragt den Profildienst von geo.admin.ch (api3.geo.admin.ch/rest/services/profile.json, Höhenmodell COMB =
swissALTI3D 2 m, wo vorhanden, sonst DHM25) Abschnitt für Abschnitt entlang derselben Wegpunkte ab, die
icon_foehn_profile.py für die Modellsäulen verwendet. Die Distanz d (km ab Lugano) wird gleich berechnet wie dort,
damit Gelände und Modell auf derselben Achse liegen.

Ergebnis: gelaende/querschnitt.json mit d (km) und h (m ü. M.) im Abstand von rund SCHRITT_KM. Das Gelände
ändert sich nicht; die Datei wird einmal erzeugt und liegt im Repository.
"""
import json, math, sys, time, urllib.parse, urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from icon_foehn_profile import TRANSECT   # dieselben Wegpunkte wie der Modellquerschnitt

SCHRITT_KM = 0.1
URL = "https://api3.geo.admin.ch/rest/services/profile.json"


def wgs84_lv95(lat, lon):
    """Näherungsformel von swisstopo (Genauigkeit rund 1 m)."""
    p = (lat * 3600 - 169028.66) / 10000
    l = (lon * 3600 - 26782.5) / 10000
    e = 2600072.37 + 211455.93 * l - 10938.51 * l * p - 0.36 * l * p * p - 44.54 * l ** 3
    n = 1200147.07 + 308807.95 * p + 3745.25 * l * l + 76.63 * p * p - 194.56 * l * l * p + 119.79 * p ** 3
    return e, n


def km(a, b):   # wie sample_transect in icon_foehn_profile.py
    k = math.cos(math.radians((a[1] + b[1]) / 2))
    return math.hypot((b[1] - a[1]) * 111.2, (b[2] - a[2]) * 111.2 * k)


def profil(a, b, n):
    geom = json.dumps({"type": "LineString", "coordinates": [list(wgs84_lv95(a[1], a[2])), list(wgs84_lv95(b[1], b[2]))]})
    q = urllib.parse.urlencode({"geom": geom, "sr": 2056, "nb_points": n, "distinct_points": "true"})
    for versuch in range(4):
        try:
            with urllib.request.urlopen(f"{URL}?{q}", timeout=60) as r:
                return json.load(r)
        except Exception as e:   # noqa: BLE001
            print(f"  Versuch {versuch + 1} fehlgeschlagen: {e}", file=sys.stderr); time.sleep(3 + 3 * versuch)
    raise SystemExit(f"Profil {a[0]} – {b[0]} nicht erhältlich")


def main():
    d_out, h_out, d0 = [], [], 0.0
    for i in range(len(TRANSECT) - 1):
        a, b = TRANSECT[i], TRANSECT[i + 1]
        L = km(a, b); n = max(2, int(round(L / SCHRITT_KM)) + 1)
        res = profil(a, b, n)
        dist_max = res[-1]["dist"] or 1
        for j, p in enumerate(res):
            if i and j == 0:
                continue                                # Wegpunkt nicht doppelt
            h = p["alts"].get("COMB") or p["alts"].get("DTM25") or p["alts"].get("DTM2")
            if h is None:
                continue
            d_out.append(round(d0 + p["dist"] / dist_max * L, 3)); h_out.append(round(float(h)))
        print(f"{a[0]} – {b[0]}: {L:.1f} km, {len(res)} Punkte, höchster Punkt {max(int(x['alts'].get('COMB') or 0) for x in res)} m")
        d0 += L
        time.sleep(0.5)
    out = Path(__file__).resolve().parent.parent / "gelaende" / "querschnitt.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps({
        "quelle": "Höhenmodell swisstopo (swissALTI3D bzw. DHM25) über den Profildienst von geo.admin.ch",
        "wegpunkte": [w[0] for w in TRANSECT], "schritt_km": SCHRITT_KM, "einheit": {"d": "km ab Lugano", "h": "m ü. M."},
        "d": d_out, "h": h_out}, separators=(",", ":")))
    print(f"{out}: {len(d_out)} Punkte über {d0:.1f} km")


if __name__ == "__main__":
    main()
