from django import forms
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import UploadedFile
from django.db.models import Case, Q, When
from django.utils import timezone

from accounts.directory import member_division

from .models import (
    BRIEFING_ATTENDANCE_EXCLUSIONS, MORNING_BRIEFING_EVENT, MORNING_BRIEFING_LOCATION,
    MORNING_BRIEFING_TIME, Assignment, BriefingEntry, ChecklistGroup, ChecklistItem, ResolutionEntry,
)


class AssignmentForm(forms.ModelForm):
    class Meta:
        model = Assignment
        fields = ["title", "description", "notes", "month", "start_date", "due_date", "division", "responsible", "primary_responsibility", "status"]
        widgets = {
            "description": forms.Textarea(attrs={"rows": 5}),
            "notes": forms.Textarea(attrs={"rows": 3}),
            "month": forms.DateInput(attrs={"type": "month"}, format="%Y-%m"),
            "start_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "due_date": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
        }
        labels = {
            "title": "Uraian Pekerjaan",
            "start_date": "Mulai",
            "due_date": "Target Penyelesaian",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["month"].input_formats = ["%Y-%m", "%Y-%m-%d"]
        self.fields["primary_responsibility"].widget.attrs.update({
            "placeholder": "Bagian pekerjaan penanggung jawab utama",
            "aria-label": "Tanggung jawab utama",
        })
        self.fields["responsible"].queryset = get_user_model().objects.filter(is_active=True).order_by(
            "first_name", "last_name", "username"
        )
        self.fields["responsible"].label_from_instance = (
            lambda user: f"{user.get_full_name().strip() or user.username} ({user.username})"
        )
        if self.instance.pk and not self.instance.responsible.is_active:
            self.fields["responsible"].queryset = get_user_model().objects.filter(
                pk=self.instance.responsible_id
            ) | self.fields["responsible"].queryset

    def clean_month(self):
        month = self.cleaned_data["month"]
        return month.replace(day=1)


def collaborator_options(assignment=None):
    users = get_user_model().objects.filter(is_active=True)
    if assignment and assignment.pk:
        users = get_user_model().objects.filter(
            Q(is_active=True) | Q(pk__in=assignment.collaborators.values("user_id"))
        )
    return users.order_by("first_name", "last_name", "username")


def validate_collaborators(post, primary_user_id, users):
    user_ids = post.getlist("collaborator_user")
    responsibilities = post.getlist("collaborator_responsibility")
    if len(user_ids) != len(responsibilities) or len(user_ids) > 20:
        return [], "Maksimal 20 penanggung jawab tambahan dapat ditambahkan."
    valid_users = {str(user.pk): user for user in users}
    seen = {str(primary_user_id)}
    rows = []
    for user_id, responsibility in zip(user_ids, responsibilities):
        user_id, responsibility = user_id.strip(), responsibility.strip()
        if not user_id and not responsibility:
            continue
        if not user_id or not responsibility:
            return [], "Pilih pengguna dan isi tanggung jawab untuk setiap orang."
        if user_id not in valid_users:
            return [], "Penanggung jawab tambahan tidak valid."
        if user_id in seen:
            return [], "Setiap penanggung jawab hanya boleh ditambahkan sekali."
        if len(responsibility) > 220:
            return [], "Tanggung jawab maksimal 220 karakter."
        seen.add(user_id)
        rows.append((valid_users[user_id], responsibility))
    return rows, None


class ResolutionEntryForm(forms.ModelForm):
    class Meta:
        model = ResolutionEntry
        fields = ["performed_on", "description"]
        widgets = {
            "performed_on": forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
            "description": forms.Textarea(attrs={"rows": 3, "placeholder": "Tulis pekerjaan yang dilakukan pada tanggal ini"}),
        }

    def clean_description(self):
        description = self.cleaned_data["description"].strip()
        if not description:
            raise forms.ValidationError("Isi pekerjaan yang dilakukan.")
        return description


class BriefingDateInput(forms.DateInput):
    template_name = "monitoring/widgets/briefing_date.html"


class BriefingEntryForm(forms.ModelForm):
    class Meta:
        model = BriefingEntry
        fields = ["briefing_date", "content"]
        widgets = {
            "briefing_date": BriefingDateInput(attrs={"placeholder": "dd/mm/yyyy", "maxlength": 10}, format="%d/%m/%Y"),
            "content": forms.Textarea(attrs={"rows": 5}),
        }
        labels = {"content": "Pekerjaan hari ini"}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        briefing_date = self.fields["briefing_date"]
        briefing_date.disabled = bool(self.instance.pk)
        briefing_date.input_formats = ["%d/%m/%Y", "%Y-%m-%d"]
        briefing_date.error_messages["invalid"] = "Masukkan tanggal yang valid dalam format DD/MM/YYYY."


class BriefingAttendanceWidget(forms.CheckboxSelectMultiple):
    template_name = "monitoring/widgets/briefing_attendance.html"

    def value_from_datadict(self, data, files, name):
        selected = super().value_from_datadict(data, files, name) or []
        prefix = f"{name}_"
        return [*selected, *(
            key.removeprefix(prefix) for key in data if key.startswith(prefix) and data[key] == "participate"
        )]

    def optgroups(self, name, value, attrs=None):
        groups = {}
        for _, options, _ in super().optgroups(name, value, attrs):
            for option in options:
                division = member_division(option["value"].instance)
                groups.setdefault(division, []).append(option)
        divisions = sorted(groups, key=str.casefold)
        return [(division, groups[division], index) for index, division in enumerate(divisions)]


class MorningBriefingForm(BriefingEntryForm):
    image_extensions = {"JPEG": "jpg", "PNG": "png", "WEBP": "webp"}
    attachment_max_bytes = 5_000_000
    start_time = forms.TimeField(
        label="Pukul", required=False, input_formats=["%H.%M", "%H:%M"],
        widget=forms.TimeInput(format="%H:%M", attrs={"type": "time"}),
    )
    attendance_recorded = forms.BooleanField(required=False, initial=True, widget=forms.HiddenInput)

    class Meta(BriefingEntryForm.Meta):
        fields = [
            "briefing_date", "start_time", "location", "event_name", "title", "content",
            "attendees", "attendance_recorded", "signature_image", "documentation_photo",
        ]
        labels = {"briefing_date": "Hari/Tanggal", "title": "Materi Pembahasan", "content": "Kesimpulan"}
        widgets = {
            **BriefingEntryForm.Meta.widgets,
            "location": forms.Textarea(attrs={"rows": 3, "placeholder": MORNING_BRIEFING_LOCATION}),
            "event_name": forms.TextInput(attrs={"placeholder": MORNING_BRIEFING_EVENT}),
            "title": forms.TextInput(attrs={"placeholder": "Briefing pagi"}),
            "attendees": BriefingAttendanceWidget,
            "signature_image": forms.FileInput(attrs={"accept": "application/pdf,image/jpeg,image/png,image/webp"}),
            "documentation_photo": forms.FileInput(attrs={"accept": "image/jpeg,image/png,image/webp"}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["briefing_date"].required = False
        self.initial["attendance_recorded"] = True
        self.initial["start_time"] = self.initial.get("start_time") or MORNING_BRIEFING_TIME
        self.fields["title"].required = not self.instance.pk or bool(self.instance.title)
        self.fields["attendees"].queryset = get_user_model().objects.exclude(
            BRIEFING_ATTENDANCE_EXCLUSIONS,
        ).order_by(
            Case(When(Q(role="kadiv") | Q(role__startswith="kadiv_"), then=0), default=1),
            "first_name", "last_name", "username",
        )
        if not self.instance.pk and not self.is_bound:
            self.initial["attendees"] = self.fields["attendees"].queryset.values_list("pk", flat=True)
        self.fields["attendees"].label_from_instance = lambda user: user.get_full_name() or "Nama belum diisi"
        self.fields["signature_image"].help_text = "PDF, JPG, PNG, atau WebP. Maksimal 5 MB."
        self.fields["documentation_photo"].help_text = "JPG, PNG, atau WebP. Maksimal 5 MB."

    def clean_briefing_date(self):
        return self.cleaned_data["briefing_date"] or timezone.localdate()

    def clean_start_time(self):
        return self.cleaned_data["start_time"] or MORNING_BRIEFING_TIME

    def clean_location(self):
        return self.cleaned_data["location"] or MORNING_BRIEFING_LOCATION

    def clean_event_name(self):
        return self.cleaned_data["event_name"] or MORNING_BRIEFING_EVENT

    def clean_signature_image(self):
        upload = self.cleaned_data["signature_image"]
        if not isinstance(upload, UploadedFile):
            return upload
        self.validate_attachment_size(upload)
        if upload.read(5) == b"%PDF-":
            upload.seek(max(0, upload.size - 1024))
            valid_trailer = upload.read().rstrip().endswith(b"%%EOF")
            upload.seek(0)
            if not valid_trailer:
                raise forms.ValidationError("Isi file bukan PDF yang valid.")
            upload.name = "absensi.pdf"
            return upload
        upload.seek(0)
        image = forms.ImageField().to_python(upload)
        return self.name_briefing_photo(image, "absensi")

    def clean_documentation_photo(self):
        image = self.cleaned_data["documentation_photo"]
        if not isinstance(image, UploadedFile):
            return image
        self.validate_attachment_size(image)
        return self.name_briefing_photo(image, "dokumentasi")

    def validate_attachment_size(self, upload):
        if upload.size > self.attachment_max_bytes:
            raise forms.ValidationError("Ukuran lampiran maksimal 5 MB.")

    def name_briefing_photo(self, image, filename):
        extension = self.image_extensions.get(image.image.format)
        if not extension:
            raise forms.ValidationError("Gunakan foto berformat JPG, PNG, atau WebP.")
        image.name = f"{filename}.{extension}"
        return image


class BriefingPeriodForm(forms.Form):
    month = forms.DateField(
        label="Bulan", required=False, input_formats=["%Y-%m"],
        widget=forms.DateInput(attrs={"type": "month"}, format="%Y-%m"),
    )
    date = forms.DateField(
        label="Tanggal", required=False, input_formats=["%Y-%m-%d"],
        widget=forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d"),
    )


class BriefingFilterForm(BriefingPeriodForm):
    author = forms.ModelChoiceField(
        label="Pengguna", required=False, queryset=get_user_model().objects.none(),
        empty_label="Semua pengguna",
    )
    q = forms.CharField(
        label="Cari isi catatan", required=False, max_length=200, widget=forms.SearchInput,
    )

    def __init__(self, *args, kind, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["author"].queryset = get_user_model().objects.filter(
            pk__in=BriefingEntry.objects.filter(kind=kind).values("author_id")
        ).order_by("first_name", "last_name", "username")
        self.fields["author"].label_from_instance = lambda user: (
            f"{user.get_full_name()} ({user.username})" if user.get_full_name() else user.username
        )


class ChecklistStepsForm(forms.Form):
    steps = forms.CharField(
        label="Tugas checklist",
        widget=forms.Textarea(attrs={"rows": 3, "aria-label": "Tugas checklist baru"}),
    )

    def clean_steps(self):
        steps = [line.strip() for line in self.cleaned_data["steps"].splitlines() if line.strip()]
        if not steps:
            raise forms.ValidationError("Tulis minimal satu tugas checklist.")
        if len(steps) > 20:
            raise forms.ValidationError("Maksimal 20 tugas checklist sekali tambah.")
        if any(len(step) > 220 for step in steps):
            raise forms.ValidationError("Setiap tugas checklist maksimal 220 karakter.")
        return steps


class ChecklistItemEditForm(forms.ModelForm):
    class Meta:
        model = ChecklistItem
        fields = ["text"]

    def clean_text(self):
        text = self.cleaned_data["text"].strip()
        if not text:
            raise forms.ValidationError("Tugas checklist tidak boleh kosong.")
        return text


class ChecklistGroupForm(forms.ModelForm):
    class Meta:
        model = ChecklistGroup
        fields = ["title"]

    def clean_title(self):
        title = self.cleaned_data["title"].strip()
        if not title:
            raise forms.ValidationError("Judul checklist tidak boleh kosong.")
        return title
