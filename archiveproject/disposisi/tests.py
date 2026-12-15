from datetime import date, timedelta
from io import BytesIO
import hashlib
import json
import tempfile
from unittest.mock import patch
from zipfile import ZipFile

from django.core import mail
from django.core.files.base import ContentFile
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from pypdf import PdfReader, PdfWriter
from openpyxl import Workbook, load_workbook

from accounts.models import ActivityLog, SystemUser
from homepage.services import inbox_disposisi_for_user
from .forms import ImportedArchiveForm, sanitize_disposisi_rich_text
from .models import Disposisi, DisposisiLog, DisposisiRecipient
from .templatetags.disposisi_extras import signature_above_date, signature_text


@override_settings(
    ALLOWED_HOSTS=["testserver", "archive.localhost"],
    CELERY_TASK_ALWAYS_EAGER=True,
    CELERY_TASK_EAGER_PROPAGATES=True,
    EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend",
    STORAGES={
        "default": {
            "BACKEND": "django.core.files.storage.InMemoryStorage",
        },
        "staticfiles": {
            "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage",
        },
    },
)
class DisposisiSecurityTests(TestCase):
    def test_above_date_signature_is_sanitized_and_separated_from_text(self):
        content = (
            '<p>Arahan.</p><svg data-signature-overlay="true" '
            'data-signature-layout="above-date" data-signature-width="120" '
            'data-signature-height="50" viewBox="0 0 120 50">'
            '<path d="M 5 10 L 90 40"></path></svg>'
        )
        cleaned = sanitize_disposisi_rich_text(content)
        self.assertIn('data-signature-layout="above-date"', cleaned)
        self.assertIn('Arahan.', signature_text(cleaned))
        self.assertNotIn('<svg', signature_text(cleaned))
        self.assertIn('<svg', signature_above_date(cleaned))
        self.assertNotIn('Arahan.', signature_above_date(cleaned))
        old_layout = cleaned.replace('above-date', 'below-date')
        self.assertIn('<svg', signature_above_date(old_layout))

    def test_two_right_edge_signatures_survive_sanitization(self):
        signatures = "".join(
            '<svg data-signature-overlay="true" data-signature-layout="edge" '
            'data-signature-width="120" data-signature-height="50" '
            f'data-signature-top="{top}" viewBox="0 0 120 50">'
            f'<path d="M 5 10 L {end} 40"></path></svg>'
            for top, end in (("8", 70), ("40", 90))
        )

        cleaned = sanitize_disposisi_rich_text("<p>Arahan.</p>" + signatures)

        self.assertEqual(cleaned.count('data-signature-layout="edge"'), 2)
        self.assertIn('data-signature-top="8"', cleaned)
        self.assertIn('data-signature-top="40"', cleaned)
        self.assertIn('right: 0; top: 8%', cleaned)
        self.assertIn('right: 0; top: 40%', cleaned)

    def setUp(self):
        self.editor = SystemUser.objects.create_user(
            username="editor",
            password="password-for-tests",
            role="sekretaris",
        )
        self.admin = SystemUser.objects.create_user(
            username="admin-editor",
            password="password-for-tests",
            role="admin",
        )
        self.viewer = SystemUser.objects.create_user(
            username="viewer",
            password="password-for-tests",
            role="kadiv",
        )
        self.director = SystemUser.objects.create_user(
            username="director",
            password="password-for-tests",
            role="direktur_umum",
        )
        self.regular_director = SystemUser.objects.create_user(
            username="regular-director",
            password="password-for-tests",
            role="direktur",
        )
        self.wirajatim_user, _ = SystemUser.objects.update_or_create(
            username="wirajatim_kso",
            defaults={"role": "employee", "is_active": True},
        )
        self.main_director = SystemUser.objects.create_user(
            username="main-director",
            password="password-for-tests",
            role="direktur_utama",
        )
        self.accounting_head = SystemUser.objects.create_user(
            username="accounting-head",
            password="password-for-tests",
            role="kadiv_akuntansi",
        )
        self.finance_head = SystemUser.objects.create_user(
            username="finance-head",
            password="password-for-tests",
            role="kadiv_keuangan",
        )
        self.risk_head = SystemUser.objects.create_user(
            username="risk-head",
            password="password-for-tests",
            role="kadiv_risiko",
        )
        self.spi_observer = SystemUser.objects.create_user(
            username="spi-observer",
            password="password-for-tests",
            role="kadiv_spi",
        )
        self.disposisi = self.make_disposisi()

    def make_disposisi(self):
        return Disposisi.objects.create(
            tanggal_surat_diterima=date(2026, 7, 17),
            tanggal_surat=date(2026, 7, 16),
            nomor_surat="001/TEST",
            pengirim="Pengirim",
            lampiran="1",
            tujuan="DIR",
            tembusan="-",
            perihal="Test",
            tujuan_disposisi="Direktur",
            dokumen_surat_masuk=SimpleUploadedFile(
                "surat.pdf", b"%PDF-1.4 test", content_type="application/pdf"
            ),
        )

    def test_delete_rejects_get(self):
        self.client.force_login(self.editor)

        response = self.client.get(
            reverse("disposisi:hapusdisposisi", args=[self.disposisi.pk])
        )

        self.assertEqual(response.status_code, 405)
        self.assertTrue(Disposisi.objects.filter(pk=self.disposisi.pk).exists())

    def test_spi_can_monitor_all_disposisi_but_cannot_modify_them(self):
        self.client.force_login(self.spi_observer)
        list_url = reverse("disposisi:disposisi")
        detail_url = reverse(
            "disposisi:detaildisposisi",
            args=[self.disposisi.pk],
        )

        list_response = self.client.get(list_url)
        self.assertEqual(list_response.status_code, 200)
        self.assertContains(list_response, self.disposisi.nomor_surat)
        self.assertNotContains(
            list_response,
            reverse("disposisi:tambahdisposisi"),
        )

        detail_response = self.client.get(detail_url)
        self.assertEqual(detail_response.status_code, 200)
        self.assertContains(detail_response, self.disposisi.perihal)
        self.assertNotContains(
            detail_response,
            reverse("disposisi:editdisposisi", args=[self.disposisi.pk]),
        )

        protected_requests = (
            self.client.get(reverse("disposisi:tambahdisposisi")),
            self.client.get(
                reverse("disposisi:editdisposisi", args=[self.disposisi.pk])
            ),
            self.client.post(
                reverse("disposisi:hapusdisposisi", args=[self.disposisi.pk])
            ),
            self.client.get(
                reverse("disposisi:uploaddisposisi", args=[self.disposisi.pk])
            ),
        )
        for response in protected_requests:
            with self.subTest(path=response.request["PATH_INFO"]):
                self.assertEqual(response.status_code, 403)

        self.assertTrue(Disposisi.objects.filter(pk=self.disposisi.pk).exists())

    def test_imported_undated_tugas_kuasa_is_visible_with_source_link(self):
        imported = Disposisi.objects.bulk_create([Disposisi(
            document_type='surat_tugas_kuasa',
            tanggal_surat_diterima=None,
            tanggal_surat=None,
            nomor_agenda='113',
            nomor_surat='113',
            pengirim='Sekretariat',
            perihal='Surat tugas contoh',
            tujuan='',
            status_pengajuan='ARSIP',
            dokumen_surat_masuk='',
            source_document_url='https://drive.google.com/open?id=example',
            is_legacy_import=True,
            legacy_data={'sheet': 'Surat TugasKuasa', 'row': 2, 'values': {'Jenis Surat': 'Surat Tugas'}},
        )])[0]
        self.client.force_login(self.editor)
        listing = self.client.get(reverse('homepage:surattugaskuasa'))
        self.assertEqual(listing.status_code, 200)
        self.assertContains(listing, 'Surat tugas contoh')
        detail = self.client.get(reverse('disposisi:detaildisposisi', args=[imported.pk]))
        self.assertContains(detail, 'Buka dokumen')
        self.assertContains(detail, 'Tersedia melalui link')
        self.assertContains(detail, 'Surat Tugas')
        self.assertNotContains(detail, 'Lanjutkan')
        archive = self.client.get(reverse('disposisi:export_archive') + '?document_type=surat_tugas_kuasa')
        self.assertEqual(archive.status_code, 200)

    def test_editor_can_edit_and_delete_one_imported_record(self):
        imported = Disposisi.objects.bulk_create([Disposisi(
            document_type='surat_masuk',
            tanggal_surat_diterima=None,
            tanggal_surat=None,
            nomor_agenda='001/SM/I/2026',
            nomor_surat='EXCEL/001',
            pengirim='Pengirim asli',
            perihal='Perihal asli',
            tujuan='',
            status_pengajuan='ARSIP',
            dokumen_surat_masuk='',
            source_document_url='https://drive.google.com/open?id=old',
            is_legacy_import=True,
            legacy_data={'sheet': 'Surat Masuk', 'row': 2, 'values': {'Pengirim': 'Pengirim asli'}},
        )])[0]
        edit_url = reverse('disposisi:editdisposisi', args=[imported.pk])
        delete_url = reverse('disposisi:hapusdisposisi', args=[imported.pk])

        self.client.force_login(self.spi_observer)
        self.assertEqual(self.client.get(edit_url).status_code, 403)
        self.assertEqual(self.client.post(delete_url).status_code, 403)

        self.client.force_login(self.editor)
        editor = self.client.get(edit_url)
        self.assertContains(editor, 'Edit data arsip')
        self.assertContains(editor, 'Link Dokumen')
        self.assertContains(editor, delete_url)
        edit_payload = {
            'tanggal_surat_diterima': '',
            'tanggal_surat': '',
            'id_agenda': '001',
            'nomor_agenda': '001/SM/I/2026',
            'nomor_surat': 'EXCEL/001',
            'pengirim': 'Pengirim diperbarui',
            'lampiran': '',
            'tujuan': '',
            'tembusan': '',
            'perihal': 'Perihal diperbarui',
            'tujuan_disposisi': '',
            'source_document_url': 'https://drive.google.com/open?id=new',
            'source_cover_url': '',
            'disposisi_text': 'Tindak lanjut terbaru.',
        }
        self.assertEqual(self.client.post(edit_url, edit_payload).status_code, 302)
        imported.refresh_from_db()
        self.assertTrue(imported.is_legacy_import)
        self.assertEqual(imported.status_pengajuan, 'ARSIP')
        self.assertIsNone(imported.tanggal_surat_diterima)
        self.assertEqual(imported.pengirim, 'Pengirim diperbarui')
        self.assertEqual(imported.source_document_url, 'https://drive.google.com/open?id=new')
        self.assertIn('Tindak lanjut terbaru.', imported.isi_disposisi)
        self.assertEqual(imported.legacy_data['values']['Pengirim'], 'Pengirim asli')

        updated_pdf = SimpleUploadedFile(
            'updated.pdf', b'%PDF-1.4\n%%EOF', content_type='application/pdf',
        )
        self.assertEqual(self.client.post(edit_url, {
            **edit_payload,
            'dokumen_surat_masuk': updated_pdf,
        }).status_code, 302)
        imported.refresh_from_db()
        self.assertTrue(imported.dokumen_surat_masuk)

        detail = self.client.get(reverse('disposisi:detaildisposisi', args=[imported.pk]))
        self.assertContains(detail, edit_url)
        self.assertContains(detail, 'Pengirim diperbarui')
        self.assertContains(detail, reverse('disposisi:preview_document', args=[imported.pk, 'surat-masuk']))
        self.assertEqual(self.client.post(delete_url).status_code, 302)
        self.assertFalse(Disposisi.objects.filter(pk=imported.pk).exists())
        self.assertTrue(Disposisi.objects.filter(pk=self.disposisi.pk).exists())

    def test_delete_excel_imports_respects_scope_and_preserves_manual_records(self):
        imported = Disposisi.objects.bulk_create([
            Disposisi(document_type='surat_masuk', tanggal_surat_diterima=date(2026, 1, 2),
                      tanggal_surat=date(2026, 1, 2), nomor_surat='EXCEL/SM',
                      pengirim='Pengirim', perihal='Impor surat masuk', tujuan='DIR',
                      status_pengajuan='ARSIP', is_legacy_import=True,
                      dokumen_surat_masuk=''),
            Disposisi(document_type='nota_dinas', tanggal_surat_diterima=date(2026, 1, 3),
                      tanggal_surat=date(2026, 1, 3), nomor_surat='EXCEL/ND',
                      pengirim='Pengirim', perihal='Impor nota dinas', tujuan='DIR',
                      status_pengajuan='ARSIP', is_legacy_import=True,
                      dokumen_surat_masuk=''),
        ])
        url = reverse('disposisi:delete_excel_imports')
        payload = {'document_type': 'surat_masuk', 'scope': 'current', 'confirmation': 'HAPUS'}

        self.client.force_login(self.spi_observer)
        self.assertNotContains(self.client.get(reverse('disposisi:disposisi')), 'Hapus Data Excel')
        self.assertEqual(self.client.post(url, payload).status_code, 403)
        self.client.force_login(self.editor)
        self.assertContains(self.client.get(reverse('disposisi:disposisi')), 'Hapus Data Excel')
        self.assertEqual(self.client.get(url).status_code, 405)
        self.client.post(url, {**payload, 'confirmation': 'no'})
        self.assertEqual(Disposisi.objects.count(), 3)

        self.assertEqual(self.client.post(url, payload).status_code, 302)
        self.assertFalse(Disposisi.objects.filter(pk=imported[0].pk).exists())
        self.assertTrue(Disposisi.objects.filter(pk=imported[1].pk).exists())
        self.assertTrue(Disposisi.objects.filter(pk=self.disposisi.pk).exists())

        self.assertEqual(self.client.post(url, {**payload, 'scope': 'all'}).status_code, 302)
        self.assertFalse(Disposisi.objects.filter(is_legacy_import=True).exists())
        self.assertTrue(Disposisi.objects.filter(pk=self.disposisi.pk).exists())

    def test_create_redirects_to_new_disposisi_detail(self):
        self.client.force_login(self.editor)
        create_page = self.client.get(reverse('disposisi:tambahdisposisi'))
        for choice in ('biasa', 'penting', 'rahasia'):
            self.assertContains(create_page, f'value="{choice}"')

        response = self.client.post(
            reverse("disposisi:tambahdisposisi"),
            {
                "tanggal_surat_diterima": "2026-07-18",
                "tanggal_surat": "2026-07-17",
                "nomor_surat": "002/TEST",
                "klasifikasi": "rahasia",
                "pengirim": "Pengirim Baru",
                "lampiran": "1",
                "tujuan": "DIR",
                "tembusan": "-",
                "perihal": "Surat masuk baru",
                "dokumen_surat_masuk": SimpleUploadedFile(
                    "surat-baru.pdf",
                    b"%PDF-1.4 test",
                    content_type="application/pdf",
                ),
            },
        )

        created = Disposisi.objects.get(nomor_surat="002/TEST")
        self.assertEqual(created.klasifikasi, 'rahasia')
        self.assertRedirects(
            response,
            reverse("disposisi:detaildisposisi", args=[created.pk]),
        )
        preview = self.client.get(reverse('disposisi:previewdisposisi', args=[created.pk]))
        self.assertContains(preview, '<div class="label">No Surat</div>', html=True)
        self.assertContains(preview, '<div class="value">Rahasia</div>', html=True)
        self.assertNotContains(preview, '>Lainnya')
        pdf_response = self.client.get(reverse('disposisi:disposisi_pdf', args=[created.pk]))
        pdf_text = '\n'.join(
            page.extract_text() for page in PdfReader(BytesIO(pdf_response.content)).pages
        )
        self.assertIn('Rahasia', pdf_text)

    def test_create_rejects_unknown_classification(self):
        self.client.force_login(self.editor)
        response = self.client.post(reverse('disposisi:tambahdisposisi'), {
            'tanggal_surat_diterima': '2026-07-18',
            'tanggal_surat': '2026-07-17',
            'nomor_surat': 'INVALID-CLASS',
            'klasifikasi': 'tinggi',
            'pengirim': 'Pengirim', 'lampiran': '1', 'tujuan': 'DIR',
            'tembusan': '-', 'perihal': 'Uji klasifikasi',
            'dokumen_surat_masuk': SimpleUploadedFile(
                'surat.pdf', b'%PDF-1.4 test', content_type='application/pdf',
            ),
        })
        self.assertEqual(response.status_code, 200)
        self.assertIn('klasifikasi', response.context['form'].errors)
        self.assertFalse(Disposisi.objects.filter(nomor_surat='INVALID-CLASS').exists())

    def test_incoming_and_outgoing_can_upload_letter_after_creation(self):
        self.client.force_login(self.editor)
        for document_type in ('surat_masuk', 'surat_keluar'):
            with self.subTest(document_type=document_type):
                create_page = self.client.get(
                    reverse('disposisi:tambahdisposisi'),
                    {'document_type': document_type},
                )
                self.assertContains(create_page, 'Dokumen dapat diunggah sekarang atau selama proses berlangsung.')
                response = self.client.post(reverse('disposisi:tambahdisposisi'), {
                    'document_type': document_type,
                    'tanggal_surat_diterima': '2026-07-18',
                    'tanggal_surat': '2026-07-17',
                    'nomor_surat': 'NO-FILE-LETTER',
                    'klasifikasi': 'biasa',
                    'pengirim': 'Pengirim', 'lampiran': '1',
                    'tujuan': 'DIR', 'tembusan': '-',
                    'perihal': f'No file {document_type}',
                })
                self.assertEqual(response.status_code, 302)
                document = Disposisi.objects.get(document_type=document_type, perihal=f'No file {document_type}')
                self.assertFalse(document.dokumen_surat_masuk)
                upload_url = reverse('disposisi:upload_letter_document', args=[document.pk])
                detail = self.client.get(reverse('disposisi:detaildisposisi', args=[document.pk]))
                self.assertContains(detail, 'Upload Dokumen')
                self.assertContains(detail, 'Belum diunggah')
                self.assertContains(detail, upload_url)
                if document_type == 'surat_masuk':
                    self.assertContains(detail, 'id="btnPreview"')
                else:
                    self.assertNotContains(detail, 'id="btnPreview"')
                edit = self.client.get(reverse('disposisi:editdisposisi', args=[document.pk]))
                self.assertContains(edit, 'Belum ada file')

                if document_type == 'surat_masuk':
                    self.assertEqual(self.client.post(
                        reverse('disposisi:uploaddisposisi', args=[document.pk]),
                        {'metode': 'ONLINE'},
                    ).status_code, 302)
                    document.refresh_from_db()
                    self.assertEqual(document.status_pengajuan, 'DIBUAT')

                self.assertEqual(self.client.post(upload_url, {
                    'dokumen_surat_masuk': SimpleUploadedFile(
                        'bad.txt', b'not a document', content_type='text/plain',
                    ),
                }).status_code, 302)
                document.refresh_from_db()
                self.assertFalse(document.dokumen_surat_masuk)

                self.client.force_login(self.spi_observer)
                self.assertEqual(self.client.post(upload_url, {
                    'dokumen_surat_masuk': SimpleUploadedFile(
                        'unauthorized.pdf', b'%PDF-1.4 test', content_type='application/pdf',
                    ),
                }).status_code, 403)
                self.client.force_login(self.editor)

                writer = PdfWriter()
                writer.add_blank_page(width=595, height=842)
                content = BytesIO()
                writer.write(content)
                self.assertEqual(self.client.post(upload_url, {
                    'dokumen_surat_masuk': SimpleUploadedFile(
                        'later.pdf', content.getvalue(), content_type='application/pdf',
                    ),
                }).status_code, 302)
                document.refresh_from_db()
                self.assertTrue(document.dokumen_surat_masuk)
                if document_type == 'surat_masuk':
                    self.assertEqual(self.client.post(
                        reverse('disposisi:uploaddisposisi', args=[document.pk]),
                        {'metode': 'ONLINE'},
                    ).status_code, 302)
                    document.refresh_from_db()
                self.assertEqual(
                    document.status_pengajuan,
                    'DIAJUKAN' if document_type == 'surat_masuk' else 'SELESAI',
                )
                detail = self.client.get(reverse('disposisi:detaildisposisi', args=[document.pk]))
                self.assertContains(detail, 'Sudah diunggah')
                if document_type == 'surat_masuk':
                    self.assertContains(detail, reverse('disposisi:combined_director_document', args=[document.pk]))
                else:
                    self.assertContains(detail, reverse('disposisi:preview_document', args=[document.pk, 'surat-masuk']))

    def test_online_letter_cover_keeps_its_paper_color(self):
        self.client.force_login(self.editor)
        for document_type, expected_color in (('surat_masuk', '#fff9c4'), ('nota_dinas', '#d9f0d2')):
            with self.subTest(document_type=document_type):
                document = self.make_disposisi()
                document.document_type = document_type
                document.tipe_disposisi = 'ONLINE'
                document.status_pengajuan = 'DIAJUKAN'
                document.save(update_fields=['document_type', 'tipe_disposisi', 'status_pengajuan'])
                preview = self.client.get(reverse('disposisi:previewdisposisi', args=[document.pk]))
                self.assertContains(preview, f'background-color: {expected_color}')
                self.assertContains(preview, f'background-color: {expected_color} !important;')
                self.assertContains(preview, 'margin: 0 auto !important;')
                self.assertIn(
                    f'@page {{ size: A4 portrait; margin: 0; background: {expected_color}; }}',
                    render_to_string('disposisi_pdf.html', {'disposisi': document}),
                )
                pdf = self.client.get(reverse('disposisi:disposisi_pdf', args=[document.pk]))
                self.assertEqual(pdf.status_code, 200)
                self.assertEqual(len(PdfReader(BytesIO(pdf.content)).pages), 1)

    def test_offline_letter_cover_prints_white(self):
        self.client.force_login(self.editor)
        for document_type in ('surat_masuk', 'nota_dinas'):
            with self.subTest(document_type=document_type):
                document = self.make_disposisi()
                document.document_type = document_type
                document.tipe_disposisi = 'OFFLINE'
                document.save(update_fields=['document_type', 'tipe_disposisi'])
                self.assertEqual(document.print_paper_color, '#ffffff')
                preview = self.client.get(reverse('disposisi:previewdisposisi', args=[document.pk]))
                self.assertContains(preview, 'background-color: #ffffff !important;')
                self.assertContains(preview, 'margin: 0 auto !important;')
                self.assertIn(
                    '@page { size: A4 portrait; margin: 0; background: #ffffff; }',
                    render_to_string('disposisi_pdf.html', {'disposisi': document}),
                )
                pdf = self.client.get(reverse('disposisi:disposisi_pdf', args=[document.pk]))
                self.assertEqual(pdf.status_code, 200)

    def test_empty_classification_is_blank_on_letter_cover(self):
        note = self.make_disposisi()
        note.document_type = 'nota_dinas'
        note.nomor_surat = ''
        note.save(update_fields=['document_type', 'nomor_surat'])
        self.client.force_login(self.editor)

        for document in (self.disposisi, note):
            with self.subTest(document_type=document.document_type):
                self.assertEqual(document.klasifikasi, '')
                preview = self.client.get(reverse('disposisi:previewdisposisi', args=[document.pk]))
                self.assertContains(
                    preview,
                    '<div class="label">Klasifikasi</div>'
                    '<div class="colon" aria-hidden="true"></div>'
                    '<div class="value"></div>',
                    html=True,
                )
                pdf = self.client.get(reverse('disposisi:disposisi_pdf', args=[document.pk]))
                self.assertEqual(pdf.status_code, 200)
                pdf_text = ' '.join(
                    (page.extract_text() or '') for page in PdfReader(BytesIO(pdf.content)).pages
                )
                self.assertIn('Klasifikasi', pdf_text)
                self.assertNotIn('Klasifikasi -', ' '.join(pdf_text.split()))

    def test_nota_dinas_and_surat_keluar_have_separate_archive_records(self):
        self.client.force_login(self.editor)
        document_types = (
            ('nota_dinas', 'Nota Dinas', 'homepage:notadinas', '#d9f0d2'),
            ('surat_keluar', 'Surat Keluar', 'homepage:suratkeluar', '#ffffff'),
        )
        for document_type, label, route, paper_color in document_types:
            with self.subTest(document_type=document_type):
                list_url = reverse(route)
                empty_list = self.client.get(list_url)
                self.assertEqual(empty_list.status_code, 200)
                self.assertContains(empty_list, label)
                self.assertNotContains(empty_list, self.disposisi.nomor_surat)
                create_page = self.client.get(
                    reverse('disposisi:tambahdisposisi'),
                    {'document_type': document_type},
                )
                self.assertContains(create_page, f'Tambah {label}')
                if document_type == 'surat_keluar':
                    self.assertNotContains(create_page, 'Tanggal Surat Diterima')
                    self.assertNotContains(create_page, '<label for="tujuan">')
                    self.assertNotContains(create_page, 'name="nomor_surat"')
                    self.assertContains(create_page, 'Kepada Yth.')
                    self.assertContains(create_page, 'Pembuat Surat')
                    self.assertContains(create_page, 'Pengirim Surat')
                number = f'{document_type}/2026'
                created = self.client.post(reverse('disposisi:tambahdisposisi'), {
                    'document_type': document_type,
                    'tanggal_surat_diterima': '2026-07-17',
                    'tanggal_surat': '2026-07-16',
                    'nomor_surat': number,
                    'pengirim': 'Pengirim',
                    'lampiran': '1',
                    'tujuan': 'DIR',
                    'tembusan': '-',
                    'perihal': label,
                    'klasifikasi': 'penting' if document_type == 'surat_keluar' else '',
                    'petunjuk_no_surat_lain': 'Rujukan 123' if document_type == 'surat_keluar' else '',
                    'keterangan': 'Terkirim' if document_type == 'surat_keluar' else '',
                    'dokumen_surat_masuk': SimpleUploadedFile(
                        f'{document_type}.pdf', b'%PDF-1.4 test',
                        content_type='application/pdf',
                    ),
                })
                document = Disposisi.objects.get(document_type=document_type, perihal=label)
                self.assertRedirects(
                    created,
                    reverse('disposisi:detaildisposisi', args=[document.pk]),
                )
                self.assertEqual(document.document_type, document_type)
                if document_type == 'surat_keluar':
                    self.assertEqual(document.status_pengajuan, 'SELESAI')
                    self.assertEqual(document.tipe_disposisi, 'BELUM')
                    self.assertIsNone(document.tanggal_surat_diterima)
                    self.assertEqual(document.tujuan, '')
                    self.assertEqual(document.petunjuk_no_surat_lain, 'Rujukan 123')
                    self.assertEqual(document.keterangan, 'Terkirim')
                    self.assertEqual(document.nomor_surat, '1')
                self.assertEqual(
                    document.id_agenda,
                    '001' if document_type == 'nota_dinas' else '1',
                )
                self.assertIn(f'/{label}/', document.dokumen_surat_masuk.name)
                self.assertContains(self.client.get(list_url), f'data-href="{created.url}"')
                self.assertNotContains(self.client.get(reverse('disposisi:disposisi')), f'data-href="{created.url}"')
                detail = self.client.get(
                    reverse('disposisi:detaildisposisi', args=[document.pk]),
                )
                self.assertContains(detail, f'Detail {label}')
                self.assertContains(detail, list_url)
                if document_type == 'surat_keluar':
                    self.assertNotContains(detail, 'Dibagikan Kepada')
                    self.assertNotContains(detail, 'Tanggal Surat Diterima')
                    self.assertContains(detail, 'Rujukan 123')
                preview = self.client.get(
                    reverse('disposisi:previewdisposisi', args=[document.pk]),
                )
                if document_type == 'surat_keluar':
                    self.assertRedirects(
                        preview, reverse('disposisi:preview_document', args=[document.pk, 'surat-masuk']),
                    )
                    edit_page = self.client.get(reverse('disposisi:editdisposisi', args=[document.pk]))
                    self.assertNotContains(edit_page, 'Tanggal Surat Diterima')
                    self.assertNotContains(edit_page, '<select name="tujuan"')
                    self.assertNotContains(edit_page, 'name="nomor_surat"')
                    edited = self.client.post(reverse('disposisi:editdisposisi', args=[document.pk]), {
                        'tanggal_surat': '2026-07-16', 'nomor_surat': number,
                        'klasifikasi': 'rahasia', 'pengirim': 'Penerima Baru',
                        'lampiran': '1', 'tembusan': '-', 'perihal': label,
                        'petunjuk_no_surat_lain': 'Rujukan 456', 'keterangan': 'Diperbarui',
                    })
                    self.assertEqual(edited.status_code, 302)
                    document.refresh_from_db()
                    self.assertEqual(document.status_pengajuan, 'SELESAI')
                    self.assertEqual(document.tujuan, '')
                    self.assertEqual(document.pengirim, 'Penerima Baru')
                    self.assertEqual(document.keterangan, 'Diperbarui')
                    self.assertEqual(document.nomor_surat, '1')
                else:
                    self.assertContains(preview, f'background-color: {paper_color}')
                archive = self.client.get(
                    reverse('disposisi:export_archive'),
                    {'document_type': document_type},
                )
                self.assertEqual(archive.status_code, 200)
                with ZipFile(BytesIO(archive.content)) as zip_file:
                    names = zip_file.namelist()
                    excel_name = f'{label}/Daftar-{label.replace(" ", "-")}.xlsx'
                    worksheet = load_workbook(BytesIO(zip_file.read(excel_name)), read_only=True).active
                    headers = [cell.value for cell in worksheet[4]]
                    if document_type == 'nota_dinas':
                        self.assertNotIn('Nomor Surat', headers)
                    else:
                        self.assertIn('Nomor Surat', headers)
                self.assertIn(
                    f'{label}/Daftar-{label.replace(" ", "-")}.xlsx', names,
                )
                self.assertTrue(all(name.startswith(f'{label}/') for name in names))

        self.assertEqual(self.disposisi.id_agenda, '001')
        self.assertEqual(Disposisi.objects.count(), 3)

    def test_create_assigns_only_the_new_agenda_number(self):
        original_agenda = self.disposisi.nomor_agenda

        created = Disposisi.objects.create(
            tanggal_surat_diterima=date(2026, 7, 18),
            tanggal_surat=date(2026, 7, 18),
            nomor_surat="AGENDA/NEW",
            pengirim="Pengirim Baru",
            lampiran="-",
            tujuan="DIR",
            tembusan="-",
            perihal="Uji nomor agenda baru",
            tujuan_disposisi="Direktur",
        )

        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.nomor_agenda, original_agenda)
        self.assertEqual(created.id_agenda, "002")
        self.assertEqual(created.nomor_agenda, "002/SM/VII/2026")

    def test_letter_dashboards_sort_agenda_base_and_suffix_as_integers(self):
        self.client.force_login(self.editor)
        for document_type, route in (
            ('surat_keluar', 'homepage:suratkeluar'),
            ('surat_tugas_kuasa', 'homepage:surattugaskuasa'),
        ):
            with self.subTest(document_type=document_type):
                Disposisi.objects.bulk_create([
                    Disposisi(document_type=document_type, nomor_agenda=number, perihal='Urutan agenda')
                    for number in ('10', '1.10', '3', '1.1', '1', '1.2', '2', 'Lama')
                ])
                url = reverse(route)
                result = self.client.get(url)
                ascending = ['1', '1.1', '1.2', '1.10', '2', '3', '10']
                self.assertEqual([row.nomor_agenda for row in result.context['page_obj']], ascending + ['Lama'])
                self.assertContains(result, 'data-sort="na"')
                self.assertContains(result, 'Pembuat Surat')
                self.assertContains(result, 'Pengirim Surat')
                descending = self.client.get(url, {'sort': 'na', 'order': 'desc'})
                self.assertEqual([row.nomor_agenda for row in descending.context['page_obj']], list(reversed(ascending)) + ['Lama'])

    def test_outgoing_letter_number_uses_date_group_and_subnumbers(self):
        self.client.force_login(self.editor)
        created = []
        for index, letter_date in enumerate(('2026-07-14', '2026-07-15', '2026-07-16', '2026-07-16', '2026-07-16')):
            response = self.client.post(reverse('disposisi:tambahdisposisi'), {
                'document_type': 'surat_keluar',
                'tanggal_surat': letter_date,
                'nomor_surat': 'MANUAL-IGNORED',
                'pengirim': 'Penerima',
                'lampiran': '-', 'tembusan': '-', 'perihal': f'Outgoing {index}',
                'dokumen_surat_masuk': SimpleUploadedFile(
                    f'outgoing-{index}.pdf', b'%PDF-1.4 test', content_type='application/pdf',
                ),
            })
            self.assertEqual(response.status_code, 302)
            created.append(Disposisi.objects.get(document_type='surat_keluar', perihal=f'Outgoing {index}'))
        self.assertEqual([row.nomor_surat for row in created], ['1', '2', '3', '3.1', '3.2'])
        self.assertEqual([row.nomor_agenda for row in created], ['1', '2', '3', '3.1', '3.2'])
        self.assertTrue(all(row.nomor_surat == row.id_agenda for row in created))
        self.assertTrue(all(row.status_pengajuan == 'SELESAI' for row in created))

        response = self.client.post(reverse('disposisi:editdisposisi', args=[created[1].pk]), {
            'tanggal_surat': '2026-07-16', 'nomor_surat': 'MANUAL-IGNORED',
            'pengirim': 'Penerima', 'lampiran': '-', 'tembusan': '-',
            'perihal': 'Outgoing 1',
        })
        self.assertEqual(response.status_code, 302)
        created[1].refresh_from_db()
        self.assertEqual(created[1].nomor_surat, '3.3')
        self.assertEqual(created[1].nomor_agenda, '3.3')
        self.assertEqual(created[1].status_pengajuan, 'SELESAI')

    def test_outgoing_and_assignment_letters_can_be_signed_and_received(self):
        create_url = reverse('disposisi:tambahdisposisi')
        original_pdf = BytesIO()
        writer = PdfWriter()
        writer.add_blank_page(width=595, height=842)
        second_page = writer.add_blank_page(width=595, height=842)
        second_page.rotate(90)
        writer.write(original_pdf)
        for document_type, signer, director, other_director in (
            ('surat_keluar', 'DIR', self.director, self.main_director),
            ('surat_tugas_kuasa', 'DIRUT', self.main_director, self.director),
        ):
            with self.subTest(document_type=document_type):
                self.client.force_login(self.editor)
                page = self.client.get(create_url, {'document_type': document_type})
                self.assertContains(page, 'Tidak perlu tanda tangan')
                data = {
                    'document_type': document_type, 'signature_destination': signer,
                    'tanggal_surat': '2026-07-18', 'pengirim': 'Pengirim',
                    'lampiran': '1', 'tembusan': '-', 'kepada': 'Penerima',
                    'jenis_surat': 'tugas', 'perihal': f'Tanda tangan {document_type}',
                }
                if document_type == 'surat_tugas_kuasa':
                    data['dokumen_surat_masuk'] = SimpleUploadedFile(
                        'asli.pdf', original_pdf.getvalue(), content_type='application/pdf',
                    )
                response = self.client.post(create_url, data)
                letter = Disposisi.objects.get(perihal=data['perihal'])
                detail_url = reverse('disposisi:detaildisposisi', args=[letter.pk])
                self.assertRedirects(response, detail_url)
                self.assertEqual(letter.status_pengajuan, 'DIBUAT')
                request_url = reverse('disposisi:request_letter_signature', args=[letter.pk])
                return_url = reverse('disposisi:return_signed_letter', args=[letter.pk])
                receive_url = reverse('disposisi:receive_signed_letter', args=[letter.pk])
                if document_type == 'surat_keluar':
                    self.assertRedirects(self.client.post(request_url), detail_url)
                    letter.refresh_from_db()
                    self.assertEqual(letter.status_pengajuan, 'DIBUAT')
                    self.client.post(reverse('disposisi:upload_letter_document', args=[letter.pk]), {
                        'dokumen_surat_masuk': SimpleUploadedFile(
                            'asli.pdf', original_pdf.getvalue(), content_type='application/pdf',
                        ),
                    })
                    letter.refresh_from_db()
                original_name = letter.dokumen_surat_masuk.name
                self.assertContains(self.client.get(detail_url), request_url)
                self.assertRedirects(self.client.post(request_url), detail_url)
                self.assertTrue(inbox_disposisi_for_user(director).filter(pk=letter.pk).exists())
                self.assertFalse(inbox_disposisi_for_user(other_director).filter(pk=letter.pk).exists())
                self.assertEqual(self.client.post(receive_url).status_code, 403)
                self.client.force_login(other_director)
                self.assertEqual(self.client.get(detail_url).status_code, 404)
                self.assertEqual(self.client.post(return_url).status_code, 403)

                self.client.force_login(director)
                self.assertContains(self.client.get(detail_url), return_url)
                self.assertContains(self.client.get(return_url), 'Pilih halaman')
                preview_url = reverse('disposisi:letter_signature_page', args=[letter.pk, 2])
                preview = self.client.get(preview_url)
                self.assertEqual(preview['Content-Type'], 'image/png')
                self.assertTrue(preview.content.startswith(b'\x89PNG'))
                self.assertContains(self.client.post(return_url), 'Pilih halaman')
                letter.refresh_from_db()
                self.assertEqual(letter.status_pengajuan, 'TUNGGU_TTD')
                self.assertRedirects(self.client.post(return_url, {
                    'page': 2, 'strokes': json.dumps([[[0.2, 0.4], [0.4, 0.6]]]),
                }), detail_url)
                self.assertFalse(inbox_disposisi_for_user(director).filter(pk=letter.pk).exists())
                self.assertTrue(inbox_disposisi_for_user(self.editor).filter(pk=letter.pk).exists())
                self.assertEqual(self.client.post(receive_url).status_code, 403)

                self.client.force_login(self.editor)
                self.assertContains(self.client.get(detail_url), receive_url)
                self.assertRedirects(self.client.post(receive_url), detail_url)
                letter.refresh_from_db()
                self.assertEqual(letter.status_pengajuan, 'SELESAI')
                self.assertEqual(letter.dokumen_surat_masuk.name, original_name)
                self.assertFalse(inbox_disposisi_for_user(self.editor).filter(pk=letter.pk).exists())
                download_url = reverse('disposisi:download_document', args=[letter.pk, 'surat-bertanda-tangan'])
                signed = PdfReader(BytesIO(b''.join(self.client.get(download_url).streaming_content)))
                self.assertEqual(len(signed.pages), 2)
                self.assertIsNone(signed.pages[0].get_contents())
                self.assertEqual(float(signed.pages[1].mediabox.width), 842)
                content = signed.pages[1].get_contents().get_data()
                self.assertIn(b'168.4 357 m', content)
                self.assertIn(b'336.8 238 l', content)
                archive = self.client.get(reverse('disposisi:export_archive'), {'document_type': document_type})
                with ZipFile(BytesIO(archive.content)) as files:
                    self.assertTrue(any(name.endswith('/Surat-Bertanda-Tangan.pdf') for name in files.namelist()))
                    self.assertFalse(any(name.endswith('/Baju-Surat.pdf') for name in files.namelist()))

    def test_surat_tugas_kuasa_is_completed_archive_with_automatic_number(self):
        self.client.force_login(self.editor)
        create_url = reverse('disposisi:tambahdisposisi')
        create_page = self.client.get(create_url, {'document_type': 'surat_tugas_kuasa'})
        self.assertEqual(create_page.status_code, 200)
        for field in ('tanggal_surat_diterima', 'nomor_surat', 'lampiran', 'tujuan', 'tembusan'):
            self.assertNotContains(create_page, f'name="{field}"')
        for field in ('tanggal_surat', 'pengirim', 'kepada', 'jenis_surat', 'perihal', 'keterangan', 'dokumen_surat_masuk'):
            self.assertContains(create_page, f'name="{field}"')
        for label in ('Surat Tugas', 'Surat Kuasa', 'Surat Pernyataan'):
            self.assertContains(create_page, label)

        documents = []
        for index, (letter_date, kind) in enumerate((
            ('2026-07-16', 'tugas'), ('2026-07-17', 'kuasa'),
            ('2026-07-18', 'pernyataan'), ('2026-07-18', 'tugas'),
        )):
            response = self.client.post(create_url, {
                'document_type': 'surat_tugas_kuasa',
                'tanggal_surat': letter_date,
                'nomor_surat': 'MANUAL-IGNORED',
                'pengirim': f'Dari {index}', 'kepada': f'Kepada {index}',
                'jenis_surat': kind, 'perihal': f'Perihal {index}',
                'petunjuk_no_surat_lain': f'Pembuat {index}',
                'keterangan': f'Keterangan {index}',
                'dokumen_surat_masuk': SimpleUploadedFile(
                    f'tugas-{index}.pdf', b'%PDF-1.4 test', content_type='application/pdf',
                ),
            })
            self.assertEqual(response.status_code, 302)
            documents.append(Disposisi.objects.get(document_type='surat_tugas_kuasa', perihal=f'Perihal {index}'))
        self.assertEqual([row.nomor_surat for row in documents], ['1', '2', '3', '3.1'])
        self.assertEqual([row.nomor_agenda for row in documents], ['1', '2', '3', '3.1'])
        self.assertTrue(all(row.status_pengajuan == 'SELESAI' for row in documents))
        self.assertTrue(all(row.tanggal_surat_diterima is None and row.tujuan == '' for row in documents))
        self.assertTrue(all(row.lampiran == '' and row.tembusan == '' for row in documents))

        document = documents[2]
        detail = self.client.get(reverse('disposisi:detaildisposisi', args=[document.pk]))
        self.assertContains(detail, 'Surat Pernyataan')
        self.assertContains(detail, 'Kepada 2')
        self.assertContains(detail, 'Keterangan 2')
        self.assertNotContains(detail, 'Dibagikan Kepada')
        self.assertContains(detail, 'Pembuat 2')
        preview = self.client.get(reverse('disposisi:previewdisposisi', args=[document.pk]))
        self.assertRedirects(preview, reverse('disposisi:preview_document', args=[document.pk, 'surat-masuk']))
        listing = self.client.get(reverse('homepage:surattugaskuasa'))
        self.assertContains(listing, 'Keterangan 2')
        self.assertNotContains(listing, 'Tanggal Surat Diterima')
        archive = self.client.get(reverse('disposisi:export_archive'), {'document_type': 'surat_tugas_kuasa'})
        self.assertEqual(archive.status_code, 200)
        with ZipFile(BytesIO(archive.content)) as zip_file:
            workbook_path = 'Surat Tugas-Kuasa/Daftar-Surat-Tugas-Kuasa.xlsx'
            headers = [cell.value for cell in load_workbook(BytesIO(zip_file.read(workbook_path)), read_only=True).active[4]]
            for header in ('No Surat', 'Dari', 'Kepada', 'Jenis Surat', 'Pembuat Surat', 'Pengirim Surat'):
                self.assertIn(header, headers)
            self.assertNotIn('Baju Surat', headers)
            self.assertFalse(any('Baju-Surat' in path for path in zip_file.namelist()))
            self.assertNotIn('Tanggal Diterima', headers)

        edit_url = reverse('disposisi:editdisposisi', args=[document.pk])
        edit_page = self.client.get(edit_url)
        self.assertNotContains(edit_page, 'name="nomor_surat"')
        edited = self.client.post(edit_url, {
            'tanggal_surat': '2026-07-17', 'pengirim': 'Dari Baru',
            'kepada': 'Kepada Baru', 'jenis_surat': 'kuasa',
            'perihal': 'Perihal 2', 'keterangan': 'Keterangan Baru',
        })
        self.assertEqual(edited.status_code, 302)
        document.refresh_from_db()
        self.assertEqual(document.nomor_surat, '2.1')
        self.assertEqual(document.status_pengajuan, 'SELESAI')
        self.assertEqual(document.kepada, 'Kepada Baru')

    def test_agenda_creation_and_refresh_skip_imported_numbers(self):
        Disposisi.objects.bulk_create([Disposisi(
            document_type='surat_masuk',
            tanggal_surat_diterima=date(2026, 7, 18),
            tanggal_surat=date(2026, 7, 18),
            nomor_agenda='002/SM/VII/2026',
            nomor_surat='IMPORTED',
            pengirim='Pengirim impor',
            perihal='Arsip',
            tujuan='DIR',
            status_pengajuan='ARSIP',
            is_legacy_import=True,
        )])
        first = Disposisi.objects.create(
            tanggal_surat_diterima=date(2026, 7, 18),
            tanggal_surat=date(2026, 7, 18),
            nomor_surat='NEW-1', pengirim='Pengirim', lampiran='-',
            tujuan='DIR', tembusan='-', perihal='Baru',
            tujuan_disposisi='Direktur',
        )
        second = Disposisi.objects.create(
            tanggal_surat_diterima=date(2026, 7, 18),
            tanggal_surat=date(2026, 7, 18),
            nomor_surat='NEW-2', pengirim='Pengirim', lampiran='-',
            tujuan='DIR', tembusan='-', perihal='Baru',
            tujuan_disposisi='Direktur',
        )
        self.assertEqual(first.nomor_agenda, '003/SM/VII/2026')
        self.assertEqual(second.nomor_agenda, '003.1/SM/VII/2026')
        Disposisi.refresh_agenda_numbers(document_type='surat_masuk')
        first.refresh_from_db()
        second.refresh_from_db()
        self.assertEqual(first.nomor_agenda, '003/SM/VII/2026')
        self.assertEqual(second.nomor_agenda, '003.1/SM/VII/2026')

    def test_archive_state_detects_same_count_edit(self):
        from scripts.import_secretariat_2026 import archive_state

        before = archive_state()
        Disposisi.objects.filter(pk=self.disposisi.pk).update(pengirim='Changed')
        self.assertNotEqual(archive_state(), before)

    def test_import_rejects_stale_state_before_deleting_records(self):
        from scripts.import_secretariat_2026 import archive_state, main

        workbook = Workbook()
        workbook.active.title = 'Surat Masuk'
        for name in ('Nota Dinas', 'Surat Keluar', 'Surat TugasKuasa'):
            workbook.create_sheet(name)
        for sheet in workbook:
            sheet.append(['Tanggal'])
        with tempfile.NamedTemporaryFile(suffix='.xlsx') as source:
            workbook.save(source.name)
            source.seek(0)
            workbook_digest = hashlib.sha256(source.read()).hexdigest()
            previous_state = archive_state()
            existing = Disposisi.objects.count()
            Disposisi.objects.filter(pk=self.disposisi.pk).update(pengirim='Changed')
            with patch('sys.argv', [
                'import_secretariat_2026.py', source.name, '--apply',
                '--expected-sha256', workbook_digest,
                '--expected-existing', str(existing),
                '--expected-state', previous_state,
            ]):
                with self.assertRaisesRegex(SystemExit, 'Archive changed since dry run'):
                    main()
        self.assertEqual(Disposisi.objects.count(), existing)
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.pengirim, 'Changed')

    def test_nota_dinas_uses_nd_agenda_format(self):
        note = Disposisi.objects.create(
            document_type='nota_dinas',
            tanggal_surat_diterima=date(2026, 7, 18),
            tanggal_surat=date(2026, 7, 18),
            nomor_surat='ND/NEW',
            pengirim='Pengirim',
            lampiran='-',
            tujuan='DIR',
            tembusan='-',
            perihal='Nota dinas baru',
            tujuan_disposisi='Direktur',
        )
        self.assertEqual(note.id_agenda, '001')
        self.assertEqual(note.nomor_agenda, '001/ND/VII/2026')
        old_code = ImportedArchiveForm({'nomor_agenda': '001/SM/VII/2026'}, instance=note)
        self.assertIn('nomor_agenda', old_code.errors)
        correct_code = ImportedArchiveForm({'nomor_agenda': '001/ND/VII/2026'}, instance=note)
        self.assertNotIn('nomor_agenda', correct_code.errors)

    def test_nota_dinas_does_not_use_nomor_surat(self):
        self.client.force_login(self.editor)
        create_url = reverse('disposisi:tambahdisposisi') + '?document_type=nota_dinas'
        create_page = self.client.get(create_url)
        self.assertNotContains(create_page, 'name="nomor_surat"')
        self.assertContains(create_page, 'name="klasifikasi"')
        response = self.client.post(reverse('disposisi:tambahdisposisi'), {
            'document_type': 'nota_dinas',
            'tanggal_surat_diterima': '2026-07-18',
            'tanggal_surat': '2026-07-18',
            'pengirim': 'Pengirim Nota',
            'lampiran': '-',
            'klasifikasi': 'penting',
            'tujuan': 'DIR',
            'tembusan': '-',
            'perihal': 'Nota tanpa nomor surat',
            'dokumen_surat_masuk': SimpleUploadedFile(
                'nota.pdf', b'%PDF-1.4 test', content_type='application/pdf',
            ),
        })
        self.assertEqual(response.status_code, 302)
        note = Disposisi.objects.get(document_type='nota_dinas')
        self.assertEqual(note.nomor_surat, '')
        self.assertEqual(note.klasifikasi, 'penting')
        self.assertEqual(note.nomor_agenda, '001/ND/VII/2026')
        self.assertNotIn('nomor_surat', ImportedArchiveForm(instance=note).fields)
        self.assertIn('klasifikasi', ImportedArchiveForm(instance=note).fields)
        self.assertNotContains(self.client.get(reverse('homepage:notadinas')), 'Nomor Surat')
        detail = self.client.get(reverse('disposisi:detaildisposisi', args=[note.pk]))
        self.assertNotContains(detail, 'Nomor Surat')
        self.assertContains(detail, 'Penting')
        edit = self.client.get(reverse('disposisi:editdisposisi', args=[note.pk]))
        self.assertNotContains(edit, 'name="nomor_surat"')
        self.assertContains(edit, 'name="klasifikasi"')
        self.assertEqual(self.client.post(
            reverse('disposisi:editdisposisi', args=[note.pk]),
            {
                'tanggal_surat_diterima': '2026-07-18',
                'tanggal_surat': '2026-07-18',
                'klasifikasi': 'rahasia',
                'pengirim': 'Pengirim Nota',
                'lampiran': '-',
                'tujuan': 'DIR',
                'tembusan': '-',
                'perihal': 'Nota tanpa nomor surat',
            },
        ).status_code, 302)
        note.refresh_from_db()
        self.assertEqual(note.klasifikasi, 'rahasia')
        preview = self.client.get(reverse('disposisi:previewdisposisi', args=[note.pk]))
        for label in (b'Lampiran', b'Klasifikasi', b'Perihal', b'Diteruskan Kepada'):
            self.assertIn(label, preview.content)
        self.assertLess(preview.content.index(b'<div class="label">Lampiran</div>'),
                        preview.content.index(b'<div class="label">Klasifikasi</div>'))
        self.assertLess(preview.content.index(b'<div class="label">Perihal</div>'),
                        preview.content.index(b'<div class="tujuan-label">Diteruskan Kepada</div>'))
        self.assertContains(preview, 'perihal-nota')
        pdf = self.client.get(reverse('disposisi:disposisi_pdf', args=[note.pk]))
        self.assertEqual(pdf.status_code, 200)
        pdf_text = '\n'.join(page.extract_text() for page in PdfReader(BytesIO(pdf.content)).pages)
        self.assertIn('Klasifikasi Rahasia', ' '.join(pdf_text.split()))

    def test_all_add_document_forms_show_the_new_sections(self):
        self.client.force_login(self.editor)
        for document_type, label in Disposisi.DOCUMENT_TYPE_CHOICES:
            with self.subTest(document_type=document_type):
                response = self.client.get(
                    reverse('disposisi:tambahdisposisi'),
                    {'document_type': document_type},
                )
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, f'Tambah {label}')
                self.assertContains(response, 'Tanggal dan identitas surat')
                self.assertContains(response, 'Rincian surat')
                self.assertContains(response, f'Dokumen {label}')
                self.assertContains(response, 'class="create-actions"')
                self.assertContains(response, 'name="dokumen_surat_masuk"')

    def test_editor_can_refresh_all_agenda_numbers(self):
        backdated = Disposisi.objects.create(
            tanggal_surat_diterima=date(2026, 7, 16),
            tanggal_surat=date(2026, 7, 16),
            nomor_surat="AGENDA/BACKDATED",
            pengirim="Pengirim Lama",
            lampiran="-",
            tujuan="DIR",
            tembusan="-",
            perihal="Surat bertanggal mundur",
            tujuan_disposisi="Direktur",
        )
        self.assertEqual(backdated.nomor_agenda, "002/SM/VII/2026")

        self.client.force_login(self.editor)
        response = self.client.post(
            reverse("disposisi:refresh_agenda_numbers"),
        )

        self.assertRedirects(response, reverse("disposisi:disposisi"))
        backdated.refresh_from_db()
        self.disposisi.refresh_from_db()
        self.assertEqual(backdated.nomor_agenda, "001/SM/VII/2026")
        self.assertEqual(self.disposisi.nomor_agenda, "002/SM/VII/2026")
        self.assertTrue(
            ActivityLog.objects.filter(
                actor=self.editor,
                action="REFRESH_AGENDA",
            ).exists()
        )

    def test_non_editor_cannot_refresh_agenda_numbers(self):
        self.client.force_login(self.viewer)

        response = self.client.post(
            reverse("disposisi:refresh_agenda_numbers"),
        )

        self.assertEqual(response.status_code, 403)

    def test_agenda_refresh_ajax_waits_for_completed_result(self):
        self.client.force_login(self.editor)

        response = self.client.post(
            reverse("disposisi:refresh_agenda_numbers"),
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            HTTP_ACCEPT="application/json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])
        self.assertIn("message", response.json())
        self.assertIn("updated_records", response.json())

    def test_create_warns_when_required_fields_are_missing(self):
        self.client.force_login(self.editor)

        response = self.client.post(
            reverse("disposisi:tambahdisposisi"),
            {},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Data belum lengkap atau belum valid")
        for message in (
            "Tanggal surat diterima wajib diisi.",
            "Nomor surat wajib diisi.",
            "Pengirim wajib diisi.",
            "Perihal wajib diisi.",
            "Dokumen surat masuk wajib diunggah.",
        ):
            with self.subTest(message=message):
                self.assertContains(response, message)

    def test_create_missing_file_reminder_preserves_entered_values(self):
        self.client.force_login(self.editor)

        response = self.client.post(
            reverse("disposisi:tambahdisposisi"),
            {
                "tanggal_surat_diterima": "2026-07-18",
                "tanggal_surat": "2026-07-17",
                "nomor_surat": "003/REMINDER",
                "pengirim": "Pengirim Pengingat",
                "lampiran": "1",
                "tujuan": "DIR",
                "tembusan": "-",
                "perihal": "Uji pengingat dokumen",
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Dokumen surat masuk wajib diunggah.")
        self.assertContains(response, 'value="003/REMINDER"')
        self.assertContains(response, "Uji pengingat dokumen")
        self.assertContains(response, 'id="formReminder"')
        self.assertContains(response, "Mohon isi atau unggah")
        self.assertFalse(
            Disposisi.objects.filter(nomor_surat="003/REMINDER").exists()
        )

    def test_non_editor_cannot_delete(self):
        self.client.force_login(self.viewer)

        response = self.client.post(
            reverse("disposisi:hapusdisposisi", args=[self.disposisi.pk])
        )

        self.assertEqual(response.status_code, 403)
        self.assertTrue(Disposisi.objects.filter(pk=self.disposisi.pk).exists())

    def test_editor_can_delete_with_post(self):
        self.client.force_login(self.editor)

        response = self.client.post(
            reverse("disposisi:hapusdisposisi", args=[self.disposisi.pk])
        )

        self.assertRedirects(response, reverse("disposisi:disposisi"))
        self.assertFalse(Disposisi.objects.filter(pk=self.disposisi.pk).exists())

    def test_editor_can_edit_replace_files_and_delete_completed_documents(self):
        note = self.make_disposisi()
        note.document_type = 'nota_dinas'
        note.nomor_surat = ''
        note.save(update_fields=['document_type', 'nomor_surat'])
        self.client.force_login(self.editor)
        draft_edit = self.client.get(reverse('disposisi:editdisposisi', args=[note.pk]))
        draft_delete_url = reverse('disposisi:hapusdisposisi', args=[note.pk])
        self.assertContains(draft_edit, draft_delete_url, count=1)
        self.assertLess(
            draft_edit.content.index(b'>Kembali</a>'),
            draft_edit.content.index(draft_delete_url.encode()),
        )

        for disposisi in (self.disposisi, note):
            with self.subTest(document_type=disposisi.document_type):
                disposisi.tipe_disposisi = 'OFFLINE'
                disposisi.status_pengajuan = 'SELESAI'
                disposisi.isi_disposisi = '<p>Isi final.</p>'
                disposisi.offline_other_recipient = 'Penerima Lain'
                disposisi.deadline = date(2026, 8, 1)
                disposisi.dokumen_disposisi = SimpleUploadedFile(
                    'completed.pdf', b'%PDF-1.4 completed', content_type='application/pdf',
                )
                disposisi.save()
                disposisi.shared_recipients.create(role='kadiv_akuntansi')
                detail_url = reverse('disposisi:detaildisposisi', args=[disposisi.pk])
                edit_url = reverse('disposisi:editdisposisi', args=[disposisi.pk])
                delete_url = reverse('disposisi:hapusdisposisi', args=[disposisi.pk])

                detail = self.client.get(detail_url)
                self.assertContains(detail, edit_url)
                edit_page = self.client.get(edit_url)
                if disposisi.document_type == 'surat_masuk':
                    self.assertContains(edit_page, 'mengembalikan disposisi ke status Dibuat')
                    self.assertContains(edit_page, 'Kembalikan disposisi ke status Dibuat dan hapus progres sebelumnya?')
                else:
                    self.assertContains(edit_page, 'tanpa mengubah status')
                self.assertContains(edit_page, 'id="fileDisposisiInput"')
                self.assertContains(edit_page, delete_url, count=1)
                self.assertLess(
                    edit_page.content.index(b'>Kembali</a>'),
                    edit_page.content.index(delete_url.encode()),
                )
                if disposisi.document_type == 'surat_masuk':
                    self.assertNotContains(detail, delete_url)
                else:
                    self.assertContains(detail, delete_url)

                data = {
                    'tanggal_surat_diterima': '2026-07-17',
                    'tanggal_surat': '2026-07-16',
                    'pengirim': 'Pengirim diperbarui',
                    'lampiran': '1',
                    'tujuan': 'DIR',
                    'tembusan': '-',
                    'perihal': 'Perihal diperbarui',
                    'dokumen_surat_masuk': SimpleUploadedFile(
                        'replacement-letter.pdf', b'%PDF-1.4 new letter',
                        content_type='application/pdf',
                    ),
                    'dokumen_disposisi': SimpleUploadedFile(
                        'replacement-disposition.pdf', b'%PDF-1.4 new disposition',
                        content_type='application/pdf',
                    ),
                }
                if disposisi.document_type == 'surat_masuk':
                    data['nomor_surat'] = disposisi.nomor_surat
                self.assertRedirects(self.client.post(edit_url, data), detail_url)
                disposisi.refresh_from_db()
                self.assertEqual(disposisi.pengirim, 'Pengirim diperbarui')
                with disposisi.dokumen_surat_masuk.open('rb') as letter:
                    self.assertEqual(letter.read(), b'%PDF-1.4 new letter')
                if disposisi.document_type == 'surat_masuk':
                    self.assertEqual(disposisi.status_pengajuan, 'DIBUAT')
                    self.assertEqual(disposisi.tipe_disposisi, 'BELUM')
                    self.assertEqual(disposisi.isi_disposisi, '')
                    self.assertFalse(disposisi.dokumen_disposisi)
                    self.assertIsNone(disposisi.deadline)
                    self.assertEqual(disposisi.offline_other_recipient, '')
                    self.assertFalse(disposisi.shared_recipients.exists())
                else:
                    self.assertEqual(disposisi.status_pengajuan, 'SELESAI')
                    self.assertEqual(disposisi.tipe_disposisi, 'OFFLINE')
                    self.assertEqual(disposisi.isi_disposisi, '<p>Isi final.</p>')
                    with disposisi.dokumen_disposisi.open('rb') as disposition_file:
                        self.assertEqual(disposition_file.read(), b'%PDF-1.4 new disposition')
                    self.assertTrue(disposisi.shared_recipients.filter(role='kadiv_akuntansi').exists())

                self.assertEqual(self.client.post(delete_url).status_code, 302)
                self.assertFalse(Disposisi.objects.filter(pk=disposisi.pk).exists())

    def test_upload_rejects_disallowed_file(self):
        self.client.force_login(self.editor)
        uploaded = SimpleUploadedFile(
            "payload.exe", b"not an image", content_type="application/octet-stream"
        )

        response = self.client.post(
            reverse("disposisi:uploadoffline", args=[self.disposisi.pk]),
            {
                "dokumen_disposisi": uploaded,
                "recipients": ["kadiv_akuntansi"],
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Format file tidak diizinkan")
        self.disposisi.refresh_from_db()
        self.assertFalse(self.disposisi.dokumen_disposisi)

    def test_upload_rejects_spoofed_image_content(self):
        self.client.force_login(self.editor)
        uploaded = SimpleUploadedFile(
            "fake.jpg",
            b"<html><script>alert(1)</script></html>",
            content_type="image/jpeg",
        )

        response = self.client.post(
            reverse("disposisi:uploadoffline", args=[self.disposisi.pk]),
            {
                "dokumen_disposisi": uploaded,
                "recipients": ["kadiv_akuntansi"],
            },
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Isi file gambar tidak valid")

    def test_non_editor_cannot_upload(self):
        self.client.force_login(self.viewer)
        uploaded = SimpleUploadedFile(
            "disposisi.pdf", b"%PDF-1.4 test", content_type="application/pdf"
        )

        response = self.client.post(
            reverse("disposisi:uploadoffline", args=[self.disposisi.pk]),
            {"dokumen_disposisi": uploaded},
        )

        self.assertEqual(response.status_code, 403)

    def test_editor_detail_renders_tidy_created_action_toolbar(self):
        self.client.force_login(self.editor)

        response = self.client.get(
            reverse("disposisi:detaildisposisi", args=[self.disposisi.pk])
        )

        for label in (
            "Kembali",
            "History",
            "Edit",
            "Preview",
            "Lanjutkan",
            "Metode Disposisi",
            "Belum Dipilih",
        ):
            with self.subTest(label=label):
                self.assertContains(response, label)
        self.assertContains(response, "Sudah diunggah")
        self.assertContains(response, 'class="detail-action-bar"')
        self.assertContains(response, 'id="detailActionMenu"')
        self.assertContains(response, '<summary class="detail-button">Lainnya</summary>', html=True)
        self.assertContains(response, 'class="detail-workflow-actions"')
        self.assertContains(response, 'aria-current="step">Dibuat')

    def test_legal_division_role_uses_plt_label(self):
        label = 'Plt. Ketua Divisi Legal dan Umum / Sekretaris Perusahaan'
        self.assertEqual(
            dict(Disposisi.SHARE_ROLE_CHOICES)['kadiv_legal_umum'], label,
        )
        self.assertEqual(
            SystemUser(role='kadiv_legal_umum').get_role_display(),
            label,
        )
        self.client.force_login(self.editor)
        preview = self.client.get(reverse('disposisi:previewdisposisi', args=[self.disposisi.pk]))
        self.assertContains(preview, label)

    def test_detail_shows_offline_processing_method(self):
        self.disposisi.tipe_disposisi = "OFFLINE"
        self.disposisi.save(update_fields=["tipe_disposisi"])
        self.client.force_login(self.editor)

        response = self.client.get(
            reverse("disposisi:detaildisposisi", args=[self.disposisi.pk])
        )

        self.assertContains(response, "Metode Disposisi")
        self.assertContains(response, "Offline")

    def test_history_uses_full_name_and_readable_username_fallback(self):
        self.director.first_name = "Direktur"
        self.director.last_name = "Utama"
        self.director.save(update_fields=["first_name", "last_name"])
        DisposisiLog.objects.create(
            disposisi=self.disposisi,
            user_log=self.director,
            action_log="SETUJUI_DISPOSISI",
        )
        DisposisiLog.objects.create(
            disposisi=self.disposisi,
            user_log=self.main_director,
            action_log="AJUKAN_DISPOSISI",
        )
        self.client.force_login(self.editor)

        response = self.client.get(
            reverse("disposisi:detaildisposisi", args=[self.disposisi.pk])
        )

        self.assertContains(response, "Direktur Utama")
        self.assertContains(response, "Main Director")
        self.assertNotContains(response, ">director<")
        self.assertNotContains(response, ">main-director<")

    def test_forwarded_to_document_list_omits_wirajatim_kso(self):
        self.client.force_login(self.editor)
        preview_response = self.client.get(
            reverse("disposisi:previewdisposisi", args=[self.disposisi.pk])
        )

        self.assertContains(
            preview_response,
            '<span class="checkbox-text">Direktur</span>',
        )
        self.assertNotContains(preview_response, "Wirajatim KSO")

        self.submit_online()
        self.client.force_login(self.director)
        online_response = self.client.get(
            reverse("disposisi:isionline", args=[self.disposisi.pk])
        )
        self.assertNotContains(online_response, "Wirajatim KSO")

    def submit_online(self, roles=None):
        self.client.force_login(self.editor)
        return self.client.post(
            reverse("disposisi:uploaddisposisi", args=[self.disposisi.pk]),
            {"metode": "ONLINE"},
        )

    def upload_offline(self, roles=None, user=None):
        self.client.force_login(user or self.editor)
        uploaded = SimpleUploadedFile(
            "disposisi.pdf",
            b"%PDF-1.4 offline test",
            content_type="application/pdf",
        )
        return self.client.post(
            reverse("disposisi:uploadoffline", args=[self.disposisi.pk]),
            {
                "dokumen_disposisi": uploaded,
                "recipients": roles or ["kadiv_akuntansi"],
            },
        )

    def test_offline_flow_reviews_baju_surat_before_upload(self):
        self.client.force_login(self.editor)

        page_response = self.client.get(
            reverse("disposisi:uploaddisposisi", args=[self.disposisi.pk])
        )

        offline_url = reverse(
            "disposisi:uploadoffline",
            args=[self.disposisi.pk],
        )
        review_url = reverse(
            "disposisi:reviewoffline",
            args=[self.disposisi.pk],
        )
        self.assertContains(page_response, review_url)
        self.assertContains(page_response, "Tinjau Baju Surat")
        self.assertNotContains(page_response, "Bagikan Kepada")

        review_response = self.client.get(review_url)
        self.assertContains(review_response, 'Tinjau Baju Surat')
        self.assertContains(review_response, 'background-color: #fff9c4')
        self.assertContains(review_response, 'id="printDisposition"')
        self.assertContains(
            review_response,
            reverse('disposisi:disposisi_pdf', args=[self.disposisi.pk]),
        )
        self.assertContains(review_response, offline_url)
        self.assertNotContains(review_response, 'Bagikan Kepada')
        self.assertRedirects(
            self.client.post(
                reverse('disposisi:uploaddisposisi', args=[self.disposisi.pk]),
                {'metode': 'OFFLINE'},
            ),
            review_url,
        )

        offline_response = self.client.get(offline_url)
        self.assertContains(offline_response, "Upload Disposisi Offline")
        self.assertContains(offline_response, "Bagikan Kepada")
        self.assertContains(offline_response, 'Nomor agenda:')
        self.assertNotContains(offline_response, self.disposisi.perihal)
        self.assertContains(offline_response, "Kepala Divisi Keuangan")
        self.assertContains(offline_response, 'value="wirajatim_kso"')
        self.assertContains(offline_response, 'value="all_kadiv"')
        self.assertContains(offline_response, 'value="other"')
        self.assertContains(offline_response, "Plt. Ketua Divisi Legal dan Umum / Sekretaris Perusahaan")
        self.assertNotContains(offline_response, 'value="direktur"')
        self.assertNotContains(offline_response, 'value="direktur_utama"')
        self.assertNotContains(offline_response, 'value="direktur_umum"')

        missing_file = self.client.post(offline_url, {'recipients': ['kadiv_akuntansi']})
        self.assertContains(missing_file, 'File disposisi offline wajib diunggah.')
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.status_pengajuan, 'DIBUAT')

        self.client.force_login(self.viewer)
        self.assertEqual(self.client.get(review_url).status_code, 403)

    def test_offline_can_be_shared_to_kso(self):
        response = self.upload_offline(["wirajatim_kso"])

        self.assertEqual(response.status_code, 302)
        self.assertTrue(self.disposisi.shared_recipients.filter(role='wirajatim_kso').exists())

    def test_offline_cannot_be_shared_to_directors(self):
        for role in ('direktur_utama', 'direktur_umum'):
            with self.subTest(role=role):
                response = self.upload_offline([role])
                self.assertEqual(response.status_code, 200)
                self.assertFalse(self.disposisi.shared_recipients.exists())

    def test_offline_other_recipient_requires_a_name(self):
        response = self.upload_offline(['other'])

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Tulis penerima lainnya.')
        self.assertFalse(self.disposisi.shared_recipients.exists())

    def test_offline_all_kadiv_expands_to_each_division_head(self):
        response = self.upload_offline(['all_kadiv'])

        self.assertEqual(response.status_code, 302)
        self.assertSetEqual(
            set(self.disposisi.shared_recipients.values_list('role', flat=True)),
            Disposisi.ALL_KADIV_ROLES,
        )
        preview = self.client.get(reverse('disposisi:previewdisposisi', args=[self.disposisi.pk]))
        self.assertContains(preview, '<div class="checkbox">✓</div><span class="checkbox-text">All Kadiv</span>', html=True)

    def test_offline_custom_recipient_is_saved_for_sharing_but_cover_stays_blank(self):
        self.client.force_login(self.editor)
        review_url = reverse('disposisi:reviewoffline', args=[self.disposisi.pk])
        self.assertEqual(self.client.post(review_url, {'other_recipient': 'Bagian Pengadaan'}).status_code, 405)
        self.disposisi.refresh_from_db()
        self.assertFalse(self.disposisi.offline_other_recipient)
        review = self.client.get(review_url)
        self.assertNotContains(review, 'Simpan Penerima Lainnya')
        self.assertNotContains(review, 'otherRecipientInput')
        self.assertContains(review, '............')
        self.assertContains(review, 'All Kadiv')
        self.assertContains(review, 'KSO')
        self.assertContains(review, 'Lampiran')
        self.assertContains(review, 'Perihal')
        self.assertTrue(review.content.index(b'Lampiran') < review.content.index(b'Perihal'))
        response = self.client.post(
            reverse('disposisi:uploadoffline', args=[self.disposisi.pk]),
            {
                'dokumen_disposisi': SimpleUploadedFile(
                    'offline.pdf', b'%PDF-1.4 offline test', content_type='application/pdf',
                ),
                'recipients': ['other'],
                'other_recipient': 'Bagian Pengadaan',
            },
        )
        self.assertEqual(response.status_code, 302)
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.offline_other_recipient, 'Bagian Pengadaan')
        self.assertFalse(self.disposisi.shared_recipients.exists())
        detail = self.client.get(reverse('disposisi:detaildisposisi', args=[self.disposisi.pk]))
        self.assertContains(detail, 'Bagian Pengadaan')
        pdf_response = self.client.get(
            reverse('disposisi:disposisi_pdf', args=[self.disposisi.pk])
        )
        self.assertEqual(pdf_response.status_code, 200)
        pdf = PdfReader(BytesIO(pdf_response.content))
        self.assertEqual(len(pdf.pages), 1)
        pdf_text = '\n'.join(page.extract_text() for page in pdf.pages)
        self.assertNotIn('Bagian Pengadaan', pdf_text)
        self.assertIn('............', pdf_text)
        self.assertIn('All Kadiv', ' '.join(pdf_text.split()))
        self.assertIn('KSO', pdf_text)
        self.assertLess(pdf_text.index('Lampiran'), pdf_text.index('Perihal'))

    def test_offline_upload_with_recipients_requires_follow_up(self):
        response = self.upload_offline(
            ["kadiv_akuntansi", "kadiv_keuangan"]
        )

        self.assertRedirects(
            response,
            reverse("disposisi:detaildisposisi", args=[self.disposisi.pk]),
        )
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.tipe_disposisi, "OFFLINE")
        self.assertEqual(self.disposisi.status_pengajuan, "DIBAGIKAN")
        self.assertSetEqual(
            set(self.disposisi.shared_recipients.values_list("role", flat=True)),
            {"kadiv_akuntansi", "kadiv_keuangan"},
        )

        detail_response = self.client.get(
            reverse("disposisi:detaildisposisi", args=[self.disposisi.pk])
        )
        preview_response = self.client.get(
            reverse("disposisi:previewdisposisi", args=[self.disposisi.pk])
        )
        self.assertNotContains(detail_response, 'id="openShareModal"')
        self.assertNotContains(
            detail_response,
            reverse('disposisi:preview_uploaded_disposisi', args=[self.disposisi.pk]),
        )
        self.assertContains(detail_response, "Kepala Divisi Akuntansi")
        self.assertContains(detail_response, "Kepala Divisi Keuangan")
        self.assertContains(preview_response, '<div class="checkbox">✓</div>', count=2, html=True)
        self.assertContains(
            preview_response,
            '<div class="checkbox">✓</div><span class="checkbox-text">Kepala Divisi Keuangan</span>',
            html=True,
        )
        self.assertTrue(
            self.disposisi.logs.filter(action_log="BAGI_DISPOSISI").exists()
        )
        self.assertFalse(self.disposisi.logs.filter(action_log="SELESAI").exists())
        expected_emails = list(SystemUser.objects.filter(
            is_active=True,
            role__in=["kadiv_akuntansi", "kadiv_keuangan"],
        ).exclude(email="").values_list("email", flat=True))
        self.assertCountEqual([message.to[0] for message in mail.outbox], expected_emails)

    def test_uploaded_disposition_opens_preview_before_download(self):
        self.upload_offline()
        self.disposisi.refresh_from_db()
        self.client.force_login(self.editor)

        preview_url = reverse(
            "disposisi:preview_uploaded_disposisi",
            args=[self.disposisi.pk],
        )
        view_url = reverse(
            "disposisi:view_uploaded_disposisi",
            args=[self.disposisi.pk],
        )
        download_url = reverse(
            "disposisi:download_uploaded_disposisi",
            args=[self.disposisi.pk],
        )
        detail_response = self.client.get(
            reverse("disposisi:detaildisposisi", args=[self.disposisi.pk])
        )
        preview_response = self.client.get(preview_url)
        inline_response = self.client.get(view_url)
        download_response = self.client.get(download_url)

        self.assertContains(detail_response, preview_url)
        self.assertNotContains(
            detail_response,
            self.disposisi.dokumen_disposisi.url,
        )
        self.assertContains(preview_response, view_url)
        self.assertContains(preview_response, download_url)
        self.assertContains(preview_response, "Download")
        self.assertEqual(inline_response.status_code, 200)
        self.assertIn(
            "inline",
            inline_response["Content-Disposition"],
        )
        self.assertEqual(download_response.status_code, 200)
        self.assertIn(
            "attachment",
            download_response["Content-Disposition"],
        )

    def test_admin_role_cannot_upload_offline_disposition(self):
        response = self.upload_offline(["kadiv_aset"], user=self.admin)

        self.assertEqual(response.status_code, 403)
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.status_pengajuan, "DIBUAT")
        self.assertFalse(
            self.disposisi.shared_recipients.filter(role="kadiv_aset").exists()
        )

    def approve_online(self, roles=None):
        self.submit_online(roles)
        self.client.force_login(self.director)
        return self.client.post(
            reverse("disposisi:isionline", args=[self.disposisi.pk]),
            {"isi_disposisi": "<p>Mohon ditindaklanjuti.</p>"},
        )

    def share_online(self, roles):
        self.approve_online()
        self.client.force_login(self.editor)
        return self.client.post(
            reverse("disposisi:shareonline", args=[self.disposisi.pk]),
            {"recipients": roles},
        )

    def test_editor_can_submit_online_request(self):
        self.disposisi.isi_disposisi = "<p>Isi lama.</p>"
        self.disposisi.save(update_fields=["isi_disposisi"])
        response = self.submit_online()

        self.assertRedirects(
            response,
            reverse("disposisi:detaildisposisi", args=[self.disposisi.pk]),
        )
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.tipe_disposisi, "ONLINE")
        self.assertEqual(self.disposisi.status_pengajuan, "DIAJUKAN")
        self.assertEqual(self.disposisi.isi_disposisi, "")
        self.assertTrue(
            self.disposisi.logs.filter(action_log="AJUKAN_DISPOSISI").exists()
        )
        self.assertTrue(
            ActivityLog.objects.filter(
                actor=self.editor,
                category="DISPOSISI",
                action="AJUKAN_DISPOSISI",
                target_id=str(self.disposisi.pk),
            ).exists()
        )

        detail_response = self.client.get(
            reverse("disposisi:detaildisposisi", args=[self.disposisi.pk])
        )
        self.assertContains(detail_response, "Metode Disposisi")
        self.assertContains(detail_response, "Online")

    def test_nota_dinas_requires_upload_before_online_submission(self):
        Disposisi.objects.filter(pk=self.disposisi.pk).update(
            document_type='nota_dinas', dokumen_surat_masuk=None,
        )
        self.client.force_login(self.editor)
        method_url = reverse('disposisi:uploaddisposisi', args=[self.disposisi.pk])
        detail_url = reverse('disposisi:detaildisposisi', args=[self.disposisi.pk])
        self.assertNotContains(self.client.get(detail_url), 'sebelum mengajukan disposisi online')
        self.assertContains(self.client.get(method_url), 'disabled aria-describedby="online-upload-reminder"')
        response = self.submit_online()
        self.assertRedirects(response, method_url)
        self.assertContains(self.client.get(response.url), 'Unggah dokumen Nota Dinas')
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.status_pengajuan, 'DIBUAT')
        self.assertFalse(self.disposisi.logs.filter(action_log='AJUKAN_DISPOSISI').exists())

        self.client.post(reverse('disposisi:upload_letter_document', args=[self.disposisi.pk]), {
            'dokumen_surat_masuk': SimpleUploadedFile(
                'nota.pdf', b'%PDF-1.4 test', content_type='application/pdf',
            ),
        })
        self.assertNotContains(self.client.get(method_url), 'online-upload-reminder')
        self.submit_online()
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.status_pengajuan, 'DIAJUKAN')

    def test_final_approval_requires_missing_uploads_to_be_completed(self):
        self.client.force_login(self.editor)
        detail_url = reverse('disposisi:detaildisposisi', args=[self.disposisi.pk])
        approval_url = reverse('disposisi:approvecomplete', args=[self.disposisi.pk])
        for document_type in ('surat_masuk', 'nota_dinas'):
            for method in ('ONLINE', 'OFFLINE'):
                with self.subTest(document_type=document_type, method=method):
                    Disposisi.objects.filter(pk=self.disposisi.pk).update(
                        document_type=document_type, tipe_disposisi=method,
                        status_pengajuan='VERIFIKASI', dokumen_surat_masuk=None,
                        dokumen_disposisi=None,
                    )
                    detail = self.client.get(detail_url)
                    self.assertContains(detail, 'sebelum menyelesaikan disposisi.')
                    self.assertNotContains(detail, approval_url)
                    self.assertRedirects(self.client.post(approval_url), detail_url)
                    self.disposisi.refresh_from_db()
                    self.assertEqual(self.disposisi.status_pengajuan, 'VERIFIKASI')

                    self.client.post(reverse('disposisi:upload_letter_document', args=[self.disposisi.pk]), {
                        'dokumen_surat_masuk': SimpleUploadedFile(
                            'surat.pdf', b'%PDF-1.4 test', content_type='application/pdf',
                        ),
                    })
                    if method == 'OFFLINE':
                        self.client.post(approval_url)
                        self.disposisi.refresh_from_db()
                        self.assertEqual(self.disposisi.status_pengajuan, 'VERIFIKASI')
                        upload_url = reverse('disposisi:upload_offline_file', args=[self.disposisi.pk])
                        self.assertContains(self.client.get(detail_url), upload_url)
                        self.client.post(upload_url, {
                            'dokumen_disposisi': SimpleUploadedFile(
                                'disposisi.pdf', b'%PDF-1.4 test', content_type='application/pdf',
                            ),
                        })
                    self.assertContains(self.client.get(detail_url), approval_url)
                    self.client.post(approval_url)
                    self.disposisi.refresh_from_db()
                    self.assertEqual(self.disposisi.status_pengajuan, 'SELESAI')

    def test_pending_disposition_for_director_only_reaches_director(self):
        self.submit_online()
        isi_url = reverse("disposisi:isionline", args=[self.disposisi.pk])
        decision_url = reverse(
            "disposisi:decisiononline",
            args=[self.disposisi.pk],
        )

        self.client.force_login(self.main_director)
        wrong_monitor = self.client.get(reverse("homepage:monitor"))
        wrong_editor = self.client.get(isi_url)
        wrong_decision = self.client.post(decision_url, {"keputusan": "TOLAK"})

        self.assertNotContains(wrong_monitor, self.disposisi.nomor_surat)
        self.assertEqual(wrong_editor.status_code, 404)
        self.assertEqual(wrong_decision.status_code, 403)

        self.client.force_login(self.director)
        correct_monitor = self.client.get(reverse("homepage:monitor"))
        dashboard_response = self.client.get(reverse("homepage:dashboard"), HTTP_HOST="archive.localhost")
        self.assertContains(correct_monitor, self.disposisi.nomor_surat)
        self.assertContains(dashboard_response, 'id="notificationBadge"')
        self.assertContains(dashboard_response, "1 tugas perlu diproses")

    def test_pending_disposition_for_main_director_only_reaches_main_director(self):
        self.disposisi.tujuan = "DIRUT"
        self.disposisi.save(update_fields=["tujuan"])
        self.submit_online()

        self.client.force_login(self.director)
        regular_monitor = self.client.get(reverse("homepage:monitor"))
        self.assertNotContains(regular_monitor, self.disposisi.nomor_surat)

        self.client.force_login(self.main_director)
        main_monitor = self.client.get(reverse("homepage:inbox"))
        editor_response = self.client.get(
            reverse("disposisi:isionline", args=[self.disposisi.pk])
        )
        self.assertContains(main_monitor, self.disposisi.nomor_surat)
        self.assertEqual(editor_response.status_code, 200)
        self.assertContains(main_monitor, "Menunggu Direktur")

    def test_direksi_destination_reaches_both_directors(self):
        self.disposisi.tujuan = "DIREKSI"
        self.disposisi.save(update_fields=["tujuan"])
        self.submit_online()

        self.client.force_login(self.main_director)
        main_monitor = self.client.get(reverse("homepage:monitor"))

        self.client.force_login(self.director)
        director_monitor = self.client.get(reverse("homepage:monitor"))

        self.client.force_login(self.viewer)
        viewer_monitor = self.client.get(reverse("homepage:monitor"))

        self.assertContains(main_monitor, self.disposisi.nomor_surat)
        self.assertContains(director_monitor, self.disposisi.nomor_surat)
        self.assertNotContains(viewer_monitor, self.disposisi.nomor_surat)
        self.assertTrue(
            self.disposisi.can_be_approved_by(self.main_director)
        )
        self.assertTrue(self.disposisi.can_be_approved_by(self.director))

    def test_secretary_can_return_dirut_content_for_revision(self):
        self.disposisi.tujuan = 'DIREKSI'
        self.disposisi.save(update_fields=['tujuan'])
        self.submit_online()
        isi_url = reverse('disposisi:isionline', args=[self.disposisi.pk])
        return_url = reverse('disposisi:returndirut', args=[self.disposisi.pk])
        signed_content = (
            '<p>Arahan yang perlu diperbaiki.</p>'
            '<svg data-signature-overlay="true" viewBox="0 0 700 200">'
            '<path d="M 20 40 L 90 70"></path></svg>'
        )

        self.client.force_login(self.main_director)
        self.assertEqual(self.client.post(isi_url, {
            'isi_disposisi': signed_content,
        }).status_code, 302)
        self.disposisi.refresh_from_db()
        self.assertIsNotNone(self.disposisi.dirut_signed_on)
        self.assertEqual(self.client.post(return_url, {'alasan': 'Perbaiki'}).status_code, 403)

        self.client.force_login(self.editor)
        self.assertContains(self.client.get(isi_url), 'Kembalikan ke Dirut')
        self.assertEqual(self.client.post(return_url, {'alasan': ''}).status_code, 302)
        self.disposisi.refresh_from_db()
        self.assertTrue(self.disposisi.isi_disposisi_dirut)
        self.assertEqual(self.client.post(return_url, {
            'alasan': 'Mohon perjelas arahan.',
        }).status_code, 302)
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.isi_disposisi_dirut, '')
        self.assertIn('Arahan yang perlu diperbaiki', self.disposisi.isi_disposisi_dirut_draft)
        self.assertIsNone(self.disposisi.dirut_signed_on)
        self.assertTrue(self.disposisi.logs.filter(action_log='KEMBALIKAN_DIRUT').exists())

        self.client.force_login(self.main_director)
        self.assertContains(self.client.get(isi_url), 'Arahan yang perlu diperbaiki')
        self.assertEqual(self.client.post(isi_url, {
            'isi_disposisi': signed_content.replace('perlu diperbaiki', 'telah diperbaiki'),
        }).status_code, 302)
        self.disposisi.refresh_from_db()
        self.assertIn('telah diperbaiki', self.disposisi.isi_disposisi_dirut)
        self.assertEqual(self.disposisi.isi_disposisi_dirut_draft, '')

    def test_director_can_choose_signature_date(self):
        self.submit_online()
        self.client.force_login(self.director)
        url = reverse('disposisi:isionline', args=[self.disposisi.pk])
        editor = self.client.get(url)
        self.assertContains(editor, 'name="signature_date"')
        self.assertNotContains(editor, 'id="openSignatureDate"')
        response = self.client.post(url, {
            'isi_disposisi': (
                '<p>Mohon ditindaklanjuti.</p>'
                '<svg data-signature-overlay="true" data-signature-layout="above-date" '
                'data-signature-width="120" data-signature-height="50" viewBox="0 0 120 50">'
                '<path d="M 5 10 L 90 40"></path></svg>'
            ),
            'signature_date': '2026-10-14',
        })
        self.assertEqual(response.status_code, 302)
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.signed_on.isoformat(), '2026-10-14')
        preview = self.client.get(reverse('disposisi:previewdisposisi', args=[self.disposisi.pk]))
        self.assertContains(preview, '14-10-2026')
        self.assertContains(preview, 'class="signature-text"')
        self.assertContains(preview, 'class="signature-above-date"')
        self.assertContains(preview, 'data-signature-layout="above-date"')
        pdf = self.client.get(reverse('disposisi:disposisi_pdf', args=[self.disposisi.pk]))
        self.assertEqual(pdf.status_code, 200)
        self.assertIn('14-10-2026', PdfReader(BytesIO(pdf.content)).pages[0].extract_text())

    def test_single_dirut_requires_secretary_review_before_sharing(self):
        self.disposisi.tujuan = 'DIRUT'
        self.disposisi.save(update_fields=['tujuan'])
        self.submit_online()
        isi_url = reverse('disposisi:isionline', args=[self.disposisi.pk])
        share_url = reverse('disposisi:shareonline', args=[self.disposisi.pk])
        return_url = reverse('disposisi:returndirut', args=[self.disposisi.pk])
        signed_content = (
            '<p>Arahan Dirut.</p>'
            '<svg data-signature-overlay="true" viewBox="0 0 700 200">'
            '<path d="M 20 40 L 90 70"></path></svg>'
        )
        self.client.force_login(self.main_director)
        self.assertEqual(self.client.post(isi_url, {
            'isi_disposisi': signed_content,
        }).status_code, 302)
        self.client.force_login(self.editor)
        self.assertContains(self.client.get(isi_url), 'Kembalikan ke Dirut')
        self.assertEqual(self.client.post(share_url, {
            'recipients': ['kadiv_akuntansi'],
        }).status_code, 403)
        self.assertEqual(self.client.post(return_url, {
            'alasan': 'Mohon diperjelas.',
        }).status_code, 302)
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.status_pengajuan, 'DIAJUKAN')
        self.client.force_login(self.main_director)
        self.assertContains(self.client.get(isi_url), 'Arahan Dirut.')
        self.assertEqual(self.client.post(isi_url, {
            'isi_disposisi': signed_content,
        }).status_code, 302)
        self.client.force_login(self.editor)
        self.assertEqual(self.client.post(
            reverse('disposisi:reviewdirut', args=[self.disposisi.pk]),
        ).status_code, 302)
        self.disposisi.refresh_from_db()
        self.assertIsNotNone(self.disposisi.dirut_reviewed_at)

    def test_direksi_online_input_is_sequential(self):
        self.disposisi.tujuan = "DIREKSI"
        self.disposisi.save(update_fields=["tujuan"])
        self.submit_online()
        isi_url = reverse("disposisi:isionline", args=[self.disposisi.pk])

        self.client.force_login(self.regular_director)
        self.assertEqual(self.client.get(isi_url).status_code, 403)
        self.assertEqual(
            self.client.post(
                reverse("disposisi:reviewdirut", args=[self.disposisi.pk])
            ).status_code,
            403,
        )
        self.assertNotContains(
            self.client.get(reverse("homepage:inbox")),
            self.disposisi.nomor_surat,
        )

        self.client.force_login(self.main_director)
        self.assertContains(
            self.client.get(reverse("homepage:inbox")),
            self.disposisi.nomor_surat,
        )
        main_editor = self.client.get(isi_url)
        self.assertEqual(
            main_editor.context['editor_content'],
            '',
        )
        self.client.post(
            isi_url,
            {"isi_disposisi": (
                '<p>Arahan pertama dari Dirut.</p>'
                '<svg data-signature-overlay="true" data-signature-layout="inline" '
                'data-signature-width="120" data-signature-height="50" '
                'data-signature-margin-left="300" data-signature-margin-top="8" '
                'data-signature-origin-x="300" data-signature-origin-y="250" '
                'viewBox="0 0 120 50">'
                '<path d="M 5 10 L 70 40"></path></svg>'
            )},
        )
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.status_pengajuan, "DIAJUKAN")
        self.assertEqual(self.disposisi.isi_disposisi, "")
        self.assertIn("Arahan pertama", self.disposisi.isi_disposisi_dirut)
        self.assertIn(
            'data-signature-layout="positioned"',
            self.disposisi.isi_disposisi_dirut,
        )
        self.assertIn(
            'style="position: absolute; width: 120px; height: 50px; '
            'left: 300px; top: 250px"',
            self.disposisi.isi_disposisi_dirut,
        )
        self.assertIsNone(self.disposisi.dirut_reviewed_at)

        # The Director remains blocked until the Secretary has inspected and
        # explicitly forwarded the Dirut instruction.
        self.client.force_login(self.regular_director)
        self.assertEqual(self.client.get(isi_url).status_code, 403)
        self.assertNotContains(
            self.client.get(reverse("homepage:inbox")),
            self.disposisi.nomor_surat,
        )

        self.client.force_login(self.editor)
        self.assertContains(
            self.client.get(reverse("homepage:inbox")),
            self.disposisi.nomor_surat,
        )
        review_page = self.client.get(isi_url)
        self.assertEqual(review_page.status_code, 200)
        self.assertTrue(review_page.context["read_only"])
        self.assertContains(review_page, "Arahan pertama dari Dirut")
        self.assertContains(review_page, "Lanjutkan ke Direktur")
        self.assertNotContains(review_page, 'id="editorToolbar"')
        review_response = self.client.post(
            reverse("disposisi:reviewdirut", args=[self.disposisi.pk])
        )
        self.assertRedirects(
            review_response,
            reverse("disposisi:detaildisposisi", args=[self.disposisi.pk]),
        )
        self.disposisi.refresh_from_db()
        self.assertIsNotNone(self.disposisi.dirut_reviewed_at)
        self.assertEqual(self.disposisi.dirut_reviewed_by, self.editor)
        self.assertTrue(
            self.disposisi.logs.filter(action_log="TINJAU_DIRUT").exists()
        )

        self.client.force_login(self.regular_director)
        self.assertContains(
            self.client.get(reverse("homepage:inbox")),
            self.disposisi.nomor_surat,
        )
        director_editor = self.client.get(isi_url)
        self.assertEqual(
            director_editor.context['editor_content'],
            '',
        )
        self.client.post(
            isi_url,
            {"isi_disposisi": (
                '<p>Tindak lanjut dari Direktur.</p>'
                '<svg data-signature-overlay="true" viewBox="0 0 700 200">'
                '<path d="M 20 40 L 90 70"></path></svg>'
            )},
        )
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.status_pengajuan, "DIISI")
        self.assertTrue(self.disposisi.direksi_input_complete)

        self.client.force_login(self.editor)
        detail_response = self.client.get(
            reverse("disposisi:detaildisposisi", args=[self.disposisi.pk])
        )
        self.assertContains(detail_response, 'id="openShareModal"')

    def test_director_recipient_suggestions_are_separate_from_secretary_choices(self):
        self.submit_online()
        self.client.force_login(self.director)

        response = self.client.get(
            reverse("disposisi:isionline", args=[self.disposisi.pk])
        )
        self.assertEqual(response.context["editor_content"], "")
        self.assertContains(response, 'name="suggested_recipients"')

        response = self.client.post(
            reverse("disposisi:isionline", args=[self.disposisi.pk]),
            {
                "isi_disposisi": (
                    "<p>Mohon ditindaklanjuti.</p>"
                    '<svg data-signature-overlay="true" '
                    'data-signature-layout="flow" '
                    'data-signature-width="180" data-signature-height="60" '
                    'viewBox="0 0 180 60">'
                    '<path d="M 5 10 L 160 45"></path></svg>'
                ),
                "suggested_recipients": [
                    "kadiv_akuntansi", "kadiv_keuangan",
                ],
            },
        )

        self.assertEqual(response.status_code, 302)
        self.disposisi.refresh_from_db()
        self.assertEqual(
            self.disposisi.suggested_recipient_roles,
            ["kadiv_akuntansi", "kadiv_keuangan"],
        )
        self.assertFalse(self.disposisi.shared_recipients.exists())
        self.assertIn('data-signature-layout="flow"', self.disposisi.isi_disposisi)

        self.client.force_login(self.editor)
        detail = self.client.get(
            reverse("disposisi:detaildisposisi", args=[self.disposisi.pk])
        )
        self.assertContains(detail, ">Saran Direksi</span>", count=2)
        self.assertEqual(detail.context["selected_recipient_roles"], [])

        read_only = self.client.get(
            reverse("disposisi:isionline", args=[self.disposisi.pk])
        )
        self.assertContains(read_only, 'class="director-suggestion"', count=2)
        self.assertFalse(read_only.context["has_final_recipient_roles"])

    def test_both_directors_get_one_combined_document_button_when_submitted(self):
        valid_letter = BytesIO()
        letter_writer = PdfWriter()
        letter_writer.add_blank_page(width=595, height=842)
        letter_writer.write(valid_letter)
        self.disposisi.dokumen_surat_masuk.save(
            "valid-letter.pdf",
            ContentFile(valid_letter.getvalue()),
            save=True,
        )
        self.disposisi.tujuan = "DIREKSI"
        self.disposisi.save(update_fields=["tujuan"])
        self.submit_online()

        combined_url = reverse(
            "disposisi:combined_director_document",
            args=[self.disposisi.pk],
        )
        preview_url = reverse(
            "disposisi:previewdisposisi",
            args=[self.disposisi.pk],
        )
        for user in (self.main_director, self.regular_director):
            with self.subTest(role=user.role):
                self.client.force_login(user)
                detail_response = self.client.get(
                    reverse(
                        "disposisi:detaildisposisi",
                        args=[self.disposisi.pk],
                    )
                )
                self.assertContains(detail_response, combined_url, count=1)
                self.assertEqual(
                    detail_response.context["combined_director_document_label"],
                    "Preview",
                )
                self.assertNotContains(detail_response, ">Dokumen Surat</a>")
                self.assertNotContains(detail_response, preview_url)

                combined_response = self.client.get(combined_url)
                self.assertEqual(combined_response.status_code, 200)
                self.assertEqual(
                    combined_response["Content-Type"],
                    "application/pdf",
                )
                self.assertIn(
                    "inline",
                    combined_response["Content-Disposition"],
                )
                merged_pdf = PdfReader(BytesIO(combined_response.content))
                self.assertGreaterEqual(len(merged_pdf.pages), 2)
                self.assertIn(
                    "LEMBAR DISPOSISI",
                    merged_pdf.pages[0].extract_text(),
                )
                self.assertNotIn(
                    "LEMBAR DISPOSISI",
                    merged_pdf.pages[-1].extract_text() or "",
                )
                self.assertEqual(combined_response["X-Frame-Options"], "DENY")
                embedded = self.client.get(combined_url, {"embedded": "1"})
                self.assertEqual(embedded.content, combined_response.content)
                self.assertEqual(embedded["X-Frame-Options"], "SAMEORIGIN")
                self.assertIn("frame-ancestors 'self'", embedded["Content-Security-Policy"])

    def test_authorized_non_director_can_open_combined_submitted_document(self):
        valid_letter = BytesIO()
        letter_writer = PdfWriter()
        letter_writer.add_blank_page(width=595, height=842)
        letter_writer.write(valid_letter)
        self.disposisi.dokumen_surat_masuk.save(
            "secretary-letter.pdf",
            ContentFile(valid_letter.getvalue()),
            save=True,
        )
        self.disposisi.tujuan = "DIREKSI"
        self.disposisi.save(update_fields=["tujuan"])
        self.submit_online()
        self.client.force_login(self.editor)

        response = self.client.get(
            reverse(
                "disposisi:combined_director_document",
                args=[self.disposisi.pk],
            )
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")

    def test_both_directors_get_one_combined_preview_after_filling_disposition(self):
        valid_letter = BytesIO()
        letter_writer = PdfWriter()
        letter_writer.add_blank_page(width=595, height=842)
        letter_writer.write(valid_letter)
        self.disposisi.dokumen_surat_masuk.save(
            "completed-letter.pdf",
            ContentFile(valid_letter.getvalue()),
            save=True,
        )
        self.disposisi.tujuan = "DIREKSI"
        self.disposisi.save(update_fields=["tujuan"])
        self.submit_online()
        self.client.force_login(self.main_director)
        fill_response = self.client.post(
            reverse("disposisi:isionline", args=[self.disposisi.pk]),
            {
                "isi_disposisi": (
                    '<p>Arahan Direktur Utama.</p>'
                    '<svg data-signature-overlay="true" viewBox="0 0 700 200">'
                    '<path d="M 10 40 L 80 70"></path></svg>'
                )
            },
        )
        self.assertEqual(fill_response.status_code, 302)
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.status_pengajuan, "DIAJUKAN")
        self.assertIn(
            "Arahan Direktur Utama",
            self.disposisi.isi_disposisi_dirut,
        )
        self.assertEqual(self.disposisi.isi_disposisi_direktur, "")

        self.client.force_login(self.editor)
        review_response = self.client.post(
            reverse("disposisi:reviewdirut", args=[self.disposisi.pk])
        )
        self.assertEqual(review_response.status_code, 302)
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.dirut_reviewed_by, self.editor)

        self.client.force_login(self.regular_director)
        director_editor = self.client.get(
            reverse("disposisi:isionline", args=[self.disposisi.pk])
        )
        self.assertContains(director_editor, "Arahan Direktur Utama")
        self.assertContains(director_editor, "Isi Disposisi Direktur")
        self.assertContains(
            director_editor,
            'aria-label="Isi disposisi Direktur Utama yang terkunci"',
        )
        editor_html = director_editor.content.decode()
        locked_start = editor_html.index(
            'aria-label="Isi disposisi Direktur Utama yang terkunci"'
        )
        locked_end = editor_html.index('</section>', locked_start)
        self.assertNotIn(
            'contenteditable="true"',
            editor_html[locked_start:locked_end],
        )
        self.assertIn('id="isiEditor"', editor_html)
        self.assertContains(
            director_editor,
            'data-signature-layout="positioned"',
        )
        fill_response = self.client.post(
            reverse("disposisi:isionline", args=[self.disposisi.pk]),
            {
                "isi_disposisi": (
                    '<p>Tindak lanjut Direktur.</p>'
                    '<svg data-signature-overlay="true" viewBox="0 0 700 200">'
                    '<path d="M 20 50 L 90 80"></path></svg>'
                )
            },
        )
        self.assertEqual(fill_response.status_code, 302)
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.status_pengajuan, "DIISI")
        self.assertIn(
            "Tindak lanjut Direktur",
            self.disposisi.isi_disposisi_direktur,
        )
        self.assertIn(
            "Arahan Direktur Utama",
            self.disposisi.isi_disposisi_dirut,
        )

        combined_url = reverse(
            "disposisi:combined_director_document",
            args=[self.disposisi.pk],
        )
        document_url = reverse(
            "disposisi:preview_document",
            args=[self.disposisi.pk, "surat-masuk"],
        )
        isi_url = reverse(
            "disposisi:isionline",
            args=[self.disposisi.pk],
        )
        disposition_preview_url = reverse(
            "disposisi:previewdisposisi",
            args=[self.disposisi.pk],
        )

        for user in (self.main_director, self.regular_director):
            with self.subTest(role=user.role):
                self.client.force_login(user)
                detail_response = self.client.get(
                    reverse(
                        "disposisi:detaildisposisi",
                        args=[self.disposisi.pk],
                    )
                )
                self.assertContains(detail_response, combined_url, count=1)
                self.assertEqual(
                    detail_response.context["combined_director_document_label"],
                    "Preview",
                )
                self.assertNotContains(detail_response, ">Dokumen Surat</a>")
                self.assertNotContains(detail_response, "Lihat Isi Disposisi")
                self.assertContains(detail_response, "Disetujui")
                self.assertNotContains(detail_response, "Disetujui Direktur")
                self.assertNotContains(detail_response, document_url)
                self.assertNotContains(detail_response, isi_url)
                self.assertNotContains(detail_response, disposition_preview_url)

                combined_response = self.client.get(combined_url)
                self.assertEqual(combined_response.status_code, 200)
                merged_pdf = PdfReader(BytesIO(combined_response.content))
                self.assertGreaterEqual(len(merged_pdf.pages), 2)
                self.assertIn(
                    "LEMBAR DISPOSISI",
                    merged_pdf.pages[0].extract_text(),
                )
                self.assertIn(
                    "Arahan Direktur Utama",
                    merged_pdf.pages[0].extract_text(),
                )
                self.assertIn(
                    "Tindak lanjut Direktur",
                    merged_pdf.pages[0].extract_text(),
                )
                self.assertNotIn(
                    "LEMBAR DISPOSISI",
                    merged_pdf.pages[-1].extract_text() or "",
                )

    def test_editor_can_cancel_pending_online_request(self):
        self.submit_online()
        self.disposisi.isi_disposisi = "<p>Draft yang harus dihapus.</p>"
        self.disposisi.save(update_fields=["isi_disposisi"])

        detail_response = self.client.get(
            reverse("disposisi:detaildisposisi", args=[self.disposisi.pk])
        )

        self.assertContains(detail_response, "Menunggu Persetujuan")
        self.assertContains(detail_response, "Batalkan Disposisi Online")
        self.assertContains(
            detail_response,
            reverse("disposisi:cancelonline", args=[self.disposisi.pk]),
        )

        response = self.client.post(
            reverse("disposisi:cancelonline", args=[self.disposisi.pk])
        )

        self.assertRedirects(
            response,
            reverse("disposisi:detaildisposisi", args=[self.disposisi.pk]),
        )
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.tipe_disposisi, "BELUM")
        self.assertEqual(self.disposisi.status_pengajuan, "DIBUAT")
        self.assertEqual(self.disposisi.isi_disposisi, "")

    def test_secretary_edit_resets_unfinished_disposition_to_dibuat(self):
        self.submit_online()
        edit_url = reverse('disposisi:editdisposisi', args=[self.disposisi.pk])
        detail_url = reverse('disposisi:detaildisposisi', args=[self.disposisi.pk])
        self.client.force_login(self.editor)
        self.assertContains(self.client.get(detail_url), edit_url)
        form_data = {
            'tanggal_surat_diterima': '2026-07-17',
            'tanggal_surat': '2026-07-16',
            'nomor_surat': '001/TEST',
            'pengirim': 'Pengirim Baru',
            'lampiran': '1',
            'tujuan': 'DIR',
            'tembusan': '-',
            'perihal': 'Perihal baru',
        }
        self.assertEqual(self.client.post(edit_url, form_data).status_code, 302)
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.status_pengajuan, 'DIBUAT')
        self.assertEqual(self.disposisi.tipe_disposisi, 'BELUM')
        self.assertEqual(self.disposisi.pengirim, 'Pengirim Baru')

        self.disposisi.tipe_disposisi = 'ONLINE'
        self.disposisi.status_pengajuan = 'DIBAGIKAN'
        self.disposisi.isi_disposisi = '<p>Isi lama.</p>'
        self.disposisi.save(update_fields=[
            'tipe_disposisi', 'status_pengajuan', 'isi_disposisi',
        ])
        recipient = DisposisiRecipient.objects.create(
            disposisi=self.disposisi, role='kadiv_akuntansi',
        )
        form_data['perihal'] = 'Perihal dibagikan diperbarui'
        form_data['tujuan'] = 'DIRUT'
        self.assertEqual(self.client.post(edit_url, form_data).status_code, 302)
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.status_pengajuan, 'DIBUAT')
        self.assertEqual(self.disposisi.tipe_disposisi, 'BELUM')
        self.assertEqual(self.disposisi.tujuan, 'DIRUT')
        self.assertEqual(self.disposisi.isi_disposisi, '')
        self.assertFalse(DisposisiRecipient.objects.filter(pk=recipient.pk).exists())

        self.disposisi.status_pengajuan = 'SELESAI'
        self.disposisi.save(update_fields=['status_pengajuan'])
        self.assertContains(self.client.get(detail_url), edit_url)
        self.assertEqual(self.client.get(edit_url).status_code, 200)
        self.assertEqual(self.client.post(edit_url, form_data).status_code, 302)
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.status_pengajuan, 'DIBUAT')

    def test_director_sees_pending_request_and_can_approve(self):
        self.submit_online()
        self.client.force_login(self.director)

        monitor_response = self.client.get(reverse("homepage:monitor"))
        detail_response = self.client.get(
            reverse("disposisi:detaildisposisi", args=[self.disposisi.pk])
        )
        isi_url = reverse("disposisi:isionline", args=[self.disposisi.pk])
        editor_response = self.client.get(isi_url)

        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.status_pengajuan, "DIAJUKAN")

        send_response = self.client.post(
            isi_url,
            {
                "isi_disposisi": (
                    '<p onclick="alert(1)"><strong>Setujui</strong> pengadaan.</p>'
                    '<svg data-signature-overlay="true" viewBox="0 0 700 330" '
                    'onload="alert(1)"><path d="M 20 40 L 80 90" '
                    'stroke="red" onclick="alert(1)"></path>'
                    '<script>alert("svg-xss")</script></svg>'
                    '<script>alert("xss")</script>'
                )
            },
        )

        self.assertContains(monitor_response, self.disposisi.nomor_surat)
        self.assertContains(monitor_response, "table-fixed")
        self.assertContains(
            monitor_response,
            reverse("disposisi:detaildisposisi", args=[self.disposisi.pk]),
        )
        self.assertContains(detail_response, "Isi Disposisi")
        self.assertContains(detail_response, isi_url)
        self.assertNotContains(
            detail_response,
            reverse("disposisi:editdisposisi", args=[self.disposisi.pk]),
        )
        self.assertNotContains(detail_response, "Lanjutkan")
        self.assertContains(editor_response, 'contenteditable="true"')
        self.assertContains(editor_response, "editorToolbar")
        self.assertContains(editor_response, "Tanda tangan di tepi kanan dokumen")
        self.assertNotContains(editor_response, "previewDocumentMount")
        self.assertNotContains(editor_response, "signatureModal")
        self.assertContains(editor_response, "width: 210mm")
        self.assertContains(editor_response, "height: 297mm")
        self.assertContains(editor_response, "max-height: 297mm")
        self.assertContains(editor_response, "aspect-ratio: 210 / 297")
        self.assertContains(editor_response, "direct-drawing-canvas")
        self.assertContains(editor_response, "drawingCanvas.addEventListener('pointerdown'")
        self.assertContains(editor_response, "editor.clientHeight")
        self.assertContains(editor_response, "contentLimitWarning")
        self.assertContains(editor_response, "body > div:first-of-type > div.flex")
        self.assertContains(editor_response, "#isiDisposisiForm")
        self.assertNotContains(editor_response, 'id="drawingCancelRow"')
        self.assertContains(editor_response, "flex-wrap: nowrap")
        self.assertContains(editor_response, 'class="online-document-header"')
        self.assertContains(editor_response, 'class="destination-option"')
        self.assertContains(editor_response, 'class="isi-title"')
        self.assertContains(editor_response, "margin-top: 30px")
        self.assertNotContains(editor_response, 'class="isi-section border-')
        self.assertNotContains(editor_response, "Preview")
        self.assertContains(editor_response, "Kirim")
        self.assertRedirects(
            send_response,
            reverse("disposisi:detaildisposisi", args=[self.disposisi.pk]),
        )
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.tipe_disposisi, "ONLINE")
        self.assertEqual(self.disposisi.status_pengajuan, "DIISI")
        self.assertIn("<strong>Setujui</strong>", self.disposisi.isi_disposisi)
        self.assertIn('data-signature-overlay="true"', self.disposisi.isi_disposisi)
        self.assertIn(
            'preserveAspectRatio="xMidYMax meet"',
            self.disposisi.isi_disposisi,
        )
        self.assertIn('stroke="#111827"', self.disposisi.isi_disposisi)
        self.assertNotIn("onclick", self.disposisi.isi_disposisi)
        self.assertNotIn('stroke="red"', self.disposisi.isi_disposisi)
        self.assertNotIn("onload", self.disposisi.isi_disposisi)
        self.assertNotIn("script", self.disposisi.isi_disposisi)
        self.assertTrue(
            self.disposisi.logs.filter(
                action_log="SETUJUI_DISPOSISI", user_log=self.director
            ).exists()
        )

    def test_director_can_reject_pending_request(self):
        self.submit_online()
        self.disposisi.isi_disposisi = "<p>Draft yang ditolak.</p>"
        self.disposisi.save(update_fields=["isi_disposisi"])
        self.client.force_login(self.director)

        self.client.post(
            reverse("disposisi:decisiononline", args=[self.disposisi.pk]),
            {"keputusan": "TOLAK", "alasan": "Data belum lengkap."},
        )

        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.tipe_disposisi, "BELUM")
        self.assertEqual(self.disposisi.status_pengajuan, "DIBUAT")
        self.assertEqual(self.disposisi.isi_disposisi, "")
        rejection = self.disposisi.logs.get(action_log="TOLAK_DISPOSISI")
        self.assertEqual(rejection.keterangan_log, "Data belum lengkap.")

    def test_recipients_are_selected_after_online_approval(self):
        self.submit_online()
        self.client.force_login(self.editor)

        detail_response = self.client.get(
            reverse("disposisi:detaildisposisi", args=[self.disposisi.pk])
        )
        self.assertNotContains(detail_response, "Dibagikan Kepada")
        self.assertNotContains(detail_response, 'id="openShareModal"')
        self.assertFalse(self.disposisi.shared_recipients.exists())

        self.client.force_login(self.director)
        response = self.client.post(
            reverse("disposisi:isionline", args=[self.disposisi.pk]),
            {"isi_disposisi": "<p>Mohon ditindaklanjuti.</p>"},
        )

        self.assertRedirects(
            response,
            reverse("disposisi:detaildisposisi", args=[self.disposisi.pk]),
        )
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.status_pengajuan, "DIISI")
        self.assertFalse(self.disposisi.shared_recipients.exists())

        self.client.force_login(self.editor)
        approved_detail = self.client.get(
            reverse("disposisi:detaildisposisi", args=[self.disposisi.pk])
        )
        self.assertContains(approved_detail, "Dibagikan Kepada")
        self.assertContains(approved_detail, "Belum ada penerima")
        self.assertContains(approved_detail, 'id="openShareModal"')
        self.assertNotContains(approved_detail, 'id="shareDeadline"')
        self.assertNotContains(approved_detail, 'id="openDeadlinePicker"')
        self.assertNotContains(approved_detail, 'value="direktur"')
        self.assertContains(approved_detail, 'value="wirajatim_kso"')
        self.assertContains(approved_detail, 'value="all_kadiv"')
        self.assertContains(approved_detail, 'value="other"')

        response = self.client.post(
            reverse("disposisi:shareonline", args=[self.disposisi.pk]),
            {
                "recipients": ["kadiv_akuntansi", "kadiv_keuangan"],
            },
        )

        self.assertRedirects(
            response,
            reverse("disposisi:detaildisposisi", args=[self.disposisi.pk]),
        )
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.status_pengajuan, "DIBAGIKAN")
        self.assertIsNone(self.disposisi.deadline)
        shared_detail = self.client.get(
            reverse("disposisi:detaildisposisi", args=[self.disposisi.pk])
        )
        self.assertContains(shared_detail, "Preview")
        self.assertNotContains(shared_detail, "Lihat Isi Disposisi")
        self.assertSetEqual(
            set(self.disposisi.shared_recipients.values_list("role", flat=True)),
            {"kadiv_akuntansi", "kadiv_keuangan"},
        )
        share_log = self.disposisi.logs.get(action_log="BAGI_DISPOSISI")
        self.assertIn("Kepala Divisi Akuntansi", share_log.keterangan_log)
        self.assertIn("Kepala Divisi Keuangan", share_log.keterangan_log)
        expected_emails = list(SystemUser.objects.filter(
            is_active=True,
            role__in=["kadiv_akuntansi", "kadiv_keuangan"],
        ).exclude(email="").values_list("email", flat=True))
        self.assertCountEqual([message.to[0] for message in mail.outbox], expected_emails)
        for notification in mail.outbox:
            self.assertTrue(
                notification.subject.startswith(
                    "NOTIFIKASI SISTEM ARSIP - "
                )
            )
            self.assertIn(
                f"Disposisi {self.disposisi.nomor_agenda}",
                notification.body,
            )
            self.assertIn(self.disposisi.nomor_surat, notification.body)
            self.assertIn(self.disposisi.perihal, notification.body)
            self.assertIn("Isi deadline bersama tindak lanjut", notification.body)
            self.assertIn(
                "https://archive.pwujatim.site/disposisi/",
                notification.body,
            )
        self.assertEqual(
            ActivityLog.objects.filter(
                action="DISPOSITION_EMAIL_SENT",
                target_id=str(self.disposisi.pk),
            ).count(),
            len(expected_emails),
        )

        shared_detail = self.client.get(
            reverse("disposisi:detaildisposisi", args=[self.disposisi.pk])
        )
        self.assertContains(shared_detail, 'id="sharedRecipientDescription"')
        self.assertContains(shared_detail, "Dibagikan Kepada")
        self.assertContains(shared_detail, "Kepala Divisi Akuntansi")
        self.assertContains(shared_detail, "Kepala Divisi Keuangan")
        self.assertContains(shared_detail, "Belum diterima", count=2)
        self.assertContains(shared_detail, "bg-red-100")
        self.assertNotContains(shared_detail, 'id="activityDeadline"')

    def test_incoming_mail_table_displays_colored_status_badge(self):
        self.client.force_login(self.editor)

        response = self.client.get(reverse("disposisi:disposisi"))

        self.assertContains(response, self.disposisi.get_status_pengajuan_display())
        self.assertContains(response, "rounded-full")
        self.assertContains(response, "bg-gray-200")
        self.assertContains(response, "text-gray-700")

    def test_only_selected_roles_see_shared_disposition_in_inbox(self):
        self.share_online(["kadiv_akuntansi", "kadiv_keuangan"])

        for selected_user in (self.accounting_head, self.finance_head):
            with self.subTest(role=selected_user.role):
                self.client.force_login(selected_user)
                response = self.client.get(reverse("homepage:inbox"), HTTP_HOST="archive.localhost")
                self.assertContains(response, self.disposisi.nomor_surat)
                self.assertContains(response, "Disposisi Dibagikan")
                self.assertContains(response, 'id="notificationBadge"')

        self.client.force_login(self.risk_head)
        risk_response = self.client.get(reverse("homepage:inbox"), HTTP_HOST="archive.localhost")
        self.assertNotContains(risk_response, self.disposisi.nomor_surat)
        self.assertNotContains(risk_response, 'id="notificationBadge"')

        self.client.force_login(self.editor)
        secretary_response = self.client.get(reverse("homepage:inbox"))
        self.assertNotContains(secretary_response, self.disposisi.nomor_surat)

    def test_recipient_cannot_select_online_recipients_after_approval(self):
        self.approve_online()
        self.client.force_login(self.accounting_head)

        response = self.client.post(
            reverse("disposisi:shareonline", args=[self.disposisi.pk]),
            {"recipients": ["kadiv_akuntansi"]},
        )

        self.assertEqual(response.status_code, 403)
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.status_pengajuan, "DIISI")
        self.assertFalse(self.disposisi.shared_recipients.exists())

    def test_recipient_sets_deadline_with_activity_after_receiving_online(self):
        self.approve_online()
        self.client.force_login(self.editor)

        response = self.client.post(
            reverse("disposisi:shareonline", args=[self.disposisi.pk]),
            {"recipients": ["kadiv_akuntansi"]},
        )

        self.assertEqual(response.status_code, 302)
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.status_pengajuan, "DIBAGIKAN")
        self.assertIsNone(self.disposisi.deadline)
        recipient = self.disposisi.shared_recipients.get(role="kadiv_akuntansi")
        self.assertIsNone(recipient.deadline)

        self.client.force_login(self.accounting_head)
        detail_url = reverse("disposisi:detaildisposisi", args=[self.disposisi.pk])
        detail = self.client.get(detail_url)
        self.assertNotContains(detail, 'id="recipientDeadline"')
        self.assertNotContains(detail, 'id="activityDeadline"')
        self.assertContains(detail, "formnovalidate")
        self.assertContains(
            detail,
            reverse("disposisi:combined_director_document", args=[self.disposisi.pk]),
        )

        accepted = self.client.post(
            reverse("disposisi:receiveonline", args=[self.disposisi.pk]),
        )
        self.assertRedirects(accepted, detail_url)
        recipient.refresh_from_db()
        self.assertIsNotNone(recipient.received_at)
        self.assertIsNone(recipient.deadline)

        received_detail = self.client.get(detail_url)
        self.assertContains(received_detail, 'id="activityDeadline"')
        self.assertContains(received_detail, 'name="activity_description"')
        self.assertContains(received_detail, 'name="follow_up_result"')

        missing_deadline = self.client.post(
            reverse("disposisi:completeonline", args=[self.disposisi.pk]),
            {
                "activity_description": "Memeriksa dokumen.",
                "follow_up_result": "Dokumen telah diperiksa.",
            },
            follow=True,
        )
        self.assertContains(missing_deadline, "Deadline tindak lanjut wajib dipilih.")
        recipient.refresh_from_db()
        self.assertIsNone(recipient.agreed_at)

        past_deadline = self.client.post(
            reverse("disposisi:completeonline", args=[self.disposisi.pk]),
            {
                "activity_description": "Memeriksa dokumen.",
                "deadline": (timezone.localdate() - timedelta(days=1)).isoformat(),
                "follow_up_result": "Dokumen telah diperiksa.",
            },
            follow=True,
        )
        self.assertContains(past_deadline, "Deadline tidak boleh sebelum hari ini.")
        recipient.refresh_from_db()
        self.assertIsNone(recipient.agreed_at)

        deadline = timezone.localdate() + timedelta(days=5)
        completed = self.client.post(
            reverse("disposisi:completeonline", args=[self.disposisi.pk]),
            {
                "activity_description": "Memeriksa dokumen.",
                "deadline": deadline.isoformat(),
                "follow_up_result": "Dokumen telah diperiksa.",
            },
        )
        self.assertRedirects(completed, detail_url)
        recipient.refresh_from_db()
        self.assertEqual(recipient.deadline, deadline)
        self.assertIsNotNone(recipient.agreed_at)

    def test_online_method_does_not_require_recipient_before_approval(self):
        self.client.force_login(self.editor)

        response = self.client.post(
            reverse("disposisi:uploaddisposisi", args=[self.disposisi.pk]),
            {"metode": "ONLINE"},
        )

        self.assertRedirects(
            response,
            reverse("disposisi:detaildisposisi", args=[self.disposisi.pk]),
        )
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.status_pengajuan, "DIAJUKAN")
        self.assertFalse(self.disposisi.shared_recipients.exists())

    def test_recipient_can_read_shared_online_content(self):
        self.share_online(["kadiv_akuntansi"])
        self.client.force_login(self.accounting_head)

        response = self.client.get(
            reverse("disposisi:isionline", args=[self.disposisi.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Mohon ditindaklanjuti.")
        self.assertNotContains(response, 'role="textbox"')
        self.assertNotContains(response, ">Kirim<")

    def test_wirajatim_kso_can_receive_online_disposisi(self):
        response = self.share_online(["wirajatim_kso"])

        self.assertRedirects(
            response,
            reverse("disposisi:detaildisposisi", args=[self.disposisi.pk]),
        )
        self.assertTrue(self.disposisi.shared_recipients.filter(role='wirajatim_kso').exists())
        from homepage.services import inbox_disposisi_for_user
        self.assertTrue(inbox_disposisi_for_user(self.wirajatim_user).filter(pk=self.disposisi.pk).exists())
        self.client.force_login(self.wirajatim_user)
        detail_url = reverse('disposisi:detaildisposisi', args=[self.disposisi.pk])
        self.assertContains(self.client.get(detail_url), 'KSO')
        self.assertRedirects(
            self.client.post(reverse('disposisi:receiveonline', args=[self.disposisi.pk])),
            detail_url,
        )
        self.assertIsNotNone(
            self.disposisi.shared_recipients.get(role='wirajatim_kso').received_at
        )

    def test_online_all_kadiv_expands_and_other_requires_a_name(self):
        self.approve_online()
        self.client.force_login(self.editor)
        share_url = reverse('disposisi:shareonline', args=[self.disposisi.pk])
        detail_url = reverse('disposisi:detaildisposisi', args=[self.disposisi.pk])

        self.assertRedirects(self.client.post(share_url, {'recipients': ['other']}), detail_url)
        self.assertFalse(self.disposisi.shared_recipients.exists())
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.status_pengajuan, 'DIISI')

        self.assertRedirects(self.client.post(share_url, {
            'recipients': ['all_kadiv', 'other'],
            'other_recipient': 'Bagian Pengadaan',
        }), detail_url)
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.status_pengajuan, 'DIBAGIKAN')
        self.assertEqual(self.disposisi.offline_other_recipient, 'Bagian Pengadaan')
        self.assertSetEqual(
            set(self.disposisi.shared_recipients.values_list('role', flat=True)),
            Disposisi.ALL_KADIV_ROLES,
        )
        detail = self.client.get(detail_url)
        self.assertContains(detail, 'Bagian Pengadaan')
        self.assertRegex(detail.content.decode(), r'value="all_kadiv"\s+checked')
        self.assertRegex(detail.content.decode(), r'value="other"\s+checked')

        self.assertRedirects(self.client.post(share_url, {
            'recipients': ['other'],
            'other_recipient': 'Bagian Pengadaan',
        }), detail_url)
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.status_pengajuan, 'VERIFIKASI')
        self.assertFalse(self.disposisi.shared_recipients.exists())
        self.assertEqual(self.disposisi.offline_other_recipient, 'Bagian Pengadaan')

    def test_director_recipients_are_informational_and_do_not_block_completion(self):
        self.share_online([
            "direktur_utama",
            "direktur_umum",
            "kadiv_akuntansi",
        ])
        detail_url = reverse(
            "disposisi:detaildisposisi",
            args=[self.disposisi.pk],
        )
        receive_url = reverse(
            "disposisi:receiveonline",
            args=[self.disposisi.pk],
        )
        complete_url = reverse(
            "disposisi:completeonline",
            args=[self.disposisi.pk],
        )

        for director in (
            self.main_director,
            self.director,
        ):
            with self.subTest(role=director.role):
                self.client.force_login(director)
                detail_response = self.client.get(detail_url)
                self.assertNotContains(detail_response, "Informasi saja")
                self.assertContains(detail_response, "Telah Dibagikan")
                self.assertNotContains(detail_response, receive_url)
                self.assertNotContains(detail_response, complete_url)

                self.assertRedirects(self.client.post(receive_url), detail_url)
                self.assertRedirects(
                    self.client.post(
                        complete_url,
                        {"activity_description": "Tidak diperlukan."},
                    ),
                    detail_url,
                )
                recipient = self.disposisi.shared_recipients.get(
                    role=director.role,
                )
                self.assertIsNone(recipient.received_at)
                self.assertIsNone(recipient.agreed_at)
                self.assertEqual(recipient.activity_description, "")

        self.client.force_login(self.accounting_head)
        self.client.post(receive_url)
        self.client.post(
            complete_url,
            {
                "activity_description": "Pemeriksaan akuntansi selesai.",
                "deadline": (timezone.localdate() + timedelta(days=7)).isoformat(),
                "follow_up_result": "Pemeriksaan dinyatakan lengkap.",
            },
        )

        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.status_pengajuan, "VERIFIKASI")
        self.assertEqual(
            self.disposisi.shared_recipients.filter(
                agreed_at__isnull=False,
            ).count(),
            1,
        )

    def test_only_informational_directors_go_straight_to_verification(self):
        self.share_online([
            "direktur_utama",
            "direktur_umum",
        ])

        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.status_pengajuan, "VERIFIKASI")
        self.assertFalse(
            self.disposisi.shared_recipients.filter(
                received_at__isnull=False,
            ).exists()
        )

        self.client.force_login(self.editor)
        response = self.client.post(
            reverse("disposisi:approvecomplete", args=[self.disposisi.pk])
        )

        self.assertRedirects(
            response,
            reverse("disposisi:detaildisposisi", args=[self.disposisi.pk]),
        )
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.status_pengajuan, "SELESAI")

    def test_spi_recipient_must_submit_follow_up(self):
        self.share_online(["kadiv_spi"])
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.status_pengajuan, "DIBAGIKAN")
        self.assertTrue(
            self.disposisi.shared_recipients.get(role="kadiv_spi").requires_action
        )

        self.client.force_login(self.spi_observer)
        detail_url = reverse(
            "disposisi:detaildisposisi",
            args=[self.disposisi.pk],
        )
        detail_response = self.client.get(detail_url)
        self.assertContains(
            detail_response,
            reverse("disposisi:receiveonline", args=[self.disposisi.pk]),
        )
        self.assertEqual(self.client.post(
            reverse("disposisi:receiveonline", args=[self.disposisi.pk]),
        ).status_code, 302)
        detail_response = self.client.get(detail_url)
        self.assertContains(detail_response, "Isi Tindak Lanjut")
        self.assertContains(
            detail_response,
            reverse("disposisi:completeonline", args=[self.disposisi.pk]),
        )
        self.assertEqual(self.client.post(
            reverse("disposisi:completeonline", args=[self.disposisi.pk]),
            {
                "activity_description": "SPI memeriksa tindak lanjut.",
                "deadline": (timezone.localdate() + timedelta(days=7)).isoformat(),
                "follow_up_result": "Pemeriksaan SPI selesai.",
            },
        ).status_code, 302)
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.status_pengajuan, "VERIFIKASI")
        recipient = self.disposisi.shared_recipients.get(role="kadiv_spi")
        self.assertIsNotNone(recipient.agreed_at)
        self.assertEqual(recipient.activity_description, "SPI memeriksa tindak lanjut.")

    def test_adding_spi_in_edit_recipients_reopens_follow_up(self):
        self.share_online(["direktur_umum"])
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.status_pengajuan, "VERIFIKASI")
        self.client.force_login(self.editor)
        self.client.post(
            reverse("disposisi:shareonline", args=[self.disposisi.pk]),
            {"recipients": ["direktur_umum", "kadiv_spi"]},
        )
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.status_pengajuan, "DIBAGIKAN")
        self.assertTrue(
            self.disposisi.shared_recipients.get(role="kadiv_spi").requires_action
        )
        self.client.force_login(self.spi_observer)
        self.assertContains(
            self.client.get(reverse("disposisi:detaildisposisi", args=[self.disposisi.pk])),
            reverse("disposisi:receiveonline", args=[self.disposisi.pk]),
        )

    def test_editing_shared_recipients_preserves_existing_activity_progress(self):
        self.share_online(["kadiv_akuntansi", "kadiv_keuangan"])
        self.disposisi.refresh_from_db()
        detail_url = reverse(
            "disposisi:detaildisposisi",
            args=[self.disposisi.pk],
        )

        self.client.force_login(self.accounting_head)
        self.client.post(
            reverse("disposisi:receiveonline", args=[self.disposisi.pk]),
        )
        self.client.post(
            reverse("disposisi:completeonline", args=[self.disposisi.pk]),
            {
                "activity_description": "Aktivitas akuntansi sudah selesai.",
                "deadline": (timezone.localdate() + timedelta(days=7)).isoformat(),
                "follow_up_result": "Dokumen akuntansi telah diarsipkan.",
            },
        )
        accounting_recipient = self.disposisi.shared_recipients.get(
            role="kadiv_akuntansi"
        )
        original_received_at = accounting_recipient.received_at
        original_agreed_at = accounting_recipient.agreed_at
        original_completed_by = accounting_recipient.completed_by

        self.client.force_login(self.editor)
        edit_detail = self.client.get(detail_url)
        self.assertContains(edit_detail, "Edit Penerima")
        self.assertContains(edit_detail, 'value="kadiv_akuntansi"')
        self.assertIn(
            "kadiv_akuntansi",
            edit_detail.context["selected_recipient_roles"],
        )
        response = self.client.post(
            reverse("disposisi:shareonline", args=[self.disposisi.pk]),
            {
                "recipients": [
                    "kadiv_akuntansi",
                    "kadiv_keuangan",
                    "kadiv_aset",
                ],
            },
        )

        self.assertRedirects(response, detail_url)
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.status_pengajuan, "DIBAGIKAN")
        self.assertSetEqual(
            set(self.disposisi.shared_recipients.values_list("role", flat=True)),
            {"kadiv_akuntansi", "kadiv_keuangan", "kadiv_aset"},
        )
        accounting_recipient.refresh_from_db()
        self.assertEqual(accounting_recipient.received_at, original_received_at)
        self.assertEqual(accounting_recipient.agreed_at, original_agreed_at)
        self.assertEqual(
            accounting_recipient.activity_description,
            "Aktivitas akuntansi sudah selesai.",
        )
        self.assertEqual(accounting_recipient.completed_by, original_completed_by)
        added_recipient = self.disposisi.shared_recipients.get(role="kadiv_aset")
        self.assertIsNone(added_recipient.received_at)
        self.assertIsNone(added_recipient.agreed_at)
        self.assertEqual(added_recipient.activity_description, "")

    def test_editing_recipients_at_verification_returns_to_shared_progress(self):
        self.share_online(["kadiv_akuntansi"])
        detail_url = reverse(
            "disposisi:detaildisposisi",
            args=[self.disposisi.pk],
        )

        self.client.force_login(self.accounting_head)
        self.client.post(
            reverse("disposisi:receiveonline", args=[self.disposisi.pk]),
        )
        self.client.post(
            reverse("disposisi:completeonline", args=[self.disposisi.pk]),
            {
                "activity_description": "Verifikasi akuntansi selesai.",
                "deadline": (timezone.localdate() + timedelta(days=7)).isoformat(),
                "follow_up_result": "Data akuntansi telah sesuai.",
            },
        )
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.status_pengajuan, "VERIFIKASI")
        accounting_recipient = self.disposisi.shared_recipients.get(
            role="kadiv_akuntansi"
        )
        original_agreed_at = accounting_recipient.agreed_at

        self.client.force_login(self.editor)
        verification_detail = self.client.get(detail_url)
        self.assertContains(verification_detail, "Edit Penerima")
        self.assertContains(verification_detail, "Edit Penerima Disposisi")
        response = self.client.post(
            reverse("disposisi:shareonline", args=[self.disposisi.pk]),
            {
                "recipients": ["kadiv_akuntansi", "kadiv_aset"],
            },
        )

        self.assertRedirects(response, detail_url)
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.status_pengajuan, "DIBAGIKAN")
        accounting_recipient.refresh_from_db()
        self.assertEqual(accounting_recipient.agreed_at, original_agreed_at)
        self.assertEqual(
            accounting_recipient.activity_description,
            "Verifikasi akuntansi selesai.",
        )
        added_recipient = self.disposisi.shared_recipients.get(role="kadiv_aset")
        self.assertIsNone(added_recipient.received_at)
        self.assertIsNone(added_recipient.agreed_at)

    def test_disposition_finishes_after_all_recipients_submit_activity(self):
        self.share_online(["kadiv_akuntansi", "kadiv_keuangan"])
        self.client.force_login(self.accounting_head)
        receive_url = reverse(
            "disposisi:receiveonline",
            args=[self.disposisi.pk],
        )
        complete_url = reverse(
            "disposisi:completeonline",
            args=[self.disposisi.pk],
        )

        detail_response = self.client.get(
            reverse("disposisi:detaildisposisi", args=[self.disposisi.pk])
        )
        self.assertContains(detail_response, receive_url)
        self.assertContains(detail_response, "Terima")
        self.assertNotContains(detail_response, complete_url)

        recipient_deadline = timezone.localdate() + timedelta(days=7)
        receive_response = self.client.post(receive_url)

        self.assertRedirects(
            receive_response,
            reverse("disposisi:detaildisposisi", args=[self.disposisi.pk]),
        )
        accounting_recipient = self.disposisi.shared_recipients.get(
            role="kadiv_akuntansi"
        )
        self.assertIsNotNone(accounting_recipient.received_at)
        self.assertIsNone(accounting_recipient.deadline)
        self.assertIsNone(accounting_recipient.agreed_at)
        acceptance_log = self.disposisi.logs.get(action_log="TERIMA_DISPOSISI")
        self.assertEqual(acceptance_log.user_log, self.accounting_head)
        self.assertIn("diterima", acceptance_log.keterangan_log)
        self.assertTrue(
            ActivityLog.objects.filter(
                actor=self.accounting_head,
                action="DISPOSITION_RECEIVED",
            ).exists()
        )

        monitor_response = self.client.get(reverse("homepage:monitor"))
        self.assertContains(monitor_response, self.disposisi.nomor_surat)

        received_detail = self.client.get(
            reverse("disposisi:detaildisposisi", args=[self.disposisi.pk])
        )
        self.assertContains(received_detail, "Sudah diterima")
        self.assertContains(received_detail, "Belum diterima")
        self.assertContains(received_detail, "Waktu Diterima")
        self.assertContains(
            received_detail,
            timezone.localtime(accounting_recipient.received_at).strftime(
                "%d/%m/%Y %H:%M"
            ),
        )
        self.assertContains(received_detail, "bg-yellow-100")
        self.assertContains(received_detail, "Done")
        self.assertContains(received_detail, complete_url)
        self.assertContains(received_detail, 'name="activity_description"')
        self.assertContains(received_detail, 'name="deadline"')
        self.assertContains(received_detail, 'name="follow_up_result"')

        empty_activity_response = self.client.post(
            complete_url,
            {"activity_description": "   "},
            follow=True,
        )
        self.assertContains(
            empty_activity_response,
            "Tindak lanjut wajib diisi",
        )
        accounting_recipient.refresh_from_db()
        self.assertIsNone(accounting_recipient.agreed_at)

        empty_result_response = self.client.post(
            complete_url,
            {
                "activity_description": "Memeriksa dokumen.",
                "deadline": recipient_deadline.isoformat(),
                "follow_up_result": "   ",
            },
            follow=True,
        )
        self.assertContains(
            empty_result_response,
            "Hasil akhir wajib diisi.",
        )
        accounting_recipient.refresh_from_db()
        self.assertIsNone(accounting_recipient.agreed_at)

        accounting_activity = "Memeriksa dan meneruskan dokumen ke tim akuntansi."
        accounting_result = "Dokumen telah diperiksa dan diteruskan."
        response = self.client.post(
            complete_url,
            {
                "activity_description": accounting_activity,
                "deadline": recipient_deadline.isoformat(),
                "follow_up_result": accounting_result,
            },
        )
        self.assertRedirects(
            response,
            reverse("disposisi:detaildisposisi", args=[self.disposisi.pk]),
        )
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.status_pengajuan, "DIBAGIKAN")
        accounting_recipient.refresh_from_db()
        self.assertIsNotNone(accounting_recipient.agreed_at)
        self.assertEqual(accounting_recipient.deadline, recipient_deadline)
        self.assertEqual(
            accounting_recipient.activity_description,
            accounting_activity,
        )
        self.assertEqual(accounting_recipient.follow_up_result, accounting_result)
        self.assertEqual(
            accounting_recipient.completed_by,
            self.accounting_head,
        )
        activity_log = self.disposisi.logs.get(
            action_log="AKTIVITAS_PENERIMA",
            user_log=self.accounting_head,
        )
        self.assertIn(accounting_activity, activity_log.keterangan_log)
        self.assertFalse(self.disposisi.logs.filter(action_log="SELESAI").exists())

        activity_table_detail = self.client.get(
            reverse("disposisi:detaildisposisi", args=[self.disposisi.pk])
        )
        self.assertContains(activity_table_detail, 'id="activityLogButton"')
        self.assertContains(
            activity_table_detail,
            'id="recipientActivityLogModal"',
        )
        self.assertContains(activity_table_detail, self.accounting_head.username)
        self.assertContains(activity_table_detail, accounting_activity)
        self.assertContains(activity_table_detail, accounting_result)
        self.assertContains(activity_table_detail, "Tindak Lanjut")
        self.assertContains(activity_table_detail, "Hasil Akhir")
        self.assertContains(activity_table_detail, "Edit Tindak Lanjut")
        self.assertContains(
            activity_table_detail,
            "menunggu penerima lainnya",
        )
        history_actions = [
            log["action"]
            for daily_logs in activity_table_detail.context["grouped_logs"].values()
            for log in daily_logs
        ]
        self.assertNotIn("Aktivitas Penerima", history_actions)

        updated_accounting_activity = (
            "Memeriksa dokumen, meneruskan ke tim, dan mengarsipkan hasil."
        )
        updated_deadline = recipient_deadline + timedelta(days=2)
        edit_response = self.client.post(
            complete_url,
            {
                "activity_description": updated_accounting_activity,
                "deadline": updated_deadline.isoformat(),
                "follow_up_result": "Hasil tindak lanjut diperbarui.",
            },
        )
        self.assertRedirects(
            edit_response,
            reverse("disposisi:detaildisposisi", args=[self.disposisi.pk]),
        )
        accounting_recipient.refresh_from_db()
        self.assertEqual(
            accounting_recipient.activity_description,
            updated_accounting_activity,
        )
        self.assertEqual(accounting_recipient.deadline, updated_deadline)
        self.assertTrue(
            ActivityLog.objects.filter(
                actor=self.accounting_head,
                action="RECIPIENT_ACTIVITY_UPDATED",
            ).exists()
        )

        self.client.force_login(self.finance_head)
        finance_monitor = self.client.get(reverse("homepage:monitor"))
        self.assertContains(finance_monitor, self.disposisi.nomor_surat)

        finance_detail = self.client.get(
            reverse("disposisi:detaildisposisi", args=[self.disposisi.pk])
        )
        self.assertContains(finance_detail, receive_url)
        self.assertContains(finance_detail, "Terima")

        self.client.post(receive_url)
        finance_activity = "Melakukan verifikasi anggaran dan memberi catatan."

        final_response = self.client.post(
            complete_url,
            {
                "activity_description": finance_activity,
                "deadline": (timezone.localdate() + timedelta(days=10)).isoformat(),
                "follow_up_result": "Anggaran telah diverifikasi.",
            },
        )
        self.assertRedirects(
            final_response,
            reverse("disposisi:detaildisposisi", args=[self.disposisi.pk]),
        )
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.status_pengajuan, "VERIFIKASI")
        self.assertEqual(
            self.disposisi.shared_recipients.filter(
                agreed_at__isnull=False
            ).count(),
            2,
        )
        verification_log = self.disposisi.logs.get(
            action_log="AJUKAN_SELESAI"
        )
        self.assertEqual(verification_log.user_log, self.finance_head)
        self.assertIn("Menunggu persetujuan", verification_log.keterangan_log)
        self.assertFalse(self.disposisi.logs.filter(action_log="SELESAI").exists())

        completed_inbox = self.client.get(reverse("homepage:inbox"))
        self.assertNotContains(completed_inbox, self.disposisi.nomor_surat)

        pending_approval_detail = self.client.get(
            reverse("disposisi:detaildisposisi", args=[self.disposisi.pk])
        )
        self.assertContains(pending_approval_detail, "Edit Tindak Lanjut")
        self.assertContains(pending_approval_detail, finance_activity)
        self.assertContains(
            pending_approval_detail,
            "menunggu persetujuan Sekretaris",
        )

        edited_finance_activity = (
            "Melakukan verifikasi ulang anggaran dan menyimpan hasil final."
        )
        self.client.post(
            complete_url,
            {
                "activity_description": edited_finance_activity,
                "follow_up_result": "Verifikasi ulang selesai tanpa masalah.",
            },
        )
        finance_recipient = self.disposisi.shared_recipients.get(
            role="kadiv_keuangan"
        )
        self.assertEqual(
            finance_recipient.activity_description,
            edited_finance_activity,
        )

        self.client.force_login(self.editor)
        secretary_monitor = self.client.get(reverse("homepage:inbox"))
        self.assertContains(secretary_monitor, self.disposisi.nomor_surat)
        self.assertContains(
            secretary_monitor,
            "Menunggu Persetujuan Sekretaris",
        )

        approval_url = reverse(
            "disposisi:approvecomplete",
            args=[self.disposisi.pk],
        )
        secretary_detail = self.client.get(
            reverse("disposisi:detaildisposisi", args=[self.disposisi.pk])
        )
        self.assertContains(secretary_detail, approval_url)
        self.assertContains(secretary_detail, "Approve", count=1)
        self.assertNotContains(secretary_detail, "Approve Done")
        approval_response = self.client.post(approval_url)
        self.assertRedirects(
            approval_response,
            reverse("disposisi:detaildisposisi", args=[self.disposisi.pk]),
        )
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.status_pengajuan, "SELESAI")
        completion_log = self.disposisi.logs.get(action_log="SELESAI")
        self.assertEqual(completion_log.user_log, self.editor)
        self.assertIn("Sekretaris", completion_log.keterangan_log)

        self.client.force_login(self.finance_head)
        completed_detail = self.client.get(
            reverse("disposisi:detaildisposisi", args=[self.disposisi.pk])
        )
        self.assertContains(completed_detail, "Selesai")
        self.assertContains(completed_detail, 'id="sharedRecipientDescription"')
        self.assertContains(completed_detail, "Kepala Divisi Akuntansi")
        self.assertContains(completed_detail, "Kepala Divisi Keuangan")
        self.assertContains(completed_detail, "(Selesai)", count=2)
        self.assertNotContains(completed_detail, "Belum diterima")
        self.assertNotContains(completed_detail, complete_url)

        locked_activity_response = self.client.post(
            complete_url,
            {"activity_description": "Tidak boleh berubah setelah approval."},
        )
        self.assertRedirects(
            locked_activity_response,
            reverse("disposisi:detaildisposisi", args=[self.disposisi.pk]),
        )
        finance_recipient.refresh_from_db()
        self.assertEqual(
            finance_recipient.activity_description,
            edited_finance_activity,
        )

    def test_recipient_must_receive_before_submitting_activity(self):
        self.share_online(["kadiv_akuntansi"])
        self.client.force_login(self.accounting_head)

        response = self.client.post(
            reverse("disposisi:completeonline", args=[self.disposisi.pk]),
            {"activity_description": "Mencoba langsung selesai."},
            follow=True,
        )

        self.assertContains(response, "Terima disposisi terlebih dahulu")
        recipient = self.disposisi.shared_recipients.get(
            role="kadiv_akuntansi"
        )
        self.assertIsNone(recipient.received_at)
        self.assertIsNone(recipient.agreed_at)
        self.assertEqual(recipient.activity_description, "")

    def test_non_secretary_cannot_approve_completion(self):
        self.share_online(["kadiv_akuntansi"])
        self.client.force_login(self.accounting_head)
        self.client.post(
            reverse("disposisi:receiveonline", args=[self.disposisi.pk]),
        )
        self.client.post(
            reverse("disposisi:completeonline", args=[self.disposisi.pk]),
            {
                "activity_description": "Pekerjaan telah selesai.",
                "deadline": (timezone.localdate() + timedelta(days=7)).isoformat(),
                "follow_up_result": "Dokumen telah ditindaklanjuti.",
            },
        )
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.status_pengajuan, "VERIFIKASI")

        approval_url = reverse(
            "disposisi:approvecomplete",
            args=[self.disposisi.pk],
        )
        get_response = self.client.get(approval_url)
        post_response = self.client.post(approval_url)

        self.assertEqual(get_response.status_code, 405)
        self.assertEqual(post_response.status_code, 403)
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.status_pengajuan, "VERIFIKASI")

    def test_secretary_can_return_completed_online_disposition_to_verification(self):
        self.disposisi.tipe_disposisi = "ONLINE"
        self.disposisi.status_pengajuan = "SELESAI"
        self.disposisi.isi_disposisi = '<p>Arahan lama.</p><svg data-signature-overlay="true"></svg>'
        self.disposisi.signed_on = date(2026, 7, 17)
        self.disposisi.save()
        recipient = DisposisiRecipient.objects.create(
            disposisi=self.disposisi,
            role="kadiv_akuntansi",
            received_at=timezone.now(),
            agreed_at=timezone.now(),
            deadline=timezone.localdate() + timedelta(days=5),
            activity_description="Dokumen diperiksa.",
            follow_up_result="Dokumen sesuai.",
            completed_by=self.accounting_head,
        )
        detail_url = reverse("disposisi:detaildisposisi", args=[self.disposisi.pk])
        cancel_url = reverse("disposisi:cancelcomplete", args=[self.disposisi.pk])
        previous_url = reverse("disposisi:previous_step", args=[self.disposisi.pk])

        self.client.force_login(self.accounting_head)
        self.assertNotContains(self.client.get(detail_url), previous_url)
        self.assertEqual(self.client.post(cancel_url).status_code, 403)

        self.client.force_login(self.editor)
        completed_detail = self.client.get(detail_url)
        self.assertContains(completed_detail, previous_url)
        self.assertContains(completed_detail, "Kembali ke Verifikasi Sekretaris")
        self.assertEqual(self.client.get(cancel_url).status_code, 405)
        self.assertRedirects(self.client.post(previous_url, {
            "previous_step_token": self.disposisi.waktu_diedit.isoformat(),
        }), detail_url)
        self.disposisi.refresh_from_db()
        recipient.refresh_from_db()
        self.assertEqual(self.disposisi.status_pengajuan, "VERIFIKASI")
        self.assertIn("Arahan lama.", self.disposisi.isi_disposisi)
        self.assertEqual(self.disposisi.signed_on, date(2026, 7, 17))
        self.assertIsNotNone(recipient.agreed_at)
        self.assertEqual(recipient.activity_description, "Dokumen diperiksa.")
        self.assertEqual(recipient.follow_up_result, "Dokumen sesuai.")
        self.assertEqual(
            recipient.deadline,
            timezone.localdate() + timedelta(days=5),
        )
        self.assertTrue(self.disposisi.logs.filter(action_log="KEMBALIKAN_TAHAP").exists())
        self.disposisi.tipe_disposisi = "OFFLINE"
        self.disposisi.status_pengajuan = "SELESAI"
        self.disposisi.save(update_fields=["tipe_disposisi", "status_pengajuan"])
        self.assertNotContains(self.client.get(detail_url), cancel_url)
        self.assertRedirects(self.client.post(cancel_url), detail_url)
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.status_pengajuan, "SELESAI")

    def test_previous_step_reopens_latest_follow_up_and_keeps_other_progress(self):
        self.share_online(["kadiv_akuntansi", "kadiv_keuangan"])
        self.disposisi.refresh_from_db()
        now = timezone.now()
        older = self.disposisi.shared_recipients.get(role="kadiv_akuntansi")
        latest = self.disposisi.shared_recipients.get(role="kadiv_keuangan")
        for recipient, agreed_at in ((older, now - timedelta(minutes=1)), (latest, now)):
            recipient.received_at = now - timedelta(minutes=2)
            recipient.agreed_at = agreed_at
            recipient.activity_description = "Tindak lanjut tersimpan."
            recipient.save()
        self.disposisi.status_pengajuan = "VERIFIKASI"
        self.disposisi.save()

        detail = reverse("disposisi:detaildisposisi", args=[self.disposisi.pk])
        previous = reverse("disposisi:previous_step", args=[self.disposisi.pk])
        data = {"previous_step_token": self.disposisi.waktu_diedit.isoformat()}
        self.client.force_login(self.finance_head)
        self.assertNotContains(self.client.get(detail), previous)
        self.assertEqual(self.client.post(previous, data).status_code, 403)
        self.client.force_login(self.editor)
        self.assertContains(self.client.get(detail), "Kembali ke Tindak Lanjut Penerima")
        self.assertEqual(self.client.get(previous).status_code, 405)
        self.assertRedirects(self.client.post(previous, data), detail)
        self.assertRedirects(self.client.post(previous, data), detail)

        self.disposisi.refresh_from_db()
        older.refresh_from_db()
        latest.refresh_from_db()
        self.assertEqual(self.disposisi.status_pengajuan, "DIBAGIKAN")
        self.assertEqual(older.agreed_at, now - timedelta(minutes=1))
        self.assertIsNone(latest.agreed_at)
        self.assertIsNotNone(latest.received_at)
        self.assertEqual(latest.activity_description, "Tindak lanjut tersimpan.")
        self.assertEqual(self.disposisi.logs.filter(action_log="KEMBALIKAN_TAHAP").count(), 1)

    def test_previous_step_returns_online_disposition_to_sharing_and_keeps_cover(self):
        self.share_online(["kadiv_akuntansi"])
        self.disposisi.refresh_from_db()
        detail = reverse("disposisi:detaildisposisi", args=[self.disposisi.pk])
        previous = reverse("disposisi:previous_step", args=[self.disposisi.pk])
        preview_url = reverse("disposisi:previewdisposisi", args=[self.disposisi.pk])
        pdf_url = reverse("disposisi:disposisi_pdf", args=[self.disposisi.pk])
        original_letter = self.disposisi.dokumen_surat_masuk.name
        for status, previous_status in (("DIBAGIKAN", "DIISI"), ("VERIFIKASI", "DIBAGIKAN")):
            with self.subTest(status=status):
                self.disposisi.status_pengajuan = status
                self.disposisi.isi_disposisi = (
                    '<p>Arahan lama.</p><svg data-signature-overlay="true" '
                    'data-signature-layout="above-date" viewBox="0 0 150 70">'
                    '<path d="M 1 2 L 20 30"/></svg>'
                )
                self.disposisi.signed_on = date(2026, 7, 17)
                self.disposisi.save()
                self.assertContains(self.client.get(preview_url), 'd="M 1 2 L 20 30"')
                self.assertRedirects(self.client.post(previous, {
                    "previous_step_token": self.disposisi.waktu_diedit.isoformat(),
                }), detail)
                self.disposisi.refresh_from_db()
                self.assertEqual(self.disposisi.status_pengajuan, previous_status)
                self.assertIn("Arahan lama.", self.disposisi.isi_disposisi)
                self.assertEqual(self.disposisi.signed_on, date(2026, 7, 17))
                self.assertEqual(self.disposisi.dokumen_surat_masuk.name, original_letter)
                self.assertTrue(self.disposisi.shared_recipients.filter(role="kadiv_akuntansi").exists())
                preview = self.client.get(preview_url)
                self.assertContains(preview, "Arahan lama.")
                self.assertContains(preview, 'd="M 1 2 L 20 30"')
                pdf = PdfReader(BytesIO(self.client.get(pdf_url).content))
                self.assertIn("Arahan lama.", pdf.pages[0].extract_text())

    def test_previous_step_reopens_the_latest_director_and_keeps_dirut_approval(self):
        self.disposisi.tipe_disposisi = "ONLINE"
        self.disposisi.status_pengajuan = "DIISI"
        self.disposisi.tujuan = "DIREKSI"
        self.disposisi.isi_disposisi_dirut = "<p>Arahan Dirut tersimpan.</p>"
        self.disposisi.dirut_signed_on = date(2026, 7, 17)
        self.disposisi.dirut_reviewed_at = timezone.now()
        self.disposisi.isi_disposisi_direktur = (
            '<p>Arahan Direktur tersimpan.</p><svg data-signature-overlay="true">'
            '<path d="M 1 2 L 9 3"/></svg>'
        )
        self.disposisi.direktur_signed_on = date(2026, 7, 18)
        self.disposisi.suggested_recipient_roles = ["kadiv_akuntansi"]
        self.disposisi.save()
        self.client.force_login(self.editor)
        detail = reverse("disposisi:detaildisposisi", args=[self.disposisi.pk])
        previous = reverse("disposisi:previous_step", args=[self.disposisi.pk])
        self.assertRedirects(self.client.post(previous, {
            "previous_step_token": self.disposisi.waktu_diedit.isoformat(),
        }), detail)
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.status_pengajuan, "DIAJUKAN")
        self.assertIn("Arahan Direktur tersimpan.", self.disposisi.isi_disposisi_direktur)
        self.assertIsNone(self.disposisi.direktur_signed_on)
        self.assertEqual(self.disposisi.dirut_signed_on, date(2026, 7, 17))
        self.assertIsNotNone(self.disposisi.dirut_reviewed_at)
        self.assertEqual(self.disposisi.suggested_recipient_roles, ["kadiv_akuntansi"])
        self.assertIn(self.disposisi, inbox_disposisi_for_user(self.director))
        self.client.force_login(self.director)
        response = self.client.get(reverse("disposisi:isionline", args=[self.disposisi.pk]))
        self.assertIn("Arahan Direktur tersimpan.", response.context["editor_content"])
        self.assertFalse(response.context["read_only"])

        self.client.force_login(self.editor)
        self.assertContains(self.client.get(detail), "Kembali ke Tinjau Isi Direktur Utama")
        self.assertRedirects(self.client.post(previous, {
            "previous_step_token": self.disposisi.waktu_diedit.isoformat(),
        }), detail)
        self.disposisi.refresh_from_db()
        self.assertIsNone(self.disposisi.dirut_reviewed_at)
        self.assertEqual(self.disposisi.dirut_signed_on, date(2026, 7, 17))
        self.assertTrue(self.disposisi.can_review_dirut_input(self.editor))

    def test_previous_step_reopening_first_signer_keeps_dirut_content_as_draft(self):
        self.disposisi.tipe_disposisi = "ONLINE"
        self.disposisi.status_pengajuan = "DIAJUKAN"
        self.disposisi.tujuan = "DIREKSI"
        self.disposisi.isi_disposisi_dirut = "<p>Arahan awal.</p>"
        self.disposisi.isi_disposisi_dirut_draft = "<p>Draf lama.</p>"
        self.disposisi.isi_disposisi_direktur = "<p>Arahan lanjutan.</p>"
        self.disposisi.dirut_signed_on = date(2026, 7, 17)
        self.disposisi.direktur_signed_on = date(2026, 7, 18)
        self.disposisi.save()
        self.client.force_login(self.editor)
        detail = reverse("disposisi:detaildisposisi", args=[self.disposisi.pk])
        previous = reverse("disposisi:previous_step", args=[self.disposisi.pk])
        self.assertRedirects(self.client.post(previous, {
            "previous_step_token": self.disposisi.waktu_diedit.isoformat(),
        }), detail)
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.status_pengajuan, "DIAJUKAN")
        self.assertEqual(self.disposisi.isi_disposisi_dirut, "")
        self.assertEqual(self.disposisi.isi_disposisi_dirut_draft, "<p>Arahan awal.</p>")
        self.assertEqual(self.disposisi.isi_disposisi_direktur, "<p>Arahan lanjutan.</p>")
        self.assertIsNone(self.disposisi.dirut_signed_on)
        self.assertEqual(self.disposisi.direktur_signed_on, date(2026, 7, 18))
        self.client.force_login(self.main_director)
        response = self.client.get(reverse("disposisi:isionline", args=[self.disposisi.pk]))
        self.assertEqual(response.context["editor_content"], "<p>Arahan awal.</p>")

    def test_previous_step_skips_follow_up_for_offline_informational_recipients(self):
        self.client.force_login(self.editor)
        self.client.post(reverse("disposisi:uploadoffline", args=[self.disposisi.pk]), {
            "dokumen_disposisi": SimpleUploadedFile(
                "disposisi.pdf", b"%PDF-1.4 offline test", content_type="application/pdf",
            ),
            "recipients": ["other"],
            "other_recipient": "Tim Arsip",
        })
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.status_pengajuan, "VERIFIKASI")
        uploaded_name = self.disposisi.dokumen_disposisi.name
        detail = reverse("disposisi:detaildisposisi", args=[self.disposisi.pk])
        previous = reverse("disposisi:previous_step", args=[self.disposisi.pk])
        self.assertContains(self.client.get(detail), "Kembali ke Bagikan Disposisi")
        self.assertRedirects(self.client.post(previous, {
            "previous_step_token": self.disposisi.waktu_diedit.isoformat(),
        }), detail)
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.status_pengajuan, "DIISI")
        self.assertEqual(self.disposisi.dokumen_disposisi.name, uploaded_name)
        self.assertEqual(self.disposisi.offline_other_recipient, "Tim Arsip")
        self.assertIn(self.disposisi, inbox_disposisi_for_user(self.editor))

    def test_unselected_role_cannot_complete_shared_disposition(self):
        self.share_online(["kadiv_akuntansi"])
        self.client.force_login(self.finance_head)
        receive_url = reverse(
            "disposisi:receiveonline",
            args=[self.disposisi.pk],
        )
        complete_url = reverse(
            "disposisi:completeonline",
            args=[self.disposisi.pk],
        )

        receive_response = self.client.post(receive_url)
        get_response = self.client.get(complete_url)
        post_response = self.client.post(
            complete_url,
            {"activity_description": "Tidak berhak."},
        )

        self.assertEqual(receive_response.status_code, 403)
        self.assertEqual(get_response.status_code, 405)
        self.assertEqual(post_response.status_code, 403)
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.status_pengajuan, "DIBAGIKAN")
        self.assertFalse(
            self.disposisi.logs.filter(action_log="TERIMA_DISPOSISI").exists()
        )
        self.assertFalse(self.disposisi.logs.filter(action_log="SELESAI").exists())

    def test_editor_can_open_approved_online_edit_without_file(self):
        self.submit_online()
        self.client.force_login(self.director)
        self.client.post(
            reverse("disposisi:isionline", args=[self.disposisi.pk]),
            {"isi_disposisi": "<p>Disetujui.</p>"},
        )
        self.client.force_login(self.editor)

        response = self.client.get(
            reverse("disposisi:editdisposisi", args=[self.disposisi.pk])
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Belum ada file")
        self.assertNotContains(response, "data-dokumendisposisi=\" /media/")

        update_response = self.client.post(
            reverse("disposisi:editdisposisi", args=[self.disposisi.pk]),
            {
                "tanggal_surat_diterima": "2026-07-17",
                "tanggal_surat": "2026-07-16",
                "nomor_surat": "001/TEST",
                "pengirim": "Pengirim",
                "lampiran": "1",
                "tujuan": "DIR",
                "tembusan": "-",
                "perihal": "Test diperbarui",
            },
        )

        self.assertRedirects(
            update_response,
            reverse("disposisi:detaildisposisi", args=[self.disposisi.pk]),
        )
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.status_pengajuan, "DIBUAT")
        self.assertEqual(self.disposisi.isi_disposisi, "")

    def test_non_director_cannot_decide_online_request(self):
        self.submit_online()

        response = self.client.post(
            reverse("disposisi:decisiononline", args=[self.disposisi.pk]),
            {"keputusan": "SETUJUI"},
        )

        self.assertEqual(response.status_code, 403)
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.status_pengajuan, "DIAJUKAN")

        editor_response = self.client.get(
            reverse("disposisi:isionline", args=[self.disposisi.pk])
        )
        self.assertEqual(editor_response.status_code, 403)

    def test_empty_online_content_does_not_approve(self):
        self.submit_online()
        self.client.force_login(self.director)

        response = self.client.post(
            reverse("disposisi:isionline", args=[self.disposisi.pk]),
            {"isi_disposisi": "<p><br></p>"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Isi disposisi wajib diisi")
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.status_pengajuan, "DIAJUKAN")

    def test_online_content_over_a4_limit_does_not_approve(self):
        self.submit_online()
        self.client.force_login(self.director)

        response = self.client.post(
            reverse("disposisi:isionline", args=[self.disposisi.pk]),
            {"isi_disposisi": f"<p>{'A' * 2401}</p>"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "melebihi batas satu halaman A4")
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.status_pengajuan, "DIAJUKAN")
        self.assertEqual(self.disposisi.isi_disposisi, "")

    def test_approved_online_content_is_read_only(self):
        self.submit_online()
        self.client.force_login(self.director)
        isi_url = reverse("disposisi:isionline", args=[self.disposisi.pk])
        self.client.post(isi_url, {"isi_disposisi": "<p>Mohon ditindaklanjuti.</p>"})
        self.client.force_login(self.editor)

        response = self.client.get(isi_url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Mohon ditindaklanjuti.")
        self.assertNotContains(response, 'role="textbox"')
        self.assertNotContains(response, ">Kirim<")

    def test_processed_request_cannot_be_decided_again(self):
        self.submit_online()
        self.client.force_login(self.director)
        decision_url = reverse(
            "disposisi:decisiononline", args=[self.disposisi.pk]
        )
        self.client.post(
            reverse("disposisi:isionline", args=[self.disposisi.pk]),
            {"isi_disposisi": "<p>Disetujui.</p>"},
        )

        self.client.post(decision_url, {"keputusan": "TOLAK"})

        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.status_pengajuan, "DIISI")
        self.assertFalse(
            self.disposisi.logs.filter(action_log="TOLAK_DISPOSISI").exists()
        )

    def test_unselected_user_cannot_list_or_open_disposition(self):
        self.client.force_login(self.risk_head)

        list_response = self.client.get(reverse("disposisi:disposisi"))
        detail_response = self.client.get(
            reverse("disposisi:detaildisposisi", args=[self.disposisi.pk])
        )
        preview_response = self.client.get(
            reverse("disposisi:previewdisposisi", args=[self.disposisi.pk])
        )

        self.assertEqual(list_response.status_code, 403)
        self.assertEqual(detail_response.status_code, 404)
        self.assertEqual(preview_response.status_code, 404)

    def test_selected_recipient_can_open_shared_document(self):
        self.disposisi.tipe_disposisi = "ONLINE"
        self.disposisi.status_pengajuan = "DIBAGIKAN"
        self.disposisi.save(
            update_fields=["tipe_disposisi", "status_pengajuan", "waktu_diedit"]
        )
        DisposisiRecipient.objects.create(
            disposisi=self.disposisi,
            role=self.accounting_head.role,
        )
        self.client.force_login(self.accounting_head)

        response = self.client.get(
            reverse(
                "disposisi:download_document",
                args=[self.disposisi.pk, "surat-masuk"],
            ),
            HTTP_X_FORWARDED_FOR="203.0.113.10",
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response["X-Accel-Redirect"].startswith("/protected-media/"))
        self.assertIn("attachment", response["Content-Disposition"])
        self.assertIn("private", response["Cache-Control"])
        self.assertIn("no-store", response["Cache-Control"])

    def test_incoming_document_opens_combined_preview(self):
        self.client.force_login(self.editor)
        combined_url = reverse(
            "disposisi:combined_director_document",
            args=[self.disposisi.pk],
        )
        preview_url = reverse(
            "disposisi:preview_document",
            args=[self.disposisi.pk, "surat-masuk"],
        )
        view_url = reverse(
            "disposisi:view_document",
            args=[self.disposisi.pk, "surat-masuk"],
        )
        download_url = reverse(
            "disposisi:download_document",
            args=[self.disposisi.pk, "surat-masuk"],
        )

        detail_response = self.client.get(
            reverse("disposisi:detaildisposisi", args=[self.disposisi.pk])
        )
        preview_response = self.client.get(preview_url)
        inline_response = self.client.get(view_url)

        self.assertContains(detail_response, combined_url)
        self.assertNotContains(detail_response, preview_url)
        self.assertContains(preview_response, view_url)
        self.assertContains(preview_response, download_url)
        self.assertContains(preview_response, "Download")
        self.assertEqual(inline_response.status_code, 200)
        self.assertNotIn("X-Accel-Redirect", inline_response)
        self.assertTrue(
            b"".join(inline_response.streaming_content).startswith(b"%PDF-1.4")
        )
        self.assertIn("inline", inline_response["Content-Disposition"])

    def test_unselected_user_cannot_download_document(self):
        self.client.force_login(self.risk_head)

        for route_name in (
            "preview_document",
            "view_document",
            "download_document",
        ):
            with self.subTest(route_name=route_name):
                response = self.client.get(
                    reverse(
                        f"disposisi:{route_name}",
                        args=[self.disposisi.pk, "surat-masuk"],
                    )
                )
                self.assertEqual(response.status_code, 404)

    def test_list_page_size_is_bounded(self):
        self.client.force_login(self.editor)

        response = self.client.get(
            reverse("disposisi:disposisi"),
            {"limit": "999999999"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["page_limit"], "20")
        self.assertContains(response, 'id="exportSuratMasuk"')
        self.assertContains(response, reverse("disposisi:export_archive"))

    def test_archive_preview_is_available_in_every_list_and_ajax_update(self):
        self.client.force_login(self.editor)
        self.disposisi.perihal = "Preview Surat Masuk"
        self.disposisi.save(update_fields=["perihal"])
        for document_type, route in (
            ("surat_masuk", "disposisi:disposisi"),
            ("nota_dinas", "homepage:notadinas"),
            ("surat_keluar", "homepage:suratkeluar"),
            ("surat_tugas_kuasa", "homepage:surattugaskuasa"),
        ):
            with self.subTest(document_type=document_type):
                subject = f"Preview {document_type}"
                if document_type == "surat_masuk":
                    document = self.disposisi
                    preview_route = "disposisi:combined_director_document"
                else:
                    document = Disposisi.objects.create(
                        document_type=document_type, perihal=subject,
                        tanggal_surat=date(2026, 7, 16), tanggal_surat_diterima=date(2026, 7, 17),
                        source_document_url="https://example.com/dokumen.pdf",
                        source_cover_url="https://example.com/baju.pdf",
                    )
                    preview_route = "disposisi:previewdisposisi"
                letter_archive = document_type in Disposisi.SIMPLE_ARCHIVE_TYPES
                preview_url = document.source_document_url if letter_archive else reverse(preview_route, args=[document.pk])
                list_url = reverse(route)
                page = self.client.get(list_url, HTTP_HOST="archive.localhost")
                self.assertContains(page, 'id="archivePreview"')
                self.assertContains(page, f'href="{preview_url}"')
                self.assertIn("frame-ancestors 'none'", page["Content-Security-Policy"])
                filtered = self.client.get(
                    list_url, {"search": document.perihal},
                    HTTP_HOST="archive.localhost", HTTP_X_REQUESTED_WITH="XMLHttpRequest",
                )
                row = filtered.json()["table"]
                self.assertIn(f'href="{preview_url}"', row)
                if letter_archive:
                    self.assertNotIn('data-preview-cover', row)
                    self.assertNotIn(reverse(preview_route, args=[document.pk]), row)
                else:
                    self.assertIn(f'data-preview-subject="{document.perihal}"', row)
                if document_type == "nota_dinas":
                    self.assertIn('data-preview-source="https://example.com/dokumen.pdf"', row)
                    self.assertIn('data-preview-cover="https://example.com/baju.pdf"', row)
                    embedded = self.client.get(preview_url, {"embedded": "1"}, HTTP_HOST="archive.localhost")
                    self.assertContains(embedded, subject)
                    self.assertEqual(embedded["X-Frame-Options"], "SAMEORIGIN")
                    self.assertIn("frame-ancestors 'self'", embedded["Content-Security-Policy"])

        self.client.force_login(self.risk_head)
        for preview_route in ("disposisi:previewdisposisi", "disposisi:combined_director_document"):
            preview_url = reverse(preview_route, args=[self.disposisi.pk])
            denied = self.client.get(preview_url, {"embedded": "1"}, HTTP_HOST="archive.localhost")
            self.assertEqual(denied.status_code, 404)
            self.assertIn("frame-ancestors 'none'", denied["Content-Security-Policy"])

    def test_archive_rows_highlight_the_current_disposition_handler(self):
        self.client.force_login(self.editor)
        document = self.disposisi
        document.tipe_disposisi = "ONLINE"
        document.tujuan = "DIREKSI"
        reviewed_at = timezone.now()
        stages = (
            ("DIBUAT", "", None, "secretary", "Menunggu Sekretaris"),
            ("DIAJUKAN", "", None, "director", "Menunggu Direktur Utama"),
            ("DIAJUKAN", "Arahan", None, "secretary", "Menunggu Sekretaris"),
            ("DIAJUKAN", "Arahan", reviewed_at, "director", "Menunggu Direktur"),
            ("DIISI", "Arahan", reviewed_at, "secretary", "Menunggu Sekretaris"),
            ("DIBAGIKAN", "Arahan", reviewed_at, "recipient", "Menunggu Penerima Disposisi"),
            ("VERIFIKASI", "Arahan", reviewed_at, "secretary", "Menunggu Persetujuan Sekretaris"),
            ("SELESAI", "Arahan", reviewed_at, None, None),
        )
        for document_type, route in (
            ("surat_masuk", "disposisi:disposisi"),
            ("nota_dinas", "homepage:notadinas"),
        ):
            document.document_type = document_type
            for status, dirut_input, review, handler, label in stages:
                with self.subTest(document_type=document_type, status=status, handler=handler):
                    document.status_pengajuan = status
                    document.isi_disposisi_dirut = dirut_input
                    document.dirut_reviewed_at = review
                    document.save(update_fields=[
                        "document_type", "tipe_disposisi", "tujuan", "status_pengajuan",
                        "isi_disposisi_dirut", "dirut_reviewed_at",
                    ])
                    response = self.client.get(
                        reverse(route), HTTP_HOST="archive.localhost",
                        HTTP_X_REQUESTED_WITH="XMLHttpRequest",
                    )
                    self.assertEqual(response.status_code, 200)
                    row = response.json()["table"]
                    if handler:
                        self.assertIn(f'data-pending-action="{handler}"', row)
                        self.assertRegex(row, rf">\s*{label}\s*<")
                    else:
                        self.assertNotIn("data-pending-action=", row)

    def test_list_filters_by_current_workflow_status_without_sender_filter(self):
        self.disposisi.status_pengajuan = "DIAJUKAN"
        self.disposisi.save(update_fields=["status_pengajuan"])
        completed = self.make_disposisi()
        completed.status_pengajuan = "SELESAI"
        completed.nomor_surat = "002/TEST"
        completed.save(update_fields=["status_pengajuan", "nomor_surat"])
        self.client.force_login(self.editor)

        response = self.client.get(
            reverse("disposisi:disposisi"),
            {"status": "diajukan", "pengirim": "Tidak Ada"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            list(response.context["page_obj"].object_list),
            [self.disposisi],
        )
        self.assertEqual(response.context["selected_status"], "DIAJUKAN")
        self.assertContains(response, "Disposisi Telah Diajukan")
        self.assertContains(response, "Menunggu Persetujuan Sekretaris")
        self.assertNotContains(response, 'id="filterPengirim"')

    def test_surat_masuk_archive_groups_files_and_excel_by_year(self):
        self.disposisi.tipe_disposisi = "ONLINE"
        self.disposisi.status_pengajuan = "DIISI"
        self.disposisi.isi_disposisi = "<p>Mohon <strong>ditindaklanjuti</strong>.</p>"
        self.disposisi.save(
            update_fields=["tipe_disposisi", "status_pengajuan", "isi_disposisi"]
        )
        DisposisiRecipient.objects.create(
            disposisi=self.disposisi,
            role="kadiv_keuangan",
        )
        excluded = self.make_disposisi()
        excluded.tanggal_surat_diterima = date(2025, 8, 1)
        excluded.tanggal_surat = date(2025, 7, 31)
        excluded.nomor_surat = "002/LAIN"
        excluded.perihal = "Tidak ikut ekspor"
        excluded.dokumen_disposisi = SimpleUploadedFile(
            "disposisi.png",
            b"not-a-real-image-but-valid-for-export",
            content_type="image/png",
        )
        excluded.save(
            update_fields=[
                "tanggal_surat_diterima",
                "tanggal_surat",
                "nomor_surat",
                "perihal",
                "dokumen_disposisi",
            ]
        )
        self.client.force_login(self.editor)

        response = self.client.get(reverse("disposisi:export_archive"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/zip")
        self.assertIn("attachment", response["Content-Disposition"])
        self.assertIn(".zip", response["Content-Disposition"])
        self.disposisi.refresh_from_db()
        excluded.refresh_from_db()
        agenda_2026 = self.disposisi.nomor_agenda.replace("/", "-")
        agenda_2025 = excluded.nomor_agenda.replace("/", "-")
        with ZipFile(BytesIO(response.content)) as archive:
            self.assertIsNone(archive.testzip())
            archive_names = set(archive.namelist())
            self.assertIn("Surat Masuk/Daftar-Surat-Masuk.xlsx", archive_names)
            self.assertIn(
                f"Surat Masuk/2026/{agenda_2026}/Dokumen-Surat-Masuk.pdf",
                archive_names,
            )
            self.assertIn(
                f"Surat Masuk/2026/{agenda_2026}/Disposisi.pdf",
                archive_names,
            )
            self.assertIn(
                f"Surat Masuk/2025/{agenda_2025}/Dokumen-Surat-Masuk.pdf",
                archive_names,
            )
            self.assertIn(
                f"Surat Masuk/2025/{agenda_2025}/Disposisi.png",
                archive_names,
            )
            self.assertTrue(
                archive.read(
                    f"Surat Masuk/2026/{agenda_2026}/Disposisi.pdf"
                ).startswith(b"%PDF")
            )
            workbook = load_workbook(BytesIO(
                archive.read("Surat Masuk/Daftar-Surat-Masuk.xlsx")
            ))
        self.assertEqual(
            workbook.sheetnames,
            ["Surat Masuk 2026", "Surat Masuk 2025"],
        )
        detail_sheet = workbook["Surat Masuk 2026"]
        self.assertEqual(detail_sheet.max_row, 5)
        self.assertEqual(detail_sheet["E5"].value, "001/TEST")
        self.assertEqual(detail_sheet["L5"].value, "Disposisi Online")
        self.assertEqual(detail_sheet["N5"].value, "Mohon ditindaklanjuti.")
        self.assertEqual(detail_sheet["O5"].value, "Kepala Divisi Keuangan")
        self.assertEqual(detail_sheet["P5"].value, "PDF")
        self.assertEqual(
            detail_sheet["P5"].hyperlink.target,
            f"2026/{agenda_2026}/Dokumen-Surat-Masuk.pdf",
        )
        self.assertEqual(detail_sheet["Q5"].value, "PDF")
        self.assertEqual(
            detail_sheet["Q5"].hyperlink.target,
            f"2026/{agenda_2026}/Disposisi.pdf",
        )
        self.assertTrue(detail_sheet["T5"].hyperlink.target)
        self.assertEqual(detail_sheet["B5"].number_format, "dd/mm/yyyy")
        self.assertEqual(detail_sheet["A5"].alignment.horizontal, "center")
        self.assertEqual(detail_sheet["J5"].alignment.horizontal, "left")
        self.assertEqual(detail_sheet["N5"].alignment.horizontal, "left")
        self.assertEqual(detail_sheet.auto_filter.ref, "A4:T5")
        self.assertEqual(len(detail_sheet.tables), 0)
        for coordinate in ("A4", "A5", "J5", "N5", "T5"):
            with self.subTest(coordinate=coordinate):
                cell = detail_sheet[coordinate]
                self.assertEqual(cell.border.left.style, "thin")
                self.assertEqual(cell.border.right.style, "thin")
                self.assertEqual(cell.border.top.style, "thin")
                self.assertEqual(cell.border.bottom.style, "thin")
        older_sheet = workbook["Surat Masuk 2025"]
        self.assertEqual(older_sheet["E5"].value, "002/LAIN")
        self.assertEqual(older_sheet["Q5"].value, "IMG")
        self.assertEqual(
            older_sheet["Q5"].hyperlink.target,
            f"2025/{agenda_2025}/Disposisi.png",
        )

        filtered_response = self.client.get(
            reverse("disposisi:export_archive"),
            {"diterima_year": "2026"},
        )
        with ZipFile(BytesIO(filtered_response.content)) as archive:
            filtered_workbook = load_workbook(BytesIO(
                archive.read("Surat Masuk/Daftar-Surat-Masuk.xlsx")
            ))
        self.assertEqual(filtered_workbook.sheetnames, ["Surat Masuk 2026"])

    def test_surat_masuk_archive_export_requires_archive_list_access(self):
        self.client.force_login(self.viewer)

        response = self.client.get(reverse("disposisi:export_archive"))

        self.assertEqual(response.status_code, 403)

    def test_surat_masuk_archive_excel_escapes_formula_like_text(self):
        self.disposisi.pengirim = "=HYPERLINK(\"https://example.invalid\")"
        self.disposisi.save(update_fields=["pengirim"])
        self.client.force_login(self.editor)

        response = self.client.get(reverse("disposisi:export_archive"))
        with ZipFile(BytesIO(response.content)) as archive:
            workbook = load_workbook(
                BytesIO(archive.read("Surat Masuk/Daftar-Surat-Masuk.xlsx")),
                data_only=False,
            )

        self.assertEqual(
            workbook["Surat Masuk 2026"]["F5"].value,
            "'=HYPERLINK(\"https://example.invalid\")",
        )
        self.assertEqual(workbook["Surat Masuk 2026"]["F5"].data_type, "s")

    def test_archive_export_escapes_imported_agenda_and_document_name(self):
        Disposisi.objects.bulk_create([Disposisi(
            tanggal_surat_diterima=date(2026, 7, 18),
            tanggal_surat=date(2026, 7, 18),
            nomor_agenda='=1+1', nomor_surat='IMPORTED',
            pengirim='Pengirim', perihal='Arsip', tujuan='DIR',
            status_pengajuan='ARSIP', is_legacy_import=True,
            source_document_url='https://drive.google.com/open?id=example',
            legacy_data={'document_name': '=HYPERLINK("https://example.invalid")'},
        )])
        self.client.force_login(self.editor)
        response = self.client.get(reverse('disposisi:export_archive'))
        with ZipFile(BytesIO(response.content)) as archive:
            workbook = load_workbook(BytesIO(
                archive.read('Surat Masuk/Daftar-Surat-Masuk.xlsx')
            ), data_only=False)
        row = workbook['Surat Masuk 2026'][5]
        self.assertEqual(row[2].value, "'=1+1")
        self.assertEqual(row[2].data_type, 's')
        self.assertEqual(row[15].value, "'=HYPERLINK(\"https://example.invalid\")")
        self.assertEqual(row[15].data_type, 's')
        self.assertEqual(row[15].hyperlink.target, 'https://drive.google.com/open?id=example')

    def test_surat_masuk_archive_excel_expands_rows_for_long_paragraphs(self):
        self.disposisi.isi_disposisi = (
            "<p>" + ("Uraian aktivitas yang panjang dan perlu dibaca. " * 80) + "</p>"
        )
        self.disposisi.dokumen_disposisi = SimpleUploadedFile(
            "disposisi.pdf",
            b"%PDF-1.4 test",
            content_type="application/pdf",
        )
        self.disposisi.save(
            update_fields=["isi_disposisi", "dokumen_disposisi"]
        )
        self.client.force_login(self.editor)

        response = self.client.get(reverse("disposisi:export_archive"))
        with ZipFile(BytesIO(response.content)) as archive:
            workbook = load_workbook(BytesIO(
                archive.read("Surat Masuk/Daftar-Surat-Masuk.xlsx")
            ))
        detail_sheet = workbook["Surat Masuk 2026"]

        self.assertGreater(detail_sheet.row_dimensions[5].height, 34)
        self.assertLessEqual(detail_sheet.row_dimensions[5].height, 409)

    def test_offline_recipients_must_submit_follow_up_before_approval(self):
        self.upload_offline(["kadiv_akuntansi", "kadiv_keuangan"])
        for user in (self.accounting_head, self.finance_head):
            from homepage.services import inbox_disposisi_for_user
            self.assertTrue(inbox_disposisi_for_user(user).filter(pk=self.disposisi.pk).exists())
            self.client.force_login(user)
            self.client.post(reverse('disposisi:receiveonline', args=[self.disposisi.pk]))
            url = reverse('disposisi:completeonline', args=[self.disposisi.pk])
            self.client.post(url, {})
            recipient = self.disposisi.shared_recipients.get(role=user.role)
            self.assertIsNone(recipient.agreed_at)
            self.client.post(url, {
                'activity_description': 'Menindaklanjuti surat sesuai arahan.',
                'follow_up_result': 'Pemeriksaan selesai.',
                'deadline': (timezone.localdate() + timedelta(days=7)).isoformat(),
            })
            recipient.refresh_from_db()
            self.assertIsNotNone(recipient.agreed_at)
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.status_pengajuan, 'VERIFIKASI')
        self.client.force_login(self.editor)
        self.client.post(reverse('disposisi:approvecomplete', args=[self.disposisi.pk]))
        self.disposisi.refresh_from_db()
        self.assertEqual(self.disposisi.status_pengajuan, 'SELESAI')
