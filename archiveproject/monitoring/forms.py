from django import forms
from django.contrib.auth import get_user_model
from django.db.models import Q

from .models import Assignment, ChecklistGroup, ChecklistItem, ResolutionEntry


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
