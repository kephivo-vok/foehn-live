# Föhn live – Rheintal (Testbetrieb auf GitHub)

Diese Ablage betreibt die Föhn-Seite von wetterring.li zum Testen auf GitHub, ohne eigenen Server:

- **alle 10 Minuten** holt `foehn_update.py` die Wetterring-Stationen (Meteobridge) und die MeteoSchweiz-Daten
  und veröffentlicht die Seite neu (Workflow «Messdaten und Seite»)
- **alle 3 Stunden** wertet `icon_foehn_profile.py` das Modell ICON-CH1 aus (Workflow «Modell ICON-CH1»)

Die Seite ist danach erreichbar unter `https://BENUTZERNAME.github.io/foehn-live/`.

## Einmalige Einrichtung

1. **Settings → Secrets and variables → Actions → New repository secret**: Name `WR_TOKENS`,
   als Wert die Zeile mit den Meteobridge-Kennungen (siehe unten). Secrets sind auch in einer öffentlichen Ablage nicht sichtbar.
2. **Settings → Pages**: bei «Source» die Option **GitHub Actions** wählen.
3. **Actions**: falls GitHub fragt, die Workflows aktivieren («I understand my workflows, go ahead and enable them»).
4. **Actions → Messdaten und Seite → Run workflow**: einmal von Hand starten. Nach 1–2 Minuten ist die Seite online.
5. **Actions → Modell ICON-CH1 → Run workflow**: einmal von Hand starten (dauert 10–30 Minuten).
   Querschnitt und Höhenwind erscheinen nach dem nächsten 10-Minuten-Lauf.

## Gut zu wissen

- Der Föhnindex braucht etwa eine Stunde Daten, der volle 36-Stunden-Verlauf entsteht nach anderthalb Tagen.
- GitHub startet geplante Läufe teils einige Minuten verspätet.
- Gibt es 60 Tage lang keine Änderung an der Ablage, schaltet GitHub die geplanten Läufe ab.
  Dann unter **Actions** wieder einschalten.
- Die Ablage ist öffentlich, die Meteobridge-Kennungen stehen aber nur im Secret `WR_TOKENS`.
- Stationen ergänzen: das Secret `WR_TOKENS` bearbeiten und `,station=kennung` anhängen
  (Stationsnamen: balzers-maels, balzers-oksaboda, triesen-langgasse, triesenberg, steg, vaduz-landes-gymn,
  mauren, gamprin, ruggell, schellenberg).
- Die veröffentlichte Seite ist immer öffentlich erreichbar, auch die Messwerte darin.
