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
#: rows ``delinked`` and adds mirrored rows; a voucher cancelled after the key date keeps its
#: original rows. ERPNext writes the mirrored ledger rows before it rewrites the GL remarks,
#: so they carry the voucher's own remark and are told apart as the delinked rows written
#: last. Rows delinked for other reasons (unreconciliation) have no mirrored GL rows and
#: stay hidden.
_BOOKED = f"""AND (
		IFNULL(ple.delinked, 0) = 0
		OR (
			{cancelled_after_key_date("ple.voucher_type", "ple.voucher_no")}
			AND ple.creation < (
				SELECT MAX(twin.creation) FROM `tabPayment Ledger Entry` twin
				WHERE twin.voucher_type = ple.voucher_type AND twin.voucher_no = ple.voucher_no
					AND twin.delinked = 1
			)
		)
	)"""

#: ``amount`` is signed per account type by ERPNext: debit balances for receivables, credit
#: balances for payables, so a positive sum is open for customers and suppliers alike.
#: ``against_voucher_no`` is the settled document: a payment or credit note points to the
#: invoice, everything else stands for itself.
_OPEN_ITEMS = f"""
	SELECT
		ple.party AS party,
		ple.against_voucher_no AS open_voucher,
		MIN(ple.against_voucher_type) AS open_voucher_type,
		ple.account AS account,
		MIN(ple.posting_date) AS posting_date,
		SUM(ple.amount) AS open_amount
	FROM `tabPayment Ledger Entry` ple
	WHERE ple.company = %(company)s
		AND ple.docstatus = 1
		AND ple.posting_date <= %(to_date)s
		{_BOOKED}
		AND IFNULL(ple.finance_book, '') IN ('', %(finance_book)s)
		AND ple.party_type = %(party_type)s
		AND IFNULL(ple.party, '') != ''
		AND ple.account_type = %(account_type)s
	GROUP BY ple.party, ple.against_voucher_no, ple.account
	HAVING ROUND(SUM(ple.amount), 2) <> 0
	ORDER BY ple.party, open_voucher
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
