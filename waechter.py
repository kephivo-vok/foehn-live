"""
waechter.py – prüft stündlich, ob die Föhn-Seite frische Daten hat, und greift bei Bedarf ein.

1. Prüfungen (Alter in Minuten):
   - Ablauf «Messdaten und Seite» (daten.yml): letzter erfolgreicher Lauf
   - Ablauf «Modell ICON-CH1» (modell.yml): letzter erfolgreicher Lauf und Modelllauf auf der Seite
   - Ablauf «Föhnstatistik» (statistik.yml): letzter erfolgreicher Lauf
   - Seite: neueste MeteoSchweiz-Messung (Vaduz), neueste Wetterring-Messung, Stand des Zeitraffer-Verlaufs
2. Eingreifen: Ist ein Ablauf überfällig, wird er neu gestartet.
3. Melden: Bleibt ein Problem länger bestehen, wird auf GitHub eine Meldung («Issue») eröffnet bzw.
   aktualisiert; GitHub schickt dazu eine E-Mail. Ist alles wieder in Ordnung, wird die Meldung geschlossen.

4. Datenqualität: Auffälligkeiten der Plausibilitätsprüfung (plausi.json), die länger als eine Stunde bestehen,
   und neue Grenzwert-Vorschläge nach abgeschlossenen Föhnfällen (grenzwerte.json) als eigene Meldungen.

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
API = 'https://api.github.com/repos/' + REPO
TITEL = 'Wächter: Föhn-Seite braucht Aufmerksamkeit'
LABEL = 'waechter'

# name: (Workflow-Datei, neu starten ab Minuten, melden ab Minuten, Eingaben beim Neustart)
ABLAEUFE = {
    'Messdaten und Seite': ('daten.yml', 30, 120, None),
    'Modell ICON-CH1': ('modell.yml', 270, 420, None),
    'Föhnstatistik': ('statistik.yml', 30 * 60, 50 * 60, None),
}
# Seite: (Pfad, melden ab Minuten, Beschreibung)
SEITE_MAX = {
    'smn': 120,        # MeteoSchweiz liefert 10–30 min verzögert
    'wr': 120,         # alle Wetterring-Stationen gleichzeitig still → vermutlich Abrufproblem
    'modell': 9 * 60,  # Modell läuft alle 3 h und braucht rund 1 h
    'verlauf': 60,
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


def plausi_melden(stand):
    """Auffälligkeiten der Plausibilitätsprüfung, die länger als eine Stunde bestehen, als Meldung führen."""
    TIT, LAB = 'Plausibilität: Messwerte einer Station prüfen', 'plausi'
    p = anfrage(SEITE + 'plausi.json?w=%d' % int(jetzt()))
    befunde = []
    for sid, st in (p.get('stationen') or {}).items():
        for b in st.get('befunde', []):
            if b.get('schwere') == 'warn' and jetzt() - iso(b['seit'].replace('Z', ':00')) >= 3600:
                befunde.append((f"{st['name']} – {b['art']}", f"**{st['name']}** ({st['netz']}): {b['text']}"))
    offen = offene(LAB)
    if befunde:
        schluessel = sorted(k for k, _ in befunde)
        text = ('Die Plausibilitätsprüfung der Föhn-Seite meldet seit mindestens einer Stunde (Stand ' + stand + '):\n\n'
                + '\n'.join('- ' + t for _, t in befunde)
                + '\n\nDetails auf der Seite unter «Einzelstationen › Datenqualität und Grenzwerte». '
                + 'Diese Meldung wird automatisch geschlossen, sobald die Werte wieder plausibel sind.\n\n<!-- ' + '|'.join(schluessel) + ' -->')
        if offen:
            alt = re.search(r'<!-- (.*) -->', offen.get('body') or '')
            anfrage(f"{API}/issues/{offen['number']}", 'PATCH', {'body': text})
            if not alt or alt.group(1) != '|'.join(schluessel):   # neue Auffälligkeit: Kommentar, damit GitHub eine E-Mail schickt
                anfrage(f"{API}/issues/{offen['number']}/comments", 'POST', {'body': 'Neuer Stand:\n\n' + '\n'.join('- ' + t for _, t in befunde)})
        else:
            etikett(LAB, 'fbca04', 'Plausibilitätsprüfung der Stationen')
            anfrage(f'{API}/issues', 'POST', {'title': TIT, 'body': text, 'labels': [LAB]})
        print('Plausibilität:', len(befunde), 'Auffälligkeiten gemeldet')
    elif offen:
        anfrage(f"{API}/issues/{offen['number']}/comments", 'POST', {'body': f'Am {stand} sind alle Stationen wieder plausibel. Meldung geschlossen.'})
        anfrage(f"{API}/issues/{offen['number']}", 'PATCH', {'state': 'closed'})
        print('Plausibilität: Meldung geschlossen')


def grenzwerte_melden():
    """Neue Grenzwert-Vorschläge abgeschlossener Föhnfälle als Kommentar in einer offenen Meldung."""
    TIT, LAB = 'Grenzwerte: Vorschläge nach Föhnfällen', 'grenzwerte'
    g = anfrage(SEITE + 'grenzwerte.json?w=%d' % int(jetzt()))
    neu = [b for b in g.get('berichte', []) if not b.get('vorlaeufig') and any(s.get('vorschlaege') for s in b.get('wetterring', []))]
    if not neu:
        return
    offen = offene(LAB)
    gesehen = (offen.get('body') or '') if offen else ''
    if offen:
        for c in anfrage(f"{API}/issues/{offen['number']}/comments?per_page=100") or []:
            gesehen += c.get('body') or ''
    for b in reversed(neu):
        if b['id'] in gesehen:
            continue
        zeilen = [f"- **{s['name']}**: " + ' '.join(v['text'] for v in s['vorschlaege']) for s in b['wetterring'] if s.get('vorschlaege')]
        text = (f"Föhnfall {b['id']} (Beginn UTC) bis {b.get('ende')}:\n\n" + '\n'.join(zeilen)
                + '\n\nDie Vorschläge werden nicht automatisch übernommen. Bestätigen sie sich über mehrere Fälle, '
                + 'können die Grenzwerte angepasst werden. Übersicht auf der Seite unter «Einzelstationen › Datenqualität und Grenzwerte».')
        if offen:
            anfrage(f"{API}/issues/{offen['number']}/comments", 'POST', {'body': text})
        else:
            etikett(LAB, '1d76db', 'Grenzwert-Vorschläge nach Föhnfällen')
            offen = anfrage(f'{API}/issues', 'POST', {'title': TIT, 'body': text, 'labels': [LAB]})
        gesehen += b['id']
        print('Grenzwert-Vorschläge gemeldet für Fall', b['id'])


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
        elif fehl >= 3:
            probleme.append(f'«{name}»: {fehl} Fehlschläge am Stück (zuletzt erfolgreich vor {m} min)')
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
    for name, f in (('Plausibilität', lambda: plausi_melden(stand)), ('Grenzwerte', grenzwerte_melden)):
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
    if probleme:
        text = ('Der Wächter hat am ' + stand + ' Probleme gefunden, die sich nicht von selbst gelöst haben:\n\n'
                + '\n'.join('- ' + p for p in probleme)
                + ('\n\nAutomatisch versucht:\n' + '\n'.join('- ' + a for a in aktionen) if aktionen else '')
                + '\n\nÜbersicht:\n' + '\n'.join('- ' + i for i in info)
                + '\n\nDiese Meldung wird automatisch geschlossen, sobald wieder alles läuft.')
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
    return 0


if __name__ == '__main__':
    sys.exit(main())
