#!/usr/bin/env python3
"""Echtes Geländeprofil entlang des Querschnitts Lugano – Bodensee aus dem Höhenmodell von swisstopo.

Fragt den Profildienst von geo.admin.ch (api3.geo.admin.ch/rest/services/profile.json, Höhenmodell COMB =
swissALTI3D 2 m, wo vorhanden, sonst DHM25) Abschnitt für Abschnitt entlang derselben Wegpunkte ab, die
icon_foehn_profile.py für die Modellsäulen verwendet. Die Distanz d (km ab Lugano) wird gleich berechnet wie dort,
damit Gelände und Modell auf derselben Achse liegen.

Die Wegpunkte folgen den Tälern, sind aber mit geraden Linien verbunden, die in engen Kurven Bergflanken
anschneiden können. Darum werden zusätzlich Parallelen im Abstand QUER_KM bis zur Breite BREITE_KM
des Abschnitts abgefragt; h ist je Stelle der tiefste Punkt quer zur Linie: der Talboden bzw. die Passhöhe, durch
die die Luft strömt («Talweg»). h_linie ist das Gelände direkt auf der Linie (zum Vergleich).

Ergebnis: gelaende/querschnitt.json mit d (km), h und h_linie (m ü. M.) im Abstand von rund SCHRITT_KM. Das
Gelände ändert sich nicht; die Datei wird einmal erzeugt und liegt im Repository.
"""
import json, math, sys, time, urllib.parse, urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from icon_foehn_profile import TRANSECT   # dieselben Wegpunkte wie der Modellquerschnitt

SCHRITT_KM = 0.1
QUER_KM = 0.25
# halbe Breite des Suchstreifens je Abschnitt (km): Die Wegpunkte folgen den Tälern, darum genügt ein schmaler
# Streifen; über die Pässe noch schmaler, damit die Passhöhe bleibt. Roffla und Viamala sowie Bad Ragaz – Balzers (Ellhorn) etwas breiter.
BREITE_KM = {("Lugano", "Monte Ceneri"): 1.5, ("Monte Ceneri", "Bellinzona"): 1.5, ("Mesocco", "S. Bernardino"): 1,
             ("S. Bernardino", "San-Bernardino-Pass"): 0.75, ("San-Bernardino-Pass", "Hinterrhein"): 0.75,
             ("Splügen", "Andeer"): 3, ("Andeer", "Thusis"): 2, ("Bad Ragaz", "Balzers"): 2.5}
BREITE_STANDARD = 1.5
# Berge beidseits der Linie (für die Silhouette): höchster Punkt bis BERG_KM quer zur Linie, alle BERG_SCHRITT_KM
BERG_KM = 4
BERG_SCHRITT_KM = 0.5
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


def profil(A, B, n):
    """A, B: Punkte in LV95 (E, N)."""
    geom = json.dumps({"type": "LineString", "coordinates": [[round(A[0], 1), round(A[1], 1)], [round(B[0], 1), round(B[1], 1)]]})
    q = urllib.parse.urlencode({"geom": geom, "sr": 2056, "nb_points": n, "distinct_points": "true"})
    for versuch in range(4):
        try:
            with urllib.request.urlopen(f"{URL}?{q}", timeout=60) as r:
                return json.load(r)
        except Exception as e:   # noqa: BLE001
            print(f"  Versuch {versuch + 1} fehlgeschlagen: {e}", file=sys.stderr); time.sleep(3 + 3 * versuch)
    raise SystemExit("Profil nicht erhältlich")


def hoehen(res, n):
    """Profilantwort → n Höhen in gleichen Abständen (lineare Interpolation über dist)."""
    dist = [p["dist"] for p in res]; hh = [p["alts"].get("COMB") or p["alts"].get("DTM25") or p["alts"].get("DTM2") for p in res]
    D = dist[-1] or 1; out = []; k = 0
    for j in range(n):
        x = j / (n - 1) * D
        while k < len(dist) - 2 and dist[k + 1] < x:
            k += 1
        a, b = hh[k], hh[k + 1]
        if a is None or b is None:
            out.append(a if b is None else b); continue
        f = 0 if dist[k + 1] == dist[k] else (x - dist[k]) / (dist[k + 1] - dist[k])
        out.append(a + (b - a) * max(0, min(1, f)))
    return out


def main():
    d_out, h_out, hl_out, hb_out, d0 = [], [], [], [], 0.0
    for i in range(len(TRANSECT) - 1):
        a, b = TRANSECT[i], TRANSECT[i + 1]
        L = km(a, b); n = max(2, int(round(L / SCHRITT_KM)) + 1)
        A, B = wgs84_lv95(a[1], a[2]), wgs84_lv95(b[1], b[2])
        ex, ny = B[0] - A[0], B[1] - A[1]; ln = math.hypot(ex, ny); px, py = -ny / ln, ex / ln   # Normale
        W = BREITE_KM.get((a[0], b[0]), BREITE_STANDARD); m = int(round(W / QUER_KM))
        offs = sorted({round(o * QUER_KM, 3) for o in range(-m, m + 1)} |
                      {round(o * BERG_SCHRITT_KM, 3) for o in range(-int(BERG_KM / BERG_SCHRITT_KM), int(BERG_KM / BERG_SCHRITT_KM) + 1)})
        linie, tief, berg = None, [math.inf] * n, [-math.inf] * n
        for ok in offs:
            off = ok * 1000
            hs = hoehen(profil((A[0] + px * off, A[1] + py * off), (B[0] + px * off, B[1] + py * off), n), n)
            if ok == 0:
                linie = hs
            if abs(ok) <= W + 1e-6:
                tief = [min(t, h) if h is not None else t for t, h in zip(tief, hs)]
            berg = [max(t, h) if h is not None else t for t, h in zip(berg, hs)]
            time.sleep(0.15)
        for j in range(n):
            if i and j == 0:
                continue                                # Wegpunkt nicht doppelt
            if linie[j] is None or tief[j] == math.inf:
                continue
            d_out.append(round(d0 + j / (n - 1) * L, 3)); h_out.append(round(tief[j])); hl_out.append(round(linie[j]))
            hb_out.append(round(max(berg[j], tief[j])))
        print(f"{a[0]} – {b[0]}: {L:.1f} km, ±{W} km, auf der Linie {round(min(linie))}–{round(max(linie))} m, Talweg {round(min(tief))}–{round(max(tief))} m, Berge bis {round(max(berg))} m")
        d0 += L
    # leicht glätten (gleitender Median über 3 Punkte), damit einzelne Rinnen keine Zacken geben
    h_out = [h_out[0]] + [sorted(h_out[k - 1:k + 2])[1] for k in range(1, len(h_out) - 1)] + [h_out[-1]]
    out = Path(__file__).resolve().parent.parent / "gelaende" / "querschnitt.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps({
        "quelle": "Höhenmodell swisstopo (swissALTI3D bzw. DHM25) über den Profildienst von geo.admin.ch",
        "methode": f"h: tiefster Punkt quer zur Schnittlinie (Talboden bzw. Passhöhe), h_linie: Gelände direkt auf der Linie, h_berg: höchster Punkt bis {BERG_KM} km beidseits der Linie",
        "wegpunkte": [w[0] for w in TRANSECT], "schritt_km": SCHRITT_KM, "einheit": {"d": "km ab Lugano", "h": "m ü. M."},
        "d": d_out, "h": h_out, "h_linie": hl_out, "h_berg": hb_out}, separators=(",", ":")))
    print(f"{out}: {len(d_out)} Punkte über {d0:.1f} km")


if __name__ == "__main__":
    main()
