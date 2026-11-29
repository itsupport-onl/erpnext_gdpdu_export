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
			ple.company
		FROM `tabPayment Ledger Entry` ple
		WHERE ple.company = %(company)s
			AND ple.docstatus = 1
			AND ple.posting_date <= %(to_date)s
			AND IFNULL(ple.finance_book, '') IN ('', %(finance_book)s)
			AND ple.party_type = %(party_type)s
			AND IFNULL(ple.party, '') != ''
			AND ple.account_type = %(account_type)s
"""

#: The GL mirrored rows of the classic ledger created after the key date, each as the
#: negation of its ledger twin: a reversal that did not exist yet at the key date is undone
#: again. Every mirrored ledger row has a GL twin written in the same transaction from the
#: same reversed rows (same account, party and amount; ``amount`` is signed per account type
#: like ERPNext's ledger), and GL rows are the only rows that mark a reversal ("On
#: cancellation of"), so each reversal counts from the moment it was booked, whatever
#: cancelled it: the document, or the unlinking of one allocation of an advance. The settled
#: document comes from the GL row; ERPNext blanks ``against_voucher`` of GL rows when a
#: reference is removed (an invoice cancelled, an allocation unlinked) but leaves the
#: delinked ledger rows alone, so the twin supplies it then: the latest ledger row of the
#: same account, party, amount and line (``voucher_detail_no``: the reference row of a
#: payment's advance allocation, the account row of a journal entry; blank for the party
#: rows of a classic payment) written before the GL row. Rows of one cancellation that
#: agree in all of these settle the same document, so the choice among them is immaterial.
_UNDONE_REVERSALS = f"""
		SELECT
			gle.party, gle.account, gle.posting_date,
			-(CASE WHEN acc.account_type = 'Receivable'
				THEN gle.debit - gle.credit ELSE gle.credit - gle.debit END) AS amount,
			gle.voucher_type, gle.voucher_no,
			COALESCE(NULLIF(gle.against_voucher_type, ''), twin.against_voucher_type, gle.voucher_type),
			COALESCE(NULLIF(gle.against_voucher, ''), twin.against_voucher_no, gle.voucher_no),
			gle.company
		FROM `tabGL Entry` gle
		JOIN `tabAccount` acc ON acc.name = gle.account
		LEFT JOIN `tabPayment Ledger Entry` twin ON twin.name = (
			SELECT candidate.name FROM `tabPayment Ledger Entry` candidate
			WHERE candidate.voucher_type = gle.voucher_type AND candidate.voucher_no = gle.voucher_no
				AND candidate.account = gle.account AND candidate.party = gle.party
				AND IFNULL(candidate.voucher_detail_no, '') = IFNULL(gle.voucher_detail_no, '')
				AND ROUND(candidate.amount, 2) = ROUND(CASE WHEN acc.account_type = 'Receivable'
					THEN gle.debit - gle.credit ELSE gle.credit - gle.debit END, 2)
				AND candidate.creation <= gle.creation
			ORDER BY candidate.creation DESC LIMIT 1
		)
		WHERE gle.company = %(company)s
			AND gle.is_cancelled = 1
			AND gle.remarks LIKE '{REVERSAL_REMARK}'
			AND DATE(gle.creation) > %(to_date)s
			AND gle.posting_date <= %(to_date)s
			AND IFNULL(gle.finance_book, '') IN ('', %(finance_book)s)
			AND gle.party_type = %(party_type)s
			AND IFNULL(gle.party, '') != ''
			AND acc.account_type = %(account_type)s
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
_OPEN_ITEMS = f"""
	SELECT
		row.party AS party,
		row.open_voucher AS open_voucher,
		MIN(row.open_voucher_type) AS open_voucher_type,
		row.account AS account,
		MIN(row.posting_date) AS posting_date,
		SUM(row.amount) AS open_amount
	FROM (
		SELECT
			row.party, row.account, row.posting_date, row.amount,
			CASE WHEN row.voucher_no = row.against_voucher_no OR {_TARGET_IN_STOCK}
				THEN row.against_voucher_no ELSE row.voucher_no END AS open_voucher,
			CASE WHEN row.voucher_no = row.against_voucher_no OR {_TARGET_IN_STOCK}
				THEN row.against_voucher_type ELSE row.voucher_type END AS open_voucher_type
		FROM (
			{_LEDGER_ROWS}
			UNION ALL
			{_UNDONE_REVERSALS}
		) row
	) row
	GROUP BY row.party, row.open_voucher, row.account
	HAVING ROUND(SUM(row.amount), 2) <> 0
	ORDER BY row.party, open_voucher
"""


def get_open_items(ctx: ExtractionContext, party_type: str) -> list:
	"""Return the open items of one party type; cached because two tables need them."""
	cache_key = ("open_items", party_type)
	if cache_key not in ctx.cache:
		ctx.cache[cache_key] = frappe.db.sql(
			_OPEN_ITEMS,
			{
				"company": ctx.company,
				"to_date": ctx.to_date,
				"finance_book": ctx.finance_book,
				"party_type": party_type,
				"account_type": _ACCOUNT_TYPES[party_type],
			},
			as_dict=True,
		)
	return ctx.cache[cache_key]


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
