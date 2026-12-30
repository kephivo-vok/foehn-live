"""Lädt die Live-Seite in Chromium (Desktop und Handy), sammelt Konsolenfehler, fehlgeschlagene Abrufe und Texte."""
import json, sys, time
from playwright.sync_api import sync_playwright
URL = 'https://kephivo-vok.github.io/foehn-live/?pruefung=' + str(int(time.time()))
for name, vp in (('Desktop', {'width': 1280, 'height': 900}), ('Handy', {'width': 390, 'height': 844})):
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page(viewport=vp)
        msgs, fails = [], []
        pg.on('console', lambda m: msgs.append(f'{m.type}: {m.text}') if m.type in ('error', 'warning') else None)
        pg.on('pageerror', lambda e: msgs.append(f'pageerror: {e}'))
        pg.on('requestfailed', lambda r: fails.append(f'{r.url[:120]} {r.failure}'))
        pg.on('response', lambda r: fails.append(f'HTTP {r.status} {r.url[:120]}') if r.status >= 400 else None)
        t0 = time.time(); pg.goto(URL, wait_until='domcontentloaded')
        pg.wait_for_selector('text=Letzte Meldung', timeout=60000); t1 = time.time() - t0
        pg.wait_for_timeout(15000)
        print(f'===== {name}: erste Werte nach {t1:.1f} s')
        print('Konsole:', *msgs[:40], sep='\n  ')
        print('Abrufe:', *fails[:40], sep='\n  ')
        # horizontale Überläufe (Handy)
        ov = pg.evaluate("""() => [...document.querySelectorAll('body *')].filter(e => e.getBoundingClientRect().right > innerWidth + 2 && getComputedStyle(e).position !== 'fixed').slice(0, 15).map(e => e.tagName + '.' + (e.className && e.className.baseVal === undefined ? e.className : '') + ' ' + Math.round(e.getBoundingClientRect().right))""")
        print('Breiter als der Bildschirm:', *ov, sep='\n  ')
        if name == 'Desktop':
            txt = pg.inner_text('main') if pg.query_selector('main') else pg.inner_text('body')
            open('seitentext.txt', 'w').write(txt)
            print('Text gespeichert:', len(txt), 'Zeichen')
        b.close()
