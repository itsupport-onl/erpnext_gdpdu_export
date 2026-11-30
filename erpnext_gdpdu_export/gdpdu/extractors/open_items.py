"""Open items at the end of the export period (SPEC.md, stage 2).

Source is ERPNext's Payment Ledger Entry, not the GL Entry: when a payment is matched
to an invoice later (Payment Reconciliation), ERPNext rebuilds only the payment ledger
and leaves ``against_voucher`` of the GL rows as it was, so the ledger alone knows which
document a payment settles. Balances are computed from the ledger rows up to the key
date instead of the current outstanding amount of the documents, so the result is the
state at the key date; the allocation counts at the payment's posting date, as in
ERPNext's receivable and payable reports and in zahlungszuordnungen.csv.
"""

from __future__ import annotations

from collections.abc import Iterator

import frappe
from frappe.model.meta import get_field_precision
from frappe.utils import cint

from ..schema import DEFAULT_ACCURACY
from .base import REVERSAL_REMARK, ExtractionContext, cancelled_after_key_date

CUSTOMER = "Customer"
SUPPLIER = "Supplier"

_ACCOUNT_TYPES = {CUSTOMER: "Receivable", SUPPLIER: "Payable"}

#: Every ledger row booked on or before the key date, cancelled or not: in ERPNext's
#: classic ledger a cancellation flags the rows ``delinked`` and adds mirrored rows with the
#: original posting date, and a voucher cancelled after the key date was still in the books
#: then. The mirrored ledger rows cannot be told from the originals (they carry the
#: voucher's own remark, and merging on submit or an unlinked allocation makes their
#: number, amounts and order differ from the originals'), so instead of guessing which
#: ledger rows are mirrors the query takes all of them, which net to the state after the
#: cancellation, and adds back what :data:`_UNDONE_REVERSALS` finds. Live mirrored rows
#: of the immutable ledger carry the cancellation date and need no correction.
_LEDGER_ROWS = """
		SELECT
			ple.party, ple.account, ple.posting_date, ple.amount,
			ple.voucher_type, ple.voucher_no, ple.against_voucher_type, ple.against_voucher_no,
			ple.company, 0 AS unresolved
		FROM `tabPayment Ledger Entry` ple
		WHERE ple.company = %(company)s
			AND ple.docstatus = 1
			AND ple.posting_date <= %(to_date)s
			AND IFNULL(ple.finance_book, '') IN ('', %(finance_book)s)
			AND ple.party_type = %(party_type)s
			AND IFNULL(ple.party, '') != ''
			AND ple.account_type = %(account_type)s
"""

#: Suffix of the document number under which reversals whose settled document ERPNext
#: no longer records are listed (see :data:`_TWINS`).
UNRESOLVED_SUFFIX = " (Zuordnung ungeklärt)"

#: The signed ledger amount of the GL row ``gle``, unrounded: ERPNext's ledger ``amount``
#: is debit − credit for receivables and credit − debit for payables.
_GL_LEDGER_AMOUNT = """(CASE WHEN acc.account_type = 'Receivable'
				THEN gle.debit - gle.credit ELSE gle.credit - gle.debit END)"""

#: Decimals at which two ledger amounts count as equal when rows are matched: finer than
#: any currency, coarser than the noise of a decimal column. Balances are rounded at the
#: currency precision of the site only once they are summed (see :data:`_OPEN_ITEMS`).
_MATCH_DECIMALS = 6


def _twins(select: str) -> str:
	"""Correlated subquery over the ledger twins of the GL mirrored row ``gle``.

	ERPNext blanks ``against_voucher`` of GL rows when a reference is removed (an invoice
	cancelled, an allocation unlinked) but leaves the delinked ledger rows alone, so the
	ledger rows of the same voucher, account, party, line (``voucher_detail_no``: the
	reference row of a payment's advance allocation; blank for the party rows of a classic
	payment and for journal entries, whose rows carry only ``reference_detail_no``) and
	amount still name the document. Each GL row of the voucher, original or mirrored, has
	exactly one such ledger twin, so of the ledger rows naming one document as many are
	taken as GL rows of the group still name it: of a classic payment settling two invoices
	with equal amounts, cancelled and then stripped of one invoice, the invoice still named
	belongs to the row still naming it. What remains names the document when it is one;
	several remaining documents (both invoices stripped; a journal entry settling invoices
	against credit notes of equal amounts, stripped of all of them) cannot be told apart.
	Written as correlated subqueries on purpose: joined as a grouped derived table, MariaDB
	10.6 evaluated the grouping per outer row and resolved the inner GL rows to the outer
	one.
	"""
	return f"""(
				SELECT {select} FROM `tabPayment Ledger Entry` ledger
				WHERE ledger.voucher_type = gle.voucher_type AND ledger.voucher_no = gle.voucher_no
					AND ledger.account = gle.account AND ledger.party = gle.party
					AND IFNULL(ledger.voucher_detail_no, '') = IFNULL(gle.voucher_detail_no, '')
					AND ROUND(ledger.amount, {_MATCH_DECIMALS})
						= ROUND({_GL_LEDGER_AMOUNT}, {_MATCH_DECIMALS})
					AND (
						SELECT COUNT(*) FROM `tabPayment Ledger Entry` same_target
						WHERE same_target.voucher_type = ledger.voucher_type
							AND same_target.voucher_no = ledger.voucher_no
							AND same_target.account = ledger.account AND same_target.party = ledger.party
							AND IFNULL(same_target.voucher_detail_no, '')
								= IFNULL(ledger.voucher_detail_no, '')
							AND ROUND(same_target.amount, {_MATCH_DECIMALS})
								= ROUND(ledger.amount, {_MATCH_DECIMALS})
							AND same_target.against_voucher_type = ledger.against_voucher_type
							AND same_target.against_voucher_no = ledger.against_voucher_no
					) > (
						SELECT COUNT(*) FROM `tabGL Entry` named
						WHERE named.voucher_type = ledger.voucher_type
							AND named.voucher_no = ledger.voucher_no
							AND named.account = ledger.account AND named.party = ledger.party
							AND IFNULL(named.voucher_detail_no, '') = IFNULL(ledger.voucher_detail_no, '')
							AND ROUND(CASE WHEN ledger.account_type = 'Receivable'
								THEN named.debit - named.credit ELSE named.credit - named.debit END,
								{_MATCH_DECIMALS}) = ROUND(ledger.amount, {_MATCH_DECIMALS})
							AND named.against_voucher_type = ledger.against_voucher_type
							AND named.against_voucher = ledger.against_voucher_no
					)
			)"""


#: The GL mirrored rows of the classic ledger created after the key date, each as the
#: negation of its ledger twin: a reversal that did not exist yet at the key date is undone
#: again. Every mirrored ledger row has a GL twin written in the same transaction from the
#: same reversed rows (same account, party and amount; ``amount`` is signed per account type
#: like ERPNext's ledger), and GL rows are the only rows that mark a reversal ("On
#: cancellation of"), so each reversal counts from the moment it was booked, whatever
#: cancelled it: the document, or the unlinking of one allocation of an advance. The amount
#: is taken as booked, unrounded, so that legs of 40,006 and 79,006 undo an invoice of
#: 119,012 exactly. The settled document comes from the GL row, or from its ledger twins
#: where ERPNext blanked it (:func:`_twins`); where the twins do not name exactly one
#: document the reversal is listed under the voucher itself with
#: :data:`UNRESOLVED_SUFFIX` and ``unresolved = 1``, which the export reports as a warning
#: whatever the balance (:data:`_UNRESOLVED_REVERSALS`).
_UNDONE_REVERSALS = f"""
		SELECT
			rev.party, rev.account, rev.posting_date, rev.amount, rev.voucher_type, rev.voucher_no,
			CASE WHEN rev.targets <> 1 THEN rev.voucher_type
				ELSE COALESCE(rev.against_voucher_type, rev.twin_type, rev.voucher_type) END
				AS against_voucher_type,
			CASE WHEN rev.targets <> 1 THEN CONCAT(rev.voucher_no, '{UNRESOLVED_SUFFIX}')
				ELSE COALESCE(rev.against_voucher_no, rev.twin_no, rev.voucher_no) END
				AS against_voucher_no,
			rev.company,
			CASE WHEN rev.targets <> 1 THEN 1 ELSE 0 END AS unresolved
		FROM (
			SELECT
				gle.party, gle.account, gle.posting_date, -{_GL_LEDGER_AMOUNT} AS amount,
				gle.voucher_type, gle.voucher_no, gle.company,
				NULLIF(gle.against_voucher_type, '') AS against_voucher_type,
				NULLIF(gle.against_voucher, '') AS against_voucher_no,
				CASE WHEN IFNULL(gle.against_voucher, '') = ''
					THEN {_twins("COUNT(DISTINCT ledger.against_voucher_type, ledger.against_voucher_no)")}
					ELSE 1 END AS targets,
				CASE WHEN IFNULL(gle.against_voucher, '') = ''
					THEN {_twins("MAX(ledger.against_voucher_type)")} END AS twin_type,
				CASE WHEN IFNULL(gle.against_voucher, '') = ''
					THEN {_twins("MAX(ledger.against_voucher_no)")} END AS twin_no
			FROM `tabGL Entry` gle
			JOIN `tabAccount` acc ON acc.name = gle.account
			WHERE gle.company = %(company)s
				AND gle.is_cancelled = 1
				AND gle.remarks LIKE '{REVERSAL_REMARK}'
				AND DATE(gle.creation) > %(to_date)s
				AND gle.posting_date <= %(to_date)s
				AND IFNULL(gle.finance_book, '') IN ('', %(finance_book)s)
				AND gle.party_type = %(party_type)s
				AND IFNULL(gle.party, '') != ''
				AND acc.account_type = %(account_type)s
		) rev
"""

#: The reversals whose settled document could not be told, by voucher: the warning is
#: derived from these rows, not from the open items that remain, because corrections of
#: both signs (invoices against credit notes) net to zero and leave no open item behind.
_UNRESOLVED_REVERSALS = f"""
	SELECT rev.against_voucher_no AS marker, COUNT(*) AS rows_count
	FROM ({_UNDONE_REVERSALS}) rev
	WHERE rev.unresolved = 1
	GROUP BY rev.against_voucher_no
	ORDER BY rev.against_voucher_no
"""

#: The settled document is part of the stock at the key date: its own ledger row (a
#: document points to itself) exists for the same party and account within the exported
#: finance books (the authoritative one and rows without a book, as in the main query),
#: booked on or before the key date and not cancelled by then. A payment matched to an invoice
#: that is only booked after the key date (advance payment) stands for itself, as in
#: ERPNext's receivable and payable reports.
_TARGET_IN_STOCK = f"""EXISTS (
			SELECT 1 FROM `tabPayment Ledger Entry` target
			WHERE target.company = row.company AND target.docstatus = 1
				AND target.voucher_type = row.against_voucher_type
				AND target.voucher_no = row.against_voucher_no
				AND target.against_voucher_no = row.against_voucher_no
				AND IFNULL(target.party, '') = IFNULL(row.party, '')
				AND target.account = row.account
				AND IFNULL(target.finance_book, '') IN ('', %(finance_book)s)
				AND target.posting_date <= %(to_date)s
				AND (
					IFNULL(target.delinked, 0) = 0
					OR {cancelled_after_key_date("target.voucher_type", "target.voucher_no")}
				)
		)"""

#: ``amount`` is signed per account type by ERPNext: debit balances for receivables, credit
#: balances for payables, so a positive sum is open for customers and suppliers alike.
#: ``against_voucher_no`` is the settled document: a payment or credit note points to the
#: invoice, everything else stands for itself. The inner query resolves the document per
#: row (see :data:`_TARGET_IN_STOCK`), the outer one sums per party, document and account.
#: Rows are summed unrounded and the balance is rounded once, at the currency precision of
#: the site; a balance of zero is left out unless it carries unresolved reversals, whose
#: marker stays visible whatever the balance.
_OPEN_ITEMS = f"""
	SELECT
		row.party AS party,
		row.open_voucher AS open_voucher,
		MIN(row.open_voucher_type) AS open_voucher_type,
		row.account AS account,
		MIN(row.posting_date) AS posting_date,
		SUM(row.amount) AS open_amount,
		MAX(row.unresolved) AS unresolved
	FROM (
		SELECT
			row.party, row.account, row.posting_date, row.amount, row.unresolved,
			CASE WHEN row.unresolved = 1 OR row.voucher_no = row.against_voucher_no
					OR {_TARGET_IN_STOCK}
				THEN row.against_voucher_no ELSE row.voucher_no END AS open_voucher,
			CASE WHEN row.unresolved = 1 OR row.voucher_no = row.against_voucher_no
					OR {_TARGET_IN_STOCK}
				THEN row.against_voucher_type ELSE row.voucher_type END AS open_voucher_type
		FROM (
			{_LEDGER_ROWS}
			UNION ALL
			{_UNDONE_REVERSALS}
		) row
	) row
	GROUP BY row.party, row.open_voucher, row.account
	HAVING ROUND(SUM(row.amount), %(precision)s) <> 0 OR MAX(row.unresolved) = 1
	ORDER BY row.party, open_voucher
"""


def currency_precision(company: str | None = None) -> int:
	"""Decimals ERPNext rounds the ledger amounts of a company to.

	Frappe resolves the precision itself, for ``GL Entry.debit`` as ERPNext's general
	ledger does: the currency precision of the System Settings, else the decimals of the
	number format (v16: of the company currency, where the site takes the format from
	the currency). An explicit ``0`` is kept wherever Frappe keeps it (16.50.0 and
	later, frappe/frappe#42083); v15 and earlier v16 releases treat it as unset. Asking
	Frappe keeps the open items in step with what the site books, release by release.
	"""
	currency = frappe.get_cached_value("Company", company, "default_currency") if company else None
	field = frappe.get_meta("GL Entry").get_field("debit")
	precision = get_field_precision(field, currency=currency) if field else None
	return DEFAULT_ACCURACY if precision is None else cint(precision)


def get_open_items(ctx: ExtractionContext, party_type: str) -> list:
	"""Return the open items of one party type; cached because two tables need them.

	The first call also reports the reversals whose settled document could not be told.
	"""
	cache_key = ("open_items", party_type)
	if cache_key not in ctx.cache:
		params = {
			"company": ctx.company,
			"to_date": ctx.to_date,
			"finance_book": ctx.finance_book,
			"party_type": party_type,
			"account_type": _ACCOUNT_TYPES[party_type],
			"precision": currency_precision(ctx.company),
		}
		ctx.cache[cache_key] = frappe.db.sql(_OPEN_ITEMS, params, as_dict=True)
		for unresolved in frappe.db.sql(_UNRESOLVED_REVERSALS, params, as_dict=True):
			_warn_unresolved(ctx, unresolved.marker)
	return ctx.cache[cache_key]


def _warn_unresolved(ctx: ExtractionContext, marker: str) -> None:
	ctx.protocol.add_warning(
		code="unresolved_allocation",
		message=(
			"Mindestens eine nach dem Stichtag stornierte Zahlungszuordnung lässt sich "
			"keiner Rechnung mehr eindeutig zuordnen."
		),
		hint=(
			"ERPNext hat die Rechnungsreferenz der Stornozeile beim Storno der Rechnung "
			"geleert, und mehrere gleich hohe Zuordnungen kommen in Frage. Der Betrag "
			f"steht unter dem Beleg mit dem Zusatz „{UNRESOLVED_SUFFIX.strip()}“, auch bei "
			"einem Saldo von 0,00; der Saldo der Partei ist vollständig, die betroffenen "
			"Rechnungen erscheinen einzeln als offen. Klären Sie die Zuordnung anhand der "
			"Belege."
		),
		sample=marker,
	)


def get_parties_with_open_items(ctx: ExtractionContext, party_type: str) -> set[str]:
	"""Parties that still have an open item — their master data must be exported."""
	return {row.party for row in get_open_items(ctx, party_type) if row.party}


def iter_customers(ctx: ExtractionContext) -> Iterator[dict]:
	yield from _iter_rows(ctx, CUSTOMER)


def iter_suppliers(ctx: ExtractionContext) -> Iterator[dict]:
	yield from _iter_rows(ctx, SUPPLIER)


def _iter_rows(ctx: ExtractionContext, party_type: str) -> Iterator[dict]:
	for row in get_open_items(ctx, party_type):
		yield {
			"Partei": row.party,
			"Beleg": row.open_voucher,
			"Konto": ctx.account_key(row.account),
			"Belegart": row.open_voucher_type,
			"Belegdatum": row.posting_date,
			"OffenerBetrag": row.open_amount,
			"Waehrung": ctx.currency,
			"Stichtag": ctx.to_date,
		}
