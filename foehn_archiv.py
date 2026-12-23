#!/usr/bin/env python3
"""Föhn-Archiv für Statistik und Modellkontrolle.

1) Stundenarchiv (laufend, aus foehn_faelle.py aufgerufen):
   faelle/archiv/JJJJ.json  {"tage": {"JJJJ-MM-TT": {Station: {"n": "…", "f": "…", "m": "…", "g": Böe}}}}
   Je Station und Tag drei Zeichenketten mit 24 Zeichen (eine je Stunde, UTC):
     n = Anzahl gültiger 10-Minuten-Werte (0–6), f = davon mit Föhn (Index 2), m = mit Föhnmischluft (Index 1)
     '-' = keine Daten.  g = höchste Böe des Tages in km/h.
   Föhnstunden = Summe(f) / 6, gleich wie «Föhnstunden letzte 24 h» auf der Seite.

   Daten vor dem Start der Seite (foehn_faelle.START, 18.12.2026 00:00 Uhr Ortszeit) werden nie eingetragen.

2) Rückwirkend (--rueckwirkend): MeteoSchweiz-Stationen ab 1. Januar des laufenden Jahres aus den
   «recent»-Dateien von MeteoSchweiz (offizieller Föhnindex, sonst eigene Berechnung nach Dürr 2008).
   Läuft nur einmal pro Jahr (Vermerk im Archiv).

3) Langjähriges Mittel Vaduz (--klima): Föhnstunden je Monat aus den 10-Minuten-Daten von MeteoSchweiz
   seit 2000, abgelegt in faelle/klima-vaduz.json. Wird neu erstellt, wenn älter als 30 Tage.

Nur Python-Standardbibliothek.
"""
import argparse
import calendar
import json
import os
import sys
import time
import urllib.request

import foehn_faelle as ff

TEN, H = 600, 3600
OGD = 'https://data.geo.admin.ch/ch.meteoschweiz.ogd-smn/%s/ogd-smn_%s_t_%s.csv'


# ---------------------------------------------------------------- Ablage
def _leer():
    return {'n': '-' * 24, 'f': '-' * 24, 'm': '-' * 24, 'g': None}


def laden(pfad):
    return ff.load_json(pfad, {'tage': {}, 'meta': {}})


def speichern(pfad, arch):
    arch['tage'] = dict(sorted(arch['tage'].items()))
    d = os.path.dirname(pfad)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = pfad + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        # ein Tag je Zeile: lesbar und mit kleinen Änderungen im Verlauf
        f.write('{"meta":' + json.dumps(arch.get('meta', {}), ensure_ascii=False) + ',\n"tage":{\n')
        tage = list(arch['tage'].items())
        for i, (tag, st) in enumerate(tage):
            f.write(json.dumps(tag) + ':' + json.dumps(st, ensure_ascii=False, separators=(',', ':'))
                    + (',\n' if i < len(tage) - 1 else '\n'))
        f.write('}}\n')
    os.replace(tmp, pfad)


def stunden(idx_st, roh_st, t_von=None, t_bis=None):
    """Föhnindex und Messwerte einer Station -> {(tag, stunde): [n, f, m, böe_m_s]}"""
    out = {}
    for t, i in idx_st.items():
        if (t_von and t < t_von) or (t_bis and t > t_bis):
            continue
        # 10-Minuten-Wert mit Zeitstempel t gilt für das Intervall (t-10 min, t]; der Wert um hh:00 gehört zur Stunde davor
        tt = t - 1
        tm = time.gmtime(tt)
        k = (time.strftime('%Y-%m-%d', tm), tm.tm_hour)
        a = out.setdefault(k, [0, 0, 0, None])
        if i is not None:
            a[0] += 1
            if i == 2:
                a[1] += 1
            elif i == 1:
                a[2] += 1
        r = roh_st.get(t)
        if r and r.get('FX') is not None and (a[3] is None or r['FX'] > a[3]):
            a[3] = r['FX']
    return out


def eintragen(archive, sid, std, nur_besser=True):
    """Stundenwerte einer Station in die Jahresarchive übernehmen. archive: {jahr: arch}"""
    n_neu = 0
    tage_g = {}
    for (tag, h), (n, f, m, g) in std.items():
        arch = archive.get(tag[:4])
        if arch is None:
            continue
        if calendar.timegm(time.strptime(tag, '%Y-%m-%d')) + h * H < ff.START:   # vor dem Start der Seite: nichts eintragen
            continue
        st = arch['tage'].setdefault(tag, {}).setdefault(sid, _leer())
        alt = st['n'][h]
        alt_n = -1 if alt == '-' else int(alt)
        if n == 0 and alt_n >= 0:
            continue
        if nur_besser and n < alt_n:
            continue
        for key, v in (('n', n), ('f', f), ('m', m)):
            s = st[key]
            st[key] = s[:h] + (str(min(6, v)) if n > 0 else '-') + s[h + 1:]
        if g is not None:
            tage_g[(tag, sid)] = max(tage_g.get((tag, sid), 0), round(g * 3.6))
        n_neu += 1
    for (tag, sid2), g in tage_g.items():
        st = archive[tag[:4]]['tage'][tag][sid2]
        st['g'] = g if st.get('g') is None else max(st['g'], g)
    return n_neu


def namen():
    return {sid: n for sid, (n, _) in ff.STNAMES.items()}


def update(archiv_dir, data, idx):
    """Aus foehn_faelle.py: alle Stationen der aktuellen Messdaten ins Archiv."""
    jahre = set()
    for st in idx.values():
        for t in st:
            jahre.add(time.strftime('%Y', time.gmtime(t - 1)))
    archive = {j: laden(os.path.join(archiv_dir, j + '.json')) for j in jahre}
    n = 0
    for sid in ff.STNAMES:
        if sid in idx:
            n += eintragen(archive, sid, stunden(idx[sid], data.get(sid, {})))
    for j, arch in archive.items():
        arch.setdefault('meta', {})['stationen'] = namen()
        arch['meta']['stand'] = time.strftime('%Y-%m-%dT%H:%MZ', time.gmtime())
        speichern(os.path.join(archiv_dir, j + '.json'), arch)
    return n


# ---------------------------------------------------------------- MeteoSchweiz-Dateien
def holen(url, ziel, versuche=3):
    if os.path.exists(ziel) and os.path.getsize(ziel) > 1000:      # im selben Lauf schon geholt
        return True
    for k in range(versuche):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'foehn-live (wetterring.li)'})
            with urllib.request.urlopen(req, timeout=180) as r, open(ziel, 'wb') as f:
                while True:
                    b = r.read(1 << 20)
                    if not b:
                        break
                    f.write(b)
            return True
        except Exception as e:  # Netz- oder Serverfehler
            print('  %s: %s' % (url.rsplit('/', 1)[-1], e))
            time.sleep(10 * (k + 1))
    return False


def index_smn(data, gue):
    idx = {}
    for ab, (_, th) in ff.SMN.items():
        rows = [data[ab][t] for t in sorted(data.get(ab, {}))]
        calc = ff.foehn_index(rows, gue, th) if th and gue else {}
        idx[ab] = {r['t']: (int(r['FI']) if r.get('FI') is not None else calc.get(r['t'])) for r in rows}
    return idx


def rueckwirkend(archiv_dir, tmp_dir, jahr):
    pfad = os.path.join(archiv_dir, jahr + '.json')
    arch = laden(pfad)
    if arch.get('meta', {}).get('rueckwirkend'):
        print('Archiv %s: MeteoSchweiz-Daten sind schon rückwirkend eingetragen.' % jahr)
        return 0
    os.makedirs(tmp_dir, exist_ok=True)
    data = {}
    for ab in list(ff.SMN) + ['GUE']:
        a = ab.lower()
        ziel = os.path.join(tmp_dir, '%s_recent.csv' % a)
        if not holen(OGD % (a, a, 'recent'), ziel):
            print('Rückwirkend: %s fehlt – später erneut' % ab)
            return 1
        data[ab] = ff.parse_csv(ziel)
        print('  %s: %d Werte' % (ab, len(data[ab])))
    gue = ff.gue_hourly([data['GUE'][t] for t in sorted(data['GUE'])])
    idx = index_smn(data, gue)
    t0 = calendar.timegm((int(jahr), 1, 1, 0, 0, 0)) + 1
    archive = {jahr: arch}
    n = 0
    for ab in ff.SMN:
        n += eintragen(archive, ab, stunden(idx[ab], data[ab], t_von=t0), nur_besser=True)
    arch.setdefault('meta', {})['rueckwirkend'] = time.strftime('%Y-%m-%dT%H:%MZ', time.gmtime())
    arch['meta']['stationen'] = namen()
    speichern(pfad, arch)
    print('Rückwirkend: %d Stunden der MeteoSchweiz-Stationen für %s eingetragen.' % (n, jahr))
    return 0


def klima(ziel, tmp_dir):
    alt = ff.load_json(ziel, None)
    if alt and time.time() - alt.get('erstellt_unix', 0) < 30 * 86400:
        print('Klima Vaduz: aktuell (erstellt %s).' % alt.get('erstellt'))
        return 0
    os.makedirs(tmp_dir, exist_ok=True)
    monate = {}           # 'JJJJ-MM' -> [gültige Werte, Föhn, Mischluft]
    quellen = []
    frueher = set()       # Monate aus einer früheren Datei: nicht doppelt zählen, falls sich Dateien überschneiden
    for teil in ('historical_2000-2009', 'historical_2010-2019', 'historical_2020-2029', 'recent'):
        datei = os.path.join(tmp_dir, 'vad_%s.csv' % teil)
        if not holen(OGD % ('vad', 'vad', teil), datei):
            continue
        n_fi = 0
        with open(datei, encoding='utf-8', errors='replace') as f:
            head = [h.strip() for h in f.readline().split(';')]
            if 'wcc006s0' not in head:
                print('  %s: kein Föhnindex (Spalten: %s …)' % (teil, ','.join(head[:12])))
                continue
            i_fi, i_t = head.index('wcc006s0'), head.index('reference_timestamp') if 'reference_timestamp' in head else 1
            for line in f:
                c = line.split(';')
                if len(c) <= i_fi:
                    continue
                v = c[i_fi].strip()
                ts = c[i_t].strip()          # TT.MM.JJJJ hh:mm
                if len(ts) < 16:
                    continue
                # Wert um hh:00 des 1. eines Monats gehört noch zum Vormonat; vernachlässigbar (1 von ~4400 Werten)
                key = ts[6:10] + '-' + ts[3:5]
                if key in frueher:
                    continue
                a = monate.setdefault(key, [0, 0, 0])
                if v == '':
                    continue
                try:
                    fi = int(float(v))
                except ValueError:
                    continue
                a[0] += 1
                n_fi += 1
                if fi == 2:
                    a[1] += 1
                elif fi == 1:
                    a[2] += 1
        quellen.append(teil)
        frueher |= set(monate)
        print('  %s: %d Werte mit Föhnindex' % (teil, n_fi))
    if not monate:
        print('Klima Vaduz: keine Daten')
        return 1
    out = {
        'station': 'Vaduz (MeteoSchweiz)', 'quelle': 'MeteoSchweiz Open Government Data, offizieller Föhnindex (wcc006s0), 10-Minuten-Werte',
        'dateien': quellen, 'erstellt': time.strftime('%Y-%m-%dT%H:%MZ', time.gmtime()), 'erstellt_unix': int(time.time()),
        'info': 'je Monat: [Anteil gültiger Werte, Föhnstunden (Index 2), Föhnmischluft-Stunden (Index 1)]',
        'monate': {k: [round(a[0] / (calendar.monthrange(int(k[:4]), int(k[5:]))[1] * 144), 3), round(a[1] / 6, 1), round(a[2] / 6, 1)]
                   for k, a in sorted(monate.items()) if a[0] > 0},
    }
    ff.save_json(ziel, out)
    print('Klima Vaduz: %d Monate (%s bis %s).' % (len(out['monate']), min(out['monate']), max(out['monate'])))
    return 0


def main():
    ap = argparse.ArgumentParser(description='Föhn-Archiv: rückwirkend füllen und Klimawerte Vaduz')
    ap.add_argument('--archiv', default='faelle/archiv')
    ap.add_argument('--tmp', default='/tmp/foehn-archiv')
    ap.add_argument('--rueckwirkend', action='store_true')
    ap.add_argument('--klima', default=None, help='Zieldatei für das langjährige Mittel Vaduz')
    a = ap.parse_args()
    rc = 0
    if a.rueckwirkend:
        rc |= rueckwirkend(a.archiv, a.tmp, time.strftime('%Y', time.gmtime()))
    if a.klima:
        rc |= klima(a.klima, a.tmp)
    return 0 if rc == 0 else 1


if __name__ == '__main__':
    sys.exit(main())
