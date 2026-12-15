from django.db import models, transaction
from django.db.models import Max
from django.core.validators import FileExtensionValidator
from django.core.exceptions import ValidationError
from django.conf import settings
from django.utils import timezone
from django.utils.text import slugify
from django.urls import reverse
import os
from datetime import date

class Disposisi(models.Model):
    DOCUMENT_TYPE_CHOICES = [
        ('surat_masuk', 'Surat Masuk'),
        ('nota_dinas', 'Nota Dinas'),
        ('surat_keluar', 'Surat Keluar'),
        ('surat_tugas_kuasa', 'Surat Tugas/Kuasa'),
    ]
    document_type = models.CharField(
        max_length=20, choices=DOCUMENT_TYPE_CHOICES, default='surat_masuk',
    )

    @property
    def document_label(self):
        return self.get_document_type_display()

    @property
    def missing_letter_upload(self):
        return (
            self.document_type in {'surat_masuk', 'nota_dinas'}
            and not self.dokumen_surat_masuk
        )

    @property
    def missing_completion_documents(self):
        documents = []
        if self.missing_letter_upload:
            documents.append(f'Dokumen {self.document_label}')
        if (
            self.document_type in {'surat_masuk', 'nota_dinas'}
            and self.tipe_disposisi == 'OFFLINE'
            and not self.dokumen_disposisi
        ):
            documents.append('File Disposisi Offline')
        return documents

    @property
    def document_paper_color(self):
        return {
            'surat_masuk': '#fff9c4',
            'nota_dinas': '#d9f0d2',
            'surat_keluar': '#ffffff',
            'surat_tugas_kuasa': '#ffffff',
        }[self.document_type]

    @property
    def print_paper_color(self):
        return self.document_paper_color if self.tipe_disposisi == 'ONLINE' else '#ffffff'

    def get_document_list_url(self):
        return reverse({
            'surat_masuk': 'disposisi:disposisi',
            'nota_dinas': 'homepage:notadinas',
            'surat_keluar': 'homepage:suratkeluar',
            'surat_tugas_kuasa': 'homepage:surattugaskuasa',
        }[self.document_type])

    TIPE_CHOICES = [
        ('BELUM', 'Metode Belum Dipilih'),
        ('ONLINE', 'Disposisi Online'),
        ('OFFLINE', 'Upload Disposisi Fisik (Offline)'),
    ]
    tipe_disposisi = models.CharField(max_length=10, choices=TIPE_CHOICES, default='BELUM')

    TUJUAN_CHOICES = [
        ("DIRUT", "Direktur Utama"),
        ("DIR", "Direktur"),
        ("DIREKSI", "Direksi"),
    ]
    LETTER_SIGNER_CHOICES = TUJUAN_CHOICES[:2]

    STATUS_CHOICES = [
        ("DIBUAT", "Disposisi Telah Dibuat"),
        ("DIAJUKAN", "Disposisi Telah Diajukan"),
        ("DIISI", "Disposisi Telah Diisi"),
        ("DIBAGIKAN", "Disposisi Telah Dibagikan"),
        ("VERIFIKASI", "Menunggu Persetujuan Sekretaris"),
        ("SELESAI", "Disposisi Telah Selesai"),
        ("ARSIP", "Data Arsip"),
        ("TUNGGU_TTD", "Menunggu Tanda Tangan"),
        ("TERIMA_TTD", "Menunggu Penerimaan Sekretaris"),
    ]

    SHARE_ROLE_CHOICES = [
        ('direktur_utama', 'Direktur Utama'),
        ('direktur', 'Direktur'),
        ('direktur_umum', 'Direktur'),
        ('kadiv_akuntansi', 'Kepala Divisi Akuntansi'),
        ('kadiv_keuangan', 'Kepala Divisi Keuangan'),
        ('kadiv_risiko', 'Kepala Divisi Manajemen Risiko'),
        ('kadiv_legal_umum', 'Plt. Ketua Divisi Legal dan Umum / Sekretaris Perusahaan'),
        ('kadiv_aset', 'Kepala Divisi Aset'),
        ('kadiv_spi', 'Kepala SPI'),
        ('wirajatim_kso', 'KSO'),
    ]
    ONLINE_SHARE_ROLE_CHOICES = [
        ('direktur_utama', 'Direktur Utama'),
        ('direktur_umum', 'Direktur'),
        ('kadiv_akuntansi', 'Kepala Divisi Akuntansi'),
        ('kadiv_keuangan', 'Kepala Divisi Keuangan'),
        ('kadiv_risiko', 'Kepala Divisi Manajemen Risiko'),
        ('kadiv_legal_umum', 'Plt. Ketua Divisi Legal dan Umum / Sekretaris Perusahaan'),
        ('kadiv_aset', 'Kepala Divisi Aset'),
        ('kadiv_spi', 'Kepala SPI'),
        ('all_kadiv', 'All Kadiv'),
        ('wirajatim_kso', 'KSO'),
        ('other', 'Lainnya'),
    ]
    DIRECTOR_SUGGEST_ROLE_CHOICES = [
        choice for choice in ONLINE_SHARE_ROLE_CHOICES
        if choice[0] not in {'all_kadiv', 'wirajatim_kso', 'other'}
    ]
    OFFLINE_SHARE_ROLE_CHOICES = [
        ('kadiv_akuntansi', 'Kepala Divisi Akuntansi'),
        ('kadiv_keuangan', 'Kepala Divisi Keuangan'),
        ('kadiv_risiko', 'Kepala Divisi Manajemen Risiko'),
        ('kadiv_legal_umum', 'Plt. Ketua Divisi Legal dan Umum / Sekretaris Perusahaan'),
        ('kadiv_aset', 'Kepala Divisi Aset'),
        ('kadiv_spi', 'Kepala SPI'),
        ('all_kadiv', 'All Kadiv'),
        ('wirajatim_kso', 'KSO'),
        ('other', 'Lainnya'),
    ]
    ALL_KADIV_ROLES = frozenset({
        'kadiv_akuntansi', 'kadiv_keuangan', 'kadiv_risiko',
        'kadiv_legal_umum', 'kadiv_aset',
    })
    INFORMATIONAL_RECIPIENT_ROLES = frozenset({
        'direktur_utama',
        'direktur',
        'direktur_umum',
    })

    BULAN_ROMAWI = ['', 'I', 'II', 'III', 'IV', 'V', 'VI',
                    'VII', 'VIII', 'IX', 'X', 'XI', 'XII']
    AGENDA_CODES = {'surat_masuk': 'SM', 'nota_dinas': 'ND'}
    KLASIFIKASI_CHOICES = [
        ('biasa', 'Biasa'),
        ('penting', 'Penting'),
        ('rahasia', 'Rahasia'),
    ]
    JENIS_SURAT_CHOICES = [
        ('tugas', 'Surat Tugas'),
        ('kuasa', 'Surat Kuasa'),
        ('pernyataan', 'Surat Pernyataan'),
    ]
    SIMPLE_ARCHIVE_TYPES = frozenset({'surat_keluar', 'surat_tugas_kuasa'})

    @classmethod
    def agenda_number(cls, document_type, agenda_id, received_date):
        if document_type in cls.SIMPLE_ARCHIVE_TYPES:
            return agenda_id
        code = cls.AGENDA_CODES.get(document_type)
        middle = f'/{code}' if code else ''
        return (
            f'{agenda_id}{middle}/{cls.BULAN_ROMAWI[received_date.month]}/'
            f'{received_date.year}'
        )

    @classmethod
    def agenda_id(cls, document_type, base_number, sub_count=0):
        base = (
            f'{base_number:03d}'
            if document_type in cls.AGENDA_CODES
            else str(base_number)
        )
        return f'{base}.{sub_count}' if sub_count else base

    def rename_dokumen_surat(instance, filename):
        extension = os.path.splitext(filename)[1]
        agenda_date = instance.tanggal_surat if instance.document_type in Disposisi.SIMPLE_ARCHIVE_TYPES else instance.tanggal_surat_diterima
        tahun = agenda_date.strftime("%Y") if agenda_date else "Tanpa-Tanggal"
        nomor_agenda = instance.nomor_agenda.replace("/", "-")
        nomor_surat = (instance.nomor_surat or instance.nomor_agenda or instance.document_label).replace("/", "_")
        pk = instance.pk

        return f"Disposisi/{tahun}/{pk}/{instance.document_label}/{nomor_surat}{extension}"

    def rename_dokumen_disposisi(instance, filename):
        extension = os.path.splitext(filename)[1]
        agenda_date = instance.tanggal_surat if instance.document_type in Disposisi.SIMPLE_ARCHIVE_TYPES else instance.tanggal_surat_diterima
        tahun = agenda_date.strftime("%Y") if agenda_date else "Tanpa-Tanggal"
        nomor_agenda = instance.nomor_agenda.replace("/", "-")
        nomor_surat = (instance.nomor_surat or instance.nomor_agenda or instance.document_label).replace("/", "_")
        pk = instance.pk

        return f"Disposisi/{tahun}/{pk}/Disposisi/{nomor_surat}{extension}"

    tanggal_surat_diterima = models.DateField(blank=True, null=True)
    id_agenda = models.CharField(max_length=100, blank=True, null=True)
    nomor_agenda = models.CharField(max_length=100, blank=True, default='')
    tanggal_surat = models.DateField(blank=True, null=True)
    nomor_surat = models.CharField(max_length=255)
    klasifikasi = models.CharField(
        max_length=10, choices=KLASIFIKASI_CHOICES, blank=True, default='',
    )
    pengirim = models.CharField(max_length=255)
    kepada = models.CharField(max_length=255, blank=True, default='')
    jenis_surat = models.CharField(max_length=12, choices=JENIS_SURAT_CHOICES, blank=True, default='')
    lampiran = models.CharField(max_length=255)
    tujuan = models.CharField(max_length=20, choices=TUJUAN_CHOICES, blank=True, default='')
    tembusan = models.CharField(max_length=255)
    perihal = models.TextField()
    petunjuk_no_surat_lain = models.TextField(blank=True, default='')
    keterangan = models.TextField(blank=True, default='')
    tujuan_disposisi = models.CharField(max_length=255)
    isi_disposisi = models.TextField(blank=True, default='')
    offline_other_recipient = models.CharField(max_length=255, blank=True, default='')
    isi_disposisi_dirut = models.TextField(blank=True, default='')
    isi_disposisi_dirut_draft = models.TextField(blank=True, default='')
    isi_disposisi_direktur = models.TextField(blank=True, default='')
    dirut_signed_on = models.DateField(blank=True, null=True)
    direktur_signed_on = models.DateField(blank=True, null=True)
    signed_on = models.DateField(blank=True, null=True)
    suggested_recipient_roles = models.JSONField(blank=True, default=list)
    dirut_reviewed_at = models.DateTimeField(blank=True, null=True)
    dirut_reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        blank=True,
        null=True,
        on_delete=models.SET_NULL,
        related_name='reviewed_dirut_dispositions',
    )
    status_pengajuan = models.CharField(max_length=10, choices=STATUS_CHOICES, default="DIBUAT")
    deadline = models.DateField(blank=True, null=True)

    dokumen_surat_masuk = models.FileField(
        upload_to= rename_dokumen_surat,
        validators = [FileExtensionValidator(allowed_extensions=['pdf', 'jpg', 'jpeg', 'png'])],
        blank=True,
        null=True,
    )
    dokumen_disposisi = models.FileField(
        upload_to= rename_dokumen_disposisi,
        validators = [FileExtensionValidator(allowed_extensions=['pdf', 'jpg', 'jpeg', 'png'])],
        blank=True,
        null=True
    )
    source_document_url = models.URLField(blank=True, default='')
    signed_letter = models.FileField(upload_to='signed_letters/', blank=True, null=True)
    source_cover_url = models.URLField(blank=True, default='')
    legacy_data = models.JSONField(blank=True, default=dict)
    is_legacy_import = models.BooleanField(default=False)

    waktu_dibuat = models.DateTimeField(auto_now_add=True)
    waktu_diedit = models.DateTimeField(auto_now=True)

    class Meta:
        indexes = [
            models.Index(
                fields=['-tanggal_surat_diterima', '-id'],
                name='disp_received_pk_idx',
            ),
            models.Index(
                fields=['tipe_disposisi', 'status_pengajuan'],
                name='disp_type_status_idx',
            ),
            models.Index(
                fields=['tujuan', 'status_pengajuan'],
                name='disp_target_status_idx',
            ),
            models.Index(
                fields=['status_pengajuan', 'deadline'],
                name='disp_status_deadline_idx',
            ),
        ]

    def name_dokumen_surat_masuk(self):
        if not self.dokumen_surat_masuk:
            return ''
        filename = os.path.basename(self.dokumen_surat_masuk.name)
        return filename.replace("_", "/")

    def clean(self):
        super().clean()
        if (
            not self.is_legacy_import
            and self.tanggal_surat_diterima
            and self.tanggal_surat
            and self.tanggal_surat_diterima < self.tanggal_surat
        ):
            raise ValidationError({
                'tanggal_surat_diterima': (
                    'Tanggal surat diterima tidak boleh lebih lama dari tanggal surat.'
                )
            })

    def assign_initial_agenda_number(self):
        """Assign only this new record without renumbering existing records."""
        date_field = 'tanggal_surat' if self.document_type in self.SIMPLE_ARCHIVE_TYPES else 'tanggal_surat_diterima'
        received_date = getattr(self, date_field)
        if received_date is None:
            return
        earlier_date_count = (
            Disposisi.objects.filter(
                document_type=self.document_type,
                is_legacy_import=False,
                **{f'{date_field}__year': received_date.year, f'{date_field}__lt': received_date},
            )
            .values(date_field)
            .distinct()
            .count()
        )
        existing_numbers = Disposisi.objects.filter(document_type=self.document_type).exclude(pk=self.pk)
        if self.document_type in self.SIMPLE_ARCHIVE_TYPES:
            existing_numbers = existing_numbers.filter(
                models.Q(tanggal_surat__year=received_date.year)
                | models.Q(tanggal_surat__isnull=True)
            )
        same_date_count = Disposisi.objects.filter(
            document_type=self.document_type,
            is_legacy_import=False,
            **{date_field: received_date},
        ).exclude(pk=self.pk).count()

        base_number = earlier_date_count + 1
        if same_date_count:
            first_agenda_id = (
                Disposisi.objects.filter(
                    document_type=self.document_type,
                    is_legacy_import=False,
                    **{date_field: received_date},
                ).exclude(pk=self.pk).order_by('pk')
                .values_list('id_agenda', flat=True).first()
            )
            first_base = (first_agenda_id or '').split('.', 1)[0]
            if first_base.isdigit():
                base_number = int(first_base)
        while True:
            id_agenda_value = self.agenda_id(
                self.document_type, base_number, same_date_count,
            )
            nomor_agenda_value = self.agenda_number(
                self.document_type, id_agenda_value, received_date,
            )
            if not existing_numbers.filter(nomor_agenda=nomor_agenda_value).exists():
                break
            if same_date_count:
                same_date_count += 1
            else:
                base_number += 1
        updates = dict(
            id_agenda=id_agenda_value,
            nomor_agenda=nomor_agenda_value,
        )
        if self.document_type in self.SIMPLE_ARCHIVE_TYPES:
            updates['nomor_surat'] = id_agenda_value
            self.nomor_surat = id_agenda_value
        Disposisi.objects.filter(pk=self.pk).update(**updates)
        self.id_agenda = id_agenda_value
        self.nomor_agenda = nomor_agenda_value

    @classmethod
    def refresh_agenda_numbers(cls, document_type=None):
        """Recalculate every agenda number in one explicit bulk operation."""
        queryset = cls.objects.filter(is_legacy_import=False)
        if document_type is not None:
            queryset = queryset.filter(document_type=document_type)
        all_disposisi = list(queryset.only(
            'pk', 'document_type', 'tanggal_surat_diterima', 'tanggal_surat', 'id_agenda', 'nomor_agenda', 'nomor_surat',
        ))
        all_disposisi.sort(key=lambda row: (
            row.document_type,
            (row.tanggal_surat if row.document_type in cls.SIMPLE_ARCHIVE_TYPES else row.tanggal_surat_diterima) or date.min,
            row.pk,
        ))
        base_number = 0
        current_date = None
        current_year = None
        current_type = None
        sub_count = 0
        changed = []
        legacy_numbers = cls.objects.filter(
            is_legacy_import=True,
            document_type__in={row.document_type for row in all_disposisi},
        ).values_list('document_type', 'tanggal_surat', 'nomor_agenda')
        used_numbers = {
            (kind, letter_date.year if letter_date and kind in cls.SIMPLE_ARCHIVE_TYPES else None, number)
            for kind, letter_date, number in legacy_numbers
        }
        undated_numbers = {(kind, number) for kind, year, number in used_numbers if year is None}

        for disposisi in all_disposisi:
            received_date = disposisi.tanggal_surat if disposisi.document_type in cls.SIMPLE_ARCHIVE_TYPES else disposisi.tanggal_surat_diterima
            if received_date is None:
                continue
            if received_date.year != current_year or disposisi.document_type != current_type:
                base_number = 0
                current_year = received_date.year
                current_type = disposisi.document_type
                current_date = None
                sub_count = 0

            new_date = received_date != current_date
            if new_date:
                base_number += 1
                current_date = received_date
                sub_count = 0
            else:
                sub_count += 1
            while True:
                id_agenda_value = cls.agenda_id(
                    disposisi.document_type, base_number, sub_count,
                )
                nomor_agenda_value = cls.agenda_number(
                    disposisi.document_type, id_agenda_value, received_date,
                )
                agenda_year = current_year if disposisi.document_type in cls.SIMPLE_ARCHIVE_TYPES else None
                number_key = (disposisi.document_type, agenda_year, nomor_agenda_value)
                if number_key not in used_numbers and (disposisi.document_type, nomor_agenda_value) not in undated_numbers:
                    break
                if new_date and not sub_count:
                    base_number += 1
                else:
                    sub_count += 1
            used_numbers.add(number_key)
            if (
                disposisi.id_agenda != id_agenda_value
                or disposisi.nomor_agenda != nomor_agenda_value
                or disposisi.document_type in cls.SIMPLE_ARCHIVE_TYPES and disposisi.nomor_surat != id_agenda_value
            ):
                disposisi.id_agenda = id_agenda_value
                disposisi.nomor_agenda = nomor_agenda_value
                if disposisi.document_type in cls.SIMPLE_ARCHIVE_TYPES:
                    disposisi.nomor_surat = id_agenda_value
                changed.append(disposisi)

        if changed:
            cls.objects.bulk_update(
                changed,
                ['id_agenda', 'nomor_agenda', 'nomor_surat'],
                batch_size=500,
            )
        return len(changed)

    def save(self, *args, **kwargs):
        is_create = self.pk is None

        old = None
        if self.pk:
            try:
                old = Disposisi.objects.get(pk=self.pk)
            except Disposisi.DoesNotExist:
                old = None

        if is_create:
            file_surat = self.dokumen_surat_masuk
            file_disposisi = self.dokumen_disposisi

            self.dokumen_surat_masuk = None
            self.dokumen_disposisi = None

            with transaction.atomic():
                super().save(*args, **kwargs)  # pk assigned here

                # Now save with file using the correct pk path
                self.dokumen_surat_masuk = file_surat
                self.dokumen_disposisi = file_disposisi
                super().save(update_fields=['dokumen_surat_masuk', 'dokumen_disposisi'])

        else:
            with transaction.atomic():
                super().save(*args, **kwargs)

            if (
                old and self.document_type in self.SIMPLE_ARCHIVE_TYPES
                and not self.is_legacy_import
                and old.tanggal_surat != self.tanggal_surat
            ):
                self.assign_initial_agenda_number()

            if old and old.dokumen_surat_masuk != self.dokumen_surat_masuk:
                if old.dokumen_surat_masuk:
                    old.dokumen_surat_masuk.storage.delete(
                        old.dokumen_surat_masuk.name
                    )

            if old and old.dokumen_disposisi != self.dokumen_disposisi:
                if old.dokumen_disposisi:
                    old.dokumen_disposisi.storage.delete(
                        old.dokumen_disposisi.name
                    )

        if is_create:
            self.assign_initial_agenda_number()

    def __str__(self):
        if self.document_type == 'nota_dinas':
            return f"{self.nomor_agenda} ({self.document_label})"
        return f"{self.nomor_surat} ({self.nomor_agenda})"

    @property
    def requires_letter_signature(self):
        return (
            self.document_type in self.SIMPLE_ARCHIVE_TYPES
            and not self.is_legacy_import
            and self.tujuan in dict(self.LETTER_SIGNER_CHOICES)
        )

    def can_sign_letter(self, user):
        return (
            self.requires_letter_signature
            and self.status_pengajuan == 'TUNGGU_TTD'
            and self.can_be_approved_by(user)
        )

    @property
    def pending_action(self):
        """Return the role group and label for the archive table."""
        if self.requires_letter_signature:
            return {
                'DIBUAT': ('secretary', 'Sekretaris'),
                'TUNGGU_TTD': ('director', self.get_tujuan_display()),
                'TERIMA_TTD': ('secretary', 'Sekretaris'),
            }.get(self.status_pengajuan)
        if self.is_legacy_import or self.document_type in self.SIMPLE_ARCHIVE_TYPES:
            return None

        status = self.status_pengajuan
        if status == 'DIBUAT':
            return 'secretary', 'Sekretaris'
        if self.tipe_disposisi not in {'ONLINE', 'OFFLINE'}:
            return None
        if status in {'DIISI', 'VERIFIKASI'}:
            return 'secretary', 'Sekretaris'
        if status == 'DIBAGIKAN':
            return 'recipient', 'Penerima Disposisi'
        if status == 'DIAJUKAN' and self.tipe_disposisi == 'ONLINE':
            if self.tujuan == 'DIREKSI':
                if not self.isi_disposisi_dirut:
                    return 'director', 'Direktur Utama'
                if not self.dirut_reviewed_at:
                    return 'secretary', 'Sekretaris'
                return 'director', 'Direktur'
            if self.tujuan in {'DIRUT', 'DIR'}:
                return 'director', self.get_tujuan_display()
        return None

    def can_be_approved_by(self, user):
        if not user.is_authenticated:
            return False
        if user.is_superuser:
            return True
        if self.tujuan == 'DIRUT':
            return user.role == 'direktur_utama'
        if self.tujuan == 'DIR':
            return user.role in {'direktur', 'direktur_umum'}
        if self.tujuan == 'DIREKSI':
            return user.role in {
                'direktur_utama',
                'direktur',
                'direktur_umum',
            }
        return False

    def can_fill_online_disposition(self, user):
        """Return whether ``user`` owns the currently active online stage."""
        if not user.is_authenticated:
            return False
        if not (
            self.tipe_disposisi == 'ONLINE'
            and self.status_pengajuan == 'DIAJUKAN'
        ):
            return False
        if self.tujuan != 'DIREKSI':
            return self.can_be_approved_by(user)

        if not self.isi_disposisi_dirut:
            return user.is_superuser or user.role == 'direktur_utama'
        if not self.dirut_reviewed_at:
            return False
        return user.is_superuser or user.role in {'direktur', 'direktur_umum'}

    def can_review_dirut_input(self, user):
        """Return whether Secretary owns the checkpoint after Dirut input."""
        return bool(
            user.is_authenticated
            and user.can_share_disposisi
            and self.tipe_disposisi == 'ONLINE'
            and (
                (
                    self.tujuan == 'DIREKSI'
                    and self.status_pengajuan == 'DIAJUKAN'
                    and self.isi_disposisi_dirut
                )
                or (
                    self.tujuan == 'DIRUT'
                    and self.status_pengajuan == 'DIISI'
                    and self.isi_disposisi
                )
            )
            and not self.dirut_reviewed_at
        )

    def online_input_stage_for(self, user):
        """Identify the field and label for the active director stage."""
        if not self.can_fill_online_disposition(user):
            return None
        if self.tujuan != 'DIREKSI':
            return 'isi_disposisi', self.get_tujuan_display()
        if not self.isi_disposisi_dirut:
            return 'isi_disposisi_dirut', 'Direktur Utama'
        return 'isi_disposisi_direktur', 'Direktur'

    @property
    def direksi_input_complete(self):
        return bool(
            self.isi_disposisi_dirut and self.isi_disposisi_direktur
        )


class DisposisiRecipient(models.Model):
    disposisi = models.ForeignKey(
        Disposisi,
        on_delete=models.CASCADE,
        related_name='shared_recipients',
    )
    role = models.CharField(max_length=30, choices=Disposisi.SHARE_ROLE_CHOICES)
    received_at = models.DateTimeField(blank=True, null=True)
    deadline = models.DateField(blank=True, null=True)
    agreed_at = models.DateTimeField(blank=True, null=True)
    activity_description = models.TextField(blank=True, default='')
    follow_up_result = models.TextField(blank=True, default='')
    completed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        blank=True,
        null=True,
        on_delete=models.SET_NULL,
        related_name='completed_disposisi_recipients',
    )

    @property
    def requires_action(self):
        return self.role not in Disposisi.INFORMATIONAL_RECIPIENT_ROLES

    @property
    def is_deadline_overdue(self):
        return bool(
            self.deadline
            and self.deadline < timezone.localdate()
            and self.agreed_at is None
        )

    class Meta:
        ordering = ['role']
        constraints = [
            models.UniqueConstraint(
                fields=['disposisi', 'role'],
                name='unique_disposisi_recipient_role',
            ),
        ]

    def __str__(self):
        return f"{self.disposisi.nomor_agenda} - {self.get_role_display()}"


class DisposisiLog(models.Model):
    ACTION_CHOICES = [
        ('DIBUAT', 'Telah Dibuat'),
        ('DIEDIT', 'Telah Diedit'),
        ('UPLOAD_DISPOSISI', 'File Telah Di Upload'),
        ('AJUKAN_DISPOSISI', 'Diajukan'),
        ('BATAL_PENGAJUAN', 'Pengajuan Dibatalkan'),
        ('TOLAK_DISPOSISI', 'Pengajuan Ditolak'),
        ('SETUJUI_DISPOSISI', 'Pengajuan Disetujui'),
        ('TINJAU_DIRUT', 'Isi Dirut Ditinjau Sekretaris'),
        ('KEMBALIKAN_DIRUT', 'Isi Dirut Dikembalikan Sekretaris'),
        ('ISI_DISPOSISI', 'Diisi'),
        ('BAGI_DISPOSISI', 'Dibagi'),
        ('TERIMA_DISPOSISI', 'Diterima Penerima'),
        ('AKTIVITAS_PENERIMA', 'Tindak Lanjut Penerima'),
        ('AJUKAN_SELESAI', 'Diajukan ke Sekretaris'),
        ('SELESAI', 'Selesai'),
        ('BATAL_SELESAI', 'Penyelesaian Dibatalkan'),
        ('KEMBALIKAN_TAHAP', 'Kembali ke Tahap Sebelumnya'),
    ]

    disposisi = models.ForeignKey(Disposisi, on_delete=models.CASCADE, related_name='logs')
    user_log = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='userlog' )
    action_log = models.CharField(max_length=20, choices=ACTION_CHOICES, default='DIBUAT')
    keterangan_log = models.TextField(blank=True)
    waktu = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-waktu']

    def __str__(self):
        return f"{self.disposisi.nomor_surat} - {self.action_log}"
