"""windbird_pruefung.py – Föhn an Windbird-Stationen nur mit Bestätigung durch eine Station mit Föhnindex.

Windbirds (OpenWindMap) messen nur Wind. Ihre Föhnschätzung (Wind aus dem Föhnsektor und Mittelwind ab 12 km/h
oder Böen ab 30 km/h) gilt an den folgenden Stationen nur, wenn an der zugehörigen Referenzstation mit
Föhnindex spätestens 2 Stunden nach Beginn der vermuteten Föhnphase Föhn oder Föhnmischluft gemessen wird
(oder dort schon weht):

    St. Katrinabrunna, Churerstrasse  ->  Balzers Oksaboda oder Balzers Mäls (Wetterring)
    Wangs Landeplatz                  ->  Bad Ragaz (MeteoSchweiz)
    Chur 80m AGL                      ->  Chur (MeteoSchweiz)

Status je vermuteter Föhnphase (zusammenhängende 10-Minuten-Werte mit Föhnschätzung, Lücken bis 30 min überbrückt):
    bestaetigt  Referenz mit Föhn/Föhnmischluft vom Intervall vor Phasenbeginn bis 2 h danach
    offen       die 2 Stunden sind noch nicht vorbei (oder die Referenzwerte dafür fehlen noch)
    abgelehnt   keine Bestätigung -> keine Föhnmarkierung an der Windbird-Station
    verdacht    keine Bestätigung binnen 2 h, aber die Referenz misst später, noch während der Phase, Föhn
                -> Verdachtsfall, wird in faelle/wb-verdacht.json gesammelt und im Tagesbericht zur Prüfung gemeldet

Eingaben: 10-Minuten-Verlauf (verlauf.py: Arbeitsordner und Ablage). Ausgaben:
    <seite>/windbird-pruefung.json   Phasen der letzten 48 Stunden je Station (für die Seite)
    faelle/wb-verdacht.json          alle Verdachtsfälle mit Feld "geprueft" (false, bis der Nutzer sie geprüft hat)

Nur Python-Standardbibliothek.
"""
import argparse
import glob
import json
import os
import time

TEN = 600
H = 3600
FRIST = 2 * H                  # Bestätigung spätestens 2 Stunden nach Phasenbeginn
LUECKE = 3                     # bis 30 Minuten ohne Föhnschätzung gehören noch zur selben Phase
FENSTER = 48 * H               # Phasen der letzten 48 Stunden an die Seite geben

# Windbird-Kennung -> Name, Föhnsektor (Grad), Referenzstationen (Kennungen im Verlauf) und deren Namen
REGELN = {
    'w1398': {'name': 'St. Katrinabrunna', 'sektor': (135, 270), 'ref': ['balzers-oksaboda', 'balzers-maels'],
              'ref_name': 'Balzers Oksaboda oder Balzers Mäls'},
    'w1732': {'name': 'Churerstrasse', 'sektor': (135, 270), 'ref': ['balzers-oksaboda', 'balzers-maels'],
              'ref_name': 'Balzers Oksaboda oder Balzers Mäls'},
    'w1533': {'name': 'Wangs Landeplatz', 'sektor': (90, 180), 'ref': ['RAG'], 'ref_name': 'Bad Ragaz'},
    'w1500': {'name': 'Chur 80m AGL', 'sektor': (135, 235), 'ref': ['CHU'], 'ref_name': 'Chur'},
    # Walenstadt (1.1.2027): Föhn kommt dort von Sargans her aus Osten, darum eigener Sektor und Bad Ragaz als Referenz
    'w2027': {'name': 'LP Walenstadt', 'sektor': (45, 135), 'ref': ['RAG'], 'ref_name': 'Bad Ragaz'},
}


def lade(p, leer):
    try:
        with open(p, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return leer


def iso(t):
    return time.strftime('%Y-%m-%dT%H:%MZ', time.gmtime(t))


def reihen(ordner_liste, ab):
    """-> {station: {intervallende_unix: Eintrag}} aus den Tagesdateien (neuere Ordner überschreiben ältere)"""
    out = {}
    for ordner in ordner_liste:
        for p in sorted(glob.glob(os.path.join(ordner, '????-??-??.json'))):
            d = lade(p, {})
            t0 = d.get('t0')
            if not t0 or t0 + 145 * TEN < ab:
                continue
            for sid, a in (d.get('s') or {}).items():
                m = out.setdefault(sid, {})
                for k, e in enumerate(a):
                    if e:
                        m[t0 + k * TEN] = e
    return out


def schaetzung(e, sektor):
    """Föhnschätzung eines 10-Minuten-Werts [dd, ff, fx, ...] (km/h): True/False, None ohne Wert"""
    if not e or e[1] is None:
        return None
    dd, ff, fx = e[0], e[1], e[2] or 0
    if dd is None or not (sektor[0] <= dd <= sektor[1]):
        return False
    return ff >= 12 or fx >= 30


def phasen(serie, sektor):
    """vermutete Föhnphasen [(beginn, ende)] als Intervallenden (Unix) der ersten und letzten 10 Minuten"""
    ts = sorted(t for t, e in serie.items() if schaetzung(e, sektor))
    out = []
    for t in ts:
        if out and t - out[-1][1] <= (LUECKE + 1) * TEN:
            out[-1][1] = t
        else:
            out.append([t, t])
    return [tuple(p) for p in out]


def ref_index(R, refs, t):
    """höchster Föhnindex der Referenzstationen im Intervall, das um t endet; None ohne Einstufung"""
    v = None
    for r in refs:
        e = R.get(r, {}).get(t)
        if e and len(e) > 3 and e[3] is not None and e[3] >= 0:
            v = max(v if v is not None else -1, e[3])
    return v


def bewerten(b, e, R, refs, jetzt):
    """Status einer Phase (beginn b, ende e, Intervallenden) und ggf. Beginn des Föhns an der Referenz"""
    frist = b + FRIST
    letzt = None                                   # letzter Termin mit Referenzwert
    # schon laufender Föhn an der Referenz zählt (bis 1 Stunde vor Phasenbeginn; MeteoSchweiz-Föhnindex kommt verzögert)
    for t in range(b - 6 * TEN, frist + 1, TEN):
        v = ref_index(R, refs, t)
        if v is not None:
            letzt = t
            if v >= 1:
                return 'bestaetigt', t
    if jetzt < frist or letzt is None or letzt < frist - TEN:
        # Frist läuft noch oder die Referenzwerte bis zur Frist fehlen (MeteoSchweiz kommt verzögert)
        if jetzt < frist + 2 * H:
            return 'offen', None
    for t in range(frist + TEN, e + 1, TEN):
        v = ref_index(R, refs, t)
        if v is not None and v >= 1:
            return 'verdacht', t
    return 'abgelehnt', None


def auswerten(R, jetzt):
    res = {}
    for wid, rg in REGELN.items():
        ph = []
        for b, e in phasen(R.get(wid, {}), rg['sektor']):
            if e < jetzt - FENSTER - 6 * H:
                continue
            st, tr = bewerten(b, e, R, rg['ref'], jetzt)
            ph.append({'b': iso(b - TEN), 'e': iso(e), 'status': st, 'ref_ab': iso(tr - TEN) if tr else None})
        res[wid] = {'name': rg['name'], 'ref': rg['ref'], 'ref_name': rg['ref_name'], 'sektor': list(rg['sektor']),
                    'phasen': [p for p in ph if p['e'] >= iso(jetzt - FENSTER)]}
    return res


def verdacht_sammeln(res, pfad, jetzt):
    """Verdachtsfälle in faelle/wb-verdacht.json ergänzen oder verlängern (geprüfte bleiben unverändert)"""
    alt = lade(pfad, {'faelle': []})
    faelle = alt.get('faelle', [])
    idx = {(f['station'], f['beginn']): f for f in faelle}
    neu = 0
    for wid, s in res.items():
        for p in s['phasen']:
            if p['status'] != 'verdacht':
                continue
            f = idx.get((wid, p['b']))
            if f is None:
                f = {'station': wid, 'name': s['name'], 'beginn': p['b'], 'ende': p['e'], 'ref_name': s['ref_name'],
                     'ref_ab': p['ref_ab'], 'erkannt': iso(jetzt), 'geprueft': False}
                faelle.append(f)
                idx[(wid, p['b'])] = f
                neu += 1
            elif not f.get('geprueft'):
                f['ende'] = p['e']
    faelle.sort(key=lambda f: f['beginn'])
    out = {'hinweis': 'Föhn an einer Windbird-Station ohne Bestätigung der Referenzstation binnen 2 Stunden, '
                      'aber mit späterem Föhn an der Referenz. Nach der Prüfung "geprueft": true setzen '
                      '(und optional "urteil": "Föhn" oder "kein Föhn").',
           'faelle': faelle}
    if out != alt:
        os.makedirs(os.path.dirname(pfad) or '.', exist_ok=True)
        with open(pfad, 'w', encoding='utf-8') as f:
            json.dump(out, f, ensure_ascii=False, indent=1)
    return neu


def main():
    ap = argparse.ArgumentParser(description='Föhn an Windbird-Stationen mit Referenzstation bestätigen')
    ap.add_argument('--verlauf', nargs='*', default=['faelle/verlauf', 'site/wetterring-data/verlauf'])
    ap.add_argument('--out', default='site/windbird-pruefung.json')
    ap.add_argument('--verdacht', default='faelle/wb-verdacht.json')
    ap.add_argument('--jetzt', type=float, default=None, help=argparse.SUPPRESS)
    a = ap.parse_args()
    jetzt = int(a.jetzt or time.time())
    R = reihen(a.verlauf, jetzt - FENSTER - 12 * H)
    res = auswerten(R, jetzt)
    os.makedirs(os.path.dirname(a.out) or '.', exist_ok=True)
    with open(a.out, 'w', encoding='utf-8') as f:
        json.dump({'stand': iso(jetzt), 'frist_h': FRIST // H, 'stationen': res}, f, ensure_ascii=False, separators=(',', ':'))
    neu = verdacht_sammeln(res, a.verdacht, jetzt)
    n = {k: sum(p['status'] == k for s in res.values() for p in s['phasen']) for k in ('bestaetigt', 'offen', 'abgelehnt', 'verdacht')}
    print('Windbird-Prüfung: %d bestätigt, %d offen, %d abgelehnt, %d Verdacht%s' %
          (n['bestaetigt'], n['offen'], n['abgelehnt'], n['verdacht'], ', %d neue Verdachtsfälle' % neu if neu else ''))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
