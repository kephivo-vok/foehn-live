#!/usr/bin/env python3
"""Grenzwerte des Wetterring-Föhnindex nach jedem Föhnfall nachprüfen.

Für jeden Föhnfall (laufend: vorläufig; abgeschlossen: einmal, dann abgelegt) und jede Wetterring-Station mit
Grenzwerten wird geprüft, ob der Föhnindex den Föhn an der Station erkannt hat:

  Föhnzeit der Station: 10-Minuten-Werte innerhalb des Föhnfalls, bei denen am Gütsch Südströmung herrscht und
  an der Station kräftiger Wind weht (Stundenböe ab 30 km/h oder Mittelwind ab 18 km/h). Innerhalb eines
  Föhnfalls ist das fast immer Föhn.
  Erkannt: Anteil dieser Werte mit Föhnindex 1 oder 2.
  Gebremst: welche Grenzwerte (Δθ, Feuchte, Windrichtung) bei den nicht erkannten Werten verletzt waren.
  Beobachtet: Bereich von Windrichtung, Feuchte, Δθ und Mittelwind während der Föhnzeit.
  Vorschlag: bremst ein Grenzwert mindestens 10 % der Föhnzeit (und mindestens 3 Werte), wird ein neuer Wert
  vorgeschlagen, der die beobachteten Werte mit etwas Reserve einschliesst. Übernommen wird nichts automatisch.
  Föhn ausserhalb: Stunden mit Föhnindex ≥ 1 ausserhalb von Föhnfällen (±2 h) in den vorhandenen Daten –
  kann echt sein (Föhn nur an einzelnen Stationen), bei vielen Stunden sind die Grenzwerte eher zu locker.

MeteoSchweiz-Stationen mit Grenzwerten nach Dürr (2008): Übereinstimmung der eigenen Berechnung mit dem offiziellen Index.

Ablage: abgeschlossene Fälle in faelle/grenzwerte/<Fall>.json; für die Seite site/grenzwerte.json.
  python3 grenzwerte.py --daten site --faelle faelle/foehnfaelle.json --zustand site/wetterring-data/_fall.json \
                        --ablage faelle/grenzwerte --seite site/grenzwerte.json
"""
import argparse
import calendar
import glob
import math
import os
import sys
import time

import foehn_faelle as F

TEN, H = 600, 3600
BOE_MIN, FF_MIN = 30 / 3.6, 18 / 3.6     # m/s
ANTEIL_MIN, N_MIN = 0.10, 3


def t_iso(s):
    return calendar.timegm(time.strptime(s, '%Y-%m-%dT%H:%MZ'))


def q(v, p):
    """Quantil (0–1) einer sortierten Liste"""
    if not v:
        return None
    k = (len(v) - 1) * p
    a, b = math.floor(k), math.ceil(k)
    return v[a] + (v[b] - v[a]) * (k - a)


def r1(x):
    return None if x is None else round(x, 1)


def de(x):
    return ('%.1f' % x).replace('.', ',').replace('-', '−')


def bericht(case, data, gue, idx, fenster_alle, t_daten0, t_daten1, vorlaeufig):
    b0 = t_iso(case['beginn'])
    b1 = t_iso(case['ende']) if case.get('ende') else t_daten1
    ab = max(b0, t_daten0)
    out = {'id': case['id'], 'beginn': case['beginn'], 'ende': case.get('ende'), 'vorlaeufig': vorlaeufig,
           'verdacht': bool(case.get('verdacht')), 'ohne_suedueberdruck_h': case.get('ohne_suedueberdruck_h'),
           'ausgewertet_ab': F.iso(ab) if ab > b0 else None, 'erstellt': F.iso(int(time.time())),
           'kriterien': {'boe_kmh': 30, 'mittel_kmh': 18, 'anteil_pct': int(ANTEIL_MIN * 100)},
           'wetterring': [], 'meteoschweiz': []}

    def ausserhalb(t):
        return all(not (a - 2 * H <= t <= e + 2 * H) for a, e in fenster_alle)

    for sid, (name, h, w) in F.WR.items():
        rows = [data[sid][t] for t in sorted(data.get(sid, {}))]
        st = {'id': sid, 'name': name, 'grenzwerte': {'sektor': list(w['sec']) if w else None, 'hauptrichtung': w and w['ddm'],
              'feuchte': w and w['uu'], 'dth': w and w['dth'], 'ff_kmh': w and round(w['ff'] * 3.6), 'boe_kmh': w and round(w['fx'] * 3.6)}}
        if not w:
            st['hinweis'] = 'Keine Grenzwerte, daher keine Prüfung.'
            out['wetterring'].append(st)
            continue
        if sid in F.DD_DEFEKT:
            st['hinweis'] = 'Windrichtung defekt, Ersatzregel aktiv – keine Prüfung der Grenzwerte.'
            out['wetterring'].append(st)
            continue
        if not rows:
            st['hinweis'] = 'Keine Messwerte im Zeitraum des Föhnfalls.'
            out['wetterring'].append(st)
            continue
        det = F.foehn_index_wr_detail(rows, gue, w, h)
        ref = [d for t, d in det.items() if ab <= t <= b1 and d.get('c') and d['c'].get('gue')
               and ((d.get('fg') or 0) >= BOE_MIN or (d.get('ff') or 0) >= FF_MIN)]
        st['foehnzeit_h'] = round(len(ref) / 6, 1)
        if len(ref) < 6:
            st['hinweis'] = 'Zu wenig Föhnzeit mit kräftigem Wind (unter 1 Stunde) für eine Aussage.'
            out['wetterring'].append(st)
            continue
        hit = [d for d in ref if (d['idx'] or 0) >= 1]
        st['erkannt_pct'] = round(100 * len(hit) / len(ref))
        st['foehn_pct'] = round(100 * sum(1 for d in ref if d['idx'] == 2) / len(ref))
        miss = [d for d in ref if (d['idx'] or 0) == 0]
        gebremst = {k: sum(1 for d in miss if d['c'].get(k) is False) for k in ('dth', 'uu', 'dd')}
        st['gebremst_pct'] = {k: round(100 * v / len(ref)) for k, v in gebremst.items()}
        dd = sorted(d['dd'] for d in ref if d['dd'] is not None)
        uu = sorted(d['uu'] for d in ref if d['uu'] is not None)
        th = sorted(d['dth'] for d in ref if d['dth'] is not None)
        ff = sorted(d['ff'] for d in ref if d['ff'] is not None)
        st['beobachtet'] = {'richtung': [round(q(dd, .05)), round(q(dd, .5)), round(q(dd, .95))] if dd else None,
                            'feuchte': [round(q(uu, .5)), round(q(uu, .95)), round(uu[-1])] if uu else None,
                            'dth': [r1(th[0]), r1(q(th, .05)), r1(q(th, .5))] if th else None,
                            'mittel_kmh': [round(q(ff, .05) * 3.6), round(q(ff, .5) * 3.6)] if ff else None}
        vor = []
        n = len(ref)
        if gebremst['uu'] >= N_MIN and gebremst['uu'] / n >= ANTEIL_MIN and uu:
            neu = min(95, math.ceil(q(uu, .95)) + 3)
            if neu > w['uu']:
                vor.append({'krit': 'feuchte', 'alt': w['uu'], 'neu': neu,
                            'text': f"Feuchte-Grenze von {w['uu']} % auf {neu} % erhöhen: Sie verhinderte Föhn in {round(100 * gebremst['uu'] / n)} % der Föhnzeit (Feuchte bis {round(uu[-1])} %)."})
        if gebremst['dth'] >= N_MIN and gebremst['dth'] / n >= ANTEIL_MIN and th:
            neu = math.floor((q(th, .05) - 0.5) * 10) / 10
            if neu < w['dth']:
                vor.append({'krit': 'dth', 'alt': w['dth'], 'neu': neu,
                            'text': f"Δθ-Grenze von {de(w['dth'])} K auf {de(neu)} K senken: Sie verhinderte Föhn in {round(100 * gebremst['dth'] / n)} % der Föhnzeit (Δθ bis {de(th[0])} K)."})
        if gebremst['dd'] >= N_MIN and gebremst['dd'] / n >= ANTEIL_MIN and dd:
            lo = min(w['sec'][0], 5 * math.floor((q(dd, .05) - 10) / 5))
            hi = max(w['sec'][1], 5 * math.ceil((q(dd, .95) + 10) / 5))
            if (lo, hi) != tuple(w['sec']):
                vor.append({'krit': 'sektor', 'alt': list(w['sec']), 'neu': [lo, hi],
                            'text': f"Föhnsektor von {w['sec'][0]}–{w['sec'][1]}° auf {lo}–{hi}° erweitern: Die Windrichtung lag in {round(100 * gebremst['dd'] / n)} % der Föhnzeit ausserhalb (beobachtet {round(q(dd, .05))}–{round(q(dd, .95))}°)."})
        st['vorschlaege'] = vor
        aus = [d for t, d in det.items() if t_daten0 <= t <= t_daten1 and ausserhalb(t) and (d['idx'] or 0) >= 1]
        st['ausserhalb_h'] = round(len(aus) / 6, 1)
        st['bewertung'] = ('passt' if st['erkannt_pct'] >= 90 and not vor else
                           'Vorschlag' if vor else 'teilweise')
        out['wetterring'].append(st)

    for ab_, (name, th) in F.SMN.items():
        if not th:
            continue
        rows = [data[ab_][t] for t in sorted(data.get(ab_, {}))]
        calc = F.foehn_index(rows, gue, th)
        both = [(calc.get(r['t']), int(r['FI'])) for r in rows if ab <= r['t'] <= b1 and r.get('FI') is not None and calc.get(r['t']) is not None]
        if len(both) < 6:
            continue
        out['meteoschweiz'].append({'id': ab_, 'name': name, 'werte': len(both),
                                    'gleich_pct': round(100 * sum(1 for a, b in both if a == b) / len(both)),
                                    'foehn_h_berechnet': round(sum(1 for a, _ in both if a == 2) / 6, 1),
                                    'foehn_h_offiziell': round(sum(1 for _, b in both if b == 2) / 6, 1)})
    return out


def dateiname(cid):
    return cid.replace(':', '') + '.json'


def main():
    ap = argparse.ArgumentParser(description='Grenzwerte nach jedem Föhnfall nachprüfen')
    ap.add_argument('--daten', default='site')
    ap.add_argument('--faelle', default='faelle/foehnfaelle.json')
    ap.add_argument('--zustand', default='site/wetterring-data/_fall.json')
    ap.add_argument('--ablage', default='faelle/grenzwerte')
    ap.add_argument('--seite', default='site/grenzwerte.json')
    a = ap.parse_args()

    data, idx = F.laden(a.daten)
    gr = data.get('GUE', {})
    gue = F.gue_hourly([gr[t] for t in sorted(gr)])
    ts = [t for sid in F.WR for t in data.get(sid, {})]
    if not ts or not gue:
        print('Grenzwerte: keine Daten')
        return 0
    t0, t1 = min(ts), max(ts)
    liste = F.load_json(a.faelle, [])
    Z = F.load_json(a.zustand, {})
    lauf = Z.get('laufend')
    fenster = [(t_iso(c['beginn']), t_iso(c['ende'])) for c in liste if c.get('ende')]
    if lauf:
        fenster.append((t_iso(lauf['beginn']), t1))
    os.makedirs(a.ablage, exist_ok=True)
    neu = 0
    for c in liste:
        p = os.path.join(a.ablage, dateiname(c['id']))
        if not c.get('ende') or os.path.exists(p) or t_iso(c['ende']) < t0 + H:
            continue
        F.save_json(p, bericht(c, data, gue, idx, fenster, t0, t1, False))
        neu += 1
    berichte = []
    if lauf:
        berichte.append(bericht(lauf, data, gue, idx, fenster, t0, t1, True))
    for p in sorted(glob.glob(os.path.join(a.ablage, '*.json')), reverse=True)[:20]:
        r = F.load_json(p, None)
        if r:
            berichte.append(r)
    F.save_json(a.seite, {'stand': F.iso(t1), 'berichte': berichte})
    for b in berichte[:2]:
        print(f"Grenzwerte {'(vorläufig) ' if b['vorlaeufig'] else ''}Fall {b['id']}:")
        for s in b['wetterring']:
            print('  ', s['name'], s.get('hinweis') or f"Föhnzeit {s['foehnzeit_h']} h, erkannt {s['erkannt_pct']} %, gebremst {s['gebremst_pct']}, "
                  f"beobachtet {s['beobachtet']}, ausserhalb {s['ausserhalb_h']} h", *[v['text'] for v in s.get('vorschlaege', [])])
        for s in b['meteoschweiz']:
            print('  ', s['name'], f"gleich {s['gleich_pct']} %, Föhn berechnet {s['foehn_h_berechnet']} h / offiziell {s['foehn_h_offiziell']} h")
    print(f'Grenzwerte: {neu} neue Berichte abgelegt')
    return 0


if __name__ == '__main__':
    sys.exit(main())
