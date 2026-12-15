from django.db import models
from django.contrib.auth.models import AbstractUser
from accounts.directory import MEMBER_DIVISION_ORDER


class SystemUser(AbstractUser):
    phone = models.CharField(max_length=20, blank=True, null=True)
    job_description = models.TextField("Deskripsi pekerjaan", blank=True, max_length=1000)
    division = models.CharField(
        "Divisi", max_length=120, blank=True, default="",
        choices=[("", "Berdasarkan username"), *[(name, name) for name in MEMBER_DIVISION_ORDER]],
    )

    ROLE_CHOICES = [
        ('admin', 'Admin'),
        ('sekretaris', 'Sekretaris'),
        ('kadiv', 'Kepala Divisi'),
        ('direktur', 'Direktur'),
        ('direktur_utama', 'Direktur Utama'),
        ('direktur_umum', 'Direktur'),
        ('kadiv_akuntansi', 'Kepala Divisi Akuntansi'),
        ('kadiv_keuangan', 'Kepala Divisi Keuangan'),
        ('kadiv_risiko', 'Kepala Divisi Manajemen Risiko'),
        ('kadiv_legal_umum', 'Plt. Ketua Divisi Legal dan Umum / Sekretaris Perusahaan'),
        ('kadiv_aset', 'Kepala Divisi Aset'),
        ('kadiv_spi', 'Kepala SPI'),
        ('komite_audit', 'Komite Audit'),
        ('employee', 'Pegawai'),
    ]

    role = models.CharField(max_length=30, choices=ROLE_CHOICES)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    @property
    def can_view_all_archive(self):
        return self.is_superuser or self.role in {'sekretaris', 'kadiv_spi'}

    @property
    def can_view_activity_log(self):
        return self.is_active and self.username == 'it_pwu'

    @property
    def can_edit_disposisi(self):
        return self.is_superuser or self.role == 'sekretaris'

    @property
    def can_approve_disposisi(self):
        return self.is_superuser or self.role in {
            'direktur',
            'direktur_utama',
            'direktur_umum',
        }

    @property
    def can_share_disposisi(self):
        return self.is_superuser or self.role == 'sekretaris'

    def __str__(self):
        return f'{self.username} ({self.get_role_display()})'


class ActivityLog(models.Model):
    CATEGORY_CHOICES = [
        ('AUTH', 'Authentication'),
        ('DISPOSISI', 'Disposisi'),
        ('ACCOUNT', 'Account'),
        ('SYSTEM', 'System'),
        ('KOPERASI', 'Koperasi'),
        ('RISK', 'Manajemen Risiko'),
        ('INVENTORY', 'Inventaris'),
    ]

    actor = models.ForeignKey(
        SystemUser,
        blank=True,
        null=True,
        on_delete=models.SET_NULL,
        related_name='activity_logs',
    )
    actor_username = models.CharField(max_length=150, blank=True)
    category = models.CharField(max_length=20, choices=CATEGORY_CHOICES)
    action = models.CharField(max_length=64)
    description = models.TextField(blank=True)
    target_type = models.CharField(max_length=100, blank=True)
    target_id = models.CharField(max_length=64, blank=True)
    target_label = models.CharField(max_length=255, blank=True)
    metadata = models.JSONField(blank=True, default=dict)
    ip_address = models.GenericIPAddressField(blank=True, null=True)
    user_agent = models.CharField(max_length=512, blank=True)
    success = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-pk']
        indexes = [
            models.Index(fields=['created_at'], name='activity_created_idx'),
            models.Index(fields=['actor', 'created_at'], name='activity_actor_idx'),
            models.Index(fields=['category', 'action'], name='activity_action_idx'),
        ]

    def __str__(self):
        actor = self.actor_username or 'Anonymous'
        return f'{actor} - {self.action} - {self.created_at:%Y-%m-%d %H:%M}'

    @property
    def actor_display_label(self):
        if self.actor is None:
            return self.actor_username or 'Anonymous'
        name = (
            self.actor.get_full_name().strip()
            or self.actor_username
            or self.actor.get_username()
        )
        role = self.actor.get_role_display()
        return f'{name} - {role}' if role else name
