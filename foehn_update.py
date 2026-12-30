#!/usr/bin/env python3
"""
foehn_update.py – holt alle 10 Minuten die Messdaten für die Föhn-Seite (foehn-live.html).

  1. Wetterring-Stationen: aktuelle Werte über die öffentliche Template-Schnittstelle der Meteobridge
     (admin.meteobridge.com/<Kennung>/public/template.cgi). Gespeichert als 10-Minuten-Reihe der letzten
     50 Stunden in  <out>/wetterring-data/<station>.csv  (Format wie die MeteoSchweiz-Opendaten).
     Fehlen in den letzten 48 Stunden Werte (neue Station, Ausfall), werden sie aus den Minutenwerten der
     Meteobridge-Grafikseite (chart.cgi) zu 10-Minuten-Werten zusammengefasst und nachgetragen.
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
import json
import math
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

# Meteobridge-Kennung je Station (leer = übersprungen). Auf GitHub kommen die Kennungen aus dem Secret WR_TOKENS.
# Steg (Meteoplug), Vaduz Landes-Gymn. und Gamprin haben keinen Zugang, Ruggell antwortet seit 18.12.2026 mit HTTP 503:
# diese Stationen kommen über die Export-Schnittstelle des Wetterrings (pull_export, EXPORT_IDS).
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
                'pma', 'vls', 'ilz', 'dis', 'and', 'sbe', 'gro', 'lug', 'sma', 'klo']

MB_URL = 'https://admin.meteobridge.com/{token}/public/template.cgi?template={tpl}'
# Grafikseite der Meteobridge: enthält die Minutenwerte der letzten Tage (zum rückwirkenden Auffüllen)
CHART_URL = 'https://admin.meteobridge.com/{token}/public/chart.cgi?chart=allinone-iso.chart&res=min&start={start}&stop=D0&lang=de'
BACKFILL_H = 49          # so weit zurück auffüllen (Stunden)
BACKFILL_EVERY = 3600    # höchstens so oft je Station versuchen (Sekunden)
SMN_URL = 'https://data.geo.admin.ch/ch.meteoschweiz.ogd-smn/{a}/ogd-smn_{a}_t_now.csv'
# Zeit; Temperatur, Feuchte (Mittel 10 min); Stationsdruck; reduzierter Druck; Mittelwind, Böe (max. 10 min), Richtung (Mittel 10 min) in m/s bzw. °;
# Regen der letzten 10 min; Tagessumme. «--» = Sensor fehlt oder Daten zu alt.
TEMPLATE = ('[epoch];[th0temp-avg10.1:--];[th0hum-avg10.0:--];[thb0press-act.1:--];[thb0seapress-act.1:--];'
            '[wind0avgwind-avg10.1:--];[wind0wind-max10.1:--];[wind0dir-avg10.0:--];[rain0total-sum10.1:--];[rain0total-daysum.1:--]')
FIELDS = ['epoch', 'T', 'U', 'P', 'QFF', 'FF', 'FX', 'DD', 'R10', 'RD']
HEAD = 'station_abbr;reference_timestamp;tre200s0;ure200s0;prestas0;fkl010z1;fkl010z0;dkl010z0;wcc006s0;rre150z0;rain_daysum;pp0qffs0'
KEEP = 50 * 3600          # 48 Stunden für den Föhnverlauf der Seite, plus Reserve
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
    """Eine 10-Minuten-Zeile in wetterring-data/<sid>.csv schreiben; alte Zeilen über 50 h werden entfernt."""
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


def read_rows(path, keep_from):
    rows = {}
    if os.path.exists(path):
        with open(path, encoding='utf-8') as f:
            for line in f.read().splitlines():
                c = line.split(';')
                m = re.match(r'^(\d\d)\.(\d\d)\.(\d{4}) (\d\d):(\d\d)$', c[1]) if len(c) > 1 else None
                if not m:
                    continue
                ts = calendar.timegm((int(m[3]), int(m[2]), int(m[1]), int(m[4]), int(m[5]), 0))
                if ts > keep_from:
                    rows[ts] = line
    return rows


def parse_chart(html):
    """Minutenwerte aus der Meteobridge-Grafikseite (var mbdata1=[{date:"YYYY-MM-DD HH:MM",t:..,h:..,p:..,w:..,g:..,wd:..,r:..},...])."""
    i = html.find('mbdata1=[')
    if i < 0:
        raise RuntimeError('keine Minutenwerte in der Grafikseite')
    out = []
    for m in re.finditer(r'\{date:"(\d{4})-(\d\d)-(\d\d) (\d\d):(\d\d)",([^}]*)\}', html[i:]):
        v = {}
        for kv in m.group(6).split(','):
            k, _, x = kv.partition(':')
            try:
                v[k.strip()] = float(x)
            except ValueError:
                pass
        naive = calendar.timegm((int(m[1]), int(m[2]), int(m[3]), int(m[4]), int(m[5]), 0))
        out.append((naive, v))
    return out


def _aggregate(points, off):
    acc = {}
    for naive, v in points:
        t = naive - off * 3600
        slot = ((t - 1) // 600 + 1) * 600
        acc.setdefault(slot, []).append(v)
    res = {}
    for slot, vs in acc.items():
        if len(vs) < 5:
            continue
        def mean(k):
            xs = [v[k] for v in vs if k in v]
            return sum(xs) / len(xs) if xs else None
        u = vv = 0.0
        nd = 0
        for v in vs:
            if 'wd' in v:
                w = max(v.get('w', 0.0), 0.1)
                a = math.radians(v['wd'])
                u += w * math.sin(a); vv += w * math.cos(a); nd += 1
        dd = (math.degrees(math.atan2(u, vv)) + 360) % 360 if nd else None
        ff, gx = mean('w'), max([v['g'] for v in vs if 'g' in v], default=None)
        rr = [v['r'] for v in vs if 'r' in v]
        res[slot] = {'T': mean('t'), 'U': mean('h'), 'QFF': mean('p'),
                     'FF': None if ff is None else ff / 3.6, 'FX': None if gx is None else gx / 3.6,   # km/h -> m/s
                     'DD': dd, 'R10': sum(rr) if rr else None}
    return res


def chart_to_slots(points, now, live_T):
    """Minutenwerte -> 10-Minuten-Werte (Intervall bis zum Slot, wie MeteoSchweiz). Die Zeitangaben der Grafik
    sind Ortszeit der Station; die Verschiebung zu UTC (0, 1 oder 2 Stunden) wird durch Vergleich der Temperatur
    mit den bereits live gespeicherten Werten bestimmt."""
    if not points:
        return {}, None
    best = None
    for off in (0, 1, 2):
        sl = _aggregate(points, off)
        d = [abs(sl[t]['T'] - T) for t, T in live_T.items() if t in sl and sl[t]['T'] is not None]
        if len(d) >= 6:
            sc = sum(d) / len(d)
            if best is None or sc < best[0]:
                best = (sc, off, sl)
    if best and best[0] < 0.6:
        return best[2], best[1]
    span = time.strftime('%d.%m. %H:%M', time.gmtime(points[0][0])) + ' bis ' + time.strftime('%d.%m. %H:%M', time.gmtime(points[-1][0]))
    raise RuntimeError(f'Zeitzone der Grafik nicht erkennbar (Grafik {span}, jetzt {time.strftime("%d.%m. %H:%M", time.gmtime(now))} UTC'
                       + (f', beste Übereinstimmung UTC+{best[1]} mit {best[0]:.1f} K' if best else ', zu wenig Livewerte zum Vergleich') + ')')


def backfill(out, sid, token, url):
    """Fehlende 10-Minuten-Werte der letzten 48 Stunden aus der Grafikseite nachtragen."""
    d = os.path.join(out, 'wetterring-data')
    path = os.path.join(d, sid + '.csv')
    now = int(time.time())
    have = read_rows(path, now - (BACKFILL_H - 1) * 3600)
    filled = sum(1 for line in have.values() if len(line.split(';')) > 6 and line.split(';')[6] != '')
    if filled >= (BACKFILL_H - 1) * 6 - 6:
        return None
    mark = os.path.join(d, '.auffuellen-' + sid)
    try:
        if now - os.path.getmtime(mark) < BACKFILL_EVERY:
            return None
    except OSError:
        pass
    os.makedirs(d, exist_ok=True)
    open(mark, 'w').close()
    start = time.strftime('%Y%m%d%H%M', time.gmtime(now - (BACKFILL_H + 1) * 3600))
    status, raw = fetch(url.format(token=token, start=start), timeout=90, tries=2)
    if status != 200:
        raise RuntimeError(f'Grafikseite nicht erreichbar (HTTP {status})')
    live_T = {}
    for ts, line in have.items():
        c = line.split(';')
        if len(c) > 2 and c[2] != '':
            try:
                live_T[ts] = float(c[2])
            except ValueError:
                pass
    slots, off = chart_to_slots(parse_chart(raw.decode('utf-8', 'replace')), now, live_T)
    with open(os.path.join(d, '.' + sid + '.lock'), 'w') as lk:
        fcntl.flock(lk, fcntl.LOCK_EX)
        rows = read_rows(path, now - KEEP)
        added, cmp = 0, []
        for slot in sorted(slots):
            if slot <= now - BACKFILL_H * 3600 or slot > now:
                continue
            v = slots[slot]
            old = rows.get(slot)
            c = old.split(';') if old else None
            if c and len(c) > 6 and c[6] != '':
                try:      # Vergleich mit dem live geholten Wert (Kontrolle von Einheiten und Zeitzone)
                    cmp.append((float(c[2]) - v['T'] if c[2] and v['T'] is not None else None,
                                float(c[6]) - v['FF'] if c[6] and v['FF'] is not None else None))
                except ValueError:
                    pass
                continue
            rows[slot] = ';'.join([sid, time.strftime('%d.%m.%Y %H:%M', time.gmtime(slot)),
                                   num(v['T'], -50, 50), num(v['U'], 0, 100), '',
                                   num(v['FX'], 0, 90), num(v['FF'], 0, 70), num(v['DD'], 0, 360),
                                   '', num(v['R10'], 0, 200), '', num(v['QFF'], 900, 1100)])
            added += 1
        if added:
            body = HEAD + '\n' + '\n'.join(rows[k] for k in sorted(rows)) + '\n'
            write_atomic(path, body.encode('utf-8'))
    dT = [x[0] for x in cmp if x[0] is not None]
    dF = [x[1] for x in cmp if x[1] is not None]
    chk = (f', Abweichung zu Livewerten: T {sum(dT) / len(dT):+.1f} K, Wind {sum(dF) / len(dF):+.1f} m/s ({len(cmp)} Werte)'
           if dT and dF else '')
    return f'{added} Werte nachgetragen (Ortszeit UTC+{off}){chk}'


def pull_station(sid, token, base):
    url = base.format(token=token, tpl=urllib.parse.quote(TEMPLATE, safe=''))
    status, raw = fetch(url)
    body = raw.decode('utf-8', 'replace').strip()
    # Ist die Station offline, liefert admin.meteobridge.com eine HTML-Fehlerseite («Remote access not available»)
    if status != 200 or '<' in body or not re.match(r'^\d{9,11};', body) or len(body.split(';')) != len(FIELDS):
        raise RuntimeError('nicht erreichbar oder keine gültige Antwort')
    return dict(zip(FIELDS, body.split(';')))


WR_OK = set()     # Stationen, die in diesem Lauf direkt bei der Meteobridge geklappt haben


def pull_wr(out, base, chart_url=CHART_URL):
    todo = {s: t for s, t in WR_STATIONS.items() if re.fullmatch(r'[0-9a-f]{32}', t or '')}
    now = int(time.time())
    ok = 0
    # Abrufstatus je Station (für die Plausibilitätsprüfung): wann zuletzt erfolgreich, letzter Fehler
    spfad = os.path.join(out, 'wetterring-data', '_abruf.json')
    try:
        with open(spfad, encoding='utf-8') as f:
            status = json.load(f)
    except (OSError, ValueError):
        status = {}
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
                WR_OK.add(sid)
                status[sid] = {'ok': now, 'fehler': None, 'seit': None}
                print(f'{sid}: ok {time.strftime("%H:%M", time.gmtime(slot))} UTC')
                try:
                    msg = backfill(out, sid, todo[sid], chart_url)
                    if msg:
                        print(f'{sid}: {msg}')
                except Exception as e:
                    print(f'{sid}: Auffüllen nicht möglich: {e}')
            except Exception as e:
                print(f'{sid}: {e}')
                alt = status.get(sid) or {}
                # Fehlertext ohne Zugangskennung (die Datei wird mit der Seite veröffentlicht)
                fehler = re.sub(r'[0-9a-fA-F]{32}', '…', str(e)).replace(todo[sid], '…')[:120]
                status[sid] = {'ok': alt.get('ok'), 'fehler': fehler, 'seit': alt.get('seit') or now}
    for sid in list(status):
        if sid not in todo and sid not in EXPORT_IDS:
            del status[sid]
    try:
        os.makedirs(os.path.dirname(spfad), exist_ok=True)
        with open(spfad, 'w', encoding='utf-8') as f:
            json.dump(status, f)
    except OSError:
        pass
    return ok, len(todo)


# ---- Wetterring-Stationen über die Export-Schnittstelle des Wetterring-Servers (eboxx) ----
# Für Stationen ohne öffentlichen Meteobridge-Zugang. Die Schnittstelle liefert den jeweils letzten Upload der
# Meteobridge: Temperatur, Feuchte, Luftdruck auf Meereshöhe, momentanen Wind (km/h), Windrichtung, Tagesregen und
# Tageshöchstböe – aber weder ein 10-Minuten-Mittel noch eine 10-Minuten-Böe. Darum werden die Werte je 10-Minuten-
# Intervall aus den Abrufen (alle ~5 Minuten) gebildet: Mittelwind = Mittel der Stichproben, Böe = grösste Stichprobe
# bzw. die neue Tageshöchstböe, wenn diese im Intervall gestiegen ist. Für einen Föhnindex nach Dürr reicht das nicht;
# die Seite zeigt diese Stationen deshalb ohne Föhneinstufung, bis die Schnittstelle Mittelwind und Böe liefert.
EXPORT_URL = 'https://wetterring-admin.eboxx.at/App/bin/station_export.php?id={id}'
EXPORT_IDS = {'ruggell': 60, 'gamprin': 61, 'vaduz-landes-gymn': 58, 'steg': 59}
EXPORT_ALT = {'ruggell': 433, 'gamprin': 470, 'vaduz-landes-gymn': 460, 'steg': 1295}
EXPORT_ALT_MAX = 30 * 60     # ältere Uploads gelten als «Station offline»


def _ortszeit_utc(s):
    """«2026-12-30 08:04:00» (Ortszeit Liechtenstein) -> Unix-Zeit"""
    from zoneinfo import ZoneInfo
    import datetime as _dt
    d = _dt.datetime.strptime(s.strip(), '%Y-%m-%d %H:%M:%S').replace(tzinfo=ZoneInfo('Europe/Vaduz'))
    return int(d.timestamp())


def _qfe(qff, alt, t):
    """Stationsdruck aus dem auf Meereshöhe reduzierten Druck (barometrische Höhenformel, Temperatur der Station)"""
    tk = (t if t is not None else 5.0) + 273.15 + 0.0065 * alt / 2
    return qff * math.exp(-9.80665 * alt / (287.05 * tk))


def pull_export(out, url=EXPORT_URL):
    # Stationen ohne Meteobridge-Zugang oder deren Meteobridge-Abruf in diesem Lauf fehlschlug (z. B. Ruggell: HTTP 503)
    todo = {s: i for s, i in EXPORT_IDS.items() if s not in WR_OK}
    if not todo:
        return 0, 0
    now = int(time.time())
    zpfad = os.path.join(out, 'wetterring-data', '_export.json')    # Stichproben des laufenden Intervalls
    try:
        with open(zpfad, encoding='utf-8') as f:
            zst = json.load(f)
    except (OSError, ValueError):
        zst = {}
    spfad = os.path.join(out, 'wetterring-data', '_abruf.json')
    try:
        with open(spfad, encoding='utf-8') as f:
            status = json.load(f)
    except (OSError, ValueError):
        status = {}

    def eins(sid, sid_id):
        st, raw = fetch(url.format(id=sid_id), timeout=20, tries=2)
        if st != 200:
            raise RuntimeError(f'HTTP {st}')
        return json.loads(raw.decode('utf-8', 'replace'))

    ok = 0
    with cf.ThreadPoolExecutor(max_workers=4) as ex:
        futs = {ex.submit(eins, s, i): s for s, i in todo.items()}
        for fu in cf.as_completed(futs):
            sid = futs[fu]
            try:
                j = fu.result()
                w = j.get('weatherData') or {}
                t = _ortszeit_utc(w.get('updated') or '')
                if now - t > EXPORT_ALT_MAX:
                    raise RuntimeError(f'letzter Upload {time.strftime("%d.%m. %H:%M", time.gmtime(t))} UTC – Station offline')
                f = lambda k: (float(w[k]) if isinstance(w.get(k), (int, float)) else None)
                T, U, Q, ws, dd, rd, dmax = (f('temperature'), f('airHumidity'), f('airPressure'), f('windSpeed'),
                                             f('windDirection'), f('rainRateDay'), f('windSpeedMaxDay'))
                slot = min(t, now) // 600 * 600                  # wie bei den übrigen Wetterring-Stationen
                z = zst.get(sid) or {}
                if z.get('slot') != slot:
                    z = {'slot': slot, 'n': 0, 'sum': 0.0, 'max': None, 'dmax0': z.get('dmax'), 'tag0': z.get('tag')}
                from zoneinfo import ZoneInfo
                import datetime as _dt
                tag = _dt.datetime.fromtimestamp(t, ZoneInfo('Europe/Vaduz')).strftime('%Y-%m-%d')   # Tageswerte gelten ab Mitternacht Ortszeit
                if z.get('dmax0') is None and z['n'] == 0:           # allererste Stichprobe: Ausgangswert der Tageshöchstböe
                    z['dmax0'], z['tag0'] = dmax, tag
                if ws is not None and 0 <= ws <= 250:
                    z['n'] += 1; z['sum'] += ws
                    z['max'] = ws if z['max'] is None else max(z['max'], ws)
                fx = z['max']
                # Tageshöchstböe im Intervall gestiegen (gleicher Tag): das ist eine echte Böe aus diesem Intervall
                if dmax is not None and z.get('dmax0') is not None and z.get('tag0') == tag and dmax > z['dmax0'] and dmax < 250:
                    fx = dmax if fx is None else max(fx, dmax)
                z['dmax'], z['tag'] = dmax, tag
                zst[sid] = z
                ff = z['sum'] / z['n'] if z['n'] else None
                alt = EXPORT_ALT[sid]
                v = {'T': T, 'U': U, 'QFF': Q, 'P': _qfe(Q, alt, T) if Q is not None else None,
                     'FF': ff / 3.6 if ff is not None else None, 'FX': fx / 3.6 if fx is not None else None,
                     'DD': dd, 'R10': None, 'RD': rd}
                store(out, sid, slot, v)
                ok += 1
                status[sid] = {'ok': now, 'fehler': None, 'seit': None, 'quelle': 'export'}
                print(f'{sid}: ok (Export, Upload {time.strftime("%H:%M", time.gmtime(t))} UTC, Wind {ws} km/h, {z["n"]} Stichprobe(n) im Intervall)')
            except Exception as e:
                print(f'{sid} (Export): {e}')
                alt = status.get(sid) or {}
                status[sid] = {'ok': alt.get('ok'), 'fehler': str(e)[:120], 'seit': alt.get('seit') or now, 'quelle': 'export'}
    try:
        os.makedirs(os.path.dirname(zpfad), exist_ok=True)
        with open(zpfad, 'w', encoding='utf-8') as fh:
            json.dump(zst, fh)
        with open(spfad, 'w', encoding='utf-8') as fh:
            json.dump(status, fh)
    except OSError:
        pass
    return ok, len(todo)


SMN_KEEP = 48 * 3600        # so lange hält die fortlaufende Reihe je Station
SMN_NEED = 36 * 3600        # ab so vielen fehlenden Stunden in diesem Zeitraum wird nachgetragen


def ogd_rows(text):
    """MeteoSchweiz-CSV -> (Spaltenliste, {Zeit (Unix): {Spalte: Wert}})"""
    lines = text.strip().splitlines()
    if not lines:
        return [], {}
    head = [h.strip() for h in lines[0].split(';')]
    if 'reference_timestamp' not in head:
        return head, {}
    it = head.index('reference_timestamp')
    rows = {}
    for line in lines[1:]:
        c = line.split(';')
        m = re.match(r'(\d+)\.(\d+)\.(\d+) (\d+):(\d+)', c[it] if len(c) > it else '')
        if not m:
            continue
        t = calendar.timegm((int(m[3]), int(m[2]), int(m[1]), int(m[4]), int(m[5]), 0))
        z = {h: (c[i] if i < len(c) else '') for i, h in enumerate(head)}
        # MeteoSchweiz liefert seit Ende Dezember 2026 am Ende oft schon eine leere Zeile für den nächsten
        # Zehnminutentermin: weglassen, sonst gilt sie als neuester Messwert ohne Temperatur, Druck usw.
        if not any(v.strip() for h, v in z.items() if h not in ('station_abbr', 'reference_timestamp')):
            continue
        rows[t] = z
    return head, rows


def merge_smn(out, a, raw, base, now=None):
    """MeteoSchweiz liefert in «t_now» nur die Werte seit Mitternacht UTC. Deshalb hier eine fortlaufende Reihe der
    letzten 48 Stunden je Station führen (im Cache des Workflows unter wetterring-data/smn) und Lücken einmal täglich
    aus der «t_recent»-Datei (1. Januar bis gestern) nachtragen. Die Seite liest diese längere Reihe."""
    now = now or int(time.time())
    store = os.path.join(out, 'wetterring-data', 'smn')
    os.makedirs(store, exist_ok=True)
    head, rows = ogd_rows(raw.decode('utf-8', 'replace'))
    if not rows:
        return raw, 0
    try:
        with open(os.path.join(store, a + '.csv'), encoding='utf-8') as f:
            h0, old = ogd_rows(f.read())
    except OSError:
        h0, old = [], {}
    cols = list(head) + [h for h in h0 if h not in head]
    merged = {t: r for t, r in old.items() if t >= now - SMN_KEEP}
    merged.update(rows)                                   # neueste Lieferung gilt
    # Lücken in den letzten 36 Stunden (ohne die letzte Stunde, die MeteoSchweiz noch nachliefert)?
    soll = range((now - SMN_NEED) // 600 * 600, (now - 3600) // 600 * 600, 600)
    fehlt = sum(1 for t in soll if t not in merged)
    nachgetragen = 0
    zpfad = os.path.join(store, '_recent.json')
    heute = time.strftime('%Y-%m-%d', time.gmtime(now))
    if fehlt > 6:
        try:
            with open(zpfad) as f:
                zustand = json.load(f)
        except (OSError, ValueError):
            zustand = {}
        if zustand.get(a) != heute:                       # höchstens einmal pro Tag und Station
            try:
                st, rec = fetch(base.format(a=a).replace('_t_now.csv', '_t_recent.csv'), timeout=60, tries=2)
                if st == 200:
                    txt = rec.decode('utf-8', 'replace')
                    kopf, rest = txt.split('\n', 1)
                    tail = rest.strip().splitlines()[-400:]          # nur die letzten Tage auswerten
                    hr, rrows = ogd_rows(kopf + '\n' + '\n'.join(tail))
                    cols += [h for h in hr if h not in cols]
                    for t, r in rrows.items():
                        if t >= now - SMN_KEEP and t not in merged:
                            merged[t] = r
                            nachgetragen += 1
            except Exception as e:
                print(f'MeteoSchweiz {a.upper()}: Nachtrag aus t_recent nicht möglich: {e}')
            zustand[a] = heute
            write_atomic(zpfad, json.dumps(zustand).encode())
    text = ';'.join(cols) + '\n' + ''.join(';'.join(merged[t].get(h, '') for h in cols) + '\n' for t in sorted(merged))
    data = text.encode('utf-8')
    write_atomic(os.path.join(store, a + '.csv'), data)
    return data, nachgetragen


# Ersatzweg: Liefert die offene Schnittstelle (data.geo.admin.ch) länger als 40 Minuten keine neuen Werte, holt die
# Seite die aktuellen Werte aus den Tabellen der Website von MeteoSchweiz (dieselben Messungen, aber nur der jeweils
# neueste Wert und ohne offiziellen Föhnindex; den rechnet die Seite dann selbst). Keine offizielle Schnittstelle:
# ändert MeteoSchweiz sie, fällt nur der Ersatzweg weg. Sobald die offene Schnittstelle wieder liefert, ersetzen
# ihre geprüften Werte die Ersatzwerte (gleicher Zeitpunkt, «neueste Lieferung gilt»).
WEB_URL = 'https://www.meteoschweiz.admin.ch/product/output/measured-values/stationsTable/{p}/stationsTable.{p}.de.json'
WEB_PRODUKTE = {                     # Produkt -> (Spalte, Umrechnung, Spalte für die Windrichtung)
    'messwerte-lufttemperatur-10min': ('tre200s0', 1, None),
    'messwerte-luftfeuchtigkeit-10min': ('ure200s0', 1, None),
    'messwerte-luftdruck-qfe-10min': ('prestas0', 1, None),
    'messwerte-luftdruck-qff-10min': ('pp0qffs0', 1, None),
    'messwerte-windgeschwindigkeit-kmh-10min': ('fkl010z0', 1 / 3.6, 'dkl010z0'),
    'messwerte-wind-boeenspitze-kmh-10min': ('fkl010z1', 1 / 3.6, None),
    'messwerte-niederschlag-10min': ('rre150z0', 1, None),
}
ERSATZ_AB = 40 * 60                  # so alt muss der letzte Wert der offenen Schnittstelle sein
ERSATZ_SPALTE = 'ersatz_web'         # 1 = Wert stammt vom Ersatzweg (die Seite zeigt das an)


def web_smn():
    """Aktuelle Werte aller Stationen aus den Website-Tabellen: {abk: {Zeit: {Spalte: Wert}}}"""
    werte, ok = {}, []

    def eins(prod):
        st, raw = fetch(WEB_URL.format(p=prod), timeout=20, tries=2)
        if st != 200:
            raise RuntimeError(f'HTTP {st}')
        return prod, json.loads(raw.decode('utf-8', 'replace'))

    with cf.ThreadPoolExecutor(max_workers=4) as ex:
        for fu in cf.as_completed([ex.submit(eins, p) for p in WEB_PRODUKTE]):
            try:
                prod, j = fu.result()
            except Exception as e:
                print(f'Ersatzweg Website: Tabelle nicht lesbar ({e.__class__.__name__}: {str(e)[:80]})')
                continue
            spalte, faktor, dspalte = WEB_PRODUKTE[prod]
            n = 0
            for stn in j.get('stations', []):
                cur = stn.get('current') or {}
                a, t = str(stn.get('id', '')).lower(), cur.get('date')
                if a not in SMN_STATIONS or not isinstance(t, (int, float)):
                    continue
                t = int(t // 1000) // 600 * 600
                zeile = werte.setdefault(a, {}).setdefault(t, {})
                try:
                    zeile[spalte] = f'{float(cur.get("value")) * faktor:.2f}'.rstrip('0').rstrip('.')
                    n += 1
                except (TypeError, ValueError):
                    pass
                if dspalte and isinstance(cur.get('wind_direction'), (int, float)):
                    zeile[dspalte] = str(int(cur['wind_direction']))
            ok.append(f'{prod.replace("messwerte-", "").replace("-10min", "")} {n}')
    return werte, ok


def ersatz_einfuegen(out, a, web):
    """Ersatzwerte in die fortlaufende Reihe der Station übernehmen, wo die offene Schnittstelle nichts hat."""
    store = os.path.join(out, 'wetterring-data', 'smn', a + '.csv')
    try:
        with open(store, encoding='utf-8') as f:
            head, rows = ogd_rows(f.read())
    except OSError:
        head, rows = [], {}
    if not head:
        head = ['station_abbr', 'reference_timestamp']
    cols = list(head) + [c for c in ['tre200s0', 'ure200s0', 'prestas0', 'pp0qffs0', 'fkl010z0', 'fkl010z1',
                                       'dkl010z0', 'rre150z0', ERSATZ_SPALTE] if c not in head]
    neu = 0
    for t, w in web.items():
        if t in rows and rows[t].get(ERSATZ_SPALTE) != '1':
            continue                                      # offizieller Wert vorhanden: der gilt
        z = dict(rows.get(t, {}))
        z.update(w)
        z['station_abbr'] = a.upper()
        z['reference_timestamp'] = time.strftime('%d.%m.%Y %H:%M', time.gmtime(t))
        z[ERSATZ_SPALTE] = '1'
        if rows.get(t) != z:
            neu += t not in rows
            rows[t] = z
    now = int(time.time())
    rows = {t: r for t, r in rows.items() if t >= now - SMN_KEEP}
    text = ';'.join(cols) + '\n' + ''.join(';'.join(rows[t].get(h, '') for h in cols) + '\n' for t in sorted(rows))
    data = text.encode('utf-8')
    write_atomic(store, data)
    write_atomic(os.path.join(out, 'smn-data', a, f'ogd-smn_{a}_t_now.csv'), data)
    return neu


def pull_smn_one(out, a, base):
    status, raw = fetch(base.format(a=a))
    if status != 200 or not raw.startswith(b'station_abbr'):
        raise RuntimeError(f'unerwartete Antwort (HTTP {status})')
    try:
        data, nach = merge_smn(out, a, raw, base)
    except Exception as e:                                # die Reihe darf den Abruf nie verhindern
        print(f'MeteoSchweiz {a.upper()}: fortlaufende Reihe nicht möglich: {e}')
        data, nach = raw, 0
    write_atomic(os.path.join(out, 'smn-data', a, f'ogd-smn_{a}_t_now.csv'), data)
    try:                                                  # letzter Messzeitpunkt der Lieferung (zur Kontrolle im Log)
        _, rr = ogd_rows(raw.decode('utf-8', 'replace'))
        letzt = max(rr) if rr else None
    except Exception:
        letzt = None
    return len(data), nach, letzt


def pull_smn(out, base):
    ok, letzte = 0, {}
    with cf.ThreadPoolExecutor(max_workers=6) as ex:
        futs = {ex.submit(pull_smn_one, out, a, base): a for a in SMN_STATIONS}
        for fu in cf.as_completed(futs):
            a = futs[fu]
            try:
                n, nach, letzt = fu.result()
                ok += 1
                alt = f', letzter Wert {time.strftime("%H:%M", time.gmtime(letzt))} UTC, {(int(time.time()) - letzt) // 60} min alt' if letzt else ''
                print(f'MeteoSchweiz {a.upper()}: ok ({n // 1024} KB{alt}' + (f', {nach} Werte aus t_recent nachgetragen' if nach else '') + ')')
            except Exception as e:
                letzte[a] = None
                print(f'MeteoSchweiz {a.upper()}: {e}')
                continue
            letzte[a] = letzt
    # Ersatzweg, wenn die offene Schnittstelle bei allen Stationen hängt (oder nicht antwortet)
    jetzt = int(time.time())
    alt = [a for a in SMN_STATIONS if not letzte.get(a) or jetzt - letzte[a] > ERSATZ_AB]
    if len(alt) == len(SMN_STATIONS):
        try:
            web, info = web_smn()
            n, stn = 0, 0
            for a in SMN_STATIONS:
                if web.get(a):
                    n += ersatz_einfuegen(out, a, web[a]); stn += 1
            t_web = max((t for w in web.values() for t in w), default=None)
            print(f'MeteoSchweiz: offene Schnittstelle ohne neue Werte – Ersatzweg Website: {stn} Stationen, {n} neue Werte'
                  + (f', Stand {time.strftime("%H:%M", time.gmtime(t_web))} UTC' if t_web else '') + f' ({", ".join(sorted(info))})')
        except Exception as e:
            print(f'MeteoSchweiz: Ersatzweg Website nicht möglich ({e.__class__.__name__}: {str(e)[:120]})')
    return ok, len(SMN_STATIONS)


def main():
    ap = argparse.ArgumentParser(description='Messdaten für die Föhn-Seite holen (alle 10 Minuten per Cron).')
    ap.add_argument('--out', default=os.path.dirname(os.path.abspath(__file__)),
                    help='Webordner mit foehn-live.html (Standard: Ordner dieses Skripts)')
    ap.add_argument('--nur', choices=['wr', 'smn'], help='nur Wetterring oder nur MeteoSchweiz holen')
    ap.add_argument('--mb-url', default=MB_URL, help=argparse.SUPPRESS)     # für Tests
    ap.add_argument('--smn-url', default=SMN_URL, help=argparse.SUPPRESS)   # für Tests
    ap.add_argument('--chart-url', default=CHART_URL, help=argparse.SUPPRESS)   # für Tests
    a = ap.parse_args()
    print(time.strftime('%Y-%m-%d %H:%M:%S UTC', time.gmtime()))
    fails = 0
    if a.nur in (None, 'wr'):
        ok, n = pull_wr(a.out, a.mb_url, a.chart_url)
        print(f'Wetterring: {ok} von {n} Stationen')
        fails += ok == 0 and n > 0
        try:
            ok2, n2 = pull_export(a.out)
            if n2:
                print(f'Wetterring (Export-Schnittstelle): {ok2} von {n2} Stationen')
        except Exception as e:
            print(f'Wetterring (Export-Schnittstelle): nicht möglich ({e.__class__.__name__}: {str(e)[:120]})')
    if a.nur in (None, 'smn'):
        ok, n = pull_smn(a.out, a.smn_url)
        print(f'MeteoSchweiz: {ok} von {n} Dateien')
        fails += ok == 0
    sys.exit(1 if fails else 0)


if __name__ == '__main__':
    main()
