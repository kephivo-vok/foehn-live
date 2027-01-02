#!/usr/bin/env python3
"""Föhnwahrscheinlichkeit aus dem Ensemble ICON-CH1-EPS (Kontrolllauf + 10 gestörte Läufe) bzw. mit --modell ch2
aus ICON-CH2-EPS (Kontrolllauf + 20 gestörte Läufe, bis 120 h; Seite zeigt daraus die Wahrscheinlichkeit je Tag).

Die Höhenwinde aller Ensemble-Mitglieder wären zu gross (rund 180 MB je Mitglied, Variable und Stunde).
Deshalb wird je Mitglied der Wind auf 10 m über Boden (U_10M, V_10M) an der Gitterzelle jeder Station ausgewertet
(zusätzlich die Böe VMAX_10M und der Mittelwind in km/h – für die Stärke des Föhns und die Modellkontrolle):
Föhn = Wind aus dem Südsektor (120–250°) mit mindestens S m/s.
Die Schwelle S wird je Station am Kontrolllauf abgestimmt: gewählt wird der Wert, bei dem der 10-m-Wind des
Kontrolllaufs am besten mit der Föhneinstufung des Ausblicks übereinstimmt (Wind in der untersten Schicht des
Querschnitts, foehn-section.json). So meint die Wahrscheinlichkeit dasselbe wie der Ausblick auf der Seite.

Föhn nur mit Antrieb (wie die Seite): je Mitglied Südüberdruck Lugano – Zürich (PMSL) über 0 hPa und Südwind auf
der Alpensüdseite, hier aus dem 10-m-Wind auf den Pässen San Bernardino und Splügen (Schwelle am Kontrolllauf auf
den Südwind im Querschnitt abgestimmt). Ohne Antrieb zählt ein Mitglied nicht als Föhn (föhnähnlicher Bergwind).

Föhnindex im Modell (seit 30.12.2026): Für Stationen mit Grenzwerten zählt ein Mitglied nicht mehr allein nach Wind
und Richtung, sondern nach demselben Föhnindex wie die Messung – Dürr (2008) für die MeteoSchweiz-Stationen, die
Wetterring-Methode für die Wetterring-Stationen. Dazu je Mitglied und Stunde an der Station: Temperatur und Taupunkt
auf 2 m (T_2M, TD_2M -> relative Feuchte), Bodendruck (PS) -> potenzielle Temperatur θ; Referenz Gütsch (θ und
Windrichtung an der Gitterzelle Gütsch). Kriterien: Δθ Station – Gütsch, Feuchte, Windrichtung im Föhnsektor der
Station, Mittelwind oder Böe (VMAX_10M), Gütsch aus 90–240°; Fortdauer ohne Windkriterium. Gezählt wird jeder Föhn
(Föhnindex 1 oder 2). Stationen ohne Grenzwerte (Altenrhein, Oberriet, Bad Ragaz) und Stunden ohne Temperatur-/
Feuchtewerte: weiterhin Wind aus dem Südsektor. Die Felder werden für mehrere Stunden gleichzeitig geladen.

Ergebnis: model/foehn-ensemble.json
  {"ref_time", "times", "mitglieder": 11, "stationen": {Station: {"m": ["0011…", …], "schwelle": 3.0, "passung": 0.93}}}
  m: je Mitglied eine Zeichenkette mit 1 (Föhn) / 0 / - (keine Daten) je Vorhersagestunde.
Zusätzlich wird der Lauf im Prognose-Archiv ergänzt (Feld "ens"), damit die Modellkontrolle ihn später prüfen kann.

Aufruf (nach icon_foehn_profile.py):
  python3 icon_ensemble.py --schnitt model/foehn-section.json --out model/foehn-ensemble.json --archiv faelle/prognosen
"""
from __future__ import annotations

import argparse
import datetime as dt
import gc
import json
import logging
import math
import os
import sys
import time

import numpy as np

import icon_foehn_profile as ip
import prognose_archiv as pa

SEKTOR = (120, 250)
# Stationen ohne Säule des Querschnitts in der Nähe (kein Ausblick zum Abstimmen): Föhnsektor der Station nach Dürr
# (wie th.sec in foehn-live.html), damit Südwest-Gradientwind am Bodensee nicht als Föhn zählt.
SEKTOR_STATION = {'GUT': (90, 190), 'STG': (90, 200),
                  # Windbirds: Föhnsektor wie die Windbird-Schätzung der Seite (Balzers bis W, Wangs SO)
                  'w1398': (135, 270), 'w1732': (135, 270), 'w1500': (135, 235), 'w1533': (90, 180)}
# Weitere Stationen nur für den Ausblick im Föhnverlauf (nicht im Prognose-Archiv der Modellkontrolle):
# Steg (Wetterring, Hangstation) und die Föhn-Windbirds; Name, Breite, Länge, Höhe
ZUSATZ_STATIONEN = {
    'steg': ('Steg', 47.107575, 9.578306, 1295),
    'w1732': ('Churerstrasse', 47.0629, 9.5091, 475), 'w1398': ('St. Katrinabrunna', 47.0589, 9.5117, 520),
    'w1500': ('Chur 80 m', 46.8599, 9.5263, 590), 'w1533': ('Wangs Landeplatz', 47.0383, 9.4310, 486),
}
SCHWELLEN = [1.5, 2.0, 2.5, 3.0, 3.5, 4.0, 5.0, 6.0]   # m/s, Kandidaten für die Abstimmung
STANDARD = 3.0
PAESSE = {'sanbernardino': (46.4966, 9.1716), 'spluegen': (46.5058, 9.3300)}   # Kammhöhe, für den Südantrieb
GUETSCH = (46.652, 8.616)          # Referenzstation des Föhnindex (Gütsch ob Andermatt)
GUE_SEKTOR = (90, 240)
# Grenzwerte des Föhnindex je Station, wie SMN[].th (Dürr 2008, Tabelle 1) und WRC/WR[].wc bzw. wcSpaeter (Wetterring)
# in foehn-live.html: ddm Hauptrichtung, sec Sektor, uu max. Feuchte %, dth min. Δθ K, ff/fx min. Mittelwind/Böe m/s.
_D = lambda ddm, sec, uu, dth, ff, fx, regel='duerr', h=None: dict(ddm=ddm, sec=sec, uu=uu, dth=dth, ff=ff, fx=fx, regel=regel, h=h)
_W = {'VAD': (170, (60, 260), 50, -2.8, 3.3, 6), 'TRB': (170, (60, 260), 55, -2.0, 3.3, 6), 'STE': (140, (60, 260), 60, -2.8, 3.3, 6),
      'MAU': (240, (120, 280), 50, -2.8, 3.0, 6), 'RUG': (200, (100, 280), 55, -2.8, 3.3, 6), 'BAL': (120, (50, 220), 52, -2.8, 3.3, 6),
      'TRI': (170, (60, 260), 50, -2.8, 3.3, 6), 'SCH': (190, (170, 230), 55, -2.0, 3.3, 6)}
GRENZWERTE = {
    'GUT': _D(150, (90, 190), 58, -3.1, 2.8, 4.9), 'STG': _D(155, (90, 200), 61, -2.7, 3.3, 5.5),
    'VAD': _D(170, (60, 260), 48, -2.8, 4.1, 7.6), 'CHU': _D(200, (140, 260), 57, -3.3, 2.8, 5.4),
    **{sid: _D(*_W[k], regel='wr', h=h) for sid, k, h in [
        ('balzers-maels', 'BAL', 470), ('balzers-oksaboda', 'BAL', 520), ('triesen-langgasse', 'TRI', 530),
        ('triesenberg', 'TRB', 1040), ('steg', 'STE', 1295), ('vaduz-landes-gymn', 'VAD', 460), ('mauren', 'MAU', 450),
        ('gamprin', 'VAD', 470), ('ruggell', 'RUG', 433), ('schellenberg', 'SCH', 620)]},
}
WORKER = 3                         # Vorhersagestunden, die gleichzeitig geladen werden
log = logging.getLogger("foehn-ensemble")


def lade(var, ref, lead, perturbed, tries=3):
    ogd = ip._ogd()
    req = ogd.Request(collection=ip.COLLECTION, variable=var, reference_datetime=ref,
                      perturbed=perturbed, horizon=dt.timedelta(hours=lead))
    for k in range(tries):
        try:
            return ogd.get_from_ogd(req)
        except Exception as e:  # Netz- oder Serverfehler
            if k == tries - 1:
                raise
            log.warning("%s +%dh (%s): %s – neuer Versuch", var, lead, 'Ensemble' if perturbed else 'Kontrolle', e)
            time.sleep(20 * (k + 1))


def werte(da, idx):
    """Werte einer Zelle für alle Mitglieder -> 1-D-Array (Mitglieder)."""
    sub = da.isel(cell=idx)
    for d in list(sub.dims):
        if d != 'eps':
            sub = sub.isel({d: 0})
    return np.atleast_1d(np.asarray(sub.values, dtype=float))


def foehn(u, v, schwelle, sektor=SEKTOR):
    if not (np.isfinite(u) and np.isfinite(v)):
        return None
    d = (math.degrees(math.atan2(-u, -v)) + 360) % 360
    return sektor[0] <= d <= sektor[1] and math.hypot(u, v) >= schwelle


def rel_feuchte(t_k, td_k):
    """Relative Feuchte % aus Temperatur und Taupunkt (K), Magnus über Wasser."""
    if not (np.isfinite(t_k) and np.isfinite(td_k)):
        return None
    es = lambda c: 6.112 * math.exp(17.62 * c / (243.12 + c))
    return max(0.0, min(100.0, 100 * es(td_k - 273.15) / es(t_k - 273.15)))


def theta(t_k, ps_pa):
    if not (np.isfinite(t_k) and np.isfinite(ps_pa)) or ps_pa <= 0:
        return None
    return t_k * (100000 / ps_pa) ** 0.286


def richtung(u, v):
    return (math.degrees(math.atan2(-u, -v)) + 360) % 360


def im_sektor(d, sek, wr=False):
    return (sek[0] < d <= sek[1]) if wr else (sek[0] <= d <= sek[1])


def foehnindex(reihe, g):
    """Föhnindex je Stunde (0/1/2, None = Werte fehlen) aus einer Reihe von Stundenwerten eines Mitglieds.
    reihe[k] = dict(dd, ff, fx, rh, dth, gdd) oder None. g = Grenzwerte der Station.
    Dürr (2008): Einsatz = Fortdauer-Kriterien UND (ff ODER fx); Fortdauer = Δθ, Feuchte, Sektor, Gütsch.
    Wetterring: zusätzlich Fortdauer, wenn vor 1 oder 2 Stunden Föhn war und die Fortdauer-Kriterien jetzt oder vor
    1 Stunde erfüllt sind. F = Δθ + ff − 3/80·|dd − Hauptrichtung|: F ≥ 2 -> 2 (Föhn), sonst 1 (Föhnmischluft)."""
    wr = g['regel'] == 'wr'
    cont, ein, F = [], [], []
    for r in reihe:
        if r is None or r.get('dth') is None or r.get('rh') is None or r.get('gdd') is None:
            cont.append(None); ein.append(None); F.append(None)
            continue
        gue = im_sektor(r['gdd'], GUE_SEKTOR, wr)
        c = gue and r['dth'] >= g['dth'] and r['rh'] <= g['uu'] and im_sektor(r['dd'], g['sec'], wr)
        w = r['ff'] >= g['ff'] or (r.get('fx') is not None and r['fx'] >= g['fx'])
        cont.append(c); ein.append(c and w)
        diff = abs(r['dd'] - g['ddm']) if wr else abs((r['dd'] - g['ddm'] + 540) % 360 - 180)
        F.append(r['dth'] + r['ff'] - 3 / 80 * diff)
    out, on = [], False
    for k in range(len(reihe)):
        if cont[k] is None:
            out.append(None); on = False
            continue
        if wr:
            a = out[k - 1] if k >= 1 else None
            b = out[k - 2] if k >= 2 else None
            on = ein[k] or (bool(a) or bool(b)) and (cont[k] or (k >= 1 and bool(cont[k - 1])))
        else:
            on = cont[k] if on else ein[k]
        out.append((2 if F[k] >= 2 else 1) if on else 0)
    return out


def abstimmen(ctrl_uv, ausblick):
    """Schwelle je Station: beste Übereinstimmung Kontrolllauf 10 m <-> Ausblick (Kategorie 2/3)."""
    paare = [(uv, a) for uv, a in zip(ctrl_uv, ausblick) if uv is not None and a is not None]
    if len(paare) < 6 or sum(1 for _, a in paare if a) < 2:
        return STANDARD, None
    best, best_s = None, STANDARD
    for s in SCHWELLEN:
        ok = sum(1 for (u, v), a in paare if foehn(u, v, s) == a) / len(paare)
        if best is None or ok > best + 1e-9:
            best, best_s = ok, s
    return best_s, round(best, 2)


_JOB = {}


def lade_stunde(lead):
    """Alle Felder einer Vorhersagestunde laden und an den Gitterzellen auswerten (läuft in einem eigenen Prozess).
    Rückgabe: (lead, {(gestört, Variable): {Ort: Werte je Mitglied}}, Fehlertext oder None)."""
    ref, idx, st, zus = _JOB['ref'], _JOB['idx'], _JOB['stationen'], _JOB['zusatz']
    felder = {}

    def hole(var, orte, tries=3, pflicht=False):
        try:
            for pert in (False, True):
                da = lade(var, ref, lead, pert, tries=tries)
                felder[(pert, var)] = {k: werte(da, idx[k]) for k in orte}
                del da
                gc.collect()
        except Exception as e:
            felder.pop((False, var), None)
            if pflicht:
                raise
            if tries > 1:
                log.warning('  +%02dh %s fehlt: %s', lead, var, e)
    try:
        for var in ('U_10M', 'V_10M'):
            hole(var, list(idx), pflicht=True)
    except Exception as e:
        return lead, None, str(e)
    hole('VMAX_10M', st, tries=1 if lead == 0 else 3)   # Böe der vergangenen Stunde; in Stunde 0 meist noch nicht da
    hole('PMSL', [k for k in zus if k.startswith('p_')])  # Antrieb je Mitglied (fehlt er, gilt der Kontrolllauf)
    for var in ('T_2M', 'TD_2M', 'PS'):                   # Föhnindex: Temperatur, Feuchte, θ
        hole(var, [*st, 'g_gue'])
    return lead, felder, None


def main():
    ap = argparse.ArgumentParser(description='Föhnwahrscheinlichkeit aus ICON-CH1-EPS bzw. ICON-CH2-EPS')
    ap.add_argument('--modell', default='ch1', choices=sorted(ip.MODELLE))
    ap.add_argument('--schnitt', default='model/foehn-section.json')
    ap.add_argument('--profil', default=None, help='Profil des Kontrolllaufs (Standard: foehn-profile.json neben --schnitt)')
    ap.add_argument('--out', default='model/foehn-ensemble.json')
    ap.add_argument('--archiv', default='faelle/prognosen', help='leer: nicht archivieren')
    ap.add_argument('--ohne-ens-archiv', action='store_true', help='nur Wind des Kontrolllaufs archivieren, nicht die Mitglieder (ICON-CH2)')
    ap.add_argument('--force', action='store_true')
    ap.add_argument('--nur-archiv', action='store_true', help='nur das vorhandene Ergebnis ins Prognose-Archiv schreiben')
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    ip.modell_setzen(a.modell)
    if a.nur_archiv:
        if not a.archiv:
            return 0
        res = json.load(open(a.out, encoding='utf-8'))
        archivieren(a.archiv, res['ref_time'], res['times'], None,
                    None if a.ohne_ens_archiv else {k: v['m'] for k, v in res['stationen'].items()},
                    {k: v['w'] for k, v in res['stationen'].items() if v.get('w')},
                    None if a.ohne_ens_archiv else ens_boeen(res['stationen'], res['stationen']))
        return 0

    sec = json.load(open(a.schnitt, encoding='utf-8'))
    ref_iso, times = sec['ref_time'], sec['times']
    if not a.force:
        try:
            alt = json.load(open(a.out, encoding='utf-8'))
            if alt.get('ref_time') == ref_iso and alt.get('complete'):
                log.info('Ensemble für Lauf %s ist schon gerechnet – nichts zu tun', ref_iso)
                return 0
        except (OSError, ValueError):
            pass
    ref = dt.datetime.strptime(ref_iso, '%Y-%m-%dT%H:%MZ').replace(tzinfo=dt.timezone.utc)
    t_ref = ref.timestamp()
    leads = [round((dt.datetime.strptime(t, '%Y-%m-%dT%H:%MZ').replace(tzinfo=dt.timezone.utc).timestamp() - t_ref) / 3600) for t in times]
    try:
        prof = json.load(open(a.profil or os.path.join(os.path.dirname(a.schnitt) or '.', 'foehn-profile.json'), encoding='utf-8'))
        prof = prof if prof.get('ref_time') == ref_iso else None
    except (OSError, ValueError):
        prof = None
    ausblick = pa.auswerten(sec, prof)                 # Kategorie je Station und Stunde, wie die Seite (mit Antrieb)
    antrieb = pa.antrieb(sec, prof)                    # Kontrolllauf: (Südüberdruck, Südwind Alpensüdseite) je Stunde
    zusatz = {**{'p_' + k: v for k, v in ip.PRESSURE_POINTS.items()}, **{'w_' + k: v for k, v in PAESSE.items()}}
    extra = {k: [] for k in zusatz}                    # je Stunde: (Kontrolle, Mitglieder-Array) oder None

    stationen = {**pa.STATIONEN, **ZUSATZ_STATIONEN}
    zusatz['g_gue'] = GUETSCH                         # Gütsch: Windrichtung (und unten θ) für den Föhnindex
    extra['g_gue'] = []
    ctrl = {sid: [] for sid in stationen}              # (u, v) des Kontrolllaufs je Stunde
    ens = {sid: [] for sid in stationen}               # [(u-Array, v-Array)] je Stunde
    boe = {sid: [] for sid in stationen}               # Böe VMAX_10M je Stunde: (Kontrolle, Mitglieder-Array) oder None
    luft = {sid: [] for sid in [*stationen, 'g_gue']}  # je Stunde {var: (Kontrolle, Mitglieder-Array)} für T_2M, TD_2M, PS oder None
    n_ok = 0
    log.info('Ensemble für Lauf %s, %d Stunden, %d Stationen', ref_iso, len(leads), len(stationen))
    # Gitterzellen aus dem ersten Feld bestimmen, dann die Stunden parallel laden (je Stunde ein eigener Prozess)
    da = lade('U_10M', ref, leads[0], False)
    lat, lon = np.asarray(da['lat'].values), np.asarray(da['lon'].values)
    idx = {sid: ip.nearest_cell(lat, lon, la, lo)[0] for sid, (_, la, lo, _) in stationen.items()}
    idx.update({k: ip.nearest_cell(lat, lon, la, lo)[0] for k, (la, lo) in zusatz.items()})
    del da, lat, lon
    gc.collect()
    global _JOB
    _JOB = dict(ref=ref, idx=idx, stationen=list(stationen), zusatz=list(zusatz))
    import concurrent.futures as cf
    import multiprocessing as mp
    with cf.ProcessPoolExecutor(max_workers=WORKER, mp_context=mp.get_context('fork')) as pool:
        for lead, felder, fehler in pool.map(lade_stunde, leads):
            if fehler:
                log.error('  +%02dh übersprungen: %s', lead, fehler)
                for sid in stationen:
                    ctrl[sid].append(None); ens[sid].append(None); boe[sid].append(None)
                for k in luft:
                    luft[k].append(None)
                for k in zusatz:
                    extra[k].append(None)
                continue
            for sid in stationen:
                ctrl[sid].append((felder[(False, 'U_10M')][sid][0], felder[(False, 'V_10M')][sid][0]))
                ens[sid].append((felder[(True, 'U_10M')][sid], felder[(True, 'V_10M')][sid]))
                ok = lead and (False, 'VMAX_10M') in felder and (True, 'VMAX_10M') in felder
                boe[sid].append((felder[(False, 'VMAX_10M')][sid][0], felder[(True, 'VMAX_10M')][sid]) if ok else None)
            for k in luft:
                ok = all((p_, v) in felder for p_ in (False, True) for v in ('T_2M', 'TD_2M', 'PS'))
                luft[k].append({v: (felder[(False, v)][k][0], felder[(True, v)][k]) for v in ('T_2M', 'TD_2M', 'PS')} if ok else None)
            for k in zusatz:
                var = ('PMSL',) if k.startswith('p_') else ('U_10M', 'V_10M')
                if all((False, v) in felder and (True, v) in felder for v in var):
                    extra[k].append(tuple((felder[(False, v)][k][0], felder[(True, v)][k]) for v in var))
                else:
                    extra[k].append(None)
            n_ok += 1
            log.info('  +%02dh fertig (%d Mitglieder%s)', lead, 1 + len(felder[(True, 'U_10M')][next(iter(stationen))]),
                     '' if luft['g_gue'][-1] else ', ohne Temperatur/Feuchte')
    if n_ok == 0:
        log.error('Keine Stunde verarbeitet')
        return 1

    # Südwind auf den Pässen: Schwelle am Kontrolllauf auf den Südwind im Querschnitt abgestimmt
    def pass_uv(k, m):
        a, b = extra['w_sanbernardino'][k], extra['w_spluegen'][k]
        if a is None or b is None:
            return None
        pick = (lambda x: x[0]) if m == 0 else (lambda x: x[1][m - 1] if len(x[1]) >= m else np.nan)
        u = (pick(a[0]) + pick(b[0])) / 2; v = (pick(a[1]) + pick(b[1])) / 2
        return (u, v) if np.isfinite(u) and np.isfinite(v) else None
    pass_schwelle, pass_passung = abstimmen([pass_uv(k, 0) for k in range(len(leads))],
                                            [x[1] if k < len(antrieb) else None for k, x in enumerate(antrieb)])
    log.info('Südantrieb Pässe: Schwelle %.1f m/s (Passung %s)', pass_schwelle, pass_passung)

    def mit_antrieb(k, m):
        a = antrieb[k] if k < len(antrieb) else (None, None)
        dp_ok, sued = a
        pl, pz = extra['p_lugano'][k], extra['p_zuerich'][k]
        if pl is not None and pz is not None:
            x = pl[0][0] if m == 0 else (pl[0][1][m - 1] if len(pl[0][1]) >= m else np.nan)
            y = pz[0][0] if m == 0 else (pz[0][1][m - 1] if len(pz[0][1]) >= m else np.nan)
            if np.isfinite(x) and np.isfinite(y):
                d = x - y
                dp_ok = (d / 100 if abs(d) > 200 else d) > pa.DP_MIN      # Pa oder hPa
        uv = pass_uv(k, m)
        if uv is not None:
            sued = foehn(uv[0], uv[1], pass_schwelle)
        return dp_ok is not False and sued is not False

    def wert(k, m, ort, var):
        lw = luft[ort][k]
        if not lw:
            return np.nan
        c, e = lw[var]
        return c if m == 0 else (e[m - 1] if len(e) >= m else np.nan)

    def stundenwerte(k, m, uv, sid, g):
        """Stundenwerte eines Mitglieds an der Station für den Föhnindex (None, wenn etwas fehlt)."""
        gu = extra['g_gue'][k]
        if gu is None or not luft[sid][k]:
            return None
        gx = (lambda x: x[0]) if m == 0 else (lambda x: x[1][m - 1] if len(x[1]) >= m else np.nan)
        gu_u, gu_v = gx(gu[0]), gx(gu[1])
        th_s = theta(wert(k, m, sid, 'T_2M'), wert(k, m, sid, 'PS'))
        th_g = theta(wert(k, m, 'g_gue', 'T_2M'), wert(k, m, 'g_gue', 'PS'))
        rh = rel_feuchte(wert(k, m, sid, 'T_2M'), wert(k, m, sid, 'TD_2M'))
        if th_s is None or th_g is None or rh is None or not (np.isfinite(gu_u) and np.isfinite(gu_v)):
            return None
        korr = (460 - g['h']) / 1000 * 2 if g['regel'] == 'wr' else 0.0   # Höhenkorrektur der Wetterring-Methode
        b = boe[sid][k]
        fx = None if b is None else (b[0] if m == 0 else (b[1][m - 1] if len(b[1]) >= m else None))
        return {'dd': richtung(*uv), 'ff': float(math.hypot(*uv)), 'fx': None if fx is None or not np.isfinite(fx) else float(fx),
                'rh': rh, 'dth': th_s + korr - th_g, 'gdd': richtung(gu_u, gu_v)}

    def alt_wind(sid, n_m, schwelle, mit_antrieb):
        """Zum Vergleich im Protokoll: Föhnstunden nur nach Wind und Richtung (bisheriges Verfahren)."""
        for m in range(n_m):
            for k in range(len(leads)):
                if m == 0:
                    uv = ctrl[sid][k]
                else:
                    e = ens[sid][k]
                    uv = (e[0][m - 1], e[1][m - 1]) if e is not None and len(e[0]) >= m else None
                f = foehn(*uv, schwelle, SEKTOR_STATION.get(sid, SEKTOR)) if uv is not None else None
                yield '1' if f and mit_antrieb(k, m) else '0'

    out_st, arch_st = {}, {}
    for sid in stationen:
        kat = ausblick.get(sid)
        # Abstimmung nur auf den Südwind im Tal: Stunden ohne Antrieb (Bergwind, Kategorie 4) zählen als Südwind
        aus = [None if (kat is None or c == '-') else c in '234' for c in (kat or '-' * len(leads))]
        schwelle, passung = abstimmen(ctrl[sid], aus)
        n_m = 1 + max((len(x[0]) for x in ens[sid] if x is not None), default=0)
        g = GRENZWERTE.get(sid)
        mitglieder, nur_wind, luft_c = [], 0, {'t': [], 'rh': [], 'dth': []}
        for m in range(n_m):
            uvs, reihe = [], []
            for k in range(len(leads)):
                if m == 0:
                    uv = ctrl[sid][k]
                else:
                    e = ens[sid][k]
                    uv = (e[0][m - 1], e[1][m - 1]) if e is not None and len(e[0]) >= m else None
                uvs.append(uv)
                reihe.append(stundenwerte(k, m, uv, sid, g) if g and uv is not None else None)
            idx_f = foehnindex(reihe, g) if g else [None] * len(leads)
            s = ''
            for k, uv in enumerate(uvs):
                if uv is None:
                    s += '-'
                    continue
                if idx_f[k] is not None:                       # Föhnindex (Föhn oder Föhnmischluft)
                    f = idx_f[k] >= 1
                else:                                          # ohne Grenzwerte bzw. ohne Temperatur/Feuchte: Wind
                    f = foehn(*uv, schwelle, SEKTOR_STATION.get(sid, SEKTOR))
                    nur_wind += 1 if g else 0
                if f:
                    f = mit_antrieb(k, m)
                s += '1' if f else '0'
            mitglieder.append(s)
            if m == 0:                                         # Kontrolllauf: Temperatur, Feuchte, Δθ zur Anzeige
                for r, k in zip(reihe if g else [None] * len(leads), range(len(leads))):
                    lw = luft[sid][k]
                    tc = float(lw['T_2M'][0]) - 273.15 if lw and np.isfinite(lw['T_2M'][0]) else None
                    rh = rel_feuchte(lw['T_2M'][0], lw['TD_2M'][0]) if lw else None
                    luft_c['t'].append(None if tc is None else round(tc, 1))
                    luft_c['rh'].append(None if rh is None else int(round(rh)))
                    luft_c['dth'].append(None if not r or r.get('dth') is None else round(r['dth'], 1))
        if g:
            alt_n = sum(c == '1' for c in alt_wind(sid, n_m, schwelle, mit_antrieb))
            neu_n = sum(c == '1' for mm in mitglieder for c in mm)
            log.info('  %-18s Föhnindex: %4d Föhnstunden (nur Wind und Richtung wären es %4d)%s', sid, neu_n, alt_n,
                     f', {nur_wind} Stunden ohne Temperatur/Feuchte' if nur_wind else '')
        # Stärke in km/h (gerundet): Kontrolllauf Mittelwind und Böe je Stunde, Mitglieder Böe je Stunde
        kmh = lambda x: None if x is None or not np.isfinite(x) else int(round(float(x) * 3.6))
        w = {'ff': [kmh(np.hypot(*uv)) if uv is not None else None for uv in ctrl[sid]],
             'fx': [kmh(b[0]) if b is not None else None for b in boe[sid]]}
        if any(x is not None for x in luft_c['t']):
            w.update(luft_c)                                   # Temperatur °C, Feuchte %, Δθ zum Gütsch K (Kontrolllauf)
        mfx = []
        for m in range(n_m):
            if m == 0:
                mfx.append(w['fx'])
            else:
                mfx.append([kmh(b[1][m - 1]) if b is not None and len(b[1]) >= m else None for b in boe[sid]])
        out_st[sid] = {'m': mitglieder, 'schwelle': schwelle, 'passung': passung,
                       'kriterien': 'foehnindex-' + g['regel'] if g else 'wind',
                       'w': w if any(x is not None for x in w['fx']) or any(x is not None for x in w['ff']) else None,
                       'mfx': mfx if any(x is not None for r in mfx for x in r) else None}
        if sid not in ZUSATZ_STATIONEN:
            arch_st[sid] = mitglieder
    # Streuung der Druckdifferenz Lugano – Zürich (PMSL) über alle Mitglieder als Annäherung: 10. bis 90. Perzentil
    # je Stunde (hPa), damit einzelne Ausreisser-Läufe die Bandbreite nicht aufblähen
    def dp_band(k):
        pl, pz = extra['p_lugano'][k], extra['p_zuerich'][k]
        if pl is None or pz is None:
            return None, None
        xs = [pl[0][0], *pl[0][1]]; ys = [pz[0][0], *pz[0][1]]
        d = [(x - y) / 100 if abs(x) > 2000 else x - y for x, y in zip(xs, ys) if np.isfinite(x) and np.isfinite(y)]
        return (round(float(np.percentile(d, 10)), 1), round(float(np.percentile(d, 90)), 1)) if len(d) >= 5 else (None, None)
    dp_rng = [dp_band(k) for k in range(len(leads))]
    res = {'source': f'MeteoSchweiz {ip.MODELL}-EPS, Kontrolllauf und gestörte Läufe, Wind 10 m, Temperatur, Taupunkt und Bodendruck (Open Government Data)',
           'model': ip.MODELL,
           'ref_time': ref_iso, 'times': times, 'complete': n_ok == len(leads),
           'mitglieder': max(len(v['m']) for v in out_st.values()), 'sektor': SEKTOR, 'stationen': out_st,
           'antrieb': {'dp_min_hpa': pa.DP_MIN, 'paesse': list(PAESSE), 'pass_schwelle': pass_schwelle, 'pass_passung': pass_passung},
           'dp_streuung': {'p10': [x[0] for x in dp_rng], 'p90': [x[1] for x in dp_rng]} if any(x[0] is not None for x in dp_rng) else None}
    ip.write_json(__import__('pathlib').Path(a.out), res)
    log.info('Ensemble gespeichert: %s (%d von %d Stunden)', a.out, n_ok, len(leads))

    if a.archiv:
        # Böe je Lauf und Stunde, nur in Stunden mit Föhn in diesem Lauf (sonst 0), für die Prüfung der Böen-Spanne
        # (verifikation.py); Stationen ohne Föhn in allen Läufen entfallen
        ensfx = None if a.ohne_ens_archiv else ens_boeen(out_st, arch_st)
        archivieren(a.archiv, ref_iso, times, ausblick, None if a.ohne_ens_archiv else arch_st,
                    {sid: v['w'] for sid, v in out_st.items() if v.get('w')}, ensfx)
    return 0


def ens_boeen(stationen, ids):
    """Böe je Lauf und Stunde (km/h), nur in Stunden mit Föhn in diesem Lauf, sonst 0; Stationen ohne Föhn entfallen"""
    out = {}
    for sid in ids:
        v = stationen.get(sid) or {}
        mm, mfx = v.get('m') or [], v.get('mfx') or []
        rows = [[(mfx[j][k] or 0) if j < len(mfx) and k < len(mfx[j]) and mm[j][k] == '1' else 0
                 for k in range(len(mm[j]))] for j in range(len(mm))]
        if any(x for r in rows for x in r):
            out[sid] = rows
    return out


def archivieren(archiv, ref_iso, times, ausblick, arch_st, wind=None, ensfx=None):
    """Ensemble (Mitglieder), Wind des Kontrolllaufs (Mittelwind, Böe in km/h) und Böen der Läufe in ihren Föhnstunden
    (ensfx, km/h, 0 = kein Föhn) im Prognose-Archiv beim Lauf ergänzen."""
    try:
        path = os.path.join(archiv, ref_iso[:7] + '.json')
        arch = json.load(open(path, encoding='utf-8')) if os.path.exists(path) else {}
        e = arch.setdefault(ref_iso, {'t0': times[0], 'n': len(times), 'st': ausblick or {}})
        if arch_st is not None:
            e['ens'] = arch_st
        if wind:
            e['wind'] = wind
        if ensfx:
            e['ensfx'] = ensfx
        os.makedirs(archiv, exist_ok=True)
        with open(path + '.tmp', 'w', encoding='utf-8') as f:
            json.dump(dict(sorted(arch.items())), f, ensure_ascii=False, separators=(',', ':'))
            f.write('\n')
        os.replace(path + '.tmp', path)
    except Exception as e:
        log.warning('Prognose-Archiv nicht ergänzt: %s', e)


if __name__ == '__main__':
    sys.exit(main())
