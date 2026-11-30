# Changelog

## [Unreleased]

## [0.4.0] - 2026-11-30

### Geändert
- **Maßgebliches Finanzbuch.** Journal, Geschäftspartner mit Bewegung und offene Posten
  exportieren aus `GL Entry` nur noch die Buchungen des Standard-Finanzbuchs des Unternehmens
  (`Company.default_finance_book`) sowie Buchungen ohne Finanzbuch, wie ERPNext selbst Bilanz
  und GuV filtert. Buchungen eines parallelen Finanzbuchs (etwa einer Steuerbilanz) sind kein
  Teil des Pakets mehr. Ohne Standard-Finanzbuch ändert sich nichts. Das Finanzbuch steht im
  Prüfprotokoll, in der LIESMICH und im DataSupplier-Kommentar der index.xml (Review 2).
- `anlagegueter.csv`: neue Spalte **Finanzbuch** nach `Menge` (auch in der index.xml). Sie
  nennt das maßgebliche Finanzbuch, aus dem Abschreibungsparameter, kumulierte Abschreibung
  und Buchwert stammen; leer, wenn das Unternehmen keines führt.
- **Paketprüfung** („Paket prüfen“, `verify_export`): Vollständigkeit und Strukturprüfung
  werden getrennt ausgewiesen (`complete`, `validation_performed`, `validation_valid`).
  `ok` gilt nur, wenn alle Dateien vorhanden sind, die index.xml nicht leer ist und die
  Validierung gegen die DTD tatsächlich lief und bestanden wurde. Eine unlesbare DTD, eine
  fehlende Validierungsbibliothek oder eine leere index.xml melden ein Problem statt eines
  uneingeschränkten Erfolgs (Review 4).

### Behoben
- **Storno nach dem Stichtag** (Review 5): Ein Beleg, der erst nach dem Exportende storniert
  wurde, verschwand rückwirkend aus Journal, offenen Posten, Geschäftspartnern und
  Belegebene, weil ERPNext seine GL Entries nachträglich mit `is_cancelled = 1` markiert.
  Jetzt gilt der Buchungsstand zum Stichtag: Der Stornozeitpunkt wird aus der Anlagezeit
  der Gegenbuchungen bestimmt; was bis zum Stichtag storniert war, bleibt wie in ERPNext
  ausgeblendet, was danach storniert wurde, steht mit seinen ursprünglichen Buchungen im
  Paket (Journal, OPOS, Debitoren/Kreditoren, Rechnungen, Positionen, Zahlungen,
  Zuordnungen). Regel in SPEC.md, „Stichtagsprinzip bei Stornierungen“.
- Nachprüfung zu Review 5: Der Stornozeitpunkt wird an den Gegenbuchungen mit dem Vermerk
  „On cancellation of“ erkannt, nicht mehr nur an `is_cancelled = 1`. Im unveränderlichen
  Hauptbuch von ERPNext v16 bleiben Original und Gegenbuchung aktiv; Rechnungen, Positionen,
  Zahlungen und Zuordnungen eines nach dem Stichtag stornierten Belegs fehlten dort, obwohl
  seine Buchungen im Journal standen. Beide Hauptbuchmodi sind jetzt getestet.
- Nachprüfung zu Review 5, offene Posten: `opos_debitoren.csv`/`opos_kreditoren.csv` werden
  aus dem Zahlungs-Hauptbuch (`Payment Ledger Entry`) statt aus `GL Entry` gerechnet. Bei
  nachträglicher Verrechnung einer Zahlung mit einer Rechnung baut ERPNext nur das
  Zahlungs-Hauptbuch neu auf; aus dem Journal gerechnet blieben Rechnung und Zahlung als
  +100/−100 offen stehen, obwohl `zahlungszuordnungen.csv` die Verrechnung schon zeigte. Die
  Zuordnung zählt zum Buchungsdatum der Zahlung (wie die ERPNext-Berichte Accounts
  Receivable/Payable zum Stichtag); Stornos nach dem Stichtag folgen derselben Regel wie im
  Journal. Beschreibung in SPEC.md, Stufe 2.
- Siebte Nachprüfung zu den offenen Posten: Die Währungsgenauigkeit, auf die der Saldo
  gerundet wird, ermittelt jetzt Frappe selbst für `GL Entry.debit`, wie das Hauptbuch von
  ERPNext. Bisher wurde eine ausdrückliche `0` zu `2`, und ohne Einstellung galten fest zwei
  Stellen statt der Stellen des Zahlenformats; nach einer Umstellung auf ganze
  Währungseinheiten konnte ein alter Rest von 0,40 weiter als offener Posten erscheinen.
  Frappe v15 und v16 bis 16.49 lesen die `0` selbst als nicht gesetzt, erst 16.50.0
  behält sie (frappe/frappe#42083); der Export folgt der installierten Version, und der
  Regressionstest leitet seine Erwartung aus ihr ab statt aus der Hauptversion. Die
  CSV-Genauigkeit von zwei Stellen bleibt die dokumentierte Formatgrenze.
- Sechste Nachprüfung zu den offenen Posten: (1) Die Rückrechnung der Stornozeilen
  verwendete den auf zwei Stellen gerundeten Betrag; bei drei Währungsnachkommastellen
  blieb nach Ausgleich 40,006 + 79,006 gegen 119,012 und Storno jenseits des Stichtags
  −0,01 offen. Stornozeilen werden jetzt ungerundet zurückgerechnet, der Saldo erst am Ende
  auf die Währungsgenauigkeit der Site gerundet. (2) Ungeklärte Zuordnungen mit Nettosaldo
  null (Journalbeleg verrechnet Rechnungen gegen gleich hohe Gutschriften, alles nach dem
  Stichtag storniert) verschwanden mit Marker und Warnung im Nullsaldo-Filter. Die Warnung
  wird jetzt aus den ungeklärten Stornozeilen abgeleitet, die Markerzeile bleibt auch bei
  0,00 stehen; beim Ausschluss vergebener Zielbelege zählen alle Hauptbuchzeilen der Gruppe,
  Originale wie Gegenbuchungen, je genannter Beleg. Regressionen: Rechnung über 119,012
  mit drei Nachkommastellen; Journalbeleg mit Korrekturen beider Vorzeichen und
  ungeklärtem Gesamtsaldo null. Korrektur in SPEC: Journalbelege tragen als Zeilenkennung
  nur `reference_detail_no`, bei Rechnungsreferenzen leer.
- Fünfte Nachprüfung zu den offenen Posten: (1) Journal und offene Posten widersprachen
  sich zwischen dem Lösen einer Anzahlungszuordnung und dem Storno der Zahlung, weil der
  Stichtagsfilter des Journals belegweise auf den späteren Vollstorno sah. Der Filter gilt
  jetzt je Buchungszeile: Die früheste Gegenbuchung desselben Belegs mit derselben
  Zeilenkennung (`voucher_detail_no`) datiert den Storno der Zeile, ersatzweise der Storno
  des Belegs. Der Anzahlungstest gleicht an drei Stichtagen den Journalsaldo der
  Personenkonten mit der Summe der offenen Posten ab. (2) Gleich hohe Zuordnungen einer
  stornierten Zahlung konnten nach dem Storno einer Rechnung (ERPNext leert dann die
  Referenz der Stornozeilen) derselben Rechnung zugerechnet werden. Zielbelege, die eine
  andere Stornozeile noch nennt, sind vergeben; bleibt genau einer, ist er es. Bleiben
  mehrere, steht der Betrag unter der Zahlung mit dem Zusatz „(Zuordnung ungeklärt)“ und
  das Protokoll warnt (`unresolved_allocation`). Regression: zwei gleich hohe Zuordnungen,
  Zahlungsstorno, Storno einer und dann beider Rechnungen. Jans Entscheidung zur
  Stichtagsregel (Option A, Buchungs- und Wirksamkeitsdaten statt Kenntnisstand) in
  SPEC.md, Stufe 2.
- Vierte Nachprüfung zu den offenen Posten: Die Hälftenregel setzte gleich viele
  Originale wie Gegenbuchungen voraus; beim Buchen zusammengeführte Zeilen (40/79 → eine
  Zeile −119) werden beim Journalstorno aber einzeln gespiegelt, und bei Anzahlungen auf
  separatem Konto bleiben Zuordnung, Teilentkopplung, neue Zuordnung und Vollstorno unter
  demselben Beleg. Die offenen Posten summieren jetzt alle Zeilen des Zahlungs-Hauptbuchs
  und machen jede Gegenbuchung rückgängig, deren Hauptbuch-Stornozeile erst nach dem
  Stichtag entstand (Stichtagsprinzip je Storno-Ereignis); Gegenbuchungen werden nicht
  mehr erraten. Hat ERPNext den Zielbeleg der Stornozeile geleert, liefert ihn die
  zugehörige Zeile des Zahlungs-Hauptbuchs (Konto, Partei, Betrag, Zeilenkennung
  `voucher_detail_no`). Der Storno eines Belegs ist die letzte Stornozeile, nicht die erste
  (`cancelled_after_key_date`). Regressionen: zusammengeführte Ausgleichsbuchung 40/79
  mit Storno nach dem Stichtag; Anzahlung erst Rechnung A zugeordnet, gelöst, Rechnung B
  zugeordnet, storniert – drei Stichtage. Regel in SPEC.md, Stufe 2.
- Dritte Nachprüfung zu den offenen Posten: Die Stornoerkennung verglich Original und
  Gegenbuchung anhand von Buchungsmerkmalen und konnte bei identischen Zeilen (abgeschaltete
  Zusammenführung „Merge Similar Account Heads“) oder bei Zeilen, die sich nur in einer
  benutzerdefinierten Buchhaltungsdimension unterscheiden, eine Originalzeile verwerfen; ein
  neutraler Beleg erschien dann nach einem Storno jenseits des Stichtags mit 100 offen.
  Gegenbuchungen werden jetzt an der Reihenfolge der Anlage erkannt: Alle Originalzeilen
  entstehen vor der ersten Gegenbuchung und jede wird genau einmal gespiegelt, also ist die
  nach `creation` frühere Hälfte der entkoppelten Zeilen eines Belegs Original. Ein
  Zwischenstand über die früheste Entkopplung (`modified`) war nicht haltbar, weil die
  Stornoschleife von ERPNext bereits eingefügte Gegenbuchungen erneut entkoppelt.
  Regressionen für beide Konfigurationen und für einen Beleg mit vier Zeilen, bei dem die
  Schleife mehrfach läuft.
- Zweite Nachprüfung zu den offenen Posten: (1) Eine Rechnung ohne Finanzbuch und ihre
  ausgleichende Journalbuchung im Standard-Finanzbuch erschienen getrennt als +119 und −119,
  weil die Zielrechnung nur bei identischem Finanzbuch erkannt wurde; die Suche nach der
  Zielrechnung verwendet jetzt denselben Finanzbuchbestand wie die Hauptabfrage. (2) Die
  Stornoerkennung verglich Original und Gegenbuchung ohne Kostenstelle, Projekt und
  Finanzbuch, sodass bei einer neutralen Umbuchung zwischen Kostenstellen (+100/−100 auf
  demselben Debitorenkonto) nach einem Storno außerhalb des Zeitraums die spätere
  Originalzeile ausgeschlossen wurde und 100 offen erschienen; der Vergleich umfasst jetzt
  den vollständigen Zusammenführungsschlüssel von ERPNext. Regeln in SPEC.md, Stufe 2.
- Nachprüfung zu den offenen Posten aus dem Zahlungs-Hauptbuch: (1) Eine nach dem Stichtag
  stornierte Zahlung auf mehrere Rechnungen ließ die erste Rechnung wieder offen erscheinen,
  weil nur die zuletzt geschriebene Gegenbuchung ausgeschlossen wurde; Gegenbuchungen werden
  jetzt je Zuordnung als spätere Zeile mit umgekehrtem Vorzeichen erkannt. (2) Eine
  Vorauszahlung, die später einer nach dem Stichtag gebuchten Rechnung zugeordnet wurde,
  erschien unter der Nummer dieser Rechnung; die Zielrechnung wird nur verwendet, wenn sie
  zum Stichtagsbestand derselben Partei, desselben Kontos und Finanzbuchs gehört, sonst
  stehen Zahlungsnummer und Zahlungsbelegart. Regel in SPEC.md, Stufe 2.
- Nachprüfung zu Review 3: `company_overview` und `create_company_settings` prüfen die
  Datensatzberechtigung an den GDPdU Company Settings, bevor sie einen vorhandenen
  Datensatz zurückgeben; vorher griff die Prüfung nur im direkten Einstellungsendpunkt.
- Nachprüfung zu Review 4: Eine leere DTD im Paket macht die Paketprüfung unvollständig und
  lässt die Strukturprüfung aus, statt stillschweigend gegen die auf dem Server hinterlegte
  DTD zu prüfen; die Strukturprüfung läuft ausschließlich gegen die DTD des Pakets. Der
  Prüf-Test erzeugt sich seine DTD aus der index.xml und braucht keine vorbereitete Site.
- **Protokollsummen** (Review 5): Summe Soll und Summe Haben im Prüfprotokoll werden aus
  den je Zeile kaufmännisch auf zwei Nachkommastellen gerundeten Beträgen gebildet, also
  aus den Werten der CSV-Zellen; vorher summierten sie die ungerundeten Hauptbuchwerte und
  konnten bei vielen Zeilen mit mehr als zwei Nachkommastellen um Cent von den
  Spaltensummen der journal.csv abweichen.
- Anlagenbuchhaltung mit mehreren Finanzbüchern: Die Abschreibungsparameter kamen aus der
  ersten Finanzbuchzeile der Anlage, die gebuchten Abschreibungen wurden aber über alle
  Finanzbücher summiert; bei paralleler Abschreibung in zwei Büchern war der Buchwert zu
  niedrig. Jetzt stammen Parameter, gebuchte Abschreibungen und Buchwert durchgängig aus dem
  maßgeblichen Finanzbuch (Standard-Finanzbuch des Unternehmens; fehlt eine passende Zeile,
  die Zeile ohne Finanzbuch, sonst die erste). Führt eine Anlage weitere Bücher, meldet das
  Prüfprotokoll `multiple_finance_books`; `abschreibungen.csv` behält die Zeilen aller Bücher
  (Spalte Finanzbuch). Regel in SPEC.md, Stufe 3 (Review 2).
- Unternehmen und Zeitraum eines gestarteten Exports (Warteschlange, läuft, fertig oder
  fehlgeschlagen) sind unveränderlich; das Formular zeigt die Felder schreibgeschützt, der
  Server weist Änderungen ab. Der Hintergrundjob erhält Unternehmen und Zeitraum beim
  Einreihen als Momentaufnahme und bricht ab, wenn das Dokument beim Ausführen davon
  abweicht. Damit beschreiben Dokument, Prüfprotokoll und angehängtes Paket immer denselben
  Lauf; andere Parameter brauchen einen neuen Export, etwa über „Duplizieren“ (Review 1).
- Die Schnittstelle beachtet Datensatzberechtigungen: `list_exports`, `company_overview`,
  `delete_old_exports` und `list_companies` lesen mit `get_list` statt `get_all`, jede
  Unternehmensangabe wird mit `has_permission` am Unternehmen geprüft, der
  Einstellungsdatensatz zusätzlich am Datensatz. Ein Accounts Manager mit Zugriff nur auf
  Firma A erhält für Firma B eine Berechtigungsfehlermeldung statt Metadaten, Einstellungen
  oder Anhangs-URLs (Review 3).
- `get_dtd_status` (und damit `company_overview`) prüft die Leseberechtigung an den GDPdU Export
  Settings über die Rolle statt über das Dokument: Frappe wertet Benutzerberechtigungen eines
  Einzel-DocTypes an dessen Link-Feldern aus, sodass ein auf Firma A beschränkter Nutzer den
  DTD-Status verlor, sobald als Standardunternehmen Firma B hinterlegt war (Review 3).
- Der Upload der DTD in den GDPdU Export Settings wird mit lxml geparst; eine abgeschnittene
  oder beschädigte Datei, die nur noch die DataSet-Markierung enthält, wird abgewiesen. Ist
  die hinterlegte DTD beim Export unlesbar, meldet das Prüfprotokoll die Warnung
  `validation_skipped` statt die Prüfung still zu überspringen; eine leere index.xml gilt
  bei der Validierung als ungültig (Review 4).

## [0.3.1] - 2026-11-27

### Hinzugefügt
- Ein nach der Installation angelegtes Unternehmen erhält seinen Datensatz *GDPdU Company
  Settings* sofort: `doc_events`-Hook auf *Company* `after_insert`, der Datensatz nennt das
  Unternehmen ausdrücklich. Scheitert das Anlegen, entsteht ein Error-Log-Eintrag; das
  Unternehmen selbst wird trotzdem angelegt (ERP-087).
- Feld **Steuerfreie Steuerkonten (0 %)** in den GDPdU Company Settings (Kindtabelle
  *GDPdU Tax Exempt Account*): kennzeichnet Steuerkonten, deren Satz tatsächlich 0 % ist.
- Eintrag im Startbildschirm „Apps“ (`add_to_apps_screen`), dem Standard von Frappe 16;
  sichtbar für Benutzer mit Leserecht auf *GDPdU Export*, Route `/desk/gobd-export` (v16)
  bzw. `/app/gobd-export` (v15). Die Desktop-Kachel „GoBD-Export“ bleibt für den Modus
  „Desktop Icons“ erhalten und übersteht `bench migrate` (ERP-125).

### Geändert
- README: Die Statuszeile nennt die Version 0.3.1 und die aktuelle Testzahl und sagt
  ausdrücklich, dass die Validierung gegen die Original-DTD noch aussteht; die frühere
  Angabe, das Paket sei gegen die Original-DTD validiert, war nicht belegt.

### Behoben
- Ein GDPdU Export und ein Datensatz GDPdU Company Settings verlangen das Unternehmen
  ausdrücklich. Frappe belegte ein leeres Feld bisher still mit dem Standardunternehmen; ein
  REST- oder MCP-Aufruf ohne `company` erzeugte so einen Export der falschen Firma (Abnahme
  ERP-020, ERP-009).
- Text in „Fertige Exporte aufbewahren“ ergibt 0 statt eines Serverfehlers (ERP-013).
- Testfixtures ergänzen das Testunternehmen in einem Geschäftsjahr, das auf andere
  Unternehmen beschränkt ist (ERP-077).
- `create_export(start=1)` liefert den Zustand nach dem Start: `status` „In Warteschlange“
  und `is_busy` true statt des Zustands vor dem Einreihen (ERP-041).
- `fiscal_years_for_company` und `get_export_scope` verlangen Leserecht auf *GDPdU Export*,
  wie alle anderen Funktionen der Schnittstelle (ERP-035).
- `steuerkennzeichen.csv`: Ein Satz von 0 zählt nicht mehr als Satz, weil ERPNext „kein
  Satz“ nicht von 0 % unterscheidet (`Account.tax_rate` ist nie leer). Der Satz ist der
  erste Satz über 0 % aus Verkaufsvorlage, Einkaufsvorlage und Konto; ein Kontosatz von 7 %
  wird nicht mehr von einer 0-%-Vorlagenzeile der SKR03-Standardvorlagen überdeckt. Ein
  Steuerkonto ohne Satz über 0 % bleibt leer und meldet `missing_tax_rate`, außer es ist als
  steuerfrei gekennzeichnet (dann 0,00). Konvention in README, SPEC.md und
  `gdpdu/extractors/taxes.py` (ERP-104).
- Testsuite auf Frappe 16 auf Sites mit fremden Testdaten lauffähig: keine ERPNext-
  Testdatensätze für Account mehr, Steuerkonten des Steuersatz-Tests werden nicht gelöscht
  (Deadlocks beim Neuordnen des Kontenbaums bei parallelen Läufen).
- Frappe 16: `delete_old_exports` und `company_overview` nutzen keine SQL-Funktionen mehr in
  `order_by`/`fields` (dort seit Frappe 16 verboten); Sortierung und Zählung laufen in Python.

## [0.3.0] - 2026-11-27

### Hinzugefügt
- **Mandantenfähigkeit:** neuer DocType *GDPdU Company Settings*, genau ein Datensatz je
  Unternehmen (Mandantenname, Ort, Steuernummer, Kontenrahmen, Berater- und
  Mandantennummer, zusätzlicher Hinweis, Standardzeitraum, Aufbewahrung fertiger Exporte).
  Die Angaben stehen im `DataSupplier` der `index.xml`, im Prüfprotokoll und in der
  LIESMICH. Ohne Datensatz greift der Export wie bisher auf die Stammdaten des
  Unternehmens zurück. Patch `v0_3.create_company_settings` legt beim Update den Datensatz
  für jedes vorhandene Unternehmen aus dessen Stammdaten an.
- Ein Export, dessen Geschäftsjahr auf andere Unternehmen beschränkt ist, wird abgewiesen;
  der Standardzeitraum neuer Exporte kommt aus den Unternehmenseinstellungen.
- **Schnittstelle für REST v2 und den MCP-Server von ERPNext 16:** Modul
  `erpnext_gdpdu_export.api` mit `create_export`, `start_export`, `get_export_status`,
  `verify_export`, `list_exports`, `download_package`, `delete_old_exports`,
  `company_overview`, `fiscal_years_for_company`, `list_companies`,
  `get_company_settings_status`, `create_company_settings` und `get_dtd_status`.
  Dokumentmethoden `get_status`, `list_files` und `verify_package` am Export sowie
  `status` und `overview` an den Unternehmenseinstellungen. `start_export` liefert jetzt
  ein Dict statt eines Strings. Jede Funktion verlangt das Unternehmen ausdrücklich.
- Verstecktes Feld `protocol_json` am Export: das Prüfprotokoll als Daten für die
  Statusabfrage (`Protocol.as_dict()`).
- Knöpfe „Paket prüfen“ und „Unternehmenseinstellungen“ im Export-Formular, Link
  „Unternehmenseinstellungen“ im Arbeitsbereich.
- README-Abschnitte „Mehrere Unternehmen auf einer Instanz“ und „Nutzung durch
  KI-Assistenten (MCP)“.
- Tests: zwei Unternehmen mit eigenen Buchungen und Parteien, deren Exporte nichts
  voneinander enthalten; Benennung in `index.xml`, Prüfprotokoll und LIESMICH;
  Patch-Migration; Geschäftsjahr-Beschränkung; die gesamte Schnittstelle.

### Geändert
- Die Fixtures der Integrationstests sind unabhängig von der Kundennamensvergabe
  (Nummernkreis) und der Standard-Kundengruppe der Site.
- `.gitignore`: veralteter Eintrag für `public/images/logo.svg` entfernt; die Datei ist das
  eingecheckte Schild-Logo seit 0.2.0, kein Fremdartefakt mehr.

## [0.2.2] - 2026-11-26

### Behoben
- Leere `patches.txt` ergänzt. bench erkennt einen App-Ordner nur mit `hooks.py`, `modules.txt`
  und `patches.txt` als Frappe-App (`bench/utils/__init__.py`, `paths_in_app`); ohne die Datei
  fehlte die App beim Image-Bau in `sites/apps.txt`, `bench build` legte keinen Verweis
  `assets/erpnext_gdpdu_export` an, und `/assets/erpnext_gdpdu_export/images/logo.svg` antwortete
  mit 404 (Desk-Kachel ohne Logo). Zur Laufzeit lief die App trotzdem, weil der Container die
  `apps.txt` aus dem Ordnerinhalt neu schreibt.

## [0.2.1] - 2026-11-26

### Hinzugefügt
- Breadcrumb „Alle Apps“ (Link auf `/desk`) vor dem Titel der GDPdU-Export-Einstellungen; Frappe 16
  zeigt für Single-DocTypes sonst nur den Titel ohne Weg zurück zur Desk-Startseite.

## [0.2.0] - 2026-11-26

### Hinzugefügt
- Schild-Logo (`app_logo_url`) und mitgelieferte Desktop-Kachel „GoBD-Export“ für die
  Desk-Startseite von Frappe v16; die Kachel zeigt das Logo statt des Anfangsbuchstabens.

## [0.1.0] - 2026-09-05

### Hinzugefügt
- **Phase 1 — Formatkern:** deklarative Tabellendefinitionen (`gdpdu/schema.py`)
  als einzige Wahrheitsquelle für CSV-Writer und index.xml-Generator;
  Formatierung nach KONZEPT.md §2 (`gdpdu/formats.py`), VariableLength-CSV
  (`gdpdu/csv_writer.py`), index.xml-Erzeugung (`gdpdu/index_xml.py`) sowie
  DTD-Zugriff und -Validierung (`gdpdu/dtd.py`).
- **Phase 2 — Extraktion:** nur lesende Extraktoren für Buchungsjournal
  (chunked über GL Entry), Kontenplan, Debitoren, Kreditoren und
  Steuerkennzeichen; Prüfprotokoll mit Zeilenzahlen, Soll-/Haben-Summen und
  Warnungen in Klartext (`gdpdu/protocol.py`).
- **Phase 3 — Bedienung:** DocTypes *GDPdU Export* und *GDPdU Export Settings*,
  Paketierung als ZIP inkl. `pruefprotokoll.txt` und `LIESMICH.txt`
  (`gdpdu/package.py`), Hintergrund-Job mit Fortschrittsanzeige, Arbeitsbereich
  *GoBD-Export*, deutschsprachige Oberfläche mit Geschäftsjahr-Vorbelegung,
  Statusführung und Download-Knopf.
- Tests: 66 Unit-Tests ohne Site (laufen in der CI mit) und 14 Integrationstests
  gegen eine ERPNext-v15-Site; die erzeugte index.xml wird gegen die
  Original-DTD validiert.

- **Phase 4 — Belegebene:** Ausgangs- und Eingangsrechnungen inkl. Positionen,
  Zahlungen mit Zuordnung zum ausgeglichenen Beleg sowie offene Posten der
  Debitoren und Kreditoren zum Stichtag (aus dem Journal über `against_voucher`
  gerechnet, nicht aus dem tagesaktuellen Saldo). Insgesamt 13 Tabellen.
- **Stufe 3 — Anlagenbuchhaltung:** Anlagenverzeichnis zum Stichtag
  (Anschaffungskosten, Abschreibungsparameter, kumulierte Abschreibung,
  Buchwert, Konten der Anlagenklasse) und Abschreibungszeilen des Zeitraums
  mit Kennzeichen, ob sie bereits gebucht sind. Insgesamt 15 Tabellen.
- Kompatibilität mit **ERPNext/Frappe v15 und v16** aus einer Codebasis, beide
  Versionen vollständig verprobt (siehe KOMPATIBILITAET.md).
- Prüfprotokoll warnt, wenn die Systemzeitzone außerhalb Europas liegt —
  Erfassungszeiten würden sonst verschoben im Export stehen.

### Geändert
- **Lizenz von MIT auf AGPL-3.0** umgestellt — einheitlich mit dem Schwester-Repo
  `qonto_banking` und dem ERPNext-Ökosystem. Betrifft `license.txt`, `hooks.py`,
  `pyproject.toml` und die README.
- Repository nach dem Muster von `qonto_banking` überarbeitet: README mit Badges,
  Entscheidungs- und Troubleshooting-Tabellen, ausführlichem Haftungsabschnitt und
  kommerziellem Support; dazu SECURITY.md, CODE_OF_CONDUCT.md, Issue- und
  PR-Vorlagen, dependabot, `.editorconfig` und `.gitattributes`.
- CI führt die Server-Tests jetzt als Matrix über ERPNext v15 und v16 aus, zusätzlich
  zu Lint und dem Formatkern ohne Site.
- SPEC.md präzisiert: Elementreihenfolge der DTD, Schlüsselspalten zuerst,
  kein ForeignKey auf `Gegenpartei` (dynamisch Debitor/Kreditor), Umgang mit
  doppelten Kontoschlüsseln, Paketinhalt.
- Stufe 2 ist **nicht abwählbar** (Abweichung vom ursprünglichen Konzept mit
  Checkboxen): Den Prüfungsumfang bestimmt die Betriebsprüfung, nicht der
  Steuerpflichtige — Begründung in KONZEPT.md §3.
- Debitoren/Kreditoren enthalten zusätzlich Parteien mit offenem Posten zum
  Stichtag, damit jede Referenz der OPOS-Tabellen auflösbar bleibt.
- CI führt zusätzlich die Unit-Tests des Formatkerns und `ruff format --check` aus.

### Bekannt
- Noch keine Verprobung mit IDEA; steht vor der Freigabe als Version 1.0 an.
- Lohnabrechnungsdaten bleiben außen vor (dafür gibt es die DLS).

## Phase 0

### Hinzugefügt
- Konzept (KONZEPT.md), Maßnahmenplan, SPEC (Feldmapping MVP),
  Arbeitsanweisungen, Frappe-App-Gerüst, CI- und pre-commit-Grundlage.
