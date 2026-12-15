import mimetypes
import re
from urllib.parse import quote
import os
from io import BytesIO
from math import ceil
from zipfile import ZIP_DEFLATED, ZipFile

from django.shortcuts import render, get_object_or_404, redirect
from django.core.exceptions import PermissionDenied
from django.core.files.base import ContentFile
from django.core.cache import cache
from django.core.paginator import Paginator
from django.http import FileResponse, Http404, JsonResponse, HttpResponse, HttpResponseBadRequest
from django.conf import settings
from django.template.loader import render_to_string
from django.db import transaction
from django.db.models import Case, DecimalField, F, Max, Q, Value, When
from django.db.models.functions import Cast, StrIndex, Substr
from django.urls import reverse
from django.utils.html import strip_tags
from .models import Disposisi, DisposisiLog, DisposisiRecipient
from .forms import (
    DisposisiForm,
    ImportedArchiveForm,
    DisposisiUploadForm,
    DisposisiLetterUploadForm,
    LetterSignatureForm,
    OnlineDisposisiIsiForm,
    RecipientActivityForm,
    ShareDisposisiForm,
    OfflineShareDisposisiForm,
)
from .decorators import disposisi_director_required, disposisi_editor_required
from .access import recipient_role_for_user, visible_disposisi_for_user
from .notifications import send_disposition_shared_notifications
from .letter_pdf import add_signature, letter_pdf_bytes, open_letter_pdf, render_signature_page
from datetime import datetime
from collections import defaultdict
from django.utils import timezone
from django.utils.timezone import localtime
from django.contrib import messages
from weasyprint import HTML
from pypdfium2 import PdfiumError
from pypdf import PdfReader, PdfWriter
from pypdf.errors import PdfReadError
from django.contrib.auth.decorators import login_required
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_GET, require_POST, require_http_methods
from django.utils.http import content_disposition_header
from accounts.audit import record_activity
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter


def notify_shared_recipients(request, disposisi, selected_roles):
    queued_count, failed_count = send_disposition_shared_notifications(
        request=request,
        disposisi=disposisi,
        recipient_roles=selected_roles,
    )
    if failed_count:
        messages.warning(
            request,
            'Email notifikasi belum dapat dimasukkan ke antrean. '
            'Disposisi tetap berhasil dibagikan dan dapat dibuka di inbox.',
        )
    return queued_count


def _document_type(value):
    return value if value in dict(Disposisi.DOCUMENT_TYPE_CHOICES) else 'surat_masuk'


def _document_label(value):
    return dict(Disposisi.DOCUMENT_TYPE_CHOICES)[_document_type(value)]


def _document_list_url(value):
    return {
        'surat_masuk': 'disposisi:disposisi',
        'nota_dinas': 'homepage:notadinas',
        'surat_keluar': 'homepage:suratkeluar',
        'surat_tugas_kuasa': 'homepage:surattugaskuasa',
    }[_document_type(value)]


def _filtered_disposisi_queryset(request, document_type='surat_masuk'):
    search = request.GET.get('search', '')
    surat_day = request.GET.get('surat_day')
    surat_month = request.GET.get('surat_month')
    surat_year = request.GET.get('surat_year')
    diterima_day = request.GET.get('diterima_day')
    diterima_month = request.GET.get('diterima_month')
    diterima_year = request.GET.get('diterima_year')

    tujuan = request.GET.get('tujuan')
    status = request.GET.get('status', '').strip().upper()
    status_choices = dict(Disposisi.STATUS_CHOICES)
    if status not in status_choices:
        status = ''

    sort_fields = {
        'tsd': 'tanggal_surat_diterima',
        'ts': 'tanggal_surat',
        'na': 'nomor_agenda',
    }

    is_letter_archive = document_type in Disposisi.SIMPLE_ARCHIVE_TYPES
    default_sort = 'na' if is_letter_archive else 'tsd'
    default_order = 'asc' if is_letter_archive else 'desc'
    sort = request.GET.get('sort', default_sort)
    if sort not in sort_fields or (is_letter_archive and sort == 'tsd'):
        sort = default_sort
    order = request.GET.get('order', default_order)
    if order not in {'asc', 'desc'}:
        order = default_order

    data = visible_disposisi_for_user(request.user).filter(document_type=document_type)
    if is_letter_archive and sort == 'na':
        # A suffix is an integer sequence, so 1.10 follows 1.2.
        dot = StrIndex('nomor_agenda', Value('.'))
        numeric_type = DecimalField(max_digits=100, decimal_places=0)
        base = Case(
            When(nomor_agenda__regex=r'^[0-9]+$', then=Cast('nomor_agenda', numeric_type)),
            When(nomor_agenda__regex=r'^[0-9]+\.[0-9]+$',
                 then=Cast(Substr('nomor_agenda', 1, dot - 1), numeric_type)),
            output_field=numeric_type,
        )
        suffix = Case(
            When(nomor_agenda__regex=r'^[0-9]+\.[0-9]+$',
                 then=Cast(Substr('nomor_agenda', dot + 1), numeric_type)),
            default=Value(0), output_field=numeric_type,
        )
        data = data.alias(agenda_base=base, agenda_suffix=suffix)
        number_order = F('agenda_base')
        suffix_order = F('agenda_suffix')
        if order == 'asc':
            data = data.order_by(number_order.asc(nulls_last=True), suffix_order.asc(), '-tanggal_surat', 'pk')
        else:
            data = data.order_by(number_order.desc(nulls_last=True), suffix_order.desc(), '-tanggal_surat', 'pk')
    else:
        prefix = '-' if order == 'desc' else ''
        data = data.order_by(f'{prefix}{sort_fields[sort]}', f'{prefix}pk')

    SEARCH_FIELDS = [
        'tanggal_surat_diterima',
        'nomor_agenda',
        'tanggal_surat',
        'pengirim',
        'lampiran',
        'tembusan',
        'perihal',
        'tujuan',
    ]
    if document_type != 'nota_dinas':
        SEARCH_FIELDS.append('nomor_surat')
    if document_type == 'surat_keluar':
        SEARCH_FIELDS = [field for field in SEARCH_FIELDS if field not in {'tanggal_surat_diterima', 'tujuan'}]
        SEARCH_FIELDS.extend(['klasifikasi', 'petunjuk_no_surat_lain', 'keterangan'])
    elif document_type == 'surat_tugas_kuasa':
        SEARCH_FIELDS = [field for field in SEARCH_FIELDS if field not in {'tanggal_surat_diterima', 'tujuan', 'lampiran', 'tembusan'}]
        SEARCH_FIELDS.extend(['kepada', 'jenis_surat', 'petunjuk_no_surat_lain', 'keterangan'])

    TUJUAN_MAP = {
        "direktur utama": "DIRUT",
        "dirut": "DIRUT",
        "direktur": "DIR",
        "dir": "DIR",
        "direksi": "DIREKSI",
    }

    STATUS_MAP = {
        "belum": "BELUM",
        "belum diajukan": "BELUM",
        "sudah": "SUDAH",
        "sudah diajukan": "SUDAH",
    }

    DATE_FORMATS = [
        "%Y-%m-%d",  # 2025-01-30
        "%d-%m-%Y",  # 30-01-2025
    ]

    if search:
        query = Q()
        for field in SEARCH_FIELDS:
            query |= Q(**{f"{field}__icontains": search})

        parsed_date = None
        for fmt in DATE_FORMATS:
            try:
                parsed_date = datetime.strptime(search, fmt)
                break
            except ValueError:
                continue

        # Search date with dd-mm-yy or yy-mm-dd
        if parsed_date:
            query |= Q(tanggal_surat_diterima=parsed_date)
            query |= Q(tanggal_surat=parsed_date)

        search_lower = search.lower()
        if document_type not in Disposisi.SIMPLE_ARCHIVE_TYPES and search_lower in TUJUAN_MAP:
            query |= Q(tujuan=TUJUAN_MAP[search_lower])

        if search_lower in STATUS_MAP:
            query |= Q(status=STATUS_MAP[search_lower])

        data = data.filter(query)

    # search_lower = search.lower()
    # if search_lower in TUJUAN_MAP:
    #     data = data.filter(tujuan=TUJUAN_MAP[search_lower])

    #Use Filter
    if surat_year:
        data = data.filter(tanggal_surat__year=surat_year)

    if surat_month:
        data = data.filter(tanggal_surat__month=surat_month)

    if surat_day:
        data = data.filter(tanggal_surat__day=surat_day)

    if diterima_year and document_type not in Disposisi.SIMPLE_ARCHIVE_TYPES:
        data = data.filter(tanggal_surat_diterima__year=diterima_year)

    if diterima_month and document_type not in Disposisi.SIMPLE_ARCHIVE_TYPES:
        data = data.filter(tanggal_surat_diterima__month=diterima_month)

    if diterima_day and document_type not in Disposisi.SIMPLE_ARCHIVE_TYPES:
        data = data.filter(tanggal_surat_diterima__day=diterima_day)

    if tujuan and document_type not in Disposisi.SIMPLE_ARCHIVE_TYPES:
        data = data.filter(tujuan=tujuan)

    if status:
        data = data.filter(status_pengajuan=status)

    return data, search, status, sort, order


@login_required
@never_cache
def list_disposisi(request, document_type='surat_masuk'):
    if not request.user.can_view_all_archive:
        raise PermissionDenied

    document_type = _document_type(document_type)
    data, search, status, sort, order = _filtered_disposisi_queryset(request, document_type)

    try:
        page_limit = int(request.GET.get('limit', 20))
    except ValueError:
        page_limit = 20
    if page_limit not in {20, 50, 100}:
        page_limit = 20

    try:
        page_number = int(request.GET.get('page', 1))
    except ValueError:
        page_number = 1

    paginator = Paginator(data, page_limit)
    page_obj = paginator.get_page(page_number)

    context = {
        'page_obj': page_obj,
        'page_limit': str(page_limit),
        'search': search,
        'status_choices': Disposisi.STATUS_CHOICES,
        'selected_status': status,
        'selected_sort': sort,
        'selected_order': order,
        'is_letter_archive': document_type in Disposisi.SIMPLE_ARCHIVE_TYPES,
        'document_type': document_type,
        'document_label': _document_label(document_type),
        'document_list_url': reverse(_document_list_url(document_type)),
        'excel_import_count': Disposisi.objects.filter(
            document_type=document_type, is_legacy_import=True,
        ).count(),
        'excel_import_total': Disposisi.objects.filter(
            is_legacy_import=True,
        ).count(),
    }

    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        table_html = render_to_string('partials/disposisi_table.html', context, request=request)
        pagination_html = render_to_string('partials/disposisi_pagination.html', context, request=request)

        return JsonResponse({
            'table': table_html,
            'pagination': pagination_html,
        })

    return render(request, 'disposisi.html', context)


def _style_export_sheet(
    worksheet,
    header_row,
    widths,
    left_aligned_columns=(),
):
    dark_blue = '172554'
    light_blue = 'DBEAFE'
    thin_gray = Side(style='thin', color='CBD5E1')
    table_border = Border(
        left=thin_gray,
        right=thin_gray,
        top=thin_gray,
        bottom=thin_gray,
    )
    left_aligned_columns = set(left_aligned_columns)

    worksheet.freeze_panes = f'A{header_row + 1}'
    worksheet.sheet_view.showGridLines = False
    worksheet.row_dimensions[1].height = 28

    for cell in worksheet[1]:
        cell.fill = PatternFill('solid', fgColor=dark_blue)
        cell.font = Font(color='FFFFFF', bold=True, size=14)
        cell.alignment = Alignment(horizontal='center', vertical='center')

    for cell in worksheet[header_row]:
        cell.fill = PatternFill('solid', fgColor=light_blue)
        cell.font = Font(color=dark_blue, bold=True)
        cell.alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)
        cell.border = table_border

    for row in worksheet.iter_rows(
        min_row=header_row + 1,
        max_row=worksheet.max_row,
        min_col=1,
        max_col=len(widths),
    ):
        wrapped_line_count = 1
        for cell in row:
            cell.border = table_border
            cell.alignment = Alignment(
                horizontal=(
                    'left'
                    if cell.column in left_aligned_columns
                    else 'center'
                ),
                vertical='center',
                wrap_text=True,
            )
            if cell.column in left_aligned_columns:
                column_width = max(int(widths[cell.column - 1]), 1)
                text_lines = str(cell.value or '').splitlines() or ['']
                wrapped_line_count = max(
                    wrapped_line_count,
                    sum(
                        max(1, ceil(len(line) / column_width))
                        for line in text_lines
                    ),
                )
        worksheet.row_dimensions[row[0].row].height = min(
            409,
            max(34, wrapped_line_count * 15 + 8),
        )

    for index, width in enumerate(widths, start=1):
        worksheet.column_dimensions[get_column_letter(index)].width = width

    worksheet.row_dimensions[header_row].height = 34
    worksheet.auto_filter.ref = f'A{header_row}:{get_column_letter(len(widths))}{worksheet.max_row}'


def _excel_safe_text(value):
    text = str(value or '')
    if text.startswith(('=', '+', '-', '@')):
        return f"'{text}"
    return text


def _excel_document_label(document):
    extension = os.path.splitext(document.name)[1].lower()
    return 'PDF' if extension == '.pdf' else 'IMG'


_INVALID_ARCHIVE_COMPONENT = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def _safe_archive_component(value, fallback):
    component = _INVALID_ARCHIVE_COMPONENT.sub('-', str(value or '')).strip(' .')
    return component or fallback


def _document_extension(document):
    return os.path.splitext(document.name)[1].lower() or '.bin'


def _stored_document_bytes(document):
    try:
        with document.open('rb') as source:
            return source.read()
    except (OSError, ValueError):
        return None


@login_required
@never_cache
@require_GET
def export_disposisi_archive(request):
    if not request.user.can_view_all_archive:
        raise PermissionDenied
    document_type = _document_type(request.GET.get('document_type'))
    document_label = _document_label(document_type)
    archive_root = document_label.replace('/', '-')
    archive_stem = archive_root.replace(' ', '-')

    disposisi_list = list(
        _filtered_disposisi_queryset(request, document_type)[0].prefetch_related(
            'shared_recipients',
        )
    )
    disposisi_by_year = defaultdict(list)
    for disposisi in disposisi_list:
        archive_date = disposisi.tanggal_surat if document_type in Disposisi.SIMPLE_ARCHIVE_TYPES else disposisi.tanggal_surat_diterima
        year = archive_date.year if archive_date else None
        disposisi_by_year[year].append(disposisi)

    workbook = Workbook()
    workbook.remove(workbook.active)
    archive_entries = []
    used_archive_folders = set()
    generated_at = localtime(timezone.now()).replace(tzinfo=None)
    show_letter_number = document_type != 'nota_dinas'
    is_letter_archive = document_type in Disposisi.SIMPLE_ARCHIVE_TYPES
    secondary_document_header = 'Surat Bertanda Tangan' if is_letter_archive else 'Dokumen Disposisi'
    detail_headers = ([
        'No', 'Nomor Agenda', 'Tanggal Surat', 'No Surat', 'Dari', 'Kepada',
        'Jenis Surat', 'Perihal', 'Pembuat Surat', 'Pengirim Surat', 'Status',
        f'Dokumen {document_label}', secondary_document_header, 'Waktu Dibuat', 'Waktu Diedit', 'Link Detail',
    ] if document_type == 'surat_tugas_kuasa' else [
        'No', 'Nomor Agenda', 'Tanggal Surat', 'Nomor Surat', 'Klasifikasi',
        'Kepada Yth.', 'Lampiran', 'Tembusan', 'Perihal',
        'Pembuat Surat', 'Pengirim Surat', 'Status',
        f'Dokumen {document_label}', secondary_document_header, 'Waktu Dibuat', 'Waktu Diedit', 'Link Detail',
    ] if document_type == 'surat_keluar' else [
        'No', 'Tanggal Diterima', 'Nomor Agenda', 'Tanggal Surat',
        *(['Nomor Surat'] if show_letter_number else []),
        'Pengirim', 'Lampiran', 'Tujuan', 'Tembusan',
        'Perihal', 'Tujuan Disposisi', 'Metode Disposisi', 'Status',
        'Isi Disposisi', 'Dibagikan Kepada', f'Dokumen {document_label}',
        'Dokumen Disposisi', 'Waktu Dibuat', 'Waktu Diedit', 'Link Detail',
    ])
    yearly_groups = [
        (year, disposisi_by_year[year])
        for year in sorted(disposisi_by_year, key=lambda item: (item is not None, item or 0), reverse=True)
    ]
    if not yearly_groups:
        yearly_groups = [(None, [])]

    for year, yearly_disposisi in yearly_groups:
        sheet_suffix = str(year) if year is not None else ''
        worksheet = workbook.create_sheet(
            f'{archive_root} {sheet_suffix}'.strip()
        )
        worksheet.append([
            f'DETAIL {document_label.upper()} {sheet_suffix}'.strip()
        ])
        worksheet.merge_cells(
            start_row=1,
            start_column=1,
            end_row=1,
            end_column=len(detail_headers),
        )
        worksheet.append(['Diekspor pada', generated_at])
        worksheet['B2'].number_format = 'dd/mm/yyyy hh:mm'
        worksheet.append([])
        worksheet.append(detail_headers)

        for number, disposisi in enumerate(yearly_disposisi, start=1):
            agenda_folder = _safe_archive_component(
                disposisi.nomor_agenda,
                f'Agenda-{disposisi.pk}',
            )
            relative_folder = f'{year or "Tanpa-Tanggal"}/{agenda_folder}'
            if relative_folder.casefold() in used_archive_folders:
                agenda_folder = f'{agenda_folder}-{disposisi.pk}'
                relative_folder = f'{year or "Tanpa-Tanggal"}/{agenda_folder}'
            used_archive_folders.add(relative_folder.casefold())

            incoming_document_path = None
            incoming_document_label = 'Tidak tersedia'
            incoming_document_bytes = _stored_document_bytes(
                disposisi.dokumen_surat_masuk
            )
            if incoming_document_bytes is not None:
                incoming_document_label = _excel_document_label(
                    disposisi.dokumen_surat_masuk
                )
                incoming_document_path = (
                    f'{relative_folder}/Dokumen-{archive_stem}'
                    f'{_document_extension(disposisi.dokumen_surat_masuk)}'
                )
                archive_entries.append((
                    f'{archive_root}/{incoming_document_path}',
                    incoming_document_bytes,
                ))
            elif disposisi.source_document_url:
                incoming_document_label = (
                    disposisi.legacy_data.get('document_name') or 'Google Drive'
                )

            disposition_document_path = None
            disposition_document_label = 'Tidak tersedia'
            if is_letter_archive:
                disposition_document_bytes = _stored_document_bytes(disposisi.signed_letter)
                if disposition_document_bytes is not None:
                    disposition_document_label = _excel_document_label(disposisi.signed_letter)
                    disposition_document_path = (
                        f'{relative_folder}/Surat-Bertanda-Tangan'
                        f'{_document_extension(disposisi.signed_letter)}'
                    )
            elif disposisi.dokumen_disposisi:
                disposition_document_bytes = _stored_document_bytes(
                    disposisi.dokumen_disposisi
                )
                if disposition_document_bytes is not None:
                    disposition_document_label = _excel_document_label(
                        disposisi.dokumen_disposisi
                    )
                    disposition_document_path = (
                        f'{relative_folder}/Disposisi'
                        f'{_document_extension(disposisi.dokumen_disposisi)}'
                    )
            elif not disposisi.is_legacy_import:
                disposition_document_bytes = _render_disposisi_pdf(
                    request,
                    disposisi,
                )
                disposition_document_label = 'PDF'
                disposition_document_path = f'{relative_folder}/Disposisi.pdf'
            if disposition_document_path and disposition_document_bytes is not None:
                archive_entries.append((
                    f'{archive_root}/{disposition_document_path}',
                    disposition_document_bytes,
                ))

            recipient_names = ', '.join(
                recipient.get_role_display()
                for recipient in disposisi.shared_recipients.all()
            )
            if disposisi.offline_other_recipient:
                recipient_names = ', '.join(filter(None, [
                    recipient_names, disposisi.offline_other_recipient,
                ]))
            if disposisi.tujuan == 'DIREKSI':
                isi_disposisi = '\n'.join(filter(None, [
                    'Direktur Utama: ' + ' '.join(strip_tags(
                        disposisi.isi_disposisi_dirut or ''
                    ).split()),
                    'Direktur: ' + ' '.join(strip_tags(
                        disposisi.isi_disposisi_direktur or ''
                    ).split()),
                ]))
            else:
                isi_disposisi = ' '.join(
                    strip_tags(disposisi.isi_disposisi or '').split()
                )
            detail_url = request.build_absolute_uri(
                reverse('disposisi:detaildisposisi', args=[disposisi.pk])
            )
            outgoing_values = [
                number,
                _excel_safe_text(disposisi.nomor_agenda),
                disposisi.tanggal_surat,
                _excel_safe_text(disposisi.nomor_surat),
                disposisi.get_klasifikasi_display(),
                _excel_safe_text(disposisi.pengirim),
                _excel_safe_text(disposisi.lampiran),
                _excel_safe_text(disposisi.tembusan),
                _excel_safe_text(disposisi.perihal),
                _excel_safe_text(disposisi.petunjuk_no_surat_lain),
                _excel_safe_text(disposisi.keterangan),
                'Selesai' if disposisi.status_pengajuan == 'SELESAI' else disposisi.get_status_pengajuan_display(),
                _excel_safe_text(incoming_document_label),
                disposition_document_label,
                localtime(disposisi.waktu_dibuat).replace(tzinfo=None),
                localtime(disposisi.waktu_diedit).replace(tzinfo=None),
                detail_url,
            ]
            assignment_values = [
                number,
                _excel_safe_text(disposisi.nomor_agenda),
                disposisi.tanggal_surat,
                _excel_safe_text(disposisi.nomor_surat),
                _excel_safe_text(disposisi.pengirim),
                _excel_safe_text(disposisi.kepada),
                disposisi.get_jenis_surat_display(),
                _excel_safe_text(disposisi.perihal),
                _excel_safe_text(disposisi.petunjuk_no_surat_lain),
                _excel_safe_text(disposisi.keterangan),
                'Selesai' if disposisi.status_pengajuan == 'SELESAI' else disposisi.get_status_pengajuan_display(),
                _excel_safe_text(incoming_document_label),
                disposition_document_label,
                localtime(disposisi.waktu_dibuat).replace(tzinfo=None),
                localtime(disposisi.waktu_diedit).replace(tzinfo=None),
                detail_url,
            ]
            default_values = [
                number,
                disposisi.tanggal_surat_diterima,
                _excel_safe_text(disposisi.nomor_agenda),
                disposisi.tanggal_surat,
                *([_excel_safe_text(disposisi.nomor_surat)] if show_letter_number else []),
                _excel_safe_text(disposisi.pengirim),
                _excel_safe_text(disposisi.lampiran),
                disposisi.get_tujuan_display(),
                _excel_safe_text(disposisi.tembusan),
                _excel_safe_text(disposisi.perihal),
                _excel_safe_text(disposisi.tujuan_disposisi),
                disposisi.get_tipe_disposisi_display(),
                disposisi.get_status_pengajuan_display(),
                _excel_safe_text(isi_disposisi),
                recipient_names,
                _excel_safe_text(incoming_document_label),
                disposition_document_label,
                localtime(disposisi.waktu_dibuat).replace(tzinfo=None),
                localtime(disposisi.waktu_diedit).replace(tzinfo=None),
                detail_url,
            ]
            worksheet.append(assignment_values if document_type == 'surat_tugas_kuasa' else outgoing_values if document_type == 'surat_keluar' else default_values)
            incoming_document_cell = worksheet.cell(
                row=worksheet.max_row,
                column=detail_headers.index(f'Dokumen {document_label}') + 1,
            )
            if incoming_document_path:
                incoming_document_cell.hyperlink = incoming_document_path
                incoming_document_cell.style = 'Hyperlink'
            elif disposisi.source_document_url:
                incoming_document_cell.hyperlink = disposisi.source_document_url
                incoming_document_cell.style = 'Hyperlink'
            disposition_document_cell = worksheet.cell(
                row=worksheet.max_row,
                column=detail_headers.index(secondary_document_header) + 1,
            )
            if disposition_document_path:
                disposition_document_cell.hyperlink = disposition_document_path
                disposition_document_cell.style = 'Hyperlink'
            detail_link_cell = worksheet.cell(
                row=worksheet.max_row,
                column=detail_headers.index('Link Detail') + 1,
            )
            detail_link_cell.hyperlink = detail_url
            detail_link_cell.style = 'Hyperlink'

        for row in worksheet.iter_rows(min_row=5):
            for date_header in ('Tanggal Diterima', 'Tanggal Surat'):
                if date_header in detail_headers:
                    row[detail_headers.index(date_header)].number_format = 'dd/mm/yyyy'
            for timestamp_header in ('Waktu Dibuat', 'Waktu Diedit'):
                row[detail_headers.index(timestamp_header)].number_format = 'dd/mm/yyyy hh:mm'

        _style_export_sheet(
            worksheet,
            header_row=4,
            widths=([7, 18, 17, 24, 24, 24, 22, 45, 45, 45, 20, 32, 32, 20, 20, 48] if document_type == 'surat_tugas_kuasa' else [7, 18, 17, 24, 18, 24, 12, 22, 45, 45, 45, 20, 32, 32, 20, 20, 48] if document_type == 'surat_keluar' else [
                7, 17, 18, 17, 24, 24, 12, 20, 22, 45,
                24, 25, 28, 55, 35, 32, 32, 20, 20, 48,
            ][0:4] + ([24] if show_letter_number else []) + [
                24, 12, 20, 22, 45, 24, 25, 28, 55, 35, 32, 32, 20, 20, 48,
            ]),
            left_aligned_columns=({8, 9, 10} if document_type == 'surat_tugas_kuasa' else {9, 10, 11} if document_type == 'surat_keluar' else {9 + int(show_letter_number), 13 + int(show_letter_number)}),
        )
    workbook_output = BytesIO()
    workbook.save(workbook_output)

    archive_output = BytesIO()
    with ZipFile(archive_output, 'w', compression=ZIP_DEFLATED) as archive:
        archive.writestr(
            f'{archive_root}/Daftar-{archive_stem}.xlsx',
            workbook_output.getvalue(),
        )
        for archive_path, document_bytes in archive_entries:
            archive.writestr(archive_path, document_bytes)

    filename = f'{document_type.replace("_", "-")}-{generated_at:%Y%m%d-%H%M}.zip'
    response = HttpResponse(
        archive_output.getvalue(),
        content_type='application/zip',
    )
    response['Content-Disposition'] = content_disposition_header(True, filename)
    return response

def create_log(disposisi, user, action, desc=""):
    log = DisposisiLog.objects.create(
        disposisi= disposisi,
        user_log= user,
        action_log= action,
        keterangan_log  = desc
    )
    record_activity(
        actor=user,
        category='DISPOSISI',
        action=action,
        description=desc or log.get_action_log_display(),
        target_type='disposisi.Disposisi',
        target_id=disposisi.pk,
        target_label=disposisi.nomor_agenda or disposisi.nomor_surat,
        metadata={
            'status': disposisi.status_pengajuan,
            'method': disposisi.tipe_disposisi,
        },
    )


@login_required
@disposisi_editor_required
def tambah_disposisi(request):
    document_type = _document_type(
        request.POST.get('document_type') if request.method == 'POST'
        else request.GET.get('document_type')
    )
    if request.method == "POST":
        form = DisposisiForm(request.POST, request.FILES, document_type=document_type)
        if form.is_valid():
            disposisi = form.save()

            create_log(disposisi, request.user, 'SELESAI' if disposisi.status_pengajuan == 'SELESAI' else 'DIBUAT')
            return redirect('disposisi:detaildisposisi', pk=disposisi.pk)

    else:
        form = DisposisiForm(document_type=document_type)

    agenda_date_field = 'tanggal_surat' if document_type in Disposisi.SIMPLE_ARCHIVE_TYPES else 'tanggal_surat_diterima'
    next_id_agenda = Disposisi.objects.filter(
        document_type=document_type,
    ).values(agenda_date_field).distinct().count() + 1

    return render(request, 'disposisi_tambah.html',{
        'form': form,
        'no_id_agenda': next_id_agenda,
        'document_type': document_type,
        'document_label': _document_label(document_type),
        'document_list_url': reverse(_document_list_url(document_type)),
    })


@login_required
@disposisi_editor_required
@require_POST
def refresh_agenda_numbers(request):
    document_type = _document_type(request.POST.get('document_type'))
    with transaction.atomic():
        changed_count = Disposisi.refresh_agenda_numbers(document_type=document_type)

    record_activity(
        request=request,
        category='DISPOSISI',
        action='REFRESH_AGENDA',
        description=(
            f'Agenda numbers refreshed; {changed_count} records updated.'
        ),
        target_type='disposisi.Disposisi',
        target_label=f'Nomor Agenda {_document_label(document_type)}',
        metadata={'updated_records': changed_count},
    )
    if changed_count:
        result_message = (
            f'Nomor agenda berhasil diperbarui pada {changed_count} surat.'
        )
    else:
        result_message = 'Nomor agenda sudah sesuai. Tidak ada perubahan.'

    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return JsonResponse({
            'ok': True,
            'updated_records': changed_count,
            'message': result_message,
        })

    if changed_count:
        messages.success(request, result_message)
    else:
        messages.info(request, result_message)
    return redirect(_document_list_url(document_type))


@login_required
@disposisi_editor_required
@require_POST
def delete_excel_imports(request):
    document_type = request.POST.get('document_type', '')
    scope = request.POST.get('scope', '')
    if document_type not in dict(Disposisi.DOCUMENT_TYPE_CHOICES) or scope not in {'current', 'all'}:
        return HttpResponseBadRequest('Pilihan penghapusan tidak valid.')
    if request.POST.get('confirmation', '').strip() != 'HAPUS':
        messages.error(request, 'Ketik HAPUS untuk mengonfirmasi penghapusan.')
        return redirect(_document_list_url(document_type))

    with transaction.atomic():
        queryset = Disposisi.objects.filter(is_legacy_import=True)
        if scope == 'current':
            queryset = queryset.filter(document_type=document_type)
        deleted_count = queryset.count()
        queryset.delete()
        record_activity(
            request=request,
            category='DISPOSISI',
            action='DELETE_EXCEL_IMPORTS',
            description=f'{deleted_count} Excel-imported archive records deleted.',
            target_type='disposisi.Disposisi',
            target_label=(
                _document_label(document_type) if scope == 'current'
                else 'Seluruh data impor Excel'
            ),
            metadata={
                'scope': scope,
                'document_type': document_type,
                'deleted_records': deleted_count,
            },
        )
    messages.success(request, f'{deleted_count} data impor Excel berhasil dihapus.')
    return redirect(_document_list_url(document_type))

@login_required
@disposisi_editor_required
def update_disposisi(request, pk):
    disposisi = get_object_or_404(Disposisi, pk=pk)
    if disposisi.requires_letter_signature and disposisi.status_pengajuan != 'DIBUAT':
        raise PermissionDenied
    if disposisi.is_legacy_import:
        if request.method == 'POST':
            with transaction.atomic():
                disposisi = get_object_or_404(
                    Disposisi.objects.select_for_update(), pk=pk,
                )
                if not disposisi.is_legacy_import:
                    raise PermissionDenied
                form = ImportedArchiveForm(
                    request.POST, request.FILES, instance=disposisi,
                )
                if form.is_valid():
                    disposisi = form.save()
                    create_log(disposisi, request.user, 'DIEDIT')
                    messages.success(request, 'Data arsip berhasil diperbarui.')
                    return redirect('disposisi:detaildisposisi', pk=pk)
        else:
            form = ImportedArchiveForm(instance=disposisi)
        return render(request, 'disposisi_edit_legacy.html', {
            'form': form,
            'disposisi': disposisi,
        })
    if request.method == "POST":
        with transaction.atomic():
            disposisi = get_object_or_404(
                Disposisi.objects.select_for_update(), pk=pk,
            )
            if disposisi.requires_letter_signature and disposisi.status_pengajuan != 'DIBUAT':
                raise PermissionDenied
            form = DisposisiForm(request.POST, request.FILES, instance=disposisi)
            if form.is_valid():
                disposisi = form.save(commit=False)
                preserve_completed_progress = (
                    disposisi.status_pengajuan == 'SELESAI'
                    and disposisi.document_type != 'surat_masuk'
                )
                if disposisi.document_type in Disposisi.SIMPLE_ARCHIVE_TYPES:
                    preserve_completed_progress = True
                if not preserve_completed_progress:
                    disposisi.dokumen_disposisi = None
                    disposisi.isi_disposisi = ''
                    disposisi.isi_disposisi_dirut = ''
                    disposisi.isi_disposisi_direktur = ''
                    disposisi.isi_disposisi_dirut_draft = ''
                    disposisi.dirut_signed_on = None
                    disposisi.direktur_signed_on = None
                    disposisi.signed_on = None
                    disposisi.suggested_recipient_roles = []
                    disposisi.dirut_reviewed_at = None
                    disposisi.dirut_reviewed_by = None
                    disposisi.tipe_disposisi = 'BELUM'
                    disposisi.status_pengajuan = 'DIBUAT'
                    disposisi.deadline = None
                    if disposisi.document_type == 'surat_masuk':
                        disposisi.offline_other_recipient = ''
                disposisi.save()
                if not preserve_completed_progress:
                    disposisi.shared_recipients.all().delete()
                create_log(disposisi, request.user, 'DIEDIT')
                messages.success(
                    request,
                    f'Data {disposisi.document_label.lower()} diperbarui.' + (
                        '' if preserve_completed_progress else ' Disposisi kembali ke status Dibuat.'
                    ),
                )
                return redirect('disposisi:detaildisposisi', pk=pk)
    else:
        form = DisposisiForm(instance=disposisi)

    return render(request, 'disposisi_edit.html', {
        'form': form,
        'disposisi': disposisi,
        'no_id_agenda': disposisi.id_agenda,
        'document_label': disposisi.document_label,
    })

@login_required
@disposisi_editor_required
@require_POST
@transaction.atomic
def hapus_disposisi(request, pk):
    disposisi = get_object_or_404(Disposisi.objects.select_for_update(), pk=pk)
    if disposisi.requires_letter_signature and disposisi.status_pengajuan in {'TUNGGU_TTD', 'TERIMA_TTD'}:
        raise PermissionDenied
    document_type = disposisi.document_type
    files = [disposisi.dokumen_surat_masuk, disposisi.dokumen_disposisi, disposisi.signed_letter]
    record_activity(
        request=request,
        category='DISPOSISI',
        action='HAPUS',
        description='Disposisi deleted.',
        target_type='disposisi.Disposisi',
        target_id=disposisi.pk,
        target_label=disposisi.nomor_agenda or disposisi.nomor_surat,
        metadata={
            'status': disposisi.status_pengajuan,
            'method': disposisi.tipe_disposisi,
        },
    )
    disposisi.delete()
    for document in files:
        if document:
            document.storage.delete(document.name)
    return redirect(_document_list_url(document_type))

def _previous_disposisi_step(disposisi):
    if (
        disposisi.is_legacy_import
        or disposisi.document_type in Disposisi.SIMPLE_ARCHIVE_TYPES
        or disposisi.tipe_disposisi not in {'ONLINE', 'OFFLINE'}
    ):
        return None

    status = disposisi.status_pengajuan
    if status == 'SELESAI':
        return 'verification', 'Verifikasi Sekretaris'
    if status == 'VERIFIKASI':
        if disposisi.shared_recipients.exclude(
            role__in=Disposisi.INFORMATIONAL_RECIPIENT_ROLES,
        ).exists():
            return 'follow_up', 'Tindak Lanjut Penerima'
        return 'sharing', 'Bagikan Disposisi'
    if status == 'DIBAGIKAN':
        return 'sharing', 'Bagikan Disposisi'
    if disposisi.tipe_disposisi == 'ONLINE':
        if status == 'DIISI':
            if disposisi.tujuan == 'DIRUT':
                if disposisi.dirut_reviewed_at:
                    return 'dirut_review', 'Tinjau Isi Direktur Utama'
                return 'dirut_signing', 'Pengisian Direktur Utama'
            return 'director_signing', 'Pengisian Direktur'
        if status == 'DIAJUKAN' and disposisi.tujuan == 'DIREKSI' and disposisi.isi_disposisi_dirut:
            if disposisi.dirut_reviewed_at:
                return 'dirut_review', 'Tinjau Isi Direktur Utama'
            return 'dirut_signing', 'Pengisian Direktur Utama'
    return None


@login_required
@never_cache
def detail_disposisi(request, pk):
    disposisi = get_object_or_404(
        visible_disposisi_for_user(request.user).prefetch_related(
            'shared_recipients__completed_by',
        ),
        pk=pk,
    )
    share_recipient = disposisi.shared_recipients.filter(
        role=recipient_role_for_user(request.user),
    ).first()
    recipient_roles = set(disposisi.shared_recipients.values_list('role', flat=True))
    share_form_selected_roles = set(recipient_roles)
    if Disposisi.ALL_KADIV_ROLES <= share_form_selected_roles:
        share_form_selected_roles.difference_update(Disposisi.ALL_KADIV_ROLES)
        share_form_selected_roles.add('all_kadiv')
    if disposisi.offline_other_recipient:
        share_form_selected_roles.add('other')

    logs = disposisi.logs.select_related('user_log').exclude(
        action_log='AKTIVITAS_PENERIMA',
    )
    can_share_this_disposisi = (
        (
            disposisi.status_pengajuan == 'DIISI'
            or (
                disposisi.tipe_disposisi == 'ONLINE'
                and disposisi.status_pengajuan in {'DIBAGIKAN', 'VERIFIKASI'}
            )
        )
        and (
            (
                disposisi.tipe_disposisi == 'ONLINE'
                and request.user.can_share_disposisi
            )
            or (
                disposisi.tipe_disposisi == 'OFFLINE'
                and request.user.can_edit_disposisi
            )
        )
        and not (
            disposisi.tipe_disposisi == 'ONLINE'
            and disposisi.tujuan == 'DIRUT'
            and disposisi.status_pengajuan == 'DIISI'
            and not disposisi.dirut_reviewed_at
        )
    )
    show_combined_director_document = bool(
        disposisi.dokumen_surat_masuk and not disposisi.is_legacy_import
        and disposisi.document_type not in Disposisi.SIMPLE_ARCHIVE_TYPES
    )
    missing_completion_documents = (
        disposisi.missing_completion_documents
        if disposisi.status_pengajuan in {'DIAJUKAN', 'DIISI', 'DIBAGIKAN', 'VERIFIKASI'}
        else []
    )
    previous_step = (
        _previous_disposisi_step(disposisi)
        if request.user.can_share_disposisi else None
    )

    grouped_logs = defaultdict(list)

    HARI_ID = {
        'Monday': 'Senin',
        'Tuesday': 'Selasa',
        'Wednesday': 'Rabu',
        'Thursday': 'Kamis',
        'Friday': 'Jumat',
        'Saturday': 'Sabtu',
        'Sunday': 'Minggu',
    }

    for log in logs:
        local_time = localtime(log.waktu)
        hari_en = local_time.strftime('%A')
        hari_id = HARI_ID.get(hari_en, hari_en)
        date_key = f"{hari_id}, {local_time.strftime('%d/%m/%Y')}"
        user_name = log.user_log.get_full_name().strip()
        if not user_name:
            user_name = log.user_log.username.replace('_', ' ').replace('-', ' ').title()
        role_label = log.user_log.get_role_display()
        if role_label:
            user_name = f'{user_name} - {role_label}'

        grouped_logs[date_key].append({
            'time': local_time.strftime('%H:%M'),
            'user': user_name,
            'action': log.get_action_log_display(),
            'desc': log.keterangan_log
        })


    return render(request, 'disposisi_detail.html', {
        'disposisi': disposisi,
        'is_letter_archive': disposisi.document_type in Disposisi.SIMPLE_ARCHIVE_TYPES,
        'can_sign_letter': disposisi.can_sign_letter(request.user),
        'can_edit_detail': request.user.can_edit_disposisi and (
            not disposisi.requires_letter_signature or disposisi.status_pengajuan == 'DIBUAT'
        ),
        'can_delete_detail': (
            request.user.can_edit_disposisi
            and disposisi.document_type != 'surat_masuk'
            and (disposisi.is_legacy_import or disposisi.status_pengajuan == 'SELESAI')
        ),
        'grouped_logs': dict(grouped_logs),
        'share_role_choices': Disposisi.ONLINE_SHARE_ROLE_CHOICES,
        'can_approve_this_disposisi': disposisi.can_fill_online_disposition(
            request.user,
        ),
        'can_review_dirut_input': disposisi.can_review_dirut_input(
            request.user,
        ),
        'online_waiting_label': (
            'Telah Dilanjutkan ke Sekretaris'
            if (
                disposisi.tujuan == 'DIREKSI'
                and disposisi.isi_disposisi_dirut
                and not disposisi.dirut_reviewed_at
            )
            else 'Menunggu Direktur'
            if (
                disposisi.tujuan == 'DIREKSI'
                and disposisi.isi_disposisi_dirut
                and disposisi.dirut_reviewed_at
            )
            else 'Menunggu Persetujuan'
        ),
        'is_share_recipient': share_recipient is not None,
        'is_actionable_share_recipient': (
            share_recipient is not None and share_recipient.requires_action
        ),
        'share_recipient': share_recipient,
        'recipient_activity_form': RecipientActivityForm(),
        'missing_completion_documents': missing_completion_documents,
        'can_upload_offline_file': (
            request.user.can_edit_disposisi
            and disposisi.tipe_disposisi == 'OFFLINE'
            and disposisi.status_pengajuan in {'DIISI', 'DIBAGIKAN', 'VERIFIKASI'}
            and not disposisi.dokumen_disposisi
        ),
        'is_shared_online': (
            disposisi.tipe_disposisi in {'ONLINE', 'OFFLINE'}
            and disposisi.status_pengajuan in {'DIBAGIKAN', 'VERIFIKASI'}
        ),
        'can_approve_completion': (
            disposisi.tipe_disposisi in {'ONLINE', 'OFFLINE'}
            and disposisi.status_pengajuan == 'VERIFIKASI'
            and request.user.can_share_disposisi
            and not missing_completion_documents
        ),
        'can_share_this_disposisi': can_share_this_disposisi,
        'previous_step_label': previous_step[1] if previous_step else '',
        'previous_step_token': disposisi.waktu_diedit.isoformat() if previous_step else '',
        'previous_step_requires_signature': bool(
            previous_step and previous_step[0] in {'dirut_signing', 'director_signing'}
        ),
        'show_combined_director_document': show_combined_director_document,
        'combined_director_document_label': 'Preview',
        'selected_recipient_roles': list(
            recipient_roles
        ),
        'share_form_selected_roles': share_form_selected_roles,
        'suggested_recipient_roles': disposisi.suggested_recipient_roles,
        'today_date': timezone.localdate().isoformat(),
        'is_deadline_overdue': bool(
            share_recipient and share_recipient.is_deadline_overdue
        ),
    })

@login_required
@never_cache
def preview_disposisi(request, pk):
    disposisi = get_object_or_404(
        visible_disposisi_for_user(request.user),
        pk=pk,
    )
    if disposisi.document_type in Disposisi.SIMPLE_ARCHIVE_TYPES:
        return _archive_letter_file_redirect(request, disposisi, 'disposisi:preview_document')
    recipient_roles = _cover_recipient_roles(disposisi)
    response = render(request, 'disposisi_preview.html', {
        'disposisi': disposisi,
        'selected_recipient_roles': recipient_roles,
        'all_kadiv_selected': Disposisi.ALL_KADIV_ROLES <= recipient_roles,
    })
    return _archive_preview_response(request, response)


def _archive_preview_response(request, response):
    if request.GET.get('embedded') == '1':
        response['X-Frame-Options'] = 'SAMEORIGIN'
    return response


def _archive_letter_file_redirect(request, disposisi, route):
    if disposisi.signed_letter:
        kind = 'surat-bertanda-tangan'
    elif disposisi.dokumen_surat_masuk:
        kind = 'surat-masuk'
    else:
        raise Http404
    url = reverse(route, args=[disposisi.pk, kind])
    if request.GET.get('embedded') == '1':
        url += '?embedded=1'
    return redirect(url)


@login_required
@disposisi_editor_required
@require_http_methods(['GET'])
@never_cache
def review_offline_disposisi(request, pk):
    disposisi = get_object_or_404(Disposisi, pk=pk)
    if disposisi.status_pengajuan != 'DIBUAT' or disposisi.document_type in Disposisi.SIMPLE_ARCHIVE_TYPES:
        return redirect('disposisi:detaildisposisi', pk=pk)
    return render(request, 'disposisi_preview.html', {
        'disposisi': disposisi,
        'selected_recipient_roles': [],
        'offline_review': True,
    })


@login_required
@disposisi_editor_required
def upload_disposisi(request, pk):
    disposisi = get_object_or_404(Disposisi, pk=pk)
    if disposisi.document_type in Disposisi.SIMPLE_ARCHIVE_TYPES:
        raise Http404

    if request.method == "POST":
        if disposisi.status_pengajuan != 'DIBUAT':
            messages.error(request, "Disposisi ini sudah diproses.")
            return redirect('disposisi:detaildisposisi', pk=pk)

        metode = request.POST.get('metode')
        if metode == 'ONLINE':
            with transaction.atomic():
                disposisi = Disposisi.objects.select_for_update().get(pk=pk)
                if disposisi.status_pengajuan != 'DIBUAT':
                    messages.error(request, "Disposisi ini sudah diproses.")
                    return redirect('disposisi:detaildisposisi', pk=pk)
                if disposisi.missing_letter_upload:
                    return redirect('disposisi:uploaddisposisi', pk=pk)
                disposisi.dokumen_disposisi = None
                disposisi.isi_disposisi = ''
                disposisi.isi_disposisi_dirut = ''
                disposisi.isi_disposisi_direktur = ''
                disposisi.isi_disposisi_dirut_draft = ''
                disposisi.dirut_signed_on = None
                disposisi.direktur_signed_on = None
                disposisi.signed_on = None
                disposisi.suggested_recipient_roles = []
                disposisi.dirut_reviewed_at = None
                disposisi.dirut_reviewed_by = None
                disposisi.deadline = None
                disposisi.tipe_disposisi = 'ONLINE'
                disposisi.status_pengajuan = 'DIAJUKAN'
                disposisi.save(update_fields=[
                    'dokumen_disposisi', 'isi_disposisi',
                    'isi_disposisi_dirut', 'isi_disposisi_direktur',
                    'isi_disposisi_dirut_draft', 'dirut_signed_on',
                    'direktur_signed_on', 'signed_on',
                    'suggested_recipient_roles',
                    'dirut_reviewed_at', 'dirut_reviewed_by',
                    'deadline', 'tipe_disposisi',
                    'status_pengajuan', 'waktu_diedit'
                ])
                disposisi.shared_recipients.all().delete()
                create_log(
                    disposisi,
                    request.user,
                    'AJUKAN_DISPOSISI',
                    'Pengajuan disposisi online dikirim ke Direktur.',
                )
            messages.success(request, "Pengajuan online dikirim ke Direktur.")
            return redirect('disposisi:detaildisposisi', pk=pk)

        if metode == 'OFFLINE':
            return redirect('disposisi:reviewoffline', pk=pk)

        messages.error(request, "Pilih metode disposisi yang valid.")
        return redirect('disposisi:uploaddisposisi', pk=pk)

    return render(request, 'disposisi_upload.html', {
        'disposisi': disposisi,
    })


@login_required
@disposisi_editor_required
def upload_offline_disposisi(request, pk):
    disposisi = get_object_or_404(Disposisi, pk=pk)
    if disposisi.document_type in Disposisi.SIMPLE_ARCHIVE_TYPES:
        raise Http404
    form = DisposisiUploadForm(
        request.POST or None,
        request.FILES or None,
        instance=disposisi,
    )
    share_form = OfflineShareDisposisiForm(
        request.POST or None,
        initial={
            'recipients': ['other'] if disposisi.offline_other_recipient else [],
            'other_recipient': disposisi.offline_other_recipient,
        },
    )

    if request.method == "POST":
        if disposisi.status_pengajuan != 'DIBUAT':
            messages.error(request, "Disposisi ini sudah diproses.")
            return redirect('disposisi:detaildisposisi', pk=pk)

        if form.is_valid() and share_form.is_valid():
            selected_roles = share_form.cleaned_data['recipient_roles']
            other_recipient = share_form.cleaned_data['other_recipient']
            role_labels = dict(Disposisi.SHARE_ROLE_CHOICES)
            recipient_names = ', '.join([
                *(role_labels[role] for role in selected_roles),
                *([other_recipient] if other_recipient else []),
            ])

            with transaction.atomic():
                locked_disposisi = Disposisi.objects.select_for_update().get(
                    pk=pk,
                )
                if locked_disposisi.status_pengajuan != 'DIBUAT':
                    messages.error(request, "Disposisi ini sudah diproses.")
                    return redirect('disposisi:detaildisposisi', pk=pk)

                if 'dokumen_disposisi' in request.FILES:
                    locked_disposisi.dokumen_disposisi = form.cleaned_data['dokumen_disposisi']
                if not locked_disposisi.dokumen_disposisi:
                    messages.error(request, 'File disposisi offline wajib diunggah.')
                    return redirect('disposisi:uploadoffline', pk=pk)
                locked_disposisi.tipe_disposisi = 'OFFLINE'
                locked_disposisi.status_pengajuan = (
                    'DIBAGIKAN' if any(role not in Disposisi.INFORMATIONAL_RECIPIENT_ROLES for role in selected_roles)
                    else 'VERIFIKASI'
                )
                locked_disposisi.offline_other_recipient = other_recipient
                locked_disposisi.save()
                locked_disposisi.shared_recipients.all().delete()
                DisposisiRecipient.objects.bulk_create([
                    DisposisiRecipient(disposisi=locked_disposisi, role=role)
                    for role in selected_roles
                ])
                create_log(
                    locked_disposisi,
                    request.user,
                    'UPLOAD_DISPOSISI',
                    'File disposisi offline berhasil diunggah.',
                )
                create_log(
                    locked_disposisi,
                    request.user,
                    'BAGI_DISPOSISI',
                    f'Disposisi dibagikan kepada: {recipient_names}.',
                )


            notify_shared_recipients(request, locked_disposisi, selected_roles)
            messages.success(
                request,
                "File disposisi offline berhasil diunggah dan dibagikan.",
            )
            return redirect('disposisi:detaildisposisi', pk=pk)

        if share_form.errors.get('recipients'):
            messages.error(request, share_form.errors['recipients'][0])

    return render(request, 'disposisi_upload_offline.html', {
        'disposisi': disposisi,
        'form': form,
        'share_form': share_form,
    })


@login_required
@disposisi_editor_required
@require_POST
def cancel_online_disposisi(request, pk):
    with transaction.atomic():
        disposisi = get_object_or_404(
            Disposisi.objects.select_for_update(), pk=pk
        )
        if not (
            disposisi.tipe_disposisi == 'ONLINE'
            and disposisi.status_pengajuan == 'DIAJUKAN'
        ):
            messages.error(request, "Pengajuan online ini tidak dapat dibatalkan.")
            return redirect('disposisi:detaildisposisi', pk=pk)

        disposisi.tipe_disposisi = 'BELUM'
        disposisi.status_pengajuan = 'DIBUAT'
        disposisi.isi_disposisi = ''
        disposisi.isi_disposisi_dirut = ''
        disposisi.isi_disposisi_direktur = ''
        disposisi.isi_disposisi_dirut_draft = ''
        disposisi.dirut_signed_on = None
        disposisi.direktur_signed_on = None
        disposisi.signed_on = None
        disposisi.suggested_recipient_roles = []
        disposisi.dirut_reviewed_at = None
        disposisi.dirut_reviewed_by = None
        disposisi.deadline = None
        disposisi.save(update_fields=[
            'tipe_disposisi', 'status_pengajuan', 'isi_disposisi',
            'isi_disposisi_dirut', 'isi_disposisi_direktur', 'deadline',
            'isi_disposisi_dirut_draft', 'dirut_signed_on',
            'direktur_signed_on', 'signed_on',
            'suggested_recipient_roles',
            'dirut_reviewed_at', 'dirut_reviewed_by',
            'waktu_diedit'
        ])
        disposisi.shared_recipients.all().delete()
        create_log(
            disposisi,
            request.user,
            'BATAL_PENGAJUAN',
            'Pengajuan disposisi online dibatalkan.',
        )

    messages.success(request, "Pengajuan online dibatalkan.")
    return redirect('disposisi:detaildisposisi', pk=pk)


@login_required
@disposisi_director_required
@require_POST
def decide_online_disposisi(request, pk):
    requested_disposisi = get_object_or_404(Disposisi, pk=pk)
    if not requested_disposisi.can_fill_online_disposition(request.user):
        raise PermissionDenied

    keputusan = request.POST.get('keputusan')
    if keputusan == 'SETUJUI':
        return redirect('disposisi:isionline', pk=pk)
    if keputusan != 'TOLAK':
        messages.error(request, "Keputusan tidak valid.")
        return redirect('homepage:monitor')

    with transaction.atomic():
        disposisi = get_object_or_404(
            Disposisi.objects.select_for_update(), pk=pk
        )
        if not disposisi.can_fill_online_disposition(request.user):
            raise PermissionDenied
        if not (
            disposisi.tipe_disposisi == 'ONLINE'
            and disposisi.status_pengajuan == 'DIAJUKAN'
        ):
            messages.error(request, "Pengajuan ini sudah diproses.")
            return redirect('homepage:monitor')

        alasan = request.POST.get('alasan', '').strip()
        disposisi.tipe_disposisi = 'BELUM'
        disposisi.status_pengajuan = 'DIBUAT'
        disposisi.isi_disposisi = ''
        disposisi.isi_disposisi_dirut = ''
        disposisi.isi_disposisi_direktur = ''
        disposisi.isi_disposisi_dirut_draft = ''
        disposisi.dirut_signed_on = None
        disposisi.direktur_signed_on = None
        disposisi.signed_on = None
        disposisi.suggested_recipient_roles = []
        disposisi.dirut_reviewed_at = None
        disposisi.dirut_reviewed_by = None
        disposisi.deadline = None
        action = 'TOLAK_DISPOSISI'
        description = alasan or 'Pengajuan online ditolak oleh Direktur.'
        success_message = "Pengajuan online ditolak."

        disposisi.save(update_fields=[
            'tipe_disposisi', 'status_pengajuan', 'isi_disposisi',
            'isi_disposisi_dirut', 'isi_disposisi_direktur', 'deadline',
            'isi_disposisi_dirut_draft', 'dirut_signed_on',
            'direktur_signed_on', 'signed_on',
            'suggested_recipient_roles',
            'dirut_reviewed_at', 'dirut_reviewed_by',
            'waktu_diedit'
        ])
        disposisi.shared_recipients.all().delete()
        create_log(disposisi, request.user, action, description)

    messages.success(request, success_message)
    return redirect('homepage:monitor')


@login_required
@require_POST
def review_dirut_disposisi(request, pk):
    with transaction.atomic():
        disposisi = get_object_or_404(
            Disposisi.objects.select_for_update(),
            pk=pk,
        )
        if not disposisi.can_review_dirut_input(request.user):
            raise PermissionDenied

        disposisi.dirut_reviewed_at = timezone.now()
        disposisi.dirut_reviewed_by = request.user
        disposisi.save(update_fields=[
            'dirut_reviewed_at', 'dirut_reviewed_by', 'waktu_diedit',
        ])
        next_step = (
            'diteruskan kepada Direktur' if disposisi.tujuan == 'DIREKSI'
            else 'siap dibagikan oleh Sekretaris'
        )
        create_log(
            disposisi,
            request.user,
            'TINJAU_DIRUT',
            f'Isi disposisi Direktur Utama telah ditinjau dan {next_step}.',
        )

    messages.success(
        request,
        f'Isi Direktur Utama telah ditinjau dan {next_step}.',
    )
    return redirect('disposisi:detaildisposisi', pk=pk)


@login_required
@require_POST
def return_dirut_disposisi(request, pk):
    reason = request.POST.get('alasan', '').strip()
    with transaction.atomic():
        disposisi = get_object_or_404(Disposisi.objects.select_for_update(), pk=pk)
        if not disposisi.can_review_dirut_input(request.user):
            raise PermissionDenied
        if not reason:
            messages.error(request, 'Alasan pengembalian wajib diisi.')
            return redirect('disposisi:isionline', pk=pk)
        if len(reason) > 2000:
            messages.error(request, 'Alasan pengembalian maksimal 2.000 karakter.')
            return redirect('disposisi:isionline', pk=pk)
        # Preserve the returned content for editing while reopening Dirut's stage.
        if disposisi.tujuan == 'DIREKSI':
            disposisi.isi_disposisi_dirut_draft = disposisi.isi_disposisi_dirut
            disposisi.isi_disposisi_dirut = ''
            disposisi.dirut_signed_on = None
        else:
            disposisi.isi_disposisi_dirut_draft = disposisi.isi_disposisi
            disposisi.isi_disposisi = ''
            disposisi.signed_on = None
            disposisi.status_pengajuan = 'DIAJUKAN'
        disposisi.suggested_recipient_roles = []
        disposisi.save(update_fields=[
            'isi_disposisi_dirut', 'isi_disposisi_dirut_draft',
            'isi_disposisi', 'dirut_signed_on', 'signed_on',
            'status_pengajuan', 'suggested_recipient_roles', 'waktu_diedit',
        ])
        create_log(disposisi, request.user, 'KEMBALIKAN_DIRUT', reason)

    messages.success(request, 'Isi disposisi dikembalikan kepada Direktur Utama.')
    return redirect('disposisi:detaildisposisi', pk=pk)


@login_required
@never_cache
def isi_online_disposisi(request, pk):
    disposisi = get_object_or_404(
        visible_disposisi_for_user(request.user),
        pk=pk,
    )
    is_pending = (
        disposisi.tipe_disposisi == 'ONLINE'
        and disposisi.status_pengajuan == 'DIAJUKAN'
    )
    is_approved = (
        disposisi.tipe_disposisi == 'ONLINE'
        and disposisi.status_pengajuan in {
            'DIISI', 'DIBAGIKAN', 'VERIFIKASI', 'SELESAI',
        }
    )

    if not (is_pending or is_approved):
        messages.error(request, "Disposisi online ini tidak tersedia untuk diisi.")
        return redirect('disposisi:detaildisposisi', pk=pk)

    can_approve_this = disposisi.can_fill_online_disposition(request.user)
    can_review_dirut = disposisi.can_review_dirut_input(request.user)
    if is_pending and not (can_approve_this or can_review_dirut):
        raise PermissionDenied

    read_only = is_approved or can_review_dirut
    if request.method == 'POST':
        if read_only or not can_approve_this:
            raise PermissionDenied

        stage = disposisi.online_input_stage_for(request.user)
        if stage is None:
            raise PermissionDenied
        stage_field, stage_label = stage
        form = OnlineDisposisiIsiForm(
            request.POST,
            max_layout_units=1100 if disposisi.tujuan == 'DIREKSI' else 2400,
            require_signature=disposisi.tujuan == 'DIREKSI',
        )
        if form.is_valid():
            with transaction.atomic():
                locked_disposisi = get_object_or_404(
                    Disposisi.objects.select_for_update(), pk=pk
                )
                if not (
                    locked_disposisi.tipe_disposisi == 'ONLINE'
                    and locked_disposisi.status_pengajuan == 'DIAJUKAN'
                ):
                    messages.error(request, "Pengajuan ini sudah diproses.")
                    return redirect('homepage:monitor')
                locked_stage = locked_disposisi.online_input_stage_for(
                    request.user,
                )
                if locked_stage is None or locked_stage[0] != stage_field:
                    raise PermissionDenied

                setattr(
                    locked_disposisi,
                    stage_field,
                    form.cleaned_data['isi_disposisi'],
                )
                signed_field = {
                    'isi_disposisi_dirut': 'dirut_signed_on',
                    'isi_disposisi_direktur': 'direktur_signed_on',
                    'isi_disposisi': 'signed_on',
                }[stage_field]
                setattr(locked_disposisi, signed_field, form.cleaned_data['signature_date'])
                locked_disposisi.suggested_recipient_roles = (
                    form.cleaned_data['suggested_recipients']
                )
                update_fields = [
                    stage_field, signed_field, 'suggested_recipient_roles',
                    'status_pengajuan', 'waktu_diedit',
                ]
                if (
                    stage_field in {'isi_disposisi_dirut', 'isi_disposisi'}
                    and locked_disposisi.tujuan in {'DIREKSI', 'DIRUT'}
                ):
                    # A newly submitted Dirut instruction must always pass the
                    # Secretary checkpoint before the Director stage opens.
                    locked_disposisi.dirut_reviewed_at = None
                    locked_disposisi.dirut_reviewed_by = None
                    locked_disposisi.isi_disposisi_dirut_draft = ''
                    update_fields.extend([
                        'dirut_reviewed_at', 'dirut_reviewed_by',
                        'isi_disposisi_dirut_draft',
                    ])
                if (
                    locked_disposisi.tujuan != 'DIREKSI'
                    or stage_field == 'isi_disposisi_direktur'
                ):
                    locked_disposisi.status_pengajuan = 'DIISI'
                locked_disposisi.save(update_fields=update_fields)
                create_log(
                    locked_disposisi,
                    request.user,
                    'SETUJUI_DISPOSISI',
                    f'Isi disposisi online dan tanda tangan {stage_label} '
                    'berhasil dikirim.',
                )
            if disposisi.tujuan == 'DIREKSI' and stage_field == 'isi_disposisi_dirut':
                messages.success(
                    request,
                    "Isi Direktur Utama berhasil dikirim. "
                    "Telah Dilanjutkan ke Sekretaris.",
                )
            else:
                messages.success(
                    request,
                    "Isi disposisi berhasil dikirim dan disetujui.",
                )
            return redirect('disposisi:detaildisposisi', pk=pk)
    else:
        stage = disposisi.online_input_stage_for(request.user)
        stage_field, stage_label = stage or (None, 'Direktur')
        if read_only:
            if disposisi.tujuan == 'DIREKSI':
                editor_content = ''
            else:
                editor_content = disposisi.isi_disposisi
        else:
            editor_content = getattr(disposisi, stage_field, '')
            if stage_field == 'isi_disposisi_dirut' and not editor_content:
                editor_content = disposisi.isi_disposisi_dirut_draft
            if (
                stage_field == 'isi_disposisi'
                and disposisi.tujuan == 'DIRUT'
                and not editor_content
            ):
                editor_content = disposisi.isi_disposisi_dirut_draft
        form = OnlineDisposisiIsiForm(
            instance=disposisi,
            initial={
                'isi_disposisi': editor_content,
                'suggested_recipients': disposisi.suggested_recipient_roles,
                'signature_date': (
                    disposisi.dirut_signed_on if stage_field == 'isi_disposisi_dirut'
                    else disposisi.direktur_signed_on if stage_field == 'isi_disposisi_direktur'
                    else disposisi.signed_on
                ) or timezone.localdate(),
            },
            max_layout_units=1100 if disposisi.tujuan == 'DIREKSI' else 2400,
            require_signature=disposisi.tujuan == 'DIREKSI',
        )

    selected_recipient_roles = _cover_recipient_roles(disposisi)
    return render(request, 'disposisi_isi_online.html', {
        'disposisi': disposisi,
        'form': form,
        'read_only': read_only,
        'can_review_dirut_input': can_review_dirut,
        'editor_content': editor_content if request.method != 'POST' else request.POST.get('isi_disposisi', ''),
        'stage_label': stage_label,
        'is_dual_director': disposisi.tujuan == 'DIREKSI',
        'prior_director_content': disposisi.isi_disposisi_dirut,
        'selected_recipient_roles': selected_recipient_roles,
        'has_final_recipient_roles': bool(selected_recipient_roles),
        'suggested_recipient_roles': disposisi.suggested_recipient_roles,
        'director_recipient_choices': Disposisi.DIRECTOR_SUGGEST_ROLE_CHOICES,
        'editor_date': (
            disposisi.dirut_signed_on if stage_field == 'isi_disposisi_dirut'
            else disposisi.direktur_signed_on if stage_field == 'isi_disposisi_direktur'
            else disposisi.signed_on
        ) or timezone.localdate(),
    })


@login_required
@require_POST
def share_online_disposisi(request, pk):
    requested_disposisi = get_object_or_404(Disposisi, pk=pk)
    can_share = (
        request.user.can_share_disposisi
        if requested_disposisi.tipe_disposisi == 'ONLINE'
        else request.user.can_edit_disposisi
    )
    if not can_share:
        raise PermissionDenied

    form = ShareDisposisiForm(
        request.POST,
    )
    if not form.is_valid():
        first_error = next(iter(form.errors.values()))[0]
        messages.error(request, first_error)
        return redirect('disposisi:detaildisposisi', pk=pk)

    with transaction.atomic():
        disposisi = get_object_or_404(
            Disposisi.objects.select_for_update(),
            pk=pk,
        )
        can_update_recipients = (
            (
                disposisi.tipe_disposisi == 'ONLINE'
                and disposisi.status_pengajuan in {
                    'DIISI', 'DIBAGIKAN', 'VERIFIKASI'
                }
            )
            or (
                disposisi.tipe_disposisi == 'OFFLINE'
                and disposisi.status_pengajuan == 'DIISI'
            )
        )
        if (
            disposisi.tipe_disposisi == 'ONLINE'
            and disposisi.tujuan == 'DIRUT'
            and disposisi.status_pengajuan == 'DIISI'
            and not disposisi.dirut_reviewed_at
        ):
            raise PermissionDenied
        if not can_update_recipients:
            messages.error(request, "Disposisi ini belum siap dibagikan.")
            return redirect('disposisi:detaildisposisi', pk=pk)
        can_share_locked = (
            request.user.can_share_disposisi
            if disposisi.tipe_disposisi == 'ONLINE'
            else request.user.can_edit_disposisi
        )
        if not can_share_locked:
            raise PermissionDenied

        selected_roles = form.cleaned_data['recipient_roles']
        other_recipient = form.cleaned_data['other_recipient']
        existing_roles = set(
            disposisi.shared_recipients.values_list('role', flat=True)
        )
        is_first_share_for_stage = disposisi.status_pengajuan == 'DIISI'
        previous_other_recipient = disposisi.offline_other_recipient
        selected_role_set = set(selected_roles)
        added_roles = selected_role_set - existing_roles
        removed_roles = existing_roles - selected_role_set

        if removed_roles:
            disposisi.shared_recipients.filter(role__in=removed_roles).delete()
        DisposisiRecipient.objects.bulk_create([
            DisposisiRecipient(disposisi=disposisi, role=role)
            for role in added_roles
        ])
        is_offline = disposisi.tipe_disposisi == 'OFFLINE'
        has_pending_actionable_recipients = disposisi.shared_recipients.exclude(
            role__in=Disposisi.INFORMATIONAL_RECIPIENT_ROLES,
        ).filter(
            agreed_at__isnull=True,
        ).exists()
        has_actionable_recipients = disposisi.shared_recipients.exclude(
            role__in=Disposisi.INFORMATIONAL_RECIPIENT_ROLES,
        ).exists()
        recipients_were_updated = bool(existing_roles or previous_other_recipient)
        if has_pending_actionable_recipients:
            disposisi.status_pengajuan = 'DIBAGIKAN'
        else:
            disposisi.status_pengajuan = 'VERIFIKASI'
        # Deadlines belong to each actionable recipient and are chosen with
        # that recipient's follow-up activity.
        disposisi.deadline = None
        disposisi.offline_other_recipient = other_recipient
        disposisi.save(update_fields=[
            'status_pengajuan', 'deadline', 'offline_other_recipient', 'waktu_diedit'
        ])

        role_labels = dict(Disposisi.SHARE_ROLE_CHOICES)
        recipient_names = ', '.join([
            *(role_labels[role] for role in selected_roles),
            *([other_recipient] if other_recipient else []),
        ])
        create_log(
            disposisi,
            request.user,
            'BAGI_DISPOSISI',
            (
                f'Penerima disposisi diperbarui menjadi: {recipient_names}.'
                if recipients_were_updated
                else f'Disposisi dibagikan kepada: {recipient_names}.'
            ),
        )
        if not has_actionable_recipients:
            create_log(
                disposisi,
                request.user,
                'AJUKAN_SELESAI',
                'Tidak ada penerima yang memerlukan tindak lanjut. '
                'Menunggu persetujuan Sekretaris.',
            )

    notify_shared_recipients(
        request, disposisi, selected_role_set if is_first_share_for_stage else added_roles,
    )
    if is_offline:
        messages.success(
            request,
            f"Disposisi offline berhasil dibagikan kepada {recipient_names}.",
        )
    else:
        action_label = "Penerima disposisi berhasil diperbarui menjadi" if recipients_were_updated else "Disposisi berhasil dibagikan kepada"
        messages.success(request, f"{action_label} {recipient_names}.")
    return redirect('disposisi:detaildisposisi', pk=pk)


@login_required
@require_POST
def receive_shared_disposisi(request, pk):
    with transaction.atomic():
        disposisi = get_object_or_404(
            Disposisi.objects.select_for_update(),
            pk=pk,
        )
        recipient = disposisi.shared_recipients.select_for_update().filter(
            role=recipient_role_for_user(request.user),
        ).first()
        if recipient is None:
            raise PermissionDenied
        if not recipient.requires_action:
            messages.info(
                request,
                "Penerima Direksi tidak perlu menerima disposisi.",
            )
            return redirect('disposisi:detaildisposisi', pk=pk)
        if not (
            disposisi.tipe_disposisi in {'ONLINE', 'OFFLINE'}
            and disposisi.status_pengajuan == 'DIBAGIKAN'
        ):
            messages.error(request, "Disposisi ini tidak dapat diterima.")
            return redirect('disposisi:detaildisposisi', pk=pk)
        if recipient.agreed_at is not None:
            messages.info(request, "Disposisi ini sudah Anda selesaikan.")
            return redirect('disposisi:detaildisposisi', pk=pk)
        if recipient.received_at is not None:
            messages.info(request, "Disposisi ini sudah Anda terima.")
            return redirect('disposisi:detaildisposisi', pk=pk)

        recipient.received_at = timezone.now()
        recipient.save(update_fields=['received_at'])
        role_label = recipient.get_role_display()
        create_log(
            disposisi,
            request.user,
            'TERIMA_DISPOSISI',
            f'Disposisi diterima oleh {role_label}.',
        )

    record_activity(
        request=request,
        category='DISPOSISI',
        action='DISPOSITION_RECEIVED',
        description=f'Disposisi diterima oleh {role_label}.',
        target_type='disposisi.Disposisi',
        target_id=disposisi.pk,
        target_label=disposisi.nomor_agenda or disposisi.nomor_surat,
        metadata={'recipient_role': recipient.role},
    )
    messages.success(
        request,
        "Disposisi berhasil diterima. Selesaikan pekerjaan lalu isi tindak "
        "lanjut dan hasil akhir.",
    )
    return redirect('disposisi:detaildisposisi', pk=pk)


@login_required
@require_POST
def complete_shared_disposisi(request, pk):
    with transaction.atomic():
        disposisi = get_object_or_404(
            Disposisi.objects.select_for_update(),
            pk=pk,
        )
        recipient = disposisi.shared_recipients.select_for_update().filter(
            role=recipient_role_for_user(request.user),
        ).first()
        if recipient is None:
            raise PermissionDenied
        if not recipient.requires_action:
            messages.info(
                request,
                "Penerima Direksi tidak perlu mengisi tindak lanjut.",
            )
            return redirect('disposisi:detaildisposisi', pk=pk)
        if not (
            disposisi.tipe_disposisi in {'ONLINE', 'OFFLINE'}
            and disposisi.status_pengajuan in {'DIBAGIKAN', 'VERIFIKASI'}
        ):
            messages.error(request, "Disposisi ini tidak dapat diselesaikan.")
            return redirect('disposisi:detaildisposisi', pk=pk)
        if recipient.received_at is None:
            messages.error(
                request,
                "Terima disposisi terlebih dahulu sebelum menyelesaikannya.",
            )
            return redirect('disposisi:detaildisposisi', pk=pk)

        is_edit = recipient.agreed_at is not None
        form = RecipientActivityForm(
            request.POST,
            existing_deadline=recipient.deadline,
        )
        if not form.is_valid():
            first_error = next(iter(form.errors.values()))[0]
            messages.error(request, first_error)
            return redirect('disposisi:detaildisposisi', pk=pk)

        activity_description = form.cleaned_data['activity_description']
        follow_up_result = form.cleaned_data['follow_up_result']
        deadline = form.cleaned_data['deadline']
        recipient.activity_description = activity_description
        recipient.follow_up_result = follow_up_result
        recipient.deadline = deadline
        recipient.completed_by = request.user
        recipient.agreed_at = timezone.now()
        recipient.save(update_fields=[
            'activity_description',
            'follow_up_result',
            'deadline',
            'completed_by',
            'agreed_at',
        ])
        role_label = recipient.get_role_display()
        create_log(
            disposisi,
            request.user,
            'AKTIVITAS_PENERIMA',
            f'{role_label} — Deadline: {deadline:%d/%m/%Y} — '
            f'Tindak lanjut: {activity_description} — '
            f'Hasil akhir: {follow_up_result}',
        )

        is_complete = not disposisi.shared_recipients.exclude(
            role__in=Disposisi.INFORMATIONAL_RECIPIENT_ROLES,
        ).filter(
            agreed_at__isnull=True,
        ).exists()
        if is_complete and disposisi.status_pengajuan == 'DIBAGIKAN':
            disposisi.status_pengajuan = 'VERIFIKASI'
            disposisi.save(update_fields=['status_pengajuan', 'waktu_diedit'])
            create_log(
                disposisi,
                request.user,
                'AJUKAN_SELESAI',
                'Seluruh penerima telah menyelesaikan disposisi dan '
                'mengisi tindak lanjut serta hasil akhir. '
                'Menunggu persetujuan Sekretaris.',
            )

    record_activity(
        request=request,
        category='DISPOSISI',
        action=(
            'RECIPIENT_ACTIVITY_UPDATED'
            if is_edit
            else 'RECIPIENT_ACTIVITY_SUBMITTED'
        ),
        description=(
            f'{role_label} — Deadline: {deadline:%d/%m/%Y} — '
            f'Tindak lanjut: {activity_description} — '
            f'Hasil akhir: {follow_up_result}'
        ),
        target_type='disposisi.Disposisi',
        target_id=disposisi.pk,
        target_label=disposisi.nomor_agenda or disposisi.nomor_surat,
        metadata={
            'recipient_role': recipient.role,
            'deadline': deadline.isoformat(),
            'follow_up_result': follow_up_result,
            'all_recipients_complete': is_complete,
        },
    )
    if is_edit:
        messages.success(request, "Tindak lanjut berhasil diperbarui.")
    elif is_complete:
        messages.success(
            request,
            "Semua penerima telah mengisi tindak lanjut. "
            "Menunggu persetujuan Sekretaris.",
        )
    else:
        messages.success(
            request,
            "Tindak lanjut berhasil dikirim. Menunggu penerima lainnya.",
        )
    return redirect('disposisi:detaildisposisi', pk=pk)


@login_required
@require_POST
def approve_completed_disposisi(request, pk):
    if not request.user.can_share_disposisi:
        raise PermissionDenied

    with transaction.atomic():
        disposisi = get_object_or_404(
            Disposisi.objects.select_for_update(),
            pk=pk,
        )
        if not (
            disposisi.tipe_disposisi in {'ONLINE', 'OFFLINE'}
            and disposisi.status_pengajuan == 'VERIFIKASI'
        ):
            messages.error(
                request,
                "Disposisi ini belum siap disetujui sebagai selesai.",
            )
            return redirect('disposisi:detaildisposisi', pk=pk)
        missing_documents = disposisi.missing_completion_documents
        if missing_documents:
            messages.error(
                request,
                f'Unggah {", ".join(missing_documents)} sebelum menyelesaikan disposisi.',
            )
            return redirect('disposisi:detaildisposisi', pk=pk)
        if disposisi.shared_recipients.exclude(
            role__in=Disposisi.INFORMATIONAL_RECIPIENT_ROLES,
        ).filter(
            agreed_at__isnull=True,
        ).exists():
            messages.error(
                request,
                "Masih ada penerima yang belum mengisi tindak lanjut.",
            )
            return redirect('disposisi:detaildisposisi', pk=pk)

        disposisi.status_pengajuan = 'SELESAI'
        disposisi.save(update_fields=['status_pengajuan', 'waktu_diedit'])
        create_log(
            disposisi,
            request.user,
            'SELESAI',
            'Sekretaris menyetujui penyelesaian disposisi setelah '
            'memeriksa tindak lanjut seluruh penerima.',
        )

    record_activity(
        request=request,
        category='DISPOSISI',
        action='COMPLETION_APPROVED',
        description='Sekretaris menyetujui disposisi sebagai selesai.',
        target_type='disposisi.Disposisi',
        target_id=disposisi.pk,
        target_label=disposisi.nomor_agenda or disposisi.nomor_surat,
    )
    messages.success(request, "Penyelesaian disposisi telah disetujui.")
    return redirect('disposisi:detaildisposisi', pk=pk)


@login_required
@require_POST
def return_to_previous_disposisi_step(request, pk):
    if not request.user.can_share_disposisi:
        raise PermissionDenied

    with transaction.atomic():
        disposisi = get_object_or_404(Disposisi.objects.select_for_update(), pk=pk)
        previous_step = _previous_disposisi_step(disposisi)
        if (
            previous_step is None
            or request.POST.get('previous_step_token') != disposisi.waktu_diedit.isoformat()
        ):
            messages.error(request, 'Tahap disposisi telah berubah atau tidak dapat dikembalikan.')
            return redirect('disposisi:detaildisposisi', pk=pk)

        step, label = previous_step
        update_fields = ['status_pengajuan', 'waktu_diedit']
        recipient = None
        if step == 'verification':
            disposisi.status_pengajuan = 'VERIFIKASI'
        elif step == 'follow_up':
            recipient = disposisi.shared_recipients.select_for_update().exclude(
                role__in=Disposisi.INFORMATIONAL_RECIPIENT_ROLES,
            ).filter(agreed_at__isnull=False).order_by('-agreed_at', '-pk').first()
            if recipient is not None:
                recipient.agreed_at = None
                recipient.save(update_fields=['agreed_at'])
            disposisi.status_pengajuan = 'DIBAGIKAN'
        elif step == 'sharing':
            disposisi.status_pengajuan = 'DIISI'
        elif step == 'dirut_review':
            disposisi.dirut_reviewed_at = None
            disposisi.dirut_reviewed_by = None
            update_fields.extend(['dirut_reviewed_at', 'dirut_reviewed_by'])
        elif step in {'dirut_signing', 'director_signing'}:
            disposisi.status_pengajuan = 'DIAJUKAN'
            if disposisi.tujuan != 'DIREKSI':
                content_field, date_field = 'isi_disposisi', 'signed_on'
            elif step == 'dirut_signing':
                content_field, date_field = 'isi_disposisi_dirut', 'dirut_signed_on'
            else:
                content_field, date_field = 'isi_disposisi_direktur', 'direktur_signed_on'
            if step == 'dirut_signing':
                disposisi.isi_disposisi_dirut_draft = getattr(disposisi, content_field)
                setattr(disposisi, content_field, '')
                update_fields.extend(['isi_disposisi_dirut_draft', content_field])
            setattr(disposisi, date_field, None)
            update_fields.append(date_field)

        disposisi.save(update_fields=update_fields)
        description = f'Disposisi dikembalikan ke tahap {label}.'
        if recipient is not None:
            description += f'Tindak lanjut {recipient.get_role_display()} dibuka kembali.'
        create_log(disposisi, request.user, 'KEMBALIKAN_TAHAP', description)

    messages.success(request, description)
    return redirect('disposisi:detaildisposisi', pk=pk)


def _restart_online_signing(disposisi):
    disposisi.status_pengajuan = 'DIAJUKAN'
    disposisi.isi_disposisi = ''
    disposisi.isi_disposisi_dirut = ''
    disposisi.isi_disposisi_dirut_draft = ''
    disposisi.isi_disposisi_direktur = ''
    disposisi.signed_on = None
    disposisi.dirut_signed_on = None
    disposisi.direktur_signed_on = None
    disposisi.dirut_reviewed_at = None
    disposisi.dirut_reviewed_by = None
    disposisi.suggested_recipient_roles = []
    disposisi.save(update_fields=[
        'status_pengajuan', 'isi_disposisi', 'isi_disposisi_dirut',
        'isi_disposisi_dirut_draft', 'isi_disposisi_direktur', 'signed_on',
        'dirut_signed_on', 'direktur_signed_on', 'dirut_reviewed_at',
        'dirut_reviewed_by', 'suggested_recipient_roles', 'waktu_diedit',
    ])


@login_required
@require_POST
def cancel_completed_disposisi(request, pk):
    if not request.user.can_share_disposisi:
        raise PermissionDenied

    with transaction.atomic():
        disposisi = get_object_or_404(
            Disposisi.objects.select_for_update(),
            pk=pk,
        )
        if (
            disposisi.status_pengajuan != 'SELESAI'
            or disposisi.tipe_disposisi != 'ONLINE'
            or disposisi.is_legacy_import
            or disposisi.document_type in Disposisi.SIMPLE_ARCHIVE_TYPES
        ):
            messages.error(request, "Hanya disposisi online yang selesai dapat dikembalikan ke awal pengisian Baju Surat.")
            return redirect('disposisi:detaildisposisi', pk=pk)

        _restart_online_signing(disposisi)
        create_log(
            disposisi,
            request.user,
            'BATAL_SELESAI',
            'Sekretaris membatalkan penyelesaian dan mengosongkan isi serta tanda tangan Baju Surat.',
        )

    record_activity(
        request=request,
        category='DISPOSISI',
        action='COMPLETION_CANCELLED',
        description='Sekretaris mengembalikan disposisi selesai ke awal pengisian Baju Surat.',
        target_type='disposisi.Disposisi',
        target_id=disposisi.pk,
        target_label=disposisi.nomor_agenda or disposisi.nomor_surat,
    )
    messages.success(request, "Disposisi dikembalikan ke awal pengisian Baju Surat.")
    return redirect('disposisi:detaildisposisi', pk=pk)


@login_required
@disposisi_editor_required
@require_POST
def upload_offline_file(request, pk):
    with transaction.atomic():
        disposisi = get_object_or_404(Disposisi.objects.select_for_update(), pk=pk)
        if (
            disposisi.tipe_disposisi != 'OFFLINE'
            or disposisi.status_pengajuan not in {'DIISI', 'DIBAGIKAN', 'VERIFIKASI'}
            or disposisi.dokumen_disposisi
        ):
            raise Http404
        form = DisposisiUploadForm(request.POST, request.FILES, instance=disposisi)
        if form.is_valid():
            form.save(commit=False).save(update_fields=['dokumen_disposisi', 'waktu_diedit'])
            create_log(disposisi, request.user, 'UPLOAD_DISPOSISI', 'File disposisi offline berhasil diunggah.')
            messages.success(request, 'File disposisi offline berhasil diunggah.')
        else:
            messages.error(request, form.errors['dokumen_disposisi'][0])
    return redirect('disposisi:detaildisposisi', pk=pk)


@login_required
@disposisi_editor_required
@require_POST
def upload_letter_document(request, pk):
    with transaction.atomic():
        disposisi = get_object_or_404(Disposisi.objects.select_for_update(), pk=pk)
        if disposisi.document_type not in {'surat_masuk', 'nota_dinas', 'surat_keluar'}:
            raise Http404
        if disposisi.requires_letter_signature and disposisi.status_pengajuan != 'DIBUAT':
            raise PermissionDenied
        form = DisposisiLetterUploadForm(request.POST, request.FILES, instance=disposisi)
        if form.is_valid():
            form.save(commit=False).save(update_fields=['dokumen_surat_masuk', 'waktu_diedit'])
            create_log(disposisi, request.user, 'DIEDIT', 'Dokumen surat diunggah.')
            messages.success(request, 'Dokumen surat berhasil diunggah.')
        else:
            messages.error(request, 'Dokumen harus berupa PDF, JPG, JPEG, atau PNG berukuran maksimal 10 MB.')
    return redirect('disposisi:detaildisposisi', pk=pk)


@login_required
@disposisi_editor_required
@require_POST
def request_letter_signature(request, pk):
    with transaction.atomic():
        letter = get_object_or_404(Disposisi.objects.select_for_update(), pk=pk)
        if not letter.requires_letter_signature or letter.status_pengajuan != 'DIBUAT':
            raise PermissionDenied
        if not letter.dokumen_surat_masuk:
            messages.error(request, 'Unggah dokumen surat sebelum mengirim permintaan tanda tangan.')
            return redirect('disposisi:detaildisposisi', pk=pk)
        try:
            open_letter_pdf(letter.dokumen_surat_masuk)
        except (OSError, ValueError, PdfReadError):
            messages.error(request, 'Dokumen tidak dapat dibuka. Unggah PDF tanpa kata sandi atau gambar yang valid.')
            return redirect('disposisi:detaildisposisi', pk=pk)

        letter.status_pengajuan = 'TUNGGU_TTD'
        letter.save(update_fields=['status_pengajuan', 'waktu_diedit'])
        create_log(
            letter, request.user, 'AJUKAN_DISPOSISI',
            f'Surat dikirim kepada {letter.get_tujuan_display()} untuk ditandatangani.',
        )
    messages.success(request, 'Permintaan tanda tangan berhasil dikirim.')
    return redirect('disposisi:detaildisposisi', pk=pk)


@login_required
@disposisi_director_required
@require_http_methods(['GET', 'POST'])
@never_cache
def return_signed_letter(request, pk):
    letter = get_object_or_404(Disposisi, pk=pk)
    if not letter.can_sign_letter(request.user):
        raise PermissionDenied
    form = LetterSignatureForm(request.POST if request.method == 'POST' else None)
    try:
        reader = open_letter_pdf(letter.dokumen_surat_masuk)
    except (OSError, ValueError, PdfReadError):
        messages.error(request, 'Dokumen asli tidak dapat dibuka untuk ditandatangani.')
        return redirect('disposisi:detaildisposisi', pk=pk)

    if form.is_bound and form.is_valid():
        try:
            signed_pdf = add_signature(reader, form.cleaned_data['page'], form.cleaned_data['strokes'])
        except (IndexError, ValueError, PdfReadError):
            form.add_error(None, 'Tanda tangan tidak dapat disimpan pada halaman tersebut.')
        else:
            with transaction.atomic():
                locked_letter = get_object_or_404(Disposisi.objects.select_for_update(), pk=pk)
                if not locked_letter.can_sign_letter(request.user):
                    raise PermissionDenied
                locked_letter.signed_letter = ContentFile(
                    signed_pdf, name=f'Surat-{pk}-Bertanda-Tangan.pdf',
                )
                locked_letter.status_pengajuan = 'TERIMA_TTD'
                locked_letter.save(update_fields=['signed_letter', 'status_pengajuan', 'waktu_diedit'])
                create_log(
                    locked_letter, request.user, 'UPLOAD_DISPOSISI',
                    'Surat ditandatangani online dan dikirim kembali kepada Sekretaris.',
                )
            messages.success(request, 'Surat bertanda tangan berhasil dikirim kembali kepada Sekretaris.')
            return redirect('disposisi:detaildisposisi', pk=pk)

    return render(request, 'letter_signature.html', {
        'letter': letter, 'form': form, 'page_count': len(reader.pages),
    })


@login_required
@disposisi_director_required
@require_GET
@never_cache
def letter_signature_page(request, pk, page):
    letter = get_object_or_404(Disposisi, pk=pk)
    if not letter.can_sign_letter(request.user):
        raise PermissionDenied
    try:
        png = render_signature_page(letter.dokumen_surat_masuk, page)
    except IndexError as exc:
        raise Http404 from exc
    except (OSError, ValueError, PdfiumError):
        return HttpResponse('Halaman surat tidak dapat ditampilkan.', status=422)
    return HttpResponse(png, content_type='image/png')


@login_required
@disposisi_editor_required
@require_POST
def receive_signed_letter(request, pk):
    with transaction.atomic():
        letter = get_object_or_404(Disposisi.objects.select_for_update(), pk=pk)
        if not letter.requires_letter_signature or letter.status_pengajuan != 'TERIMA_TTD':
            raise PermissionDenied
        if not letter.dokumen_surat_masuk or not letter.signed_letter:
            messages.error(request, 'Dokumen asli dan surat bertanda tangan wajib tersedia.')
            return redirect('disposisi:detaildisposisi', pk=pk)

        letter.status_pengajuan = 'SELESAI'
        letter.save(update_fields=['status_pengajuan', 'waktu_diedit'])
        create_log(letter, request.user, 'SELESAI', 'Sekretaris menerima surat bertanda tangan.')
    messages.success(request, 'Surat bertanda tangan diterima dan proses selesai.')
    return redirect('disposisi:detaildisposisi', pk=pk)


@login_required
@never_cache
def download_disposisi_pdf(request, pk):
    disposisi = get_object_or_404(
        visible_disposisi_for_user(request.user),
        pk=pk,
    )
    if disposisi.document_type in Disposisi.SIMPLE_ARCHIVE_TYPES:
        return _archive_letter_file_redirect(request, disposisi, 'disposisi:download_document')
    record_activity(
        request=request,
        category='DISPOSISI',
        action='DOWNLOAD_PDF',
        description='Disposition PDF generated and downloaded.',
        target_type='disposisi.Disposisi',
        target_id=disposisi.pk,
        target_label=disposisi.nomor_agenda or disposisi.nomor_surat,
    )

    response = HttpResponse(
        _render_disposisi_pdf(request, disposisi),
        content_type='application/pdf',
    )
    filename = f'Disposisi-{disposisi.nomor_agenda}.pdf'
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    return response


def _cover_recipient_roles(disposisi):
    if disposisi.tipe_disposisi == 'ONLINE' and disposisi.status_pengajuan == 'DIAJUKAN':
        return set()
    return set(disposisi.shared_recipients.values_list('role', flat=True))


def _render_disposisi_pdf(request, disposisi):
    if disposisi.document_type in Disposisi.SIMPLE_ARCHIVE_TYPES:
        raise Http404
    recipient_roles = sorted(_cover_recipient_roles(disposisi))
    modified_version = int(disposisi.waktu_diedit.timestamp() * 1_000_000)
    role_version = '-'.join(recipient_roles) or 'none'
    cache_key = f'disposisi-pdf:layout-15:{disposisi.pk}:{modified_version}:{role_version}'
    cached_pdf = cache.get(cache_key)
    if cached_pdf is not None:
        return cached_pdf

    html_string = render_to_string(
        'disposisi_pdf.html',
        {
            'disposisi': disposisi,
            'selected_recipient_roles': recipient_roles,
            'all_kadiv_selected': Disposisi.ALL_KADIV_ROLES <= set(recipient_roles),
        },
    )
    pdf_bytes = HTML(
        string=html_string,
        base_url=request.build_absolute_uri('/'),
    ).write_pdf()
    cache.set(
        cache_key,
        pdf_bytes,
        timeout=settings.GENERATED_PDF_CACHE_TIMEOUT,
    )
    return pdf_bytes


@login_required
@never_cache
def combined_director_document(request, pk):
    disposisi = get_object_or_404(
        visible_disposisi_for_user(request.user),
        pk=pk,
    )
    if disposisi.document_type in Disposisi.SIMPLE_ARCHIVE_TYPES:
        return _archive_letter_file_redirect(request, disposisi, 'disposisi:preview_document')
    if not disposisi.dokumen_surat_masuk:
        raise Http404

    modified_version = int(disposisi.waktu_diedit.timestamp() * 1_000_000)
    cache_key = f'disposisi-combined-pdf:layout-13:{disposisi.pk}:{modified_version}'
    combined_pdf = cache.get(cache_key)
    if combined_pdf is None:
        writer = PdfWriter()
        try:
            letter_reader = PdfReader(BytesIO(
                letter_pdf_bytes(disposisi.dokumen_surat_masuk)
            ))
            preview_reader = PdfReader(BytesIO(
                _render_disposisi_pdf(request, disposisi)
            ))
            for page in preview_reader.pages:
                writer.add_page(page)
            for page in letter_reader.pages:
                writer.add_page(page)
        except (OSError, ValueError, PdfReadError) as exc:
            raise Http404('Dokumen PDF tidak dapat diproses.') from exc

        output = BytesIO()
        writer.write(output)
        combined_pdf = output.getvalue()
        cache.set(
            cache_key,
            combined_pdf,
            timeout=settings.GENERATED_PDF_CACHE_TIMEOUT,
        )
    response = HttpResponse(combined_pdf, content_type='application/pdf')
    filename = f'Dokumen-{disposisi.document_label.replace(" ", "-")}-{disposisi.nomor_agenda}.pdf'
    response['Content-Disposition'] = content_disposition_header(
        as_attachment=False,
        filename=filename,
    )
    response['Cache-Control'] = 'private, no-store, max-age=0'
    response['X-Content-Type-Options'] = 'nosniff'
    record_activity(
        request=request,
        category='DISPOSISI',
        action='VIEW_COMBINED_PDF',
        description='Incoming letter and disposition opened as one combined PDF.',
        target_type='disposisi.Disposisi',
        target_id=disposisi.pk,
        target_label=disposisi.nomor_agenda or disposisi.nomor_surat,
    )
    return _archive_preview_response(request, response)


def _document_or_404(user, pk, kind):
    field_name = {
        "surat-masuk": "dokumen_surat_masuk",
        "disposisi": "dokumen_disposisi",
        "surat-bertanda-tangan": "signed_letter",
    }.get(kind)
    if field_name is None:
        raise Http404

    disposisi = get_object_or_404(
        visible_disposisi_for_user(user),
        pk=pk,
    )
    document = getattr(disposisi, field_name)
    if not document:
        raise Http404
    return disposisi, document


def _protected_document_response(request, document, *, as_attachment):
    """Serve an authorized document through Nginx or directly in local use."""
    filename = document.name.rsplit("/", 1)[-1]
    content_type = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    if request.META.get("HTTP_X_FORWARDED_FOR"):
        response = HttpResponse(content_type=content_type)
        response["Content-Disposition"] = content_disposition_header(
            as_attachment=as_attachment,
            filename=filename,
        )
        response["X-Accel-Redirect"] = (
            f"/protected-media/{quote(document.name, safe='/')}"
        )
    else:
        try:
            response = FileResponse(
                document.open("rb"),
                as_attachment=as_attachment,
                filename=filename,
                content_type=content_type,
            )
        except (OSError, ValueError) as exc:
            raise Http404("Dokumen tidak dapat dibuka.") from exc
    response["Cache-Control"] = "private, no-store, max-age=0"
    response["X-Content-Type-Options"] = "nosniff"
    return response


@login_required
@require_GET
@never_cache
def preview_document(request, pk, kind):
    disposisi, document = _document_or_404(request.user, pk, kind)
    response = render(request, 'disposisi_document_file_preview.html', {
        'disposisi': disposisi,
        'kind': kind,
        'filename': os.path.basename(document.name),
        'document_label': {
            'surat-masuk': f'Dokumen {disposisi.document_label}',
            'disposisi': 'Dokumen Disposisi',
            'surat-bertanda-tangan': 'Surat Bertanda Tangan',
        }[kind],
    })
    return _archive_preview_response(request, response)


@login_required
@require_GET
@never_cache
def view_document(request, pk, kind):
    _, document = _document_or_404(request.user, pk, kind)
    response = _protected_document_response(
        request,
        document,
        as_attachment=False,
    )
    response['X-Frame-Options'] = 'SAMEORIGIN'
    return response


@login_required
@require_GET
@never_cache
def download_document(request, pk, kind):
    """Authorize a document and return it as a download."""
    _, document = _document_or_404(request.user, pk, kind)
    return _protected_document_response(
        request,
        document,
        as_attachment=True,
    )


def _uploaded_disposisi_or_404(user, pk):
    disposisi = get_object_or_404(
        visible_disposisi_for_user(user),
        pk=pk,
    )
    if not disposisi.dokumen_disposisi:
        raise Http404
    return disposisi


@login_required
@require_GET
@never_cache
def preview_uploaded_disposisi(request, pk):
    disposisi = _uploaded_disposisi_or_404(request.user, pk)
    return render(request, 'disposisi_document_preview.html', {
        'disposisi': disposisi,
        'filename': os.path.basename(disposisi.dokumen_disposisi.name),
    })


@login_required
@require_GET
@never_cache
def view_uploaded_disposisi(request, pk):
    disposisi = _uploaded_disposisi_or_404(request.user, pk)
    document = disposisi.dokumen_disposisi
    filename = os.path.basename(document.name)
    content_type = (
        mimetypes.guess_type(filename)[0]
        or 'application/octet-stream'
    )
    return FileResponse(
        document.open('rb'),
        as_attachment=False,
        filename=filename,
        content_type=content_type,
    )


@login_required
@require_GET
@never_cache
def download_uploaded_disposisi(request, pk):
    disposisi = _uploaded_disposisi_or_404(request.user, pk)
    document = disposisi.dokumen_disposisi
    filename = os.path.basename(document.name)
    content_type = (
        mimetypes.guess_type(filename)[0]
        or 'application/octet-stream'
    )
    return FileResponse(
        document.open('rb'),
        as_attachment=True,
        filename=filename,
        content_type=content_type,
    )
