"""index.xml generation and DTD validation. Runs without a Frappe site.

The DTD is a third-party artefact and not part of this repository. The validation
test is skipped unless the file is available in ``resources/`` or via the
environment variable ``GDPDU_DTD_PATH``.
"""

import datetime
import os
import unittest
from pathlib import Path
from xml.etree import ElementTree

from erpnext_gdpdu_export.gdpdu import schema
from erpnext_gdpdu_export.gdpdu.dtd import check_dtd, get_bundled_dtd, validate_index_xml
from erpnext_gdpdu_export.gdpdu.index_xml import build_index_xml, escape

FROM_DATE = datetime.date(2024, 1, 1)
TO_DATE = datetime.date(2024, 12, 31)


def build_sample() -> str:
	return build_index_xml(
		schema.get_tables(),
		supplier_name="Muster GmbH & Co. KG",
		supplier_location="Berlin",
		comment="GoBD-Datentraegerueberlassung 20240101-20241231",
		from_date=FROM_DATE,
		to_date=TO_DATE,
	)


def load_dtd() -> bytes | None:
	path = os.environ.get("GDPDU_DTD_PATH")
	if path and Path(path).is_file():
		return Path(path).read_bytes()
	return get_bundled_dtd()


class TestEscape(unittest.TestCase):
	def test_forbidden_characters(self):
		self.assertEqual(escape('a & b < c > d "e"'), "a &amp; b &lt; c &gt; d &quot;e&quot;")


class TestBuildIndexXml(unittest.TestCase):
	@classmethod
	def setUpClass(cls):
		cls.xml = build_sample()
		cls.root = ElementTree.fromstring(cls.xml)

	def test_declaration_and_doctype(self):
		self.assertTrue(self.xml.startswith('<?xml version="1.0" encoding="UTF-8"?>\n'))
		self.assertIn('<!DOCTYPE DataSet SYSTEM "gdpdu-01-08-2002.dtd">', self.xml)

	def test_data_supplier_is_complete(self):
		supplier = self.root.find("DataSupplier")
		self.assertEqual([child.tag for child in supplier], ["Name", "Location", "Comment"])
		self.assertEqual(supplier.findtext("Name"), "Muster GmbH & Co. KG")

	def test_one_table_per_schema(self):
		tables = self.root.findall("Media/Table")
		self.assertEqual(len(tables), len(schema.get_tables()))
		self.assertEqual(
			[table.findtext("URL") for table in tables],
			[table.filename for table in schema.get_tables()],
		)

	def test_table_child_order_follows_dtd(self):
		table = self.root.find("Media/Table")
		self.assertEqual(
			[child.tag for child in table],
			[
				"URL",
				"Name",
				"Description",
				"Validity",
				"UTF8",
				"DecimalSymbol",
				"DigitGroupingSymbol",
				"Range",
				"VariableLength",
			],
		)

	def test_header_line_is_skipped(self):
		table = self.root.find("Media/Table")
		self.assertEqual(table.find("Range").findtext("From"), "2")

	def test_validity_carries_the_export_period(self):
		validity = self.root.find("Media/Table/Validity")
		self.assertEqual(validity.find("Range").findtext("From"), "20240101")
		self.assertEqual(validity.find("Range").findtext("To"), "20241231")
		self.assertEqual(validity.findtext("Format"), "YYYYMMDD")

	def test_format_declarations(self):
		table = self.root.find("Media/Table")
		self.assertEqual(table.findtext("DecimalSymbol"), ",")
		self.assertEqual(table.findtext("DigitGroupingSymbol"), ".")
		variable_length = table.find("VariableLength")
		self.assertEqual(variable_length.findtext("ColumnDelimiter"), ";")
		self.assertEqual(variable_length.findtext("TextEncapsulator"), '"')

	def test_record_delimiter_survives_xml_normalisation(self):
		# A literal CR would be normalised to LF by any XML parser.
		self.assertIn("<RecordDelimiter>&#13;&#10;</RecordDelimiter>", self.xml)
		self.assertEqual(self.root.find("Media/Table/VariableLength").findtext("RecordDelimiter"), "\r\n")

	def test_key_columns_come_first_and_in_file_order(self):
		variable_length = self.root.find("Media/Table/VariableLength")
		declared = [
			child.findtext("Name")
			for child in variable_length
			if child.tag in ("VariablePrimaryKey", "VariableColumn")
		]
		self.assertEqual(tuple(declared), schema.JOURNAL.header)
		self.assertEqual(variable_length.find("VariablePrimaryKey").findtext("Name"), "JournalID")

	def test_column_types(self):
		columns = {
			child.findtext("Name"): child
			for child in self.root.find("Media/Table/VariableLength")
			if child.tag in ("VariablePrimaryKey", "VariableColumn")
		}
		self.assertEqual(columns["Soll"].find("Numeric").findtext("Accuracy"), "2")
		self.assertEqual(columns["Buchungsdatum"].find("Date").findtext("Format"), "YYYYMMDD")
		self.assertIsNotNone(columns["Belegart"].find("AlphaNumeric"))
		self.assertEqual(columns["Waehrung"].findtext("MaxLength"), "3")

	def test_maps_explain_encoded_values(self):
		accounts = [
			table for table in self.root.findall("Media/Table") if table.findtext("URL") == "kontenplan.csv"
		][0]
		maps = {
			child.findtext("Name"): child.findall("Map")
			for child in accounts.find("VariableLength")
			if child.tag in ("VariablePrimaryKey", "VariableColumn")
		}
		self.assertEqual(
			[(item.findtext("From"), item.findtext("To")) for item in maps["IstGruppe"]],
			[("0", "Nein"), ("1", "Ja")],
		)

	def test_foreign_key_points_to_an_existing_table(self):
		journal = self.root.find("Media/Table")
		foreign_key = journal.find("VariableLength/ForeignKey")
		self.assertEqual(foreign_key.findtext("Name"), "Konto")
		self.assertEqual(foreign_key.findtext("References"), "Kontenplan")
		table_names = {table.findtext("Name") for table in self.root.findall("Media/Table")}
		self.assertIn(foreign_key.findtext("References"), table_names)

	def test_empty_table_list_is_rejected(self):
		with self.assertRaises(ValueError):
			build_index_xml(
				(),
				supplier_name="x",
				supplier_location="y",
				comment="z",
				from_date=FROM_DATE,
				to_date=TO_DATE,
			)


class TestDtdValidation(unittest.TestCase):
	def test_index_xml_is_dtd_valid(self):
		dtd = load_dtd()
		if not dtd:
			self.skipTest("gdpdu-01-08-2002.dtd not available (see resources/README.md)")

		result = validate_index_xml(build_sample(), dtd)
		if not result.performed:
			self.skipTest(result.skipped_reason)
		self.assertTrue(result.valid, "\n".join(result.errors))

	def test_broken_xml_is_reported(self):
		dtd = load_dtd()
		if not dtd:
			self.skipTest("gdpdu-01-08-2002.dtd not available (see resources/README.md)")

		broken = build_sample().replace("<Version>1.0</Version>", "")
		result = validate_index_xml(broken, dtd)
		if not result.performed:
			self.skipTest(result.skipped_reason)
		self.assertFalse(result.valid)
		self.assertTrue(result.errors)

	def test_missing_dtd_is_not_an_error(self):
		result = validate_index_xml(build_sample(), None)
		self.assertFalse(result.performed)
		self.assertTrue(result.skipped_reason)


#: Carries the DataSet marker but ends in the middle of a declaration.
#: Elements the Audicon DTD declares; a substitute DTD for demos usually lacks them.
AUDICON_ELEMENTS = ("DataSet", "Media", "Table", "VariableLength", "URL", "Description")


def substitute_dtd_reason(dtd_content: str | bytes) -> str:
	"""Why a validity test against ``dtd_content`` would be meaningless, or ""."""
	if isinstance(dtd_content, bytes):
		dtd_content = dtd_content.decode("utf-8", errors="replace")
	missing = [name for name in AUDICON_ELEMENTS if f"<!ELEMENT {name}" not in dtd_content]
	if not missing:
		return ""
	return (
		"Die hinterlegte DTD ist nicht die Audicon-DTD gdpdu-01-08-2002.dtd (es fehlen die Elemente "
		f"{', '.join(missing)}); die Strukturprüfung ist damit nicht aussagekräftig."
	)


def permissive_dtd_for(index_xml: str | bytes) -> bytes:
	"""A synthetic DTD declaring every element of ``index_xml`` as ANY.

	Tests that need a package with a usable DTD on a site without one (fresh CI site)
	generate it from the package's own index.xml; structurally it validates that file.
	"""
	if isinstance(index_xml, bytes):
		index_xml = index_xml.decode("utf-8")
	root = ElementTree.fromstring(index_xml)
	names = []
	for element in root.iter():
		if element.tag not in names:
			names.append(element.tag)
	lines = ["<!-- synthetic test DTD, generated from index.xml -->"]
	lines += [f"<!ELEMENT {name} ANY>" for name in names]
	return ("\n".join(lines) + "\n").encode("utf-8")


TRUNCATED_DTD = b"<!ELEMENT DataSet (Version?, DataSupplier?, Media+)>\n<!ELEMENT Media (Name, Tab"

#: Parses, but is not the description standard.
FOREIGN_DTD = b"<!ELEMENT Rechnung (Position+)>\n<!ELEMENT Position (#PCDATA)>"

#: Enough of the standard to parse the sample's root; used where only "performed" matters.
MINIMAL_DTD = b"<!ELEMENT DataSet ANY>"


class TestDtdChecks(unittest.TestCase):
	"""An unreadable DTD must never count as a successful check."""

	def setUp(self):
		try:
			import lxml  # noqa: F401
		except ImportError:
			self.skipTest("lxml not installed")

	def test_permissive_dtd_validates_the_index_it_was_made_from(self):
		sample = build_sample()
		result = validate_index_xml(sample, permissive_dtd_for(sample))
		self.assertTrue(result.performed)
		self.assertTrue(result.valid, "\n".join(result.errors))

	def test_truncated_dtd_is_rejected(self):
		problem = check_dtd(TRUNCATED_DTD)
		self.assertIn("konnte nicht gelesen werden", problem)

	def test_dtd_without_dataset_is_rejected(self):
		self.assertIn("DataSet", check_dtd(FOREIGN_DTD))

	def test_minimal_dtd_passes_the_check(self):
		self.assertEqual(check_dtd(MINIMAL_DTD), "")

	def test_truncated_dtd_skips_validation_instead_of_passing(self):
		result = validate_index_xml(build_sample(), TRUNCATED_DTD)
		self.assertFalse(result.performed)
		self.assertFalse(result.valid)
		self.assertIn("konnte nicht gelesen werden", result.skipped_reason)

	def test_empty_index_xml_is_invalid(self):
		for text in ("", "   \n"):
			result = validate_index_xml(text, MINIMAL_DTD)
			self.assertTrue(result.performed)
			self.assertFalse(result.valid)
			self.assertIn("leer", result.errors[0])
