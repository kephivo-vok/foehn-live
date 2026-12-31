"""
waechter.py – prüft alle 15 Minuten, ob die Föhn-Seite frische Daten hat, und greift bei Bedarf ein.

1. Prüfungen (Alter in Minuten):
   - Ablauf «Messdaten und Seite» (daten.yml): letzter erfolgreicher Lauf
   - Ablauf «Modell ICON-CH1» (modell.yml): letzter erfolgreicher Lauf und Modelllauf auf der Seite
   - Ablauf «Föhnstatistik» (statistik.yml): letzter erfolgreicher Lauf
   - Seite: neueste MeteoSchweiz-Messung (Vaduz), neueste Wetterring-Messung, Stand des Zeitraffer-Verlaufs
2. Eingreifen: Ist ein Ablauf überfällig, wird er neu gestartet.
3. Melden: Bleibt ein Problem länger bestehen, wird auf GitHub eine Meldung («Issue») eröffnet bzw.
   aktualisiert; GitHub schickt dazu eine E-Mail. Ist alles wieder in Ordnung, wird die Meldung geschlossen.
   Zusätzlich per ntfy (Thema im Geheimnis NTFY_TOPIC, Wunsch vom 31.12.2026): eine Meldung, sobald eine Störung beginnt
   oder eine neue dazukommt, und eine, wenn wieder alles läuft. Solange sie unverändert anhält, kommt nichts Neues.

4. Föhnfälle: Nach jedem abgeschlossenen Föhnfall eine kurze Zusammenfassung (Grenzwert-Kontrolle aus grenzwerte.json,
   Datenqualität aus plausi.json) als Kommentar in der Meldung «Föhnfälle: Zusammenfassung …». Umgesetzt wird nichts.

Läuft in GitHub Actions mit GITHUB_TOKEN (Rechte: actions write, issues write). Nur Python-Standardbibliothek.
"""
import calendar
import datetime as dt
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request

REPO = os.environ.get('GITHUB_REPOSITORY', 'kephivo-vok/foehn-live')
SEITE = os.environ.get('SEITE', 'https://kephivo-vok.github.io/foehn-live/')
TOKEN = os.environ.get('GITHUB_TOKEN', '')
NTFY = os.environ.get('NTFY_TOPIC', '').strip()
API = 'https://api.github.com/repos/' + REPO
TITEL = 'Wächter: Föhn-Seite braucht Aufmerksamkeit'
LABEL = 'waechter'

# name: (Workflow-Datei, neu starten ab Minuten, melden ab Minuten, Eingaben beim Neustart)
# Fehlschläge am Stück, ab denen gemeldet wird (häufige Abläufe vertragen einen einzelnen Ausrutscher)
ABLAEUFE = {
    'Messdaten und Seite': ('daten.yml', 25, 35, None),
    'Modell ICON-CH1': ('modell.yml', 270, 420, None),
    'Modell ICON-CH2': ('modell-ch2.yml', 270, 420, None),
    'Föhnstatistik': ('statistik.yml', 30 * 60, 50 * 60, None),
}
FEHL_AB = {'daten.yml': 2, 'modell.yml': 1, 'modell-ch2.yml': 1, 'statistik.yml': 1}
# Seite: (Pfad, melden ab Minuten, Beschreibung)
SEITE_MAX = {
    'smn': 50,         # MeteoSchweiz liefert 10–30 min verzögert
    'wr': 30,          # alle Wetterring-Stationen gleichzeitig still → vermutlich Abrufproblem
    'modell': 9 * 60,  # Modell läuft alle 3 h und braucht rund 1 h
    'verlauf': 40,
}
WR = ['balzers-oksaboda', 'balzers-maels', 'triesen-langgasse', 'triesenberg', 'vaduz-landes-gymn',
      'mauren', 'gamprin', 'ruggell', 'schellenberg']


def jetzt():
    return time.time()


def anfrage(url, methode='GET', daten=None, json_antwort=True, timeout=30):
    kopf = {'User-Agent': 'foehn-live-waechter', 'Accept': 'application/vnd.github+json'}
    if url.startswith('https://api.github.com') and TOKEN:
        kopf['Authorization'] = 'Bearer ' + TOKEN
    body = json.dumps(daten).encode() if daten is not None else None
    if body:
        kopf['Content-Type'] = 'application/json'
    req = urllib.request.Request(url, data=body, method=methode, headers=kopf)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read()
    if not json_antwort:
        return raw.decode('utf-8', 'replace')
    return json.loads(raw) if raw else None


def iso(s):
    return calendar.timegm(time.strptime(s[:19], '%Y-%m-%dT%H:%M:%S'))


def minuten(t):
    return None if t is None else round((jetzt() - t) / 60)


def letzter_erfolg(datei):
    """Zeitpunkt des letzten erfolgreichen Laufs, ob gerade einer läuft, Anzahl Fehlschläge am Stück"""
    j = anfrage(f'{API}/actions/workflows/{datei}/runs?per_page=20')
    erfolg, laeuft, fehl = None, False, 0
    for r in j.get('workflow_runs', []):
        if r['status'] in ('queued', 'in_progress', 'waiting', 'pending', 'requested'):
            laeuft = True
            continue
        if r['conclusion'] == 'success':
            erfolg = iso(r['updated_at'])
            break
        if r['conclusion'] in ('failure', 'timed_out', 'startup_failure'):
            fehl += 1
    return erfolg, laeuft, fehl


def neu_starten(datei, eingaben=None):
    d = {'ref': 'main'}
    if eingaben:
        d['inputs'] = eingaben
    anfrage(f'{API}/actions/workflows/{datei}/dispatches', 'POST', d, json_antwort=False)


def letzte_zeile_t(text):
    """Neuester Zeitpunkt «TT.MM.JJJJ HH:MM» in einer CSV-Datei (UTC)"""
    best = None
    for m in re.finditer(r';(\d\d)\.(\d\d)\.(\d{4}) (\d\d):(\d\d);', text):
        t = calendar.timegm((int(m[3]), int(m[2]), int(m[1]), int(m[4]), int(m[5]), 0))
        best = t if best is None or t > best else best
    return best


def seite_pruefen():
    """Alter der Daten auf der veröffentlichten Seite (Minuten) und Hinweise"""
    alter, fehler = {}, {}
    q = '?w=%d' % int(jetzt())
    try:
        alter['smn'] = minuten(letzte_zeile_t(anfrage(SEITE + 'smn-data/vad/ogd-smn_vad_t_now.csv' + q, json_antwort=False)))
    except Exception as e:
        fehler['smn'] = str(e)
    neu = None
    for sid in WR:
        try:
            t = letzte_zeile_t(anfrage(SEITE + f'wetterring-data/{sid}.csv' + q, json_antwort=False))
            if t and (neu is None or t > neu):
                neu = t
        except Exception:
            pass
    alter['wr'] = minuten(neu)
    try:
        s = anfrage(SEITE + 'foehn-section.json' + q)
        alter['modell'] = minuten(iso(s['ref_time'].replace('Z', ':00')) if len(s['ref_time']) == 17 else iso(s['ref_time']))
    except Exception as e:
        fehler['modell'] = str(e)
    try:
        v = anfrage(SEITE + 'verlauf/index.json' + q)
        alter['verlauf'] = minuten(v.get('stand'))
    except Exception as e:
        fehler['verlauf'] = str(e)
    return alter, fehler


def ntfy(titel, text, prio=3, tags=('warning',), click=None):
    """Kurzmeldung aufs Handy; ohne NTFY_TOPIC nur protokolliert. Fehler halten den Wächter nie auf."""
    if not NTFY:
        print('(ohne NTFY_TOPIC, nicht gesendet):', titel, '–', text)
        return
    body = json.dumps({'topic': NTFY, 'title': titel, 'message': text[:1500], 'priority': prio, 'tags': list(tags),
                       'click': click or SEITE}).encode('utf-8')
    try:
        with urllib.request.urlopen(urllib.request.Request('https://ntfy.sh/', data=body, headers={'Content-Type': 'application/json'}), timeout=20):
            pass
        print('ntfy gesendet:', titel)
    except Exception as e:
        print('ntfy nicht erreichbar:', e)


def schluessel(p):
    """Art eines Problems ohne Zahlen (damit «35 min» und «50 min» als dieselbe Störung gelten)"""
    return re.sub(r'[\d,.]+', '#', p.split(' (')[0])[:60]


def meldung_suchen():
    j = anfrage(f'{API}/issues?state=open&labels={LABEL}&per_page=10')
    return j[0] if j else None


def etikett(name, farbe, text):
    try:
        anfrage(f'{API}/labels', 'POST', {'name': name, 'color': farbe, 'description': text})
    except urllib.error.HTTPError:
        pass


def offene(label):
    j = anfrage(f'{API}/issues?state=open&labels={label}&per_page=10')
    return j[0] if j else None


try:
    from zoneinfo import ZoneInfo
    TZ = ZoneInfo('Europe/Vaduz')
except Exception:
    TZ = dt.timezone(dt.timedelta(hours=1))


def lokal(s, fmt='%a %d.%m. %H:%M'):
    """ISO-Zeit (UTC, «…Z») in Ortszeit, deutsche Wochentage"""
    t = dt.datetime.strptime(s[:16], '%Y-%m-%dT%H:%M').replace(tzinfo=dt.timezone.utc).astimezone(TZ)
    tage = {'Mon': 'Mo', 'Tue': 'Di', 'Wed': 'Mi', 'Thu': 'Do', 'Fri': 'Fr', 'Sat': 'Sa', 'Sun': 'So'}
    out = t.strftime(fmt)
    for en, de in tage.items():
        out = out.replace(en, de)
    return out


def de(x):
    return ('%.1f' % x).replace('.', ',')


def zusammenfassung(b, plausi):
    """Kurze Zusammenfassung eines abgeschlossenen Föhnfalls (Grenzwerte und Datenqualität)"""
    dauer = ''
    if b.get('ende'):
        h = (dt.datetime.strptime(b['ende'][:16], '%Y-%m-%dT%H:%M') - dt.datetime.strptime(b['beginn'][:16], '%Y-%m-%dT%H:%M')).total_seconds() / 3600
        dauer = f' ({de(h)} h)'
    art = 'Verdachtsfall' if b.get('verdacht') else 'Föhnfall'
    z = [f"**{art} {lokal(b['beginn'])} bis {lokal(b['ende'], '%H:%M') if b.get('ende') else '?'} Uhr{dauer}**"]
    if b.get('ohne_suedueberdruck_h'):
        z.append(f"Föhn ohne Südüberdruck (Lugano – Zürich höchstens 0 hPa): {de(b['ohne_suedueberdruck_h'])} h"
                 + (' – mehr als die Hälfte der Föhnzeit, deshalb Verdachtsfall (nicht in der Liste der Föhnfälle). Bitte prüfen, ob es Föhn war.' if b.get('verdacht') else ''))
    z += ['', '**Grenzwerte Wetterring**']
    for s in b.get('wetterring', []):
        if s.get('hinweis'):
            if 'Keine Grenzwerte' not in s['hinweis'] and 'Keine Messwerte' not in s['hinweis']:
                z.append(f"- {s['name']}: {s['hinweis']}")
            continue
        if s.get('vorschlaege'):
            z.append(f"- {s['name']}: {s['erkannt_pct']} % erkannt – " + ' '.join(v['text'] for v in s['vorschlaege']))
        else:
            z.append(f"- {s['name']}: {s['erkannt_pct']} % erkannt ({de(s['foehnzeit_h'])} h Föhnzeit)" + (' – passt' if s.get('bewertung') == 'passt' else ''))
        if s.get('ausserhalb_h'):
            z[-1] += f", Föhn ausserhalb von Föhnfällen {de(s['ausserhalb_h'])} h"
    stillen = [s['name'] for s in b.get('wetterring', []) if (s.get('hinweis') or '').startswith('Keine Messwerte')]
    if stillen:
        z.append('- ohne Messwerte: ' + ', '.join(stillen))
    ms = b.get('meteoschweiz') or []
    if ms:
        z += ['', '**MeteoSchweiz (eigene Berechnung gegenüber offiziellem Index)**',
              '- ' + ', '.join(f"{s['name']} {s['gleich_pct']} %" for s in ms)]
    bef = [(st['name'], x) for st in (plausi.get('stationen') or {}).values() for x in st.get('befunde', [])]
    z += ['', '**Datenqualität (Stand jetzt)**']
    z += [f"- {n}: {x['text']}" for n, x in bef] or ['- keine Auffälligkeiten']
    z += ['', 'Es wurde nichts geändert. Sag mir im Chat, wenn ich einen Vorschlag übernehmen soll.']
    return '\n'.join(z)


def faelle_melden():
    """Nach jedem abgeschlossenen Föhnfall eine kurze Zusammenfassung als Kommentar (GitHub schickt eine E-Mail)."""
    TIT, LAB = 'Föhnfälle: Zusammenfassung Datenqualität und Grenzwerte', 'grenzwerte'
    q = '?w=%d' % int(jetzt())
    g = anfrage(SEITE + 'grenzwerte.json' + q)
    try:
        plausi = anfrage(SEITE + 'plausi.json' + q)
    except Exception:
        plausi = {}
    fertig = [b for b in g.get('berichte', []) if not b.get('vorlaeufig')]
    if not fertig:
        return
    offen = offene(LAB)
    gesehen = (offen.get('body') or '') if offen else ''
    if offen:
        if offen.get('title') != TIT:
            anfrage(f"{API}/issues/{offen['number']}", 'PATCH', {'title': TIT})
        for c in anfrage(f"{API}/issues/{offen['number']}/comments?per_page=100") or []:
            gesehen += c.get('body') or ''
    for b in reversed(fertig):
        if b['id'] in gesehen:
            continue
        text = zusammenfassung(b, plausi) + f"\n\n<!-- {b['id']} -->"
        if offen:
            anfrage(f"{API}/issues/{offen['number']}/comments", 'POST', {'body': text})
        else:
            etikett(LAB, '1d76db', 'Zusammenfassung nach Föhnfällen')
            offen = anfrage(f'{API}/issues', 'POST', {'title': TIT, 'body': text, 'labels': [LAB]})
        gesehen += b['id']
        print('Zusammenfassung gesendet für Fall', b['id'])


def main():
    probleme, aktionen, info = [], [], []
    # 1. Abläufe
    for name, (datei, neu_ab, melden_ab, eingaben) in ABLAEUFE.items():
        try:
            erfolg, laeuft, fehl = letzter_erfolg(datei)
        except Exception as e:
            probleme.append(f'Abläufe von GitHub nicht abrufbar ({datei}): {e}')
            continue
        m = minuten(erfolg)
        info.append(f'{name}: letzter Erfolg vor {m} min' + (', läuft gerade' if laeuft else '') + (f', {fehl} Fehlschläge am Stück' if fehl else ''))
        if m is None or m >= neu_ab:
            if not laeuft:
                try:
                    neu_starten(datei, eingaben)
                    aktionen.append(f'«{name}» neu gestartet (letzter Erfolg vor {m} min)')
                except Exception as e:
                    probleme.append(f'«{name}» konnte nicht neu gestartet werden: {e}')
            if m is None or m >= melden_ab:
                probleme.append(f'«{name}»: letzter erfolgreicher Lauf vor {m} min' + (f', {fehl} Fehlschläge am Stück' if fehl else ''))
        elif fehl >= FEHL_AB.get(datei, 3):
            probleme.append(f'«{name}»: {fehl} Fehlschläge am Stück (zuletzt erfolgreich vor {m} min)' if fehl > 1
                            else f'«{name}»: letzter Lauf fehlgeschlagen (zuletzt erfolgreich vor {m} min)')
    # 2. Seite
    alter, fehler = seite_pruefen()
    namen = {'smn': 'MeteoSchweiz-Messung Vaduz', 'wr': 'neueste Wetterring-Messung', 'modell': 'Modelllauf auf der Seite',
             'verlauf': 'Zeitraffer-Verlauf'}
    for k, grenze in SEITE_MAX.items():
        if k in fehler:
            probleme.append(f'{namen[k]}: nicht abrufbar ({fehler[k]})')
        elif alter.get(k) is None:
            probleme.append(f'{namen[k]}: keine Daten gefunden')
        else:
            info.append(f'{namen[k]}: {alter[k]} min alt')
            if alter[k] > grenze:
                probleme.append(f'{namen[k]}: {alter[k]} min alt (Grenze {grenze} min)')

    stand = dt.datetime.now(dt.timezone.utc).strftime('%d.%m.%Y %H:%M UTC')
    for name, f in (('Zusammenfassung Föhnfälle', faelle_melden),):
        try:
            f()
        except Exception as e:   # Zusatzmeldungen dürfen den Wächter nie aufhalten
            print(f'{name}: Meldung nicht möglich: {e}')
    print('\n'.join(info + [''] + ['Eingriff: ' + a for a in aktionen] + ['Problem: ' + p for p in probleme]) or 'alles in Ordnung')
    # 3. Meldung auf GitHub
    try:
        offen = meldung_suchen()
    except Exception as e:
        print('Meldungen nicht abrufbar:', e)
        return 1 if probleme else 0
    keys = sorted({schluessel(p) for p in probleme})
    marke = '<!-- probleme: ' + ' | '.join(keys).replace('--', '-') + ' -->'
    if probleme:
        alt = set()
        if offen:
            m = re.search(r'<!-- probleme: (.*?) -->', offen.get('body') or '')
            alt = set(x.strip() for x in m.group(1).split(' | ')) if m else set()
        neu = [p for p in probleme if schluessel(p) not in alt]
        if neu:   # Handy: nur bei Beginn einer Störung oder wenn eine neue dazukommt
            ntfy('Föhn live: Störung' if not offen else 'Föhn live: weitere Störung',
                 '\n'.join('• ' + p for p in neu) + (('\nAutomatisch versucht: ' + '; '.join(aktionen)) if aktionen else ''),
                 prio=4, tags=('warning',), click=offen['html_url'] if offen else None)
        text = ('Der Wächter hat am ' + stand + ' Probleme gefunden, die sich nicht von selbst gelöst haben:\n\n'
                + '\n'.join('- ' + p for p in probleme)
                + ('\n\nAutomatisch versucht:\n' + '\n'.join('- ' + a for a in aktionen) if aktionen else '')
                + '\n\nÜbersicht:\n' + '\n'.join('- ' + i for i in info)
                + '\n\nDiese Meldung wird automatisch geschlossen, sobald wieder alles läuft.\n' + marke)
        if offen:
            anfrage(f"{API}/issues/{offen['number']}", 'PATCH', {'body': text})   # still aktualisieren, keine neue E-Mail
            print('Meldung aktualisiert:', offen['html_url'])
        else:
            try:   # Etikett anlegen, falls es noch fehlt
                anfrage(f'{API}/labels', 'POST', {'name': LABEL, 'color': 'b60205', 'description': 'Meldung des Wächters'})
            except urllib.error.HTTPError:
                pass
            n = anfrage(f'{API}/issues', 'POST', {'title': TITEL, 'body': text, 'labels': [LABEL]})
            print('Meldung eröffnet:', n['html_url'])
    elif offen:
        anfrage(f"{API}/issues/{offen['number']}/comments", 'POST', {'body': f'Am {stand} läuft wieder alles. Meldung geschlossen.'})
        anfrage(f"{API}/issues/{offen['number']}", 'PATCH', {'state': 'closed'})
        print('Meldung geschlossen')
        ntfy('Föhn live: läuft wieder', f'Seit {lokal(dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M"), "%H:%M")} Uhr sind alle Daten wieder aktuell.',
             prio=2, tags=('white_check_mark',))
    return 0


if __name__ == '__main__':
    sys.exit(main())
