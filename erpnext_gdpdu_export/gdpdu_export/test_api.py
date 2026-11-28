"""The whitelisted API: everything the form can do, without the form.

Needs a site. Exercises the module functions of :mod:`erpnext_gdpdu_export.api`
and the document methods they wrap, the same way the REST API and the MCP
server of Frappe 16 call them.
"""

from __future__ import annotations

import io
import zipfile
from unittest.mock import patch

import frappe
from frappe.utils import add_days, nowdate

from erpnext_gdpdu_export import api
from erpnext_gdpdu_export.gdpdu.dtd import ValidationResult, get_dtd, read_attachment_bytes
from erpnext_gdpdu_export.gdpdu.index_xml import DTD_FILE_NAME, INDEX_FILE_NAME
from erpnext_gdpdu_export.gdpdu_export.doctype.gdpdu_company_settings.gdpdu_company_settings import (
	ensure_company_settings,
)
from erpnext_gdpdu_export.gdpdu_export.doctype.gdpdu_company_settings.test_gdpdu_company_settings import (
	SUBSIDIARY,
	create_subsidiary_fixtures,
)
from erpnext_gdpdu_export.gdpdu_export.doctype.gdpdu_export.gdpdu_export import run_export
from erpnext_gdpdu_export.gdpdu_export.doctype.gdpdu_export.test_gdpdu_export import (
	COMPANY,
	create_fixtures,
)
from erpnext_gdpdu_export.tests.base import AppTestCase
from erpnext_gdpdu_export.tests.test_index_xml import (
	TRUNCATED_DTD,
	permissive_dtd_for,
	substitute_dtd_reason,
)

#: A user who may work with exports, but only for the first test company.
RESTRICTED_USER = "_test_gdpdu_firma_a@example.com"
SETTINGS_RESTRICTED_USER = "_test_gdpdu_einstellungen_a@example.com"

EXPORT_MODULE = "erpnext_gdpdu_export.gdpdu_export.doctype.gdpdu_export.gdpdu_export"


def rewrite_zip(content: bytes, replacements: dict[str, bytes]) -> bytes:
	"""Return ``content`` with the given members replaced or added."""
	target = io.BytesIO()
	with zipfile.ZipFile(io.BytesIO(content)) as source, zipfile.ZipFile(target, "w") as result:
		for name in source.namelist():
			result.writestr(name, replacements.get(name, source.read(name)))
		for name, data in replacements.items():
			if name not in source.namelist():
				result.writestr(name, data)
	return target.getvalue()


class TestApi(AppTestCase):
	@classmethod
	def setUpClass(cls):
		super().setUpClass()
		cls.year = int(nowdate()[:4])
		cls.from_date = f"{cls.year}-01-01"
		cls.to_date = f"{cls.year}-12-31"
		create_fixtures()
		create_subsidiary_fixtures()
		frappe.db.commit()

	def setUp(self):
		ensure_company_settings(COMPANY)
		ensure_company_settings(SUBSIDIARY)

	def tearDown(self):
		for name in frappe.get_all(
			"GDPdU Export", filters={"company": ("in", [COMPANY, SUBSIDIARY])}, pluck="name"
		):
			frappe.delete_doc("GDPdU Export", name, force=True)
		frappe.db.commit()

	def create(self, company: str = COMPANY, **kwargs) -> dict:
		return api.create_export(company, from_date=self.from_date, to_date=self.to_date, **kwargs)

	def run_job(self, name: str) -> dict:
		run_export(name)
		return api.get_export_status(name)

	# ------------------------------------------------------------------ create

	def test_create_export_returns_the_document_state(self):
		result = self.create()

		self.assertTrue(result["created"])
		self.assertFalse(result["started"])
		self.assertEqual(result["company"], COMPANY)
		self.assertEqual(result["status"], "Entwurf")
		self.assertEqual(result["period_type"], "Benutzerdefiniert")
		self.assertEqual(str(result["from_date"]), self.from_date)
		self.assertEqual(result["files"], [])
		self.assertEqual(result["protocol"], {})

	def test_create_export_needs_a_company_and_a_period(self):
		self.assertRaises(frappe.ValidationError, api.create_export, "", fiscal_year="2026")
		self.assertRaises(frappe.ValidationError, api.create_export, COMPANY)
		self.assertRaises(frappe.ValidationError, api.create_export, "_Test GDPdU Nicht Vorhanden")

	def test_create_and_start_queues_the_job(self):
		with patch("frappe.enqueue") as enqueue:
			result = self.create(start=1)

		self.assertTrue(result["started"])
		self.assertEqual(result["status"], "In Warteschlange")
		self.assertEqual(result["job_name"], f"gdpdu-export-{result['name']}")
		self.assertEqual(enqueue.call_args.kwargs["export_name"], result["name"])

	def test_create_and_start_reports_the_state_after_the_start(self):
		"""ERP-041: the snapshot is taken after queueing, so is_busy matches the status."""
		with patch("frappe.enqueue"):
			result = self.create(start=1)

		self.assertEqual(result["status"], "In Warteschlange")
		self.assertTrue(result["is_busy"])
		self.assertFalse(result["is_finished"])
		status = api.get_export_status(result["name"])
		for key in ("status", "is_busy", "is_finished", "started_at", "finished_at"):
			self.assertEqual(result[key], status[key], key)

	def test_start_export_refuses_a_running_export(self):
		name = self.create()["name"]
		with patch("frappe.enqueue"):
			api.start_export(name)
		self.assertRaises(frappe.ValidationError, api.start_export, name)

	# ------------------------------------------------------------ parameters

	def test_parameters_of_a_started_export_are_frozen(self):
		"""Review 1: company and period cannot change once the export was started."""
		other_date = add_days(self.to_date, -30)

		draft = frappe.get_doc("GDPdU Export", self.create()["name"])
		draft.to_date = other_date
		draft.save()
		self.assertEqual(str(draft.to_date), other_date)

		queued = frappe.get_doc("GDPdU Export", self.create()["name"])
		with patch("frappe.enqueue"):
			queued.start_export()
		queued.reload()
		queued.company = SUBSIDIARY
		with self.assertRaises(frappe.ValidationError) as ctx:
			queued.save()
		self.assertIn("gestarteten Exports", str(ctx.exception))
		queued.reload()
		queued.to_date = other_date
		self.assertRaises(frappe.ValidationError, queued.save)

		finished_name = self.create()["name"]
		self.run_job(finished_name)
		finished = frappe.get_doc("GDPdU Export", finished_name)
		finished.from_date = add_days(self.from_date, 10)
		self.assertRaises(frappe.ValidationError, finished.save)
		finished.reload()
		finished.save()  # unchanged parameters still save
		status = api.get_export_status(finished_name)
		self.assertEqual(status["company"], COMPANY)
		self.assertEqual(str(status["from_date"]), self.from_date)
		self.assertTrue(status["export_file"])

	def test_job_refuses_parameters_changed_after_queueing(self):
		"""Review 1: the worker builds what was queued, never what the document says later."""
		name = self.create()["name"]
		with patch("frappe.enqueue") as enqueue:
			api.start_export(name)
		queued = enqueue.call_args.kwargs
		self.assertEqual(queued["company"], COMPANY)
		self.assertEqual(queued["from_date"], self.from_date)
		self.assertEqual(queued["to_date"], self.to_date)

		# A direct database write bypasses the frozen-parameter validation.
		frappe.db.set_value("GDPdU Export", name, "to_date", add_days(self.to_date, -30))
		run_export(name, company=queued["company"], from_date=queued["from_date"], to_date=queued["to_date"])

		status = api.get_export_status(name)
		self.assertEqual(status["status"], "Fehlgeschlagen")
		self.assertIn("nach dem Einreihen geändert", status["error_message"])
		self.assertFalse(status["export_file"])
		self.assertEqual(status["files"], [])

	# ------------------------------------------------------------------ status

	def test_status_after_a_run_carries_protocol_files_and_warnings(self):
		name = self.create()["name"]
		status = self.run_job(name)

		self.assertEqual(status["status"], "Fertig")
		self.assertTrue(status["is_finished"])
		self.assertFalse(status["is_busy"])
		self.assertTrue(status["export_file"])
		self.assertEqual(status["download_url"], status["export_file"])
		self.assertEqual(len(status["files"]), 1)
		self.assertTrue(status["files"][0]["is_package"])
		self.assertTrue(status["files"][0]["is_private"])
		self.assertGreater(status["journal_rows"], 0)

		protocol = status["protocol"]
		self.assertEqual(protocol["company"], COMPANY)
		self.assertTrue(protocol["is_balanced"])
		self.assertEqual(protocol["journal_rows"], status["journal_rows"])
		self.assertEqual(status["warnings"], protocol["warnings"])
		self.assertTrue(all({"code", "message", "hint"} <= set(w) for w in status["warnings"]))

	def test_failed_run_is_reported_with_a_message(self):
		name = self.create()["name"]
		with patch(
			"erpnext_gdpdu_export.gdpdu_export.doctype.gdpdu_export.gdpdu_export.build_package",
			side_effect=frappe.ValidationError("Testfehler"),
		):
			status = self.run_job(name)

		self.assertEqual(status["status"], "Fehlgeschlagen")
		self.assertEqual(status["error_message"], "Testfehler")
		self.assertEqual(status["files"], [])

	# ---------------------------------------------------------------- package

	def test_verify_package_checks_the_attached_zip(self):
		name = self.create()["name"]
		self.run_job(name)

		result = api.verify_export(name)
		self.assertTrue(result["checked"])
		self.assertEqual(result["missing_files"], [])
		self.assertIn("journal.csv", result["files_in_package"])
		if result["dtd_included"]:
			if reason := substitute_dtd_reason(get_dtd().content):
				self.skipTest(reason)
			self.assertTrue(result["ok"], result["problems"])
			self.assertTrue(result["validation_valid"])
		else:
			self.assertFalse(result["ok"])
			self.assertIn(DTD_FILE_NAME, result["message"])

	def test_verify_package_separates_completeness_from_structure(self):
		"""Review 4: unreadable DTD, empty index.xml or skipped validation are never ok."""
		name = self.create()["name"]
		self.run_job(name)
		produced = read_attachment_bytes(frappe.get_doc("File", {"file_url": self._export_file(name)}))

		def verify_with(package: bytes) -> dict:
			with patch(f"{EXPORT_MODULE}.read_attachment_bytes", return_value=package):
				return api.verify_export(name)

		# Independent of the site's DTD: the package gets a synthetic DTD that fits its
		# own index.xml, so a fresh site without any DTD runs this test as well.
		with zipfile.ZipFile(io.BytesIO(produced)) as archive:
			synthetic = permissive_dtd_for(archive.read(INDEX_FILE_NAME))
		content = rewrite_zip(produced, {DTD_FILE_NAME: synthetic})
		original = verify_with(content)
		self.assertTrue(original["complete"], original["problems"])
		self.assertTrue(original["validation_performed"])
		self.assertTrue(original["ok"], original["problems"])

		# Empty DTD in the package: never ok, and never replaced by the server's DTD.
		empty_dtd = verify_with(rewrite_zip(content, {DTD_FILE_NAME: b""}))
		self.assertTrue(empty_dtd["dtd_included"])
		self.assertFalse(empty_dtd["complete"])
		self.assertFalse(empty_dtd["validation_performed"])
		self.assertFalse(empty_dtd["ok"])
		self.assertIn("im Paket ist leer", empty_dtd["message"])

		truncated = verify_with(rewrite_zip(content, {DTD_FILE_NAME: TRUNCATED_DTD}))
		self.assertTrue(truncated["complete"])
		self.assertFalse(truncated["validation_performed"])
		self.assertFalse(truncated["validation_valid"])
		self.assertFalse(truncated["ok"])
		self.assertIn("konnte nicht ausgeführt werden", truncated["message"])

		empty = verify_with(rewrite_zip(content, {INDEX_FILE_NAME: b""}))
		self.assertFalse(empty["complete"])
		self.assertFalse(empty["ok"])
		self.assertEqual(empty["missing_files"], [])
		self.assertIn("ist leer", empty["message"])

		skipped = ValidationResult(skipped_reason="Die Bibliothek lxml ist nicht installiert.")
		with patch(f"{EXPORT_MODULE}.validate_index_xml", return_value=skipped):
			without_library = verify_with(content)
		self.assertTrue(without_library["complete"])
		self.assertFalse(without_library["validation_performed"])
		self.assertFalse(without_library["ok"])
		self.assertIn("lxml", without_library["message"])

	def _export_file(self, name: str) -> str:
		return frappe.db.get_value("GDPdU Export", name, "export_file")

	def test_settings_reject_a_truncated_dtd(self):
		"""Review 4: the DataSet marker alone does not make an upload a usable DTD."""
		try:
			import lxml  # noqa: F401
		except ImportError:
			self.skipTest("lxml not installed")

		broken = frappe.get_doc(
			{
				"doctype": "File",
				"file_name": "_test_gdpdu_truncated.dtd",
				"is_private": 1,
				"content": TRUNCATED_DTD,
			}
		).insert()
		self.addCleanup(frappe.delete_doc, "File", broken.name, force=True)

		settings = frappe.get_doc("GDPdU Export Settings")
		settings.dtd_file = broken.file_url
		with self.assertRaises(frappe.ValidationError) as ctx:
			settings.validate()
		self.assertIn("nicht verwendbar", str(ctx.exception))

	def test_verify_package_without_a_package(self):
		name = self.create()["name"]
		result = api.verify_export(name)
		self.assertFalse(result["ok"])
		self.assertFalse(result["checked"])

	def test_download_package_streams_the_zip(self):
		name = self.create()["name"]
		status = self.run_job(name)

		api.download_package(name)
		self.assertEqual(frappe.response.filename, status["package_name"])
		self.assertEqual(frappe.response.type, "download")
		self.assertTrue(frappe.response.filecontent.startswith(b"PK"))

	def test_download_package_without_a_package(self):
		name = self.create()["name"]
		self.assertRaises(frappe.ValidationError, api.download_package, name)

	# -------------------------------------------------------------- overview

	def test_overview_is_per_company(self):
		parent = self.create()["name"]
		child = self.create(SUBSIDIARY)["name"]
		self.run_job(child)

		overview = api.company_overview(SUBSIDIARY)
		self.assertEqual(overview["company"], SUBSIDIARY)
		self.assertEqual([row.name for row in overview["exports"]], [child])
		self.assertEqual(overview["latest_completed_export"].name, child)
		self.assertEqual(overview["export_counts"], {"Fertig": 1})
		self.assertEqual(overview["settings"]["company"], SUBSIDIARY)
		self.assertIn("available", overview["dtd"])
		self.assertTrue(any(year["name"] for year in overview["fiscal_years"]))
		self.assertNotIn(parent, [row.name for row in overview["exports"]])

		codes = {problem["code"] for problem in overview["problems"]}
		self.assertNotIn("failed_export", codes)

		parent_overview = api.company_overview(COMPANY)
		self.assertEqual([row.name for row in parent_overview["exports"]], [parent])
		self.assertEqual(parent_overview["export_counts"], {"Entwurf": 1})

	def test_overview_reports_problems(self):
		name = self.create()["name"]
		with patch(
			"erpnext_gdpdu_export.gdpdu_export.doctype.gdpdu_export.gdpdu_export.build_package",
			side_effect=frappe.ValidationError("Testfehler"),
		):
			self.run_job(name)

		problems = {p["code"]: p for p in api.company_overview(COMPANY)["problems"]}
		self.assertIn("failed_export", problems)
		self.assertIn("Testfehler", problems["failed_export"]["message"])

	def test_list_exports_filters_by_company_and_status(self):
		self.create()
		child = self.create(SUBSIDIARY)["name"]

		self.assertEqual([row.name for row in api.list_exports(SUBSIDIARY)], [child])
		self.assertEqual(api.list_exports(SUBSIDIARY, status="Fertig"), [])

	def test_list_companies_and_settings(self):
		companies = {row["company"]: row for row in api.list_companies()}
		self.assertIn(COMPANY, companies)
		self.assertIn(SUBSIDIARY, companies)
		self.assertTrue(companies[SUBSIDIARY]["has_settings"])

		status = api.get_company_settings_status(SUBSIDIARY)
		self.assertEqual(status["company"], SUBSIDIARY)

		frappe.delete_doc("GDPdU Company Settings", SUBSIDIARY, force=True)
		created = api.create_company_settings(SUBSIDIARY)
		self.assertEqual(created["name"], SUBSIDIARY)
		self.assertTrue(created["exists"])

	def test_fiscal_years_for_company(self):
		years = api.fiscal_years_for_company(COMPANY)
		self.assertTrue(years)
		self.assertTrue(all({"name", "from_date", "to_date", "closed"} <= set(year) for year in years))

	def test_company_restricted_user_cannot_read_the_other_company(self):
		"""Review 3: an Accounts Manager limited to company A gets nothing of company B."""
		own = self.create()["name"]
		foreign = self.create(SUBSIDIARY)["name"]
		self.run_job(foreign)
		self.ensure_restricted_user()

		frappe.set_user(RESTRICTED_USER)
		try:
			for call in (
				lambda: api.list_exports(SUBSIDIARY),
				lambda: api.company_overview(SUBSIDIARY),
				lambda: api.fiscal_years_for_company(SUBSIDIARY),
				lambda: api.get_company_settings_status(SUBSIDIARY),
				lambda: api.create_company_settings(SUBSIDIARY),
				lambda: api.create_export(SUBSIDIARY, from_date=self.from_date, to_date=self.to_date),
				lambda: api.delete_old_exports(SUBSIDIARY, keep=1, dry_run=1),
				lambda: api.get_export_status(foreign),
				lambda: api.verify_export(foreign),
				lambda: api.download_package(foreign),
				lambda: api.start_export(foreign),
			):
				self.assertRaises(frappe.PermissionError, call)

			companies = [row["company"] for row in api.list_companies()]
			self.assertIn(COMPANY, companies)
			self.assertNotIn(SUBSIDIARY, companies)

			self.assertEqual([row.name for row in api.list_exports(COMPANY)], [own])
			overview = api.company_overview(COMPANY)
			self.assertEqual(overview["export_counts"], {"Entwurf": 1})
			self.assertEqual(api.get_company_settings_status(COMPANY)["company"], COMPANY)
			self.assertEqual(api.get_export_status(own)["company"], COMPANY)
		finally:
			frappe.set_user("Administrator")

	def test_settings_restricted_user_gets_no_foreign_settings(self):
		"""Follow-up to review 3: a restriction on the settings record alone is enforced.

		The user may read every company, but a User Permission limits GDPdU Company Settings
		to company A's record; the overview and the create call must not hand out company B's.
		"""
		self.create(SUBSIDIARY)
		self.ensure_settings_restricted_user()

		frappe.set_user(SETTINGS_RESTRICTED_USER)
		try:
			for call in (
				lambda: api.company_overview(SUBSIDIARY),
				lambda: api.get_company_settings_status(SUBSIDIARY),
				lambda: api.create_company_settings(SUBSIDIARY),
			):
				self.assertRaises(frappe.PermissionError, call)

			# The exports of company B themselves are not restricted for this user.
			self.assertTrue(api.list_exports(SUBSIDIARY))
			self.assertEqual(api.company_overview(COMPANY)["settings"]["company"], COMPANY)
			self.assertEqual(api.create_company_settings(COMPANY)["company"], COMPANY)
		finally:
			frappe.set_user("Administrator")

	def ensure_settings_restricted_user(self) -> None:
		"""Accounts Manager without company restriction, settings limited to company A."""
		if not frappe.db.exists("User", SETTINGS_RESTRICTED_USER):
			frappe.get_doc(
				{
					"doctype": "User",
					"email": SETTINGS_RESTRICTED_USER,
					"first_name": "GDPdU Einstellungen A",
					"send_welcome_email": 0,
					"roles": [{"role": "Accounts Manager"}],
				}
			).insert(ignore_permissions=True)
		allowed = ensure_company_settings(COMPANY)
		if not frappe.db.exists(
			"User Permission",
			{"user": SETTINGS_RESTRICTED_USER, "allow": "GDPdU Company Settings", "for_value": allowed},
		):
			frappe.get_doc(
				{
					"doctype": "User Permission",
					"user": SETTINGS_RESTRICTED_USER,
					"allow": "GDPdU Company Settings",
					"for_value": allowed,
				}
			).insert(ignore_permissions=True)
		frappe.clear_cache(user=SETTINGS_RESTRICTED_USER)

	def ensure_restricted_user(self) -> None:
		if not frappe.db.exists("User", RESTRICTED_USER):
			frappe.get_doc(
				{
					"doctype": "User",
					"email": RESTRICTED_USER,
					"first_name": "GDPdU Firma A",
					"send_welcome_email": 0,
					"roles": [{"role": "Accounts Manager"}],
				}
			).insert(ignore_permissions=True)
		if not frappe.db.exists(
			"User Permission", {"user": RESTRICTED_USER, "allow": "Company", "for_value": COMPANY}
		):
			frappe.get_doc(
				{
					"doctype": "User Permission",
					"user": RESTRICTED_USER,
					"allow": "Company",
					"for_value": COMPANY,
				}
			).insert(ignore_permissions=True)
		frappe.clear_cache(user=RESTRICTED_USER)

	def test_lookups_need_read_permission_on_exports(self):
		"""ERP-035: fiscal years and export scope only for users who may read exports."""
		from erpnext_gdpdu_export.gdpdu_export.doctype.gdpdu_export.gdpdu_export import get_export_scope

		self.assertTrue(get_export_scope())
		frappe.set_user("Guest")
		try:
			self.assertRaises(frappe.PermissionError, api.fiscal_years_for_company, COMPANY)
			self.assertRaises(frappe.PermissionError, get_export_scope)
		finally:
			frappe.set_user("Administrator")

	def test_app_is_on_the_apps_screen(self):
		"""ERP-125: entry on the apps screen, only for users who may read exports."""
		from frappe.apps import get_apps

		entries = [app for app in get_apps() if app["name"] == "erpnext_gdpdu_export"]
		self.assertEqual(len(entries), 1)
		self.assertTrue(entries[0]["route"].endswith("/gobd-export"))
		self.assertEqual(entries[0]["logo"], "/assets/erpnext_gdpdu_export/images/logo.svg")

		frappe.set_user("Guest")
		try:
			self.assertFalse(api.has_app_permission())
		finally:
			frappe.set_user("Administrator")
		self.assertTrue(api.has_app_permission())

	def test_desktop_icon_file_matches_its_label(self):
		"""Frappe 16 deletes a standard Desktop Icon whose file is not scrub(label).json."""
		import json
		import os

		folder = frappe.get_app_path("erpnext_gdpdu_export", "desktop_icon")
		for filename in os.listdir(folder):
			with open(os.path.join(folder, filename), encoding="utf-8") as handle:
				icon = json.load(handle)
			self.assertEqual(filename, f"{frappe.scrub(icon['label'])}.json")
			self.assertEqual(icon["name"], icon["label"])

	def test_dtd_status(self):
		status = api.get_dtd_status()
		self.assertEqual(status["file_name"], DTD_FILE_NAME)
		self.assertIn("available", status)

	# --------------------------------------------------------------- cleanup

	def test_delete_old_exports_keeps_the_newest(self):
		names = []
		for _ in range(3):
			name = self.create(SUBSIDIARY)["name"]
			frappe.db.set_value(
				"GDPdU Export",
				name,
				{"status": "Fertig", "finished_at": frappe.utils.now_datetime()},
				update_modified=False,
			)
			names.append(name)
		running = self.create(SUBSIDIARY)["name"]
		frappe.db.set_value("GDPdU Export", running, "status", "Läuft")
		foreign = self.create(COMPANY)["name"]
		frappe.db.set_value("GDPdU Export", foreign, "status", "Fertig")

		preview = api.delete_old_exports(SUBSIDIARY, keep=1, dry_run=1)
		self.assertTrue(preview["dry_run"])
		self.assertEqual(preview["deleted_count"], 2)
		self.assertTrue(frappe.db.exists("GDPdU Export", names[0]))

		result = api.delete_old_exports(SUBSIDIARY, keep=1)
		self.assertEqual(result["deleted_count"], 2)
		self.assertEqual({row["name"] for row in result["deleted"]}, set(names[:2]))
		self.assertTrue(frappe.db.exists("GDPdU Export", names[2]))
		self.assertTrue(frappe.db.exists("GDPdU Export", running))
		self.assertTrue(frappe.db.exists("GDPdU Export", foreign))

	def test_delete_old_exports_by_age_and_company_setting(self):
		old = self.create(SUBSIDIARY)["name"]
		frappe.db.set_value(
			"GDPdU Export",
			old,
			{"status": "Fertig", "finished_at": add_days(nowdate(), -400)},
			update_modified=False,
		)
		recent = self.create(SUBSIDIARY)["name"]
		frappe.db.set_value("GDPdU Export", recent, {"status": "Fertig", "finished_at": nowdate()})

		result = api.delete_old_exports(SUBSIDIARY, older_than_days=365)
		self.assertEqual([row["name"] for row in result["deleted"]], [old])
		self.assertTrue(frappe.db.exists("GDPdU Export", recent))

		# Without arguments the company setting decides; 0 means "do nothing".
		self.assertRaises(frappe.ValidationError, api.delete_old_exports, SUBSIDIARY)
		frappe.db.set_value("GDPdU Company Settings", SUBSIDIARY, "keep_last_exports", 1)
		self.assertEqual(api.delete_old_exports(SUBSIDIARY)["kept"], 1)
		frappe.db.set_value("GDPdU Company Settings", SUBSIDIARY, "keep_last_exports", 0)
