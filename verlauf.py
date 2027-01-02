"""
verlauf.py – kleiner, sparsamer Speicher der 10-Minuten-Werte aller Stationen für den Zeitraffer der Karte.

Je UTC-Tag eine Datei  JJJJ-MM-TT.json:
    {"tag": "2026-12-18", "t0": <Unix-Zeit 00:10 UTC>,
     "wb": {"w1732": ["Name", lat, lon], ...},          # Windbirds (Lage, damit sie auch offline zeichenbar sind)
     "s":  {"VAD": [[dd, ff, fx, i, r, t, p, q, u] oder 0, ... 144 Einträge], ...}}
    dd Windrichtung in Grad, ff Mittelwind und fx Böe in km/h (ganzzahlig), i Föhnindex 0/1/2, -1 = keine Einstufung,
    r Niederschlag der 10 Minuten in 0,1 mm, t Temperatur in 0,1 °C, p Stationsdruck und q Druck auf Meereshöhe in 0,1 hPa
    (seit 31.12.2026 zusätzlich u: relative Feuchte in %, als neuntes Feld)
    (fehlende Grössen: null; ältere Einträge haben nur die ersten vier Felder). Damit lassen sich Föhnindex,
    Föhntyp (Kammwind, Niederschlag), Druckdifferenz Lugano–Zürich und Luftmasse auch später noch auswerten.
    Eintrag k gehört zum 10-Minuten-Intervall, das um t0 + k·600 s endet (wie MeteoSchweiz).

Arbeitsordner (--arbeit, im Cache des Workflows): die laufenden Tage.
Ablage (--ablage, im Repository): abgeschlossene Tage, die nach dem Ausdünnen noch Werte enthalten.

Ausdünnen: Die letzten 48 Stunden bleiben immer vollständig (für den Föhnverlauf der Seite). Ältere Termine bleiben nur, wenn an irgendeiner Talstation mit Föhnindex (MeteoSchweiz oder Wetterring)
im Zeitraum von 12 Stunden davor bis 12 Stunden danach Föhnmischluft oder Föhn gemessen wurde. Alles andere
wird gelöscht, sobald diese 12 Stunden vorbei sind; Tage ohne Föhn verschwinden ganz.
"""
import argparse
import calendar
import glob
import json
import os
import sys
import time
import urllib.request

import foehn_faelle as F

TEN = 600
DAY = 86400
RAND = 12 * 3600            # 12 Stunden vor und nach Föhn behalten
SICHER = RAND + 3600        # erst ausdünnen, wenn auch verspätete MeteoSchweiz-Werte da sind
BEHALTEN = 50 * 3600        # die letzten 48 Stunden (plus Reserve) immer vollständig behalten
BOEIG_KMH = 40              # ab dieser Live-Böe die letzte Stunde aus dem Windbird-Archiv holen (Böenspitzen)
WB_STUNDEN = 48             # so weit zurück Windbird-Werte aus dem Archiv nachtragen
EXTRA = ['SAE', 'PMA', 'VLS', 'ILZ', 'DIS', 'AND', 'SBE', 'GRO']   # Berg-, Kamm- und Südstationen ohne Föhnindex
HANG = ['steg']            # Wetterring-Hangstationen ohne Föhnindex (nicht in den Föhnfällen, aber im Verlauf und auf «Föhnfall prüfen»)
BOX = dict(s=46.80, n=47.68, w=9.12, e=9.88)   # wie CFG.box in foehn-live.html
OWM = 'https://api.openwindmap.org/v1'


def tag_von(t):
    """Tag des Intervalls, das um t endet (00:00 gehört zum Vortag)"""
    return time.strftime('%Y-%m-%d', time.gmtime(t - 1))


def t0_von(tag):
    return calendar.timegm(time.strptime(tag, '%Y-%m-%d')) + TEN


def lesen(pfad):
    try:
        with open(pfad, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def schreiben(pfad, d):
    os.makedirs(os.path.dirname(pfad), exist_ok=True)
    # eine Zeile je Station: klein und für Git gut vergleichbar
    d = {k: v for k, v in d.items() if not k.startswith('_')}
    teile = ['{"tag": %s, "t0": %d,' % (json.dumps(d['tag']), d['t0']),
             ' "wb": %s,' % json.dumps(d.get('wb', {}), ensure_ascii=False, separators=(',', ':')),
             ' "s": {']
    st = sorted(d['s'])
    for k, sid in enumerate(st):
        teile.append('  %s: %s%s' % (json.dumps(sid), json.dumps(d['s'][sid], separators=(',', ':')), ',' if k < len(st) - 1 else ''))
    teile.append('}}')
    tmp = pfad + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        f.write('\n'.join(teile) + '\n')
    os.replace(tmp, pfad)


def leer(tag):
    return {'tag': tag, 't0': t0_von(tag), 'wb': {}, 's': {}}


def i0(v):
    return None if v is None else int(round(v))


class Speicher:
    def __init__(self, arbeit, ablage, jetzt):
        self.arbeit, self.ablage, self.tage, self.neu = arbeit, ablage, {}, set()
        self.grenze = jetzt - max(SICHER, BEHALTEN)      # bis hier ist alles endgültig beurteilt und darf ausgedünnt werden

    def endgueltig(self, tag):
        """Tag abgeschlossen: auch 12 Stunden nach seinem letzten Termin ist alles gemessen"""
        return t0_von(tag) + 143 * TEN + RAND <= self.grenze

    def tag(self, tag):
        if tag not in self.tage:
            self.tage[tag] = lesen(os.path.join(self.arbeit, tag + '.json')) or lesen(os.path.join(self.ablage, tag + '.json')) or leer(tag)
            self.tage[tag]['_arbeit'] = os.path.exists(os.path.join(self.arbeit, tag + '.json'))
        return self.tage[tag]

    def offen(self, d):
        """Noch veränderbar: nicht endgültig, oder eben erst endgültig geworden (liegt noch im Arbeitsordner)"""
        return d['_arbeit'] or not self.endgueltig(d['tag'])

    def wert(self, sid, t):
        d = self.tag(tag_von(t)); k = (t - d['t0']) // TEN
        a = d['s'].get(sid)
        return a[k] if a and 0 <= k < 144 and a[k] else None

    def setzen(self, sid, t, e, nur_leer=False):
        if self.endgueltig(tag_von(t)):
            return                          # abgeschlossene Tage nicht wieder auffüllen
        d = self.tag(tag_von(t))
        k = (t - d['t0']) // TEN
        if not 0 <= k < 144:
            return
        a = d['s'].setdefault(sid, [0] * 144)
        if nur_leer and a[k]:
            return
        if a[k] != e:
            a[k] = e
            self.neu.add(d['tag'])


def eintragen(S, data, idx, seit):
    """MeteoSchweiz und Wetterring aus den CSV-Dateien der Seite"""
    n = 0
    for sid, rows in data.items():
        ix = idx.get(sid, {})
        for t, r in rows.items():
            if t < seit or t % TEN:
                continue
            ff, fx, dd = r.get('FF'), r.get('FX'), r.get('DD')
            z = lambda k: i0(r[k] * 10) if r.get(k) is not None else None
            if ff is None and fx is None and r.get('Q') is None and r.get('R') is None:
                continue
            i = ix.get(t)
            e = [i0(dd), i0(ff * 3.6) if ff is not None else None, i0(fx * 3.6) if fx is not None else None,
                 -1 if i is None else int(i), z('R'), z('T'), z('P'), z('Q'),
                 i0(r['U']) if r.get('U') is not None else None]
            S.setzen(sid, t, e)
            n += 1
    return n


def holen(url, timeout=20):
    req = urllib.request.Request(url, headers={'User-Agent': 'foehn-live (wetterring.li)'})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode('utf-8'))


def iso_t(s):
    s = s.replace('Z', '+00:00')
    from datetime import datetime
    return int(datetime.fromisoformat(s).timestamp())


def slot_von(t):
    return -(-t // TEN) * TEN       # Ende des 10-Minuten-Intervalls


def windbirds(S, zustand, jetzt, owm=OWM):
    """Windbirds im Kartenausschnitt: aktueller Wert jedes Laufs, fehlende Stunden aus dem Archiv nachtragen"""
    j = holen(owm + '/live-with-meta/all')
    liste, boeig = [], []
    for d in j.get('data') or []:
        L = d.get('location') or {}
        la, lo = L.get('latitude'), L.get('longitude')
        if la is None or lo is None or not (BOX['s'] <= la <= BOX['n'] and BOX['w'] <= lo <= BOX['e']):
            continue
        sid = 'w%d' % d['id']
        name = ((d.get('meta') or {}).get('name')) or ('Station %d' % d['id'])
        liste.append((d['id'], sid, name, round(la, 4), round(lo, 4)))
        m = d.get('measurements') or {}
        if m.get('wind_speed_avg') is None or not m.get('date'):
            continue
        t = iso_t(m['date'])
        if jetzt - t > 3600:
            continue
        s = slot_von(t)
        if not S.endgueltig(tag_von(s)):
            S.tag(tag_von(s))['wb'][sid] = [name, round(la, 4), round(lo, 4)]
        e = [i0(m.get('wind_heading')), i0(m['wind_speed_avg']), i0(m.get('wind_speed_max')), -1]
        alt = S.wert(sid, s)                        # Böe: Höchstwert im 10-Minuten-Intervall behalten (1.1.2027)
        if alt and alt[2] is not None and (e[2] is None or alt[2] > e[2]):
            e[2] = alt[2]
        S.setzen(sid, s, e)
        if (e[2] or 0) >= BOEIG_KMH:
            boeig.append((d['id'], sid, name, round(la, 4), round(lo, 4)))
    # Bei kräftigen Böen (Wunsch vom 1.1.2027): die letzte gute Stunde aus dem Archiv holen und die höchste Böe je
    # 10-Minuten-Intervall übernehmen. Der Live-Wert ist nur eine Momentaufnahme je Lauf; so gehen Spitzen zwischen
    # zwei Läufen (z. B. 99 km/h an St. Katrinabrunna) nicht verloren – für Verlauf, Spitzenböe und ntfy-Meldungen.
    for wid, sid, name, la, lo in boeig:
        try:
            ab = time.strftime('%Y-%m-%dT%H:%M', time.gmtime(jetzt - 75 * 60))
            h = holen('%s/archive/%d?start=%s&stop=now' % (owm, wid, ab), timeout=20)
        except Exception as e:
            print('Windbird %s: Archiv (letzte Stunde) nicht erreichbar (%s)' % (name, e))
            continue
        mx = {}
        for r in h.get('data') or []:
            if len(r) < 7 or r[5] is None:
                continue
            q = slot_von(iso_t(r[0])); mx[q] = max(mx.get(q, 0), r[5])
        for q, v in mx.items():
            alt = S.wert(sid, q)
            if alt and (alt[2] is None or i0(v) > alt[2]):
                S.setzen(sid, q, [alt[0], alt[1], i0(v), alt[3] if len(alt) > 3 else -1])
    # Archiv: höchstens alle 6 Stunden je Windbird, wenn in den letzten 48 Stunden Werte fehlen
    zuletzt = zustand.setdefault('wb_archiv48', {})   # eigener Schlüssel: seit dem 48-h-Fenster neu zählen
    zustand.pop('wb_archiv', None)
    nachgetragen = 0
    for wid, sid, name, la, lo in liste:
        if jetzt - zuletzt.get(sid, 0) < 6 * 3600:
            continue
        vorhanden = 0
        for k in range(WB_STUNDEN * 6):
            t = slot_von(jetzt) - k * TEN
            d = S.tag(tag_von(t)); a = d['s'].get(sid)
            if a and a[(t - d['t0']) // TEN]:
                vorhanden += 1
        zuletzt[sid] = jetzt
        if vorhanden >= WB_STUNDEN * 6 - 14:
            continue
        try:
            ab = time.strftime('%Y-%m-%dT%H:%M', time.gmtime(jetzt - (WB_STUNDEN + 1) * 3600))   # UTC
            h = holen('%s/archive/%d?start=%s&stop=now' % (owm, wid, ab), timeout=40)
        except Exception as e:
            print('Windbird %s: Archiv nicht erreichbar (%s)' % (name, e))
            continue
        agg = {}
        for r in h.get('data') or []:
            if len(r) < 7 or r[4] is None:
                continue
            s = slot_von(iso_t(r[0]))
            a = agg.setdefault(s, [None, [], None])
            a[0] = r[6] if r[6] is not None else a[0]
            a[1].append(r[4])
            a[2] = r[5] if a[2] is None or (r[5] is not None and r[5] > a[2]) else a[2]
        for s, (dd, avg, mx) in agg.items():
            if S.endgueltig(tag_von(s)):
                continue
            S.tag(tag_von(s))['wb'][sid] = [name, la, lo]
            S.setzen(sid, s, [i0(dd), i0(sum(avg) / len(avg)), i0(mx), -1], nur_leer=True)
            nachgetragen += 1
    return len(liste), nachgetragen


def foehnzeiten(S):
    """Alle Termine mit Föhnmischluft oder Föhn an einer Station mit Föhnindex"""
    mit_index = set(F.WR) | {a for a, (_, th) in F.SMN.items()}
    out = []
    for d in S.tage.values():
        for sid, a in d['s'].items():
            if sid not in mit_index:
                continue
            for k, e in enumerate(a):
                if e and e[3] is not None and e[3] >= 1:
                    out.append(d['t0'] + k * TEN)
    return sorted(set(out))


def ausduennen(S, jetzt):
    """Termine ohne Föhn in ±12 h löschen, sobald sie endgültig beurteilt werden können"""
    # alle Tage laden, die für die Beurteilung nötig sind (die jeweils angrenzenden)
    for tag in list(S.tage):
        for dt in (-DAY, DAY):
            S.tag(tag_von(t0_von(tag) + dt))
    fz = foehnzeiten(S)
    import bisect
    grenze = S.grenze
    geloescht = 0
    for d in S.tage.values():
        if not S.offen(d):
            continue                        # bereits ausgedünnte Tage der Ablage nicht nochmals anfassen
        for sid, a in list(d['s'].items()):
            for k, e in enumerate(a):
                t = d['t0'] + k * TEN
                if not e or t > grenze:
                    continue
                j = bisect.bisect_left(fz, t - RAND)
                if j < len(fz) and fz[j] <= t + RAND:
                    continue
                a[k] = 0
                geloescht += 1
                S.neu.add(d['tag'])
            if not any(a):
                del d['s'][sid]
                S.neu.add(d['tag'])
        d['wb'] = {k: v for k, v in d['wb'].items() if k in d['s']}
    return geloescht


def speichern(S, jetzt):
    """Laufende Tage in den Arbeitsordner, abgeschlossene in die Ablage (nur wenn noch Werte übrig sind)"""
    ablage = []
    for tag, d in S.tage.items():
        pa, pb = os.path.join(S.arbeit, tag + '.json'), os.path.join(S.ablage, tag + '.json')
        if S.endgueltig(tag):
            if not S.offen(d):
                continue                    # liegt schon unverändert in der Ablage
            if d['s']:
                schreiben(pb, d); ablage.append(tag)
            elif os.path.exists(pb):
                os.remove(pb); ablage.append(tag)
            if os.path.exists(pa):
                os.remove(pa)
        elif tag in S.neu or (d['s'] and not os.path.exists(pa)):
            if d['s']:
                schreiben(pa, d)
            elif os.path.exists(pa):
                os.remove(pa)
    return ablage


def seite(arbeit, ablage, out, tage=45):
    """Für die Seite: Tagesdateien und ein Verzeichnis der vorhandenen Tage"""
    os.makedirs(out, exist_ok=True)
    vorhanden = {}
    for ordner in (ablage, arbeit):          # Arbeitsordner zuletzt: neuer
        for p in glob.glob(os.path.join(ordner, '????-??-??.json')):
            vorhanden[os.path.basename(p)[:-5]] = p
    import shutil
    for tag, p in vorhanden.items():
        shutil.copyfile(p, os.path.join(out, tag + '.json'))
    with open(os.path.join(out, 'index.json'), 'w', encoding='utf-8') as f:
        json.dump({'tage': sorted(vorhanden), 'stand': int(time.time())}, f)
    return len(vorhanden)


def main():
    ap = argparse.ArgumentParser(description='10-Minuten-Verlauf aller Stationen speichern und ausdünnen')
    ap.add_argument('--daten', default='site')
    ap.add_argument('--arbeit', default='site/wetterring-data/verlauf')
    ap.add_argument('--ablage', default='faelle/verlauf')
    ap.add_argument('--seite', default=None, help='Ausgabeordner für die Seite (z. B. site/verlauf)')
    ap.add_argument('--ohne-windbirds', action='store_true')
    ap.add_argument('--jetzt', type=int, default=None, help=argparse.SUPPRESS)   # für Tests
    ap.add_argument('--owm', default=OWM, help=argparse.SUPPRESS)
    a = ap.parse_args()
    jetzt = a.jetzt or int(time.time())
    S = Speicher(a.arbeit, a.ablage, jetzt)
    for p in glob.glob(os.path.join(a.arbeit, '????-??-??.json')):
        S.tag(os.path.basename(p)[:-5])
    zpfad = os.path.join(a.arbeit, '_zustand.json')
    zustand = lesen(zpfad) or {}

    data, idx = F.laden(a.daten, EXTRA)
    for sid in HANG:
        data[sid] = F.parse_csv(os.path.join(a.daten, 'wetterring-data', sid + '.csv'))
    n = eintragen(S, data, idx, jetzt - 2 * DAY)
    print('Verlauf: %d Werte MeteoSchweiz/Wetterring' % n)
    if not a.ohne_windbirds:
        try:
            nw, nb = windbirds(S, zustand, jetzt, a.owm)
            print('Verlauf: %d Windbirds, %d Werte aus dem Archiv nachgetragen' % (nw, nb))
        except Exception as e:
            print('Verlauf: Windbirds nicht erreichbar (%s)' % e)
    g = ausduennen(S, jetzt)
    ab = speichern(S, jetzt)
    os.makedirs(a.arbeit, exist_ok=True)
    with open(zpfad, 'w') as f:
        json.dump(zustand, f)
    print('Verlauf: %d Termine ohne Föhn gelöscht, Ablage geändert: %s' % (g, ', '.join(ab) or '–'))
    if a.seite:
        print('Verlauf: %d Tage für die Seite' % seite(a.arbeit, a.ablage, a.seite))
    return 0


if __name__ == '__main__':
    sys.exit(main())
