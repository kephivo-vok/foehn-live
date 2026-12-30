# Föhn live – Rheintal (Testbetrieb auf GitHub)

Diese Ablage betreibt die Föhn-Seite von wetterring.li zum Testen auf GitHub, ohne eigenen Server:

- **alle 10 Minuten** holt `foehn_update.py` die Wetterring-Stationen (Meteobridge) und die MeteoSchweiz-Daten
  und veröffentlicht die Seite neu (Workflow «Messdaten und Seite»)
- danach zeichnet `foehn_faelle.py` die Föhnfälle auf; abgeschlossene Fälle landen in `faelle/foehnfaelle.json`
  (der Workflow speichert sie selbst im Repository, Commit «Föhnfall aufgezeichnet»)
- **alle 3 Stunden** wertet `icon_foehn_profile.py` das Modell ICON-CH1 aus (Workflow «Modell ICON-CH1»)

Die Seite: **https://kephivo-vok.github.io/foehn-live/**

## Einmalige Einrichtung

1. **Settings → Secrets and variables → Actions → New repository secret**: Name `WR_TOKENS`,
   als Wert die Zeile mit den Meteobridge-Kennungen (siehe unten). Secrets sind auch in einer öffentlichen Ablage nicht sichtbar.
2. **Settings → Pages**: bei «Source» die Option **GitHub Actions** wählen.
3. **Actions**: falls GitHub fragt, die Workflows aktivieren («I understand my workflows, go ahead and enable them»).
4. **Actions → Messdaten und Seite → Run workflow**: einmal von Hand starten. Nach 1–2 Minuten ist die Seite online.
5. **Actions → Modell ICON-CH1 → Run workflow**: einmal von Hand starten (dauert 10–30 Minuten).
   Querschnitt und Höhenwind erscheinen nach dem nächsten 10-Minuten-Lauf.

## Gut zu wissen

- Fehlen bei einer Wetterring-Station Werte der letzten 24 Stunden, trägt `foehn_update.py` sie aus den
  Minutenwerten der Meteobridge-Grafikseite nach (höchstens einmal pro Stunde und Station).
- Föhnfall: Beginn nach 30 Minuten Föhn (Index 2) in Vaduz (MeteoSchweiz) oder Balzers Oksaboda (Wetterring),
  Ende nach 2 Stunden ohne Föhn an beiden. Grenzen oben in `foehn_faelle.py` (START_SLOTS, END_GAP, LEAD).
- GitHub startet geplante Läufe teils einige Minuten verspätet.
- Gibt es 60 Tage lang keine Änderung an der Ablage, schaltet GitHub die geplanten Läufe ab.
  Dann unter **Actions** wieder einschalten.
- Die Ablage ist öffentlich, die Meteobridge-Kennungen stehen aber nur im Secret `WR_TOKENS`.
- Stationen ergänzen: das Secret `WR_TOKENS` bearbeiten und `,station=kennung` anhängen
  (Stationsnamen: balzers-maels, balzers-oksaboda, triesen-langgasse, triesenberg, steg, vaduz-landes-gymn,
  mauren, gamprin, ruggell, schellenberg).
- Die veröffentlichte Seite ist immer öffentlich erreichbar, auch die Messwerte darin.

## Minutenwerte des Wetterrings (Cloudflare-Weiterleitung)

Die Meteobridge erlaubt Browsern keinen direkten Abruf, und GitHub führt seine Zeitpläne oft nur etwa
stündlich aus. Deshalb gibt es eine kleine, kostenlose Weiterleitung bei Cloudflare (`cloudflare-worker.js`):

- `https://<name>.workers.dev/live` liefert jede Minute die aktuellen Werte aller Wetterring-Stationen
  (Kennungen bleiben geheim, Antworten 50 Sekunden zwischengespeichert).
- Ein Cron Trigger `*/10 * * * *` startet alle 10 Minuten den Ablauf «Messdaten und Seite».

Einrichten: Worker anlegen, Code einfügen, geheime Variablen `WR_TOKENS` (wie das GitHub-Secret) und
`GH_TOKEN` (fine-grained GitHub-Schlüssel, nur dieses Repository, «Actions: Read and write») setzen,
Cron Trigger hinzufügen. Danach die Worker-Adresse in `foehn-live.html` bei `wrLiveUrl` eintragen.

## Statistik, Modellkontrolle, Ensemble, Zeitraffer (Dezember 2026)

- **Stundenarchiv** (`faelle/archiv/JJJJ.json`, aus `foehn_faelle.py --archiv`): je Station und Stunde gültige Werte, Föhn- und Föhnmischluft-Werte (10-Minuten-Werte) und Tagesböe. Wird stündlich ins Repository geschrieben.
- **Statistik-Grundlagen** (`foehn_archiv.py`, Workflow «Statistik-Grundlagen», täglich): MeteoSchweiz-Stationen rückwirkend ab 1. Januar; langjähriges Mittel der Föhnstunden in Vaduz (`faelle/klima-vaduz.json`, offizieller Föhnindex seit 2004).
- **Prognose-Archiv** (`prognose_archiv.py`, im Modell-Workflow): jeder ICON-CH1-Lauf je Station und Stunde (Kategorie 0–3 wie der Ausblick), `faelle/prognosen/JJJJ-MM.json`.
- **Modellkontrolle** (`verifikation.py`, bei jeder Aktualisierung): Beurteilung je Föhnphase (Übereinstimmung der Föhnstunden; gemessener Beginn und gemessenes Ende auf die Stunde gerundet: xx:10–30 ab, xx:40–50 auf, xx:00 bleibt; 100 % nur bei stundengenauem Beginn und Ende), Treffer, Fehlalarme und Abweichung von Föhnbeginn und -ende je Station → `verifikation.json`. Ab 3 Fällen zeigt der Ausblick einen Erfahrungswert.
- **Ensemble** (`icon_ensemble.py`, Job «ensemble» im Modell-Workflow): 11 Läufe (Kontrolle + 10 gestörte), Föhnindex der Station im Modell (siehe «Föhnindex im Ensemble»); ohne Grenzwerte Wind 10 m mit am Kontrolllauf abgestimmter Schwelle → `foehn-ensemble.json`.
- **Zeitraffer**: Regler und Abspielknopf unter der Karte, letzte 24 Stunden aus den bereits geladenen Messreihen.
- Workflow «Modell ICON-CH1» von Hand mit «neu_rechnen» starten, um den neuesten Lauf erneut zu rechnen.

## Verlauf für den Zeitraffer (Dezember 2026)

`verlauf.py` speichert bei jedem Lauf die 10-Minuten-Werte aller Stationen (MeteoSchweiz, Wetterring, Windbirds im
Kartenausschnitt): Windrichtung, Mittelwind, Böe und Föhnindex, je UTC-Tag eine kleine JSON-Datei. Laufende Tage liegen
im Cache des Workflows (`site/wetterring-data/verlauf`), abgeschlossene Tage in `faelle/verlauf/`.
Ausgedünnt wird automatisch: Ein Termin bleibt nur, wenn an irgendeiner Station mit Föhnindex 12 Stunden davor bis
12 Stunden danach Föhnmischluft oder Föhn gemessen wurde. Tage ohne Föhn werden ganz gelöscht.
Die Seite füllt damit Lücken im Zeitraffer und kann jeden aufgezeichneten Föhnfall auf der Karte abspielen.

## Wächter (Dezember 2026)

`waechter.py` läuft stündlich (`.github/workflows/waechter.yml`) und prüft, ob die Abläufe «Messdaten und Seite»,
«Modell ICON-CH1» und «Föhnstatistik» zuletzt erfolgreich waren und ob die Seite frische Daten zeigt
(MeteoSchweiz Vaduz, Wetterring, Modelllauf, Zeitraffer-Verlauf). Überfällige Abläufe startet er neu. Bleibt ein
Problem bestehen, eröffnet er eine Meldung (Issue mit dem Etikett «waechter»); GitHub schickt dazu eine E-Mail.
Sobald wieder alles läuft, schliesst er die Meldung. Fehlerhaften Code behebt der Wächter nicht.

## Fortlaufende MeteoSchweiz-Reihe (Dezember 2026)

Die «t_now»-Dateien von MeteoSchweiz enthalten nur die Werte seit Mitternacht UTC. `foehn_update.py` führt deshalb je
Station eine fortlaufende Reihe der letzten 48 Stunden (Cache: `site/wetterring-data/smn/`) und trägt Lücken einmal
täglich aus der «t_recent»-Datei nach. Die Seite liest diese längere Reihe, damit alle 24-Stunden-Anzeigen (Föhntyp,
Druckdifferenz, Föhnstunden, Spitzenböe, Zeitraffer) vollständig sind. Zusätzlich speichert `verlauf.py` für jede
Station Niederschlag, Temperatur und Druck; fehlen der Seite Werte, füllt sie diese aus dem gespeicherten Verlauf auf.

**Export-Schnittstelle des Wetterrings (30.12.2026):** Steg, Vaduz Landes-Gymn., Gamprin und Ruggell (deren
Meteobridge seit 18.12. mit HTTP 503 antwortet) kommen über `station_export.php?id=…` des Wetterring-Servers
(`EXPORT_IDS` in `foehn_update.py`). Diese liefert nur den letzten Upload: momentanen Wind (km/h), Tageshöchstböe,
Temperatur, Feuchte, Druck auf Meereshöhe, Windrichtung, Tagesregen. Mittelwind und Böe je 10 Minuten werden aus den
Abrufen gebildet (Mittel bzw. Maximum der Stichproben, gestiegene Tageshöchstböe zählt als Böe), der Stationsdruck aus
der Höhe zurückgerechnet. Für einen Föhnindex nach Dürr reicht das nicht: Diese Stationen erscheinen ohne
Föhneinstufung (`wc: null`, Grenzwerte in `wcSpaeter`; in `foehn_faelle.py` Grenzwerte `None`), bis die Schnittstelle
ein 10-Minuten-Mittel und eine 10-Minuten-Böe liefert. In Steg ist zudem der Feuchtesensor beeinträchtigt.

**Ersatzweg (29.12.2026):** Liefert die offene Schnittstelle (data.geo.admin.ch) bei allen Stationen länger als
40 Minuten keine neuen Werte, holt `foehn_update.py` die aktuellen Werte aus den Tabellen der Website von MeteoSchweiz
(Temperatur, Feuchte, Druck QFE/QFF, Wind, Böe, Niederschlag) und trägt sie mit `ersatz_web=1` in die Reihe ein. Dort
gibt es nur den jeweils neuesten Wert und keinen offiziellen Föhnindex; die Seite rechnet ihn dann selbst und zeigt oben
einen Hinweis. Sobald die Schnittstelle wieder liefert, ersetzen deren Werte die Ersatzwerte. Keine offizielle
Schnittstelle: ändert MeteoSchweiz die Website, fällt nur der Ersatzweg weg (Meldung im Log).

Modellläufe: Ist MeteoSchweiz nicht erreichbar (HTTP 5xx, Zeitüberschreitung), endet der Lauf ohne Fehler (Rückgabewert
75, Schritt «MeteoSchweiz nicht erreichbar – neuer Versuch folgt»); `zeitplan.py` startet ihn alle 20 Minuten neu.

## Plausibilitätsprüfung der Stationen

`plausi.py` läuft mit jedem Daten-Ablauf und prüft die Talstationen von MeteoSchweiz und alle Wetterring-Stationen auf typische Messfehler: Meteobridge antwortet nicht, keine neuen Werte, Windrichtung hängt oder springt, Windrichtung passt bei verbreitetem Föhn nicht zum Föhnsektor, Böe kleiner als Mittelwind, eingefrorene Werte, stehender Windmesser, unmögliche Werte, Temperatursprünge. Ergebnis: `plausi.json`. Angezeigt wird das nur in der internen Ansicht der Seite (einmal mit `?intern` öffnen, `?intern=0` schaltet sie aus): Warnzeichen in der Übersicht und «Einzelstationen › Datenqualität und Grenzwerte». Bekannte Defekte (`DD_DEFEKT`) erscheinen nur als Hinweis. Den Abrufstatus der Meteobridges schreibt `foehn_update.py` nach `wetterring-data/_abruf.json` (ohne Zugangskennungen). 

## Grenzwerte nach Föhnfällen

`grenzwerte.py` prüft für jeden Föhnfall (laufend vorläufig, abgeschlossen einmal, Ablage in `faelle/grenzwerte/`), ob der Wetterring-Föhnindex den Föhn erkannt hat: Föhnzeit einer Station = Werte im Föhnfall mit Südströmung am Gütsch und kräftigem Wind (Stundenböe ab 30 km/h oder Mittelwind ab 18 km/h). Ausgewiesen werden Trefferquote, bremsende Grenzwerte, beobachtete Werte und – wenn ein Grenzwert mindestens 10 % der Föhnzeit bremst – ein Vorschlag. Für MeteoSchweiz-Stationen: Übereinstimmung der eigenen Berechnung mit dem offiziellen Index. Vorschläge werden nie automatisch übernommen. Nach jedem abgeschlossenen Föhnfall schickt der Wächter eine kurze Zusammenfassung (Grenzwerte und Datenqualität) als Kommentar in der GitHub-Meldung «Föhnfälle: Zusammenfassung Datenqualität und Grenzwerte».

`werkzeuge/referenz.py` (Ablauf «Referenzwerte einer Station», von Hand) wertet eine Station in einem frei wählbaren Zeitfenster aus. Der Ablauf «Testdaten-Schnappschuss» schreibt die aktuellen Messreihen zum Testen in den Zweig `testdaten`.

## Föhn im Modell nur mit Südantrieb

Eine Modellstunde gilt nur als Föhn (Höhenföhn, seichter oder hochreichender Föhn), wenn das Modell zur selben Stunde
1. Südüberdruck rechnet (Luftdruck Lugano minus Zürich über 0 hPa) und
2. Südwind auf der Alpensüdseite (mittlerer Wind der Querschnitt-Säulen Bellinzona – S. Bernardino auf 2000–3000 m aus 120–250°, mindestens 18 km/h).

Fehlt eines davon, heisst Südwind bis zum Boden «föhnähnlicher Bergwind» (z. B. nächtlicher Talauswind) und zählt nicht als Föhn
(Seite, Prognose-Archiv Kategorie 4, Modellkontrolle). Im Ensemble wird der Antrieb je Mitglied aus dem Luftdruck (PMSL)
und dem 10-m-Wind auf den Pässen San Bernardino und Splügen bestimmt.

## Verdachtsfälle (Föhn gemessen ohne Südüberdruck)

Die Föhneinstufung aus den Messungen bleibt unverändert. Weht gemessener Föhn (Föhn oder Föhnmischluft), während die
Druckdifferenz Lugano – Zürich (QFF) höchstens 0 hPa beträgt, wird das vermerkt (Fall und Station: «ohne_suedueberdruck_h»).
Fehlt der Südüberdruck während mehr als der Hälfte der gemessenen Föhnzeit eines Falls, ist es ein **Verdachtsfall**:
Er steht nicht in der Liste der Föhnfälle und nicht in der Statistik, sondern darunter unter «Verdachtsfälle»;
die Zusammenfassung im GitHub-Issue nennt ihn ebenfalls als Verdachtsfall.

## Start der Seite

Die Seite gilt ab **Freitag, 18. Dezember 2026, 00:00 Uhr** (Ortszeit; `START` in foehn_faelle.py, `CFG.start` in der Seite).
Ältere Daten wurden gelöscht, und das Statistik-Archiv nimmt nichts vor diesem Zeitpunkt auf. Der Datenanteil in der
Statistik zählt ab dem Start bzw. dem Beginn des gewählten Zeitraums bis jetzt.


## Mittelfrist mit ICON-CH2 (bis 5 Tage)

- Eigener Workflow **Modell ICON-CH2** (`.github/workflows/modell-ch2.yml`): prüft alle 3 Stunden (xx:40 UTC), ob ein neuer Lauf von ICON-CH2 (00, 06, 12, 18 UTC) vollständig vorliegt, und wertet ihn stündlich von 0 bis 120 Stunden aus (`icon_foehn_profile.py --modell ch2`). Dauer rund 1¾ Stunden, danach das Ensemble (Kontrolllauf + 20 Läufe, `icon_ensemble.py --modell ch2`).
- Dateien: `foehn-profile-ch2.json`, `foehn-section-ch2.json`, `foehn-ensemble-ch2.json` (eigener Zwischenspeicher `model2-…`, damit sich ICON-CH1 und ICON-CH2 nicht überschreiben).
- Die Seite schliesst ICON-CH2 nahtlos an ICON-CH1 an: bis zur letzten Stunde von ICON-CH1 gilt ICON-CH1, danach ICON-CH2, mit denselben Regeln (Föhn nur mit Südüberdruck und Südwind auf der Alpensüdseite). Die Grenze ist im Farbband, im Föhntyp-Balken (Strich) und in der Druckkurve (gepunktet) markiert; Ausblicke nennen beide Läufe, ein Föhnbeginn aus der Mittelfrist ist mit «ICON-CH2» gekennzeichnet.
- Ensemble ICON-CH2: Föhnwahrscheinlichkeit je Tag (Anteil der Läufe mit mindestens einer Föhnstunde an diesem Tag), oben im Ausblick und je Station als Höchstwert der nächsten Tage.
- Modellkontrolle getrennt: `faelle/prognosen-ch2` und `verifikation-ch2.json` (`verifikation.py --modell ch2`), mit Vorlaufzeit in Tagen und Beurteilung je Vorlauftag. Auf der Seite mit dem Umschalter «ICON-CH1 / ICON-CH2».

## Stärke des Föhns in der Vorhersage (Böen und Mittelwind)

- `icon_ensemble.py` holt zusätzlich die Böe (VMAX_10M, höchste Böe der Stunde) und berechnet den Mittelwind auf 10 m an der Gitterzelle jeder Station, für den Kontrolllauf und alle Ensemble-Läufe (ICON-CH1 und ICON-CH2). Reine Modellwerte, ohne Korrektur.
- Seite: Kurzfrist (ICON-CH1) mit «Böen bis … km/h (Mittelwind …)» im Ausblick und in den Stationszeilen; Föhnbeginn in der Mittelfrist (ICON-CH2) mit einer Spanne aus dem Ensemble («Böen um 70–90 km/h»), auch je Tag. Wahrscheinlichkeiten beziehen sich nur auf Föhn überhaupt (jede Stärke); die Stärke zeigen allein die Böen. Ansicht «Untereinander» im Föhnverlauf: 24 oder 48 Stunden Vorhersage gestrichelt rechts von «jetzt».
- Archiv: Feld `wind` je Lauf in `faelle/prognosen` bzw. `faelle/prognosen-ch2`. `verifikation.py` vergleicht je abgeschlossener Föhnphase Spitzenböe, mittleren Mittelwind und Föhnstufe mit der Messung (Feld `staerke`); die Seite zeigt die mittlere Abweichung und eine Liste je Föhnfall.

## Pünktliche Modell-Läufe

GitHub startet die Zeitpläne (cron) der Workflows oft 30–60 Minuten zu spät. Der Workflow «Messdaten und Seite» läuft pünktlich alle 5 Minuten, weil ihn der Cloudflare-Worker anstösst. Er ruft `zeitplan.py` auf, das die Modell-Workflows zur geplanten Minute startet (ICON-CH1 um xx:10 und xx:40 alle 3 Stunden ab 02 UTC, ICON-CH2 um xx:40 alle 3 Stunden), sofern seit dem Termin noch kein Lauf gestartet wurde und keiner mehr läuft. Die eigenen Zeitpläne der Modell-Workflows bleiben als Rückfallebene.

## Föhn an Windbird-Stationen nur mit Bestätigung

`windbird_pruefung.py` (im Ablauf «Messdaten und Seite») prüft die Föhnschätzung der Windbirds St. Katrinabrunna, Churerstrasse (Referenz Balzers Oksaboda oder Mäls), Wangs Landeplatz (Bad Ragaz) und Chur 80m AGL (Chur): Eine vermutete Föhnphase gilt nur, wenn an der Referenz spätestens 2 Stunden nach Beginn Föhn oder Föhnmischluft gemessen wird (oder schon weht). Sonst wird die Markierung entfernt. Kommt der Föhn an der Referenz später, aber noch während der Phase, ist es ein Verdachtsfall: gesammelt in `faelle/wb-verdacht.json` (Feld `geprueft`), gemeldet im Tagesbericht. Die Seite liest `windbird-pruefung.json` und zeigt unbestätigte Phasen schraffiert. Andere Windbirds bleiben bei der reinen Schätzung aus Windrichtung und -stärke.

## Föhnindex im Ensemble (30.12.2026)
- `icon_ensemble.py` lädt je Vorhersagestunde zusätzlich Temperatur und Taupunkt auf 2 m (T_2M, TD_2M) und den Bodendruck (PS) für Kontrolllauf und alle Mitglieder, an jeder Station und am Gütsch.
- Ein Mitglied hat an einer Station Föhn, wenn der **Föhnindex der Station** im Modell Föhn oder Föhnmischluft ergibt: Dürr (2008) an Güttingen, St. Gallen, Vaduz und Chur, die Wetterring-Methode (mit Höhenkorrektur und Fortdauer über 1–2 Stunden) an den Wetterring-Stationen – mit denselben Grenzwerten wie bei den Messungen (Liste `GRENZWERTE`, muss zu `SMN[].th` und `WRC` in der Seite passen). Kriterien: Sektor, Mittelwind oder Böe, relative Feuchte, Δθ zum Gütsch, Gütsch aus 90–240°. Dazu weiterhin der Südantrieb.
- Altenrhein, Oberriet und Bad Ragaz haben keine Grenzwerte: dort weiterhin Wind aus dem Südsektor. Ebenso Stunden, in denen Temperatur oder Feuchte fehlen.
- Kontrolllauf je Station: Temperatur (°C), Feuchte (%), Δθ (K) in `w.t`, `w.rh`, `w.dth` (nur in den Daten, die Seite zeigt sie bewusst nicht – sie bleibt schlank: ob, wann und mit welcher Wahrscheinlichkeit Föhn).
- Die Stunden werden in 3 Prozessen gleichzeitig geladen; das Protokoll vergleicht je Station die Föhnstunden mit dem bisherigen Verfahren (nur Wind und Richtung).

## Benachrichtigungen über ntfy (30.12.2026)
- `benachrichtigung.py` läuft bei jedem Datenabruf (Workflow «Messdaten und Seite»), je Station einzeln: erste Meldung bei einer Böe über 75 km/h bzw. einem 10-Minuten-Mittel über 80 km/h, danach bei jedem neuen Tageshöchstwert der Station (Zeit und Wert). Tag = Kalendertag in Liechtenstein.
- Stationen: MeteoSchweiz im Tal (Güttingen bis Chur), alle Wetterring-Stationen und die Windbirds der Karte (aus dem Verlauf, deshalb läuft der Schritt nach `verlauf.py`); bei Werten über die Export-Schnittstelle und bei Windbirds keine Mittelwind-Meldung (kein echtes 10-Minuten-Mittel). Böen über 200 bzw. Mittel über 150 km/h gelten als Messfehler.
- Das ntfy-Thema steht im GitHub-Geheimnis **NTFY_TOPIC** (vom Nutzer gesetzt, nicht im Repository). Zustand: `site/wetterring-data/_ntfy.json`.
- Workflow **Benachrichtigung testen** (von Hand): schickt eine Testmeldung.

## Gelände im Querschnitt (swisstopo)

Der Querschnitt Lugano – Bodensee folgt den Tälern und Pässen (Monte Ceneri, Misox, San-Bernardino-Pass, Rheinwald, Schams, Viamala, Domleschg, Rheintal; Wegpunkte in `TRANSECT` in `icon_foehn_profile.py`). Das echte Gelände dazu liegt in `gelaende/querschnitt.json` und kommt aus dem Höhenmodell von swisstopo (Profildienst von geo.admin.ch, swissALTI3D bzw. DHM25): je Stelle der tiefste Punkt in einem schmalen Streifen quer zur Linie (Talboden bzw. Passhöhe). Die Datei wird einmal mit dem Workflow «Gelände Querschnitt» (`werkzeuge/gelaende.py`) erzeugt und muss nur neu erzeugt werden, wenn sich die Wegpunkte ändern. Passt sie nicht zu den Säulen des Modellquerschnitts, zeigt die Seite das Modellgelände. Die Modellwerte werden unterhalb von rund 3500 m geländefolgend auf das echte Gelände gelegt; die weissen Striche («Luftströmung») sind gedachte Luftteilchen, die mit dem Modellwind entlang der Isentropen wandern.
