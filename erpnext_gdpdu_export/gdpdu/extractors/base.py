"""Shared state and helpers for the extractors.

Every extractor is read-only: it runs SELECTs against accounting data and never
writes (CONTRIBUTING.md rule 1).
"""

from __future__ import annotations

from dataclasses import dataclass, field

import frappe

from ..protocol import Protocol

#: Rows fetched per database round trip, so large journals never load at once.
DEFAULT_CHUNK_SIZE = 5000


#: SQL fragment for GL queries: only the authoritative finance book and entries without one.
#: The query's params must carry ``finance_book`` (see :attr:`ExtractionContext.finance_book`).
FINANCE_BOOK_CONDITION = "AND IFNULL(gle.finance_book, '') IN ('', %(finance_book)s)"

#: ``remarks`` of the mirrored rows ERPNext inserts when a voucher is cancelled. The
#: doubled percent sign survives ``str.format`` and becomes a LIKE wildcard in pymysql.
REVERSAL_REMARK = "On cancellation of %%"


def cancelled_after_key_date(voucher_type: str, voucher_no: str) -> str:
	"""SQL predicate: the voucher named by the two SQL expressions was cancelled after ``to_date``.

	ERPNext's classic ledger cancels a voucher by flagging its rows ``is_cancelled = 1``
	and inserting mirrored rows with the same flag and the same posting date; the
	immutable ledger of v16 keeps every row live and posts the mirrored rows on the
	cancellation date. In both modes the mirrored rows carry the remark
	"On cancellation of" and their ``creation`` records when that happened, so the
	predicate reads neither ``is_cancelled`` nor ``posting_date``. The export shows the
	books as they stood at the key date: a voucher cancelled afterwards was booked then.
	The latest mirrored row dates the cancellation of the document: a payment booked on
	a separate advance account gets mirrored rows each time an allocation is unlinked
	while the document itself stays submitted, and only the last reversal is its
	cancellation. Without mirrored rows the predicate is NULL, i.e. false, and a cancelled
	voucher stays hidden. The query's params must carry ``to_date``.
	"""
	return f"""(
			SELECT DATE(MAX(rev.creation)) FROM `tabGL Entry` rev
			WHERE rev.voucher_type = {voucher_type} AND rev.voucher_no = {voucher_no}
				AND rev.remarks LIKE '{REVERSAL_REMARK}'
		) > %(to_date)s"""


def reversed_after_key_date(alias: str) -> str:
	"""SQL predicate: the flagged GL row ``alias`` was reversed after ``to_date``.

	Per row, not per voucher: a payment booked on a separate advance account is reversed
	in parts, the rows of one allocation when it is unlinked (ERPNext's partial
	cancellation reverses the rows of one ``voucher_detail_no``, the payment's reference
	row), the rest when the document is cancelled. Each mirrored row carries the line of
	the row it reverses, so the earliest mirrored row of the same voucher and line dates
	the reversal of that row; a merged row keeps the line of its first part and is
	reversed when that part is. A row whose line has no mirrored row of its own falls
	back to the voucher's cancellation (its last mirrored row). The query's params must
	carry ``to_date``.
	"""
	return f"""COALESCE(
			(
				SELECT DATE(MIN(rev.creation)) FROM `tabGL Entry` rev
				WHERE rev.voucher_type = {alias}.voucher_type AND rev.voucher_no = {alias}.voucher_no
					AND rev.remarks LIKE '{REVERSAL_REMARK}'
					AND IFNULL(rev.voucher_detail_no, '') = IFNULL({alias}.voucher_detail_no, '')
			),
			(
				SELECT DATE(MAX(rev.creation)) FROM `tabGL Entry` rev
				WHERE rev.voucher_type = {alias}.voucher_type AND rev.voucher_no = {alias}.voucher_no
					AND rev.remarks LIKE '{REVERSAL_REMARK}'
			)
		) > %(to_date)s"""


#: SQL fragment for GL queries: rows that were booked at the key date. Live rows always,
#: flagged rows only if their reversal came after ``to_date`` (see
#: :func:`reversed_after_key_date`), and never the mirrored rows themselves. A voucher
#: cancelled on or before the key date disappears entirely, as in ERPNext's own ledger
#: reports; an allocation unlinked on or before the key date disappears while the rest
#: of its payment stays, so the journal agrees with the open items at every key date.
#: The immutable ledger of ERPNext v16 posts mirrored rows as live entries on the
#: cancellation date instead; they pass the first branch like any other live row.
GL_ENTRY_BOOKED_CONDITION = f"""AND (
			IFNULL(gle.is_cancelled, 0) = 0
			OR (
				IFNULL(gle.remarks, '') NOT LIKE '{REVERSAL_REMARK}'
				AND {reversed_after_key_date("gle")}
			)
		)"""


def document_booked_condition(alias: str, doctype: str) -> str:
	"""SQL fragment for document queries: submitted, or cancelled only after the key date.

	Keeps the document level (invoices, payments) consistent with journal and open items:
	a document whose GL rows count at the key date is listed as a document as well.
	"""
	return (
		f"AND ({alias}.docstatus = 1 OR ({alias}.docstatus = 2 "
		f"AND {cancelled_after_key_date(repr(doctype), f'{alias}.name')}))"
	)


def iter_chunks(query: str, params: dict, chunk_size: int):
	"""Yield rows of ``query`` in chunks; the query must be written without LIMIT."""
	start = 0
	while True:
		batch = frappe.db.sql(
			f"{query} LIMIT {int(chunk_size)} OFFSET {int(start)}",
			params,
			as_dict=True,
		)
		if not batch:
			return

		yield from batch

		if len(batch) < chunk_size:
			return
		start += chunk_size


@dataclass
class AccountInfo:
	"""One account of the chart of accounts, including the exported key."""

	name: str
	key: str
	account_name: str
	account_type: str
	root_type: str
	is_group: int
	currency: str


@dataclass
class ExtractionContext:
	"""Everything the extractors need for one export run."""

	company: str
	from_date: str
	to_date: str
	currency: str
	protocol: Protocol
	#: The company's authoritative finance book (``Company.default_finance_book``); empty
	#: when the company keeps none. Journal, open items and asset values follow it: GL
	#: entries of this book plus entries without a finance book.
	finance_book: str = ""
	chunk_size: int = DEFAULT_CHUNK_SIZE
	#: Shared between extractors, e.g. the open items are needed by two tables.
	cache: dict = field(default_factory=dict, repr=False)
	_accounts: dict[str, AccountInfo] | None = field(default=None, repr=False)

	def accounts(self) -> dict[str, AccountInfo]:
		"""Return all accounts of the company, keyed by ERPNext document name."""
		if self._accounts is None:
			self._accounts = build_account_map(self)
		return self._accounts

	def account_key(self, account_name: str | None) -> str:
		"""Return the exported account key (account number, else account name)."""
		if not account_name:
			return ""
		info = self.accounts().get(account_name)
		return info.key if info else account_name


def build_account_map(ctx: ExtractionContext) -> dict[str, AccountInfo]:
	"""Build the account key map once per export and report ambiguities.

	The key is the account number. Without a number the account name is used —
	the description standard does not prescribe a chart of accounts, but the key
	has to be unique because index.xml declares it as the primary key.
	"""
	rows = frappe.get_all(
		"Account",
		filters={"company": ctx.company},
		fields=[
			"name",
			"account_number",
			"account_name",
			"account_type",
			"root_type",
			"is_group",
			"account_currency",
		],
		order_by="lft asc",
	)

	accounts: dict[str, AccountInfo] = {}
	used_keys: dict[str, str] = {}

	for row in rows:
		number = (row.account_number or "").strip()
		key = number or (row.account_name or "").strip() or row.name

		if not number and not row.is_group:
			ctx.protocol.add_warning(
				code="missing_account_number",
				message="Für mindestens ein Sachkonto ist keine Kontonummer hinterlegt.",
				hint=(
					"Der Export verwendet ersatzweise die Kontobezeichnung. Tragen Sie die "
					"Kontonummer im Konto nach, damit der Prüfer die gewohnte Nummer sieht."
				),
				sample=row.account_name or row.name,
			)

		if key in used_keys:
			# Two accounts would share a primary key: fall back to the unique
			# ERPNext name so the key stays unambiguous for IDEA.
			key = row.name
			ctx.protocol.add_warning(
				code="duplicate_account_key",
				message="Mehrere Konten führen zur selben Kontonummer bzw. Kontobezeichnung.",
				hint=(
					"Der Export verwendet für das doppelte Konto den vollständigen Kontonamen. "
					"Vergeben Sie eindeutige Kontonummern, um Rückfragen zu vermeiden."
				),
				sample=row.account_name or row.name,
			)

		used_keys[key] = row.name
		accounts[row.name] = AccountInfo(
			name=row.name,
			key=key,
			account_name=row.account_name or row.name,
			account_type=row.account_type or "",
			root_type=row.root_type or "",
			is_group=int(row.is_group or 0),
			currency=row.account_currency or ctx.currency,
		)

	return accounts
