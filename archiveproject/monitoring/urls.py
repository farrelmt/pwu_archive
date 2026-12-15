from django.urls import path

from . import briefings, views
from .models import BriefingEntry

app_name = "monitoring"

urlpatterns = [
    path("", views.board, name="board"),
    path("briefing-pagi/", briefings.briefing_list, {"kind": BriefingEntry.Kind.MORNING}, name="briefing_morning"),
    path("briefing-pagi/ringkasan/", briefings.briefing_morning_summary, name="briefing_morning_summary"),
    path("briefing-pagi/tambah/", briefings.briefing_morning_create, name="briefing_morning_create"),
    path("briefing-pagi/<int:pk>/notulensi/", briefings.briefing_morning_pdf, name="briefing_morning_pdf"),
    path(
        "briefing-pagi/<int:pk>/absensi/", briefings.briefing_attachment,
        {"field_name": "signature_image", "filename_prefix": "absensi"}, name="briefing_signature",
    ),
    path(
        "briefing-pagi/<int:pk>/dokumentasi/", briefings.briefing_attachment,
        {"field_name": "documentation_photo", "filename_prefix": "dokumentasi"}, name="briefing_documentation",
    ),
    path("briefing-sore/", briefings.briefing_list, {"kind": BriefingEntry.Kind.EVENING}, name="briefing_evening"),
    path("briefing/<int:pk>/edit/", briefings.briefing_edit, name="briefing_edit"),
    path("tugas/daftar/", views.assignment_list, name="assignment_list"),
    path("tugas/tambah/", views.assignment_create, name="assignment_create"),
    path("tugas/<uuid:public_id>/", views.assignment_detail, name="assignment_detail"),
    path("tugas/<uuid:public_id>/edit/", views.assignment_edit, name="assignment_edit"),
    path("tugas/<uuid:public_id>/hapus/", views.assignment_delete, name="assignment_delete"),
    path("tugas/<uuid:public_id>/status/", views.assignment_status, name="assignment_status"),
    path("tugas/<uuid:public_id>/langkah/tambah/", views.resolution_add, name="resolution_add"),
    path("tugas/<uuid:public_id>/langkah/<int:entry_pk>/edit/", views.resolution_edit, name="resolution_edit"),
    path("tugas/<uuid:public_id>/langkah/<int:entry_pk>/hapus/", views.resolution_delete, name="resolution_delete"),
    path("tugas/<uuid:public_id>/checklist/grup/tambah/", views.checklist_group_add, name="checklist_group_add"),
    path("tugas/<uuid:public_id>/checklist/grup/<int:group_pk>/edit/", views.checklist_group_edit, name="checklist_group_edit"),
    path("tugas/<uuid:public_id>/checklist/grup/<int:group_pk>/hapus/", views.checklist_group_delete, name="checklist_group_delete"),
    path("tugas/<uuid:public_id>/checklist/grup/<int:group_pk>/tambah/", views.checklist_add, name="checklist_add"),
    path("tugas/<uuid:public_id>/checklist/<int:item_pk>/toggle/", views.checklist_toggle, name="checklist_toggle"),
    path("tugas/<uuid:public_id>/checklist/<int:item_pk>/edit/", views.checklist_edit, name="checklist_edit"),
    path("tugas/<uuid:public_id>/checklist/<int:item_pk>/hapus/", views.checklist_delete, name="checklist_delete"),
]
