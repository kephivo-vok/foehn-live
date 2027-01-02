#!/usr/bin/env python3
"""Von Hand gesetzten Föhnbeginn und Föhnende aus einem GitHub-Issue übernehmen (Seite pruefen.html).

Das Issue enthält einen JSON-Block:
  {"fall": "2026-12-30T14:50Z", "geprueft": "...", "stationen": {"VAD": {"beginn": "...Z", "ende": "...Z"},
   "RAG": {"beginn": "...Z", "ende": "...Z", "phasen": [{"beginn": "...Z", "ende": "...Z"}, ...]},
   "GUT": {"kein_foehn": true}}, "bemerkung": "..."}
Bei mehreren Föhnphasen an einer Station stehen sie unter «phasen», «beginn»/«ende» sind dann erster Beginn und letztes Ende.
Er wird in faelle/handeinstufung.json unter der Fall-ID gespeichert (eine neuere Einstufung desselben Falls ersetzt
die ältere). Diese Datei dient später dem Vergleich mit der automatischen Einstufung (Grenzwerte, Föhnindex).

Aufruf: ISSUE_BODY=... python3 werkzeuge/handeinstufung.py faelle/handeinstufung.json
"""
import json
import os
import re
import sys

ZEIT = re.compile(r'^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}Z$')


def pruefen(d):
    if not isinstance(d, dict) or not ZEIT.match(str(d.get('fall', ''))) or not isinstance(d.get('stationen'), dict):
        raise ValueError('kein gültiger Eintrag (fall/stationen fehlen)')
    st = {}
    for sid, w in d['stationen'].items():
        if not re.match(r'^[A-Za-z0-9-]{2,40}$', sid) or not isinstance(w, dict):
            continue
        e = {}
        if w.get('kein_foehn'):
            e['kein_foehn'] = True
        for k in ('beginn', 'ende'):
            if w.get(k) and ZEIT.match(str(w[k])):
                e[k] = w[k]
        # mehrere Föhnphasen an einer Station (seit 2.1.2027): [{"beginn": ..., "ende": ...}, ...]
        ph = [{k: p[k] for k in ('beginn', 'ende') if p.get(k) and ZEIT.match(str(p[k]))}
              for p in (w.get('phasen') or []) if isinstance(p, dict)]
        ph = [p for p in ph if p.get('beginn')][:20]
        if len(ph) > 1:
            e['phasen'] = ph
            e.setdefault('beginn', ph[0]['beginn'])
            if ph[-1].get('ende'):
                e.setdefault('ende', ph[-1]['ende'])
        if w.get('automatik'):
            e['automatik'] = True
        if e:
            st[sid] = e
    if not st:
        raise ValueError('keine Station gesetzt')
    out = {'geprueft': str(d.get('geprueft', ''))[:17], 'stationen': st}
    if d.get('bemerkung'):
        out['bemerkung'] = str(d['bemerkung'])[:2000]
    return d['fall'], out


def main():
    pfad = sys.argv[1]
    body = os.environ.get('ISSUE_BODY', '')
    m = re.search(r'```json\s*(\{.*?\})\s*```', body, re.S) or re.search(r'(\{.*\})', body, re.S)
    if not m:
        print('Kein JSON im Issue gefunden.'); return 1
    fall, eintrag = pruefen(json.loads(m.group(1)))
    try:
        alle = json.load(open(pfad, encoding='utf-8'))
    except (OSError, ValueError):
        alle = {}
    alle[fall] = eintrag
    with open(pfad, 'w', encoding='utf-8') as f:
        json.dump(dict(sorted(alle.items(), reverse=True)), f, ensure_ascii=False, indent=1)
        f.write('\n')
    print(f'Fall {fall}: {len(eintrag["stationen"])} Stationen übernommen.')
    return 0


if __name__ == '__main__':
    sys.exit(main())
