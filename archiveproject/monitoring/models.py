import uuid
from datetime import time

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone

from accounts.access import DIRECTOR_ARCHIVE_ONLY_ROLES
from accounts.directory import MEMBER_DIVISION_ORDER


BRIEFING_ATTENDANCE_EXCLUSIONS = (
    (models.Q(username__istartswith="umum_") & ~models.Q(
        username__iexact="umum_1", first_name__iexact="Putu Sherlyna", last_name__iexact="Arini Putri",
    ))
    | (models.Q(username__iexact="it_pwu") & ~models.Q(first_name__iexact="Farrel", last_name__iexact="Muhammad Taqi"))
    | models.Q(username__iexact="wirajatim_kso_0")
    | models.Q(username__iexact="wjkso_0")
    | models.Q(division__iexact="Direksi")
    | models.Q(role__in=DIRECTOR_ARCHIVE_ONLY_ROLES)
    | models.Q(username__iexact="direktur")
    | models.Q(username__iexact="direktur_utama")
    | models.Q(username__iexact="akuntansi_3", first_name__iexact="Panji", last_name__iexact="Samudera")
)

MORNING_BRIEFING_TIME = time(8, 15)
MORNING_BRIEFING_LOCATION = (
    "Ruang Rapat PT. Panca Wira Usaha Jawa Timur\n"
    "Jl. Margerejo Indah III No.A-710, Margorejo, Kec. Wonocolo, Kota Surabaya, Jawa Timur, 60238"
)
MORNING_BRIEFING_EVENT = "Briefing Pagi"


def current_month():
    today = timezone.localdate()
    return today.replace(day=1)


def briefing_signature_path(instance, filename):
    return f"monitoring/briefing-signatures/{uuid.uuid4().hex}.{filename.rsplit('.', 1)[-1]}"


def briefing_documentation_path(instance, filename):
    return f"monitoring/briefing-documentation/{uuid.uuid4().hex}.{filename.rsplit('.', 1)[-1]}"


class Assignment(models.Model):
    STATUS_CHOICES = [
        ("todo", "Belum dimulai"),
        ("doing", "Dalam proses"),
        ("done", "Selesai"),
    ]

    title = models.CharField("Tugas", max_length=220)
    public_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    description = models.TextField("Deskripsi", blank=True)
    notes = models.TextField("Keterangan", blank=True)
    month = models.DateField("Bulan kerja", default=current_month)
    start_date = models.DateField("Tanggal mulai")
    due_date = models.DateField("Tenggat waktu")
    division = models.CharField(
        "Divisi", max_length=120,
        choices=[(name, name) for name in MEMBER_DIVISION_ORDER],
    )
    responsible = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        related_name="monitoring_assignments", verbose_name="Penanggung jawab",
    )
    primary_responsibility = models.CharField("Tanggung jawab utama", max_length=220, blank=True)
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default="todo")
    completed_at = models.DateTimeField("Selesai pada", blank=True, null=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        related_name="monitoring_created_assignments",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["due_date", "pk"]
        indexes = [models.Index(fields=["month", "division", "status"], name="monitor_month_div_status")]

    def clean(self):
        if self.month and self.month.day != 1:
            raise ValidationError({"month": "Bulan kerja harus dimulai tanggal 1."})
        if self.start_date and self.due_date and self.due_date < self.start_date:
            raise ValidationError({"due_date": "Tenggat tidak boleh sebelum tanggal mulai."})

    def save(self, *args, **kwargs):
        if self.status == "done" and self.completed_at is None:
            self.completed_at = timezone.now()
        elif self.status != "done":
            self.completed_at = None
        if kwargs.get("update_fields") is not None and "status" in kwargs["update_fields"]:
            kwargs["update_fields"] = set(kwargs["update_fields"]) | {"completed_at"}
        super().save(*args, **kwargs)

    @property
    def is_overdue(self):
        return self.status != "done" and self.due_date < timezone.localdate()

    def __str__(self):
        return self.title


class AssignmentCollaborator(models.Model):
    assignment = models.ForeignKey(Assignment, on_delete=models.CASCADE, related_name="collaborators")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="monitoring_collaborations")
    responsibility = models.CharField("Tanggung jawab", max_length=220)

    class Meta:
        ordering = ["pk"]
        constraints = [models.UniqueConstraint(fields=["assignment", "user"], name="unique_assignment_collaborator")]


class ResolutionEntry(models.Model):
    assignment = models.ForeignKey(Assignment, on_delete=models.CASCADE, related_name="resolution_entries")
    performed_on = models.DateField("Tanggal")
    description = models.TextField("Yang dilakukan", max_length=1000)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        related_name="monitoring_resolution_entries",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-performed_on", "-pk"]

    def __str__(self):
        return f"{self.performed_on}: {self.description[:60]}"


class BriefingEntry(models.Model):
    class Kind(models.TextChoices):
        MORNING = "morning", "Briefing Pagi"
        EVENING = "evening", "Briefing Sore"

    kind = models.CharField(max_length=7, choices=Kind.choices)
    briefing_date = models.DateField("Tanggal briefing")
    author = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        related_name="monitoring_briefing_entries",
    )
    title = models.CharField("Materi", max_length=220, blank=True)
    content = models.TextField(max_length=6000)
    start_time = models.TimeField("Pukul", blank=True, null=True)
    location = models.TextField("Tempat", max_length=500, blank=True)
    event_name = models.CharField("Acara", max_length=220, blank=True)
    attendance_recorded = models.BooleanField(default=False)
    attendees = models.ManyToManyField(
        settings.AUTH_USER_MODEL, related_name="monitoring_briefing_attendance",
        verbose_name="Daftar hadir", blank=True,
    )
    signature_image = models.FileField(
        "Tanda tangan absensi", upload_to=briefing_signature_path, blank=True,
    )
    documentation_photo = models.ImageField(
        "Foto dokumentasi briefing pagi", upload_to=briefing_documentation_path, blank=True,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-briefing_date", "-pk"]
        indexes = [models.Index(fields=["kind", "briefing_date"], name="monitor_briefing_kind_date")]
        constraints = [
            models.UniqueConstraint(
                fields=["briefing_date"], condition=models.Q(kind="morning"),
                name="monitor_one_morning_per_day",
            ),
            models.UniqueConstraint(
                fields=["briefing_date", "author"], condition=models.Q(kind="evening"),
                name="monitor_one_evening_per_person",
            ),
        ]

    def __str__(self):
        return f"{self.get_kind_display()} · {self.briefing_date} · {self.author}"


class ChecklistGroup(models.Model):
    assignment = models.ForeignKey(
        Assignment, on_delete=models.CASCADE, related_name="checklist_groups",
    )
    title = models.CharField("Judul checklist", max_length=120)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "pk"]

    def __str__(self):
        return self.title


class ChecklistItem(models.Model):
    assignment = models.ForeignKey(
        Assignment, on_delete=models.CASCADE, related_name="checklist_items",
    )
    group = models.ForeignKey(
        ChecklistGroup, on_delete=models.CASCADE, related_name="items",
    )
    text = models.CharField("Langkah", max_length=220)
    is_done = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["created_at", "pk"]

    def __str__(self):
        return self.text
