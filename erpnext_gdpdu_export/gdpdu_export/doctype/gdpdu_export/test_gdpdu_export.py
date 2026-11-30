"""Integration tests: a complete export package built on own fixtures.

Needs a site: ``bench --site <site> run-tests --app erpnext_gdpdu_export``.

The tests create the company, accounts, parties and bookings they need. The
automatic test records of the linked doctypes are switched off on purpose: they
pull in ERPNext's whole dependency chain, which differs between v15 and v16
(v16 moved Payment Gateway into the separate ``payments`` app).
"""

from __future__ import annotations

import csv
import io
import zipfile
from contextlib import contextmanager
from unittest.mock import patch

import frappe
import frappe.model.meta
import frappe.utils.data
from frappe.model.meta import get_field_precision
from frappe.utils import flt, now_datetime, nowdate

from erpnext_gdpdu_export.gdpdu.dtd import get_dtd, validate_index_xml
from erpnext_gdpdu_export.gdpdu.extractors import ExtractionContext, journal, taxes
from erpnext_gdpdu_export.gdpdu.extractors import assets as asset_extractor
from erpnext_gdpdu_export.gdpdu.extractors.open_items import UNRESOLVED_SUFFIX, currency_precision
from erpnext_gdpdu_export.gdpdu.index_xml import INDEX_FILE_NAME
from erpnext_gdpdu_export.gdpdu.package import PROTOCOL_FILE_NAME, README_FILE_NAME, build_package
from erpnext_gdpdu_export.gdpdu.protocol import Protocol
from erpnext_gdpdu_export.gdpdu.schema import get_tables
from erpnext_gdpdu_export.gdpdu_export.doctype.gdpdu_company_settings.gdpdu_company_settings import (
	ensure_company_settings,
)
from erpnext_gdpdu_export.tests.base import LEGACY_TEST_RUNNER, AppTestCase
from erpnext_gdpdu_export.tests.test_index_xml import substitute_dtd_reason

#: Frappe v16 reads this name; v15 knows the same switch as ``test_ignore``.
IGNORE_TEST_RECORD_DEPENDENCIES = ["Company", "Fiscal Year"]

if LEGACY_TEST_RUNNER:
	test_ignore = IGNORE_TEST_RECORD_DEPENDENCIES

COMPANY = "_Test GDPdU GmbH"
ABBR = "TGDP"
CUSTOMER = "_Test GDPdU Kundin"
SUPPLIER = "_Test GDPdU Lieferant"
ITEM = "_Test GDPdU Leistung"

#: Part payment on the test invoice, so the open item carries a real remainder.
PAYMENT_AMOUNT = 500

ASSET_ITEM = "_Test GDPdU Maschine"
ASSET_CATEGORY = "_Test GDPdU Anlagenklasse"
ASSET_LOCATION = "_Test GDPdU Standort"

#: Anschaffungskosten, davon aus dem Altsystem uebernommene Abschreibung.
ASSET_COST = 10000
ASSET_OPENING_DEPRECIATION = 2000

#: Second asset, depreciated in two finance books in parallel (review 2).
PARALLEL_ASSET_NAME = "_Test GDPdU Fahrzeug"
PARALLEL_ASSET_COST = 6000
#: The company's default finance book: five years; the tax book: three years.
FINANCE_BOOK_DEFAULT = "_Test GDPdU Handelsbilanz"
FINANCE_BOOK_TAX = "_Test GDPdU Steuerbilanz"
#: Second cost centre, for a neutral transfer of a receivable between cost centres.
SECOND_COST_CENTER = "_Test GDPdU Kostenstelle B"
#: Two values of a custom accounting dimension (ERPNext's Branch), for a transfer between them.
BRANCHES = ("_Test GDPdU Filiale Nord", "_Test GDPdU Filiale Sued")
#: Separate account for advances received (Company.book_advance_payments_in_separate_party_account).
ADVANCE_ACCOUNT = ("1495", "Erhaltene Anzahlungen GDPdU", "Asset", "Receivable")

ACCOUNTS = (
	("0490", "Betriebsausstattung GDPdU", "Asset", "Fixed Asset"),
	("0499", "Kumulierte Abschreibung GDPdU", "Asset", "Accumulated Depreciation"),
	("1200", "Bank GDPdU", "Asset", "Bank"),
	("1400", "Forderungen GDPdU", "Asset", "Receivable"),
	("1600", "Verbindlichkeiten GDPdU", "Liability", "Payable"),
	("1776", "Umsatzsteuer GDPdU", "Liability", "Tax"),
	("4830", "Abschreibungen GDPdU", "Expense", "Depreciation"),
	("4980", "Bürobedarf GDPdU", "Expense", ""),
	("8400", "Erlöse GDPdU", "Income", ""),
)


class TestGDPdUExport(AppTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.year = int(nowdate()[:4])
		cls.from_date = f"{cls.year}-01-01"
		cls.to_date = f"{cls.year}-12-31"
		cls.fiscal_year = create_fixtures()
		cls.accounts = {row[0]: create_account(row) for row in ACCOUNTS}
		frappe.db.commit()

	def build(self):
		return build_package(COMPANY, self.from_date, self.to_date)

	def read_package(self, result) -> dict[str, bytes]:
		with zipfile.ZipFile(io.BytesIO(result.content)) as archive:
			return {name: archive.read(name) for name in archive.namelist()}

	def read_csv(self, files: dict[str, bytes], filename: str) -> list[dict]:
		content = files[filename].decode("utf-8")
		self.assertIn("\r\n", content)
		reader = csv.DictReader(io.StringIO(content, newline=""), delimiter=";", quotechar='"')
		return list(reader)

	# ------------------------------------------------------------- package

	def test_package_contains_every_declared_file(self):
		files = self.read_package(self.build())

		self.assertIn(INDEX_FILE_NAME, files)
		self.assertIn(PROTOCOL_FILE_NAME, files)
		self.assertIn(README_FILE_NAME, files)
		for table in get_tables():
			self.assertIn(table.filename, files)

	def test_index_xml_declares_every_file_in_the_package(self):
		files = self.read_package(self.build())
		index = files[INDEX_FILE_NAME].decode("utf-8")

		for table in get_tables():
			self.assertIn(f"<URL>{table.filename}</URL>", index)

	def test_unreadable_dtd_is_reported_in_the_protocol(self):
		"""Review 4: a DTD that cannot be parsed is a warning, not a silent skip."""
		from erpnext_gdpdu_export.gdpdu.dtd import DtdResult
		from erpnext_gdpdu_export.tests.test_index_xml import TRUNCATED_DTD

		broken = DtdResult(content=TRUNCATED_DTD, source="settings")
		with patch("erpnext_gdpdu_export.gdpdu.package.get_dtd", return_value=broken):
			result = self.build()

		self.assertTrue(result.protocol.dtd_included)
		self.assertFalse(result.protocol.validation_performed)
		codes = [warning.code for warning in result.protocol.warnings]
		self.assertIn("validation_skipped", codes)
		self.assertNotIn("invalid_index_xml", codes)

	def test_index_xml_is_valid_against_the_dtd(self):
		dtd = get_dtd()
		if not dtd.content:
			self.skipTest("gdpdu-01-08-2002.dtd is not configured on this site")
		if reason := substitute_dtd_reason(dtd.content):
			self.skipTest(reason)

		files = self.read_package(self.build())
		result = validate_index_xml(files[INDEX_FILE_NAME].decode("utf-8"), dtd.content)
		if not result.performed:
			self.skipTest(result.skipped_reason)
		self.assertTrue(result.valid, "\n".join(result.errors))

	# -------------------------------------------------------------- content

	def test_journal_contains_the_test_bookings(self):
		files = self.read_package(self.build())
		rows = self.read_csv(files, "journal.csv")

		accounts = {row["Konto"] for row in rows}
		self.assertIn("1400", accounts)
		self.assertIn("8400", accounts)
		self.assertIn("1776", accounts)

		# The fixture invoice, not the storno pair of the cancelled test invoices.
		invoice = self.read_csv(files, "ausgangsrechnungen.csv")[0]["Belegnummer"]
		revenue = [row for row in rows if row["Konto"] == "8400" and row["Belegnummer"] == invoice][0]
		self.assertEqual(revenue["Haben"], "1000,00")
		self.assertEqual(revenue["Soll"], "0,00")
		self.assertEqual(revenue["Waehrung"], "EUR")
		self.assertEqual(len(revenue["Buchungsdatum"]), 8)
		self.assertRegex(revenue["ErfasstUm"], r"^\d{2}:\d{2}:\d{2}$")

		receivable = [row for row in rows if row["Konto"] == "1400"][0]
		self.assertEqual(receivable["GegenparteiTyp"], "Customer")
		self.assertEqual(receivable["Gegenpartei"], CUSTOMER)

	def test_debit_equals_credit(self):
		result = self.build()
		self.assertTrue(result.protocol.is_balanced, result.protocol.as_text())
		self.assertGreater(result.protocol.journal_rows, 0)

	def test_chunked_reading_returns_the_same_journal(self):
		# The journal is paged by (posting_date, creation, name); a small chunk
		# size must not lose, duplicate or reorder rows.
		full = [row["JournalID"] for row in journal.iter_rows(self.context())]
		chunked = [row["JournalID"] for row in journal.iter_rows(self.context(chunk_size=2))]

		self.assertGreater(len(full), 2)
		self.assertEqual(full, chunked)
		self.assertEqual(len(set(chunked)), len(chunked))

	def context(self, **kwargs) -> ExtractionContext:
		kwargs.setdefault("protocol", Protocol())
		return ExtractionContext(
			company=COMPANY,
			from_date=self.from_date,
			to_date=self.to_date,
			currency="EUR",
			**kwargs,
		)

	def test_chart_of_accounts_uses_account_numbers(self):
		files = self.read_package(self.build())
		rows = self.read_csv(files, "kontenplan.csv")

		by_key = {row["Konto"]: row for row in rows}
		self.assertIn("8400", by_key)
		self.assertEqual(by_key["8400"]["Wurzeltyp"], "Income")
		self.assertEqual(by_key["8400"]["IstGruppe"], "0")
		self.assertEqual(by_key["8400"]["Waehrung"], "EUR")

	def test_customers_and_suppliers_with_movements_are_exported(self):
		files = self.read_package(self.build())

		customers = self.read_csv(files, "debitoren.csv")
		self.assertEqual([row["Kennung"] for row in customers], [CUSTOMER])
		self.assertEqual(customers[0]["Ort"], "Berlin")
		self.assertEqual(customers[0]["PLZ"], "10115")
		self.assertEqual(customers[0]["UStIdNr"], "DE123456789")

		suppliers = self.read_csv(files, "kreditoren.csv")
		self.assertEqual([row["Kennung"] for row in suppliers], [SUPPLIER])

	def test_tax_accounts_carry_their_rate(self):
		files = self.read_package(self.build())
		rows = {row["Steuerkonto"]: row for row in self.read_csv(files, "steuerkennzeichen.csv")}

		self.assertIn("1776", rows)
		self.assertEqual(rows["1776"]["Satz"], "19,00")

	def test_tax_rate_convention(self):
		"""ERP-104: 0 is never a rate; explicit rates win; exempt accounts are declared."""
		reduced = create_account(("1771", "Umsatzsteuer 7 % GDPdU", "Liability", "Tax"))
		frappe.db.set_value("Account", reduced, "tax_rate", 7)
		missing = create_account(("1778", "Umsatzsteuer ohne Satz GDPdU", "Liability", "Tax"))
		frappe.db.set_value("Account", missing, "tax_rate", 0)
		exempt = create_account(("1779", "Steuerfrei GDPdU", "Liability", "Tax"))
		frappe.db.set_value("Account", exempt, "tax_rate", 0)

		# Like the SKR03 standard templates: a row with 0 % for an account with 7 %.
		if not frappe.db.exists("Sales Taxes and Charges Template", {"title": "_Test GDPdU Null"}):
			frappe.get_doc(
				{
					"doctype": "Sales Taxes and Charges Template",
					"title": "_Test GDPdU Null",
					"company": COMPANY,
					"taxes": [
						{
							"charge_type": "On Net Total",
							"account_head": account,
							"description": "0 %",
							"rate": 0,
						}
						for account in (reduced, missing)
					],
				}
			).insert()

		settings = frappe.get_doc("GDPdU Company Settings", ensure_company_settings(COMPANY))
		settings.set("tax_exempt_accounts", [{"account": exempt}])
		settings.save()

		def cleanup():
			# The accounts and the template stay: inserting and deleting accounts rebuilds the
			# account tree of the whole site and deadlocks with parallel test runs.
			settings.reload()
			settings.set("tax_exempt_accounts", [])
			settings.save()

		self.addCleanup(cleanup)

		result = self.build()
		rows = {
			row["Steuerkonto"]: row
			for row in self.read_csv(self.read_package(result), "steuerkennzeichen.csv")
		}

		self.assertEqual(rows["1776"]["Satz"], "19,00")
		self.assertEqual(rows["1771"]["Satz"], "7,00")
		self.assertEqual(rows["1771"]["Richtung"], "Sales")
		self.assertEqual(rows["1778"]["Satz"], "")
		self.assertEqual(rows["1779"]["Satz"], "0,00")

		self.assertIn("missing_tax_rate", [warning.code for warning in result.protocol.warnings])

		# Which accounts warn: the protocol keeps only a few samples, so record them all.
		# The standard chart of the test company may hold further tax accounts without rate.
		warned = []

		class RecordingProtocol(Protocol):
			def add_warning(self, code, message, hint="", sample=""):
				if code == "missing_tax_rate":
					warned.append(sample)
				super().add_warning(code, message, hint, sample)

		list(taxes.iter_rows(self.context(protocol=RecordingProtocol())))
		self.assertIn("Umsatzsteuer ohne Satz GDPdU", warned)
		for name in ("Umsatzsteuer GDPdU", "Umsatzsteuer 7 % GDPdU", "Steuerfrei GDPdU"):
			self.assertNotIn(name, warned)

	def test_tax_exempt_accounts_must_be_tax_accounts_of_the_company(self):
		settings = frappe.get_doc("GDPdU Company Settings", ensure_company_settings(COMPANY))
		revenue = frappe.db.get_value("Account", {"company": COMPANY, "account_number": "8400"}, "name")
		settings.set("tax_exempt_accounts", [{"account": revenue}])
		self.assertRaises(frappe.ValidationError, settings.save)

	def test_resolve_rate_ignores_zero(self):
		from erpnext_gdpdu_export.gdpdu.extractors.taxes import resolve_rate

		self.assertEqual(resolve_rate(0, None, 7), 7)
		self.assertEqual(resolve_rate(19, 0, 7), 19)
		self.assertEqual(resolve_rate(None, 16, 0), 16)
		self.assertIsNone(resolve_rate(0, 0, 0))
		self.assertIsNone(resolve_rate(None, None, None))

	# ------------------------------------------------------------ Belegebene

	def test_sales_invoice_is_exported_with_taxes(self):
		files = self.read_package(self.build())
		rows = self.read_csv(files, "ausgangsrechnungen.csv")

		self.assertEqual(len(rows), 1)
		invoice = rows[0]
		self.assertEqual(invoice["Debitor"], CUSTOMER)
		self.assertEqual(invoice["Netto"], "1000,00")
		self.assertEqual(invoice["Steuer"], "190,00")
		self.assertEqual(invoice["Brutto"], "1190,00")
		self.assertEqual(invoice["BruttoFirmenwaehrung"], "1190,00")
		self.assertEqual(invoice["Waehrung"], "EUR")
		self.assertEqual(invoice["Wechselkurs"], "1,000000")
		self.assertEqual(invoice["IstGutschrift"], "0")

	def test_sales_invoice_items_point_to_invoice_and_account(self):
		files = self.read_package(self.build())
		invoice = self.read_csv(files, "ausgangsrechnungen.csv")[0]
		items = self.read_csv(files, "ausgangsrechnungen_positionen.csv")

		self.assertEqual(len(items), 1)
		item = items[0]
		self.assertEqual(item["Belegnummer"], invoice["Belegnummer"])
		self.assertEqual(item["Position"], "1")
		self.assertEqual(item["Artikel"], ITEM)
		self.assertEqual(item["Menge"], "2,000")
		self.assertEqual(item["Einzelpreis"], "500,00")
		self.assertEqual(item["Netto"], "1000,00")
		self.assertEqual(item["Ertragskonto"], "8400")

	def test_purchase_invoice_carries_the_supplier_document(self):
		files = self.read_package(self.build())
		rows = self.read_csv(files, "eingangsrechnungen.csv")

		self.assertEqual(len(rows), 1)
		self.assertEqual(rows[0]["Kreditor"], SUPPLIER)
		self.assertEqual(rows[0]["LieferantenBelegnummer"], "LR-2024-4711")
		self.assertEqual(rows[0]["Netto"], "250,00")
		self.assertEqual(len(rows[0]["LieferantenBelegdatum"]), 8)

		items = self.read_csv(files, "eingangsrechnungen_positionen.csv")
		self.assertEqual(items[0]["Aufwandskonto"], "4980")

	def test_payment_and_its_allocation_are_exported(self):
		files = self.read_package(self.build())
		payments = self.read_csv(files, "zahlungen.csv")

		self.assertEqual(len(payments), 1)
		payment = payments[0]
		self.assertEqual(payment["Zahlungsart"], "Receive")
		self.assertEqual(payment["Gegenpartei"], CUSTOMER)
		self.assertEqual(payment["KontoVon"], "1400")
		self.assertEqual(payment["KontoNach"], "1200")
		self.assertEqual(payment["Betrag"], "500,00")
		self.assertEqual(payment["Referenz"], "BANK-0815")

		allocations = self.read_csv(files, "zahlungszuordnungen.csv")
		self.assertEqual(len(allocations), 1)
		self.assertEqual(allocations[0]["Zahlungsnummer"], payment["Zahlungsnummer"])
		self.assertEqual(allocations[0]["Belegart"], "Sales Invoice")
		self.assertEqual(allocations[0]["ZugeordneterBetrag"], "500,00")

	def test_open_items_show_the_remainder_at_the_key_date(self):
		files = self.read_package(self.build())
		invoice = self.read_csv(files, "ausgangsrechnungen.csv")[0]["Belegnummer"]
		rows = {row["Beleg"]: row for row in self.read_csv(files, "opos_debitoren.csv")}

		self.assertIn(invoice, rows)
		# 1.190,00 Rechnung abzueglich 500,00 Teilzahlung
		self.assertEqual(rows[invoice]["OffenerBetrag"], "690,00")
		self.assertEqual(rows[invoice]["Partei"], CUSTOMER)
		self.assertEqual(rows[invoice]["Konto"], "1400")
		self.assertEqual(rows[invoice]["Belegart"], "Sales Invoice")
		self.assertEqual(rows[invoice]["Stichtag"], self.to_date.replace("-", ""))
		self.assertTrue(all(row["OffenerBetrag"] != "0,00" for row in rows.values()))

	def test_voucher_cancelled_after_the_key_date_stays_in_the_books(self):
		"""Review 5: the books as they stood at the key date, not as ERPNext rewrote them."""
		invoice = create_cancelled_invoice(self.accounts)
		next_year = f"{self.year + 1}-01-01"
		try:
			set_cancellation_time(invoice, f"{next_year} 09:00:00")

			# Cancelled after the key date: booked at the key date on every level.
			result = self.build()
			files = self.read_package(result)
			journal = [row for row in self.read_csv(files, "journal.csv") if row["Belegnummer"] == invoice]
			self.assertEqual(len(journal), 3, journal)
			self.assertFalse(any(row["Buchungstext"].startswith("On cancellation") for row in journal))
			open_items = {row["Beleg"]: row for row in self.read_csv(files, "opos_debitoren.csv")}
			self.assertEqual(open_items[invoice]["OffenerBetrag"], "119,00")
			invoices = {row["Belegnummer"] for row in self.read_csv(files, "ausgangsrechnungen.csv")}
			self.assertIn(invoice, invoices)
			positions = {
				row["Belegnummer"] for row in self.read_csv(files, "ausgangsrechnungen_positionen.csv")
			}
			self.assertIn(invoice, positions)
			self.assertTrue(result.protocol.is_balanced)

			# Key date on or after the cancellation: gone, as in ERPNext's ledger.
			files = self.read_package(build_package(COMPANY, self.from_date, next_year))
			self.assertNotIn(invoice, {row["Belegnummer"] for row in self.read_csv(files, "journal.csv")})
			self.assertNotIn(invoice, {row["Beleg"] for row in self.read_csv(files, "opos_debitoren.csv")})
			self.assertNotIn(
				invoice, {row["Belegnummer"] for row in self.read_csv(files, "ausgangsrechnungen.csv")}
			)
		finally:
			# Back to a cancellation inside the period, so the other tests see one invoice.
			set_cancellation_time(invoice, str(now_datetime()))
			frappe.db.commit()

		files = self.read_package(self.build())
		self.assertNotIn(invoice, {row["Belegnummer"] for row in self.read_csv(files, "journal.csv")})

	def test_voucher_cancelled_after_the_key_date_in_the_immutable_ledger(self):
		"""Follow-up to review 5: the immutable ledger of v16 keeps the mirrored rows live."""
		if not frappe.get_meta("Accounts Settings").has_field("enable_immutable_ledger"):
			self.skipTest("this ERPNext version has no immutable ledger")

		next_year = f"{self.year + 1}-01-01"
		with_immutable_ledger(True)
		try:
			invoice = create_cancelled_invoice(self.accounts, f"{CANCELLED_INVOICE_REMARK} (immutable)")
		finally:
			with_immutable_ledger(False)

		try:
			# Mirrored rows are live and dated on the cancellation, here next year.
			set_cancellation_time(invoice, f"{next_year} 09:00:00", posting_date=next_year)
			self.assertEqual(
				frappe.db.count("GL Entry", {"voucher_no": invoice, "is_cancelled": 1}),
				0,
				"the immutable ledger must not flag rows; is Enable Immutable Ledger effective?",
			)

			result = self.build()
			files = self.read_package(result)
			journal = [row for row in self.read_csv(files, "journal.csv") if row["Belegnummer"] == invoice]
			self.assertEqual(len(journal), 3, journal)
			self.assertEqual(self._open_amount(files, invoice), "119,00")
			self.assertIn(
				invoice, {row["Belegnummer"] for row in self.read_csv(files, "ausgangsrechnungen.csv")}
			)
			self.assertIn(
				invoice,
				{row["Belegnummer"] for row in self.read_csv(files, "ausgangsrechnungen_positionen.csv")},
			)
			self.assertTrue(result.protocol.is_balanced)

			# Next year: the mirrored rows are regular bookings of that period, the invoice is settled.
			files = self.read_package(build_package(COMPANY, next_year, f"{self.year + 1}-12-31"))
			mirrored = [row for row in self.read_csv(files, "journal.csv") if row["Belegnummer"] == invoice]
			self.assertEqual(len(mirrored), 3, mirrored)
			self.assertTrue(all(row["Buchungstext"].startswith("On cancellation") for row in mirrored))
			self.assertIsNone(self._open_amount(files, invoice))
			self.assertNotIn(
				invoice, {row["Belegnummer"] for row in self.read_csv(files, "ausgangsrechnungen.csv")}
			)
		finally:
			# Back into the period: a storno pair in this year's journal, nothing open, no document.
			set_cancellation_time(invoice, str(now_datetime()), posting_date=nowdate())
			frappe.db.commit()

		files = self.read_package(self.build())
		self.assertIsNone(self._open_amount(files, invoice))
		self.assertNotIn(
			invoice, {row["Belegnummer"] for row in self.read_csv(files, "ausgangsrechnungen.csv")}
		)

	def test_later_reconciliation_settles_the_open_item(self):
		"""Follow-up to review 5: a payment matched later leaves no open item.

		ERPNext rebuilds only the payment ledger on reconciliation; computed from the GL rows
		the invoice and the payment would still show as +119 and -119.
		"""
		from erpnext.accounts.doctype.payment_reconciliation.payment_reconciliation import (
			PaymentReconciliation,  # noqa: F401 - the doctype must exist in this version
		)

		invoice = create_unpaid_invoice(self.accounts, RECONCILED_INVOICE_REMARK)
		payment = create_unallocated_payment(self.accounts, 119, RECONCILED_PAYMENT_REFERENCE)
		try:
			files = self.read_package(self.build())
			self.assertEqual(self._open_amount(files, invoice), "119,00")
			self.assertEqual(self._open_amount(files, payment), "-119,00")

			reconcile(invoice, payment)

			files = self.read_package(self.build())
			self.assertIsNone(self._open_amount(files, invoice))
			self.assertIsNone(self._open_amount(files, payment))
			allocations = [
				row
				for row in self.read_csv(files, "zahlungszuordnungen.csv")
				if row["Zahlungsnummer"] == payment and row["Belegnummer"] == invoice
			]
			self.assertEqual([row["ZugeordneterBetrag"] for row in allocations], ["119,00"])
		finally:
			remove_voucher("Payment Entry", payment)
			remove_voucher("Sales Invoice", invoice)
			frappe.db.commit()

	def test_cancelled_payment_on_two_invoices_keeps_both_settled_at_the_key_date(self):
		"""Follow-up: one mirrored ledger row per allocation, all of them excluded.

		Excluding only the mirrored row written last let the first invoice reappear as open.
		"""
		first = create_unpaid_invoice(self.accounts, "Zwei Rechnungen GDPdU 1", rate=100)
		second = create_unpaid_invoice(self.accounts, "Zwei Rechnungen GDPdU 2", rate=200)
		payment = create_allocated_payment(self.accounts, {first: 119, second: 238}, "BANK-4712-ZWEI")
		next_year = f"{self.year + 1}-01-01"
		try:
			frappe.get_doc("Payment Entry", payment).cancel()
			set_cancellation_time(payment, f"{next_year} 09:00:00")

			# Key date before the cancellation: the payment still settles both invoices.
			files = self.read_package(self.build())
			self.assertIsNone(self._open_amount(files, first))
			self.assertIsNone(self._open_amount(files, second))
			self.assertIsNone(self._open_amount(files, payment))

			# Key date after the cancellation: both invoices are open again.
			files = self.read_package(build_package(COMPANY, self.from_date, next_year))
			self.assertEqual(self._open_amount(files, first), "119,00")
			self.assertEqual(self._open_amount(files, second), "238,00")
			self.assertIsNone(self._open_amount(files, payment))
		finally:
			# Back to a cancellation inside the period, so the payment stays out of this year.
			set_cancellation_time(payment, str(now_datetime()))
			remove_voucher("Payment Entry", payment)
			remove_voucher("Sales Invoice", first)
			remove_voucher("Sales Invoice", second)
			frappe.db.commit()

	def test_advance_payment_stays_under_its_own_number_before_the_invoice(self):
		"""Follow-up: a target invoice booked after the key date is not in the stock yet."""
		key_date = f"{self.year}-01-01"
		invoice_date = f"{self.year}-01-02"
		payment = invoice = None
		try:
			payment = create_unallocated_payment(
				self.accounts, 119, "BANK-4713-VORAUS", posting_date=key_date
			)
			invoice = create_unpaid_invoice(self.accounts, "Vorauszahlung GDPdU", posting_date=invoice_date)
			reconcile(invoice, payment)

			# At the key date only the payment exists: it stands for itself.
			files = self.read_package(build_package(COMPANY, key_date, key_date))
			rows = {row["Beleg"]: row for row in self.read_csv(files, "opos_debitoren.csv")}
			self.assertNotIn(invoice, rows)
			self.assertEqual(rows[payment]["OffenerBetrag"], "-119,00")
			self.assertEqual(rows[payment]["Belegart"], "Payment Entry")

			# Over the year the allocation settles the invoice.
			files = self.read_package(self.build())
			self.assertIsNone(self._open_amount(files, invoice))
			self.assertIsNone(self._open_amount(files, payment))
		finally:
			remove_voucher("Payment Entry", payment)
			remove_voucher("Sales Invoice", invoice)
			frappe.db.commit()

	def test_journal_entry_in_the_default_book_settles_an_invoice_without_book(self):
		"""Follow-up: the settled document is looked up within the exported finance books.

		The invoice carries no finance book, the settling journal entry the company's default
		book. Both belong to the export, so the pair cancels out instead of showing as +119
		and -119 under two numbers.
		"""
		invoice = journal_entry = None
		try:
			invoice = create_unpaid_invoice(self.accounts, "Ausgleich im Finanzbuch GDPdU")
			journal_entry = create_settling_journal_entry(self.accounts, invoice, 119, FINANCE_BOOK_DEFAULT)

			files = self.read_package(self.build())
			self.assertIsNone(self._open_amount(files, invoice))
			self.assertIsNone(self._open_amount(files, journal_entry))
		finally:
			remove_voucher("Journal Entry", journal_entry)
			remove_voucher("Sales Invoice", invoice)
			frappe.db.commit()

	def test_neutral_transfer_stays_settled_after_a_later_cancellation(self):
		"""Follow-up: the two legs of a transfer are not an original and its mirrored row.

		+100 and -100 on the same receivable account and customer, kept apart by ERPNext
		through the cost centre. Cancelled after the key date, the later leg must not be
		taken for the mirrored row of the earlier one, which left +100 open.
		"""
		with accounts_setting("merge_similar_account_heads", 1):
			transfer = create_neutral_transfer(
				self.accounts,
				100,
				legs=({"cost_center": _cost_center()}, {"cost_center": _second_cost_center()}),
			)
		self._assert_transfer_stays_settled(transfer)

	def test_neutral_transfer_with_identical_legs_when_merging_is_off(self):
		"""Follow-up: with "Merge Similar Account Heads" off, identical legs stay two rows.

		Nothing but the amount's sign tells the legs apart, so no comparison of booking
		attributes can pair an original with its mirrored row; the order of creation can.
		"""
		with accounts_setting("merge_similar_account_heads", 0):
			transfer = create_neutral_transfer(self.accounts, 100, legs=({}, {}))
		self._assert_transfer_stays_settled(transfer)

	def test_neutral_transfer_with_two_pairs_of_legs_when_merging_is_off(self):
		"""Follow-up: ERPNext's cancellation loop runs once per row and delinks again.

		With four rows the loop runs four times; every pass delinks all rows of the same
		allocation, the mirrored rows already inserted included, so their ``modified`` ends
		up at the last pass and is no anchor. The order of creation still is.
		"""
		with accounts_setting("merge_similar_account_heads", 0):
			transfer = create_neutral_transfer(self.accounts, 100, legs=({}, {}), pairs=2)
		self._assert_transfer_stays_settled(transfer, rows=4)

	def test_neutral_transfer_between_values_of_a_custom_dimension(self):
		"""Follow-up: legs that differ only in a custom accounting dimension (here: Branch)."""
		with accounting_dimension("Branch") as fieldname:
			north, south = (create_branch(name) for name in BRANCHES)
			with accounts_setting("merge_similar_account_heads", 1):
				transfer = create_neutral_transfer(
					self.accounts, 100, legs=({fieldname: north}, {fieldname: south})
				)
			self._assert_transfer_stays_settled(transfer)

	def _assert_transfer_stays_settled(self, transfer: str, rows: int = 2) -> None:
		"""A neutral transfer shows no open item before, at or after its later cancellation."""
		next_year = f"{self.year + 1}-01-01"
		originals = frappe.get_all(
			"Payment Ledger Entry", {"voucher_no": transfer}, pluck="name", order_by="creation"
		)
		try:
			self.assertEqual(len(originals), rows)
			files = self.read_package(self.build())
			self.assertIsNone(self._open_amount(files, transfer))

			frappe.get_doc("Journal Entry", transfer).cancel()
			# Only the GL rows date the cancellation; the ledger rows keep their real timestamps,
			# so the test sees exactly what ERPNext leaves behind.
			set_cancellation_time(transfer, f"{next_year} 09:00:00", ledger_rows=False)

			# Key date before the cancellation: both legs are in the books, they still cancel out.
			files = self.read_package(self.build())
			self.assertIsNone(self._open_amount(files, transfer))
			# Key date after the cancellation: the transfer is gone altogether.
			files = self.read_package(build_package(COMPANY, self.from_date, next_year))
			self.assertIsNone(self._open_amount(files, transfer))
		finally:
			set_cancellation_time(transfer, str(now_datetime()), ledger_rows=False)
			remove_voucher("Journal Entry", transfer)
			frappe.db.commit()

	def test_invoice_settled_by_a_merged_journal_entry_cancelled_after_the_key_date(self):
		"""Follow-up: merging on submit leaves fewer originals than mirrored rows.

		Two legs of 40 and 79 against the invoice are merged into one ledger row of -119 on
		submit; the cancellation reverses the two legs of the journal entry and writes two
		mirrored rows. Counting rows cannot pair them, the reversal rows can.
		"""
		next_year = f"{self.year + 1}-01-01"
		invoice = journal_entry = None
		try:
			invoice = create_unpaid_invoice(self.accounts, "Ausgleich in zwei Zeilen GDPdU")
			with accounts_setting("merge_similar_account_heads", 1):
				journal_entry = create_settling_journal_entry(
					self.accounts, invoice, (40, 79), FINANCE_BOOK_DEFAULT
				)
			rows = frappe.get_all("Payment Ledger Entry", {"voucher_no": journal_entry}, pluck="amount")
			self.assertEqual(rows, [-119])

			frappe.get_doc("Journal Entry", journal_entry).cancel()
			set_cancellation_time(journal_entry, f"{next_year} 09:00:00", ledger_rows=False)

			files = self.read_package(self.build())
			self.assertIsNone(self._open_amount(files, invoice))
			self.assertIsNone(self._open_amount(files, journal_entry))

			files = self.read_package(build_package(COMPANY, self.from_date, next_year))
			self.assertEqual(self._open_amount(files, invoice), "119,00")
			self.assertIsNone(self._open_amount(files, journal_entry))
		finally:
			if journal_entry:
				set_cancellation_time(journal_entry, str(now_datetime()), ledger_rows=False)
			remove_voucher("Journal Entry", journal_entry)
			remove_voucher("Sales Invoice", invoice)
			frappe.db.commit()

	def test_advance_relinked_to_another_invoice_before_the_cancellation(self):
		"""Follow-up: allocation and cancellation events of one payment, each at its own time.

		With advances booked on a separate account, matching an advance to an invoice books
		allocation rows, unlinking it reverses them while the payment stays submitted, and
		the cancellation reverses the rest. Each reversal counts from the moment it was
		booked; the earliest one does not date the cancellation of the payment.
		"""
		unlinked = f"{self.year + 1}-01-10 09:00:00"
		cancelled = f"{self.year + 1}-02-10 09:00:00"
		advance_account = create_account(ADVANCE_ACCOUNT)
		first = second = payment = None
		try:
			with company_setting(
				book_advance_payments_in_separate_party_account=1,
				default_advance_received_account=advance_account,
			):
				first = create_unpaid_invoice(self.accounts, "Anzahlung umgehängt GDPdU 1")
				second = create_unpaid_invoice(self.accounts, "Anzahlung umgehängt GDPdU 2")
				payment = create_unallocated_payment(
					self.accounts, 119, "BANK-4714-ANZAHLUNG", paid_from=advance_account
				)
				reconcile(first, payment, advance_account=advance_account)
				since = now_datetime()
				unreconcile(payment, first)
				date_reversal_rows(payment, since, unlinked)
				reconcile(second, payment, advance_account=advance_account)
				since = now_datetime()
				frappe.get_doc("Payment Entry", payment).cancel()
				date_reversal_rows(payment, since, cancelled)

			# Key date before both reversals: both allocations count at the payment's posting
			# date (SPEC, option A), so both invoices are settled and the advance account
			# carries the second allocation as a receivable of the payment.
			result = self.build()
			rows = self.open_items(result)
			self.assertNotIn(first, rows)
			self.assertNotIn(second, rows)
			self.assertEqual(rows[payment]["OffenerBetrag"], "119,00")
			self.assertEqual(rows[payment]["Konto"], "1495")
			self._assert_journal_matches_open_items(result, "1400", "1495")

			# Key date between the unlinking and the cancellation: the first allocation is
			# reversed, the second settles its invoice, the advance is used up. The journal
			# hides the rows of the unlinked allocation while the rest of the payment stays.
			result = build_package(COMPANY, self.from_date, f"{self.year + 1}-01-31")
			rows = self.open_items(result)
			self.assertEqual(rows[first]["OffenerBetrag"], "119,00")
			self.assertNotIn(second, rows)
			self.assertNotIn(payment, rows)
			self._assert_journal_matches_open_items(result, "1400", "1495")

			# Key date after the cancellation: nothing of the payment is left.
			result = build_package(COMPANY, self.from_date, f"{self.year + 1}-03-31")
			rows = self.open_items(result)
			self.assertEqual(rows[first]["OffenerBetrag"], "119,00")
			self.assertEqual(rows[second]["OffenerBetrag"], "119,00")
			self.assertNotIn(payment, rows)
			self._assert_journal_matches_open_items(result, "1400", "1495")
		finally:
			if payment:
				date_reversal_rows(
					payment, f"{self.year + 1}-01-01", str(now_datetime()), until=f"{self.year + 1}-12-31"
				)
			remove_voucher("Payment Entry", payment)
			remove_voucher("Sales Invoice", first)
			remove_voucher("Sales Invoice", second)
			frappe.db.commit()

	def test_equal_allocations_of_a_cancelled_payment_after_an_invoice_cancellation(self):
		"""Follow-up: the settled document of a mirrored GL row, blanked by ERPNext.

		A payment settling two invoices with equal amounts is cancelled after the key date,
		then one invoice is cancelled too: ERPNext blanks the invoice on the payment's GL
		rows, the mirrored ones included. The row still naming the other invoice takes that
		invoice, so the blanked row belongs to the cancelled one. Once both invoices are
		cancelled nothing tells the two blanked rows apart: their reversals are listed under
		the payment with a marker, the invoices stay open each, and the export warns.
		"""
		next_year = self.year + 1
		first = second = payment = None
		try:
			with accounts_setting("unlink_payment_on_cancellation_of_invoice", 1):
				first = create_unpaid_invoice(self.accounts, "Gleich hohe Zuordnung GDPdU 1")
				second = create_unpaid_invoice(self.accounts, "Gleich hohe Zuordnung GDPdU 2")
				payment = _create_payment(
					self.accounts, 238, "BANK-4715-DOPPELT", None, {first: 119, second: 119}
				)
				frappe.get_doc("Payment Entry", payment).cancel()
				set_cancellation_time(payment, f"{next_year}-01-10 09:00:00", ledger_rows=False)
				frappe.get_doc("Sales Invoice", first).cancel()
				set_cancellation_time(first, f"{next_year}-01-20 09:00:00", ledger_rows=False)

				result = self.build()
				rows = self.open_items(result)
				for voucher in (first, second, payment):
					self.assertNotIn(voucher, rows)
				self.assertNotIn(f"{payment}{UNRESOLVED_SUFFIX}", rows)
				self.assertNotIn(
					"unresolved_allocation", [warning.code for warning in result.protocol.warnings]
				)
				self._assert_journal_matches_open_items(result, "1400")

				frappe.get_doc("Sales Invoice", second).cancel()
				set_cancellation_time(second, f"{next_year}-01-20 10:00:00", ledger_rows=False)

				result = self.build()
				rows = self.open_items(result)
				self.assertEqual(rows[first]["OffenerBetrag"], "119,00")
				self.assertEqual(rows[second]["OffenerBetrag"], "119,00")
				marked = rows[f"{payment}{UNRESOLVED_SUFFIX}"]
				self.assertEqual(marked["OffenerBetrag"], "-238,00")
				self.assertEqual(marked["Belegart"], "Payment Entry")
				self.assertNotIn(payment, rows)
				warnings = {warning.code: warning for warning in result.protocol.warnings}
				self.assertIn("unresolved_allocation", warnings)
				self.assertIn(f"{payment}{UNRESOLVED_SUFFIX}", warnings["unresolved_allocation"].samples)
				self._assert_journal_matches_open_items(result, "1400")
		finally:
			for voucher in (payment, first, second):
				if voucher:
					set_cancellation_time(voucher, str(now_datetime()), ledger_rows=False)
			remove_voucher("Payment Entry", payment)
			remove_voucher("Sales Invoice", first)
			remove_voucher("Sales Invoice", second)
			frappe.db.commit()

	def test_three_decimal_currency_settles_an_invoice_exactly(self):
		"""Follow-up: reversals are undone with their booked amount, not a rounded one.

		With three decimals an invoice of 119,012 is settled by legs of 40,006 and 79,006.
		Undone after a cancellation beyond the key date with amounts rounded to two
		decimals (40,01 + 79,01) the invoice showed −0,01 open. The journal is not
		reconciled here: its CSV columns carry two decimals (schema accuracy), so the
		rendered legs 40,01 + 79,01 differ from the rendered invoice 119,01 by a cent.
		"""
		next_year = f"{self.year + 1}-01-01"
		invoice = journal_entry = None
		try:
			with currency_precision_setting(3):
				doc = frappe.get_doc(
					{
						**_invoice_values(self.accounts, "Drei Nachkommastellen GDPdU", rate=100.01),
						"disable_rounded_total": 1,
					}
				)
				doc.insert()
				doc.submit()
				invoice = doc.name
				self.assertEqual(flt(doc.outstanding_amount, 3), 119.012)
				journal_entry = create_settling_journal_entry(
					self.accounts, invoice, (40.006, 79.006), FINANCE_BOOK_DEFAULT
				)
				frappe.get_doc("Journal Entry", journal_entry).cancel()
				set_cancellation_time(journal_entry, f"{next_year} 09:00:00", ledger_rows=False)

				result = self.build()
				rows = self.open_items(result)
				self.assertNotIn(invoice, rows)
				self.assertNotIn(journal_entry, rows)

				rows = self.open_items(build_package(COMPANY, self.from_date, next_year))
				self.assertEqual(rows[invoice]["OffenerBetrag"], "119,01")
		finally:
			if journal_entry:
				set_cancellation_time(journal_entry, str(now_datetime()), ledger_rows=False)
			remove_voucher("Journal Entry", journal_entry)
			remove_voucher("Sales Invoice", invoice)
			frappe.db.commit()

	def test_currency_precision_is_the_one_the_site_rounds_with(self):
		"""Follow-up: the open items round as Frappe rounds ``GL Entry`` amounts.

		``cint(...) or DEFAULT_ACCURACY`` turned an explicit ``0`` (whole currency units)
		into ``2`` and ignored the number format when nothing is set, so an old remainder
		of 0,40 stayed an open item although the site rounds it away. Whether Frappe keeps
		an explicit ``0`` depends on its release, not on its major version: v15 and v16 up
		to 16.49 read it as unset (``cint(...)`` falsy), 16.50.0 and later keep it
		(frappe/frappe#42083). The expectation follows the Frappe installed, probed by the
		helper that fix introduced, so the test states the site's behaviour either way.
		"""
		field = frappe.get_meta("GL Entry").get_field("debit")
		currency = frappe.get_cached_value("Company", COMPANY, "default_currency")
		for setting in (0, "", 3):
			with self.subTest(setting=setting), currency_precision_setting(setting):
				self.assertEqual(currency_precision(COMPANY), get_field_precision(field, currency=currency))
		with currency_precision_setting(3):
			self.assertEqual(currency_precision(COMPANY), 3)

		keeps_explicit_zero = hasattr(frappe.utils.data, "get_currency_precision")

		def number_format_decimals(decimals: int):
			if hasattr(frappe.model.meta, "get_precision_from_currency_format"):
				return patch("frappe.model.meta.get_precision_from_currency_format", return_value=decimals)
			return patch("frappe.utils.get_number_format_info", return_value=(",", ".", decimals))

		with currency_precision_setting(""), number_format_decimals(0):
			self.assertEqual(currency_precision(COMPANY), 0)
		with currency_precision_setting(0), number_format_decimals(2):
			self.assertEqual(currency_precision(COMPANY), 0 if keeps_explicit_zero else 2)

	def test_unresolved_reversals_of_both_signs_keep_marker_and_warning(self):
		"""Follow-up: unresolved reversals that net to zero are still marked and reported.

		A journal entry settles two invoices against two standalone credit notes of equal
		amounts. Cancelled after the key date together with all four documents, ERPNext
		blanks every reference, and the four ledger twins of each blanked row name four
		documents. The corrections of both signs net to zero under the marker; the marker
		row stays, the warning comes from the unresolved rows, and the four documents are
		open again each.
		"""
		next_year = self.year + 1
		documents: list[str] = []
		journal_entry = None
		try:
			with accounts_setting("unlink_payment_on_cancellation_of_invoice", 1):
				invoices = [
					create_unpaid_invoice(self.accounts, f"Gutschriftverrechnung GDPdU {n}") for n in (1, 2)
				]
				credit_notes = [
					create_standalone_credit_note(self.accounts, f"Gutschrift GDPdU {n}") for n in (1, 2)
				]
				documents = [*invoices, *credit_notes]
				journal_entry = create_journal_entry_settling_invoices_with_credit_notes(
					self.accounts, invoices, credit_notes, 119
				)
				self.assertFalse(set(self.open_items(self.build())) & set(documents))

				frappe.get_doc("Journal Entry", journal_entry).cancel()
				set_cancellation_time(journal_entry, f"{next_year}-01-10 09:00:00", ledger_rows=False)
				for hour, document in enumerate(documents, start=9):
					frappe.get_doc("Sales Invoice", document).cancel()
					set_cancellation_time(document, f"{next_year}-01-20 {hour:02d}:00:00", ledger_rows=False)

				result = self.build()
				rows = self.open_items(result)
				for invoice in invoices:
					self.assertEqual(rows[invoice]["OffenerBetrag"], "119,00")
				for credit_note in credit_notes:
					self.assertEqual(rows[credit_note]["OffenerBetrag"], "-119,00")
				marker = f"{journal_entry}{UNRESOLVED_SUFFIX}"
				self.assertEqual(rows[marker]["OffenerBetrag"], "0,00")
				self.assertEqual(rows[marker]["Belegart"], "Journal Entry")
				self.assertNotIn(journal_entry, rows)
				warnings = {warning.code: warning for warning in result.protocol.warnings}
				self.assertIn("unresolved_allocation", warnings)
				self.assertIn(marker, warnings["unresolved_allocation"].samples)
				self._assert_journal_matches_open_items(result, "1400")
		finally:
			for voucher in (journal_entry, *documents):
				if voucher:
					set_cancellation_time(voucher, str(now_datetime()), ledger_rows=False)
			remove_voucher("Journal Entry", journal_entry)
			for document in documents:
				remove_voucher("Sales Invoice", document)
			frappe.db.commit()

	def open_items(self, result) -> dict[str, dict]:
		"""The customer open items of a package, by document number."""
		files = self.read_package(result)
		return {row["Beleg"]: row for row in self.read_csv(files, "opos_debitoren.csv")}

	def _assert_journal_matches_open_items(self, result, *account_keys: str) -> None:
		"""The journal balance of a receivable account equals the sum of its open items.

		Holds as long as the period starts with the first booking of the account (the
		fixtures book nothing before the test year), since the journal covers the period
		and the open items everything up to the key date.
		"""
		from decimal import Decimal

		def amount(text: str) -> Decimal:
			return Decimal(text.replace(",", "."))

		files = self.read_package(result)
		journal = self.read_csv(files, "journal.csv")
		open_items = self.read_csv(files, "opos_debitoren.csv")
		for key in account_keys:
			booked = sum(
				(amount(row["Soll"]) - amount(row["Haben"]) for row in journal if row["Konto"] == key),
				Decimal(0),
			)
			open_amount = sum(
				(amount(row["OffenerBetrag"]) for row in open_items if row["Konto"] == key), Decimal(0)
			)
			self.assertEqual(booked, open_amount, key)

	def _open_amount(self, files: dict[str, bytes], voucher: str) -> str | None:
		rows = {row["Beleg"]: row for row in self.read_csv(files, "opos_debitoren.csv")}
		return rows[voucher]["OffenerBetrag"] if voucher in rows else None

	def test_protocol_totals_equal_the_journal_columns(self):
		"""Review 5: the totals are sums of the CSV cells, not of the unrounded ledger."""
		from decimal import Decimal

		result = self.build()
		rows = self.read_csv(self.read_package(result), "journal.csv")
		debit = sum(Decimal(row["Soll"].replace(",", ".")) for row in rows)
		credit = sum(Decimal(row["Haben"].replace(",", ".")) for row in rows)
		self.assertEqual(result.protocol.total_debit, debit)
		self.assertEqual(result.protocol.total_credit, credit)

	def test_open_items_of_suppliers_are_positive(self):
		files = self.read_package(self.build())
		rows = self.read_csv(files, "opos_kreditoren.csv")

		self.assertTrue(rows)
		for row in rows:
			self.assertFalse(row["OffenerBetrag"].startswith("-"), row)
			self.assertEqual(row["Partei"], SUPPLIER)

	def test_master_data_covers_every_open_item(self):
		files = self.read_package(self.build())
		customers = {row["Kennung"] for row in self.read_csv(files, "debitoren.csv")}
		open_parties = {row["Partei"] for row in self.read_csv(files, "opos_debitoren.csv")}

		self.assertTrue(open_parties <= customers)

	# ------------------------------------------------- Anlagenbuchhaltung

	def test_asset_register_carries_values_and_accounts(self):
		files = self.read_package(self.build())
		rows = self.read_csv(files, "anlagegueter.csv")

		self.assertEqual(len(rows), 2)
		asset = [row for row in rows if row["Bezeichnung"] == "_Test GDPdU Maschine"][0]
		# Depreciated without a finance book: the company default does not apply.
		self.assertEqual(asset["Finanzbuch"], "")
		self.assertEqual(asset["Anlagenklasse"], ASSET_CATEGORY)
		self.assertEqual(asset["Anschaffungskosten"], "10000,00")
		self.assertEqual(asset["AbschreibungEroeffnung"], "2000,00")
		# Ohne gebuchte Abschreibung bleibt es bei der Uebernahme aus dem Altsystem.
		self.assertEqual(asset["KumulierteAbschreibung"], "2000,00")
		self.assertEqual(asset["BuchwertStichtag"], "8000,00")
		self.assertEqual(asset["Abschreibungsmethode"], "Straight Line")
		self.assertEqual(asset["IntervallMonate"], "12")
		self.assertEqual(asset["AnzahlAbschreibungen"], "5")
		self.assertEqual(asset["Anlagenkonto"], "0490")
		self.assertEqual(asset["AfAKonto"], "4830")
		self.assertEqual(asset["KumAfAKonto"], "0499")
		self.assertEqual(asset["Standort"], ASSET_LOCATION)
		self.assertEqual(asset["Stichtag"], self.to_date.replace("-", ""))

	def test_asset_values_come_from_the_authoritative_finance_book(self):
		"""Review 2: two finance books, values of the company default only, journal matches."""
		result = self.build()
		files = self.read_package(result)
		asset = [
			row
			for row in self.read_csv(files, "anlagegueter.csv")
			if row["Bezeichnung"] == PARALLEL_ASSET_NAME
		][0]

		self.assertEqual(asset["Finanzbuch"], FINANCE_BOOK_DEFAULT)
		self.assertEqual(asset["AnzahlAbschreibungen"], "5")
		self.assertEqual(asset["AnschaffungskostenGesamt"], "6000,00")
		# One booked year of the default book (6000 / 5); the tax book (6000 / 3) is ignored.
		self.assertEqual(asset["KumulierteAbschreibung"], "1200,00")
		self.assertEqual(asset["BuchwertStichtag"], "4800,00")

		depreciations = [
			row
			for row in self.read_csv(files, "abschreibungen.csv")
			if row["Anlagennummer"] == asset["Anlagennummer"]
		]
		by_book = {}
		for row in depreciations:
			by_book.setdefault(row["Finanzbuch"], []).append(row)
		self.assertEqual(set(by_book), {FINANCE_BOOK_DEFAULT, FINANCE_BOOK_TAX})
		booked = {book: [row for row in rows if row["Gebucht"] == "1"] for book, rows in by_book.items()}
		self.assertEqual(booked[FINANCE_BOOK_DEFAULT][0]["Betrag"], "1200,00")
		self.assertEqual(booked[FINANCE_BOOK_TAX][0]["Betrag"], "2000,00")

		vouchers = {row["Belegnummer"] for row in self.read_csv(files, "journal.csv")}
		self.assertIn(booked[FINANCE_BOOK_DEFAULT][0]["Belegnummer"], vouchers)
		self.assertNotIn(booked[FINANCE_BOOK_TAX][0]["Belegnummer"], vouchers)

		warnings = {warning.code: warning for warning in result.protocol.warnings}
		self.assertIn("multiple_finance_books", warnings)
		self.assertIn(asset["Anlagennummer"], warnings["multiple_finance_books"].samples)
		self.assertEqual(result.protocol.finance_book, FINANCE_BOOK_DEFAULT)
		self.assertIn(("Finanzbuch", FINANCE_BOOK_DEFAULT), result.protocol.company_details())

	def test_select_finance_book_prefers_default_then_unbooked_then_first(self):
		from erpnext_gdpdu_export.gdpdu.extractors.assets import select_finance_book

		rows = [frappe._dict(finance_book="StB", idx=1), frappe._dict(finance_book="HGB", idx=2)]
		self.assertEqual(select_finance_book(rows, "HGB").finance_book, "HGB")
		self.assertEqual(select_finance_book(rows, "IFRS").finance_book, "StB")
		self.assertEqual(select_finance_book(rows, "").finance_book, "StB")
		rows.append(frappe._dict(finance_book=None, idx=3))
		self.assertIsNone(select_finance_book(rows, "IFRS").finance_book)
		self.assertIsNone(select_finance_book([], "HGB"))

	def test_depreciation_lines_of_the_period_are_exported(self):
		files = self.read_package(self.build())
		assets = {row["Anlagennummer"] for row in self.read_csv(files, "anlagegueter.csv")}
		rows = self.read_csv(files, "abschreibungen.csv")

		self.assertTrue(rows)
		for row in rows:
			self.assertIn(row["Anlagennummer"], assets)
			self.assertIn(row["Gebucht"], ("0", "1"))
			self.assertEqual(len(row["Datum"]), 8)
			self.assertTrue(row["Datum"].startswith(str(self.year)))

	def test_purchase_amount_field_exists_in_this_version(self):
		# v15 calls it gross_purchase_amount, v16 net_purchase_amount.
		field = asset_extractor.purchase_amount_field()
		self.assertIn(field, asset_extractor.PURCHASE_AMOUNT_FIELDS)
		self.assertTrue(frappe.get_meta("Asset").has_field(field))

	def test_period_outside_of_the_bookings_yields_an_empty_journal(self):
		result = build_package(COMPANY, f"{self.year - 5}-01-01", f"{self.year - 5}-12-31")

		self.assertEqual(result.protocol.journal_rows, 0)
		self.assertIn("no_bookings", [warning.code for warning in result.protocol.warnings])

	def test_protocol_lists_every_table(self):
		result = self.build()
		self.assertEqual(
			[table.filename for table in result.protocol.tables],
			[table.filename for table in get_tables()],
		)

	# ------------------------------------------------------------- document

	def test_fiscal_year_fills_the_period(self):
		year = frappe.get_cached_value(
			"Fiscal Year", self.fiscal_year, ["year_start_date", "year_end_date"], as_dict=True
		)

		doc = frappe.get_doc(
			{
				"doctype": "GDPdU Export",
				"company": COMPANY,
				"period_type": "Geschäftsjahr",
				"fiscal_year": self.fiscal_year,
			}
		)
		doc.insert()

		self.assertEqual(str(doc.from_date), str(year.year_start_date))
		self.assertEqual(str(doc.to_date), str(year.year_end_date))
		self.assertEqual(doc.status, "Entwurf")

	def test_reversed_period_is_rejected(self):
		doc = frappe.get_doc(
			{
				"doctype": "GDPdU Export",
				"company": COMPANY,
				"period_type": "Benutzerdefiniert",
				"from_date": self.to_date,
				"to_date": self.from_date,
			}
		)
		self.assertRaises(frappe.ValidationError, doc.insert)

	def test_export_without_company_is_rejected_even_with_a_default_company(self):
		# Frappe would fill the company from the defaults; an audit export must not guess.
		frappe.db.set_default("company", COMPANY)
		self.addCleanup(frappe.db.set_default, "company", frappe.db.get_default("company"))
		doc = frappe.get_doc(
			{
				"doctype": "GDPdU Export",
				"period_type": "Benutzerdefiniert",
				"from_date": self.from_date,
				"to_date": self.to_date,
			}
		)
		with self.assertRaises(frappe.MandatoryError) as ctx:
			doc.insert()
		self.assertIn("ausdrücklich", str(ctx.exception))

	def test_company_settings_without_company_are_rejected(self):
		frappe.db.set_default("company", COMPANY)
		self.addCleanup(frappe.db.set_default, "company", frappe.db.get_default("company"))
		doc = frappe.get_doc({"doctype": "GDPdU Company Settings", "keep_last_exports": 3})
		# Named after the company, so the naming step already refuses the empty value.
		with self.assertRaises(frappe.ValidationError):
			doc.insert()

	def test_text_in_keep_last_exports_is_not_a_server_error(self):
		doc = frappe.get_doc({"doctype": "GDPdU Company Settings", "company": COMPANY})
		doc.keep_last_exports = "drei"
		doc.validate()
		self.assertEqual(doc.keep_last_exports, 0)

	def test_start_export_queues_a_background_job(self):
		doc = frappe.get_doc(
			{
				"doctype": "GDPdU Export",
				"company": COMPANY,
				"period_type": "Benutzerdefiniert",
				"from_date": self.from_date,
				"to_date": self.to_date,
			}
		).insert()

		with patch("frappe.enqueue") as enqueue:
			doc.start_export()

		self.assertTrue(enqueue.called)
		self.assertEqual(enqueue.call_args.kwargs["queue"], "long")
		self.assertEqual(enqueue.call_args.kwargs["export_name"], doc.name)
		self.assertEqual(frappe.db.get_value("GDPdU Export", doc.name, "status"), "In Warteschlange")

	def test_export_scope_matches_the_schema(self):
		from erpnext_gdpdu_export.gdpdu_export.doctype.gdpdu_export.gdpdu_export import (
			get_export_scope,
		)

		self.assertEqual(
			[entry["filename"] for entry in get_export_scope()],
			[table.filename for table in get_tables()],
		)


# ---------------------------------------------------------------- fixtures


def create_fixtures() -> str:
	"""Create everything the tests need and return the fiscal year covering today."""
	ensure_party_types()
	create_company()
	fiscal_year = ensure_fiscal_year((COMPANY,))
	accounts = {row[0]: create_account(row) for row in ACCOUNTS}
	create_party("Customer", CUSTOMER, "DE123456789")
	create_party("Supplier", SUPPLIER, "DE987654321")
	create_bookings(accounts)
	create_item()
	invoice = create_sales_invoice(accounts)
	create_purchase_invoice(accounts)
	create_payment(accounts, invoice)
	create_asset(accounts)
	create_parallel_asset(accounts)
	return fiscal_year


def create_item() -> str:
	if frappe.db.exists("Item", ITEM):
		return ITEM

	frappe.get_doc(
		{
			"doctype": "Item",
			"item_code": ITEM,
			"item_name": ITEM,
			"item_group": _item_group(),
			"stock_uom": _uom(),
			"is_stock_item": 0,
			"is_sales_item": 1,
			"is_purchase_item": 1,
		}
	).insert()
	return ITEM


def ensure_party_types() -> None:
	"""ERPNext compares the party type with the account type when booking.

	Without a completed setup wizard the Party Type records carry no account
	type, and every posting against a customer or supplier account fails.
	"""
	for party_type, account_type in (("Customer", "Receivable"), ("Supplier", "Payable")):
		if not frappe.db.exists("Party Type", party_type):
			frappe.get_doc(
				{"doctype": "Party Type", "party_type": party_type, "account_type": account_type}
			).insert()
		elif frappe.db.get_value("Party Type", party_type, "account_type") != account_type:
			frappe.db.set_value("Party Type", party_type, "account_type", account_type)


def ensure_address_template() -> None:
	"""Frappe refuses to save an address without a default template."""
	if frappe.db.exists("Address Template", {"is_default": 1}):
		return

	frappe.get_doc(
		{
			"doctype": "Address Template",
			"country": frappe.db.get_value("Country", "Germany", "name")
			or frappe.db.get_value("Country", {}, "name"),
			"is_default": 1,
			"template": "{{ address_line1 }}<br>{{ pincode }} {{ city }}<br>{{ country }}",
		}
	).insert()


def ensure_warehouse_types() -> None:
	"""ERPNext creates default warehouses together with the company.

	Those need the warehouse type "Transit", which a site without a completed
	setup wizard does not have — for instance a fresh CI site.
	"""
	if not frappe.db.exists("Warehouse Type", "Transit"):
		frappe.get_doc({"doctype": "Warehouse Type", "name": "Transit"}).insert()


def _uom() -> str:
	existing = frappe.db.get_value("UOM", {"name": "Nos"}, "name") or frappe.db.get_value("UOM", {}, "name")
	if existing:
		return existing

	return frappe.get_doc({"doctype": "UOM", "uom_name": "Nos"}).insert().name


def _item_group() -> str:
	"""A leaf item group; a bare site may not have the standard tree."""
	existing = frappe.db.get_value("Item Group", {"is_group": 0}, "name")
	if existing:
		return existing

	group = frappe.get_doc(
		{
			"doctype": "Item Group",
			"item_group_name": "_Test GDPdU Warengruppe",
			"is_group": 0,
		}
	)
	parent = frappe.db.get_value("Item Group", {"is_group": 1}, "name")
	if parent:
		group.parent_item_group = parent
	return group.insert().name


def _cost_center() -> str:
	"""The company's main cost centre (never the second one of the transfer tests)."""
	return frappe.db.get_value("Company", COMPANY, "cost_center") or frappe.db.get_value(
		"Cost Center",
		{"company": COMPANY, "is_group": 0, "name": ["!=", f"{SECOND_COST_CENTER} - {ABBR}"]},
		"name",
	)


def _second_cost_center() -> str:
	"""A second cost centre of the company, the other side of a neutral transfer."""
	name = f"{SECOND_COST_CENTER} - {ABBR}"
	if not frappe.db.exists("Cost Center", name):
		frappe.get_doc(
			{
				"doctype": "Cost Center",
				"cost_center_name": SECOND_COST_CENTER,
				"company": COMPANY,
				"is_group": 0,
				"parent_cost_center": frappe.db.get_value(
					"Cost Center", {"company": COMPANY, "is_group": 1}, "name"
				),
			}
		).insert()
	return name


def _price_list(field: str) -> str:
	"""Return a usable price list; a bare site may not have one."""
	existing = frappe.db.get_value("Price List", {field: 1, "enabled": 1}, "name")
	if existing:
		return existing

	name = f"_Test GDPdU {field}"
	if not frappe.db.exists("Price List", name):
		frappe.get_doc(
			{
				"doctype": "Price List",
				"price_list_name": name,
				"currency": "EUR",
				"enabled": 1,
				field: 1,
			}
		).insert()
	return name


def create_sales_invoice(accounts: dict[str, str]) -> str:
	existing = frappe.db.get_value(
		"Sales Invoice", {"company": COMPANY, "customer": CUSTOMER, "docstatus": 1}, "name"
	)
	if existing:
		return existing

	invoice = frappe.get_doc(
		{
			"doctype": "Sales Invoice",
			"company": COMPANY,
			"customer": CUSTOMER,
			"posting_date": nowdate(),
			"due_date": nowdate(),
			"currency": "EUR",
			"conversion_rate": 1,
			"selling_price_list": _price_list("selling"),
			"price_list_currency": "EUR",
			"plc_conversion_rate": 1,
			"debit_to": accounts["1400"],
			"remarks": "Testrechnung GDPdU",
			"items": [
				{
					"item_code": ITEM,
					"qty": 2,
					"uom": _uom(),
					"rate": 500,
					"income_account": accounts["8400"],
					"cost_center": _cost_center(),
				}
			],
			"taxes": [
				{
					"charge_type": "On Net Total",
					"account_head": accounts["1776"],
					"description": "USt 19 %",
					"rate": 19,
					"cost_center": _cost_center(),
				}
			],
		}
	)
	invoice.insert()
	invoice.submit()
	return invoice.name


#: Remark of the invoice that review 5 cancels after the key date.
CANCELLED_INVOICE_REMARK = "Storno nach Stichtag GDPdU"


def create_cancelled_invoice(accounts: dict[str, str], remark: str = CANCELLED_INVOICE_REMARK) -> str:
	"""A submitted and cancelled invoice of 100 + 19 % in the current period."""
	existing = frappe.db.get_value(
		"Sales Invoice", {"company": COMPANY, "remarks": remark, "docstatus": 2}, "name"
	)
	if existing:
		return existing

	invoice = frappe.get_doc(_invoice_values(accounts, remark))
	invoice.insert()
	invoice.submit()
	invoice.reload()
	invoice.cancel()
	return invoice.name


def _invoice_values(
	accounts: dict[str, str], remark: str, rate: float = 100, posting_date: str | None = None
) -> dict:
	"""Values of a one-line invoice of ``rate`` + 19 % VAT for the test customer."""
	return {
		"doctype": "Sales Invoice",
		"company": COMPANY,
		"customer": CUSTOMER,
		"posting_date": posting_date or nowdate(),
		"set_posting_time": 1,
		"due_date": posting_date or nowdate(),
		"currency": "EUR",
		"conversion_rate": 1,
		"selling_price_list": _price_list("selling"),
		"price_list_currency": "EUR",
		"plc_conversion_rate": 1,
		"debit_to": accounts["1400"],
		"remarks": remark,
		"items": [
			{
				"item_code": ITEM,
				"qty": 1,
				"uom": _uom(),
				"rate": rate,
				"income_account": accounts["8400"],
				"cost_center": _cost_center(),
			}
		],
		"taxes": [
			{
				"charge_type": "On Net Total",
				"account_head": accounts["1776"],
				"description": "USt 19 %",
				"rate": 19,
				"cost_center": _cost_center(),
			}
		],
	}


RECONCILED_INVOICE_REMARK = "Nachträgliche Verrechnung GDPdU"
RECONCILED_PAYMENT_REFERENCE = "BANK-4711-NACHTRAG"


def create_unpaid_invoice(
	accounts: dict[str, str], remark: str, rate: float = 100, posting_date: str | None = None
) -> str:
	"""A submitted invoice of ``rate`` + 19 % without any payment."""
	existing = frappe.db.get_value(
		"Sales Invoice", {"company": COMPANY, "remarks": remark, "docstatus": 1}, "name"
	)
	if existing:
		return existing
	invoice = frappe.get_doc(_invoice_values(accounts, remark, rate, posting_date))
	invoice.insert()
	invoice.submit()
	return invoice.name


def create_unallocated_payment(
	accounts: dict[str, str],
	amount: float,
	reference_no: str,
	posting_date: str | None = None,
	paid_from: str | None = None,
) -> str:
	"""A received payment of the customer that is not matched to any invoice yet.

	``paid_from`` names the party account; the separate advance account when the company
	books advances there.
	"""
	return _create_payment(accounts, amount, reference_no, posting_date, allocations={}, paid_from=paid_from)


def create_allocated_payment(
	accounts: dict[str, str],
	allocations: dict[str, float],
	reference_no: str,
	posting_date: str | None = None,
) -> str:
	"""A received payment matched to the given invoices (name -> allocated amount) on entry."""
	return _create_payment(accounts, sum(allocations.values()), reference_no, posting_date, allocations)


def _create_payment(
	accounts: dict[str, str],
	amount: float,
	reference_no: str,
	posting_date: str | None,
	allocations: dict[str, float],
	paid_from: str | None = None,
) -> str:
	existing = frappe.db.get_value(
		"Payment Entry", {"company": COMPANY, "reference_no": reference_no, "docstatus": 1}, "name"
	)
	if existing:
		return existing
	payment = frappe.get_doc(
		{
			"doctype": "Payment Entry",
			"payment_type": "Receive",
			"company": COMPANY,
			"posting_date": posting_date or nowdate(),
			"party_type": "Customer",
			"party": CUSTOMER,
			"paid_from": paid_from or accounts["1400"],
			"paid_to": accounts["1200"],
			"paid_amount": amount,
			"received_amount": amount,
			"reference_no": reference_no,
			"reference_date": posting_date or nowdate(),
			"references": [
				{
					"reference_doctype": "Sales Invoice",
					"reference_name": invoice,
					"allocated_amount": allocated,
				}
				for invoice, allocated in allocations.items()
			],
		}
	)
	payment.insert()
	payment.submit()
	return payment.name


def create_settling_journal_entry(
	accounts: dict[str, str], invoice: str, amount: float | tuple[float, ...], finance_book: str
) -> str:
	"""A journal entry in ``finance_book`` that pays ``invoice`` from the bank account.

	``amount`` may be a tuple: one receivable leg per part, all against the invoice.
	"""
	parts = amount if isinstance(amount, tuple) else (amount,)
	entry = frappe.get_doc(
		{
			"doctype": "Journal Entry",
			"voucher_type": "Journal Entry",
			"company": COMPANY,
			"posting_date": nowdate(),
			"finance_book": finance_book,
			"user_remark": f"Ausgleich {invoice} GDPdU",
			"accounts": [
				*(
					{
						"account": accounts["1400"],
						"party_type": "Customer",
						"party": CUSTOMER,
						"credit_in_account_currency": part,
						"reference_type": "Sales Invoice",
						"reference_name": invoice,
						"cost_center": _cost_center(),
					}
					for part in parts
				),
				{
					"account": accounts["1200"],
					"debit_in_account_currency": sum(parts),
					"cost_center": _cost_center(),
				},
			],
		}
	)
	entry.insert()
	entry.submit()
	return entry.name


def create_standalone_credit_note(accounts: dict[str, str], remark: str, rate: float = 100) -> str:
	"""A submitted credit note of ``rate`` + 19 % that stands for itself (no invoice)."""
	existing = frappe.db.get_value(
		"Sales Invoice", {"company": COMPANY, "remarks": remark, "docstatus": 1}, "name"
	)
	if existing:
		return existing
	values = _invoice_values(accounts, remark, rate)
	values["items"][0]["qty"] = -1
	credit_note = frappe.get_doc({**values, "is_return": 1, "update_outstanding_for_self": 1})
	credit_note.insert()
	credit_note.submit()
	return credit_note.name


def create_journal_entry_settling_invoices_with_credit_notes(
	accounts: dict[str, str], invoices: list[str], credit_notes: list[str], amount: float
) -> str:
	"""A journal entry crediting each invoice and debiting each credit note by ``amount``."""
	entry = frappe.get_doc(
		{
			"doctype": "Journal Entry",
			"voucher_type": "Journal Entry",
			"company": COMPANY,
			"posting_date": nowdate(),
			"user_remark": "Verrechnung Gutschriften GDPdU",
			"accounts": [
				*(
					{
						"account": accounts["1400"],
						"party_type": "Customer",
						"party": CUSTOMER,
						"credit_in_account_currency": amount,
						"reference_type": "Sales Invoice",
						"reference_name": invoice,
						"cost_center": _cost_center(),
					}
					for invoice in invoices
				),
				*(
					{
						"account": accounts["1400"],
						"party_type": "Customer",
						"party": CUSTOMER,
						"debit_in_account_currency": amount,
						"reference_type": "Sales Invoice",
						"reference_name": credit_note,
						"cost_center": _cost_center(),
					}
					for credit_note in credit_notes
				),
			],
		}
	)
	entry.insert()
	entry.submit()
	return entry.name


def create_neutral_transfer(
	accounts: dict[str, str], amount: float, legs: tuple[dict, dict], pairs: int = 1
) -> str:
	"""A journal entry moving the customer's receivable between two legs, ``pairs`` times.

	``legs`` are the attributes that tell the debit and the credit leg apart (cost centre,
	a custom dimension, or nothing at all). Each further pair moves half the amount of the
	one before.
	"""
	debit_leg, credit_leg = legs
	rows = []
	for pair in range(pairs):
		pair_amount = amount / (2**pair)
		rows.append(
			{
				"account": accounts["1400"],
				"party_type": "Customer",
				"party": CUSTOMER,
				"debit_in_account_currency": pair_amount,
				"cost_center": _cost_center(),
				**debit_leg,
			}
		)
		rows.append(
			{
				"account": accounts["1400"],
				"party_type": "Customer",
				"party": CUSTOMER,
				"credit_in_account_currency": pair_amount,
				"cost_center": _cost_center(),
				**credit_leg,
			}
		)
	entry = frappe.get_doc(
		{
			"doctype": "Journal Entry",
			"voucher_type": "Journal Entry",
			"company": COMPANY,
			"posting_date": nowdate(),
			"user_remark": "Neutrale Umbuchung GDPdU",
			"accounts": rows,
		}
	)
	entry.insert()
	entry.submit()
	return entry.name


@contextmanager
def accounts_setting(fieldname: str, value):
	"""Temporarily set one Accounts Settings switch."""
	previous = frappe.db.get_single_value("Accounts Settings", fieldname)
	frappe.db.set_single_value("Accounts Settings", fieldname, value)
	frappe.clear_cache(doctype="Accounts Settings")
	try:
		yield
	finally:
		frappe.db.set_single_value("Accounts Settings", fieldname, previous)
		frappe.clear_cache(doctype="Accounts Settings")


@contextmanager
def accounting_dimension(document_type: str):
	"""A custom accounting dimension on ``document_type`` for the duration of the block.

	Yields its fieldname. ERPNext adds the field to every accounting doctype on insert and
	removes it again on delete (synchronously under the test runner).
	"""
	existing = frappe.db.get_value("Accounting Dimension", {"document_type": document_type}, "fieldname")
	if existing:
		yield existing
		return
	dimension = frappe.get_doc({"doctype": "Accounting Dimension", "document_type": document_type})
	dimension.insert()
	try:
		yield dimension.fieldname
	finally:
		frappe.delete_doc("Accounting Dimension", dimension.name, force=True)
		frappe.clear_cache()


def create_branch(name: str) -> str:
	if not frappe.db.exists("Branch", name):
		frappe.get_doc({"doctype": "Branch", "branch": name}).insert()
	return name


def reconcile(invoice: str, payment: str, advance_account: str | None = None) -> None:
	"""Match ``payment`` to ``invoice`` the way the Payment Reconciliation tool does."""
	pr = frappe.new_doc("Payment Reconciliation")
	pr.company = COMPANY
	pr.party_type = "Customer"
	pr.party = CUSTOMER
	pr.receivable_payable_account = frappe.db.get_value("Sales Invoice", invoice, "debit_to")
	if advance_account:
		pr.default_advance_account = advance_account
	pr.get_unreconciled_entries()
	invoices = [row.as_dict() for row in pr.invoices if row.invoice_number == invoice]
	payments = [row.as_dict() for row in pr.payments if row.reference_name == payment]
	assert invoices and payments, (invoices, payments)
	pr.allocate_entries(frappe._dict({"invoices": invoices, "payments": payments}))
	pr.reconcile()


def unreconcile(payment: str, invoice: str) -> None:
	"""Unlink the allocation of ``payment`` to ``invoice`` the way the Unreconcile tool does."""
	doc = frappe.get_doc(
		{
			"doctype": "Unreconcile Payment",
			"company": COMPANY,
			"voucher_type": "Payment Entry",
			"voucher_no": payment,
		}
	)
	doc.add_references()
	doc.allocations = [row for row in doc.allocations if row.reference_name == invoice]
	assert doc.allocations, f"{payment} is not allocated to {invoice}"
	doc.save()
	doc.submit()


def date_reversal_rows(voucher_no: str, since, timestamp: str, until=None) -> None:
	"""Date the GL reversal rows of ``voucher_no`` written since ``since`` to ``timestamp``.

	One reversal event at a time: the unlinking of an allocation or the cancellation. Rows
	written up to ``until`` (default: now) move, so rows of an earlier event already dated
	into the future stay where they are.
	"""
	frappe.db.sql(
		"""UPDATE `tabGL Entry` SET creation = %(timestamp)s
		WHERE voucher_no = %(voucher_no)s AND remarks LIKE 'On cancellation of %%'
			AND creation BETWEEN %(since)s AND %(until)s""",
		{
			"voucher_no": voucher_no,
			"since": str(since),
			"until": str(until or now_datetime()),
			"timestamp": timestamp,
		},
	)


@contextmanager
def currency_precision_setting(decimals: int | str):
	"""Temporarily set the site's currency precision (System Settings and its default)."""
	previous_setting = frappe.db.get_single_value("System Settings", "currency_precision")
	previous_default = frappe.db.get_default("currency_precision")
	frappe.db.set_single_value("System Settings", "currency_precision", decimals)
	frappe.db.set_default("currency_precision", decimals)
	frappe.clear_cache()
	try:
		yield
	finally:
		frappe.db.set_single_value("System Settings", "currency_precision", previous_setting)
		frappe.db.set_default("currency_precision", previous_default)
		frappe.clear_cache()


@contextmanager
def company_setting(**values):
	"""Temporarily set fields of the test company."""
	fields = list(values)
	previous = frappe.db.get_value("Company", COMPANY, fields, as_dict=True)
	# set_value adds ``modified`` to the dict it is given, so it gets a copy.
	frappe.db.set_value("Company", COMPANY, dict(values))
	frappe.clear_cache(doctype="Company")
	try:
		yield
	finally:
		frappe.db.set_value("Company", COMPANY, {field: previous[field] for field in fields})
		frappe.clear_cache(doctype="Company")


def remove_voucher(doctype: str, name: str | None) -> None:
	"""Cancel a test voucher so the fixture counts of the other tests hold.

	Cancelled, not deleted: deleting the newest voucher reverts the naming series, and
	the next voucher of that name would inherit the orphaned ledger rows.
	"""
	if not name:
		return
	doc = frappe.get_doc(doctype, name)
	if doc.docstatus == 1:
		doc.cancel()


def set_cancellation_time(
	voucher_no: str,
	timestamp: str,
	posting_date: str | None = None,
	ledger_rows: bool = True,
) -> None:
	"""Date the mirrored ledger rows of a cancelled voucher, i.e. the moment of cancellation.

	``posting_date`` moves the mirrored rows' posting date as well, which the immutable
	ledger sets to the cancellation date. ``ledger_rows=False`` leaves the payment ledger
	alone and dates the GL rows only.
	"""
	params = {"timestamp": timestamp, "posting_date": posting_date, "voucher_no": voucher_no}
	frappe.db.sql(
		"""UPDATE `tabGL Entry` SET creation = %(timestamp)s,
			posting_date = COALESCE(%(posting_date)s, posting_date)
		WHERE voucher_no = %(voucher_no)s AND remarks LIKE 'On cancellation of %%'""",
		params,
	)
	if not ledger_rows:
		return
	# The payment ledger keeps the voucher's remark. Receivable rows of an invoice are
	# positive, of a received payment negative; the mirrored rows carry the opposite sign.
	voucher_type = frappe.db.get_value("Payment Ledger Entry", {"voucher_no": voucher_no}, "voucher_type")
	mirrored_sign = ">" if voucher_type == "Payment Entry" else "<"
	frappe.db.sql(
		f"""UPDATE `tabPayment Ledger Entry` SET creation = %(timestamp)s,
			posting_date = COALESCE(%(posting_date)s, posting_date)
		WHERE voucher_no = %(voucher_no)s AND amount {mirrored_sign} 0""",
		params,
	)


def with_immutable_ledger(enabled: bool) -> None:
	"""Switch the v16 immutable ledger of Accounts Settings (no-op on versions without it)."""
	if frappe.get_meta("Accounts Settings").has_field("enable_immutable_ledger"):
		frappe.db.set_single_value("Accounts Settings", "enable_immutable_ledger", int(enabled))
		frappe.clear_cache(doctype="Accounts Settings")


def create_purchase_invoice(accounts: dict[str, str]) -> str:
	existing = frappe.db.get_value(
		"Purchase Invoice", {"company": COMPANY, "supplier": SUPPLIER, "docstatus": 1}, "name"
	)
	if existing:
		return existing

	invoice = frappe.get_doc(
		{
			"doctype": "Purchase Invoice",
			"company": COMPANY,
			"supplier": SUPPLIER,
			"posting_date": nowdate(),
			"due_date": nowdate(),
			"currency": "EUR",
			"conversion_rate": 1,
			"buying_price_list": _price_list("buying"),
			"price_list_currency": "EUR",
			"plc_conversion_rate": 1,
			"credit_to": accounts["1600"],
			"bill_no": "LR-2024-4711",
			"bill_date": nowdate(),
			"items": [
				{
					"item_code": ITEM,
					"qty": 1,
					"uom": _uom(),
					"rate": 250,
					"expense_account": accounts["4980"],
					"cost_center": _cost_center(),
				}
			],
		}
	)
	invoice.insert()
	invoice.submit()
	return invoice.name


def create_asset(accounts: dict[str, str]) -> str:
	"""Create a depreciating asset; ERPNext builds its depreciation schedule on submit."""
	existing = frappe.db.get_value("Asset", {"company": COMPANY, "docstatus": 1}, "name")
	if existing:
		return existing

	_ensure_asset_category(accounts)
	_ensure_asset_item()
	_ensure_location()

	# One period was taken over from the previous system, so ERPNext requires the
	# depreciation to start at least one period after the available-for-use date.
	year = int(nowdate()[:4])
	in_use_since = f"{year - 2}-12-31"
	next_depreciation = f"{year}-12-31"

	values = {
		"doctype": "Asset",
		"company": COMPANY,
		"asset_name": "_Test GDPdU Maschine",
		"item_code": ASSET_ITEM,
		"asset_category": ASSET_CATEGORY,
		"location": ASSET_LOCATION,
		"cost_center": _cost_center(),
		"purchase_date": in_use_since,
		"available_for_use_date": in_use_since,
		"asset_quantity": 1,
		"calculate_depreciation": 1,
		"opening_accumulated_depreciation": ASSET_OPENING_DEPRECIATION,
		"opening_number_of_booked_depreciations": 1,
		# The purchase amount field was renamed between v15 and v16.
		asset_extractor.purchase_amount_field(): ASSET_COST,
		"finance_books": [
			{
				"depreciation_method": "Straight Line",
				"total_number_of_depreciations": 5,
				"frequency_of_depreciation": 12,
				"depreciation_start_date": next_depreciation,
				"expected_value_after_useful_life": 0,
			}
		],
	}
	values.update(_existing_asset_flag())

	asset = frappe.get_doc(values)
	asset.insert()
	asset.submit()
	return asset.name


def create_parallel_asset(accounts: dict[str, str]) -> str:
	"""An asset depreciated in two finance books, with one booked depreciation in each.

	The company's default finance book is the authoritative one; the tax book depreciates
	faster, so mixing the books would be visible in the book value.
	"""
	existing = frappe.db.get_value(
		"Asset", {"company": COMPANY, "asset_name": PARALLEL_ASSET_NAME, "docstatus": 1}, "name"
	)
	if existing:
		return existing

	for book in (FINANCE_BOOK_DEFAULT, FINANCE_BOOK_TAX):
		if not frappe.db.exists("Finance Book", book):
			frappe.get_doc({"doctype": "Finance Book", "finance_book_name": book}).insert()
	frappe.db.set_value("Company", COMPANY, "default_finance_book", FINANCE_BOOK_DEFAULT)
	frappe.clear_document_cache("Company", COMPANY)

	_ensure_asset_category(accounts)
	_ensure_asset_item()
	_ensure_location()

	year = int(nowdate()[:4])
	start = f"{year}-01-01"
	# Starting the schedule at the end of the year books one full year per row; a start
	# on the purchase date would make ERPNext pro-rate the first row to a single day.
	first_depreciation = f"{year}-12-31"
	values = {
		"doctype": "Asset",
		"company": COMPANY,
		"asset_name": PARALLEL_ASSET_NAME,
		"item_code": ASSET_ITEM,
		"asset_category": ASSET_CATEGORY,
		"location": ASSET_LOCATION,
		"cost_center": _cost_center(),
		"purchase_date": start,
		"available_for_use_date": start,
		"asset_quantity": 1,
		"calculate_depreciation": 1,
		"opening_accumulated_depreciation": 0,
		"opening_number_of_booked_depreciations": 0,
		asset_extractor.purchase_amount_field(): PARALLEL_ASSET_COST,
		"finance_books": [
			{
				"finance_book": FINANCE_BOOK_DEFAULT,
				"depreciation_method": "Straight Line",
				"total_number_of_depreciations": 5,
				"frequency_of_depreciation": 12,
				"depreciation_start_date": first_depreciation,
				"expected_value_after_useful_life": 0,
			},
			{
				"finance_book": FINANCE_BOOK_TAX,
				"depreciation_method": "Straight Line",
				"total_number_of_depreciations": 3,
				"frequency_of_depreciation": 12,
				"depreciation_start_date": first_depreciation,
				"expected_value_after_useful_life": 0,
			},
		],
	}
	values.update(_existing_asset_flag())

	asset = frappe.get_doc(values)
	asset.insert()
	asset.submit()

	# Book the first depreciation of each finance book; ERPNext posts one journal entry
	# per schedule row that is due, carrying the schedule's finance book.
	from erpnext.assets.doctype.asset.depreciation import make_depreciation_entry

	for schedule in frappe.get_all(
		"Asset Depreciation Schedule", filters={"asset": asset.name, "docstatus": 1}, pluck="name"
	):
		make_depreciation_entry(schedule, date=first_depreciation)
	return asset.name


def _existing_asset_flag() -> dict:
	"""v15 marks a takeover with is_existing_asset, v16 with asset_type."""
	meta = frappe.get_meta("Asset")
	if meta.has_field("is_existing_asset"):
		return {"is_existing_asset": 1}
	if meta.has_field("asset_type"):
		return {"asset_type": "Existing Asset"}
	return {}


def _ensure_asset_category(accounts: dict[str, str]) -> None:
	if frappe.db.exists("Asset Category", ASSET_CATEGORY):
		return

	frappe.get_doc(
		{
			"doctype": "Asset Category",
			"asset_category_name": ASSET_CATEGORY,
			"finance_books": [
				{
					"depreciation_method": "Straight Line",
					"total_number_of_depreciations": 5,
					"frequency_of_depreciation": 12,
				}
			],
			"accounts": [
				{
					"company_name": COMPANY,
					"fixed_asset_account": accounts["0490"],
					"accumulated_depreciation_account": accounts["0499"],
					"depreciation_expense_account": accounts["4830"],
				}
			],
		}
	).insert()


def _ensure_asset_item() -> None:
	if frappe.db.exists("Item", ASSET_ITEM):
		return

	frappe.get_doc(
		{
			"doctype": "Item",
			"item_code": ASSET_ITEM,
			"item_name": ASSET_ITEM,
			"item_group": _item_group(),
			"stock_uom": _uom(),
			"is_stock_item": 0,
			"is_fixed_asset": 1,
			"asset_category": ASSET_CATEGORY,
		}
	).insert()


def _ensure_location() -> None:
	if not frappe.db.exists("Location", ASSET_LOCATION):
		frappe.get_doc({"doctype": "Location", "location_name": ASSET_LOCATION}).insert()


def create_payment(accounts: dict[str, str], invoice: str) -> str:
	existing = frappe.db.get_value(
		"Payment Entry", {"company": COMPANY, "party": CUSTOMER, "docstatus": 1}, "name"
	)
	if existing:
		return existing

	payment = frappe.get_doc(
		{
			"doctype": "Payment Entry",
			"payment_type": "Receive",
			"company": COMPANY,
			"posting_date": nowdate(),
			"party_type": "Customer",
			"party": CUSTOMER,
			"paid_from": accounts["1400"],
			"paid_to": accounts["1200"],
			"paid_amount": PAYMENT_AMOUNT,
			"received_amount": PAYMENT_AMOUNT,
			"reference_no": "BANK-0815",
			"reference_date": nowdate(),
			"references": [
				{
					"reference_doctype": "Sales Invoice",
					"reference_name": invoice,
					"allocated_amount": PAYMENT_AMOUNT,
				}
			],
		}
	)
	payment.insert()
	payment.submit()
	return payment.name


def ensure_fiscal_year(companies: tuple[str, ...] = ()) -> str:
	"""Bookings need a fiscal year covering their posting date that applies to the companies.

	ERPNext ignores a fiscal year whose company table lists other companies only; on a site
	with several real companies the year of today may be restricted that way.
	"""
	names = frappe.get_all(
		"Fiscal Year",
		filters={"year_start_date": ("<=", nowdate()), "year_end_date": (">=", nowdate())},
		pluck="name",
	)
	for name in names:
		listed = frappe.get_all("Fiscal Year Company", filters={"parent": name}, pluck="company")
		missing = [company for company in companies if listed and company not in listed]
		if not missing:
			return name
		fiscal_year = frappe.get_doc("Fiscal Year", name)
		for company in missing:
			fiscal_year.append("companies", {"company": company})
		fiscal_year.save(ignore_permissions=True)
		return name

	year = nowdate()[:4]
	return (
		frappe.get_doc(
			{
				"doctype": "Fiscal Year",
				"year": year,
				"year_start_date": f"{year}-01-01",
				"year_end_date": f"{year}-12-31",
			}
		)
		.insert()
		.name
	)


def create_company(company: str = COMPANY, abbr: str = ABBR) -> None:
	if frappe.db.exists("Company", company):
		return

	ensure_warehouse_types()

	frappe.get_doc(
		{
			"doctype": "Company",
			"company_name": company,
			"abbr": abbr,
			"default_currency": "EUR",
			"country": "Germany",
		}
	).insert()


def create_account(row, company: str = COMPANY) -> str:
	number, name, root_type, account_type = row
	existing = frappe.db.get_value("Account", {"company": company, "account_number": number}, "name")
	if existing:
		return existing

	root = frappe.get_all(
		"Account",
		filters={"company": company, "root_type": root_type, "is_group": 1},
		order_by="lft asc",
		limit=1,
	)[0].name

	doc = frappe.get_doc(
		{
			"doctype": "Account",
			"company": company,
			"account_name": name,
			"account_number": number,
			"parent_account": root,
			"root_type": root_type,
			"account_type": account_type or None,
			"account_currency": "EUR",
			"is_group": 0,
		}
	)
	if account_type == "Tax":
		doc.tax_rate = 19.0
	doc.insert()
	return doc.name


def create_party(doctype: str, name: str, tax_id: str) -> None:
	"""Create a customer or supplier whose document name equals ``name``.

	A site may name customers by naming series (Selling Settings) and default to
	a group-type customer group; neither must change what the tests see.
	"""
	if not frappe.db.exists(doctype, name):
		values = {
			"doctype": doctype,
			f"{doctype.lower()}_name": name,
			f"{doctype.lower()}_type": "Company",
			"tax_id": tax_id,
		}
		values[f"{doctype.lower()}_group"] = _party_group(f"{doctype} Group")
		party = frappe.get_doc(values)
		party.insert()
		if party.name != name:
			frappe.rename_doc(doctype, party.name, name, force=True)

	if frappe.db.exists("Address", {"address_title": name}):
		return

	ensure_address_template()

	frappe.get_doc(
		{
			"doctype": "Address",
			"address_title": name,
			"address_type": "Billing",
			"address_line1": "Musterstraße 1",
			"city": "Berlin",
			"pincode": "10115",
			"country": "Germany",
			"is_primary_address": 1,
			"links": [{"link_doctype": doctype, "link_name": name}],
		}
	).insert()


def _party_group(doctype: str) -> str:
	"""A leaf customer/supplier group; ERPNext refuses group-type ones on a party."""
	existing = frappe.db.get_value(doctype, {"is_group": 0}, "name")
	if existing:
		return existing

	fieldname = doctype.lower().replace(" ", "_") + "_name"
	parent_field = "parent_" + doctype.lower().replace(" ", "_")
	group = frappe.get_doc({"doctype": doctype, fieldname: "_Test GDPdU Gruppe", "is_group": 0})
	parent = frappe.db.get_value(doctype, {"is_group": 1}, "name")
	if parent:
		group.set(parent_field, parent)
	return group.insert().name


def create_bookings(
	accounts: dict[str, str],
	company: str = COMPANY,
	customer: str = CUSTOMER,
	supplier: str = SUPPLIER,
	remark: str = "Testbuchung GDPdU",
) -> None:
	"""Two journal entries: a sale against the customer, an expense against the supplier."""
	if frappe.db.exists("Journal Entry", {"company": company, "user_remark": f"{remark} Erlös"}):
		return

	sales = frappe.get_doc(
		{
			"doctype": "Journal Entry",
			"voucher_type": "Journal Entry",
			"company": company,
			"posting_date": nowdate(),
			"user_remark": f"{remark} Erlös",
			"accounts": [
				{
					"account": accounts["1400"],
					"party_type": "Customer",
					"party": customer,
					"debit_in_account_currency": 1190,
				},
				{"account": accounts["8400"], "credit_in_account_currency": 1000},
				{"account": accounts["1776"], "credit_in_account_currency": 190},
			],
		}
	)
	sales.insert()
	sales.submit()

	purchase = frappe.get_doc(
		{
			"doctype": "Journal Entry",
			"voucher_type": "Journal Entry",
			"company": company,
			"posting_date": nowdate(),
			"user_remark": f"{remark} Aufwand",
			"accounts": [
				{"account": accounts["4980"], "debit_in_account_currency": 100},
				{
					"account": accounts["1600"],
					"party_type": "Supplier",
					"party": supplier,
					"credit_in_account_currency": 100,
				},
			],
		}
	)
	purchase.insert()
	purchase.submit()
