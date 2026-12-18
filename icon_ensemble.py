#!/usr/bin/env python3
"""Föhnwahrscheinlichkeit aus dem Ensemble ICON-CH1-EPS (Kontrolllauf + 10 gestörte Läufe).

Die Höhenwinde aller Ensemble-Mitglieder wären zu gross (rund 180 MB je Mitglied, Variable und Stunde).
Deshalb wird je Mitglied der Wind auf 10 m über Boden (U_10M, V_10M) an der Gitterzelle jeder Station ausgewertet:
Föhn = Wind aus dem Südsektor (120–250°) mit mindestens S m/s.
Die Schwelle S wird je Station am Kontrolllauf abgestimmt: gewählt wird der Wert, bei dem der 10-m-Wind des
Kontrolllaufs am besten mit der Föhneinstufung des Ausblicks übereinstimmt (Wind in der untersten Schicht des
Querschnitts, foehn-section.json). So meint die Wahrscheinlichkeit dasselbe wie der Ausblick auf der Seite.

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
SCHWELLEN = [1.5, 2.0, 2.5, 3.0, 3.5, 4.0, 5.0, 6.0]   # m/s, Kandidaten für die Abstimmung
STANDARD = 3.0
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


def foehn(u, v, schwelle):
    if not (np.isfinite(u) and np.isfinite(v)):
        return None
    d = (math.degrees(math.atan2(-u, -v)) + 360) % 360
    return SEKTOR[0] <= d <= SEKTOR[1] and math.hypot(u, v) >= schwelle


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
    ap = argparse.ArgumentParser(description='Föhnwahrscheinlichkeit aus ICON-CH1-EPS')
    ap.add_argument('--schnitt', default='model/foehn-section.json')
    ap.add_argument('--out', default='model/foehn-ensemble.json')
    ap.add_argument('--archiv', default='faelle/prognosen')
    ap.add_argument('--force', action='store_true')
    ap.add_argument('--nur-archiv', action='store_true', help='nur das vorhandene Ergebnis ins Prognose-Archiv schreiben')
    a = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    if a.nur_archiv:
        res = json.load(open(a.out, encoding='utf-8'))
        archivieren(a.archiv, res['ref_time'], res['times'], None, {k: v['m'] for k, v in res['stationen'].items()})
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
    ausblick = pa.auswerten(sec)                       # Kategorie je Station und Stunde, wie die Seite

    idx = None
    stationen = {sid: v for sid, v in pa.STATIONEN.items()}
    ctrl = {sid: [] for sid in stationen}              # (u, v) des Kontrolllaufs je Stunde
    ens = {sid: [] for sid in stationen}               # [(u-Array, v-Array)] je Stunde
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
                    felder[(pert, var)] = {sid: werte(da, i) for sid, i in idx.items()}
                    del da
                    gc.collect()
            for sid in stationen:
                cu, cv = felder[(False, 'U_10M')][sid][0], felder[(False, 'V_10M')][sid][0]
                ctrl[sid].append((cu, cv))
                ens[sid].append((felder[(True, 'U_10M')][sid], felder[(True, 'V_10M')][sid]))
            n_ok += 1
            log.info('  +%02dh fertig (%d Mitglieder)', lead, 1 + len(felder[(True, 'U_10M')][next(iter(stationen))]))
        except Exception as e:
            log.error('  +%02dh übersprungen: %s', lead, e)
            for sid in stationen:
                ctrl[sid].append(None)
                ens[sid].append(None)
    if n_ok == 0:
        log.error('Keine Stunde verarbeitet')
        return 1

    out_st, arch_st = {}, {}
    for sid in stationen:
        kat = ausblick.get(sid)
        aus = [None if (kat is None or c == '-') else c in '23' for c in (kat or '-' * len(leads))]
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
                f = foehn(*uv, schwelle) if uv is not None else None
                s += '-' if f is None else ('1' if f else '0')
            mitglieder.append(s)
        out_st[sid] = {'m': mitglieder, 'schwelle': schwelle, 'passung': passung}
        arch_st[sid] = mitglieder
    res = {'source': 'MeteoSchweiz ICON-CH1-EPS, Kontrolllauf und gestörte Läufe, Wind 10 m (Open Government Data)',
           'ref_time': ref_iso, 'times': times, 'complete': n_ok == len(leads),
           'mitglieder': max(len(v['m']) for v in out_st.values()), 'sektor': SEKTOR, 'stationen': out_st}
    ip.write_json(__import__('pathlib').Path(a.out), res)
    log.info('Ensemble gespeichert: %s (%d von %d Stunden)', a.out, n_ok, len(leads))

    archivieren(a.archiv, ref_iso, times, ausblick, arch_st)
    return 0


def archivieren(archiv, ref_iso, times, ausblick, arch_st):
    """Ensemble im Prognose-Archiv beim Lauf ergänzen."""
    try:
        path = os.path.join(archiv, ref_iso[:7] + '.json')
        arch = json.load(open(path, encoding='utf-8')) if os.path.exists(path) else {}
        arch.setdefault(ref_iso, {'t0': times[0], 'n': len(times), 'st': ausblick or {}})['ens'] = arch_st
        os.makedirs(archiv, exist_ok=True)
        with open(path + '.tmp', 'w', encoding='utf-8') as f:
            json.dump(dict(sorted(arch.items())), f, ensure_ascii=False, separators=(',', ':'))
            f.write('\n')
        os.replace(path + '.tmp', path)
    except Exception as e:
        log.warning('Prognose-Archiv nicht ergänzt: %s', e)


if __name__ == '__main__':
    sys.exit(main())
