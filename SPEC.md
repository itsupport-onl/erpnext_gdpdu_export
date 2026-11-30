# SPEC — Datenmodell und Feldmapping

Verbindliche Referenz für Implementierung und Tests. Formatregeln: siehe
KONZEPT.md §2. Änderungen am Export **immer zuerst hier** nachziehen.

Alle Tabellen: VariableLength, UTF-8, `;`, CRLF, Kopfzeile (Range From=2),
DecimalSymbol `,`, DigitGroupingSymbol `.` (nur Deklaration — Daten enthalten
keine Tausendertrenner), Datum `YYYYMMDD`, Beträge Numeric Accuracy 2.

## Stichtagsprinzip bei Stornierungen

Maßgeblich ist der Buchungsstand am Ende des Zeitraums („bis“, Stichtag). ERPNext
storniert im klassischen Hauptbuch, indem es die GL Entries des Belegs mit
`is_cancelled = 1` markiert und Gegenbuchungen mit demselben Buchungsdatum und derselben
Markierung einfügt (`remarks` „On cancellation of …“); den Stornozeitpunkt verrät nur
deren `creation`. Daraus folgt für alle Tabellen:

- Ein Beleg, der **bis zum Stichtag** storniert wurde, erscheint nicht — wie in den
  Hauptbuchberichten von ERPNext (Original und Gegenbuchung heben sich auf).
- Ein Beleg, der **erst nach dem Stichtag** storniert wurde, war zum Stichtag gebucht und
  bleibt mit seinen ursprünglichen Buchungen im Journal, in den offenen Posten, bei den
  Geschäftspartnern mit Bewegung und auf Belegebene (Rechnungen, Zahlungen,
  Zahlungszuordnungen). Seine Gegenbuchungen gehören nicht in den Zeitraum.
- Im Journal gilt das **je Buchungszeile**, nicht je Beleg: Eine Zahlung auf separatem
  Anzahlungskonto wird in Teilen storniert — die Zeilen einer Zuordnung beim Lösen der
  Zuordnung (ERPNext storniert dabei nur die Zeilen derselben `voucher_detail_no`, der
  Referenzzeile der Zahlung), der Rest beim Storno des Belegs. Jede Gegenbuchung trägt die
  Zeilenkennung der Zeile, die sie aufhebt; die früheste Gegenbuchung desselben Belegs mit
  derselben Kennung datiert den Storno der Zeile (eine beim Buchen zusammengeführte Zeile
  trägt die Kennung ihres ersten Teils; Journalbelege tragen nur `reference_detail_no`,
  bei Rechnungsreferenzen leer, und werden stets als Ganzes storniert). Fehlt eine
  Gegenbuchung mit der Kennung, gilt der Storno des Belegs (letzte Gegenbuchung). So
  stimmt der Journalsaldo eines Personenkontos an jedem Stichtag mit der Summe seiner
  offenen Posten überein — bei zwei Nachkommastellen; bei einer Währung mit drei
  Nachkommastellen rendert das Journal jede Zeile auf zwei Stellen (Genauigkeit des
  Schemas), sodass gerundete Zeilen um Cent von der gerundeten Summe abweichen können.
- Ohne auffindbare Gegenbuchung bleibt ein als storniert markierter Beleg ausgeblendet.

Mit dem unveränderlichen Hauptbuch von ERPNext v16 (*Accounts Settings → Enable Immutable
Ledger*) bleiben Original und Gegenbuchung aktiv (`is_cancelled = 0`) und die Gegenbuchung
trägt das Stornodatum; sie erscheint dann als reguläre Buchung im Journal ihres Zeitraums.
Der Stornozeitpunkt wird in beiden Modi gleich bestimmt: an den Gegenbuchungen mit dem
Vermerk „On cancellation of …“ (Anlagezeit), unabhängig von `is_cancelled`. Damit bleibt
die Belegebene (Rechnungen, Zahlungen) in beiden Modi deckungsgleich mit dem Journal.
Im klassischen Hauptbuch tragen die Gegenbuchungen das ursprüngliche
Buchungsdatum, sodass ein zeitraumübergreifender Storno in keinem späteren Zeitraum als
Buchung erscheint — ERPNext selbst zeigt ihn dort ebenfalls nicht.

## journal.csv — Buchungsjournal

Quelle: `GL Entry`, Filter `company`, `posting_date` in [von, bis],
zum Stichtag gebucht (siehe Stichtagsprinzip). Sortierung: `posting_date, creation, name`.

| Spalte | Typ | Quelle (GL Entry) | Bemerkung |
|---|---|---|---|
| JournalID | AlphaNumeric, PK | `name` | eindeutig |
| Buchungsdatum | Date YYYYMMDD | `posting_date` | |
| Belegdatum | Date YYYYMMDD | `posting_date` | GL Entry führt kein eigenes Belegdatum; Verfeinerung mit Stufe 2 |
| Belegart | AlphaNumeric | `voucher_type` | Sales Invoice, Journal Entry, … |
| Belegnummer | AlphaNumeric | `voucher_no` | Verknüpfung zur Belegebene |
| Konto | AlphaNumeric, FK→kontenplan | `account` → `Account.account_number` (Fallback: Kontoname) | |
| Kontobezeichnung | AlphaNumeric | `Account.account_name` | Redundanz gewollt (Prüferkomfort) |
| Soll | Numeric(2) | `debit` | in Company-Währung |
| Haben | Numeric(2) | `credit` | |
| Waehrung | AlphaNumeric | Company default currency | konstant je Export |
| GegenparteiTyp | AlphaNumeric | `party_type` | Customer/Supplier/Employee/leer |
| Gegenpartei | AlphaNumeric | `party` | siehe Hinweis unten |
| Gegenkonto | AlphaNumeric | `against` | Sammelangabe; Kontonamen werden auf Kontoschlüssel übersetzt, mehrere durch Komma getrennt. ERPNext trägt bei Buchungen auf Personenkonten dort die Gegenpartei statt eines Kontos ein — Werte werden unverändert übernommen und in der Spaltenbeschreibung erläutert |
| Buchungstext | AlphaNumeric | `remarks` | bereinigt: CR/LF → Leerzeichen |
| Kostenstelle | AlphaNumeric | `cost_center` | |
| ErfasstAm | Date YYYYMMDD | `creation` | |
| ErfasstUm | AlphaNumeric + Map HH:MM:SS | `creation` (Zeitanteil) | Zeit-Typ gem. Standard v1.6 |
| ErfasstVon | AlphaNumeric | `owner` | GoBD: Nachvollziehbarkeit |

Invariante: Σ Soll = Σ Haben über den gesamten Export (Test + Prüfprotokoll). Das
Prüfprotokoll summiert die je Zeile kaufmännisch auf zwei Nachkommastellen gerundeten
Beträge, also genau die Werte der CSV-Zellen; Summe Soll und Summe Haben entsprechen damit
den Spaltensummen von journal.csv auf den Cent.

**ForeignKeys des Journals.** Deklariert wird nur `Konto → Kontenplan`. Für
`Gegenpartei` ist *kein* ForeignKey deklariert: die Spalte zeigt je nach
`GegenparteiTyp` auf `debitoren` oder `kreditoren` (und bei `Employee` auf keine
der beiden Tabellen). Ein FK auf genau eine Tabelle wäre für die jeweils andere
Hälfte der Zeilen referenziell unauflösbar. Die Zuordnung steht stattdessen in
der Spaltenbeschreibung der index.xml.

**Eindeutigkeit des Kontoschlüssels.** `Konto` ist Primärschlüssel des
Kontenplans. Führen zwei Konten auf denselben Schlüssel (gleiche Kontonummer
oder — beim Fallback — gleiche Bezeichnung), verwendet der Export für das
zweite Konto den vollständigen ERPNext-Kontonamen und protokolliert eine
Warnung. Journal und Kontenplan benutzen dieselbe Zuordnung, bleiben also
konsistent.

## kontenplan.csv — Sachkonten

Quelle: `Account`, Filter `company`. Nur Konten mit Bewegungen im Zeitraum
**plus** deren Elternkonten? → Nein: vollständiger Kontenplan der Company
(einfacher, prüferfreundlich). `is_group` wird mit exportiert.

| Spalte | Typ | Quelle | Bemerkung |
|---|---|---|---|
| Konto | AlphaNumeric, PK | `account_number`, Fallback `account_name` | Warnung im Protokoll bei Fallback |
| Kontobezeichnung | AlphaNumeric | `account_name` | |
| Kontotyp | AlphaNumeric | `account_type` | |
| Wurzeltyp | AlphaNumeric | `root_type` | Asset/Liability/Income/Expense/Equity |
| IstGruppe | AlphaNumeric + Map 0→Nein,1→Ja | `is_group` | Map-Element demonstrieren |
| Waehrung | AlphaNumeric | `account_currency` | |

## debitoren.csv / kreditoren.csv

Quelle: `Customer` / `Supplier` (alle mit Journalbewegung im Zeitraum),
primäre Adresse via Dynamic Link (`customer_primary_address` bzw. erste
Address mit `is_primary_address`).

| Spalte | Typ | Quelle |
|---|---|---|
| Kennung | AlphaNumeric, PK | `name` |
| Name | AlphaNumeric | `customer_name` / `supplier_name` |
| Strasse | AlphaNumeric | `Address.address_line1` (+2) |
| PLZ | AlphaNumeric | `Address.pincode` |
| Ort | AlphaNumeric | `Address.city` |
| Land | AlphaNumeric | `Address.country` |
| UStIdNr | AlphaNumeric | `tax_id` |

## steuerkennzeichen.csv

Quelle: Steuerkonten (`Account.account_type = 'Tax'`) angereichert um Sätze aus
`Sales Taxes and Charges Template` / `Purchase Taxes and Charges Template`.

| Spalte | Typ | Quelle |
|---|---|---|
| Steuerkonto | AlphaNumeric, PK, FK→kontenplan | Account |
| Bezeichnung | AlphaNumeric | `account_name` |
| Satz | Numeric(2) | erster Satz > 0 aus Verkaufsvorlage, Einkaufsvorlage, `Account.tax_rate`; sonst 0 für steuerfreie Konten, sonst leer |
| Richtung | AlphaNumeric | `Sales`, `Purchase` oder `Sales+Purchase` (Map erklärt die Werte) |

Konvention für den Satz (ERP-104): ERPNext unterscheidet „kein Satz“ nicht von 0 %
(`Account.tax_rate` ist NOT NULL mit Default 0; die SKR03-Standardvorlagen enthalten
Zeilen mit 0 %). Deshalb zählt 0 nie als Satz. Ein Satz > 0 im Konto schlägt eine
0-%-Vorlagenzeile. Echte 0-%-Konten stehen in den GDPdU Company Settings unter
„Steuerfreie Steuerkonten (0 %)“ (Kindtabelle `GDPdU Tax Exempt Account`) und werden
mit 0,00 exportiert. Jedes andere Steuerkonto ohne Satz > 0 bleibt leer und erzeugt die
Protokollwarnung `missing_tax_rate`.

## index.xml — Rahmen

```
DataSet
├─ Version        1.0 (Version der Datenlieferung, nicht des Standards)
├─ DataSupplier   Name=Mandantenname, Location=Ort (beides aus GDPdU Company
│                 Settings der Company; ohne Datensatz: Company-Name und Ort
│                 der Company-Adresse, sonst Land),
│                 Comment="GoBD-Datentraegerueberlassung <Zeitraum>, erstellt
│                 mit erpnext_gdpdu_export <version>; Steuernummer …;
│                 Kontenrahmen …; Beraternummer …; Mandantennummer …;
│                 <zusätzlicher Hinweis>" (nur gepflegte Angaben)
└─ Media Name="Export"
   └─ je Tabelle: Table{URL, Name, Description, Validity(Range=Zeitraum,
      Format YYYYMMDD), UTF8, DecimalSymbol, DigitGroupingSymbol,
      Range From=2, VariableLength{Keys, Columns, ForeignKeys}}
```

DOCTYPE: `<!DOCTYPE DataSet SYSTEM "gdpdu-01-08-2002.dtd">` — Dateiname der DTD
bleibt aus Kompatibilitätsgründen der historische, auch für Standard v1.6.

Elementreihenfolge (bindend, aus der DTD):

```
Table          (URL, Name?, Description?, Validity?, UTF8?,
                (DecimalSymbol, DigitGroupingSymbol)?, SkipNumBytes?, Range?,
                Epoch?, (VariableLength | FixedLength))
VariableLength (ColumnDelimiter?, RecordDelimiter?, TextEncapsulator?,
                ((VariablePrimaryKey+, VariableColumn*) | (VariableColumn+)),
                ForeignKey*)
VariableColumn (Name, Description?, (Numeric | (AlphaNumeric, MaxLength?) | Date), Map*)
DataSupplier   (Name, Location, Comment)   — alle drei Pflicht
ForeignKey     (Name+, References)         — References = <Name> der Zieltabelle
```

Daraus folgt: **Schlüsselspalten müssen die ersten Spalten der CSV sein**, weil
`VariablePrimaryKey` positionsbezogen vor `VariableColumn` steht. Das Schema
erzwingt das (`Table.__post_init__`).

`RecordDelimiter` wird als `&#13;&#10;` geschrieben — ein literales CR würde von
jedem XML-Parser zu LF normalisiert.

Beschreibungstexte in der index.xml sind bewusst ASCII (keine Umlaute), damit
ältere IDEA-Versionen nicht darüber stolpern; die Nutzdaten in den CSVs sind
UTF-8 mit Umlauten.

## Paketinhalt

| Datei | Zweck | in index.xml deklariert |
|---|---|---|
| `index.xml` | Beschreibung aller Tabellen | — |
| `gdpdu-01-08-2002.dtd` | DTD (Fremdartefakt, siehe KONZEPT.md §7.1) | — |
| `*.csv` | Nutzdaten | ja |
| `pruefprotokoll.txt` | Zeilenzahlen, Summen, Warnungen | nein |
| `LIESMICH.txt` | Klartext-Erläuterung für Anwender und Prüfer | nein |

## Stufe 2 — Belegebene, Zahlungen, offene Posten

**Nicht abwählbar.** Die GoBD (Rz. 159) verlangen die Daten der
Finanzbuchhaltung *und aller Vor- und Nebensysteme mit aufzeichnungs- und
aufbewahrungspflichtigen Unterlagen*; Aus- und Eingangsrechnungen sind nach
§ 147 Abs. 1 AO aufbewahrungspflichtig. Der Umfang ist damit nicht Wahl des
Steuerpflichtigen. Tabellen ohne Daten werden als CSV mit reiner Kopfzeile
exportiert (z. B. wenn ein Betrieb keine Rechnungen in ERPNext schreibt).

Beträge: Spalten ohne Zusatz stehen in **Belegwährung**, Spalten mit dem Zusatz
`…Firmenwaehrung` in der Währung des Unternehmens (dieselbe wie im Journal).

### ausgangsrechnungen.csv

Quelle: `Sales Invoice`, Filter `company`, zum Stichtag gebucht (`docstatus = 1` oder erst
nach dem Stichtag storniert, siehe Stichtagsprinzip), `posting_date` in [von, bis].
Sortierung: `posting_date, name`.

| Spalte | Typ | Quelle | Bemerkung |
|---|---|---|---|
| Belegnummer | AlphaNumeric, PK | `name` | identisch mit `journal.Belegnummer` |
| Belegdatum | Date | `posting_date` | |
| Faelligkeit | Date | `due_date` | |
| Debitor | AlphaNumeric, FK→Debitoren | `customer` | |
| DebitorName | AlphaNumeric | `customer_name` | |
| Waehrung | AlphaNumeric | `currency` | |
| Wechselkurs | Numeric(6) | `conversion_rate` | 1 bei Firmenwährung |
| Netto | Numeric(2) | `net_total` | |
| Steuer | Numeric(2) | `total_taxes_and_charges` | |
| Brutto | Numeric(2) | `grand_total` | |
| NettoFirmenwaehrung | Numeric(2) | `base_net_total` | |
| SteuerFirmenwaehrung | Numeric(2) | `base_total_taxes_and_charges` | |
| BruttoFirmenwaehrung | Numeric(2) | `base_grand_total` | |
| IstGutschrift | AlphaNumeric + Map 0→Nein,1→Ja | `is_return` | |
| Status | AlphaNumeric | `status` | |
| Buchungstext | AlphaNumeric | `remarks` | CR/LF bereinigt |
| ErfasstAm / ErfasstUm / ErfasstVon | Date / AlphaNumeric / AlphaNumeric | `creation`, `owner` | wie Journal |

### ausgangsrechnungen_positionen.csv

Quelle: `Sales Invoice Item` der oben exportierten Belege.

| Spalte | Typ | Quelle |
|---|---|---|
| PositionsID | AlphaNumeric, PK | `name` (Zeilen-ID) |
| Belegnummer | AlphaNumeric, FK→Ausgangsrechnungen | `parent` |
| Position | Numeric(0) | `idx` |
| Artikel | AlphaNumeric | `item_code` |
| Bezeichnung | AlphaNumeric | `item_name` |
| Menge | Numeric(3) | `qty` |
| Einheit | AlphaNumeric | `uom` |
| Einzelpreis | Numeric(2) | `rate` |
| Netto | Numeric(2) | `net_amount` |
| NettoFirmenwaehrung | Numeric(2) | `base_net_amount` |
| Ertragskonto | AlphaNumeric, FK→Kontenplan | `income_account` |
| Kostenstelle | AlphaNumeric | `cost_center` |
| Steuervorlage | AlphaNumeric | `item_tax_template` |

### eingangsrechnungen.csv

Quelle: `Purchase Invoice`, Filter analog. Zusätzlich zur Ausgangsseite:

| Spalte | Typ | Quelle | Bemerkung |
|---|---|---|---|
| Kreditor | AlphaNumeric, FK→Kreditoren | `supplier` | |
| KreditorName | AlphaNumeric | `supplier_name` | |
| LieferantenBelegnummer | AlphaNumeric | `bill_no` | Rechnungsnummer des Lieferanten |
| LieferantenBelegdatum | Date | `bill_date` | |

Übrige Spalten wie `ausgangsrechnungen.csv`.

### eingangsrechnungen_positionen.csv

Wie die Ausgangsseite, statt `Ertragskonto` das **Aufwandskonto**
(`expense_account`, FK→Kontenplan).

### zahlungen.csv

Quelle: `Payment Entry`, Filter `company`, zum Stichtag gebucht (wie Rechnungen),
`posting_date` in [von, bis].

| Spalte | Typ | Quelle | Bemerkung |
|---|---|---|---|
| Zahlungsnummer | AlphaNumeric, PK | `name` | |
| Buchungsdatum | Date | `posting_date` | |
| Zahlungsart | AlphaNumeric + Map | `payment_type` | Receive→Eingang, Pay→Ausgang, Internal Transfer→Umbuchung |
| GegenparteiTyp | AlphaNumeric | `party_type` | |
| Gegenpartei | AlphaNumeric | `party` | siehe Hinweis beim Journal |
| KontoVon | AlphaNumeric, FK→Kontenplan | `paid_from` | |
| KontoNach | AlphaNumeric, FK→Kontenplan | `paid_to` | |
| Betrag | Numeric(2) | `paid_amount` | |
| Waehrung | AlphaNumeric | `paid_from_account_currency` | |
| BetragFirmenwaehrung | Numeric(2) | `base_paid_amount` | |
| Referenz | AlphaNumeric | `reference_no` | Beleg-/Transaktionsnummer der Bank |
| Referenzdatum | Date | `reference_date` | |
| Buchungstext | AlphaNumeric | `remarks` | |
| ErfasstAm / ErfasstUm / ErfasstVon | | `creation`, `owner` | |

### zahlungszuordnungen.csv

Quelle: `Payment Entry Reference` der exportierten Zahlungen — beantwortet die
Prüferfrage „welche Zahlung tilgt welche Rechnung".

| Spalte | Typ | Quelle |
|---|---|---|
| ZuordnungsID | AlphaNumeric, PK | `name` |
| Zahlungsnummer | AlphaNumeric, FK→Zahlungen | `parent` |
| Belegart | AlphaNumeric | `reference_doctype` |
| Belegnummer | AlphaNumeric | `reference_name` |
| ZugeordneterBetrag | Numeric(2) | `allocated_amount` |

### opos_debitoren.csv / opos_kreditoren.csv

Offene Posten **zum Stichtag „bis"**, aus dem Zahlungs-Hauptbuch gerechnet (`Payment
Ledger Entry`, nicht aus dem tagesaktuellen Saldo der Belege): Summe `amount` je Partei,
Beleg und Konto über **alle** Zeilen mit `posting_date <= bis` — auch die entkoppelten
(`delinked`) Zeilen stornierter Belege samt ihren Gegenbuchungen, die sich gegenseitig
aufheben —, **zuzüglich** der Rückgängigmachung jeder Gegenbuchung, die erst nach dem
Stichtag entstanden ist (Stichtagsprinzip je Storno-Ereignis). Erkannt werden diese an
den Stornozeilen des Hauptbuchs (`GL Entry` mit `is_cancelled = 1` und Belegtext „On
cancellation of“, `DATE(creation) > bis`): Zu jeder Gegenbuchung des Zahlungs-Hauptbuchs
schreibt ERPNext in derselben Transaktion eine Hauptbuch-Stornozeile mit demselben Konto,
derselben Partei und demselben Betrag; sie wird mit umgekehrtem Vorzeichen addiert. Die
Gegenbuchungen des Zahlungs-Hauptbuchs selbst tragen kein Kennzeichen und sind von den
Originalen weder an Merkmalen noch an Anzahl, Betrag oder Reihenfolge zu unterscheiden
(Zusammenführung beim Buchen, aber nicht beim Storno; Teilentkopplung von Anzahlungen),
deshalb werden sie nicht erraten. Der Zielbeleg stammt aus der Hauptbuch-Stornozeile; hat
ERPNext ihn dort geleert (Referenz entfernt: Rechnung storniert oder Zuordnung gelöst),
aus der zugehörigen Zeile des Zahlungs-Hauptbuchs (gleiches Konto, gleiche Partei,
gleicher Betrag und gleiche Zeilenkennung `voucher_detail_no` — die Referenzzeile der
Zahlung bei Anzahlungszuordnungen, leer bei klassischen Zahlungszeilen und bei
Journalbelegen; ERPNext leert sie nicht). Jede Hauptbuchzeile des Belegs, Original wie
Gegenbuchung, hat genau eine solche Zeile; von den Zeilen des Zahlungs-Hauptbuchs, die
einen Zielbeleg nennen, sind so viele vergeben, wie Hauptbuchzeilen derselben Gruppe ihn
noch nennen (eine klassische Zahlung auf zwei gleich hohe Rechnungen, storniert und danach
um eine Rechnung bereinigt: die noch genannte Rechnung gehört zur Zeile, die sie nennt, die
geleerte Zeile zur stornierten Rechnung). Bleibt genau ein Zielbeleg, ist er es; bleibt
keiner oder bleiben mehrere (beide Rechnungen storniert; ein Journalbeleg, der Rechnungen
gegen gleich hohe eigenständige Gutschriften verrechnet und mit allen vier Belegen
storniert wird), ist die Zuordnung aus ERPNext nicht mehr ableitbar: Die Stornozeile wird
dann unter dem eigenen Beleg mit dem Zusatz „(Zuordnung ungeklärt)“ geführt — diese Zeile
bleibt auch bei einem Saldo von 0,00 stehen, etwa wenn sich Korrekturen beider Vorzeichen
aufheben —, die betroffenen Rechnungen erscheinen einzeln als offen, der Parteisaldo
bleibt vollständig, und das Protokoll warnt (`unresolved_allocation`, abgeleitet aus den
ungeklärten Stornozeilen selbst, nicht aus den verbleibenden offenen Posten) — der Export
gilt insoweit nicht als vollständig zugeordnet. Die Stornozeilen werden mit ihrem
gebuchten, ungerundeten Betrag zurückgerechnet (Zeilen werden beim Abgleich auf sechs
Stellen verglichen); erst der fertige Saldo wird gerundet, auf die Währungsgenauigkeit der
Site (von Frappe selbst für `GL Entry.debit` ermittelt, wie im Hauptbuch von ERPNext:
`currency_precision` der Systemeinstellungen, sonst die Stellen des Zahlenformats; eine
ausdrückliche `0` gilt ab Frappe 16.50.0 (frappe/frappe#42083), v15 und frühere
v16-Releases lesen sie als nicht gesetzt — der Export folgt darin der installierten
Frappe-Version, ohne eigene Versionsweiche), sodass Ausgleiche wie 40,006 + 79,006 gegen
119,012 exakt aufgehen. Mehrere Zuordnungen einer Zahlung auf denselben Beleg sind eigene
Referenzzeilen mit eigener Kennung und eigenen Hauptbuchzeilen; eine Teilentkopplung
storniert nur die Zeilen ihrer Kennung. Im unveränderlichen Hauptbuch (v16) sind die
Gegenbuchungen lebende Zeilen mit dem Stornodatum als Buchungsdatum und brauchen keine
Korrektur.

Jede Zuordnung und jede Rückgängigmachung zählt damit ab dem Zeitpunkt, zu dem sie gebucht
wurde: Wird eine Anzahlung auf separatem Anzahlungskonto erst Rechnung A zugeordnet, die
Zuordnung nach dem Stichtag gelöst und die Zahlung später storniert, so gilt zum Stichtag
die Zuordnung zu A (Lösung erst danach), zu einem Stichtag zwischen Lösung und Storno
die aktuelle Zuordnung, danach keine. Der Storno des Belegs ist die letzte Stornozeile
(`MAX(creation)`), nicht die erste.

Das ist eine Datumsregel, kein chronologischer Kenntnisstand (Entscheidung Jan Kube,
Option A): Maßgeblich sind Buchungs- bzw. Wirksamkeitsdatum einer Zuordnung — ERPNext
erlaubt rückwirkende Wirksamkeitsdaten (`reconcile_effect_on`, `get_reconciliation_effect_date`)
— und die Anlagezeit ihrer Aufhebung; überholte Zuordnungen werden nicht pauschal
ausgeblendet. Überlappen so Zuordnung A und B rückwirkend, bevor ihre Aufhebungen zählen,
weist das Anzahlungskonto zum Stichtag einen Sollsaldo in Höhe der Zahlung aus (im Test:
+119,00 auf 1495), und beide Rechnungen gelten als ausgeglichen. Der Test
`test_advance_relinked_to_another_invoice_before_the_cancellation` beschreibt diese Regel
und gleicht je Stichtag den Journalsaldo der Konten 1400 und 1495 mit der Summe der offenen
Posten ab.

Maßgebliches Finanzbuch, `party_type = Customer` bzw. `Supplier` und `account_type`
`Receivable` bzw. `Payable`. ERPNext vorzeichnet `amount` je Kontotyp (Debitoren:
Soll−Haben, Kreditoren: Haben−Soll), positiv ist offen. Zeilen mit Saldo 0,00 entfallen,
außer sie tragen den Zusatz „(Zuordnung ungeklärt)“.

Warum das Zahlungs-Hauptbuch und nicht `GL Entry`: Wird eine Zahlung erst nachträglich
einer Rechnung zugeordnet (Payment Reconciliation), baut ERPNext nur das Zahlungs-Hauptbuch
neu auf; `against_voucher` der GL Entries bleibt stehen. Aus dem Journal gerechnet
erschienen Rechnung und Zahlung dann weiter als +100/−100 offen, obwohl
`zahlungszuordnungen.csv` die Verrechnung bereits enthält. Die Zuordnung zählt zum
Buchungsdatum der Zahlung, unabhängig davon, wann verrechnet wurde — wie in den
ERPNext-Berichten „Accounts Receivable/Payable“ zu einem Stichtag und wie in
`zahlungszuordnungen.csv`; der Saldo je Partei ist davon unberührt.

**Beleg** ist `against_voucher_no` (Zahlung/Gutschrift → Rechnung, sonst der Beleg selbst),
aber nur, wenn die Zielrechnung zum Stichtagsbestand gehört: eigene Zeile derselben
Partei und desselben Kontos innerhalb der exportierten Finanzbücher (maßgebliches Buch und
Zeilen ohne Buch, wie in der Hauptabfrage) mit `posting_date <= bis`, zum Stichtag nicht
storniert. Eine Rechnung ohne Finanzbuch und ihre ausgleichende Journalbuchung im
Standardbuch gehören damit zusammen. Eine Vorauszahlung, die erst später einer nach dem Stichtag gebuchten Rechnung
zugeordnet wurde, steht unter ihrer eigenen Zahlungsnummer und Belegart — wie in den
ERPNext-Berichten Accounts Receivable/Payable.

| Spalte | Typ | Quelle | Bemerkung |
|---|---|---|---|
| Partei | AlphaNumeric, PK, FK→Debitoren/Kreditoren | `party` | |
| Beleg | AlphaNumeric, PK | `against_voucher_no`, sonst `voucher_no` | Zielrechnung nur, wenn sie zum Stichtagsbestand gehört |
| Konto | AlphaNumeric, PK, FK→Kontenplan | `account` | |
| Belegart | AlphaNumeric | `against_voucher_type`, sonst `voucher_type` | |
| Belegdatum | Date | frühestes `posting_date` der Gruppe | |
| OffenerBetrag | Numeric(2) | Σ `amount` | positiv = offen |
| Waehrung | AlphaNumeric | Firmenwährung | |
| Stichtag | Date | Exportende „bis" | in jeder Zeile, damit der Bezug eindeutig ist |

Der Beschreibungsstandard erlaubt mehrere `VariablePrimaryKey`-Spalten; die drei
Schlüsselspalten stehen deshalb am Anfang der Datei.

## Stufe 3 — Anlagenbuchhaltung

Ebenfalls **nicht abwählbar**: Die GoBD (Rz. 159) nennen die Anlagenbuchhaltung
ausdrücklich neben der Finanzbuchhaltung.

### anlagegueter.csv

Quelle: `Asset`, Filter `company`, `docstatus = 1`, `purchase_date <= bis` und
(kein Abgang **oder** Abgang `>= von`) — also alle Anlagen, die im Zeitraum zum
Bestand gehörten, inklusive der Abgänge. Konten aus `Asset Category Account` der
Company.

**Maßgebliches Finanzbuch.** ERPNext kann eine Anlage in mehreren Finanzbüchern parallel
abschreiben (etwa Handels- und Steuerbilanz). Der Export mischt die Bücher nicht:
maßgeblich ist das **Standard-Finanzbuch des Unternehmens** (`Company.default_finance_book`).
Abschreibungsparameter, `KumulierteAbschreibung` und `BuchwertStichtag` stammen aus der
Zeile von `Asset Finance Book` mit diesem Finanzbuch; fehlt sie, aus der Zeile ohne
Finanzbuch, sonst aus der ersten Zeile. Gebuchte Abschreibungen werden nur aus dem
`Asset Depreciation Schedule` desselben Finanzbuchs summiert. Führt eine Anlage weitere
Bücher, meldet das Prüfprotokoll `multiple_finance_books`; `abschreibungen.csv` enthält die
Zeilen aller Bücher (Spalte `Finanzbuch`).

Dieselbe Regel gilt für das Journal, die Geschäftspartner mit Bewegung und die offenen
Posten: aus `GL Entry` werden die Buchungen des maßgeblichen Finanzbuchs **und** die
Buchungen ohne Finanzbuch exportiert (`IFNULL(finance_book, '') IN ('', Standard)`), so wie
ERPNext selbst Bilanz und GuV filtert. Damit passen Journal und Anlagenwerte zusammen;
Buchungen eines parallelen Finanzbuchs sind kein Teil der Finanzbuchhaltung des Pakets.

| Spalte | Typ | Quelle | Bemerkung |
|---|---|---|---|
| Anlagennummer | AlphaNumeric, PK | `name` | |
| Bezeichnung | AlphaNumeric | `asset_name` | |
| Anlagenklasse | AlphaNumeric | `asset_category` | |
| Artikel | AlphaNumeric | `item_code` | |
| Anschaffungsdatum | Date | `purchase_date` | |
| Inbetriebnahme | Date | `available_for_use_date` | Beginn der Nutzung |
| Anschaffungskosten | Numeric(2) | `gross_purchase_amount` (v15) bzw. `net_purchase_amount` (v16) | dasselbe Feld, in v16 umbenannt |
| AnschaffungskostenGesamt | Numeric(2) | `total_asset_cost` | inkl. nachträglicher Anschaffungskosten |
| Menge | Numeric(3) | `asset_quantity` | |
| Finanzbuch | AlphaNumeric | maßgebliches Finanzbuch (s. o.) | leer, wenn das Unternehmen keines führt |
| Abschreibungsmethode | AlphaNumeric | `Asset Finance Book.depreciation_method` | aus dem maßgeblichen Finanzbuch |
| AnzahlAbschreibungen | Numeric(0) | `total_number_of_depreciations` | |
| IntervallMonate | Numeric(0) | `frequency_of_depreciation` | 12 = jährlich |
| Abschreibungsbeginn | Date | `depreciation_start_date` | |
| Restwert | Numeric(2) | `expected_value_after_useful_life` | |
| AbschreibungEroeffnung | Numeric(2) | `opening_accumulated_depreciation` | Übernahme aus Altsystem |
| KumulierteAbschreibung | Numeric(2) | Eröffnung + gebuchte AfA bis Stichtag | nur Zeilen mit Buchungsbeleg, nur das maßgebliche Finanzbuch |
| BuchwertStichtag | Numeric(2) | AnschaffungskostenGesamt − KumulierteAbschreibung | |
| Status | AlphaNumeric | `status` | |
| Abgangsdatum | Date | `disposal_date` | |
| Kostenstelle | AlphaNumeric | `cost_center` | |
| Standort | AlphaNumeric | `location` | |
| Anlagenkonto | AlphaNumeric, FK→Kontenplan | `fixed_asset_account` | |
| AfAKonto | AlphaNumeric, FK→Kontenplan | `depreciation_expense_account` | |
| KumAfAKonto | AlphaNumeric, FK→Kontenplan | `accumulated_depreciation_account` | |
| Stichtag | Date | Exportende „bis" | Bezug von KumulierteAbschreibung und BuchwertStichtag |
| ErfasstAm / ErfasstUm / ErfasstVon | | `creation`, `owner` | |

### abschreibungen.csv

Quelle: `Depreciation Schedule` (Kindtabelle von `Asset Depreciation Schedule`,
`docstatus = 1`, `company`), Filter `schedule_date` in [von, bis]. Geplante, noch
nicht gebuchte Zeilen sind enthalten und über `Gebucht` erkennbar.

| Spalte | Typ | Quelle |
|---|---|---|
| AbschreibungsID | AlphaNumeric, PK | `name` der Zeile |
| Anlagennummer | AlphaNumeric, FK→Anlagegueter | `Asset Depreciation Schedule.asset` |
| Datum | Date | `schedule_date` |
| Betrag | Numeric(2) | `depreciation_amount` |
| KumulierterBetrag | Numeric(2) | `accumulated_depreciation_amount` |
| Belegnummer | AlphaNumeric | `journal_entry` |
| Gebucht | AlphaNumeric + Map 0→Nein,1→Ja | abgeleitet aus `journal_entry` |
| Finanzbuch | AlphaNumeric | `Asset Depreciation Schedule.finance_book` |

### ForeignKeys der Stufe 2 und 3

`positionen.Belegnummer` → Rechnung · `positionen.Ertragskonto`/`Aufwandskonto`
→ Kontenplan · `rechnung.Debitor`/`Kreditor` → Debitoren/Kreditoren ·
`zahlungen.KontoVon`/`KontoNach` → Kontenplan · `zahlungszuordnungen.Zahlungsnummer`
→ Zahlungen · `opos.Konto` → Kontenplan · `opos.Partei` → Debitoren bzw. Kreditoren.

`anlagegueter.Anlagenkonto`/`AfAKonto`/`KumAfAKonto` → Kontenplan ·
`abschreibungen.Anlagennummer` → Anlagegueter.

Bewusst **kein** ForeignKey von `journal.Belegnummer` auf die Rechnungstabellen:
das Journal enthält alle Belegarten, ein FK wäre für Zahlungen, Buchungssätze
usw. referenziell unauflösbar. `zahlungszuordnungen.Belegnummer` bleibt aus dem
gleichen Grund ohne FK (Ziel kann Ausgangs- oder Eingangsrechnung sein).
