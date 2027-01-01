#!/usr/bin/env python3
"""Föhnfälle aufzeichnen.

Läuft nach foehn_update.py alle 10 Minuten. Liest die gespeicherten Messdaten
(smn-data/, wetterring-data/), bestimmt für jeden neuen 10-Minuten-Wert den
Föhnindex und führt Buch über den laufenden Föhnfall. Ist ein Föhnfall zu Ende,
kommt er mit seinen Kennzahlen in die Liste der abgeschlossenen Fälle.

Föhnfall (Leitstationen Vaduz MeteoSchweiz und Balzers Oksaboda Wetterring):
  Beginn: an einer Leitstation mindestens 30 Minuten ununterbrochen Föhn (Index 2)
  Ende:   2 Stunden lang an keiner Leitstation mehr Föhn; Ende = letzter Föhnwert
Föhnindex: MeteoSchweiz nach Dürr (2008) – der offizielle Wert, sonst die eigene
Berechnung; Wetterring nach dem Notebook des Wetterrings. Beide Verfahren sind
gleich umgesetzt wie in foehn-live.html.

Nur Python-Standardbibliothek. Aufruf:
  python3 foehn_faelle.py --daten site --liste faelle/foehnfaelle.json --zustand site/wetterring-data/_fall.json
"""
import argparse
import calendar
import json
import math
import os
import re
import sys
import time

TEN = 600
H = 3600
# Start der Seite: Freitag, 18. Dezember 2026, 00:00 Uhr Ortszeit (17.12. 23:00 UTC). Keine Daten davor.
START = calendar.timegm((2026, 12, 17, 23, 0, 0))
START_SLOTS = 3            # 30 Minuten Föhn am Stück eröffnen einen Fall
END_GAP = 2 * H            # 2 Stunden ohne Föhn beenden ihn

# ---- Stationen (wie in foehn-live.html) ----
SMN = {  # abbr: (Name, Grenzwerte Dürr 2008 oder None)
    'GUT': ('Güttingen', dict(ddm=150, sec=(90, 190), uu=58, dth=-3.1, ff=2.8, fx=4.9)),
    'ARH': ('Altenrhein', None),
    'STG': ('St. Gallen', dict(ddm=155, sec=(90, 200), uu=61, dth=-2.7, ff=3.3, fx=5.5)),
    'OBR': ('Oberriet / Kriessern', None),
    'VAD': ('Vaduz', dict(ddm=170, sec=(60, 260), uu=48, dth=-2.8, ff=4.1, fx=7.6)),
    'RAG': ('Bad Ragaz', None),
    'CHU': ('Chur', dict(ddm=200, sec=(140, 260), uu=57, dth=-3.3, ff=2.8, fx=5.4)),
}
WRC = {
    'VAD': dict(ddm=170, sec=(60, 260), uu=50, dth=-2.8, ff=3.3, fx=6),
    'TRB': dict(ddm=170, sec=(60, 260), uu=55, dth=-2.0, ff=3.3, fx=6),
    'MAU': dict(ddm=240, sec=(120, 280), uu=50, dth=-2.8, ff=3.0, fx=6),
    'RUG': dict(ddm=200, sec=(100, 280), uu=55, dth=-2.8, ff=3.3, fx=6),
    'BAL': dict(ddm=120, sec=(50, 220), uu=52, dth=-2.8, ff=3.3, fx=6),
    'TRI': dict(ddm=170, sec=(60, 260), uu=50, dth=-2.8, ff=3.3, fx=6),
    'SCH': dict(ddm=190, sec=(170, 230), uu=55, dth=-2.0, ff=3.3, fx=6),   # aus der Föhnlage vom 18.12.2026, 12–15 Uhr
}
WR = {  # id: (Name, Höhe, Grenzwerte oder None)
    'balzers-oksaboda': ('Balzers Oksaboda', 520, WRC['BAL']),
    'balzers-maels': ('Balzers Mäls', 470, WRC['BAL']),
    'triesen-langgasse': ('Triesen Langgasse', 530, WRC['TRI']),
    'triesenberg': ('Triesenberg', 1040, WRC['TRB']),
    'vaduz-landes-gymn': ('Vaduz Landes-Gymn.', 460, None),   # Export-Schnittstelle ohne 10-Min-Mittel/Böe: kein Föhnindex (später WRC['VAD'])
    'mauren': ('Mauren', 450, WRC['MAU']),
    'gamprin': ('Gamprin', 470, None),   # Export-Schnittstelle ohne 10-Min-Mittel/Böe: kein Föhnindex (später WRC['VAD'])
    'ruggell': ('Ruggell', 433, None),   # Export-Schnittstelle ohne 10-Min-Mittel/Böe: kein Föhnindex (später WRC['RUG'])
    'schellenberg': ('Schellenberg', 620, WRC['SCH']),
}
LEAD = ['VAD', 'balzers-oksaboda']
GUE_SEC = (90, 240)


# ---- Einlesen ----
def parse_csv(path):
    """MeteoSchweiz-«now»-Datei oder Wetterring-Datei (gleiches Format) -> {t: Zeile}"""
    try:
        with open(path, encoding='utf-8') as f:
            lines = f.read().strip().splitlines()
    except OSError:
        return {}
    if not lines:
        return {}
    head = [h.strip() for h in lines[0].split(';')]
    col = {k: (head.index(c) if c in head else -1) for k, c in
           dict(T='tre200s0', U='ure200s0', P='prestas0', FF='fkl010z0', FX='fkl010z1', DD='dkl010z0',
                FI='wcc006s0', R='rre150z0', Q='pp0qffs0').items()}
    out = {}
    for line in lines[1:]:
        c = line.split(';')
        m = re.match(r'(\d+)\.(\d+)\.(\d+) (\d+):(\d+)', c[1] if len(c) > 1 else '')
        if not m:
            continue
        t = calendar.timegm((int(m[3]), int(m[2]), int(m[1]), int(m[4]), int(m[5]), 0))
        r = {'t': t}
        for k, i in col.items():
            v = c[i].strip() if 0 <= i < len(c) else ''
            try:
                r[k] = float(v) if v != '' else None
            except ValueError:
                r[k] = None
        out[t] = r
    return out


def smn_path(d, a):
    a = a.lower()
    return os.path.join(d, 'smn-data', a, 'ogd-smn_%s_t_now.csv' % a)


# ---- Föhnindex (gleich wie im FI-Block von foehn-live.html) ----
def theta(T, p):
    if T is None or p is None or p <= 0:
        return None
    return (T + 273.15) * (1000 / p) ** 0.286


def in_sector(d, s):
    if d is None:
        return False
    return s[0] <= d <= s[1] if s[0] <= s[1] else (d >= s[0] or d <= s[1])


def ang_diff(a, b):
    return abs(((a - b) % 360 + 540) % 360 - 180)


def js_round(x):
    return math.floor(x + 0.5)


def fill_gaps(rows, keys):
    last, out = {}, []
    for r in rows:
        o = dict(r)
        for k in keys:
            if o.get(k) is not None:
                last[k] = (o[k], o['t'])
            elif k in last and o['t'] - last[k][1] <= 3 * TEN:
                o[k] = last[k][0]
        out.append(o)
    return out


def gue_hourly(rows):
    g = fill_gaps(rows, ['T', 'P', 'FF', 'DD'])
    by = {r['t']: r for r in g}
    out = {}
    for r in g:
        sT = nT = sP = nP = u = v = nd = 0
        for k in range(6):
            q = by.get(r['t'] - k * TEN)
            if not q:
                continue
            if q.get('T') is not None:
                sT += q['T']; nT += 1
            if q.get('P') is not None:
                sP += q['P']; nP += 1
            if q.get('DD') is not None:
                w = q['FF'] if (q.get('FF') or 0) > 0 else 0.1
                a = math.radians(q['DD'])
                u += w * math.sin(a); v += w * math.cos(a); nd += 1
        out[r['t']] = {'th': theta(sT / nT, sP / nP) if nT >= 4 and nP >= 4 else None,
                       'dd': (math.degrees(math.atan2(u, v)) + 360) % 360 if nd >= 4 else None}
    return out


def gue_at(gue, t):
    for k in range(4):
        g = gue.get(t - k * TEN)
        if g and g['th'] is not None and g['dd'] is not None:
            return g
    return {'th': None, 'dd': None}


def foehn_index(rows, gue, th):
    """Dürr (2008) -> {t: 0/1/2/None}"""
    out, on = {}, False
    for r in fill_gaps(rows, ['T', 'U', 'P', 'FF', 'FX', 'DD']):
        g = gue_at(gue, r['t'])
        tv = theta(r['T'], r['P'])
        dth = tv - g['th'] if tv is not None and g['th'] is not None else None
        if dth is None or r['U'] is None or r['DD'] is None or g['dd'] is None or (not on and r['FF'] is None and r['FX'] is None):
            on = False
            out[r['t']] = None
            continue
        cont = in_sector(g['dd'], GUE_SEC) and dth >= th['dth'] and r['U'] <= th['uu'] and in_sector(r['DD'], th['sec'])
        wind = (r['FF'] is not None and r['FF'] >= th['ff']) or (r['FX'] is not None and r['FX'] >= th['fx'])
        on = cont if on else (cont and wind)
        if on:
            F = dth + r['FF'] - 3 / 80 * ang_diff(r['DD'], th['ddm']) if r['FF'] is not None else None
            out[r['t']] = 1 if F is None else (2 if F >= 2 else 1)
        else:
            out[r['t']] = 0
    return out


def qfe_from_qff(Q, T, h):
    if Q is None or T is None:
        return None
    return Q * (1 - 0.0065 * h / (T + 0.0065 * h + 273.15)) ** 5.255


def foehn_index_wr(rows, gue, w, h):
    """Wetterring (Notebook foehn_projekt_hourly_data, gleitend alle 10 Minuten) -> {t: 0/1/2/None}"""
    return {t: r['idx'] for t, r in foehn_index_wr_detail(rows, gue, w, h).items()}


def foehn_index_wr_detail(rows, gue, w, h):
    """wie foehn_index_wr, aber mit den Grössen und Kriterien je 10-Minuten-Wert (für grenzwerte.py)"""
    r2 = fill_gaps(rows, ['T', 'U', 'P', 'Q', 'FF', 'FX', 'DD'])
    corr = (460 - h) / 1000 * 2
    fx_at = {r['t']: r['FX'] for r in r2}
    by, res_list = {}, []
    for r in r2:
        fg = None
        for k in range(6):
            v = fx_at.get(r['t'] - k * TEN)
            if v is not None and (fg is None or v > fg):
                fg = v
        g = gue_at(gue, r['t'])
        p = qfe_from_qff(r['Q'], r['T'], h) if r['Q'] is not None else r['P']
        tv = theta(r['T'], p)
        dth = js_round(tv * 10) / 10 + corr - g['th'] if tv is not None and g['th'] is not None else None
        res = {'t': r['t'], 'on': False, 'valid': False, 'idx': None, 'dth': dth, 'uu': r['U'], 'dd': r['DD'],
               'ff': r['FF'], 'fg': fg, 'gdd': g['dd'], 'c': {}}
        by[r['t']] = res
        res_list.append(res)
        if dth is None or r['U'] is None or r['DD'] is None or g['dd'] is None:
            continue
        cont = (90 < g['dd'] <= 240) and dth >= w['dth'] and r['U'] <= w['uu'] and (w['sec'][0] < r['DD'] <= w['sec'][1])
        wind = (r['FF'] is not None and r['FF'] >= w['ff']) or (fg is not None and fg >= w['fx'])
        res['c'] = {'gue': 90 < g['dd'] <= 240, 'dth': dth >= w['dth'], 'uu': r['U'] <= w['uu'],
                    'dd': w['sec'][0] < r['DD'] <= w['sec'][1], 'wind': wind}
        res.update(cont=cont, onset=cont and wind, on=cont and wind, valid=True,
                   F=dth + r['FF'] - 3 / 80 * abs(r['DD'] - w['ddm']) if r['FF'] is not None else None)
    for res in res_list:
        if not res['valid']:
            continue
        a, b = by.get(res['t'] - H), by.get(res['t'] - 2 * H)
        if not res['on'] and ((a and a['on']) or (b and b['on'])) and (res['cont'] or (a and a.get('cont'))):
            res['on'] = True
        res['idx'] = (2 if res['F'] is not None and res['F'] >= 2 else 1) if res['on'] else 0
    return {r['t']: r for r in res_list}


# ---- Kennzahlen eines Falles ----
def new_stats():
    return {'st': {}, 'gust': None, 'dp': None, 'dp_min': None, 'odp': 0, 'vad': {'tmax': None, 'umin': None, 'rr': 0.0},
            'bal_rr': 0.0, 'bal': {'tmax': None, 'umin': None}, 'n': 0}


def mx(a, b):
    return b if a is None or (b is not None and b > a) else a


# Böen in km/h (wie STORM in foehn-live.html): Föhnsturm, orkanartiger Föhn, Föhnorkan, extremer Föhnorkan.
# Föhnorkan und extremer Föhnorkan nur bei wiederholten Böen: in den letzten 30 Minuten mindestens zwei 10-Minuten-Werte
# über der Schwelle (an derselben oder an verschiedenen Stationen), einer davon an der Station selbst; die Stufe bleibt,
# bis der ältere Wert 30 Minuten alt ist (Wunsch vom 1.1.2027). Gleiche Regel in foehn-live.html und stationsfaelle.py.
STURM_KMH = (75, 100, 120, 140)
ORKAN_FENSTER = 1800
ORK = []          # [(t, sid, böe km/h)] aller 10-Minuten-Werte über 120 km/h, gesetzt von orkan_ereignisse()


def orkan_ereignisse(data, idx):
    """Böen über der Föhnorkan-Schwelle an Stationen mit Föhnindex (für die «mehrfach»-Bedingung)"""
    ORK.clear()
    for sid, rows in data.items():
        if sid not in STNAMES:
            continue
        for t, r in rows.items():
            if r.get('FX') is not None and r['FX'] * 3.6 > STURM_KMH[2]:
                ORK.append((t, sid, r['FX'] * 3.6))


def wiederholt(schwelle, t, sid, fx_kmh, ork, fenster=ORKAN_FENSTER, takt=600):
    """mindestens zwei Werte über der Schwelle in (t - fenster, t], einer davon an sid (gemeinsam mit stationsfaelle.py)"""
    if t is None or sid is None:
        return False
    ev = [(te, s2) for te, s2, g in ork if g > schwelle and t - fenster < te <= t]
    if fx_kmh is not None and fx_kmh > schwelle:
        ev.append((t, sid))
    return any(any(s2 != sid or abs(te - to) >= takt for te, s2 in ev) for to, so in ev if so == sid)


def stufe_von(i, fx_ms, t=None, sid=None):
    """0 kein Föhn, 1 Föhnmischluft, 2 Föhn, 3 Föhnsturm, 4 orkanartiger Föhn, 5 Föhnorkan, 6 extremer Föhnorkan"""
    if i is None:
        return None
    if i < 1:
        return i
    g = None if fx_ms is None else fx_ms * 3.6
    if wiederholt(STURM_KMH[3], t, sid, g, ORK):
        return 6
    if wiederholt(STURM_KMH[2], t, sid, g, ORK):
        return 5
    if g is None:
        return i
    return 4 if g > STURM_KMH[1] else 3 if g > STURM_KMH[0] else i


def mn(a, b):
    return b if a is None or (b is not None and b < a) else a


def add_slot(S, t, data, idx):
    """Messwerte zum Zeitpunkt t in die Kennzahlen S aufnehmen."""
    S['n'] += 1
    # Druckdifferenz Lugano – Zürich (QFF): gemessener Föhn ohne Südüberdruck wird nur vermerkt, nicht anders eingestuft
    lug = data.get('LUG', {}).get(t)
    zrh = data.get('SMA', {}).get(t) or data.get('KLO', {}).get(t)
    dp = round(lug['Q'] - zrh['Q'], 1) if lug and zrh and lug.get('Q') is not None and zrh.get('Q') is not None else None
    ohne_dp = dp is not None and dp <= 0
    if dp is not None:
        S['dp'] = mx(S['dp'], dp)
        S['dp_min'] = mn(S.get('dp_min'), dp)
    irgendwo = False
    for sid, (name, net) in STNAMES.items():
        r = data.get(sid, {}).get(t)
        i = idx.get(sid, {}).get(t)
        if r is None and i is None:
            continue
        s = S['st'].setdefault(sid, {'name': name, 'netz': net, 'f': 0, 'm': 0, 'fx': None, 'fxt': None, 'ff': None})
        if i == 2:
            s['f'] += 1
        elif i == 1:
            s['m'] += 1
        if i in (1, 2):
            irgendwo = True
            if ohne_dp:
                s['odp'] = s.get('odp', 0) + 1
        # Föhnstufe dieses 10-Minuten-Werts: Föhn oder Föhnmischluft mit Böe über 75 bzw. 100 km/h = Föhnsturm bzw. orkanartig
        k = stufe_von(i, r.get('FX') if r else None, t, sid)
        if k is not None:
            if k > s.get('k', -1):
                s['k'], s['kt'] = k, t
            if k >= 3:
                s['s3'] = s.get('s3', 0) + 1
            for n in (4, 5, 6):
                if k >= n:
                    s['s%d' % n] = s.get('s%d' % n, 0) + 1
        if r:
            if r.get('FX') is not None and (s['fx'] is None or r['FX'] > s['fx']):
                s['fx'], s['fxt'] = r['FX'], t
            s['ff'] = mx(s['ff'], r.get('FF'))
            if r.get('FX') is not None and (S['gust'] is None or r['FX'] > S['gust'][0]):
                S['gust'] = [r['FX'], sid, t]
    if irgendwo and dp is not None:            # Föhntermine mit bekannter Druckdifferenz, davon ohne Südüberdruck
        S['fdp'] = S.get('fdp', 0) + 1
        if ohne_dp:
            S['odp'] = S.get('odp', 0) + 1
    v = data.get('VAD', {}).get(t)
    if v:
        S['vad']['tmax'] = mx(S['vad']['tmax'], v.get('T'))
        S['vad']['umin'] = mn(S['vad']['umin'], v.get('U'))
        S['vad']['rr'] += v.get('R') or 0
    b = data.get('balzers-oksaboda', {}).get(t)
    if b:
        S['bal_rr'] += b.get('R') or 0
        B = S.setdefault('bal', {'tmax': None, 'umin': None})
        B['tmax'] = mx(B['tmax'], b.get('T'))
        B['umin'] = mn(B['umin'], b.get('U'))


def merge(A, B):
    A['n'] += B['n']
    for sid, s in B['st'].items():
        a = A['st'].setdefault(sid, dict(s, f=0, m=0, fx=None, fxt=None, ff=None, k=-1, kt=None, s3=0, s4=0, s5=0, s6=0))
        a['f'] += s['f']; a['m'] += s['m']; a['ff'] = mx(a['ff'], s['ff'])
        if s.get('k', -1) > a.get('k', -1):
            a['k'], a['kt'] = s['k'], s.get('kt')
        a['s3'] = a.get('s3', 0) + s.get('s3', 0)
        a['odp'] = a.get('odp', 0) + s.get('odp', 0)
        for n in (4, 5, 6):
            a['s%d' % n] = a.get('s%d' % n, 0) + s.get('s%d' % n, 0)
        if s['fx'] is not None and (a['fx'] is None or s['fx'] > a['fx']):
            a['fx'], a['fxt'] = s['fx'], s['fxt']
    if B['gust'] and (not A['gust'] or B['gust'][0] > A['gust'][0]):
        A['gust'] = B['gust']
    A['dp'] = mx(A['dp'], B['dp'])
    A['dp_min'] = mn(A.get('dp_min'), B.get('dp_min'))
    A['odp'] = A.get('odp', 0) + B.get('odp', 0)
    A['fdp'] = A.get('fdp', 0) + B.get('fdp', 0)
    A['vad']['tmax'] = mx(A['vad']['tmax'], B['vad']['tmax'])
    A['vad']['umin'] = mn(A['vad']['umin'], B['vad']['umin'])
    A['vad']['rr'] += B['vad']['rr']
    A['bal_rr'] += B['bal_rr']
    a_b, b_b = A.setdefault('bal', {'tmax': None, 'umin': None}), B.get('bal') or {}
    a_b['tmax'] = mx(a_b['tmax'], b_b.get('tmax'))
    a_b['umin'] = mn(a_b['umin'], b_b.get('umin'))


def iso(t):
    return time.strftime('%Y-%m-%dT%H:%MZ', time.gmtime(t))


def kmh(ms):
    return None if ms is None else round(ms * 3.6)


def summary(case, end=None):
    """Fall für die Liste aufbereiten (Zeiten UTC)."""
    S = case['stats']
    last = case['last_on'] + TEN
    st = []
    for sid, s in S['st'].items():
        if s['f'] == 0 and s['m'] == 0 and s['fx'] is None:
            continue
        st.append({'id': sid, 'name': s['name'], 'netz': s['netz'], 'foehn_h': round(s['f'] / 6, 1),
                   'mischluft_h': round(s['m'] / 6, 1), 'boe_kmh': kmh(s['fx']),
                   'boe_zeit': iso(s['fxt']) if s['fxt'] else None, 'mittel_kmh': kmh(s['ff']),
                   # höchste erreichte Stufe (0 kein Föhn … 4 orkanartiger Föhn) und Dauer von Föhnsturm/orkanartigem Föhn
                   'stufe_max': s.get('k') if s.get('k', -1) >= 0 else None, 'stufe_zeit': iso(s['kt']) if s.get('kt') else None,
                   'sturm_h': round(s.get('s3', 0) / 6, 1), 'orkan_h': round(s.get('s4', 0) / 6, 1),
                   'foehnorkan_h': round(s.get('s5', 0) / 6, 1), 'extrem_h': round(s.get('s6', 0) / 6, 1),
                   # Föhn oder Föhnmischluft gemessen, während Lugano – Zürich höchstens 0 hPa (Hinweis, keine Umstufung)
                   'ohne_suedueberdruck_h': round(s.get('odp', 0) / 6, 1)})
    st.sort(key=lambda x: (-x['foehn_h'], -(x['boe_kmh'] or 0)))
    g = S['gust']
    return {
        'id': iso(case['start']),
        'beginn': iso(case['start']),
        'ende': iso(last) if end else None,
        'dauer_h': round((last - case['start']) / H, 1),
        'beginn_unsicher': case.get('unsure', False),
        'spitzenboe': {'kmh': kmh(g[0]), 'station': STNAMES[g[1]][0], 'zeit': iso(g[2])} if g else None,
        'stufe_max': max([x['stufe_max'] for x in st if x.get('stufe_max') is not None] or [None], key=lambda v: -1 if v is None else v),
        'dp_max_hpa': S['dp'],
        'dp_min_hpa': S.get('dp_min'),
        'ohne_suedueberdruck_h': round(S.get('odp', 0) / 6, 1),
        # Verdachtsfall: mehr als die Hälfte der gemessenen Föhnzeit ohne Südüberdruck (Lugano – Zürich höchstens 0 hPa)
        'verdacht': bool(S.get('fdp')) and S.get('odp', 0) > S.get('fdp', 0) / 2,
        'vaduz': {'tmax': S['vad']['tmax'], 'umin': S['vad']['umin'], 'regen_mm': round(S['vad']['rr'], 1)},
        'balzers_oksaboda_regen_mm': round(S['bal_rr'], 1),
        'balzers_oksaboda': {'tmax': (S.get('bal') or {}).get('tmax'), 'umin': (S.get('bal') or {}).get('umin')},
        'stationen': st,
    }


STNAMES = {**{a: (n, 'MeteoSchweiz') for a, (n, _) in SMN.items()},
           **{i: (n, 'Wetterring') for i, (n, _, _) in WR.items()}}


def load_json(path, default):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save_json(path, obj):
    d = os.path.dirname(path)
    if d:
        os.makedirs(d, exist_ok=True)
    tmp = path + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(obj, f, ensure_ascii=False, indent=1)
        f.write('\n')
    os.replace(tmp, path)


# Vorübergehend: Windrichtung defekt -> Föhn, wenn Böe (10 min) > fx_kmh und an der Referenzstation gleichzeitig Föhnindex >= 1.
# Eintrag entfernen, sobald die Windrichtung wieder stimmt.
DD_DEFEKT = {
    'triesenberg': {'ref': 'triesen-langgasse', 'fx_kmh': 30},   # seit 18.12.2026 (am 19.12. kurz entfernt, Störungen wieder da)
}


def laden(daten, extra=()):
    """Messreihen aller Stationen und Föhnindex je 10-Minuten-Termin (auch für verlauf.py)"""
    data = {}
    for ab in list(SMN) + ['GUE', 'LUG', 'SMA', 'KLO'] + list(extra):
        data[ab] = parse_csv(smn_path(daten, ab))
    for sid in WR:
        data[sid] = parse_csv(os.path.join(daten, 'wetterring-data', sid + '.csv'))
    gue = gue_hourly([data['GUE'][t] for t in sorted(data['GUE'])])
    idx = {}
    for ab, (_, th) in SMN.items():
        rows = [data[ab][t] for t in sorted(data[ab])]
        calc = foehn_index(rows, gue, th) if th else {}
        # offizieller MeteoSchweiz-Wert, wenn vorhanden, sonst eigene Berechnung
        idx[ab] = {r['t']: (int(r['FI']) if r.get('FI') is not None else calc.get(r['t'])) for r in rows}
    for sid, (_, h, w) in WR.items():
        rows = [data[sid][t] for t in sorted(data[sid])]
        idx[sid] = foehn_index_wr(rows, gue, w, h) if w and rows else {}
    # Ersatzregel bei defekter Windrichtung (wie DD_DEFEKT in foehn-live.html)
    for sid, e in DD_DEFEKT.items():
        if sid not in idx or e['ref'] not in idx:
            continue
        ref = idx[e['ref']]
        neu = {}
        for t in idx[sid]:
            r = data[sid].get(t) or {}
            fx, ri = r.get('FX'), ref.get(t)
            neu[t] = None if fx is None or ri is None else (2 if fx * 3.6 > e['fx_kmh'] and ri >= 1 else 0)
        idx[sid] = neu
    return data, idx


def main():
    ap = argparse.ArgumentParser(description='Föhnfälle aufzeichnen')
    ap.add_argument('--daten', default='site')
    ap.add_argument('--liste', default='faelle/foehnfaelle.json')
    ap.add_argument('--zustand', default='site/wetterring-data/_fall.json')
    ap.add_argument('--archiv', default=None, help='Ordner des Stundenarchivs (Statistik, Modellkontrolle)')
    a = ap.parse_args()

    data, idx = laden(a.daten)
    orkan_ereignisse(data, idx)

    if a.archiv:
        try:
            import foehn_archiv
            print('Archiv: %d Stunden aktualisiert' % foehn_archiv.update(a.archiv, data, idx))
        except Exception as e:  # das Archiv darf die Föhnfälle nie blockieren
            print('Archiv fehlgeschlagen: %s' % e)

    # bis wohin auswerten: letzter Vaduz-Wert (MeteoSchweiz liefert verzögert), sonst letzter Oksaboda-Wert
    vad_t = [t for t, v in idx['VAD'].items() if v is not None]
    bal_t = [t for t, v in idx['balzers-oksaboda'].items() if v is not None]
    if not vad_t and not bal_t:
        print('Föhnfälle: keine Daten der Leitstationen')
        return 0
    t_end = max(vad_t) if vad_t and (not bal_t or max(bal_t) - max(vad_t) < 3 * H) else max(bal_t)
    all_t = [t for ab in LEAD for t in idx[ab]]
    t_first = min(all_t)

    Z = load_json(a.zustand, {})
    liste = load_json(a.liste, [])
    first_run = 'last' not in Z
    t = max(t_first, Z['last'] + TEN) if not first_run else t_first
    t = t // TEN * TEN
    case, cand, tail = Z.get('case'), Z.get('cand', []), Z.get('tail')
    closed = []
    # einmalig nachtragen: höchste Föhnstufe (Föhnsturm/orkanartig) für den laufenden und frühere Fälle aus den vorhandenen Daten
    def stufe_aus_daten(t0, t1):
        tmp = new_stats()
        for tt in range(t0 // TEN * TEN, t1 + 1, TEN):
            add_slot(tmp, tt, data, idx)
        return tmp['st']
    if case and not case['stats'].get('stufe_v') and 'last' in Z:
        for sid, v in stufe_aus_daten(case['start'], Z['last']).items():
            if sid in case['stats']['st']:
                case['stats']['st'][sid].update({k: v.get(k) for k in ('k', 'kt', 's3', 's4') if k in v})
        case['stats']['stufe_v'] = 1
    t_wr = min([t for sid in WR for t in data.get(sid, {})] or [t_first])

    def neu_rechnen(c):
        """Kennzahlen eines Falls aus den vollständigen Messdaten (MeteoSchweiz liefert verzögert, einzelne Werte kommen
        erst nach der fortlaufenden Auswertung an). Nur wenn die Daten ab Fallbeginn noch vorhanden sind."""
        if c['start'] < max(t_first, t_wr):
            return
        c['stats'] = new_stats()
        for tt in range(c['start'], c['last_on'] + 1, TEN):
            add_slot(c['stats'], tt, data, idx)

    neu_liste = False
    # Ändern sich die Ersatzregeln (DD_DEFEKT), die Kennzahlen des laufenden Falls und der abgeschlossenen Fälle, deren
    # Messdaten noch vorhanden sind, rückwirkend neu berechnen
    sig = json.dumps([DD_DEFEKT, STURM_KMH, 'v4'], sort_keys=True)   # v3: Hinweis Föhn ohne Südüberdruck, v4: Tmax/Umin Balzers Oksaboda
    if Z.get('defekt') != sig and 'last' in Z:
        if case:
            neu_rechnen(case)
        for k, c in enumerate(liste):
            if not c.get('ende'):
                continue
            t0 = calendar.timegm(time.strptime(c['beginn'], '%Y-%m-%dT%H:%MZ'))
            t1 = calendar.timegm(time.strptime(c['ende'], '%Y-%m-%dT%H:%MZ')) - TEN
            if t0 < max(t_first, t_wr):
                continue                    # Daten nicht mehr vollständig vorhanden: Fall bleibt wie gespeichert
            nc = {'start': t0, 'last_on': t1, 'stats': new_stats(), 'unsure': c.get('beginn_unsicher', False)}
            for tt in range(t0, t1 + 1, TEN):
                add_slot(nc['stats'], tt, data, idx)
            liste[k] = summary(nc, end=True)
            neu_liste = True
        print('Föhnfälle: Kennzahlen nach geänderten Regeln (Ersatzregel, Sturmstufen) neu berechnet')
    for c in liste:
        if 'stufe_max' in c or not c.get('ende'):
            continue
        t0 = calendar.timegm(time.strptime(c['beginn'], '%Y-%m-%dT%H:%MZ'))
        t1 = calendar.timegm(time.strptime(c['ende'], '%Y-%m-%dT%H:%MZ')) - TEN
        if t0 < t_first:
            c['stufe_max'] = None          # Daten nicht mehr vorhanden
        else:
            st = stufe_aus_daten(t0, t1)
            for x in c.get('stationen', []):
                v = st.get(x['id'], {})
                x.update({'stufe_max': v.get('k') if v.get('k', -1) >= 0 else None, 'stufe_zeit': iso(v['kt']) if v.get('kt') else None,
                          'sturm_h': round(v.get('s3', 0) / 6, 1), 'orkan_h': round(v.get('s4', 0) / 6, 1)})
            ks = [x['stufe_max'] for x in c.get('stationen', []) if x.get('stufe_max') is not None]
            c['stufe_max'] = max(ks) if ks else None
        neu_liste = True
    while t <= t_end:
        on = any(idx[ab].get(t) == 2 for ab in LEAD)
        slot = new_stats()
        add_slot(slot, t, data, idx)
        if on:
            if case:
                if tail:
                    merge(case['stats'], tail)
                    tail = None
                merge(case['stats'], slot)
                case['last_on'] = t
            else:
                if cand and cand[-1]['t'] != t - TEN:
                    cand = []
                cand.append({'t': t, 's': slot})
                if len(cand) >= START_SLOTS:
                    case = {'start': cand[0]['t'], 'last_on': t, 'stats': new_stats(),
                            'unsure': first_run and cand[0]['t'] == t_first}
                    for c in cand:
                        merge(case['stats'], c['s'])
                    cand = []
        else:
            cand = []
            if case:
                if tail is None:
                    tail = new_stats()
                merge(tail, slot)
                if t - case['last_on'] >= END_GAP:
                    neu_rechnen(case)
                    closed.append(summary(case, end=True))
                    case, tail = None, None
        t += TEN
    if case:
        neu_rechnen(case)
        case['stats']['stufe_v'] = 1
    Z = {'defekt': sig, 'last': t_end, 'case': case, 'cand': cand, 'tail': tail, 'stand': iso(t_end),
         'laufend': summary(case) if case else None}
    save_json(a.zustand, Z)
    if closed or neu_liste:
        ids = {c['id'] for c in liste}
        liste = [c for c in liste] + [c for c in closed if c['id'] not in ids]
        liste.sort(key=lambda c: c['beginn'], reverse=True)
        save_json(a.liste, liste)
    print('Föhnfälle: ausgewertet bis %s UTC, %s, %d neu abgeschlossen, %d in der Liste'
          % (iso(t_end), 'Föhnfall läuft seit ' + iso(case['start']) if case else 'kein laufender Fall',
             len(closed), len(liste)))
    return 0


if __name__ == '__main__':
    sys.exit(main())
