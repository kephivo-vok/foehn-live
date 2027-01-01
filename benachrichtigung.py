#!/usr/bin/env python3
"""Benachrichtigungen über ntfy bei Sturmböen und starkem Mittelwind, je Station einzeln.

Regeln (Wunsch von Kenny Vogt, 30.12.2026):
  Böe:        erste Meldung des Tages, sobald an der Station eine Böe über 75 km/h gemessen wird (Zeit und Böenspitze);
              danach jedes Mal, wenn der bisher höchste Wert des Tages an dieser Station übertroffen wird.
  Mittelwind: erste Meldung, sobald das 10-Minuten-Mittel über 80 km/h liegt; danach jedes Mal, wenn der bisher
              höchste 10-Minuten-Mittelwind des Tages übertroffen wird.
Tag = Kalendertag in Liechtenstein (Europe/Vaduz). Gezählt werden alle Messwerte des Tages, auch die unter der Schwelle.
Kommen in einem Durchlauf mehrere neue Höchstwerte zusammen (z. B. MeteoSchweiz liefert mehrere 10-Minuten-Werte auf
einmal), gibt es eine Meldung mit dem höchsten Wert.

Stationen: MeteoSchweiz im Tal (Güttingen bis Chur), alle Wetterring-Stationen und die Windbirds der Karte (Werte aus
dem Verlauf, wetterring-data/verlauf, von verlauf.py). Bei Werten über die Export-Schnittstelle des Wetterrings und
bei Windbirds (nur kurze Mittel, kein echtes 10-Minuten-Mittel) gibt es nur Böen-Meldungen.
Unplausible Werte (Böe über 200 km/h, Mittelwind über 150 km/h) werden nicht gemeldet.

Kanal: ntfy (https://ntfy.sh). Das Thema steht im GitHub-Geheimnis NTFY_TOPIC (Umgebungsvariable); fehlt es, wird
nur protokolliert. Zustand (Tageshöchstwerte, schon gemeldet): wetterring-data/_ntfy.json.
Beim allerersten Lauf werden die Tageswerte nur übernommen, nicht gemeldet (kein Schwall alter Meldungen).

Föhnfall beendet (Wunsch vom 31.12.2026): Sobald ein Föhnfall abgeschlossen ist (neu in faelle/foehnfaelle.json, kein
Verdachtsfall), kommt eine Meldung mit Link auf die Seite «Föhnfall prüfen» (pruefen.html?fall=…). Dort setzt der Nutzer
Beginn und Ende je Station von Hand. Schon vorhandene Fälle werden beim ersten Mal nur vorgemerkt.
Seit den Föhnfällen je Station (stationsfaelle.py, Wunsch vom 31.12.2026) kommt die Meldung je abgeschlossenem Ereignis
(überlappende Fälle aller Stationen), also auch, wenn der Föhn nur im Churer Rheintal oder weiter unten im Tal wehte.

Windbirds mit Referenzstation (St. Katrinabrunna, Churerstrasse, Wangs, Chur 80 m; Wunsch vom 1.1.2027): Hinweis
«Föhn geschätzt, bestätigt durch …», wenn der Wind aus dem Föhnsektor kommt und die Referenzstation Föhn misst; dann
heisst die Meldung «Föhnsturm». Sonst «unbestätigt» bzw. «kein Föhn (Windrichtung)».

Föhndurchbruch (Wunsch vom 31.12.2026): Meldung, sobald in Vaduz, Balzers Oksaboda oder Balzers Mäls laut Föhnindex
(Messung) Föhn weht, nachdem dort mindestens 3 Stunden kein Föhn gemessen wurde. Liegt bei einer Sturmböe (über 75 km/h)
an der Station Föhn oder Föhnmischluft vor, heisst die Meldung «Föhnsturm» statt «Sturmböe».
Sturmböen und starker Mittelwind werden immer gemeldet, auch ohne Föhn (Wunsch vom 31.12.2026); jede Meldung nennt
dann den gemessenen Zustand: «Föhn», «Föhnmischluft» oder «kein Föhn» (Stationen ohne Föhnindex: kein Hinweis).

Aufruf: python3 benachrichtigung.py --daten site [--faelle faelle/foehnfaelle.json] [--test]
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import urllib.request
from zoneinfo import ZoneInfo

import foehn_faelle as ff
from windbird_pruefung import REGELN as WB_REGELN

TZ = ZoneInfo('Europe/Vaduz')
BOE_KMH = 75.0
MITTEL_KMH = 80.0
MAX_BOE, MAX_MITTEL = 200.0, 150.0          # darüber: Messfehler, keine Meldung
SEITE = 'https://kephivo-vok.github.io/foehn-live/'
STATIONEN = {**{a: (n, 'MeteoSchweiz') for a, (n, _) in ff.SMN.items()},
             **{s: (v[0], 'Wetterring') for s, v in ff.WR.items()},
             'steg': ('Steg', 'Wetterring')}


def lokal(t):
    return dt.datetime.fromtimestamp(t, TZ)


def senden(topic, titel, text, prio=3, tags=('dash',), click=SEITE):
    if not topic:
        print('  (ohne NTFY_TOPIC, nicht gesendet):', titel, '–', text)
        return True
    body = json.dumps({'topic': topic, 'title': titel, 'message': text, 'priority': prio, 'tags': list(tags),
                       'click': click}).encode('utf-8')
    req = urllib.request.Request('https://ntfy.sh/', data=body, headers={'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            ok = 200 <= r.status < 300
    except Exception as e:  # Netzfehler: beim nächsten Lauf erneut
        print('  ntfy nicht erreichbar:', e)
        return False
    print('  gesendet:', titel, '–', text)
    return ok


DURCH = ['VAD', 'balzers-oksaboda', 'balzers-maels']   # Stationen für die Meldung «Föhndurchbruch»
RUHE = 3 * 3600                                          # so lange vorher kein Föhn, damit es ein neuer Durchbruch ist


def durchbruch_melden(topic, idx, zustand, erstlauf, jetzt):
    """Föhndurchbruch je Station: jüngster Föhnindex (höchstens 60 Minuten alt) = Föhn (2), davor 3 Stunden kein Föhn."""
    z = zustand.setdefault('_durch', {})
    for sid in DURCH:
        I = idx.get(sid) or {}
        ts = sorted(t for t, v in I.items() if v is not None)
        if not ts or jetzt - ts[-1] > 3600:
            continue
        t_last = ts[-1]
        if I[t_last] != 2:
            continue
        # Beginn der laufenden Föhnphase (zusammenhängende Termine mit Föhn, Lücken bis 20 Minuten überbrückt)
        k = len(ts) - 1
        while k > 0 and I[ts[k - 1]] == 2 and ts[k] - ts[k - 1] <= 1200:
            k -= 1
        beginn = ts[k]
        if z.get(sid) == beginn:
            continue                                   # schon gemeldet
        vorher = [t for t in ts if beginn - RUHE <= t < beginn]
        neu = not any(I[t] == 2 for t in vorher) and len(vorher) >= 6   # 3 h ohne Föhn (mind. 6 Werte vorhanden)
        if erstlauf or not neu:
            z[sid] = beginn                            # nur vormerken
            continue
        name = STATIONEN.get(sid, (sid,))[0]
        if senden(topic, f'Föhndurchbruch in {name}', f'Föhn gemessen ab {lokal(beginn).strftime("%H:%M")} Uhr '
                  f'(Föhnindex {"MeteoSchweiz" if sid == "VAD" else "Wetterring"}).', 4, ('dash',)):
            z[sid] = beginn


def foehn_zustand(I, t):
    """Föhnindex zum 10-Minuten-Termin (oder bis 30 Minuten davor): 0 kein Föhn, 1 Föhnmischluft, 2 Föhn, None unbekannt"""
    if not I:
        return None
    b = t // 600 * 600
    for k in (b, b - 600, b - 1200, b - 1800):
        if I.get(k) is not None:
            return int(I[k])
    return None


ZUSTAND_TXT = {0: 'kein Föhn', 1: 'Föhnmischluft', 2: 'Föhn'}


def wb_foehn(sid, dd, idx, t):
    """Windbird mit Referenzstation (Wunsch vom 1.1.2027): (Zustand 0/2 oder None, Hinweistext).
    Föhn geschätzt, wenn der Wind aus dem Föhnsektor kommt und eine Referenzstation mit Föhnindex Föhn oder
    Föhnmischluft misst; im Sektor ohne Föhn an der Referenz: unbestätigt."""
    rg = WB_REGELN.get(sid)
    if not rg or dd is None:
        return None, None
    a, b = rg['sektor']
    if not a <= dd <= b:
        return 0, 'kein Föhn (Windrichtung)'
    refs = [foehn_zustand(idx.get(r), t) for r in rg['ref']]
    v = max([x for x in refs if x is not None], default=None)
    if v is None:
        return None, f'Föhn geschätzt, Referenz {rg["ref_name"]} ohne Daten'
    if v >= 1:
        return 2, f'Föhn geschätzt, bestätigt durch {rg["ref_name"]}'
    return None, f'Föhn unbestätigt: {rg["ref_name"]} ohne Föhn'


def windbirds(daten, jetzt):
    """Windbirds aus dem Verlauf (UTC-Tagesdateien): {Kennung: (Name, {t: Zeile mit FF/FX in m/s})}."""
    out = {}
    for d in (jetzt - 86400, jetzt):
        tag = dt.datetime.fromtimestamp(d, dt.timezone.utc).date().isoformat()
        j = ff.load_json(os.path.join(daten, 'wetterring-data', 'verlauf', tag + '.json'), None)
        if not j:
            continue
        for sid, a in (j.get('s') or {}).items():
            if sid not in (j.get('wb') or {}):
                continue
            name, rows = out.setdefault(sid, (j['wb'][sid][0].replace('Föhn-Messstation ', ''), {}))
            for k, e in enumerate(a):
                if e and len(e) >= 3:
                    rows[j['t0'] + k * 600] = {'FF': None if e[1] is None else e[1] / 3.6,
                                               'FX': None if e[2] is None else e[2] / 3.6, 'DD': e[0]}
    return out


def tagesmax(rows, tag, feld, grenze):
    """Höchster Wert (km/h) des Tages und seine Zeit aus {t: Zeile}."""
    best = None
    for t, r in rows.items():
        v = r.get(feld)
        if v is None or lokal(t).date().isoformat() != tag:
            continue
        kmh = v * 3.6
        if kmh > grenze:
            continue
        if best is None or kmh > best[0]:
            best = (kmh, t)
    return best


def faelle_melden(topic, liste, zustand):
    """Meldung mit Link zur Prüfseite, sobald ein neuer Föhnfall abgeschlossen ist"""
    faelle = [c for c in (ff.load_json(liste, []) or []) if c.get('id') and not c.get('verdacht')]
    z = zustand.get('_faelle')
    if z is None:                                  # erstes Mal: vorhandene Fälle nur vormerken
        zustand['_faelle'] = sorted(c['id'] for c in faelle)
        return
    for c in sorted(faelle, key=lambda c: c['id']):
        if c['id'] in z:
            continue
        b = dt.datetime.strptime(c['beginn'], '%Y-%m-%dT%H:%MZ').replace(tzinfo=dt.timezone.utc).astimezone(TZ)
        e = dt.datetime.strptime(c['ende'], '%Y-%m-%dT%H:%MZ').replace(tzinfo=dt.timezone.utc).astimezone(TZ)
        sb = c.get('spitzenboe') or {}
        text = (f"{b.strftime('%d.%m.')} {b.strftime('%H:%M')}–{e.strftime('%H:%M')} Uhr, {str(c.get('dauer_h', '')).replace('.', ',')} h"
                + (f", Spitzenböe {sb.get('kmh')} km/h in {sb.get('station')}" if sb.get('kmh') else '')
                + '. Bitte Beginn und Ende je Station prüfen (Link antippen).')
        if senden(topic, 'Föhnfall beendet – bitte prüfen', text, 3, ('memo',), SEITE + 'pruefen.html?fall=' + c['id']):
            z.append(c['id'])
    zustand['_faelle'] = z[-200:]


STUFE_TXT = {3: 'Föhnsturm', 4: 'orkanartig', 5: 'Föhnorkan', 6: 'extremer Föhnorkan'}


def ereignisse_melden(topic, pfad, zustand):
    """Meldung mit Link zur Prüfseite je abgeschlossenem Föhnereignis (Föhnfälle je Station, auch ausserhalb Liechtensteins)"""
    j = ff.load_json(pfad, None)
    if not j:
        return
    ev = [e for e in j.get('ereignisse', []) if e.get('abgeschlossen')]
    z = zustand.get('_ereignisse')
    if z is None:                                  # erstes Mal: vorhandene Ereignisse nur vormerken
        zustand['_ereignisse'] = sorted(e['id'] for e in ev)
        return
    for e in sorted(ev, key=lambda e: e['id']):
        if e['id'] in z:
            continue
        b = dt.datetime.strptime(e['beginn'], '%Y-%m-%dT%H:%MZ').replace(tzinfo=dt.timezone.utc).astimezone(TZ)
        en = dt.datetime.strptime(e['ende'], '%Y-%m-%dT%H:%MZ').replace(tzinfo=dt.timezone.utc).astimezone(TZ)
        st = e.get('stationen', [])
        def kurz(x):
            h = str(round(x['foehn_h'] + x['mischluft_h'], 1)).replace('.', ',')
            zus = [STUFE_TXT[x['stufe_max']]] if x.get('stufe_max') in STUFE_TXT else []
            if x.get('boe_kmh'):
                zus.append(f"{x['boe_kmh']} km/h")
            return f"{x['name']} {h} h" + (f" ({', '.join(zus)})" if zus else '')
        text = (f"{b.strftime('%d.%m.')} {b.strftime('%H:%M')}–{en.strftime('%d.%m. ' if en.date() != b.date() else '')}{en.strftime('%H:%M')} Uhr, "
                f"{len(st)} Station{'' if len(st) == 1 else 'en'}: " + '; '.join(kurz(x) for x in st[:6])
                + (f" und {len(st) - 6} weitere" if len(st) > 6 else '')
                + ('. Verdachtsfall: Föhn ohne Südüberdruck' if e.get('verdacht') else '')
                + '. Bitte Beginn und Ende je Station prüfen (Link antippen).')
        if senden(topic, 'Föhnfall beendet – bitte prüfen', text, 3, ('memo',), SEITE + 'pruefen.html?fall=' + e['id']):
            z.append(e['id'])
    zustand['_ereignisse'] = z[-300:]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--daten', default='site')
    ap.add_argument('--test', action='store_true', help='nur eine Testmeldung senden')
    ap.add_argument('--faelle', help='Liste der Föhnfälle Liechtensteins (nur noch, wenn --stationsfaelle fehlt)')
    ap.add_argument('--stationsfaelle', help='Föhnfälle je Station mit Ereignissen (für die Meldung «Föhnfall beendet»)')
    ap.add_argument('--bericht', action='store_true', help='Tagesbericht senden (Titel und Text aus BERICHT_TITEL, BERICHT_TEXT)')
    a = ap.parse_args()
    topic = os.environ.get('NTFY_TOPIC', '').strip()
    if a.bericht:                                  # Tagesbericht der täglichen Kontrolle
        titel = (os.environ.get('BERICHT_TITEL') or 'Föhn live: Tagesbericht').strip()[:120]
        text = (os.environ.get('BERICHT_TEXT') or '').strip()[:3500]
        if not text:
            print('Kein Text für den Tagesbericht.'); return 1
        return 0 if senden(topic, titel, text, 2, ('clipboard',)) and topic else 1
    if a.test:
        ok = senden(topic, 'Föhn live: Test', 'Die Benachrichtigungen kommen an. Gemeldet werden Böen über 75 km/h '
                    'und ein 10-Minuten-Mittel über 80 km/h, danach jeder neue Tageshöchstwert der Station.', 3, ('white_check_mark',))
        return 0 if ok and topic else 1

    pfad = os.path.join(a.daten, 'wetterring-data', '_ntfy.json')
    zustand = ff.load_json(pfad, None)
    erstlauf = zustand is None
    zustand = zustand or {}
    abruf = ff.load_json(os.path.join(a.daten, 'wetterring-data', '_abruf.json'), {})
    heute = dt.datetime.now(TZ).date().isoformat()

    try:                                           # gemessener Föhnindex (wie bei den Föhnfällen)
        _, idx = ff.laden(a.daten)
    except Exception as e:
        print('Föhnindex nicht verfügbar:', e); idx = {}
    jetzt_s = int(dt.datetime.now(dt.timezone.utc).timestamp())
    wb = windbirds(a.daten, jetzt_s)
    alle = {**{sid: (n, q, None) for sid, (n, q) in STATIONEN.items()}, **{sid: (n, 'Windbird', r) for sid, (n, r) in wb.items()}}
    for sid, (name, quelle, rows) in alle.items():
        if rows is None:
            rows = ff.parse_csv(ff.smn_path(a.daten, sid) if quelle == 'MeteoSchweiz'
                                else os.path.join(a.daten, 'wetterring-data', sid + '.csv'))
        z = zustand.get(sid)
        neu_station = z is None
        if z is None or z.get('tag') != heute:
            z = {'tag': heute, 'boe': 0.0, 'mittel': 0.0}
        export = (abruf.get(sid) or {}).get('quelle') == 'export' or quelle == 'Windbird'
        arten = [('boe', 'FX', BOE_KMH, MAX_BOE)] + ([] if export else [('mittel', 'FF', MITTEL_KMH, MAX_MITTEL)])
        for art, feld, schwelle, grenze in arten:
            m = tagesmax(rows, heute, feld, grenze)
            if m is None:
                continue
            wert, t = m
            alt = z.get(art, 0.0)
            if round(wert) <= round(alt):
                continue
            if erstlauf or neu_station or wert <= schwelle:
                z[art] = wert                     # nur übernehmen
                continue
            zeit = lokal(t).strftime('%H:%M')
            erst = alt <= schwelle
            if quelle == 'Windbird':
                fi, hinweis = wb_foehn(sid, (rows.get(t) or {}).get('DD'), idx, t)
            else:
                fi = foehn_zustand(idx.get(sid), t)
                hinweis = ZUSTAND_TXT.get(min(fi, 2)) if fi is not None else None
            zus = f' · {hinweis}' if hinweis else ''
            if art == 'boe':
                art_txt = 'Föhnsturm' if fi is not None and fi >= 1 else 'Sturmböe'
                titel = (f'{art_txt} in {name}: {round(wert)} km/h' if erst else f'{name}: neue Tagesspitze {round(wert)} km/h') + \
                        (' (kein Föhn)' if fi == 0 else '')
                text = (f'Böenspitze {round(wert)} km/h um {zeit} Uhr ({quelle})' +
                        ('' if erst else f', bisher {round(alt)} km/h') + zus)
            else:
                titel = (f'Mittelwind über 80 km/h in {name}: {round(wert)} km/h' if erst
                         else f'{name}: neuer Höchstwert Mittelwind {round(wert)} km/h') + (' (kein Föhn)' if fi == 0 else '')
                text = (f'10-Minuten-Mittel {round(wert)} km/h um {zeit} Uhr ({quelle})' +
                        ('' if erst else f', bisher {round(alt)} km/h') + zus)
            if senden(topic, titel, text, 4 if erst else 3):
                z[art] = wert                     # nur bei Erfolg, sonst beim nächsten Lauf erneut
        zustand[sid] = z

    if idx:
        durchbruch_melden(topic, idx, zustand, erstlauf, jetzt_s)
    if a.stationsfaelle and os.path.exists(a.stationsfaelle):
        ereignisse_melden(topic, a.stationsfaelle, zustand)
    elif a.faelle:
        faelle_melden(topic, a.faelle, zustand)
    ff.save_json(pfad, zustand)
    if erstlauf:
        print('Erster Lauf: Tageshöchstwerte übernommen, keine Meldungen.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
