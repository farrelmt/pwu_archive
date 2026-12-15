from datetime import date, datetime, time
from io import BytesIO
from tempfile import TemporaryDirectory
import uuid
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook
from PIL import Image
from pypdf import PdfReader, PdfWriter

from .models import (
    BRIEFING_ATTENDANCE_EXCLUSIONS, MORNING_BRIEFING_LOCATION, Assignment, AssignmentCollaborator, BriefingEntry,
    ChecklistGroup, ChecklistItem, ResolutionEntry,
)


@override_settings(
    ROOT_URLCONF="monitoring.host_urls",
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    },
)
class BriefingTests(TestCase):
    host = {"HTTP_HOST": "monitor.localhost"}

    @classmethod
    def setUpTestData(cls):
        user = get_user_model()
        cls.secretary = user.objects.create_user(username="briefing-secretary", role="sekretaris")
        cls.member = user.objects.create_user(
            username="briefing-member", role="employee", first_name="Rina", division="Divisi Keuangan",
        )
        cls.other = user.objects.create_user(
            username="briefing-other", role="employee", division="Divisi Aset",
        )
        cls.umum = user.objects.create_user(username="umum_briefing", role="employee")
        cls.it, _ = user.objects.get_or_create(username="it_pwu", defaults={"role": "admin"})
        cls.kso, _ = user.objects.get_or_create(username="wirajatim_kso_0", defaults={"role": "employee"})
        cls.director = user.objects.create_user(username="briefing-director", role="direktur", first_name="Direktur Tes")
        cls.panji, _ = user.objects.update_or_create(
            username="akuntansi_3", defaults={"role": "employee", "first_name": "Panji", "last_name": "Samudera"},
        )
        cls.division_head = user.objects.create_user(
            username="briefing-kadiv", role="kadiv_keuangan", first_name="Zara Kepala", division="Divisi Keuangan",
        )

    def test_secretary_writes_morning_summary_once_and_members_can_read_it(self):
        morning = reverse("monitoring:briefing_morning")
        create = reverse("monitoring:briefing_morning_create")
        evening = reverse("monitoring:briefing_evening")
        payload = {"briefing_date": "2026-12-10", "title": "Materi koordinasi", "content": "Koordinasi pagi."}
        self.assertEqual(self.client.get(morning, **self.host).status_code, 302)
        self.client.force_login(self.member)
        self.assertEqual(self.client.get(create, **self.host).status_code, 403)
        self.assertEqual(self.client.post(create, payload, **self.host).status_code, 403)

        self.client.force_login(self.secretary)
        self.assertContains(self.client.get(morning, **self.host), create)
        form_page = self.client.get(create, **self.host)
        self.assertContains(form_page, "Tambah Briefing Pagi")
        self.assertContains(form_page, "Daftar hadir")
        self.assertContains(form_page, "<legend>Divisi Keuangan</legend>", html=True)
        self.assertContains(form_page, "<legend>Divisi Aset</legend>", html=True)
        field = form_page.context["entry_form"].fields["attendees"]
        groups = field.widget.optgroups("attendees", [])
        divisions = [division for division, _, _ in groups]
        self.assertEqual(divisions, sorted(divisions, key=str.casefold))
        keuangan = next(options for division, options, _ in groups if division == "Divisi Keuangan")
        labels = [option["label"] for option in keuangan]
        self.assertLess(labels.index("Zara Kepala"), labels.index("Rina"))
        self.assertNotContains(form_page, "<legend>Direksi</legend>", html=True)
        self.assertNotContains(form_page, self.member.username)
        self.assertNotContains(form_page, self.division_head.username)
        for excluded_user in [self.umum, self.it, self.kso, self.director, self.panji]:
            self.assertNotContains(form_page, excluded_user.username)
            excluded = self.client.post(create, {**payload, "attendees": [excluded_user.pk]}, **self.host)
            self.assertIn("attendees", excluded.context["entry_form"].errors)
        self.assertRedirects(
            self.client.post(create, {**payload, "attendees": [self.member.pk]}, **self.host),
            f"{morning}?month=2026-12", fetch_redirect_response=False,
        )
        duplicate = self.client.post(create, {**payload, "content": "Jangan timpa."}, **self.host)
        self.assertContains(duplicate, "Sudah ada catatan untuk tanggal ini.")
        summary = BriefingEntry.objects.get()
        self.assertEqual(summary.content, payload["content"])
        self.assertEqual(summary.author, self.secretary)
        self.assertEqual(list(summary.attendees.all()), [self.member])
        summary.attendees.add(self.umum, self.it, self.kso)
        edit = reverse("monitoring:briefing_edit", args=[summary.pk])

        self.client.force_login(self.member)
        listing = self.client.get(morning, {"month": "2026-12", "q": "Materi koordinasi"}, **self.host)
        self.assertContains(listing, "Materi koordinasi")
        self.assertContains(listing, "Koordinasi pagi.")
        self.assertContains(listing, evening)
        self.assertNotContains(listing, edit)
        self.assertNotContains(listing, create)
        self.assertEqual(self.client.post(edit, {"content": "Ubah paksa"}, **self.host).status_code, 403)

        self.client.force_login(self.secretary)
        self.assertEqual(self.client.post(edit, {
            "title": "Materi baru", "content": "Ringkasan diperbarui.", "attendees": [self.other.pk],
        }, **self.host).status_code, 302)
        summary.refresh_from_db()
        self.assertEqual(summary.content, "Ringkasan diperbarui.")
        self.assertEqual(summary.briefing_date, date(2026, 12, 10))
        self.assertCountEqual(summary.attendees.all(), [self.other, self.umum, self.it, self.kso])

    def test_farrel_is_available_in_morning_attendance(self):
        self.it.first_name = "Farrel"
        self.it.last_name = "Muhammad Taqi"
        self.it.division = "IT"
        self.it.save(update_fields=["first_name", "last_name", "division"])
        self.client.force_login(self.secretary)
        create = reverse("monitoring:briefing_morning_create")

        page = self.client.get(create, **self.host)
        field = page.context["entry_form"].fields["attendees"]
        groups = field.widget.optgroups("attendees", [])
        it_checkboxes = next(options for division, options, _ in groups if division == "IT")
        self.assertIn("Farrel Muhammad Taqi", [option["label"] for option in it_checkboxes])
        self.assertContains(page, "<legend>IT</legend>", html=True)
        self.assertNotContains(page, "it_pwu")
        saved = self.client.post(create, {
            "briefing_date": "2026-12-10", "title": "Materi", "content": "Ringkasan", "attendees": [self.it.pk],
        }, **self.host)
        self.assertEqual(saved.status_code, 302)
        self.assertEqual(list(BriefingEntry.objects.get().attendees.all()), [self.it])

    def test_morning_session_fields_save_defaults_and_custom_values(self):
        self.client.force_login(self.secretary)
        create = reverse("monitoring:briefing_morning_create")
        page = self.client.get(create, **self.host)
        self.assertContains(page, '<input type="time" name="start_time" value="08:15" id="id_start_time">', html=True)
        self.assertContains(page, 'placeholder="Briefing Pagi"')
        self.assertContains(page, "Materi Pembahasan")
        self.assertContains(page, "Kesimpulan")
        self.assertContains(page, f'name="attendees_{self.member.pk}" value="participate" checked')
        self.assertContains(page, f'name="attendees_{self.member.pk}" value="absent"')

        today = timezone.localdate()
        response = self.client.post(create, {
            "briefing_date": "", "start_time": "", "location": "", "event_name": "", "title": "Materi",
            "content": "Kesimpulan", "attendance_recorded": "True", f"attendees_{self.member.pk}": "absent",
        }, **self.host)
        self.assertEqual(response.status_code, 302)
        entry = BriefingEntry.objects.get(briefing_date=today)
        self.assertEqual((entry.start_time, entry.location, entry.event_name), (
            time(8, 15), MORNING_BRIEFING_LOCATION, "Briefing Pagi",
        ))
        self.assertTrue(entry.attendance_recorded)
        self.assertFalse(entry.attendees.exists())
        report = self.client.get(reverse("monitoring:briefing_morning_summary"), {"date": today}, **self.host)
        self.assertEqual(report.context["recorded_count"], 1)
        self.assertEqual(report.context["not_participated_count"], report.context["roster_count"])

        edit = reverse("monitoring:briefing_edit", args=[entry.pk])
        edit_page = self.client.get(edit, **self.host)
        self.assertContains(edit_page, f'name="attendees_{self.member.pk}" value="absent" checked')
        response = self.client.post(edit, {
            "start_time": "09:30", "location": "Ruang A", "event_name": "Koordinasi", "title": "Materi",
            "content": "Kesimpulan", f"attendees_{self.member.pk}": "participate",
        }, **self.host)
        self.assertEqual(response.status_code, 302)
        entry.refresh_from_db()
        self.assertEqual((entry.start_time, entry.location, entry.event_name), (time(9, 30), "Ruang A", "Koordinasi"))
        self.assertEqual(list(entry.attendees.all()), [self.member])

    def test_briefing_entry_forms_display_and_accept_day_month_year_dates(self):
        today = timezone.localdate().strftime("%d/%m/%Y")
        morning = reverse("monitoring:briefing_morning_create")
        evening = reverse("monitoring:briefing_evening")
        self.client.force_login(self.secretary)

        for url in (morning, evening):
            page = self.client.get(url, **self.host)
            self.assertContains(page, f'value="{today}"')
            self.assertContains(page, 'placeholder="dd/mm/yyyy"')
            invalid = self.client.post(url, {
                "briefing_date": "31/02/2026", "title": "Materi", "content": "Catatan",
            }, **self.host)
            self.assertContains(invalid, "Masukkan tanggal yang valid dalam format DD/MM/YYYY.")
            self.assertContains(invalid, 'value="31/02/2026"')

        self.assertContains(self.client.get(morning, **self.host), 'placeholder="Briefing pagi"')
        notes = "1. Membahas jadwal\n2. Menetapkan tindak lanjut"
        for url in (morning, evening):
            created = self.client.post(url, {
                "briefing_date": "04/03/2026", "title": "Materi", "content": notes,
            }, **self.host)
            self.assertEqual(created.status_code, 302)
        self.assertEqual(BriefingEntry.objects.filter(briefing_date=date(2026, 3, 4), content=notes).count(), 2)

    def test_putu_is_available_under_legal_dan_umum(self):
        putu, _ = get_user_model().objects.update_or_create(
            username="umum_1", defaults={
                "first_name": "Putu Sherlyna", "last_name": "Arini Putri", "division": "Divisi Legal dan Umum",
            },
        )
        self.client.force_login(self.secretary)
        create = reverse("monitoring:briefing_morning_create")
        page = self.client.get(create, **self.host)
        groups = page.context["entry_form"].fields["attendees"].widget.optgroups("attendees", [])
        legal = next(options for division, options, _ in groups if division == "Divisi Legal dan Umum")
        self.assertIn("Putu Sherlyna Arini Putri", [option["label"] for option in legal])
        self.assertNotContains(page, "umum_1")
        saved = self.client.post(create, {
            "briefing_date": "2026-12-10", "title": "Materi", "content": "Ringkasan", "attendees": [putu.pk],
        }, **self.host)
        self.assertEqual(saved.status_code, 302)
        self.assertEqual(list(BriefingEntry.objects.get().attendees.all()), [putu])

    def test_morning_summary_requires_secretary_or_it(self):
        morning = reverse("monitoring:briefing_morning")
        summary = reverse("monitoring:briefing_morning_summary")
        other_admin = get_user_model().objects.create_user(
            username="briefing-other-admin", role="admin", is_superuser=True,
        )
        self.assertEqual(self.client.get(summary, **self.host).status_code, 302)
        for user in (self.member, other_admin):
            self.client.force_login(user)
            self.assertEqual(self.client.get(summary, **self.host).status_code, 403)
            self.assertNotContains(self.client.get(morning, **self.host), summary)
        for user in (self.secretary, self.it):
            self.client.force_login(user)
            self.assertContains(self.client.get(morning, {"month": "2026-12"}, **self.host), summary)
            response = self.client.get(summary, **self.host)
            self.assertEqual(response.status_code, 200)
            self.assertIn("no-store", response["Cache-Control"])

    def test_morning_summary_counts_users_and_uses_recorded_attendance(self):
        self.client.force_login(self.secretary)
        summary = reverse("monitoring:briefing_morning_summary")
        disabled = get_user_model().objects.create_user(
            username="briefing-disabled", first_name="Pengguna Nonaktif", is_active=False,
        )
        first = BriefingEntry.objects.create(
            kind="morning", briefing_date=date(2026, 12, 10), author=self.secretary,
            title="Pertemuan pertama", content="Pagi.",
        )
        first.attendees.add(self.member, self.umum, disabled)
        second = BriefingEntry.objects.create(
            kind="morning", briefing_date=date(2026, 12, 11), author=self.secretary,
            title="Pertemuan kedua", content="Pagi.",
        )
        second.attendees.add(self.member, self.secretary)
        BriefingEntry.objects.create(
            kind="morning", briefing_date=date(2026, 12, 12), author=self.secretary,
            title="Belum punya daftar hadir", content="Pagi.",
        )
        BriefingEntry.objects.create(
            kind="evening", briefing_date=date(2026, 12, 12), author=self.other, content="Catatan sore.",
        ).attendees.add(self.other)
        BriefingEntry.objects.create(
            kind="morning", briefing_date=date(2026, 11, 10), author=self.secretary, content="Bulan lalu.",
        ).attendees.add(self.other)

        response = self.client.get(summary, {"month": "2026-12"}, **self.host)
        self.assertEqual(len(response.context["briefings"]), 3)
        self.assertEqual(response.context["recorded_count"], 2)
        self.assertEqual(response.context["participated_count"], 2)
        self.assertEqual(response.context["not_participated_count"], response.context["roster_count"] - 2)
        self.assertEqual(response.context["briefings"][-1].roster_attendance, 1)
        rina = next(row for row in response.context["attendance_rows"] if row["name"] == "Rina")
        self.assertEqual((rina["attended_count"], rina["missed_count"]), (2, 0))
        self.assertNotContains(response, "Pengguna Nonaktif")
        self.assertNotContains(response, self.member.username)

        empty = self.client.get(summary, {"month": "2026-11", "date": "2026-12-12"}, **self.host)
        self.assertEqual(len(empty.context["briefings"]), 1)
        self.assertEqual(empty.context["attendance_rows"], [])
        self.assertContains(empty, "Belum ada daftar hadir terisi untuk periode ini.")

    def test_morning_signature_requires_a_valid_image_and_authorized_access(self):
        create = reverse("monitoring:briefing_morning_create")
        payload = {"briefing_date": "2026-12-10", "title": "Materi", "content": "Ringkasan"}
        self.client.force_login(self.secretary)
        invalid = self.client.post(create, {
            **payload, "signature_image": SimpleUploadedFile("absensi.png", b"Not an image"),
        }, **self.host)
        self.assertIn("signature_image", invalid.context["entry_form"].errors)
        self.assertFalse(BriefingEntry.objects.exists())

        image_file = BytesIO()
        Image.new("RGB", (12, 12)).save(image_file, format="PNG")
        image_data = image_file.getvalue()
        with TemporaryDirectory() as media_root, self.settings(MEDIA_ROOT=media_root):
            saved = self.client.post(create, {
                **payload, "signature_image": SimpleUploadedFile("absensi.png", image_data),
            }, **self.host)
            self.assertEqual(saved.status_code, 302)
            briefing = BriefingEntry.objects.get()
            signature = reverse("monitoring:briefing_signature", args=[briefing.pk])
            response = self.client.get(signature, **self.host)
            self.assertEqual(response["Content-Type"], "image/png")
            self.assertEqual(b"".join(response.streaming_content), image_data)

            edit = reverse("monitoring:briefing_edit", args=[briefing.pk])
            self.assertEqual(self.client.post(edit, payload, **self.host).status_code, 302)
            self.assertEqual(BriefingEntry.objects.get().signature_image.name, briefing.signature_image.name)
            self.client.force_login(self.member)
            self.assertEqual(self.client.get(signature, **self.host).status_code, 403)

    def test_morning_briefing_saves_separate_pdf_and_documentation_attachments(self):
        create = reverse("monitoring:briefing_morning_create")
        payload = {"briefing_date": "2026-12-10", "title": "Materi", "content": "Ringkasan"}
        self.client.force_login(self.secretary)
        pdf_file = BytesIO()
        photo_file = BytesIO()
        image = Image.new("RGB", (12, 12))
        image.save(pdf_file, format="PDF")
        image.save(photo_file, format="PNG")
        pdf = pdf_file.getvalue()
        photo = photo_file.getvalue()

        with TemporaryDirectory() as media_root, self.settings(MEDIA_ROOT=media_root):
            invalid = self.client.post(create, {
                **payload,
                "signature_image": SimpleUploadedFile("rusak.pdf", b"%PDF-1.7\n"),
                "documentation_photo": SimpleUploadedFile("dokumentasi.pdf", pdf),
            }, **self.host)
            self.assertIn("signature_image", invalid.context["entry_form"].errors)
            self.assertIn("documentation_photo", invalid.context["entry_form"].errors)
            self.assertFalse(BriefingEntry.objects.exists())

            created = self.client.post(create, {
                **payload,
                "signature_image": SimpleUploadedFile("absensi.pdf", pdf),
                "documentation_photo": SimpleUploadedFile("briefing.png", photo),
            }, **self.host)
            self.assertEqual(created.status_code, 302)
            entry = BriefingEntry.objects.get()
            signature = reverse("monitoring:briefing_signature", args=[entry.pk])
            documentation = reverse("monitoring:briefing_documentation", args=[entry.pk])
            edit = reverse("monitoring:briefing_edit", args=[entry.pk])
            for url, content_type, file_data, download_name in [
                (signature, "application/pdf", pdf, "absensi-2026-12-10.pdf"),
                (documentation, "image/png", photo, "dokumentasi-2026-12-10.png"),
            ]:
                response = self.client.get(url, **self.host)
                self.assertEqual(response["Content-Type"], content_type)
                self.assertEqual(response["Content-Disposition"], f'attachment; filename="{download_name}"')
                self.assertEqual(b"".join(response.streaming_content), file_data)
                response.close()
                self.assertContains(self.client.get(edit, **self.host), url)
            listing = self.client.get(created.url, **self.host)
            self.assertContains(listing, documentation)
            self.assertNotContains(listing, signature)

            previous_signature = entry.signature_image.name
            previous_photo = entry.documentation_photo.name
            with self.captureOnCommitCallbacks(execute=True):
                updated = self.client.post(edit, {
                    **payload, "signature_image": SimpleUploadedFile("absensi.png", photo),
                }, **self.host)
                self.assertEqual(updated.status_code, 302)
            entry.refresh_from_db()
            self.assertTrue(entry.signature_image.name.endswith(".png"))
            self.assertFalse(entry.signature_image.storage.exists(previous_signature))
            self.assertEqual(entry.documentation_photo.name, previous_photo)
            self.assertTrue(entry.documentation_photo.storage.exists(previous_photo))

            self.client.force_login(self.member)
            self.assertEqual(self.client.get(documentation, **self.host).status_code, 403)

    def test_morning_briefing_downloads_dated_minutes_with_signed_attendance(self):
        self.client.force_login(self.secretary)
        entry = BriefingEntry.objects.create(
            kind=BriefingEntry.Kind.MORNING, briefing_date=date(2026, 12, 10), author=self.secretary,
            title="Koordinasi tim", content="1. Menyusun jadwal\n2. Mengirim ringkasan",
            location="Ruang Rapat", start_time=time(8, 15),
        )
        entry.attendees.add(self.member)
        listing_url = reverse("monitoring:briefing_morning")
        pdf_url = reverse("monitoring:briefing_morning_pdf", args=[entry.pk])
        listing = self.client.get(listing_url, {"month": "2026-12"}, **self.host)
        self.assertContains(listing, ">Edit</a>")
        self.assertContains(listing, pdf_url)
        self.assertNotContains(listing, '<th scope="col">Daftar hadir</th>', html=True)

        def read_download():
            response = self.client.get(pdf_url, **self.host)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response["Content-Type"], "application/pdf")
            self.assertEqual(response["Content-Disposition"], 'attachment; filename="Notulensi Briefing Pagi 101226.pdf"')
            self.assertIn("private", response["Cache-Control"])
            document = PdfReader(BytesIO(b"".join(response.streaming_content)))
            response.close()
            return document

        minutes = read_download()
        self.assertEqual(len(minutes.pages), 1)
        self.assertAlmostEqual(float(minutes.pages[0].mediabox.width), 595.28, places=1)
        minutes_text = " ".join(minutes.pages[0].extract_text().split())
        for text in ("Kamis, 10 Desember 2026", "08.15 WIB", "Ruang Rapat", "Divisi Keuangan",
                     "Koordinasi tim", "1. Menyusun jadwal", "2. Mengirim ringkasan", "Notulen"):
            self.assertIn(text, minutes_text)
        self.assertNotIn("Seluruh divisi hadir", minutes_text)

        roster = get_user_model().objects.filter(is_active=True).exclude(BRIEFING_ATTENDANCE_EXCLUSIONS)
        entry.attendees.set(roster.exclude(pk=self.division_head.pk))
        minutes_text = read_download().pages[0].extract_text()
        self.assertIn("Seluruh divisi hadir", minutes_text)
        self.assertNotIn("Divisi Keuangan", minutes_text)

        with TemporaryDirectory() as media_root, self.settings(MEDIA_ROOT=media_root):
            sheet = PdfWriter()
            sheet.add_blank_page(width=500, height=700)
            sheet.add_blank_page(width=510, height=710)
            attachment = BytesIO()
            sheet.write(attachment)
            entry.signature_image.save("absensi.pdf", SimpleUploadedFile("absensi.pdf", attachment.getvalue()))
            combined = read_download()
            self.assertEqual(len(combined.pages), 3)
            self.assertIn("Koordinasi tim", combined.pages[0].extract_text())
            self.assertEqual([float(page.mediabox.width) for page in combined.pages[1:]], [500, 510])

            photo = BytesIO()
            Image.new("RGB", (32, 90), "white").save(photo, format="PNG")
            entry.signature_image.save("absensi.png", SimpleUploadedFile("absensi.png", photo.getvalue()))
            combined = read_download()
            self.assertEqual(len(combined.pages), 2)
            self.assertAlmostEqual(float(combined.pages[1].mediabox.width), 595.2, places=1)

        self.client.force_login(self.member)
        self.assertNotContains(self.client.get(listing_url, {"month": "2026-12"}, **self.host), pdf_url)
        self.assertEqual(self.client.get(pdf_url, **self.host).status_code, 403)

    def test_evening_entries_are_owned_by_each_user(self):
        evening = reverse("monitoring:briefing_evening")
        self.client.force_login(self.member)
        self.assertEqual(self.client.post(evening, {
            "briefing_date": "2026-12-10", "content": "Memeriksa aset.", "author": self.other.pk,
        }, **self.host).status_code, 302)
        mine = BriefingEntry.objects.get()
        self.assertEqual(mine.author, self.member)
        self.assertEqual(mine.kind, BriefingEntry.Kind.EVENING)

        self.client.force_login(self.other)
        self.assertEqual(self.client.post(evening, {
            "briefing_date": "2026-12-10", "content": "Menyusun laporan.",
        }, **self.host).status_code, 302)
        listing = self.client.get(evening, {"month": "2026-12"}, **self.host)
        self.assertContains(listing, "Memeriksa aset.")
        self.assertContains(listing, "Menyusun laporan.")
        mine_url = reverse("monitoring:briefing_edit", args=[mine.pk])
        self.assertNotContains(listing, mine_url)
        self.assertEqual(self.client.get(mine_url, **self.host).status_code, 403)
        self.assertEqual(self.client.post(mine_url, {"content": "Ubah paksa"}, **self.host).status_code, 403)

        self.client.force_login(self.member)
        duplicate = self.client.post(evening, {
            "briefing_date": "2026-12-10", "content": "Catatan kedua.",
        }, **self.host)
        self.assertContains(duplicate, "Sudah ada catatan untuk tanggal ini.")
        self.assertEqual(BriefingEntry.objects.count(), 2)
        self.assertEqual(self.client.post(mine_url, {
            "briefing_date": "2026-12-11", "content": "Pemeriksaan selesai.",
        }, **self.host).status_code, 302)
        mine.refresh_from_db()
        self.assertEqual(mine.briefing_date, date(2026, 12, 10))
        self.assertEqual(mine.content, "Pemeriksaan selesai.")

    def test_filters_apply_to_the_table_and_excel(self):
        evening = reverse("monitoring:briefing_evening")
        BriefingEntry.objects.bulk_create([
            BriefingEntry(kind="evening", briefing_date=date(2026, 12, 10), author=self.member, content="=1+2"),
            BriefingEntry(kind="evening", briefing_date=date(2026, 12, 9), author=self.member, content="Catatan tanggal lain."),
            BriefingEntry(kind="evening", briefing_date=date(2026, 12, 10), author=self.other, content="Catatan pengguna lain."),
            BriefingEntry(kind="evening", briefing_date=date(2026, 11, 4), author=self.member, content="Catatan bulan lalu."),
            BriefingEntry(kind="morning", briefing_date=date(2026, 12, 10), author=self.secretary, content="Catatan pagi."),
        ])
        self.client.force_login(self.member)
        monthly = self.client.get(evening, {"month": "2026-12"}, **self.host)
        self.assertContains(monthly, "Catatan tanggal lain.")
        self.assertNotContains(monthly, "Catatan bulan lalu.")
        self.assertNotContains(monthly, "Catatan pagi.")
        params = {"month": "2026-11", "date": "2026-12-10", "author": self.member.pk, "q": "1+2"}
        listing = self.client.get(evening, params, **self.host)
        self.assertContains(listing, "=1+2")
        self.assertNotContains(listing, "Catatan pengguna lain.")
        response = self.client.get(evening, {**params, "download": "xlsx"}, **self.host)
        self.assertEqual(response.status_code, 200)
        self.assertIn("briefing-sore-2026-12-10.xlsx", response["Content-Disposition"])
        with BytesIO(b"".join(response.streaming_content)) as data:
            workbook = load_workbook(data)
            sheet = workbook["Briefing Sore"]
            self.assertEqual(sheet.max_row, 2)
            self.assertEqual(sheet["A2"].value.date(), date(2026, 12, 10))
            self.assertEqual(sheet["B2"].value, "Divisi Keuangan")
            self.assertEqual(sheet["C2"].value, "Rina")
            self.assertEqual(sheet["E2"].value, "=1+2")
            self.assertEqual(sheet["E2"].data_type, "s")
            self.assertEqual(sheet.auto_filter.ref, "A1:E2")
            workbook.close()
        self.assertEqual(self.client.get(evening, {"month": "bad", "download": "xlsx"}, **self.host).status_code, 400)

        morning = reverse("monitoring:briefing_morning")
        response = self.client.get(morning, {
            "month": "2026-12", "author": self.secretary.pk, "download": "xlsx",
        }, **self.host)
        self.assertEqual(response.status_code, 200)
        with BytesIO(b"".join(response.streaming_content)) as data:
            workbook = load_workbook(data)
            self.assertEqual(workbook["Briefing Pagi"]["D2"].value, "Catatan pagi.")
            workbook.close()

    def test_evening_groups_by_date_and_division_in_the_table_and_excel(self):
        finance = get_user_model().objects.create_user(
            username="keuangan_briefing", first_name="Yanwar", role="employee",
        )
        BriefingEntry.objects.bulk_create([
            BriefingEntry(kind="evening", briefing_date=date(2026, 12, 11), author=self.member, content="Catatan sebelumnya."),
            BriefingEntry(kind="evening", briefing_date=date(2026, 12, 12), author=self.member, content="Do 3"),
            BriefingEntry(kind="evening", briefing_date=date(2026, 12, 12), author=self.other, content="Periksa aset."),
            BriefingEntry(kind="evening", briefing_date=date(2026, 12, 12), author=finance, content="- Do 1\n\nDo 2"),
        ])
        self.client.force_login(self.member)
        url = reverse("monitoring:briefing_evening")
        listing = self.client.get(url, {"month": "2026-12"}, **self.host)
        self.assertContains(listing, "12 Desember 2026")
        self.assertContains(listing, "<li>Do 1</li>", html=True)
        self.assertContains(listing, "<li>Do 2</li>", html=True)
        self.assertContains(listing, "<td>2.</td>", count=1, html=True)
        days = listing.context["days"]
        self.assertEqual([day for day, _ in days], [date(2026, 12, 12), date(2026, 12, 11)])
        first_day_groups = dict(days[0][1])
        self.assertEqual(list(first_day_groups), ["Divisi Aset", "Divisi Keuangan"])
        self.assertEqual([entry.author for entry in first_day_groups["Divisi Keuangan"]], [finance, self.member])

        response = self.client.get(url, {"month": "2026-12", "download": "xlsx"}, **self.host)
        with BytesIO(b"".join(response.streaming_content)) as data:
            workbook = load_workbook(data)
            rows = list(workbook["Briefing Sore"].values)
            self.assertEqual([row[1] for row in rows], [
                "Divisi", "Divisi Aset", "Divisi Keuangan", "Divisi Keuangan", "Divisi Keuangan",
            ])
            self.assertEqual(rows[2][2], "Yanwar")
            self.assertEqual(rows[-1][0].date(), date(2026, 12, 11))
            workbook.close()


@override_settings(
    ROOT_URLCONF="monitoring.host_urls",
    STORAGES={
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
    },
)
class MonitoringTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.creator = User.objects.create_user(username="monitor_test_creator", password="long-test-password", role="employee")
        self.responsible = User.objects.create_user(username="monitor_test_responsible", password="long-test-password", role="employee")
        self.other = User.objects.create_user(username="monitor_test_other", password="long-test-password", role="employee")
        self.assignment = Assignment.objects.create(
            title="Laporan aset", description="Siapkan laporan bulanan",
            month=date(2026, 11, 1), start_date=date(2026, 11, 2), due_date=date(2026, 11, 20),
            division="Divisi Aset", responsible=self.responsible, created_by=self.creator,
        )
        self.group = ChecklistGroup.objects.create(assignment=self.assignment, title="Tugas")

    def test_month_and_division_filter_board(self):
        self.client.force_login(self.other)
        url = reverse("monitoring:board")
        shown = self.client.get(url, {"month": "2026-11", "division": "Divisi Aset"}, HTTP_HOST="monitor.localhost")
        self.assertEqual(shown.status_code, 200)
        self.assertContains(shown, "Laporan aset")
        carried = self.client.get(url, {"month": "2026-12"}, HTTP_HOST="monitor.localhost")
        self.assertContains(carried, "Laporan aset")
        self.assertContains(carried, "Lanjutan dari November 2026")
        self.assertEqual(self.client.get(url, {"month": "bad"}, HTTP_HOST="monitor.localhost").status_code, 404)

    def test_monitoring_navigation_and_logout_are_in_the_sidebar(self):
        self.client.force_login(self.other)
        response = self.client.get(reverse("monitoring:assignment_list"), HTTP_HOST="monitor.localhost")
        self.assertEqual(response.status_code, 200)
        header, rest = response.content.decode().split("</header>", 1)
        sidebar = rest.split("</aside>", 1)[0]
        self.assertIn('aria-controls="monitor-sidebar"', header)
        self.assertIn(self.other.username, header)
        self.assertIn(self.other.get_role_display(), header)
        for text in ("Papan Tugas", "Daftar Tugas", "Briefing Pagi", "Briefing Sore", "Kembali ke Portal", "Keluar"):
            self.assertNotIn(text, header)
            self.assertIn(text, sidebar)
        self.assertIn(f'href="{reverse("monitoring:assignment_list")}" aria-current="page"', sidebar)
        self.assertIn(f'action="{reverse("accounts:logout")}" method="post"', sidebar)

    def test_multiple_responsible_users_and_their_work(self):
        self.client.force_login(self.creator)
        payload = {
            "title": "Rencana kerja", "description": "Koordinasi tim", "notes": "",
            "month": "2026-11", "start_date": "2026-11-02", "due_date": "2026-11-20",
            "division": "Divisi Aset", "responsible": str(self.responsible.pk),
            "primary_responsibility": "Menyusun laporan", "status": "todo",
            "collaborators_present": "1", "collaborator_user": [str(self.other.pk)],
            "collaborator_responsibility": ["Memeriksa data"],
        }
        response = self.client.post(reverse("monitoring:assignment_create"), payload, HTTP_HOST="monitor.localhost")
        self.assertEqual(response.status_code, 302)
        task = Assignment.objects.get(title="Rencana kerja")
        self.assertEqual(task.primary_responsibility, "Menyusun laporan")
        self.assertEqual(list(task.collaborators.values_list("user_id", "responsibility")), [(self.other.pk, "Memeriksa data")])
        detail_url = reverse("monitoring:assignment_detail", args=[task.public_id])
        self.assertContains(self.client.get(detail_url, HTTP_HOST="monitor.localhost"), "Memeriksa data")
        self.assertContains(self.client.get(reverse("monitoring:assignment_list"), {"q": self.other.username}, HTTP_HOST="monitor.localhost"), "Rencana kerja")

        payload["collaborator_user"] = [str(self.responsible.pk)]
        invalid = self.client.post(detail_url, payload, HTTP_HOST="monitor.localhost")
        self.assertEqual(invalid.status_code, 200)
        self.assertContains(invalid, "hanya boleh ditambahkan sekali")
        self.assertEqual(task.collaborators.count(), 1)

        payload["collaborator_user"] = []
        payload["collaborator_responsibility"] = []
        self.assertEqual(self.client.post(detail_url, payload, HTTP_HOST="monitor.localhost").status_code, 302)
        self.assertEqual(task.collaborators.count(), 0)

    def test_task_links_use_opaque_public_id(self):
        self.client.force_login(self.other)
        detail_url = reverse("monitoring:assignment_detail", args=[self.assignment.public_id])
        self.assertEqual(uuid.UUID(detail_url.strip("/").split("/")[-1]), self.assignment.public_id)
        self.assertEqual(self.client.get(f"/tugas/{self.assignment.pk}/", HTTP_HOST="monitor.localhost").status_code, 404)
        board = self.client.get(reverse("monitoring:board"), {"month": "2026-11"}, HTTP_HOST="monitor.localhost")
        self.assertContains(board, detail_url)
        self.assertNotContains(board, f'href="/tugas/{self.assignment.pk}/"')
        listing = self.client.get(reverse("monitoring:assignment_list"), HTTP_HOST="monitor.localhost")
        self.assertContains(listing, detail_url)

    def test_edit_controls_are_on_detail_for_active_members(self):
        detail_url = reverse("monitoring:assignment_detail", args=[self.assignment.public_id])
        edit_url = reverse("monitoring:assignment_edit", args=[self.assignment.public_id])
        self.client.force_login(self.responsible)
        editable = self.client.get(detail_url, HTTP_HOST="monitor.localhost")
        self.assertContains(editable, "Edit Tugas &amp; Checklist")
        self.assertNotContains(editable, 'name="title"')
        self.client.force_login(self.other)
        other_detail = self.client.get(detail_url, HTTP_HOST="monitor.localhost")
        self.assertContains(other_detail, "Edit Tugas &amp; Checklist")
        self.assertNotContains(other_detail, 'name="title"')
        edit_detail = self.client.get(detail_url, {"edit": "1"}, HTTP_HOST="monitor.localhost")
        self.assertContains(edit_detail, 'class="task-main-panel task-edit-mode"')
        self.assertContains(edit_detail, 'name="title"')
        self.assertContains(edit_detail, '<textarea name="title"')
        self.assertContains(edit_detail, 'form="assignment-edit-form"')
        self.assertContains(edit_detail, 'Hapus tugas')
        self.assertContains(edit_detail, '<button type="submit">+ Checklist</button>')
        self.assertNotContains(edit_detail, 'Nama checklist')
        self.assertNotContains(edit_detail, 'Isi checklist')
        self.assertNotContains(edit_detail, 'Nama grup baru')
        self.assertNotContains(edit_detail, 'class="task-editor-content"')
        self.assertEqual(edit_detail.content.count(b'class="task-main-panel task-edit-mode"'), 1)
        self.assertContains(edit_detail, 'id="langkah-penyelesaian"')
        self.assertRedirects(self.client.get(edit_url, HTTP_HOST="monitor.localhost"), f"{detail_url}?edit=1#edit-tugas", fetch_redirect_response=False)
        payload = {
            "title": "Laporan aset diperbarui", "description": "Catatan baru", "notes": "Menunggu verifikasi", "month": "2026-11",
            "start_date": "2026-11-02", "due_date": "2026-11-20", "division": "Divisi Aset",
            "responsible": self.responsible.pk, "status": "doing",
        }
        saved = self.client.post(detail_url, payload, HTTP_HOST="monitor.localhost")
        self.assertRedirects(saved, f"{detail_url}?edit=1#edit-tugas", fetch_redirect_response=False)
        self.assignment.refresh_from_db()
        self.assertEqual(self.assignment.title, "Laporan aset diperbarui")
        self.assertEqual(self.assignment.status, "doing")
        self.assertEqual(self.assignment.notes, "Menunggu verifikasi")
        payload["due_date"] = "2026-11-01"
        invalid = self.client.post(detail_url, payload, HTTP_HOST="monitor.localhost")
        self.assertEqual(invalid.status_code, 200)
        self.assertContains(invalid, 'class="task-main-panel task-edit-mode"')
        self.assertContains(invalid, "Tenggat tidak boleh sebelum tanggal mulai")

    def test_delete_task_is_post_only_and_removes_checklist(self):
        self.client.force_login(self.other)
        delete_url = reverse("monitoring:assignment_delete", args=[self.assignment.public_id])
        self.assertEqual(self.client.get(delete_url, HTTP_HOST="monitor.localhost").status_code, 405)
        ChecklistItem.objects.create(assignment=self.assignment, group=self.group, text="Cek dokumen")
        response = self.client.post(delete_url, HTTP_HOST="monitor.localhost")
        self.assertRedirects(response, "/?month=2026-11&division=Divisi+Aset", fetch_redirect_response=False)
        self.assertFalse(Assignment.objects.filter(pk=self.assignment.pk).exists())
        self.assertFalse(ChecklistGroup.objects.filter(pk=self.group.pk).exists())
        self.assertEqual(ChecklistItem.objects.count(), 0)

    def test_carried_task_stops_after_completion_month(self):
        self.client.force_login(self.responsible)
        completed_in_december = timezone.make_aware(datetime(2026, 12, 10, 9, 0))
        with patch("monitoring.models.timezone.now", return_value=completed_in_december):
            self.assignment.status = "done"
            self.assignment.save(update_fields=["status", "updated_at"])
        self.assignment.refresh_from_db()
        self.assertEqual(self.assignment.status, "done")
        self.assertEqual(self.assignment.completed_at, completed_in_december)
        december = self.client.get(reverse("monitoring:board"), {"month": "2026-12"}, HTTP_HOST="monitor.localhost")
        january = self.client.get(reverse("monitoring:board"), {"month": "2027-01"}, HTTP_HOST="monitor.localhost")
        self.assertContains(december, "Laporan aset")
        self.assertNotContains(january, "Laporan aset")

    def test_checklist_can_be_checked_in_detail_and_managed_in_edit(self):
        add_url = reverse("monitoring:checklist_add", args=[self.assignment.public_id, self.group.pk])
        self.client.force_login(self.other)
        detail_url = reverse("monitoring:assignment_detail", args=[self.assignment.public_id])
        self.assertNotContains(self.client.get(detail_url, HTTP_HOST="monitor.localhost"), add_url)
        self.client.force_login(self.responsible)
        added = self.client.post(add_url, {"steps": "  Periksa data  \nKirim laporan"}, HTTP_HOST="monitor.localhost")
        self.assertRedirects(added, f"{detail_url}?edit=1#edit-tugas", fetch_redirect_response=False)
        self.assertEqual(ChecklistItem.objects.filter(assignment=self.assignment).count(), 2)
        item = ChecklistItem.objects.get(assignment=self.assignment, text="Periksa data")
        self.assertEqual(item.text, "Periksa data")
        detail = self.client.get(reverse("monitoring:assignment_detail", args=[self.assignment.public_id]), HTTP_HOST="monitor.localhost")
        self.assertContains(detail, ">Tugas</h3>")
        self.assertContains(detail, '<ol class="task-checklist">')
        self.assertContains(detail, 'role="progressbar"')
        self.assertContains(detail, "Kirim laporan")
        self.assertNotContains(detail, "<h2>Checklist</h2>")
        edit_url = reverse("monitoring:checklist_edit", args=[self.assignment.public_id, item.pk])
        self.assertNotContains(detail, add_url)
        self.assertNotContains(detail, edit_url)
        edit_detail = self.client.get(detail_url, {"edit": "1"}, HTTP_HOST="monitor.localhost")
        self.assertContains(edit_detail, add_url)
        self.assertContains(edit_detail, edit_url)
        self.assertEqual(self.client.post(edit_url, {"text": "  Periksa ulang data  "}, HTTP_HOST="monitor.localhost").status_code, 302)
        item.refresh_from_db()
        self.assertEqual(item.text, "Periksa ulang data")
        board = self.client.get(reverse("monitoring:board"), {"month": "2026-11"}, HTTP_HOST="monitor.localhost")
        self.assertContains(board, "Checklist 0/2")
        toggle_url = reverse("monitoring:checklist_toggle", args=[self.assignment.public_id, item.pk])
        self.assertNotContains(board, toggle_url)
        self.assertContains(detail, toggle_url)
        self.assertNotContains(edit_detail, toggle_url)
        response = self.client.post(toggle_url, {"return_month": "2026-12"}, HTTP_HOST="monitor.localhost")
        self.assertRedirects(response, reverse("monitoring:assignment_detail", args=[self.assignment.public_id]), fetch_redirect_response=False)
        item.refresh_from_db()
        self.assertTrue(item.is_done)
        self.client.force_login(self.other)
        self.assertEqual(self.client.post(toggle_url, HTTP_HOST="monitor.localhost").status_code, 302)
        self.assertEqual(self.client.post(edit_url, {"text": "Diperbarui anggota lain"}, HTTP_HOST="monitor.localhost").status_code, 302)
        item.refresh_from_db()
        self.assertEqual(item.text, "Diperbarui anggota lain")

    def test_checklist_group_titles_can_be_added_and_renamed(self):
        self.client.force_login(self.responsible)
        rename_url = reverse("monitoring:checklist_group_edit", args=[self.assignment.public_id, self.group.pk])
        self.assertEqual(self.client.post(rename_url, {"title": "Aset"}, HTTP_HOST="monitor.localhost").status_code, 302)
        self.group.refresh_from_db()
        self.assertEqual(self.group.title, "Aset")
        add_group_url = reverse("monitoring:checklist_group_add", args=[self.assignment.public_id])
        invalid_group = self.client.post(add_group_url, {"title": "Tanpa isi"}, HTTP_HOST="monitor.localhost")
        self.assertEqual(invalid_group.status_code, 302)
        self.assertFalse(ChecklistGroup.objects.filter(assignment=self.assignment, title="Tanpa isi").exists())
        self.assertEqual(self.client.post(add_group_url, {"title": "User", "steps": "Hubungi user\nCek akun"}, HTTP_HOST="monitor.localhost").status_code, 302)
        user_group = ChecklistGroup.objects.get(assignment=self.assignment, title="User")
        self.assertEqual(list(user_group.items.values_list("text", flat=True)), ["Hubungi user", "Cek akun"])
        add_url = reverse("monitoring:checklist_add", args=[self.assignment.public_id, self.group.pk])
        self.assertEqual(self.client.post(add_url, {"steps": "Cek aset"}, HTTP_HOST="monitor.localhost").status_code, 302)
        detail = self.client.get(reverse("monitoring:assignment_detail", args=[self.assignment.public_id]), HTTP_HOST="monitor.localhost")
        self.assertContains(detail, ">Aset</h3>")
        self.assertContains(detail, ">User</h3>")
        self.assertContains(detail, '<ol class="task-checklist">', count=2)
        edit_detail = self.client.get(reverse("monitoring:assignment_detail", args=[self.assignment.public_id]), {"edit": "1"}, HTTP_HOST="monitor.localhost")
        self.assertContains(edit_detail, 'value="Aset"')
        self.assertContains(edit_detail, 'value="User"')
        self.assertContains(edit_detail, reverse("monitoring:checklist_group_delete", args=[self.assignment.public_id, self.group.pk]))
        self.assertContains(detail, reverse("monitoring:checklist_toggle", args=[self.assignment.public_id, ChecklistItem.objects.first().pk]))
        board = self.client.get(reverse("monitoring:board"), {"month": "2026-11"}, HTTP_HOST="monitor.localhost")
        self.assertContains(board, "Cek aset")
        self.assertContains(board, "Hubungi user")
        self.client.force_login(self.other)
        self.assertEqual(self.client.post(rename_url, {"title": "Diperbarui anggota lain"}, HTTP_HOST="monitor.localhost").status_code, 302)
        delete_group_url = reverse("monitoring:checklist_group_delete", args=[self.assignment.public_id, self.group.pk])
        self.assertEqual(self.client.post(delete_group_url, HTTP_HOST="monitor.localhost").status_code, 302)
        self.assertFalse(ChecklistGroup.objects.filter(pk=self.group.pk).exists())
        self.assertFalse(ChecklistItem.objects.filter(text="Cek aset").exists())

    def test_add_checklist_creates_editable_card_with_first_task(self):
        self.client.force_login(self.other)
        add_url = reverse("monitoring:checklist_group_add", args=[self.assignment.public_id])
        detail_url = reverse("monitoring:assignment_detail", args=[self.assignment.public_id])
        self.assertEqual(self.client.get(add_url, HTTP_HOST="monitor.localhost").status_code, 405)
        first = self.client.post(add_url, HTTP_HOST="monitor.localhost")
        group = ChecklistGroup.objects.get(assignment=self.assignment, title="Checklist 2")
        item = group.items.get(text="Task 1")
        self.assertRedirects(first, f"{detail_url}?edit=1#checklist-group-{group.pk}", fetch_redirect_response=False)
        edit_detail = self.client.get(detail_url, {"edit": "1"}, HTTP_HOST="monitor.localhost")
        self.assertContains(edit_detail, f'id="checklist-group-{group.pk}"')
        self.assertContains(edit_detail, 'value="Checklist 2"')
        self.assertContains(edit_detail, 'value="Task 1"')
        self.assertContains(edit_detail, reverse("monitoring:checklist_edit", args=[self.assignment.public_id, item.pk]))
        self.client.post(add_url, HTTP_HOST="monitor.localhost")
        self.assertTrue(ChecklistGroup.objects.filter(assignment=self.assignment, title="Checklist 3").exists())

    def test_task_table_search_and_filters(self):
        self.client.force_login(self.other)
        url = reverse("monitoring:assignment_list")
        shown = self.client.get(url, {"q": "laporan", "month": "2026-12", "division": "Divisi Aset", "status": "todo"}, HTTP_HOST="monitor.localhost")
        self.assertEqual(shown.status_code, 200)
        self.assertContains(shown, "Laporan aset")
        hidden = self.client.get(url, {"q": "laporan", "division": "Divisi Keuangan"}, HTTP_HOST="monitor.localhost")
        self.assertNotContains(hidden, "Laporan aset")
        self.assertEqual(self.client.get(url, {"status": "invalid"}, HTTP_HOST="monitor.localhost").status_code, 404)

    def test_task_list_filters_start_and_target_dates(self):
        other = Assignment.objects.create(
            title="Tugas lain", month=date(2026, 11, 1),
            start_date=date(2026, 11, 3), due_date=date(2026, 11, 25),
            division="Divisi Aset", responsible=self.responsible, created_by=self.creator,
        )
        self.client.force_login(self.other)
        url = reverse("monitoring:assignment_list")

        def ids(params):
            response = self.client.get(url, params, HTTP_HOST="monitor.localhost")
            self.assertEqual(response.status_code, 200)
            return [item.pk for item in response.context["page"]]

        self.assertEqual(ids({"start_date": "2026-11-02"}), [self.assignment.pk])
        self.assertEqual(ids({"due_date": "2026-11-25"}), [other.pk])
        self.assertEqual(ids({"start_date": "2026-11-02", "due_date": "2026-11-20"}), [self.assignment.pk])
        page = self.client.get(url, {"progress": "complete", "completed_date": "2026-11-18"}, HTTP_HOST="monitor.localhost")
        self.assertEqual({item.pk for item in page.context["page"]}, {self.assignment.pk, other.pk})
        self.assertNotContains(page, 'name="progress"')
        self.assertNotContains(page, 'name="completed_date"')
        self.assertNotIn("progress=", page.context["filter_query"])
        self.assertNotIn("completed_date=", page.context["filter_query"])
        for invalid in ({"start_date": "bad"}, {"due_date": "2026-02-30"}):
            self.assertEqual(self.client.get(url, invalid, HTTP_HOST="monitor.localhost").status_code, 404)

    def test_task_list_and_detail_show_requested_fields_and_checklist_progress(self):
        self.assignment.notes = "Menunggu persetujuan pimpinan"
        self.assignment.save(update_fields=["notes"])
        ChecklistItem.objects.create(assignment=self.assignment, group=self.group, text="Periksa data", is_done=True)
        ChecklistItem.objects.create(assignment=self.assignment, group=self.group, text="Kirim laporan")
        ResolutionEntry.objects.create(
            assignment=self.assignment, performed_on=date(2026, 11, 5),
            description="Verifikasi data aset", created_by=self.other,
        )
        self.client.force_login(self.other)

        listing = self.client.get(reverse("monitoring:assignment_list"), HTTP_HOST="monitor.localhost")
        html = listing.content.decode()
        headers = ["No", "Tanggal", "Uraian Pekerjaan", "Mulai", "Status", "Progress",
                   "Langkah Penyelesaian", "Target Penyelesaian", "Keterangan"]
        self.assertEqual([part.split("</th>")[0].split(">")[-1] for part in html.split("<th scope=\"col\">")[1:]], headers)
        self.assertContains(listing, "50%")
        self.assertContains(listing, "Verifikasi data aset")
        self.assertContains(listing, "05 Nov 2026")
        self.assertNotContains(listing, "Periksa data")
        self.assertContains(listing, "Menunggu persetujuan pimpinan")
        self.assertContains(listing, 'colspan="9"', count=0)

        detail_url = reverse("monitoring:assignment_detail", args=[self.assignment.public_id])
        detail = self.client.get(detail_url, HTTP_HOST="monitor.localhost")
        for label in headers[1:]:
            self.assertContains(detail, label)
        self.assertContains(detail, "Progress 50%")
        self.assertContains(detail, "Periksa data")
        self.assertContains(detail, "Kirim laporan")
        edit = self.client.get(detail_url, {"edit": "1"}, HTTP_HOST="monitor.localhost")
        self.assertContains(edit, 'name="notes"')
        self.assertContains(edit, 'value="2026-11-02"')

    def test_resolution_entries_can_be_added_edited_and_deleted(self):
        self.client.force_login(self.other)
        detail_url = reverse("monitoring:assignment_detail", args=[self.assignment.public_id])
        add_url = reverse("monitoring:resolution_add", args=[self.assignment.public_id])
        self.assertEqual(self.client.get(add_url, HTTP_HOST="monitor.localhost").status_code, 405)
        self.assertEqual(self.client.post(add_url, {"performed_on": "2026-11-06", "description": "  Cek dokumen  "}, HTTP_HOST="monitor.localhost").status_code, 302)
        entry = ResolutionEntry.objects.get(assignment=self.assignment)
        self.assertEqual(entry.description, "Cek dokumen")
        self.assertEqual(entry.created_by, self.other)
        self.assertContains(self.client.get(detail_url, HTTP_HOST="monitor.localhost"), "Cek dokumen")
        edit_url = reverse("monitoring:resolution_edit", args=[self.assignment.public_id, entry.pk])
        self.assertEqual(self.client.post(edit_url, {"performed_on": "2026-11-07", "description": "Kirim dokumen"}, HTTP_HOST="monitor.localhost").status_code, 302)
        entry.refresh_from_db()
        self.assertEqual((entry.performed_on, entry.description), (date(2026, 11, 7), "Kirim dokumen"))
        self.assertEqual(self.client.post(add_url, {"performed_on": "bad", "description": ""}, HTTP_HOST="monitor.localhost").status_code, 302)
        self.assertEqual(ResolutionEntry.objects.filter(assignment=self.assignment).count(), 1)
        delete_url = reverse("monitoring:resolution_delete", args=[self.assignment.public_id, entry.pk])
        self.assertEqual(self.client.post(delete_url, HTTP_HOST="monitor.localhost").status_code, 302)
        self.assertFalse(ResolutionEntry.objects.filter(pk=entry.pk).exists())

    def test_active_members_can_update_status(self):
        url = reverse("monitoring:assignment_status", args=[self.assignment.public_id])
        self.client.force_login(self.other)
        self.assertEqual(self.client.post(url, {"status": "done"}, HTTP_HOST="monitor.localhost").status_code, 302)
        self.client.force_login(self.responsible)
        self.assertEqual(self.client.get(url, HTTP_HOST="monitor.localhost").status_code, 405)
        response = self.client.post(url, {"status": "doing", "return_month": "2026-12"}, HTTP_HOST="monitor.localhost")
        self.assertEqual(response.status_code, 302)
        self.assertIn("month=2026-12", response["Location"])
        self.assignment.refresh_from_db()
        self.assertEqual(self.assignment.status, "doing")

    def test_create_validates_dates_and_saves_month(self):
        self.client.force_login(self.creator)
        url = reverse("monitoring:assignment_create")
        payload = {
            "title": "Inventaris baru", "description": "Cek perangkat", "month": "2026-11",
            "start_date": "2026-11-12", "due_date": "2026-11-11",
            "division": "Divisi Aset", "responsible": self.responsible.pk, "status": "todo",
        }
        invalid = self.client.post(url, payload, HTTP_HOST="monitor.localhost")
        self.assertEqual(invalid.status_code, 200)
        self.assertContains(invalid, "Tenggat tidak boleh sebelum tanggal mulai")
        payload["due_date"] = "2026-11-25"
        valid = self.client.post(url, payload, HTTP_HOST="monitor.localhost")
        self.assertEqual(valid.status_code, 302)
        created = Assignment.objects.get(title="Inventaris baru")
        self.assertEqual(created.month, date(2026, 11, 1))
        self.assertEqual(created.created_by, self.creator)
        self.assertEqual(list(created.checklist_groups.values_list("title", flat=True)), ["Tugas"])

    def test_anonymous_is_redirected_to_portal_login(self):
        response = self.client.get(reverse("monitoring:board"), HTTP_HOST="monitor.localhost")
        self.assertEqual(response.status_code, 302)
        self.assertIn("/accounts/login/", response["Location"])

    @override_settings(ROOT_URLCONF="archiveproject.urls")
    def test_portal_shows_monitoring_launch(self):
        self.client.force_login(self.other)
        response = self.client.get("/", HTTP_HOST="pwujatim.site")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Sistem Monitoring")
        launch = self.client.get(
            reverse("accounts:system_launch", args=["monitoring"]),
            HTTP_HOST="pwujatim.site",
        )
        self.assertEqual(launch.status_code, 302)
        self.assertTrue(launch["Location"].startswith("https://monitor.pwujatim.site/accounts/handoff/"))
