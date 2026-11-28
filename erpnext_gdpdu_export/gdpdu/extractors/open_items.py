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

from .base import ExtractionContext, cancelled_after_key_date

CUSTOMER = "Customer"
SUPPLIER = "Supplier"

_ACCOUNT_TYPES = {CUSTOMER: "Receivable", SUPPLIER: "Payable"}

#: Rows that were booked at the key date, the payment-ledger twin of
#: :data:`~.base.GL_ENTRY_BOOKED_CONDITION`: cancellation in the classic ledger flags the
#: rows ``delinked`` and adds one mirrored row per ledger row; a voucher cancelled after the
#: key date keeps its original rows. ERPNext writes the mirrored ledger rows before it
#: rewrites the GL remarks, so they carry the voucher's own remark and no mark of their own,
#: and its cancellation loop delinks row by row, touching ``modified`` of rows it already
#: inserted, so neither remark nor ``modified`` nor booking attributes tell them apart. The
#: order of creation does: every original row exists before the cancellation inserts the
#: first mirrored row, and each original is mirrored exactly once, so of a cancelled
#: voucher's delinked rows the earlier half are the originals and the later half the
#: mirrored rows. This holds however the rows look: for identical legs of a transfer with
#: "Merge Similar Account Heads" switched off as well as for legs that differ only in a
#: custom accounting dimension. Rows delinked for other reasons (unreconciliation) have no
#: mirrored GL rows and stay hidden.
_BOOKED = f"""AND (
		IFNULL(ple.delinked, 0) = 0
		OR (
			{cancelled_after_key_date("ple.voucher_type", "ple.voucher_no")}
			AND 2 * (
				SELECT COUNT(*) FROM `tabPayment Ledger Entry` earlier
				WHERE earlier.voucher_type = ple.voucher_type
					AND earlier.voucher_no = ple.voucher_no
					AND earlier.delinked = 1
					AND earlier.creation < ple.creation
			) < (
				SELECT COUNT(*) FROM `tabPayment Ledger Entry` cancelled
				WHERE cancelled.voucher_type = ple.voucher_type
					AND cancelled.voucher_no = ple.voucher_no
					AND cancelled.delinked = 1
			)
		)
	)"""

#: The settled document is part of the stock at the key date: its own ledger row (a
#: document points to itself) exists for the same party and account within the exported
#: finance books (the authoritative one and rows without a book, as in the main query),
#: booked on or before the key date and not cancelled by then. A payment matched to an invoice
#: that is only booked after the key date (advance payment) stands for itself, as in
#: ERPNext's receivable and payable reports.
_TARGET_IN_STOCK = f"""EXISTS (
			SELECT 1 FROM `tabPayment Ledger Entry` target
			WHERE target.company = ple.company AND target.docstatus = 1
				AND target.voucher_type = ple.against_voucher_type
				AND target.voucher_no = ple.against_voucher_no
				AND target.against_voucher_no = ple.against_voucher_no
				AND IFNULL(target.party, '') = IFNULL(ple.party, '')
				AND target.account = ple.account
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
			ple.party, ple.account, ple.posting_date, ple.amount,
			CASE WHEN ple.voucher_no = ple.against_voucher_no OR {_TARGET_IN_STOCK}
				THEN ple.against_voucher_no ELSE ple.voucher_no END AS open_voucher,
			CASE WHEN ple.voucher_no = ple.against_voucher_no OR {_TARGET_IN_STOCK}
				THEN ple.against_voucher_type ELSE ple.voucher_type END AS open_voucher_type
		FROM `tabPayment Ledger Entry` ple
		WHERE ple.company = %(company)s
			AND ple.docstatus = 1
			AND ple.posting_date <= %(to_date)s
			{_BOOKED}
			AND IFNULL(ple.finance_book, '') IN ('', %(finance_book)s)
			AND ple.party_type = %(party_type)s
			AND IFNULL(ple.party, '') != ''
			AND ple.account_type = %(account_type)s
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
