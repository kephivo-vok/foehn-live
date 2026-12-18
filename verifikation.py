#!/usr/bin/env python3
"""Modellkontrolle: Wie gut lag ICON-CH1 mit dem Föhn?

Vergleicht das Prognose-Archiv (faelle/prognosen, je Lauf und Station Kategorie 0–3 je Stunde)
mit dem Stundenarchiv der Messungen (faelle/archiv, Föhnindex je 10 Minuten).

Gemessen Föhn in einer Stunde: mindestens 30 Minuten Föhn (Index 2), mindestens 40 Minuten gültige Werte.
Laut Modell Föhn: Kategorie 2 oder 3 (Föhn bis zum Boden), gleich wie der Ausblick auf der Seite.
Der Modellwert zur vollen Stunde T wird mit der gemessenen Stunde (T−1 h, T] verglichen.

1) Stunden: Treffer, Fehlalarme, verpasste Föhnstunden je Station und Vorlaufzeit (1–6, 7–12, 13–24, 25–33 h).
2) Föhnbeginn und Föhnende: Für jede gemessene Föhnphase (mind. 2 h, Lücken bis 1 h überbrückt) der letzte Lauf,
   der mindestens 3 Stunden vorher gerechnet wurde. Abweichung = Modell minus Messung (positiv: Modell zu spät).

Nur Python-Standardbibliothek. Aufruf:
  python3 verifikation.py --prognosen faelle/prognosen --archiv faelle/archiv --out site/verifikation.json
"""
import argparse
import calendar
import glob
import json
import os
import sys
import time

H = 3600
STUFEN = [(1, 6), (7, 12), (13, 24), (25, 33)]
VORLAUF_MIN = 3 * H         # Lauf mindestens so lange vor dem Ereignis
FENSTER = 12 * H            # vorhergesagter Beginn höchstens so weit vom gemessenen entfernt


def t_iso(s):
    return calendar.timegm(time.strptime(s.replace('Z', ''), '%Y-%m-%dT%H:%M'))


def iso(t):
    return time.strftime('%Y-%m-%dT%H:%MZ', time.gmtime(t))


def lade_json(p, default):
    try:
        with open(p, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def messung(archiv_dir):
    """-> {station: {stundenbeginn_unix: True/False}}, Namen"""
    out, namen = {}, {}
    for p in sorted(glob.glob(os.path.join(archiv_dir, '*.json'))):
        a = lade_json(p, {})
        namen.update((a.get('meta') or {}).get('stationen') or {})
        for tag, st in (a.get('tage') or {}).items():
            t0 = calendar.timegm(time.strptime(tag, '%Y-%m-%d'))
            for sid, v in st.items():
                d = out.setdefault(sid, {})
                for h in range(24):
                    n, f = v['n'][h], v['f'][h]
                    if n == '-' or int(n) < 4:
                        continue
                    d[t0 + h * H] = int(f) >= 3
    return out, namen


def prognosen(prog_dir):
    """-> [(ref_unix, {station: {stundenbeginn_unix: True/False/None}})] nach Lauf sortiert"""
    laeufe = []
    for p in sorted(glob.glob(os.path.join(prog_dir, '*.json'))):
        for ref, r in lade_json(p, {}).items():
            try:
                ref_t, t0 = t_iso(ref), t_iso(r['t0'])
            except (KeyError, ValueError):
                continue
            st = {}
            for sid, s in (r.get('st') or {}).items():
                d = {}
                for k, c in enumerate(s):
                    T = t0 + k * H                      # Modellzeit (volle Stunde)
                    d[T - H] = None if c == '-' else c in '23'
                st[sid] = d
            laeufe.append((ref_t, st))
    laeufe.sort(key=lambda x: x[0])
    return laeufe


def phasen(serie, jetzt):
    """Gemessene Föhnphasen: [(beginn, ende, abgeschlossen)] – Lücken bis 1 h überbrückt, mind. 2 h Föhn."""
    zeiten = sorted(t for t, on in serie.items() if on)
    out, start, last, n = [], None, None, 0
    for t in zeiten:
        if start is not None and t - last <= 2 * H:   # höchstens 1 Stunde Lücke
            last, n = t, n + 1
            continue
        if start is not None and n >= 2:
            out.append((start, last + H))
        start, last, n = t, t, 1
    if start is not None and n >= 2:
        out.append((start, last + H))
    res = []
    for b, e in out:
        # abgeschlossen, wenn danach 2 Stunden gültig ohne Föhn gemessen sind
        nach = [serie.get(e + k * H) for k in range(2)]
        res.append((b, e, all(x is False for x in nach) or jetzt - e > 6 * H))
    return res


def bloecke(pred):
    """Vorhergesagte Föhnblöcke eines Laufs: [(beginn, ende)], Lücken bis 1 h überbrückt."""
    zeiten = sorted(t for t, on in pred.items() if on)
    out, start, last = [], None, None
    for t in zeiten:
        if start is not None and t - last <= 2 * H:
            last = t
            continue
        if start is not None:
            out.append((start, last + H))
        start = last = t
    if start is not None:
        out.append((start, last + H))
    return out


def letzter_lauf(laeufe, bis, sid):
    for ref, st in reversed(laeufe):
        if ref <= bis and sid in st:
            return ref, st[sid]
    return None, None


def auswerten(laeufe, mess, namen, jetzt):
    res = {}
    for sid in sorted(set(mess) | {s for _, st in laeufe for s in st}):
        serie = mess.get(sid, {})
        stunden = {'%d-%d' % s: [0, 0, 0, 0] for s in STUFEN}      # Treffer, Fehlalarm, verpasst, richtig ohne
        for ref, st in laeufe:
            for t, p in st.get(sid, {}).items():
                m = serie.get(t)
                if p is None or m is None:
                    continue
                lead = (t + H - ref) / H
                for a, b in STUFEN:
                    if a <= lead <= b:
                        c = stunden['%d-%d' % (a, b)]
                        c[0 if p and m else 1 if p else 2 if m else 3] += 1
                        break
        beginn, ende = [], []
        for b, e, fertig in phasen(serie, jetzt):
            ref, pred = letzter_lauf(laeufe, b - VORLAUF_MIN, sid)
            if ref is not None and max(pred) >= b:                 # Lauf deckt den Beginn ab
                kand = [t for t, on in sorted(pred.items()) if on and t > ref and abs(t - b) <= FENSTER]
                ev = {'gemessen': iso(b), 'lauf': iso(ref), 'vorlauf_h': round((b - ref) / H, 1)}
                if kand:
                    ev['modell'] = iso(kand[0])
                    ev['abw_h'] = round((kand[0] - b) / H, 1)
                else:
                    ev['verpasst'] = True
                beginn.append(ev)
            if fertig:
                ref, pred = letzter_lauf(laeufe, e - VORLAUF_MIN, sid)
                if ref is not None and max(pred) >= e:
                    bl = [x for x in bloecke(pred) if x[1] > b and x[0] < e + FENSTER]
                    ev = {'gemessen': iso(e), 'lauf': iso(ref), 'vorlauf_h': round((e - ref) / H, 1)}
                    if bl:
                        pe = max(x[1] for x in bl)
                        ev['modell'] = iso(pe)
                        ev['abw_h'] = round((pe - e) / H, 1)
                    else:
                        ev['verpasst'] = True
                    ende.append(ev)
        if any(sum(v) for v in stunden.values()) or beginn or ende:
            res[sid] = {'name': namen.get(sid, sid), 'stunden': stunden, 'beginn': beginn[-60:], 'ende': ende[-60:]}
    return res


def main():
    ap = argparse.ArgumentParser(description='Modellkontrolle ICON-CH1 gegen gemessenen Föhn')
    ap.add_argument('--prognosen', default='faelle/prognosen')
    ap.add_argument('--archiv', default='faelle/archiv')
    ap.add_argument('--out', default='site/verifikation.json')
    a = ap.parse_args()
    laeufe = prognosen(a.prognosen)
    mess, namen = messung(a.archiv)
    jetzt = int(time.time())
    out = {
        'stand': iso(jetzt),
        'laeufe': len(laeufe),
        'erster_lauf': iso(laeufe[0][0]) if laeufe else None,
        'regeln': {'gemessen': 'mind. 30 min Föhn (Index 2) in der Stunde', 'modell': 'Föhn bis zum Boden (Kategorie 2 oder 3)',
                   'vorlauf_min_h': VORLAUF_MIN // H, 'fenster_h': FENSTER // H},
        'stationen': auswerten(laeufe, mess, namen, jetzt) if laeufe else {},
    }
    d = os.path.dirname(a.out)
    if d:
        os.makedirs(d, exist_ok=True)
    with open(a.out, 'w', encoding='utf-8') as f:
        json.dump(out, f, ensure_ascii=False, separators=(',', ':'))
    n_b = sum(len(s['beginn']) for s in out['stationen'].values())
    print('Modellkontrolle: %d Läufe, %d Stationen, %d Föhnbeginne ausgewertet' % (len(laeufe), len(out['stationen']), n_b))
    return 0


if __name__ == '__main__':
    sys.exit(main())
