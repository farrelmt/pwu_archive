from collections import defaultdict
from functools import partial
from io import BytesIO
from itertools import groupby
from math import ceil
from operator import attrgetter
from urllib.parse import urlencode

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import UploadedFile
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, Q
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.translation import override
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods, require_safe
from openpyxl import Workbook
from openpyxl.cell import WriteOnlyCell
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

from accounts.directory import MEMBER_DIVISION_ORDER, member_division

from .access import monitor_required
from .briefing_minutes import briefing_minutes_pdf
from .forms import BriefingEntryForm, BriefingFilterForm, BriefingPeriodForm, MorningBriefingForm
from .models import BRIEFING_ATTENDANCE_EXCLUSIONS, BriefingEntry


DIVISION_POSITION = {division: index for index, division in enumerate(MEMBER_DIVISION_ORDER)}


def can_write_briefing(user, kind):
    return kind == BriefingEntry.Kind.EVENING or user.role == "sekretaris" or user.is_superuser


def can_view_briefing_summary(user):
    return user.role == "sekretaris" or user.username == "it_pwu"


def briefing_url(kind):
    return reverse(f"monitoring:briefing_{kind}")


def briefing_filter_data(request):
    data = request.GET.copy()
    if "month" not in data:
        data["month"] = timezone.localdate().strftime("%Y-%m")
    return data


def filter_briefing_period(entries, date, month):
    if date:
        return entries.filter(briefing_date=date)
    if month:
        return entries.filter(briefing_date__year=month.year, briefing_date__month=month.month)
    return entries


def evening_groups(entries):
    for day, day_entries in groupby(entries, key=attrgetter("briefing_date")):
        divisions = defaultdict(list)
        for entry in day_entries:
            divisions[member_division(entry.author)].append(entry)
        ordered_divisions = sorted(
            divisions, key=lambda name: (DIVISION_POSITION.get(name, len(DIVISION_POSITION)), name.casefold()),
        )
        yield day, [(division, divisions[division]) for division in ordered_divisions]


def export_rows(entries, morning):
    entries = entries.iterator(chunk_size=500)
    if morning:
        for entry in entries:
            yield entry, ()
    else:
        for _, divisions in evening_groups(entries):
            for division, members in divisions:
                for entry in members:
                    yield entry, (division,)


def export_briefings(entries, kind, period):
    workbook = Workbook(write_only=True)
    title = BriefingEntry.Kind(kind).label
    sheet = workbook.create_sheet(title)
    sheet.freeze_panes = "A2"
    morning = kind == BriefingEntry.Kind.MORNING
    widths = (15, 32, 24, 76) if morning else (15, 29, 32, 24, 76)
    for column, width in zip("ABCD" if morning else "ABCDE", widths, strict=True):
        sheet.column_dimensions[column].width = width

    edge = Side(style="thin", color="CBDDD5")
    border = Border(left=edge, right=edge, top=edge, bottom=edge)
    alignment = Alignment(wrap_text=True, vertical="top")
    header_font = Font(bold=True, color="FFFFFF")
    header_fill = PatternFill("solid", fgColor="103B3B")
    labels = (
        ("Tanggal", "Nama", "Username", "Ringkasan briefing") if morning
        else ("Tanggal", "Divisi", "Nama", "Username", "Pekerjaan hari ini")
    )
    headers = []
    for label in labels:
        cell = WriteOnlyCell(sheet, value=label)
        cell.font = header_font
        cell.fill = header_fill
        cell.border = border
        headers.append(cell)
    sheet.row_dimensions[1].height = 24
    sheet.append(headers)

    row_number = 1
    for row_number, (entry, division) in enumerate(export_rows(entries, morning), start=2):
        date_cell = WriteOnlyCell(sheet, value=entry.briefing_date)
        date_cell.number_format = "dd/mm/yyyy"
        cells = [date_cell]
        for value in (*division, entry.author.get_full_name() or entry.author.username, entry.author.username, entry.content):
            cell = WriteOnlyCell(sheet, value=ILLEGAL_CHARACTERS_RE.sub("", value))
            cell.data_type = "s"  # Write user-provided values as literal text.
            cells.append(cell)
        for cell in cells:
            cell.alignment = alignment
            cell.border = border
        lines = sum(max(1, ceil(len(line) / 72)) for line in entry.content.splitlines())
        sheet.row_dimensions[row_number].height = min(409, max(22, 14 * lines + 6))
        sheet.append(cells)
    last_column = "D" if morning else "E"
    sheet.auto_filter.ref = f"A1:{last_column}{row_number}"
    output = BytesIO()
    workbook.save(output)
    output.seek(0)
    suffix = f"-{period}" if period else ""
    response = FileResponse(
        output, as_attachment=True,
        filename=f"{title.lower().replace(' ', '-')}{suffix}.xlsx",
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    response["Cache-Control"] = "private, no-store"
    return response


@monitor_required
@never_cache
@require_http_methods(["GET", "POST"])
def briefing_list(request, kind):
    morning = kind == BriefingEntry.Kind.MORNING
    can_write = can_write_briefing(request.user, kind)
    entry_form = None
    duplicate_entry = None
    if request.method == "POST":
        if not can_write:
            raise PermissionDenied
        if morning:
            return redirect("monitoring:briefing_morning_create", preserve_request=True)
        entry_form = BriefingEntryForm(request.POST)
        if entry_form.is_valid():
            date = entry_form.cleaned_data["briefing_date"]
            content = entry_form.cleaned_data["content"]
            entry, created = BriefingEntry.objects.get_or_create(
                kind=kind, briefing_date=date, author=request.user, defaults={"content": content},
            )
            if created:
                messages.success(request, "Catatan briefing berhasil disimpan.")
                return redirect(f"{briefing_url(kind)}?month={date:%Y-%m}")
            duplicate_entry = entry
            entry_form.add_error("briefing_date", "Sudah ada catatan untuk tanggal ini.")
    elif can_write and not morning:
        entry_form = BriefingEntryForm(initial={"briefing_date": timezone.localdate()})

    filter_data = briefing_filter_data(request)
    filters = BriefingFilterForm(filter_data, kind=kind)
    entries = BriefingEntry.objects.filter(kind=kind).select_related("author")
    wants_download = request.method == "GET" and request.GET.get("download") == "xlsx"
    valid_filters = filters.is_valid()
    if valid_filters:
        date = filters.cleaned_data["date"]
        month = filters.cleaned_data["month"]
        author = filters.cleaned_data["author"]
        search = filters.cleaned_data["q"]
        entries = filter_briefing_period(entries, date, month)
        if author:
            entries = entries.filter(author=author)
        if search:
            matches = Q(content__icontains=search)
            if morning:
                matches |= Q(title__icontains=search)
            entries = entries.filter(matches)
        if wants_download:
            period = date.isoformat() if date else month.strftime("%Y-%m") if month else ""
            return export_briefings(entries, kind, period)
    else:
        entries = entries.none()

    days = []
    if morning:
        page = Paginator(entries, 25).get_page(request.GET.get("page"))
    else:
        dates = entries.order_by("-briefing_date").values_list("briefing_date", flat=True).distinct()
        page = Paginator(dates, 10).get_page(request.GET.get("page"))
        daily_entries = list(entries.filter(briefing_date__in=list(page)))
        for entry in daily_entries:
            entry.work_items = [
                line.strip().removeprefix("- ").removeprefix("• ").strip()
                for line in entry.content.splitlines() if line.strip()
            ]
        days = list(evening_groups(daily_entries))

    summary_url = ""
    if morning and can_view_briefing_summary(request.user):
        summary_period = urlencode({name: filter_data.get(name, "") for name in BriefingPeriodForm.base_fields})
        summary_url = f"{reverse('monitoring:briefing_morning_summary')}?{summary_period}"

    return render(request, "monitoring/briefing_list.html", {
        "title": BriefingEntry.Kind(kind).label,
        "morning": morning,
        "can_write": can_write,
        "list_url": briefing_url(kind),
        "summary_url": summary_url,
        "entry_form": entry_form,
        "duplicate_entry": duplicate_entry,
        "filters": filters,
        "filter_query": urlencode({name: filter_data.get(name, "") for name in filters.fields}),
        "page": page,
        "days": days,
    }, status=400 if wants_download and not valid_filters else 200)


@monitor_required
@never_cache
@require_safe
def briefing_morning_summary(request):
    if not can_view_briefing_summary(request.user):
        raise PermissionDenied

    period = BriefingPeriodForm(briefing_filter_data(request))
    context = {"period": period, "period_valid": period.is_valid()}
    if context["period_valid"]:
        roster = get_user_model().objects.filter(is_active=True).exclude(BRIEFING_ATTENDANCE_EXCLUSIONS)
        entries = filter_briefing_period(
            BriefingEntry.objects.filter(kind=BriefingEntry.Kind.MORNING),
            period.cleaned_data["date"], period.cleaned_data["month"],
        )
        briefings = list(entries.annotate(
            recorded_attendance=Count("attendees"),
            roster_attendance=Count("attendees", filter=Q(attendees__in=roster)),
        ).order_by("-briefing_date", "-pk"))
        recorded_count = sum(briefing.attendance_recorded or briefing.recorded_attendance > 0 for briefing in briefings)
        attendees = list(roster.annotate(
            attended_count=Count("monitoring_briefing_attendance", filter=Q(monitoring_briefing_attendance__in=entries)),
        ).order_by("attended_count", "first_name", "last_name", "username"))
        participated_count = sum(user.attended_count > 0 for user in attendees)
        context.update({
            "briefings": briefings,
            "recorded_count": recorded_count,
            "roster_count": len(attendees),
            "participated_count": participated_count,
            "not_participated_count": len(attendees) - participated_count,
            "attendance_rows": [
                {
                    "name": user.get_full_name() or "Nama belum diisi",
                    "division": member_division(user),
                    "attended_count": user.attended_count,
                    "missed_count": recorded_count - user.attended_count,
                }
                for user in attendees
            ] if recorded_count else [],
        })
    return render(request, "monitoring/briefing_morning_summary.html", context)


def save_morning_briefing(form, author):
    data = form.cleaned_data
    saved_files = []
    try:
        with transaction.atomic():
            if form.instance.pk:
                entry = BriefingEntry.objects.select_for_update().get(pk=form.instance.pk)
            else:
                entry, created = BriefingEntry.objects.get_or_create(
                    kind=BriefingEntry.Kind.MORNING, briefing_date=data["briefing_date"],
                    defaults={"author": author, "title": data["title"], "content": data["content"]},
                )
                if not created:
                    return entry, False

            entry.title = data["title"]
            entry.content = data["content"]
            entry.start_time = data["start_time"]
            entry.location = data["location"]
            entry.event_name = data["event_name"]
            entry.attendance_recorded = entry.attendance_recorded or data["attendance_recorded"]
            attendees = data["attendees"]
            if form.instance.pk:
                previous_excluded_attendees = entry.attendees.filter(BRIEFING_ATTENDANCE_EXCLUSIONS)
                attendees = [*attendees, *previous_excluded_attendees]
            entry.attendees.set(attendees)
            for field_name in ("signature_image", "documentation_photo"):
                upload = data[field_name]
                if not isinstance(upload, UploadedFile):
                    continue
                attachment = getattr(entry, field_name)
                previous_name = attachment.name
                attachment.save(upload.name, upload, save=False)
                saved_files.append((attachment.storage, attachment.name))
                if previous_name:
                    transaction.on_commit(partial(attachment.storage.delete, previous_name), robust=True)
            entry.save(update_fields=[
                "title", "content", "start_time", "location", "event_name", "attendance_recorded",
                "signature_image", "documentation_photo", "updated_at",
            ])
            return entry, True
    except Exception:
        for storage, name in saved_files:
            storage.delete(name)
        raise


def morning_briefing_form(request, entry=None):
    submitted = request.method == "POST"
    today = timezone.localdate()
    form = MorningBriefingForm(
        request.POST if submitted else None, request.FILES if submitted else None,
        instance=entry, initial=None if entry else {"briefing_date": today},
    )
    list_url = briefing_url(BriefingEntry.Kind.MORNING)
    editing = entry is not None
    signature_url = reverse("monitoring:briefing_signature", args=[entry.pk]) if entry and entry.signature_image else ""
    documentation_url = (
        reverse("monitoring:briefing_documentation", args=[entry.pk]) if entry and entry.documentation_photo else ""
    )
    duplicate_entry = None
    if submitted and form.is_valid():
        saved_entry, saved = save_morning_briefing(form, request.user)
        if saved:
            message = "Briefing pagi berhasil diperbarui." if editing else "Briefing pagi berhasil disimpan."
            messages.success(request, message)
            return redirect(f"{list_url}?month={saved_entry.briefing_date:%Y-%m}")
        duplicate_entry = saved_entry
        form.add_error("briefing_date", "Sudah ada catatan untuk tanggal ini.")

    if editing:
        list_url = f"{list_url}?month={entry.briefing_date:%Y-%m}"
    with override("id"):
        briefing_day = date_format(entry.briefing_date if editing else today, "l")
    return render(request, "monitoring/briefing_morning_form.html", {
        "page_title": "Ubah Briefing Pagi" if editing else "Tambah Briefing Pagi",
        "entry_form": form,
        "list_url": list_url,
        "duplicate_entry": duplicate_entry,
        "signature_url": signature_url,
        "documentation_url": documentation_url,
        "briefing_day": briefing_day,
        "default_date": today.isoformat(),
    })


@monitor_required
@never_cache
@require_http_methods(["GET", "POST"])
def briefing_morning_create(request):
    if not can_write_briefing(request.user, BriefingEntry.Kind.MORNING):
        raise PermissionDenied
    return morning_briefing_form(request)


@monitor_required
@never_cache
@require_safe
def briefing_morning_pdf(request, pk):
    if not can_write_briefing(request.user, BriefingEntry.Kind.MORNING):
        raise PermissionDenied
    entry = get_object_or_404(BriefingEntry.objects.select_related("author"), pk=pk, kind=BriefingEntry.Kind.MORNING)
    return FileResponse(
        briefing_minutes_pdf(entry), as_attachment=True, content_type="application/pdf",
        filename=f"Notulensi Briefing Pagi {entry.briefing_date:%d%m%y}.pdf",
    )


@monitor_required
@never_cache
@require_safe
def briefing_attachment(request, pk, field_name, filename_prefix):
    if not can_write_briefing(request.user, BriefingEntry.Kind.MORNING):
        raise PermissionDenied
    entry = get_object_or_404(BriefingEntry, pk=pk, kind=BriefingEntry.Kind.MORNING)
    attachment = getattr(entry, field_name)
    if not attachment:
        raise Http404
    try:
        file = attachment.open("rb")
    except FileNotFoundError as exc:
        raise Http404 from exc
    extension = attachment.name.rsplit(".", 1)[-1]
    return FileResponse(file, as_attachment=True, filename=f"{filename_prefix}-{entry.briefing_date}.{extension}")


@monitor_required
@never_cache
@require_http_methods(["GET", "POST"])
def briefing_edit(request, pk):
    entry = get_object_or_404(BriefingEntry.objects.select_related("author"), pk=pk)
    if not can_write_briefing(request.user, entry.kind) or (
        entry.kind == BriefingEntry.Kind.EVENING and entry.author_id != request.user.pk
    ):
        raise PermissionDenied

    if entry.kind == BriefingEntry.Kind.MORNING:
        return morning_briefing_form(request, entry)

    list_url = f"{briefing_url(entry.kind)}?month={entry.briefing_date:%Y-%m}"
    form = BriefingEntryForm(
        request.POST if request.method == "POST" else None, instance=entry,
    )
    if request.method == "POST" and form.is_valid():
        entry.content = form.cleaned_data["content"]
        entry.save(update_fields=["content", "updated_at"])
        messages.success(request, "Catatan briefing berhasil diperbarui.")
        return redirect(list_url)
    return render(request, "monitoring/briefing_edit.html", {
        "title": entry.get_kind_display(), "entry_form": form, "list_url": list_url,
    })
