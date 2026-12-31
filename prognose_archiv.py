#!/usr/bin/env python3
"""Prognose-Archiv: hält jeden ICON-CH1-Lauf je Station fest, damit sich später prüfen lässt, wie gut das Modell lag.

Läuft im Modell-Workflow nach icon_foehn_profile.py. Liest foehn-section.json (Querschnitt mit Wind je Höhe)
und bestimmt für jede Station und jede Vorhersagestunde dieselbe Kategorie wie der Ausblick in foehn-live.html:
  0 = kein Föhnsignal, 1 = Föhn nur in der Höhe, 2 = seichter Föhn bis zum Boden, 3 = hochreichender Föhn,
  4 = föhnähnlicher Bergwind (Südwind bis zum Boden, aber ohne Südantrieb; zählt nicht als Föhn),
  - = keine Modellsäule in der Nähe bzw. keine Daten.
Föhn (1–3) nur mit Antrieb: Südüberdruck Lugano – Zürich über 0 hPa (aus foehn-profile.json) und Südwind auf der
Alpensüdseite (mittlerer Wind der Säulen Bellinzona – S. Bernardino auf 2000–3000 m aus dem Südsektor, mind. 2 m/s;
bis 30.12.2026 mind. 5 m/s – entscheidend ist die Richtung, die Mindestgeschwindigkeit schliesst nur Windstille aus).
Föhn am Boden laut Modell = Kategorie 2 oder 3.

Ablage: faelle/prognosen/JJJJ-MM.json  {Lauf (UTC): {"t0": erste Stunde, "st": {Station: "0012233…"}}}
Eine Zeichenkette je Station, ein Zeichen je Stunde ab t0. Ein Lauf braucht so rund 1 KB.

Nur Python-Standardbibliothek. Aufruf:
  python3 prognose_archiv.py --schnitt model/foehn-section.json --archiv faelle/prognosen
"""
import argparse
import json
import math
import os
import sys

# Stationen: id -> (Name, lat, lon, Höhe m ü. M.)  – gleich wie in foehn-live.html
STATIONEN = {
    'GUT': ('Güttingen', 47.601733, 9.279428, 440),
    'ARH': ('Altenrhein', 47.483631, 9.56685, 398),
    'STG': ('St. Gallen', 47.425475, 9.398528, 776),
    'OBR': ('Oberriet / Kriessern', 47.376608, 9.612706, 409),
    'VAD': ('Vaduz', 47.127472, 9.517578, 457),
    'RAG': ('Bad Ragaz', 47.016631, 9.502594, 497),
    'CHU': ('Chur', 46.870572, 9.530761, 556),
    'balzers-oksaboda': ('Balzers Oksaboda', 47.065841, 9.512788, 520),
    'balzers-maels': ('Balzers Mäls', 47.061873, 9.492220, 470),
    'triesen-langgasse': ('Triesen Langgasse', 47.101229, 9.530800, 530),
    'triesenberg': ('Triesenberg', 47.113963, 9.553005, 1040),
    'vaduz-landes-gymn': ('Vaduz Landes-Gymn.', 47.155507, 9.503084, 460),
    'mauren': ('Mauren', 47.211561, 9.530901, 450),
    'gamprin': ('Gamprin', 47.220019, 9.508011, 470),
    'ruggell': ('Ruggell', 47.239415, 9.524990, 433),
    'schellenberg': ('Schellenberg', 47.233917, 9.547111, 620),
}
SEKTOR = (120, 250)      # Südsektor (Wind aus …), wie CFG.prof.sector
MIN_SPEED = 5.0          # m/s, wie CFG.prof.minSpeed
DEEP_TOP = 3500          # m, wie CFG.prof.deepTop (hochreichend erst darüber)
MAX_KM = 7.0             # Modellsäule höchstens so weit von der Station entfernt
DP_MIN = 0.0             # hPa, Südüberdruck Lugano – Zürich, wie CFG.prof.drive.dpMin
SUED = ('Bellinzona', 'S. Bernardino')   # Säulen der Alpensüdseite, wie CFG.prof.drive.south
SUED_H = (2000, 3000)    # m ü. M.
SUED_MIN = 2.0           # m/s, wie CFG.prof.drive.minSpeed


def uv_dir(u, v):
    return (math.degrees(math.atan2(-u, -v)) + 360) % 360


def km(a_lat, a_lon, b_lat, b_lon):
    return math.hypot((a_lat - b_lat) * 111.2, (a_lon - b_lon) * 111.2 * math.cos(math.radians(a_lat)))


def saeule(points, lat, lon, alt):
    """Gleiche Wahl wie stationOutlook(): nah und mit passender Geländehöhe."""
    best, score = -1, float('inf')
    for i, q in enumerate(points):
        d = km(q['lat'], q['lon'], lat, lon)
        if d > MAX_KM:
            continue
        s = d + (max(0, q.get('ground', 0) - alt) / 50 if alt is not None else 0)
        if s < score:
            best, score = i, s
    return best


def kategorie(sec, k, i, alt):
    """Kategorie einer Stunde k in Säule i (wie stationOutlook in foehn-live.html)."""
    H = sec['heights']
    q = sec['points'][i]
    base = max(q.get('ground', 0), alt or 0)
    lv = []
    for j, h in enumerate(H):
        u, v = sec['u'][k][i][j], sec['v'][k][i][j]
        if u is None or v is None or h < base - 60:
            continue
        sp = math.hypot(u, v)
        d = uv_dir(u, v)
        lv.append((h, SEKTOR[0] <= d <= SEKTOR[1] and sp >= MIN_SPEED))
    if not lv:
        return None
    if not lv[0][1]:                                        # unterste Schicht auf Stationshöhe ohne Südwind
        return 1 if any(h >= 1000 and s for h, s in lv) else 0
    top, gap = None, 0
    for h, s in lv:
        if s:
            top, gap = h, 0
        else:
            gap += 1
            if gap > 1:
                break
    return 3 if top > DEEP_TOP else 2


def antrieb(sec, prof=None):
    """Je Stunde des Querschnitts: (Südüberdruck ja/nein/None, Südwind Alpensüdseite ja/nein/None)."""
    dp = {}
    if prof and prof.get('pmsl') and prof['pmsl'].get('lugano'):
        for t, a, b in zip(prof['times'], prof['pmsl']['lugano'], prof['pmsl']['zuerich']):
            if a is not None and b is not None:
                dp[t] = a - b
    pts, H = sec['points'], sec['heights']
    dd = {p['name']: p['d'] for p in pts if p.get('name')}
    cols = [i for i, p in enumerate(pts) if SUED[0] in dd and SUED[1] in dd and dd[SUED[0]] <= p['d'] <= dd[SUED[1]]]
    js = [j for j, h in enumerate(H) if SUED_H[0] <= h <= SUED_H[1]]
    res = []
    for k, t in enumerate(sec['times']):
        su = sv = n = 0
        for i in cols:
            for j in js:
                try:
                    u, v = sec['u'][k][i][j], sec['v'][k][i][j]
                except (IndexError, TypeError):
                    continue
                if u is None or v is None or H[j] < pts[i].get('ground', 0):
                    continue
                su, sv, n = su + u, sv + v, n + 1
        sued = None
        if n:
            u, v = su / n, sv / n
            sued = SEKTOR[0] <= uv_dir(u, v) <= SEKTOR[1] and math.hypot(u, v) >= SUED_MIN
        d = dp.get(t)
        res.append((None if d is None else d > DP_MIN, sued))
    return res


def mit_antrieb(c, a):
    """Kategorie nur mit Antrieb; ohne Antrieb: Südwind bis zum Boden -> 4 (Bergwind), sonst 0."""
    if c in (1, 2, 3) and a is not None and (a[0] is False or a[1] is False):
        return 4 if c >= 2 else 0
    return c


def auswerten(sec, prof=None):
    out = {}
    an = antrieb(sec, prof)
    for sid, (_, lat, lon, alt) in STATIONEN.items():
        i = saeule(sec['points'], lat, lon, alt)
        if i < 0:
            continue
        s = ''
        for k in range(len(sec['times'])):
            try:
                c = mit_antrieb(kategorie(sec, k, i, alt), an[k] if k < len(an) else None)
            except (IndexError, TypeError):
                c = None
            s += '-' if c is None else str(c)
        out[sid] = s
    return out


def main():
    ap = argparse.ArgumentParser(description='ICON-CH1-Prognosen je Station archivieren')
    ap.add_argument('--schnitt', default='model/foehn-section.json')
    ap.add_argument('--archiv', default='faelle/prognosen')
    ap.add_argument('--profil', default='model/foehn-profile.json', help='für die Druckdifferenz Lugano – Zürich')
    a = ap.parse_args()
    try:
        with open(a.profil, encoding='utf-8') as f:
            prof = json.load(f)
    except (OSError, ValueError):
        prof = None
    try:
        with open(a.schnitt, encoding='utf-8') as f:
            sec = json.load(f)
    except (OSError, ValueError) as e:
        print('Prognose-Archiv: kein Querschnitt (%s)' % e)
        return 0
    ref, times = sec.get('ref_time'), sec.get('times') or []
    if not ref or not times or not sec.get('points'):
        print('Prognose-Archiv: Querschnitt unvollständig')
        return 0
    path = os.path.join(a.archiv, ref[:7] + '.json')
    try:
        with open(path, encoding='utf-8') as f:
            arch = json.load(f)
    except (OSError, ValueError):
        arch = {}
    if prof and prof.get('ref_time') != ref:
        prof = None                                   # anderer Lauf: Druck nicht verwenden
    arch[ref] = {'t0': times[0], 'n': len(times), 'st': auswerten(sec, prof)}
    os.makedirs(a.archiv, exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(dict(sorted(arch.items())), f, ensure_ascii=False, separators=(',', ':'))
        f.write('\n')
    os.replace(tmp, path)
    print('Prognose-Archiv: Lauf %s mit %d Stationen gespeichert (%s)' % (ref, len(arch[ref]['st']), path))
    return 0


if __name__ == '__main__':
    sys.exit(main())
