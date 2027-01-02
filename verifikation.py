#!/usr/bin/env python3
"""Modellkontrolle: Wie gut lag ICON-CH1 (bzw. mit --modell ch2 ICON-CH2) mit dem Föhn?

Vergleicht das Prognose-Archiv (faelle/prognosen, je Lauf und Station Kategorie 0–4 je Stunde; Föhn = 2 oder 3, 4 = Bergwind ohne Südantrieb)
mit dem Stundenarchiv der Messungen (faelle/archiv, Föhnindex je 10 Minuten).

Gemessen Föhn in einer Stunde: mindestens 30 Minuten Föhn (Index 2), mindestens 40 Minuten gültige Werte.
Laut Modell Föhn: Kategorie 2 oder 3 (Föhn bis zum Boden), gleich wie der Ausblick auf der Seite.
Der Modellwert zur vollen Stunde T wird mit der gemessenen Stunde (T−1 h, T] verglichen.

1) Stunden: Treffer, Fehlalarme, verpasste Föhnstunden je Station und Vorlaufzeit (1–6, 7–12, 13–24, 25–33 h).
2) Föhnbeginn und Föhnende: Für jede gemessene Föhnphase (mind. 2 h, Lücken bis 1 h überbrückt) der letzte Lauf,
   der mindestens 3 Stunden vorher gerechnet wurde. Abweichung = Modell minus Messung (positiv: Modell zu spät).
   Gemessene Föhnphasen aus dem 10-Minuten-Verlauf (faelle/verlauf und Arbeitsordner), sonst stündlich.
   Weil das Modell nur Stundenwerte liefert, werden Beginn (Zeit der ersten Föhnmessung) und Ende (Zeit der
   letzten Föhnmessung) auf die Stunde gerundet: xx:10, xx:20, xx:30 zur vorhergehenden vollen Stunde,
   xx:40, xx:50 zur nächsten, xx:00 bleibt.
3) Beurteilung je Föhnphase: Übereinstimmung von gemessener (gerundeter) und vorhergesagter Föhnzeit in Stunden,
   aus dem letzten Lauf mindestens 3 Stunden vor Föhnbeginn, im Fenster 12 h vor Beginn bis 12 h nach Ende:
   gemeinsame Föhnstunden / (gemeinsame + nur gemessene + nur vorhergesagte Föhnstunden).
   100 % nur, wenn Beginn und Ende auf die Stunde genau stimmen; jede Abweichung und jeder Fehlalarm im Fenster zählt.

ICON-CH2 (--modell ch2, Archiv faelle/prognosen-ch2): Vorlaufzeiten in Tagen (1–24 h … 97–120 h) und zusätzlich
je Föhnphase die Beurteilung je Vorlauftag (Feld "tage"): für Tag d der letzte Lauf mindestens (d−1)·24 h
(und mindestens 3 h) vor Föhnbeginn, aber weniger als d·24 h davor.

Stärke (Feld "staerke", ab Läufen mit archiviertem Wind): je abgeschlossener Föhnphase die gemessene Spitzenböe,
der mittlere Mittelwind und die Föhnstufe (Föhn, Föhnsturm > 75, orkanartig > 100, Föhnorkan mehrmals > 120,
extremer Föhnorkan mehrmals > 140 km/h) gegen den letzten Lauf mind. 3 h vor Föhnbeginn (Mittelwind in den
gemessenen Föhnstunden, Spitzenböe auch ±2 h daneben); bei ICON-CH2 zusätzlich je Vorlauftag.

Böen-Spanne (Feld "spanne", ab Läufen mit archivierten Ensemble-Böen, seit 2.1.2027): je abgeschlossener Föhnphase, ob
die gemessene Spitzenböe in der Spanne der Ensemble-Böen lag (wie «Böen 120–140 km/h» auf der Seite: je Lauf mit Föhn
die höchste Böe seiner Föhnstunden in der Phase ±2 h, 10. bis 90. Perzentil, auf 10 km/h gerundet), aus dem letzten Lauf
mind. 3 h vor Föhnbeginn; "lage": in, unter oder ueber.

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
STUFEN_CH2 = [(1, 24), (25, 48), (49, 72), (73, 96), (97, 120)]   # ICON-CH2: Vorlauf in Tagen
TAG = 24 * H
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


TEN = 600


def verlauf10(ordner_liste):
    """-> {station: {intervallbeginn_unix: True (Föhn, Index 2) / False}} aus den Tagesdateien des Verlaufs"""
    out = {}
    for ordner in ordner_liste:                     # später genannte Ordner sind neuer und überschreiben
        for p in sorted(glob.glob(os.path.join(ordner, '????-??-??.json'))):
            d = lade_json(p, {})
            t0 = d.get('t0')
            if not t0:
                continue
            for sid, a in (d.get('s') or {}).items():
                m = out.setdefault(sid, {})
                for k, e in enumerate(a):
                    if e and len(e) > 3 and e[3] is not None and e[3] >= 0:
                        m[t0 + k * TEN - TEN] = e[3] >= 2
    return out


def wind10(ordner_liste):
    """-> {station: {intervallbeginn_unix: (Mittelwind, Böe) km/h}} aus den Tagesdateien des Verlaufs"""
    out = {}
    for ordner in ordner_liste:
        for p in sorted(glob.glob(os.path.join(ordner, '????-??-??.json'))):
            d = lade_json(p, {})
            t0 = d.get('t0')
            if not t0:
                continue
            for sid, a in (d.get('s') or {}).items():
                m = out.setdefault(sid, {})
                for k, e in enumerate(a):
                    if e and len(e) > 2 and (e[1] is not None or e[2] is not None):
                        m[t0 + k * TEN - TEN] = (e[1], e[2])
    return out


def wind_laeufe(prog_dir):
    """-> [(ref_unix, {station: {stundenbeginn_unix: (Mittelwind, Böe)}})] aus dem Feld "wind" des Prognose-Archivs"""
    out = []
    for p in sorted(glob.glob(os.path.join(prog_dir, '*.json'))):
        for ref, r in lade_json(p, {}).items():
            w = r.get('wind')
            if not w:
                continue
            try:
                ref_t, t0 = t_iso(ref), t_iso(r['t0'])
            except (KeyError, ValueError):
                continue
            st = {}
            for sid, v in w.items():
                ff, fx = v.get('ff') or [], v.get('fx') or []
                st[sid] = {t0 + k * H - H: (ff[k] if k < len(ff) else None, fx[k] if k < len(fx) else None)
                           for k in range(max(len(ff), len(fx)))}
            out.append((ref_t, st))
    out.sort(key=lambda x: x[0])
    return out


def ens_laeufe(prog_dir):
    """-> [(ref_unix, {station: {stundenbeginn_unix: [Böe je Lauf, 0 = kein Föhn]}})] aus dem Feld "ensfx" des Prognose-Archivs"""
    out = []
    for p in sorted(glob.glob(os.path.join(prog_dir, '*.json'))):
        for ref, r in lade_json(p, {}).items():
            ex = r.get('ensfx')
            if not ex:
                continue
            try:
                ref_t, t0 = t_iso(ref), t_iso(r['t0'])
            except (KeyError, ValueError):
                continue
            st = {}
            for sid, rows in ex.items():
                n = max((len(x) for x in rows), default=0)
                st[sid] = {t0 + k * H - H: [x[k] if k < len(x) else 0 for x in rows] for k in range(n)}
            out.append((ref_t, st))
    out.sort(key=lambda x: x[0])
    return out


def spanne_modell(pred_e, b, e):
    """Böen-Spanne des Ensembles wie auf der Seite: je Lauf mit Föhn die höchste Böe seiner Föhnstunden in der gemessenen
    Föhnphase (auch ±2 h daneben), davon 10. bis 90. Perzentil, auf 10 km/h gerundet; mind. 3 Läufe mit Föhn."""
    mx = {}
    for t, gs in pred_e.items():
        if b - 2 * H <= t < e + 2 * H:
            for j, g in enumerate(gs):
                if g:
                    mx[j] = max(mx.get(j, 0), g)
    v = sorted(mx.values())
    if len(v) < 3:
        return None

    def q(f):
        x = (len(v) - 1) * f
        i = int(x)
        return v[i] + (v[min(i + 1, len(v) - 1)] - v[i]) * (x - i)
    r10 = lambda x: int(round(x / 10.0)) * 10
    lo, hi = r10(q(.1)), r10(q(.9))
    if hi <= lo:
        hi = lo + 10
    return {'lo': lo, 'hi': hi, 'n': len(v)}


def stufe(boeen):
    """Föhnstufe aus Böen (km/h) wie auf der Seite: 0 Föhn, 1 Föhnsturm (> 75), 2 orkanartig (> 100),
    3 Föhnorkan (mehrmals > 120), 4 extremer Föhnorkan (mehrmals > 140)"""
    b = [x for x in boeen if x is not None]
    if not b:
        return None
    if sum(x > 140 for x in b) >= 2:
        return 4
    if sum(x > 120 for x in b) >= 2:
        return 3
    return 2 if max(b) > 100 else 1 if max(b) > 75 else 0


def staerke_modell(pred_w, b, e):
    """Modell in der gemessenen Föhnphase [b, e) (Stunden): mittlerer Mittelwind; Spitzenböe auch ±2 h daneben,
    damit eine leicht verschobene Phase die Stärke nicht verfälscht."""
    ff = [v[0] for t, v in pred_w.items() if b <= t < e and v[0] is not None]
    fx = [v[1] for t, v in pred_w.items() if b - 2 * H <= t < e + 2 * H and v[1] is not None]
    if not fx:
        return None
    return {'ff': round(sum(ff) / len(ff)) if ff else None, 'fx': max(fx), 'stufe': stufe(fx)}


def phasen10(serie, jetzt):
    """Gemessene Föhnphasen auf 10 Minuten: [(beginn, ende, abgeschlossen)], Lücken bis 1 h überbrückt, mind. 2 h"""
    zeiten = sorted(t for t, on in serie.items() if on)
    roh, start, last, n = [], None, None, 0
    for t in zeiten:
        if start is not None and t - last <= H + TEN:
            last, n = t, n + 1
            continue
        if start is not None:
            roh.append((start, last + TEN, n))
        start, last, n = t, t, 1
    if start is not None:
        roh.append((start, last + TEN, n))
    res = []
    for b, e, n in roh:
        if e - b < 2 * H or n < 6:
            continue
        nach = [serie.get(e + k * TEN) for k in range(7)]
        res.append((b, e, all(x is False for x in nach) or jetzt - e > 6 * H))
    return res


def modell10(pred):
    """Stundenwerte eines Laufs -> Föhnblöcke [(beginn, ende)] (Lücken bis 1 h überbrückt) und abgedeckter Zeitraum"""
    gueltig = sorted(t for t, v in pred.items() if v is not None)
    return bloecke(pred), (gueltig[0], gueltig[-1] + H) if gueltig else (None, None)


def runde(ts):
    """Messzeit auf die Stunde: xx:10–xx:30 zur vorhergehenden, xx:40–xx:50 zur nächsten, xx:00 bleibt"""
    m = ts % H
    return ts if m == 0 else ts - m if m <= 1800 else ts - m + H


def stundenphase(b, e):
    """10-Minuten-Phase [b, e) (b = Beginn des ersten Föhnintervalls, e = Zeit der letzten Föhnmessung) -> Stunden"""
    return runde(b + TEN), runde(e)


def beurteilung(serie, b, e, pred, ref, andere):
    """Übereinstimmung einer Föhnphase (auf Stunden gerundet) mit einem Lauf (Stundenraster)"""
    bl, (h0, h1) = modell10(pred)
    w0, w1 = max(b - FENSTER, ref, h0 or 0), min(e + FENSTER, h1 or 0)
    if w1 <= w0 or h1 < e:                       # Lauf reicht nicht bis zum Ende der Phase
        return None
    gem = nur_m = nur_p = 0
    for t in range(w0 - w0 % H, w1, H):
        if any(a0 <= t < a1 for a0, a1 in andere):   # andere gemessene Föhnphase: nicht werten
            continue
        m = b <= t < e
        if not m and all(serie.get(t + k * TEN) is None for k in range(6)):   # Stunde ohne Messung: nicht werten
            continue
        p = any(x0 <= t < x1 for x0, x1 in bl)
        if m and p:
            gem += 1
        elif m:
            nur_m += 1
        elif p:
            nur_p += 1
    tot = gem + nur_m + nur_p
    if not tot:
        return None
    nah = [x for x in bl if x[1] > w0 and x[0] < w1]
    r = {'gemessen': [iso(b), iso(e)], 'lauf': iso(ref), 'vorlauf_h': round((b - ref) / H, 1),
         'pct': round(100 * gem / tot), 'gemeinsam_h': gem, 'nur_gemessen_h': nur_m, 'nur_modell_h': nur_p}
    if nah:
        r['modell'] = [iso(max(w0, min(x[0] for x in nah))), iso(min(w1, max(x[1] for x in nah)))]
    return r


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


def auswerten(laeufe, mess, namen, jetzt, m10=None, stufen=None, tage=0, wl=None, w10=None, el=None):
    """tage > 0 (ICON-CH2): zusätzlich Beurteilung je Vorlauftag 1…tage (Lauf mind. (Tag−1)·24 h vor Föhnbeginn).
    wl/w10: Wind der Läufe und gemessener Wind – Stärke je abgeschlossener Föhnphase (Böe, Mittelwind, Stufe)."""
    STUFEN = stufen or globals()['STUFEN']
    wl, w10, el = wl or [], w10 or {}, el or []
    res = {}
    for sid in sorted(set(mess) | {s for _, st in laeufe for s in st}):
        serie = mess.get(sid, {})
        stunden = {'%d-%d' % s: [0, 0, 0, 0] for s in STUFEN}      # Treffer, Fehlalarm, verpasst, richtig ohne
        staerke, spanne = [], []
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
        beginn, ende, urteil = [], [], []
        s10 = (m10 or {}).get(sid)
        if s10:   # gemessene Phasen auf 10 Minuten, Beginn und Ende auf die Stunde gerundet (Modell: Stundenwerte)
            ph = [(*stundenphase(b, e), f, b + TEN, e) for b, e, f in phasen10(s10, jetzt)]
            ph = [x for x in ph if x[1] > x[0]]
        else:
            ph = [(b, e, f, None, None) for b, e, f in phasen(serie, jetzt)]
        for b, e, fertig, b10, e10 in ph:
            ref, pred = letzter_lauf(laeufe, b - VORLAUF_MIN, sid)
            if ref is not None and max(pred) >= b:                 # Lauf deckt den Beginn ab
                kand = [t for t, on in sorted(pred.items()) if on and t >= ref and abs(t - b) <= FENSTER]
                ev = {'gemessen': iso(b), 'lauf': iso(ref), 'vorlauf_h': round((b - ref) / H, 1)}
                if b10:
                    ev['messung'] = iso(b10)
                if kand:
                    ev['modell'] = iso(kand[0])
                    ev['abw_h'] = round((kand[0] - b) / H, 2)
                else:
                    ev['verpasst'] = True
                beginn.append(ev)
            if fertig:
                ref, pred = letzter_lauf(laeufe, e - VORLAUF_MIN, sid)
                if ref is not None and max(pred) >= e:
                    bl = [x for x in bloecke(pred) if x[1] > b and x[0] < e + FENSTER]
                    ev = {'gemessen': iso(e), 'lauf': iso(ref), 'vorlauf_h': round((e - ref) / H, 1)}
                    if e10:
                        ev['messung'] = iso(e10)
                    if bl:
                        pe = max(x[1] for x in bl)
                        ev['modell'] = iso(pe)
                        ev['abw_h'] = round((pe - e) / H, 2)
                    else:
                        ev['verpasst'] = True
                    ende.append(ev)
                # Beurteilung: Lauf vor dem Föhnbeginn, Beginn und Ende auf 10 Minuten genau
                ref, pred = letzter_lauf(laeufe, b - VORLAUF_MIN, sid)
                if ref is not None and s10:
                    andere = [(x[0], x[1]) for x in ph if (x[0], x[1]) != (b, e)]
                    u = beurteilung(s10, b, e, pred, ref, andere)
                    if u:
                        u['messung'] = [iso(b10), iso(e10)]
                    if tage:
                        jt = {}
                        for d in range(1, tage + 1):
                            r2, p2 = letzter_lauf(laeufe, b - max(VORLAUF_MIN, (d - 1) * TAG), sid)
                            if r2 is None or b - r2 >= d * TAG:     # kein Lauf mit passendem Vorlauf
                                continue
                            u2 = beurteilung(s10, b, e, p2, r2, andere)
                            if u2:
                                jt[str(d)] = u2['pct']
                        if jt:
                            u = u or {'gemessen': [iso(b), iso(e)], 'messung': [iso(b10), iso(e10)]}
                            u['tage'] = jt
                    if u:
                        urteil.append(u)
                # Stärke: gemessen (10 Minuten) gegen den letzten Lauf mit Wind mind. 3 h vor dem Föhnbeginn
                ws = w10.get(sid, {})
                if b10 and ws:
                    mm = [v for t, v in ws.items() if b10 - TEN <= t < e10]
                    mff = [v[0] for v in mm if v[0] is not None]
                    mfx = [v[1] for v in mm if v[1] is not None]
                    if mfx:
                        ev = {'gemessen': [iso(b10), iso(e10)], 'm': {'ff': round(sum(mff) / len(mff)) if mff else None,
                                                                      'fx': round(max(mfx)), 'stufe': stufe(mfx)}}
                        r2, p2 = letzter_lauf(wl, b - VORLAUF_MIN, sid)
                        if r2 is not None:
                            pm = staerke_modell(p2, b, e)
                            if pm:
                                ev.update({'lauf': iso(r2), 'vorlauf_h': round((b - r2) / H, 1), 'p': pm})
                        if tage:
                            jt = {}
                            for d in range(1, tage + 1):
                                r3, p3 = letzter_lauf(wl, b - max(VORLAUF_MIN, (d - 1) * TAG), sid)
                                if r3 is None or b - r3 >= d * TAG:
                                    continue
                                pm = staerke_modell(p3, b, e)
                                if pm:
                                    jt[str(d)] = pm
                            if jt:
                                ev['tage'] = jt
                        if 'p' in ev or 'tage' in ev:
                            staerke.append(ev)
                        # Böen-Spanne des Ensembles (letzter Lauf mind. 3 h vor Föhnbeginn): lag die gemessene Spitzenböe darin?
                        r4, p4 = letzter_lauf(el, b - VORLAUF_MIN, sid)
                        sp = spanne_modell(p4, b, e) if r4 is not None else None
                        if sp:
                            fx = round(max(mfx))
                            spanne.append({'gemessen': [iso(b10), iso(e10)], 'fx': fx, 'lauf': iso(r4), 'vorlauf_h': round((b - r4) / H, 1),
                                           **sp, 'lage': 'unter' if fx < sp['lo'] else 'ueber' if fx > sp['hi'] else 'in'})
        if any(sum(v) for v in stunden.values()) or beginn or ende or staerke or spanne:
            res[sid] = {'name': namen.get(sid, sid), 'stunden': stunden, 'beginn': beginn[-60:], 'ende': ende[-60:],
                        'beurteilung': urteil[-60:], 'staerke': staerke[-60:], 'spanne': spanne[-60:]}
    return res


def main():
    ap = argparse.ArgumentParser(description='Modellkontrolle ICON-CH1 bzw. ICON-CH2 gegen gemessenen Föhn')
    ap.add_argument('--modell', default='ch1', choices=['ch1', 'ch2'])
    ap.add_argument('--prognosen', default='faelle/prognosen')
    ap.add_argument('--archiv', default='faelle/archiv')
    ap.add_argument('--out', default='site/verifikation.json')
    ap.add_argument('--verlauf', action='append', default=None,
                    help='Ordner mit 10-Minuten-Verlauf (mehrfach möglich; Standard: faelle/verlauf und site/wetterring-data/verlauf)')
    a = ap.parse_args()
    laeufe = prognosen(a.prognosen)
    mess, namen = messung(a.archiv)
    ordner = a.verlauf or ['faelle/verlauf', 'site/wetterring-data/verlauf']
    m10 = verlauf10(ordner)
    w10 = wind10(ordner)
    wl = wind_laeufe(a.prognosen)
    el = ens_laeufe(a.prognosen)
    jetzt = int(time.time())
    out = {
        'stand': iso(jetzt),
        'laeufe': len(laeufe),
        'erster_lauf': iso(laeufe[0][0]) if laeufe else None,
        'regeln': {'gemessen': 'mind. 30 min Föhn (Index 2) in der Stunde', 'modell': 'Föhn bis zum Boden (Kategorie 2 oder 3)',
                   'vorlauf_min_h': VORLAUF_MIN // H, 'fenster_h': FENSTER // H,
                   'beurteilung': 'gemeinsame Föhnstunden / (gemeinsame + nur gemessene + nur vorhergesagte); Messbeginn/-ende gerundet: xx:10–30 abrunden, xx:40–50 aufrunden'},
        'modell': 'ICON-CH2' if a.modell == 'ch2' else 'ICON-CH1',
        'stufen': ['%d-%d' % x for x in (STUFEN_CH2 if a.modell == 'ch2' else STUFEN)],
        'stationen': auswerten(laeufe, mess, namen, jetzt, m10, STUFEN_CH2 if a.modell == 'ch2' else None,
                               5 if a.modell == 'ch2' else 0, wl, w10, el) if laeufe else {},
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
