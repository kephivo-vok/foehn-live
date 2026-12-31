"""
stationsfaelle.py – Föhnfälle je Station (Wunsch vom 31.12.2026), auch rückwirkend.

Jede Station mit Föhnindex (MeteoSchweiz und Wetterring) bekommt eigene Föhnfälle mit eigenem Beginn und Ende,
nach derselben Regel wie die Föhnfälle Liechtensteins (foehn_faelle.py): ein Fall beginnt, sobald an der Station
mindestens 30 Minuten am Stück Föhn (Föhnindex 2) gemessen wird, und endet nach 2 Stunden ohne Föhn.

Grundlage ist der gespeicherte 10-Minuten-Verlauf (verlauf.py): die Ablage im Repository (faelle/verlauf, Tage mit
Föhn seit dem 17.12.2026) und der Arbeitsordner mit den laufenden Tagen. Weil alles aus dem Verlauf berechnet wird,
gelten Regeländerungen (z. B. Sturmstufen) sofort auch für alle früheren Fälle.

Je Fall: Dauer, Föhn- und Föhnmischluft-Stunden, Spitzenböe und höchster Mittelwind, höchste Stufe (Föhnsturm …
extremer Föhnorkan, wie STURM_KMH in foehn_faelle.py, die beiden obersten nur bei wiederholten Böen) mit Dauer,
höchste Temperatur, tiefste Feuchte, Niederschlag, Druckdifferenz Lugano – Zürich und Föhn ohne Südüberdruck
(Verdachtsfall, wenn mehr als die Hälfte der Föhnzeit ohne Südüberdruck).

Ereignisse: Überlappende oder höchstens 2 Stunden auseinanderliegende Fälle verschiedener Stationen bilden ein
Ereignis. Nach jedem abgeschlossenen Ereignis legt benachrichtigung.py es zur Prüfung von Hand vor (pruefen.html),
auch wenn der Föhn nur im Churer Rheintal oder weiter unten im Tal wehte.

Ausgabe:
  --ablage faelle/stationsfaelle.json   abgeschlossene Fälle und Ereignisse (ändert sich nur, wenn ein Fall endet)
  --seite  site/stationsfaelle.json     dazu laufende Fälle und Stand (für die Seite)

Aufruf: python3 stationsfaelle.py --verlauf faelle/verlauf site/wetterring-data/verlauf --ablage … --seite …
"""
import argparse
import calendar
import glob
import json
import os
import sys
import time

import foehn_faelle as F

TEN = 600
H = 3600
START_SLOTS = F.START_SLOTS          # 30 Minuten Föhn am Stück eröffnen einen Fall
END_GAP = F.END_GAP                  # 2 Stunden ohne Föhn beenden ihn
STURM = F.STURM_KMH                  # 75, 100, 120, 140 km/h
FENSTER = F.ORKAN_FENSTER            # «wiederholt»: weiterer 10-Minuten-Wert über der Schwelle innerhalb 60 Minuten
NAMEN = F.STNAMES                    # Stationen mit Föhnindex: id -> (Name, Netz)
DP_A, DP_B = 'LUG', ('SMA', 'KLO')   # Druckdifferenz Lugano – Zürich-Fluntern (ersatzweise Kloten)


def iso(t):
    return time.strftime('%Y-%m-%dT%H:%MZ', time.gmtime(t))


def lesen(p):
    try:
        with open(p, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def verlauf_laden(ordner):
    """{sid: {t: Eintrag}} aus allen Tagesdateien; spätere Ordner (Arbeitsordner) haben Vorrang"""
    tage = {}
    for o in ordner:
        for p in glob.glob(os.path.join(o, '????-??-??.json')):
            d = lesen(p)
            if d and 's' in d:
                tage[os.path.basename(p)] = d     # gleicher Tag: der spätere Ordner ersetzt den früheren
    V = {}
    for d in tage.values():
        t0 = d['t0']
        for sid, arr in d['s'].items():
            m = V.setdefault(sid, {})
            for k, e in enumerate(arr):
                if e:
                    m[t0 + k * TEN] = e
    return V


def feld(e, k):
    return e[k] if e is not None and len(e) > k else None


def stufe(i, fx, t, sid, ork):
    """0 kein Föhn, 1 Föhnmischluft, 2 Föhn, 3 Föhnsturm, 4 orkanartig, 5 Föhnorkan, 6 extremer Föhnorkan"""
    if i is None or i < 0:
        return None
    if i < 1 or fx is None:
        return i
    def mehrfach(s):
        return any(g > s and abs(te - t) <= FENSTER and (te, s2) != (t, sid) for te, s2, g in ork)
    if fx > STURM[3] and mehrfach(STURM[3]):
        return 6
    if fx > STURM[2] and mehrfach(STURM[2]):
        return 5
    return 4 if fx > STURM[1] else 3 if fx > STURM[0] else i


def kennzahlen(sid, t0, t1, V, ork, erster):
    """Kennzahlen eines Falls der Station sid von t0 bis t1 (letzter Föhntermin, Zeiten = Ende des 10-Minuten-Werts)"""
    m = V.get(sid, {})
    lug, zrh = V.get(DP_A, {}), [V.get(x, {}) for x in DP_B]
    f = mi = s3 = s4 = s5 = s6 = odp = fdp = 0
    fx = ff = tmax = umin = dpmax = dpmin = None
    fxt = kt = None
    k_max = -1
    rr = 0.0
    hat_rr = False
    for t in range(t0, t1 + 1, TEN):            # Zeiten wie in foehn_faelle.py: Termin = Ende des 10-Minuten-Werts
        e = m.get(t)
        if not e:
            continue
        i, g, w = feld(e, 3), feld(e, 2), feld(e, 1)
        if i == 2:
            f += 1
        elif i == 1:
            mi += 1
        k = stufe(i, g, t, sid, ork)
        if k is not None:
            if k > k_max:
                k_max, kt = k, t
            s3 += k >= 3; s4 += k >= 4; s5 += k >= 5; s6 += k >= 6
        if g is not None and (fx is None or g > fx):
            fx, fxt = g, t
        if w is not None and (ff is None or w > ff):
            ff = w
        T, U, R = feld(e, 5), feld(e, 8), feld(e, 4)
        if T is not None and (tmax is None or T > tmax):
            tmax = T
        if U is not None and (umin is None or U < umin):
            umin = U
        if R is not None:
            rr += R; hat_rr = True
        a = feld(lug.get(t), 7)
        b = next((feld(z.get(t), 7) for z in zrh if feld(z.get(t), 7) is not None), None)
        if a is not None and b is not None:
            dp = (a - b) / 10
            dpmax = dp if dpmax is None or dp > dpmax else dpmax
            dpmin = dp if dpmin is None or dp < dpmin else dpmin
            if i in (1, 2):
                fdp += 1
                if dp <= 0:
                    odp += 1
    ende = t1 + TEN        # wie foehn_faelle.summary: Beginn = erster Föhntermin, Ende = letzter Föhntermin + 10 Minuten
    name, netz = NAMEN[sid]
    return {
        'id': iso(t0), 'station': sid, 'name': name, 'netz': netz,
        'beginn': iso(t0), 'ende': iso(ende), 'dauer_h': round((ende - t0) / H, 1),
        'beginn_unsicher': t0 <= erster,
        'foehn_h': round(f / 6, 1), 'mischluft_h': round(mi / 6, 1),
        'boe_kmh': fx, 'boe_zeit': iso(fxt) if fxt else None, 'mittel_kmh': ff,
        'stufe_max': k_max if k_max >= 0 else None, 'stufe_zeit': iso(kt) if kt else None,
        'sturm_h': round(s3 / 6, 1), 'orkan_h': round(s4 / 6, 1), 'foehnorkan_h': round(s5 / 6, 1), 'extrem_h': round(s6 / 6, 1),
        'tmax': round(tmax / 10, 1) if tmax is not None else None, 'umin': umin,
        'regen_mm': round(rr / 10, 1) if hat_rr else None,
        'dp_max_hpa': round(dpmax, 1) if dpmax is not None else None, 'dp_min_hpa': round(dpmin, 1) if dpmin is not None else None,
        'ohne_suedueberdruck_h': round(odp / 6, 1),
        'verdacht': fdp > 0 and odp > fdp / 2,
    }


def faelle_station(sid, V, ork, jetzt_t):
    """Abgeschlossene Fälle und den laufenden Fall einer Station"""
    m = V.get(sid, {})
    if not m or not any(feld(e, 3) is not None and feld(e, 3) >= 0 for e in m.values()):
        return [], None
    ts = sorted(m)
    erster, letzter = ts[0], ts[-1]
    fertig, start, last_on, cand = [], None, None, []
    t = erster
    while t <= letzter:
        on = feld(m.get(t), 3) == 2
        if on:
            if start is not None:
                last_on = t
            else:
                cand = cand + [t] if cand and cand[-1] == t - TEN else [t]
                if len(cand) >= START_SLOTS:
                    start, last_on, cand = cand[0], t, []
        else:
            cand = []
            if start is not None and t - last_on >= END_GAP:
                fertig.append(kennzahlen(sid, start, last_on, V, ork, erster))
                start = None
        t += TEN
    laufend = None
    if start is not None:
        if jetzt_t - last_on >= END_GAP and letzter - last_on >= END_GAP:
            fertig.append(kennzahlen(sid, start, last_on, V, ork, erster))
        else:
            laufend = kennzahlen(sid, start, last_on, V, ork, erster)
            laufend['ende'] = None
    return fertig, laufend


def ereignisse(alle, laufende, jetzt, lie=()):
    """Überlappende oder höchstens 2 Stunden auseinanderliegende Fälle verschiedener Stationen zu Ereignissen zusammenfassen.
    Ein Ereignis ist abgeschlossen, wenn keiner seiner Fälle mehr läuft."""
    def ts(s):
        return calendar.timegm(time.strptime(s, '%Y-%m-%dT%H:%MZ')) if s else None
    items = [(ts(c['beginn']), ts(c['ende']), c, False) for c in alle] + \
            [(ts(c['beginn']), None, c, True) for c in laufende]
    items.sort(key=lambda x: x[0])
    ev, cur = [], None
    for b, e, c, lauf in items:
        if cur and (cur['e'] is None or b <= cur['e'] + END_GAP):
            cur['c'].append((c, lauf))
            cur['e'] = None if (e is None or cur['e'] is None) else max(cur['e'], e)
        else:
            cur = {'b': b, 'e': e, 'c': [(c, lauf)]}
            ev.append(cur)
    out = []
    for x in ev:
        cs = [c for c, _ in x['c']]
        st = {}
        for c in cs:     # eine Station kann in einem Ereignis mehrere kurze Fälle haben
            s = st.setdefault(c['station'], {'id': c['station'], 'name': c['name'], 'netz': c['netz'], 'foehn_h': 0, 'mischluft_h': 0,
                                             'boe_kmh': None, 'stufe_max': None, 'faelle': []})
            s['foehn_h'] = round(s['foehn_h'] + c['foehn_h'], 1)
            s['mischluft_h'] = round(s['mischluft_h'] + c['mischluft_h'], 1)
            s['boe_kmh'] = max([v for v in (s['boe_kmh'], c['boe_kmh']) if v is not None] or [None])
            s['stufe_max'] = max([v for v in (s['stufe_max'], c['stufe_max']) if v is not None] or [None])
            s['faelle'].append(c['id'])
        ende = None if x['e'] is None else iso(x['e'])
        # abgeschlossen erst 2 Stunden nach dem letzten Föhn (sonst könnte ein neuer Fall einer anderen Station noch dazukommen)
        fertig = x['e'] is not None and jetzt - x['e'] >= END_GAP
        # Föhnfälle Liechtensteins (foehn_faelle.py), die in dieses Ereignis fallen: für frühere Handeinstufungen
        li = [c['id'] for c in lie if c.get('beginn') and c.get('ende') and ts(c['beginn']) < (x['e'] or jetzt) + END_GAP
              and ts(c['ende']) > x['b'] - END_GAP]
        out.append({'id': iso(x['b']), 'beginn': iso(x['b']), 'ende': ende,
                    'dauer_h': round((x['e'] - x['b']) / H, 1) if x['e'] else None,
                    'abgeschlossen': fertig, 'liechtenstein': li,
                    'verdacht': all(c['verdacht'] for c in cs),
                    'stationen': sorted(st.values(), key=lambda s: (-s['foehn_h'], -(s['boe_kmh'] or 0)))})
    return out


def schreiben(p, obj):
    os.makedirs(os.path.dirname(p) or '.', exist_ok=True)
    tmp = p + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False, separators=(',', ':'))
    os.replace(tmp, p)


def main():
    ap = argparse.ArgumentParser(description='Föhnfälle je Station aus dem 10-Minuten-Verlauf')
    ap.add_argument('--verlauf', nargs='+', default=['faelle/verlauf', 'site/wetterring-data/verlauf'])
    ap.add_argument('--ablage', default='faelle/stationsfaelle.json')
    ap.add_argument('--seite', default=None)
    ap.add_argument('--liechtenstein', default='faelle/foehnfaelle.json', help='Föhnfälle Liechtensteins (Verweis je Ereignis)')
    ap.add_argument('--jetzt', type=int, default=None, help=argparse.SUPPRESS)
    a = ap.parse_args()
    jetzt = a.jetzt or int(time.time())
    V = verlauf_laden(a.verlauf)
    ork = [(t, sid, feld(e, 2)) for sid in NAMEN for t, e in V.get(sid, {}).items()
           if feld(e, 2) is not None and feld(e, 2) > STURM[2]]
    stationen, alle, laufende = {}, [], []
    for sid, (name, netz) in NAMEN.items():
        fertig, lauf = faelle_station(sid, V, ork, jetzt)
        if not fertig and not lauf and sid not in V:
            continue
        fertig.sort(key=lambda c: c['beginn'], reverse=True)
        stationen[sid] = {'name': name, 'netz': netz, 'faelle': fertig, 'laufend': lauf}
        alle += fertig
        if lauf:
            laufende.append(lauf)
    ev = ereignisse(alle, laufende, jetzt, lesen(a.liechtenstein) or [])
    sig = {'regeln': {'start_min': START_SLOTS * 10, 'ende_h': END_GAP // H, 'sturm_kmh': list(STURM)}}
    ablage = {**sig, 'stationen': {s: {k: v for k, v in d.items() if k != 'laufend'} for s, d in stationen.items()},
              'ereignisse': [e for e in ev if e['abgeschlossen']]}
    alt = lesen(a.ablage)
    if alt != ablage:
        schreiben(a.ablage, ablage)
        print('Stationsfälle: Ablage aktualisiert')
    if a.seite:
        schreiben(a.seite, {**ablage, 'stand': iso(jetzt), 'ereignisse': ev,
                            'stationen': {s: d for s, d in stationen.items()}})
    n = sum(len(d['faelle']) for d in stationen.values())
    print('Stationsfälle: %d abgeschlossene Fälle an %d Stationen, %d laufend, %d Ereignisse'
          % (n, sum(1 for d in stationen.values() if d['faelle']), len(laufende), len(ev)))
    return 0


if __name__ == '__main__':
    sys.exit(main())
