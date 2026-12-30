"""Einmalige Messung: Wie oft aktualisiert die Export-Schnittstelle des Wetterrings ihre Werte?

Fragt eine Stunde lang jede Minute station_export.php für die vier Export-Stationen ab und schreibt jede Antwort ins
Log. Am Ende eine Zusammenfassung je Station: wie oft sich «updated» geändert hat, Abstände zwischen den Änderungen,
Verzögerung bis zum Abruf und wie oft sich der Wind zwischen zwei Aktualisierungen verändert hat.
"""
import datetime as dt
import json
import statistics
import sys
import time
import urllib.request
from zoneinfo import ZoneInfo

URL = 'https://wetterring-admin.eboxx.at/App/bin/station_export.php?id={id}'
IDS = {'ruggell': 60, 'gamprin': 61, 'vaduz-landes-gymn': 58, 'steg': 59}
TZ = ZoneInfo('Europe/Vaduz')
MINUTEN = int(sys.argv[1]) if len(sys.argv) > 1 else 60


def hole(i):
    req = urllib.request.Request(URL.format(id=i), headers={'User-Agent': 'wetterring.li foehn-monitor (Taktmessung)'})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode('utf-8', 'replace'))['weatherData']


daten = {s: [] for s in IDS}
start = time.time()
for k in range(MINUTEN + 1):
    ziel = start + k * 60
    time.sleep(max(0, ziel - time.time()))
    jetzt = time.time()
    zeile = [dt.datetime.fromtimestamp(jetzt, TZ).strftime('%H:%M:%S')]
    for s, i in IDS.items():
        try:
            w = hole(i)
            up = dt.datetime.strptime(w['updated'], '%Y-%m-%d %H:%M:%S').replace(tzinfo=TZ).timestamp()
            daten[s].append({'abruf': jetzt, 'up': up, 'ws': w.get('windSpeed'), 'dd': w.get('windDirection'),
                             'T': w.get('temperature'), 'p': w.get('airPressure'), 'dmax': w.get('windSpeedMaxDay')})
            zeile.append(f"{s}: {w['updated'][11:]} ws={w.get('windSpeed')} dd={w.get('windDirection')} T={w.get('temperature')}")
        except Exception as e:
            zeile.append(f'{s}: Fehler {e.__class__.__name__}')
    print(' | '.join(zeile), flush=True)

print('\n===== Zusammenfassung =====')
for s, L in daten.items():
    if not L:
        print(f'{s}: keine Antworten'); continue
    ups = sorted({x['up'] for x in L})
    abst = [(b - a) / 60 for a, b in zip(ups, ups[1:])]
    verz = [(x['abruf'] - x['up']) / 60 for x in L]
    # Wind ändert sich zwischen aufeinanderfolgenden Aktualisierungen?
    je = {}
    for x in L:
        je.setdefault(x['up'], x)
    w = [je[u]['ws'] for u in ups]
    wechsel = sum(1 for a, b in zip(w, w[1:]) if a != b)
    t0 = dt.datetime.fromtimestamp(ups[0], TZ).strftime('%H:%M'); t1 = dt.datetime.fromtimestamp(ups[-1], TZ).strftime('%H:%M')
    if abst:
        print(f'{s}: {len(L)} Abrufe, {len(ups)} verschiedene Zeitstempel ({t0}–{t1}); Abstand zwischen Aktualisierungen '
              f'Median {statistics.median(abst):.1f} min, min {min(abst):.1f}, max {max(abst):.1f}; '
              f'Alter beim Abruf Median {statistics.median(verz):.1f} min, max {max(verz):.1f}; '
              f'Wind zwischen Aktualisierungen geändert: {wechsel} von {len(w) - 1}')
        print(f'   Abstände (min): {", ".join(f"{a:.0f}" for a in abst)}')
    else:
        print(f'{s}: {len(L)} Abrufe, nur ein Zeitstempel ({t0}) – keine Aktualisierung während der Messung')
