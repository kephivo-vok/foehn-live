#!/usr/bin/env python3
"""
foehn_update.py – holt alle 10 Minuten die Messdaten für die Föhn-Seite (foehn-live.html).

  1. Wetterring-Stationen: aktuelle Werte über die öffentliche Template-Schnittstelle der Meteobridge
     (admin.meteobridge.com/<Kennung>/public/template.cgi). Gespeichert als 10-Minuten-Reihe der letzten
     36 Stunden in  <out>/wetterring-data/<station>.csv  (Format wie die MeteoSchweiz-Opendaten).
  2. MeteoSchweiz: die «now»-Dateien der benötigten SMN-Stationen, unverändert kopiert nach
     <out>/smn-data/<abk>/ogd-smn_<abk>_t_now.csv. Die Seite liest diese Kopien vom eigenen Server
     und fällt nur auf data.geo.admin.ch zurück, wenn eine Kopie fehlt oder veraltet ist.

Nur Python-Standardbibliothek, ab Python 3.8. Die Föhn-Seite braucht danach keinen PHP-Server mehr.

Einrichtung
  - Unten bei WR_STATIONS je Station die 32-stellige Kennung aus dem Meteobridge-Link eintragen.
  - Cronjob alle 10 Minuten, <out> ist der Webordner mit foehn-live.html:
        3-59/10 * * * *  python3 /opt/foehn/foehn_update.py --out /var/www/wetterring/foehn >> /var/log/foehn-update.log 2>&1
  - Läuft Python nicht auf dem Webserver: --out auf einen lokalen Ordner setzen und diesen danach
    auf den Webserver kopieren (z. B. rsync), oder den Ordner per Netzlaufwerk einbinden.

Aufruf
  python3 foehn_update.py --out ORDNER            beides holen
  python3 foehn_update.py --out ORDNER --nur wr   nur Wetterring
  python3 foehn_update.py --out ORDNER --nur smn  nur MeteoSchweiz
"""
import argparse
import calendar
import concurrent.futures as cf
import fcntl
import os
import re
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request

# Meteobridge-Kennung je Station (leer = übersprungen). Auf GitHub kommen die Kennungen aus dem Secret WR_TOKENS. Steg (Meteoplug), Vaduz Landes-Gymn. und Gamprin fehlen noch.
WR_STATIONS = {
    'balzers-maels':     '',
    'balzers-oksaboda':  '',
    'triesen-langgasse': '',
    'triesenberg':       '',
    'steg':              '',
    'vaduz-landes-gymn': '',
    'mauren':            '',
    'gamprin':           '',
    'ruggell':           '',
    'schellenberg':      '',
}
# Alternativ (z. B. für GitHub): Umgebungsvariable WR_TOKENS = «station=kennung,station=kennung,…»; sie ersetzt die Einträge oben.
for _part in os.environ.get('WR_TOKENS', '').replace('\n', ',').split(','):
    if '=' in _part:
        _sid, _tok = (x.strip() for x in _part.split('=', 1))
        if _sid in WR_STATIONS:
            WR_STATIONS[_sid] = _tok
# MeteoSchweiz-Stationen, die die Seite liest (Gütsch für den Föhnindex, Lugano/Zürich für die Druckdifferenz)
SMN_STATIONS = ['gut', 'arh', 'stg', 'obr', 'sae', 'vad', 'rag', 'chu', 'gue',
                'pma', 'vls', 'sbe', 'gro', 'lug', 'sma', 'klo']

MB_URL = 'https://admin.meteobridge.com/{token}/public/template.cgi?template={tpl}'
SMN_URL = 'https://data.geo.admin.ch/ch.meteoschweiz.ogd-smn/{a}/ogd-smn_{a}_t_now.csv'
# Zeit; Temperatur, Feuchte (Mittel 10 min); Stationsdruck; reduzierter Druck; Mittelwind, Böe (max. 10 min), Richtung (Mittel 10 min) in m/s bzw. °;
# Regen der letzten 10 min; Tagessumme. «--» = Sensor fehlt oder Daten zu alt.
TEMPLATE = ('[epoch];[th0temp-avg10.1:--];[th0hum-avg10.0:--];[thb0press-act.1:--];[thb0seapress-act.1:--];'
            '[wind0avgwind-avg10.1:--];[wind0wind-max10.1:--];[wind0dir-avg10.0:--];[rain0total-sum10.1:--];[rain0total-daysum.1:--]')
FIELDS = ['epoch', 'T', 'U', 'P', 'QFF', 'FF', 'FX', 'DD', 'R10', 'RD']
HEAD = 'station_abbr;reference_timestamp;tre200s0;ure200s0;prestas0;fkl010z1;fkl010z0;dkl010z0;wcc006s0;rre150z0;rain_daysum;pp0qffs0'
KEEP = 36 * 3600
UA = 'wetterring.li foehn-monitor'


def fetch(url, timeout=20, tries=3):
    last = None
    for k in range(tries):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': UA})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, r.read()
        except urllib.error.HTTPError as e:
            if e.code < 500 or e.code == 503:   # 503: Station offline – nicht wiederholen
                raise
            last = e
        except Exception as e:                  # Netzfehler (z. B. «Connection refused»): wiederholen
            last = e
        time.sleep(5 * (k + 1))
    raise last


def write_atomic(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(path), prefix='.tmp-')
    with os.fdopen(fd, 'wb') as f:
        f.write(data)
    os.chmod(tmp, 0o644)
    os.replace(tmp, path)


def num(v, lo, hi):
    """Zahl prüfen: leer, wenn fehlend («--»), nicht numerisch oder ausserhalb des plausiblen Bereichs."""
    if v is None:
        return ''
    v = str(v).strip().replace(',', '.')
    try:
        f = float(v)
    except ValueError:
        return ''
    if not (lo <= f <= hi):
        return ''
    return ('%.2f' % f).rstrip('0').rstrip('.')


def store(out, sid, slot, v):
    """Eine 10-Minuten-Zeile in wetterring-data/<sid>.csv schreiben; alte Zeilen über 36 h werden entfernt."""
    d = os.path.join(out, 'wetterring-data')
    os.makedirs(d, exist_ok=True)
    path = os.path.join(d, sid + '.csv')
    with open(os.path.join(d, '.' + sid + '.lock'), 'w') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        rows = {}
        if os.path.exists(path):
            with open(path, encoding='utf-8') as f:
                for line in f.read().splitlines():
                    c = line.split(';')
                    m = re.match(r'^(\d\d)\.(\d\d)\.(\d{4}) (\d\d):(\d\d)$', c[1]) if len(c) > 1 else None
                    if not m:
                        continue
                    ts = calendar.timegm((int(m[3]), int(m[2]), int(m[1]), int(m[4]), int(m[5]), 0))
                    if ts > slot - KEEP:
                        rows[ts] = line
        rd = num(v.get('RD'), 0, 2000)
        r10 = num(v.get('R10'), 0, 200)
        if r10 == '' and rd != '':
            # nur aus dem unmittelbar vorherigen Intervall, damit aufgelaufener Regen nie als «aktuell» gilt
            prev = rows.get(slot - 600)
            if prev is not None:
                c = prev.split(';')
                if len(c) > 10 and c[10] != '':
                    diff = float(rd) - float(c[10])
                    r10 = num(float(rd) if diff < 0 else diff, 0, 200)
        rows[slot] = ';'.join([sid, time.strftime('%d.%m.%Y %H:%M', time.gmtime(slot)),
                               num(v.get('T'), -50, 50), num(v.get('U'), 0, 100), num(v.get('P'), 500, 1100),
                               num(v.get('FX'), 0, 90), num(v.get('FF'), 0, 70), num(v.get('DD'), 0, 360),
                               '', r10, rd, num(v.get('QFF'), 900, 1100)])
        body = HEAD + '\n' + '\n'.join(rows[k] for k in sorted(rows)) + '\n'
        write_atomic(path, body.encode('utf-8'))


def pull_station(sid, token, base):
    url = base.format(token=token, tpl=urllib.parse.quote(TEMPLATE, safe=''))
    status, raw = fetch(url)
    body = raw.decode('utf-8', 'replace').strip()
    # Ist die Station offline, liefert admin.meteobridge.com eine HTML-Fehlerseite («Remote access not available»)
    if status != 200 or '<' in body or not re.match(r'^\d{9,11};', body) or len(body.split(';')) != len(FIELDS):
        raise RuntimeError('nicht erreichbar oder keine gültige Antwort')
    return dict(zip(FIELDS, body.split(';')))


def pull_wr(out, base):
    todo = {s: t for s, t in WR_STATIONS.items() if re.fullmatch(r'[0-9a-f]{32}', t or '')}
    now = int(time.time())
    ok = 0
    with cf.ThreadPoolExecutor(max_workers=8) as ex:
        futs = {ex.submit(pull_station, s, t, base): s for s, t in todo.items()}
        for fu in cf.as_completed(futs):
            sid = futs[fu]
            try:
                v = fu.result()
                t = int(v['epoch']) if v['epoch'].isdigit() else now
                if abs(t - now) > 900:                    # falsch gehende Uhr der Meteobridge
                    t = now
                slot = t // 600 * 600                     # Ende des 10-Minuten-Intervalls (wie MeteoSchweiz)
                store(out, sid, slot, v)
                ok += 1
                print(f'{sid}: ok {time.strftime("%H:%M", time.gmtime(slot))} UTC')
            except Exception as e:
                print(f'{sid}: {e}')
    return ok, len(todo)


def pull_smn_one(out, a, base):
    status, raw = fetch(base.format(a=a))
    if status != 200 or not raw.startswith(b'station_abbr'):
        raise RuntimeError(f'unerwartete Antwort (HTTP {status})')
    write_atomic(os.path.join(out, 'smn-data', a, f'ogd-smn_{a}_t_now.csv'), raw)
    return len(raw)


def pull_smn(out, base):
    ok = 0
    with cf.ThreadPoolExecutor(max_workers=6) as ex:
        futs = {ex.submit(pull_smn_one, out, a, base): a for a in SMN_STATIONS}
        for fu in cf.as_completed(futs):
            a = futs[fu]
            try:
                n = fu.result()
                ok += 1
                print(f'MeteoSchweiz {a.upper()}: ok ({n // 1024} KB)')
            except Exception as e:
                print(f'MeteoSchweiz {a.upper()}: {e}')
    return ok, len(SMN_STATIONS)


def main():
    ap = argparse.ArgumentParser(description='Messdaten für die Föhn-Seite holen (alle 10 Minuten per Cron).')
    ap.add_argument('--out', default=os.path.dirname(os.path.abspath(__file__)),
                    help='Webordner mit foehn-live.html (Standard: Ordner dieses Skripts)')
    ap.add_argument('--nur', choices=['wr', 'smn'], help='nur Wetterring oder nur MeteoSchweiz holen')
    ap.add_argument('--mb-url', default=MB_URL, help=argparse.SUPPRESS)     # für Tests
    ap.add_argument('--smn-url', default=SMN_URL, help=argparse.SUPPRESS)   # für Tests
    a = ap.parse_args()
    print(time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime()))
    fails = 0
    if a.nur in (None, 'wr'):
        ok, n = pull_wr(a.out, a.mb_url)
        print(f'Wetterring: {ok} von {n} Stationen')
        fails += ok == 0 and n > 0
    if a.nur in (None, 'smn'):
        ok, n = pull_smn(a.out, a.smn_url)
        print(f'MeteoSchweiz: {ok} von {n} Dateien')
        fails += ok == 0
    sys.exit(1 if fails else 0)


if __name__ == '__main__':
    main()
