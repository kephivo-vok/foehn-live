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
SEKTOR_STATION = {'GUT': (90, 190), 'STG': (90, 200)}
SCHWELLEN = [1.5, 2.0, 2.5, 3.0, 3.5, 4.0, 5.0, 6.0]   # m/s, Kandidaten für die Abstimmung
STANDARD = 3.0
PAESSE = {'sanbernardino': (46.4966, 9.1716), 'spluegen': (46.5058, 9.3300)}   # Kammhöhe, für den Südantrieb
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
                    {k: v['w'] for k, v in res['stationen'].items() if v.get('w')})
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

    idx = None
    stationen = {sid: v for sid, v in pa.STATIONEN.items()}
    ctrl = {sid: [] for sid in stationen}              # (u, v) des Kontrolllaufs je Stunde
    ens = {sid: [] for sid in stationen}               # [(u-Array, v-Array)] je Stunde
    boe = {sid: [] for sid in stationen}               # Böe VMAX_10M je Stunde: (Kontrolle, Mitglieder-Array) oder None
    n_ok = 0
    log.info('Ensemble für Lauf %s, %d Stunden, %d Stationen', ref_iso, len(leads), len(stationen))
    for lead in leads:
        try:
            felder = {}
            for pert in (False, True):
                for var in ('U_10M', 'V_10M'):
                    da = lade(var, ref, lead, pert)
                    if idx is None:
                        lat, lon = np.asarray(da['lat'].values), np.asarray(da['lon'].values)
                        idx = {sid: ip.nearest_cell(lat, lon, la, lo)[0] for sid, (_, la, lo, _) in stationen.items()}
                        idx.update({k: ip.nearest_cell(lat, lon, la, lo)[0] for k, (la, lo) in zusatz.items()})
                    felder[(pert, var)] = {sid: werte(da, i) for sid, i in idx.items()}
                    del da
                    gc.collect()
            for sid in stationen:
                cu, cv = felder[(False, 'U_10M')][sid][0], felder[(False, 'V_10M')][sid][0]
                ctrl[sid].append((cu, cv))
                ens[sid].append((felder[(True, 'U_10M')][sid], felder[(True, 'V_10M')][sid]))
            # Böen (höchste Böe der Stunde auf 10 m); in Stunde 0 gibt es sie meist noch nicht
            try:
                for pert in (False, True):
                    da = lade('VMAX_10M', ref, lead, pert, tries=1 if lead == 0 else 3)
                    felder[(pert, 'VMAX_10M')] = {sid: werte(da, idx[sid]) for sid in stationen}
                    del da
                for sid in stationen:                 # Stunde 0: Böe der vergangenen Stunde gibt es noch nicht (0)
                    boe[sid].append(None if lead == 0 else (felder[(False, 'VMAX_10M')][sid][0], felder[(True, 'VMAX_10M')][sid]))
            except Exception as e:
                if lead:
                    log.warning('  +%02dh Böen fehlen: %s', lead, e)
                for sid in stationen:
                    boe[sid].append(None)
            # Antrieb je Mitglied: Luftdruck Lugano/Zürich und Wind auf den Pässen (fehlt er, gilt der Kontrolllauf)
            try:
                for pert in (False, True):
                    da = lade('PMSL', ref, lead, pert)
                    felder[(pert, 'PMSL')] = {k: werte(da, idx[k]) for k in zusatz if k.startswith('p_')}
                    del da
            except Exception as e:
                log.warning('  +%02dh Luftdruck der Mitglieder fehlt: %s', lead, e)
            for k in zusatz:
                var = ('PMSL',) if k.startswith('p_') else ('U_10M', 'V_10M')
                if all((False, v) in felder and (True, v) in felder for v in var):
                    extra[k].append(tuple((felder[(False, v)][k][0], felder[(True, v)][k]) for v in var))
                else:
                    extra[k].append(None)
            n_ok += 1
            log.info('  +%02dh fertig (%d Mitglieder)', lead, 1 + len(felder[(True, 'U_10M')][next(iter(stationen))]))
        except Exception as e:
            log.error('  +%02dh übersprungen: %s', lead, e)
            for sid in stationen:
                ctrl[sid].append(None)
                ens[sid].append(None)
                boe[sid].append(None)
            for k in zusatz:
                extra[k].append(None)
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

    out_st, arch_st = {}, {}
    for sid in stationen:
        kat = ausblick.get(sid)
        # Abstimmung nur auf den Südwind im Tal: Stunden ohne Antrieb (Bergwind, Kategorie 4) zählen als Südwind
        aus = [None if (kat is None or c == '-') else c in '234' for c in (kat or '-' * len(leads))]
        schwelle, passung = abstimmen(ctrl[sid], aus)
        n_m = 1 + max((len(x[0]) for x in ens[sid] if x is not None), default=0)
        mitglieder = []
        for m in range(n_m):
            s = ''
            for k in range(len(leads)):
                if m == 0:
                    uv = ctrl[sid][k]
                else:
                    e = ens[sid][k]
                    uv = (e[0][m - 1], e[1][m - 1]) if e is not None and len(e[0]) >= m else None
                f = foehn(*uv, schwelle, SEKTOR_STATION.get(sid, SEKTOR)) if uv is not None else None
                if f:
                    f = mit_antrieb(k, m)
                s += '-' if f is None else ('1' if f else '0')
            mitglieder.append(s)
        # Stärke in km/h (gerundet): Kontrolllauf Mittelwind und Böe je Stunde, Mitglieder Böe je Stunde
        kmh = lambda x: None if x is None or not np.isfinite(x) else int(round(float(x) * 3.6))
        w = {'ff': [kmh(np.hypot(*uv)) if uv is not None else None for uv in ctrl[sid]],
             'fx': [kmh(b[0]) if b is not None else None for b in boe[sid]]}
        mfx = []
        for m in range(n_m):
            if m == 0:
                mfx.append(w['fx'])
            else:
                mfx.append([kmh(b[1][m - 1]) if b is not None and len(b[1]) >= m else None for b in boe[sid]])
        out_st[sid] = {'m': mitglieder, 'schwelle': schwelle, 'passung': passung,
                       'w': w if any(x is not None for x in w['fx']) or any(x is not None for x in w['ff']) else None,
                       'mfx': mfx if any(x is not None for r in mfx for x in r) else None}
        arch_st[sid] = mitglieder
    res = {'source': f'MeteoSchweiz {ip.MODELL}-EPS, Kontrolllauf und gestörte Läufe, Wind 10 m (Open Government Data)',
           'model': ip.MODELL,
           'ref_time': ref_iso, 'times': times, 'complete': n_ok == len(leads),
           'mitglieder': max(len(v['m']) for v in out_st.values()), 'sektor': SEKTOR, 'stationen': out_st,
           'antrieb': {'dp_min_hpa': pa.DP_MIN, 'paesse': list(PAESSE), 'pass_schwelle': pass_schwelle, 'pass_passung': pass_passung}}
    ip.write_json(__import__('pathlib').Path(a.out), res)
    log.info('Ensemble gespeichert: %s (%d von %d Stunden)', a.out, n_ok, len(leads))

    if a.archiv:
        archivieren(a.archiv, ref_iso, times, ausblick, None if a.ohne_ens_archiv else arch_st,
                    {sid: v['w'] for sid, v in out_st.items() if v.get('w')})
    return 0


def archivieren(archiv, ref_iso, times, ausblick, arch_st, wind=None):
    """Ensemble (Mitglieder) und Wind des Kontrolllaufs (Mittelwind, Böe in km/h) im Prognose-Archiv beim Lauf ergänzen."""
    try:
        path = os.path.join(archiv, ref_iso[:7] + '.json')
        arch = json.load(open(path, encoding='utf-8')) if os.path.exists(path) else {}
        e = arch.setdefault(ref_iso, {'t0': times[0], 'n': len(times), 'st': ausblick or {}})
        if arch_st is not None:
            e['ens'] = arch_st
        if wind:
            e['wind'] = wind
        os.makedirs(archiv, exist_ok=True)
        with open(path + '.tmp', 'w', encoding='utf-8') as f:
            json.dump(dict(sorted(arch.items())), f, ensure_ascii=False, separators=(',', ':'))
            f.write('\n')
        os.replace(path + '.tmp', path)
    except Exception as e:
        log.warning('Prognose-Archiv nicht ergänzt: %s', e)


if __name__ == '__main__':
    sys.exit(main())
