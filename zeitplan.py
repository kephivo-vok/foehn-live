"""zeitplan.py – Modell-Workflows pünktlich anstossen.

GitHub führt die eigenen Zeitpläne (cron) der Workflows oft 30–60 Minuten zu spät aus. Der Workflow
«Messdaten und Seite» läuft dagegen pünktlich alle 5 Minuten, weil ihn der Cloudflare-Worker anstösst.
Bei jedem dieser Läufe prüft dieses Skript, ob ein Modell-Workflow fällig ist, und startet ihn dann über
die GitHub-Schnittstelle (workflow_dispatch). Die eigenen Zeitpläne der Modell-Workflows bleiben als
Rückfallebene bestehen; ein doppelter Start kostet nur wenige Minuten, weil ein schon verarbeiteter Lauf
übersprungen wird.

Fällig ist ein Workflow, wenn ein Zeitpunkt seines Plans höchstens 50 Minuten zurückliegt und seither
kein Lauf dieses Workflows gestartet wurde (egal ob von Hand, per Zeitplan oder von hier) und keiner mehr läuft.

Neuer Versuch nach Störung: Endete der letzte Lauf eines Modell-Workflows mit dem Schritt «MeteoSchweiz nicht
erreichbar – neuer Versuch folgt» (der Server von MeteoSchweiz lieferte nicht), startet dieses Skript den Workflow
20 Minuten danach erneut, unabhängig vom Plan, und wiederholt das, bis ein Lauf ohne Störung durchkommt.

Nur Python-Standardbibliothek. Braucht GITHUB_TOKEN (Recht actions: write) und GITHUB_REPOSITORY.
"""
import datetime as dt
import json
import os
import sys
import urllib.request

# Workflow -> (Stunden UTC, Minute): ICON-CH1 alle 3 Stunden um xx:10 (Lauf 00 UTC ist gegen 02 UTC fertig)
# und zur Sicherheit um xx:40 nochmals; ICON-CH2 alle 3 Stunden um xx:40 (neue Läufe alle 6 Stunden).
PLAN = {
    'modell.yml': [(range(2, 24, 3), 10), (range(2, 24, 3), 40)],
    'modell-ch2.yml': [(range(0, 24, 3), 40)],
}
FENSTER = dt.timedelta(minutes=50)
NEUVERSUCH = dt.timedelta(minutes=20)
STOERUNG_SCHRITT = 'MeteoSchweiz nicht erreichbar'


def api(path, token, data=None):
    req = urllib.request.Request('https://api.github.com' + path, method='POST' if data is not None else 'GET',
                                 data=json.dumps(data).encode() if data is not None else None,
                                 headers={'Authorization': f'Bearer {token}', 'Accept': 'application/vnd.github+json',
                                          'User-Agent': 'foehn-live-zeitplan'})
    with urllib.request.urlopen(req, timeout=20) as r:
        body = r.read()
        return json.loads(body) if body else {}


def letzter_termin(plan, jetzt):
    """Jüngster geplanter Zeitpunkt <= jetzt (heute oder gestern)."""
    best = None
    for tage in (0, 1):
        tag = (jetzt - dt.timedelta(days=tage)).date()
        for stunden, minute in plan:
            for h in stunden:
                t = dt.datetime(tag.year, tag.month, tag.day, h, minute, tzinfo=dt.timezone.utc)
                if t <= jetzt and (best is None or t > best):
                    best = t
    return best


def zeit(x):
    return dt.datetime.fromisoformat(x.replace('Z', '+00:00'))


def neuer_versuch(wf, repo, token, jetzt):
    """Letzter Lauf endete wegen einer Störung bei MeteoSchweiz: nach 20 Minuten erneut starten."""
    runs = api(f'/repos/{repo}/actions/workflows/{wf}/runs?per_page=3', token).get('workflow_runs', [])
    if not runs:
        return False
    r = runs[0]                                   # neuester Lauf
    if r.get('status') != 'completed' or r.get('conclusion') != 'success':
        return False                              # läuft noch, oder echter Fehler (der meldet sich per Mail)
    ende = zeit(r.get('updated_at') or r['created_at'])
    if jetzt - ende < NEUVERSUCH:
        return False
    jobs = api(f'/repos/{repo}/actions/runs/{r["id"]}/jobs', token).get('jobs', [])
    gestoert = any(st.get('name', '').startswith(STOERUNG_SCHRITT) and st.get('conclusion') == 'success'
                   for j in jobs for st in j.get('steps', []))
    if not gestoert:
        return False
    api(f'/repos/{repo}/actions/workflows/{wf}/dispatches', token, {'ref': 'main'})
    print(f'{wf}: letzter Lauf {ende:%H:%M} UTC ohne Daten (MeteoSchweiz gestört) – neuer Versuch gestartet.')
    return True


def main():
    token, repo = os.environ.get('GITHUB_TOKEN'), os.environ.get('GITHUB_REPOSITORY')
    if not token or not repo:
        print('Kein GITHUB_TOKEN/GITHUB_REPOSITORY – nichts zu tun.')
        return 0
    jetzt = dt.datetime.now(dt.timezone.utc)
    for wf in PLAN:
        try:
            neuer_versuch(wf, repo, token, jetzt)
        except Exception as e:          # Fehler hier dürfen die Seite nie aufhalten
            print(f'{wf}: Prüfung auf Störung nicht möglich ({e.__class__.__name__}).', file=sys.stderr)
    for wf, plan in PLAN.items():
        t = letzter_termin(plan, jetzt)
        if t is None or jetzt - t > FENSTER:
            continue
        try:
            runs = api(f'/repos/{repo}/actions/workflows/{wf}/runs?per_page=5', token).get('workflow_runs', [])
            seit = [r for r in runs if dt.datetime.fromisoformat(r['created_at'].replace('Z', '+00:00')) >= t]
            laeuft = [r for r in runs if r.get('status') in ('queued', 'in_progress', 'waiting', 'pending', 'requested')]
            if seit or laeuft:                # schon gestartet oder ein Lauf ist noch unterwegs
                continue
            api(f'/repos/{repo}/actions/workflows/{wf}/dispatches', token, {'ref': 'main'})
            print(f'{wf}: fällig seit {t:%H:%M} UTC – gestartet ({(jetzt - t).seconds // 60} min danach).')
        except Exception as e:          # Fehler hier dürfen die Seite nie aufhalten
            print(f'{wf}: Start nicht möglich ({e.__class__.__name__}).', file=sys.stderr)
    return 0


if __name__ == '__main__':
    sys.exit(main())
