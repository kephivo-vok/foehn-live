#!/usr/bin/env python3
"""Plausibilitätsprüfung der Messstationen (läuft mit dem Daten-Ablauf alle paar Minuten).

Prüft die Talstationen von MeteoSchweiz und alle Wetterring-Stationen auf typische Messfehler:
  abruf      – die Meteobridge antwortet seit mindestens 30 Minuten nicht (Status aus foehn_update.py)
  still      – keine neuen Messwerte (Wetterring seit 60 min, MeteoSchweiz seit 90 min)
  leer       – Datei vorhanden, aber keine Messwerte in den letzten 36 Stunden
  dd_fest    – Windrichtung seit 3 Stunden unverändert, obwohl Wind weht
  dd_springt – Windrichtung springt bei Wind oft um mehr als 90° von einem Zehnminutenwert zum nächsten
  dd_foehn   – bei verbreitetem Föhn und kräftigen Böen kommt der Wind fast immer aus einer
               Richtung ausserhalb des Föhnsektors der Station
  boe        – Böe kleiner als der Mittelwind
  eingefroren– Temperatur und Feuchte seit 3 Stunden auf den Zehntel gleich
  wind_still – Windmesser zeigt 2 Stunden lang 0, während ringsum Wind weht (Vereisung, Lager)
  werte      – unmögliche Werte (Feuchte über 100 %, Temperatur, Druck, Wind ausserhalb jeder Erfahrung)
  sprung     – Temperatursprung über 8 K in 10 Minuten
Ergebnis: site/plausi.json (für die Seite und den Wächter). Im Zustand steht, seit wann ein Befund besteht.
Bekannte Defekte (DD_DEFEKT in foehn_faelle.py) erscheinen nur als Hinweis.

Nur Python-Standardbibliothek.
  python3 plausi.py --daten site --zustand site/wetterring-data/_plausi.json --out site/plausi.json
"""
import argparse
import os
import sys
import time

import foehn_faelle as F

TEN, H = 600, 3600
KMH = 3.6


def ang(a, b):
    return abs((a - b + 180) % 360 - 180)


def in_sec(d, s):
    return d is not None and (s[0] < d <= s[1] if s[0] <= s[1] else d > s[0] or d <= s[1])


try:
    from zoneinfo import ZoneInfo
    TZ = ZoneInfo('Europe/Vaduz')
except Exception:   # ohne Zeitzonendaten: Winterzeit
    TZ = None


def hm(t):
    import datetime as dt
    d = dt.datetime.fromtimestamp(t, TZ) if TZ else dt.datetime.utcfromtimestamp(t + 3600)
    return d.strftime('%d.%m. %H:%M')


def stationen():
    """id -> (Name, Netz, Föhnsektor oder None)"""
    out = {}
    for a, (n, th) in F.SMN.items():
        out[a] = (n, 'MeteoSchweiz', tuple(th['sec']) if th else None)
    for sid, (n, _h, w) in F.WR.items():
        out[sid] = (n, 'Wetterring', tuple(w['sec']) if w else None)
    return out


def pruefen(daten, jetzt):
    data, idx = F.laden(daten)
    ST = stationen()
    t_end = jetzt
    befunde = {}

    def add(sid, art, text, schwere='warn'):
        befunde.setdefault(sid, []).append({'art': art, 'text': text, 'schwere': schwere})

    # Föhnlage je 10-Minuten-Termin: an wie vielen Talstationen Föhn oder Föhnmischluft
    foehn_n = {}
    for sid in ST:
        for t, v in idx.get(sid, {}).items():
            if v is not None and v >= 1:
                foehn_n[t] = foehn_n.get(t, 0) + 1
    # mittlerer Wind ringsum (Median aller Stationen) je Termin
    wind_um = {}
    for sid in ST:
        for t, r in data.get(sid, {}).items():
            if r.get('FF') is not None:
                wind_um.setdefault(t, []).append(r['FF'])

    abruf = F.load_json(os.path.join(daten, 'wetterring-data', '_abruf.json'), {})
    for sid, (name, netz, sec) in ST.items():
        rows = data.get(sid, {})
        bekannt = F.DD_DEFEKT.get(sid)
        ab = abruf.get(sid) or {}
        if ab.get('fehler') and ab.get('seit') and t_end - ab['seit'] >= 30 * 60:
            add(sid, 'abruf', f"Station antwortet nicht ({ab['fehler']}) seit {hm(ab['seit'])}"
                + (f", letzter erfolgreicher Abruf {hm(ab['ok'])}." if ab.get('ok') else '.')
                + ' Meteobridge, Strom und Internetverbindung prüfen.')
            if not rows:
                continue
        if not rows:
            pfad = os.path.join(daten, 'wetterring-data', sid + '.csv') if netz == 'Wetterring' else F.smn_path(daten, sid)
            if os.path.exists(pfad) and os.path.getsize(pfad) > 200:
                add(sid, 'leer', 'Keine Messwerte in den letzten 36 Stunden.')
            continue
        ts = sorted(rows)
        last = ts[-1]
        grenze = 60 if netz == 'Wetterring' else 90
        if (t_end - last) / 60 > grenze and sid not in befunde:
            add(sid, 'still', f'Keine neuen Messwerte seit {hm(last)}.')
        w6 = [rows[t] for t in ts if t > last - 6 * H]
        w3 = [rows[t] for t in ts if t > last - 3 * H]
        w2 = [rows[t] for t in ts if t > last - 2 * H]

        # Windrichtung hängt
        dd = [r for r in w3 if r.get('DD') is not None and (r.get('FF') or 0) >= 1.5]
        if len(dd) >= 12:
            ref = dd[0]['DD']
            if max(ang(r['DD'], ref) for r in dd) <= 3:
                txt = f'Windrichtung seit 3 Stunden unverändert bei {round(ref)}°, obwohl Wind weht.'
                add(sid, 'dd_fest', txt + (' Bekannt, Ersatzregel aktiv.' if bekannt else ''), 'info' if bekannt else 'warn')

        # Windrichtung springt: bei mindestens 7 km/h Mittelwind ändern sich aufeinanderfolgende Zehnminutenwerte oft um mehr als 90°
        pr = [(x, y) for x, y in zip(w6, w6[1:]) if y['t'] - x['t'] == TEN and x.get('DD') is not None and y.get('DD') is not None
              and (x.get('FF') or 0) >= 2 and (y.get('FF') or 0) >= 2]
        if len(pr) >= 10:
            j = sum(1 for x, y in pr if ang(x['DD'], y['DD']) > 90)
            if j / len(pr) >= 0.25:
                txt = (f'Windrichtung springt: in {j} von {len(pr)} Zehnminutenschritten mit Wind änderte sie sich um mehr als 90°. '
                       'Windfahne oder Kabel prüfen.')
                add(sid, 'dd_springt', txt + (' Bekannt, Ersatzregel aktiv.' if bekannt else ''), 'info' if bekannt else 'warn')

        # Windrichtung passt nicht zur Föhnlage
        if sec:
            kand = [r for r in w3 if r.get('DD') is not None and (r.get('FX') or 0) * KMH >= 25
                    and foehn_n.get(r['t'], 0) - (1 if (idx.get(sid, {}).get(r['t']) or 0) >= 1 else 0) >= 3]
            if len(kand) >= 6:
                aus = [r for r in kand if not in_sec(r['DD'], sec)]
                if len(aus) / len(kand) >= 0.7:
                    mitte = sorted(r['DD'] for r in aus)[len(aus) // 2]
                    txt = (f'Bei Föhn an den Nachbarstationen und Böen über 25 km/h kam der Wind in {len(aus)} von {len(kand)} '
                           f'Zehnminutenwerten aus {round(mitte)}°, ausserhalb des Föhnsektors {sec[0]}–{sec[1]}°. '
                           'Windfahne oder Ausrichtung prüfen.')
                    add(sid, 'dd_foehn', txt + (' Bekannt, Ersatzregel aktiv.' if bekannt else ''), 'info' if bekannt else 'warn')

        # Böe kleiner als Mittelwind
        nb = [r for r in w6 if r.get('FX') is not None and r.get('FF') is not None and r['FX'] < r['FF'] - 0.5]
        if len(nb) >= 3:
            add(sid, 'boe', f'Böe in {len(nb)} Zehnminutenwerten der letzten 6 Stunden kleiner als der Mittelwind.')

        # eingefroren
        tu = [(r.get('T'), r.get('U')) for r in w3 if r.get('T') is not None and r.get('U') is not None]
        if len(tu) >= 16 and len(set(tu)) == 1:
            add(sid, 'eingefroren', f'Temperatur ({tu[0][0]} °C) und Feuchte ({round(tu[0][1])} %) seit 3 Stunden unverändert.')

        # Windmesser steht still
        ww = [r for r in w2 if r.get('FF') is not None]
        if len(ww) >= 10 and all((r['FF'] or 0) == 0 and (r.get('FX') or 0) == 0 for r in ww):
            um = [sorted(wind_um.get(r['t'], [0]))[len(wind_um.get(r['t'], [0])) // 2] for r in ww]
            if sorted(um)[len(um) // 2] >= 3:
                add(sid, 'wind_still', 'Windmesser zeigt seit 2 Stunden 0, während an den übrigen Stationen Wind weht (Vereisung oder Lager?).')

        # unmögliche Werte
        bad = []
        for r in w6:
            if r.get('U') is not None and (r['U'] > 100.5 or r['U'] < 1):
                bad.append(f"Feuchte {r['U']} %")
            if r.get('T') is not None and not -40 <= r['T'] <= 45:
                bad.append(f"Temperatur {r['T']} °C")
            if r.get('Q') is not None and not 940 <= r['Q'] <= 1070:
                bad.append(f"Luftdruck {r['Q']} hPa")
            for k in ('FF', 'FX'):
                if r.get(k) is not None and not 0 <= r[k] <= 70:
                    bad.append(f"Wind {round(r[k] * KMH)} km/h")
        if bad:
            add(sid, 'werte', f'Unmögliche Werte in den letzten 6 Stunden: {", ".join(sorted(set(bad))[:4])}.')

        # Temperatursprung
        spr = []
        for a, b in zip(w6, w6[1:]):
            if a.get('T') is not None and b.get('T') is not None and b['t'] - a['t'] == TEN and abs(b['T'] - a['T']) > 8:
                spr.append(b)
        if spr:
            add(sid, 'sprung', f'Temperatursprung über 8 K in 10 Minuten ({len(spr)}×, zuletzt {hm(spr[-1]["t"])}).')
    return ST, befunde


def main():
    ap = argparse.ArgumentParser(description='Plausibilitätsprüfung der Stationen')
    ap.add_argument('--daten', default='site')
    ap.add_argument('--zustand', default='site/wetterring-data/_plausi.json')
    ap.add_argument('--out', default='site/plausi.json')
    ap.add_argument('--jetzt', type=float, default=None, help=argparse.SUPPRESS)   # für Tests
    a = ap.parse_args()
    jetzt = a.jetzt or time.time()
    ST, bef = pruefen(a.daten, jetzt)
    Z = F.load_json(a.zustand, {})
    neu_z, out = {}, {}
    for sid, liste in bef.items():
        for b in liste:
            k = sid + '|' + b['art']
            neu_z[k] = Z.get(k, jetzt)
            b['seit'] = F.iso(int(neu_z[k]))
        out[sid] = {'name': ST[sid][0], 'netz': ST[sid][1], 'befunde': liste}
    F.save_json(a.zustand, neu_z)
    F.save_json(a.out, {'stand': F.iso(int(jetzt)), 'stationen': out, 'geprueft': len(ST)})
    n = sum(1 for s in out.values() for b in s['befunde'] if b['schwere'] == 'warn')
    print(f'Plausibilität: {len(ST)} Stationen geprüft, {n} Auffälligkeiten' + ''.join(
        f"\n  {s['name']}: {b['text']}" for s in out.values() for b in s['befunde']))
    return 0


if __name__ == '__main__':
    sys.exit(main())
