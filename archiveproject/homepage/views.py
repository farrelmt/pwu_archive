from django.shortcuts import get_object_or_404, render, redirect
from django.contrib.auth.decorators import login_required
from django.contrib.auth import update_session_auth_hash
from django.core.paginator import Paginator
from django.db.models import Q
from django.db.models.deletion import ProtectedError
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.exceptions import ObjectDoesNotExist, PermissionDenied
from django.http import HttpResponse
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_http_methods
from .models import AppSetting
from .forms import ReportForm
from django.conf import settings
from .services import inbox_disposisi_for_user, related_disposisi_for_user
from .context_processors import notification_count_for_request
from accounts.audit import record_activity
from accounts.tasks import encoded_attachment, queue_email_message
from accounts.models import ActivityLog
from accounts.access import can_manage_members, has_system_access, member_admin_required
from accounts.forms import MemberAccessForm, PersonalSettingsForm
from accounts.directory import MEMBER_DIVISION_ORDER, member_division
from koperasi.models import KoperasiAccess
import textwrap
import re
from datetime import date
from urllib.parse import urlsplit
from archiveproject.host_routing import portal_base_url, request_hostname, request_system
from django.urls import reverse
from disposisi.models import Disposisi
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill


def _natural_sort_key(value):
    """Sort identifiers containing numbers by their numeric value."""
    return tuple(
        int(part) if part.isdigit() else part.casefold()
        for part in re.split(r"(\d+)", value or "")
    )


def root(request):
    hostname = request_hostname(request)
    if hostname in settings.LANDING_HOSTS:
        if not request.user.is_authenticated:
            return redirect('accounts:login')
        archive_url = reverse('accounts:system_launch', args=['archive'])
        koperasi_url = reverse('accounts:system_launch', args=['koperasi'])
        risk_url = reverse('accounts:system_launch', args=['risk'])
        inventory_url = reverse('accounts:system_launch', args=['inventory'])
        monitoring_url = reverse('accounts:system_launch', args=['monitoring'])

        director_archive_only = not request.user.is_superuser and request.user.role in {
            'direktur', 'direktur_utama', 'direktur_umum',
        }
        return render(request, 'landing.html', {
            'active_page': 'home',
            'archive_url': archive_url,
            'koperasi_url': koperasi_url,
            'risk_url': risk_url,
            'inventory_url': inventory_url,
            'monitoring_url': monitoring_url,
            'can_manage_members': can_manage_members(request.user),
            'can_access_archive': has_system_access(request.user, 'archive'),
            'can_access_koperasi': (
                not director_archive_only
                and has_system_access(request.user, 'koperasi')
            ),
            'can_access_risk': (
                not director_archive_only
                and has_system_access(request.user, 'risk')
            ),
            'can_access_inventory': (
                not director_archive_only
                and has_system_access(request.user, 'inventory')
            ),
            'can_access_monitoring': has_system_access(request.user, 'monitoring'),
        })
    return dashboard(request)


@member_admin_required
def member_list(request):
    search = request.GET.get("search", "").strip()
    sort = request.GET.get("sort", "name")
    direction = request.GET.get("direction", "asc")
    if sort not in {"name", "username", "role", "status"}:
        sort = "name"
    if direction not in {"asc", "desc"}:
        direction = "asc"
    users = get_user_model().objects.all().order_by("first_name", "last_name", "username")
    if search:
        users = users.filter(
            Q(username__icontains=search)
            | Q(first_name__icontains=search)
            | Q(last_name__icontains=search)
            | Q(email__icontains=search)
        )
    users = users.select_related("inventory_access").prefetch_related(
        "koperasi_accesses", "risk_accesses__division"
    )
    rows = []
    for user in users:
        koperasi_accesses = [
            access for access in user.koperasi_accesses.all()
            if access.company_id is None and access.is_active
        ]
        risk_accesses = [access for access in user.risk_accesses.all() if access.is_active]
        try:
            inventory_access = user.inventory_access
        except ObjectDoesNotExist:
            inventory_access = None
        roles = []
        archive_role = user.get_role_display()
        if archive_role:
            roles.append(archive_role)
        roles.extend(access.get_role_display() for access in koperasi_accesses)
        roles.extend(access.get_role_display() for access in risk_accesses)
        if inventory_access and inventory_access.is_active:
            roles.append(inventory_access.get_role_display())
        rows.append({
            "user": user,
            "roles": list(dict.fromkeys(roles)),
            "division": member_division(user),
        })

    grouped_rows = {division: [] for division in MEMBER_DIVISION_ORDER}
    for row in rows:
        grouped_rows[row["division"]].append(row)
    member_groups = []
    for division in MEMBER_DIVISION_ORDER:
        division_rows = grouped_rows[division]
        if not division_rows:
            continue
        division_rows.sort(key=lambda row: _natural_sort_key(row["user"].username))
        member_groups.append({"name": division, "rows": division_rows})

    key_functions = {
        "name": lambda row: (row["user"].get_full_name() or "").casefold(),
        "username": lambda row: _natural_sort_key(row["user"].username),
        "role": lambda row: ", ".join(row["roles"]).casefold(),
        "status": lambda row: row["user"].is_active,
    }
    rows.sort(key=key_functions[sort], reverse=direction == "desc")
    return render(request, "member_list.html", {
        "active_page": "members",
        "can_manage_members": True,
        "rows": rows,
        "search": search,
        "sort": sort,
        "direction": direction,
        "member_groups": member_groups,
        "member_count": len(rows),
    })


@member_admin_required
@require_http_methods(["GET"])
def member_export(request):
    """Download every account, independent of the list search filter."""
    def excel_text(value):
        value = str(value or "")
        return "'" + value if value.startswith(("=", "+", "-", "@", "\t", "\r")) else value

    users = get_user_model().objects.all().order_by("username").prefetch_related(
        "koperasi_accesses", "risk_accesses__division", "inventory_access"
    )
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Akun"
    sheet.append([
        "Nama", "Username", "Email", "Telepon", "Divisi",
        "Role Utama", "Role Koperasi", "Role Manajemen Risiko",
        "Role Inventaris", "Deskripsi Pekerjaan", "Status",
    ])
    for cell in sheet[1]:
        cell.font = Font(bold=True, color="FFFFFF")
        cell.fill = PatternFill("solid", fgColor="1E3A8A")
    for user in users:
        koperasi_roles = ", ".join(
            access.get_role_display() for access in user.koperasi_accesses.all()
            if access.company_id is None and access.is_active
        )
        risk_roles = ", ".join(
            access.get_role_display() for access in user.risk_accesses.all()
            if access.is_active
        )
        try:
            inventory_access = user.inventory_access
        except ObjectDoesNotExist:
            inventory_access = None
        sheet.append([excel_text(value) for value in [
            user.get_full_name(), user.username, user.email, user.phone,
            member_division(user), user.get_role_display(),
            koperasi_roles, risk_roles,
            inventory_access.get_role_display()
            if inventory_access and inventory_access.is_active else "",
            user.job_description, "Aktif" if user.is_active else "Nonaktif",
        ]])
    sheet.freeze_panes = "A2"
    sheet.auto_filter.ref = sheet.dimensions
    for column, width in {
        "A": 28, "B": 25, "C": 32, "D": 20, "E": 28, "F": 28,
        "G": 30, "H": 30, "I": 26, "J": 45, "K": 12,
    }.items():
        sheet.column_dimensions[column].width = width
    response = HttpResponse(
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )
    response["Content-Disposition"] = 'attachment; filename="seluruh-akun-pwu.xlsx"'
    response["Cache-Control"] = "private, no-store"
    workbook.save(response)
    return response


@member_admin_required
@require_http_methods(["GET", "POST"])
def member_create(request):
    form = MemberAccessForm(request.POST or None, actor=request.user)
    if request.method == "POST" and form.is_valid():
        user = form.save()
        record_activity(
            request=request,
            category="ACCOUNT",
            action="MEMBER_CREATED",
            description=f"Membuat akun dan mengatur akses untuk {user.username}.",
            target_type="SystemUser",
            target_id=user.pk,
            target_label=user.username,
        )
        messages.success(request, f"Member {user.username} berhasil dibuat.")
        return redirect("homepage:member_list")
    return render(request, "member_form.html", {"form": form, "is_create": True})


@member_admin_required
@require_http_methods(["GET", "POST"])
def member_edit(request, pk):
    user = get_object_or_404(get_user_model(), pk=pk)
    form = MemberAccessForm(request.POST or None, instance=user, actor=request.user)
    if request.method == "POST" and form.is_valid():
        user = form.save()
        record_activity(
            request=request,
            category="ACCOUNT",
            action="MEMBER_UPDATED",
            description=f"Memperbarui akun dan akses untuk {user.username}.",
            target_type="SystemUser",
            target_id=user.pk,
            target_label=user.username,
        )
        messages.success(request, f"Akses {user.username} berhasil diperbarui.")
        return redirect("homepage:member_list")
    return render(request, "member_form.html", {"form": form, "member": user, "is_create": False})


@member_admin_required
@require_http_methods(["GET", "POST"])
def member_delete(request, pk):
    user = get_object_or_404(get_user_model(), pk=pk)
    if user == request.user:
        messages.error(request, "Anda tidak dapat menghapus akun yang sedang digunakan.")
        return redirect("homepage:member_edit", pk=user.pk)

    has_disposition_history = user.userlog.exists()
    if request.method == "POST":
        if has_disposition_history:
            messages.error(
                request,
                "Akun memiliki riwayat disposisi dan tidak dapat dihapus. "
                "Nonaktifkan akun untuk mempertahankan histori.",
            )
            return redirect("homepage:member_edit", pk=user.pk)

        username = user.username
        user_pk = user.pk
        try:
            user.delete()
        except ProtectedError:
            messages.error(
                request,
                "Akun masih digunakan oleh data operasional dan tidak dapat dihapus. "
                "Nonaktifkan akun sebagai gantinya.",
            )
            return redirect("homepage:member_edit", pk=user_pk)

        record_activity(
            request=request,
            category="ACCOUNT",
            action="MEMBER_DELETED",
            description=f"Menghapus akun {username}.",
            target_type="SystemUser",
            target_id=user_pk,
            target_label=username,
        )
        messages.success(request, f"Akun {username} berhasil dihapus.")
        return redirect("homepage:member_list")

    return render(request, "member_confirm_delete.html", {
        "member": user,
        "has_disposition_history": has_disposition_history,
    })


@login_required(login_url="accounts:login")
@require_http_methods(["GET", "POST"])
def personal_settings(request):
    if request_hostname(request) not in settings.LANDING_HOSTS:
        origin = request_system(request)
        url = f"{portal_base_url(request)}/settings/"
        return redirect(f"{url}?from={origin}" if origin else url)
    origin = request.GET.get("from")
    if origin is None:
        try:
            referrer = urlsplit(request.META.get("HTTP_REFERER", ""))
            referrer_host = (referrer.hostname or "").lower()
        except ValueError:
            referrer = urlsplit("")
            referrer_host = ""
        system_hosts = {
            "archive": settings.ARCHIVE_HOSTS,
            "koperasi": settings.KOPERASI_HOSTS,
            "risk": settings.RISK_HOSTS,
            "inventory": settings.INVENTORY_HOSTS,
            "monitoring": settings.MONITOR_HOSTS,
        }
        origin = next(
            (system for system, hosts in system_hosts.items() if referrer_host in hosts),
            None,
        )
        if origin is None and (
            referrer_host not in settings.LANDING_HOSTS
            or referrer.path == reverse("homepage:personal_settings")
        ):
            origin = request.session.get("settings_return_system")
    if origin in {"archive", "koperasi", "risk", "inventory", "monitoring"} and has_system_access(request.user, origin):
        request.session["settings_return_system"] = origin
    else:
        origin = None
        request.session.pop("settings_return_system", None)
    return_url = (
        reverse("accounts:system_launch", args=[origin])
        if origin
        else reverse("homepage:dashboard")
    )
    user = request.user
    original = {
        "username": user.username,
        "first_name": user.first_name,
        "last_name": user.last_name,
        "email": user.email,
        "phone": user.phone,
        "job_description": user.job_description,
    }
    role_rows = []
    if user.role:
        role_rows.append({"system": "Role utama", "roles": [user.get_role_display()]})
    koperasi_roles = list(
        user.koperasi_accesses.filter(is_active=True, company__isnull=True)
    )
    if koperasi_roles:
        role_rows.append({
            "system": "Sistem Koperasi",
            "roles": [access.get_role_display() for access in koperasi_roles],
        })
    risk_roles = list(user.risk_accesses.filter(is_active=True))
    if risk_roles:
        role_rows.append({
            "system": "Manajemen Risiko",
            "roles": [access.get_role_display() for access in risk_roles],
        })
    try:
        inventory_access = user.inventory_access
    except ObjectDoesNotExist:
        inventory_access = None
    if inventory_access and inventory_access.is_active:
        role_rows.append({
            "system": "Sistem Inventaris",
            "roles": [inventory_access.get_role_display()],
        })
    form = PersonalSettingsForm(request.POST or None, instance=user)
    if request.method == "POST" and form.is_valid():
        password_changed = bool(form.cleaned_data.get("new_password"))
        user = form.save()
        if password_changed:
            update_session_auth_hash(request, user)
        changed_fields = [
            field_name
            for field_name, old_value in original.items()
            if getattr(user, field_name) != old_value
        ]
        if password_changed:
            changed_fields.append("password")
        record_activity(
            request=request,
            category="ACCOUNT",
            action="PROFILE_UPDATED",
            description="Pengguna memperbarui profil pribadinya.",
            target_type="SystemUser",
            target_id=user.pk,
            target_label=user.username,
            metadata={"changed_fields": changed_fields},
        )
        messages.success(request, "Informasi akun berhasil diperbarui.")
        settings_url = reverse("homepage:personal_settings")
        return redirect(f"{settings_url}?from={origin}" if origin else settings_url)
    return render(request, "personal_settings.html", {
        "active_page": "settings",
        "can_manage_members": can_manage_members(user),
        "form": form,
        "return_url": return_url,
        "division": member_division(user),
        "role_rows": role_rows,
    })


@login_required(login_url='accounts:login')
def dashboard(request):
    links = []
    if request.user.can_view_all_archive:
        links.extend([
            {"page": "disposisi", "url": "disposisi", "title": "Surat Masuk", "icon": "disposisi"},
            {"page": "nota_dinas", "url": "notadinas", "title": "Nota Dinas", "icon": "nota_dinas"},
            {"page": "surat_keluar", "url": "suratkeluar", "title": "Surat Keluar", "icon": "surat_keluar"},
            {"page": "surat_tugas_kuasa", "url": "surattugaskuasa", "title": "Surat Tugas/Kuasa", "icon": "surat_keluar"},
        ])
    links.extend([
        {"page": "inbox", "url": "inbox", "title": "Inbox", "icon": "inbox"},
        {"page": "monitor", "url": "monitor", "title": "Monitor", "icon": "monitor"},
    ])
    if request.user.can_edit_disposisi:
        links.append({"page": "divisi", "url": "divisi", "title": "Divisi", "icon": "divisi"})
    pending_online_count = notification_count_for_request(request, refresh=True)
    return render(request, 'dashboard.html', {
        'links': links,
        'pending_online_count': pending_online_count,
    })

@login_required(login_url='accounts:login')
def nota_dinas(request):
    if not request.user.can_view_all_archive:
        raise PermissionDenied
    from disposisi.views import list_disposisi
    return list_disposisi(request, document_type='nota_dinas')

@login_required(login_url='accounts:login')
def surat_keluar(request):
    if not request.user.can_view_all_archive:
        raise PermissionDenied
    from disposisi.views import list_disposisi
    return list_disposisi(request, document_type='surat_keluar')


@login_required(login_url='accounts:login')
def surat_tugas_kuasa(request):
    if not request.user.can_view_all_archive:
        raise PermissionDenied
    from disposisi.views import list_disposisi
    return list_disposisi(request, document_type='surat_tugas_kuasa')


def _document_list_context(request, queryset):
    allowed_sorts = {
        'received': 'tanggal_surat_diterima',
        'agenda': 'nomor_agenda',
        'letter': 'nomor_surat',
        'sender': 'pengirim',
        'destination': 'tujuan',
        'subject': 'perihal',
        'status': 'status_pengajuan',
    }
    sort = request.GET.get('sort', 'updated')
    order = request.GET.get('order', 'desc')
    if sort not in allowed_sorts:
        sort = 'updated'
    if order not in {'asc', 'desc'}:
        order = 'desc'

    sort_field = allowed_sorts.get(sort, 'waktu_diedit')
    if order == 'desc':
        sort_field = f'-{sort_field}'
    documents = queryset.order_by(sort_field, '-pk')

    search = request.GET.get('search', '').strip()
    if search:
        documents = documents.filter(
            Q(nomor_agenda__icontains=search)
            | Q(nomor_surat__icontains=search)
            | Q(pengirim__icontains=search)
            | Q(perihal__icontains=search)
        )

    letter_date = request.GET.get('letter_date', '').strip()
    received_date = request.GET.get('received_date', '').strip()
    destination = request.GET.get('destination', '').strip().upper()
    status = request.GET.get('status', '').strip().upper()

    try:
        parsed_letter_date = date.fromisoformat(letter_date) if letter_date else None
    except ValueError:
        parsed_letter_date = None
        letter_date = ''
    try:
        parsed_received_date = (
            date.fromisoformat(received_date) if received_date else None
        )
    except ValueError:
        parsed_received_date = None
        received_date = ''

    destination_choices = dict(Disposisi.TUJUAN_CHOICES)
    status_choices = dict(Disposisi.STATUS_CHOICES)
    if destination not in destination_choices:
        destination = ''
    if status not in status_choices:
        status = ''

    if parsed_letter_date:
        documents = documents.filter(tanggal_surat=parsed_letter_date)
    if parsed_received_date:
        documents = documents.filter(
            tanggal_surat_diterima=parsed_received_date,
        )
    if destination:
        documents = documents.filter(tujuan=destination)
    if status:
        documents = documents.filter(status_pengajuan=status)

    try:
        page_limit = int(request.GET.get('limit', 20))
    except (TypeError, ValueError):
        page_limit = 20
    if page_limit not in {20, 50, 100}:
        page_limit = 20

    paginator = Paginator(documents, page_limit)
    page_obj = paginator.get_page(request.GET.get('page', 1))

    list_params = request.GET.copy()
    list_params.pop('page', None)
    list_params['limit'] = str(page_limit)

    sort_urls = {}
    for key in allowed_sorts:
        params = list_params.copy()
        next_order = 'desc' if sort == key and order == 'asc' else 'asc'
        params['sort'] = key
        params['order'] = next_order
        sort_urls[key] = f'?{params.urlencode()}'

    return {
        'page_obj': page_obj,
        'page_limit': str(page_limit),
        'search': search,
        'sort': sort,
        'order': order,
        'sort_urls': sort_urls,
        'list_query': list_params.urlencode(),
        'letter_date': letter_date,
        'received_date': received_date,
        'selected_destination': destination,
        'selected_status': status,
        'destination_choices': Disposisi.TUJUAN_CHOICES,
        'status_choices': Disposisi.STATUS_CHOICES,
        'has_document_filters': bool(
            letter_date or received_date or destination or status
        ),
    }


@login_required(login_url='accounts:login')
def inbox(request):
    context = _document_list_context(
        request,
        inbox_disposisi_for_user(request.user),
    )
    context.update({
        'page_title': 'INBOX',
        'page_heading': 'Inbox',
        'page_description': 'Dokumen yang membutuhkan tindakan Anda.',
        'reset_url_name': 'homepage:inbox',
        'is_inbox': True,
    })
    return render(request, 'monitor.html', context)


@login_required(login_url='accounts:login')
def monitoring(request):
    context = _document_list_context(
        request,
        related_disposisi_for_user(request.user),
    )
    context.update({
        'page_title': 'MONITOR',
        'page_heading': 'Monitor Dokumen',
        'page_description': 'Semua dokumen yang berkaitan dengan Anda.',
        'reset_url_name': 'homepage:monitor',
        'is_inbox': False,
    })
    return render(request, 'monitor.html', context)

@login_required(login_url='accounts:login')
def divisi(request):
    if not request.user.can_edit_disposisi:
        raise PermissionDenied
    users = get_user_model().objects.prefetch_related(
        'koperasi_accesses__company',
        'risk_accesses__division',
    ).select_related(
        'inventory_access',
    ).order_by('role', 'username')
    directory_rows = []
    for system_user in users:
        koperasi_access = [
            (
                row.get_role_display()
                + (f" · {row.company.name}" if row.company else " · Semua perusahaan")
            )
            for row in system_user.koperasi_accesses.all()
            if row.is_active
        ]
        risk_accesses = [row for row in system_user.risk_accesses.all() if row.is_active]
        inventory_access = getattr(system_user, 'inventory_access', None)
        directory_rows.append({
            'user': system_user,
            'archive_access': system_user.get_role_display() or 'Pengguna',
            'koperasi_access': koperasi_access,
            'risk_access': ', '.join(
                row.get_role_display()
                + (f" · {row.division.name}" if row.division else " · Semua divisi")
                for row in risk_accesses
            ) or '-',
            'inventory_access': (
                inventory_access.get_role_display()
                if inventory_access and inventory_access.is_active else '-'
            ),
        })
    return render(request, 'divisi.html', {
        'directory_rows': directory_rows,
        'directory_total': len(directory_rows),
    })


@login_required(login_url='accounts:login')
def activity_log(request):
    if not request.user.can_view_activity_log:
        raise PermissionDenied

    logs = ActivityLog.objects.select_related('actor').all()
    search = request.GET.get('search', '').strip()
    actor_id = request.GET.get('actor', '').strip()
    category = request.GET.get('category', '').strip()
    action = request.GET.get('action', '').strip()
    result = request.GET.get('result', '').strip()
    date_from = request.GET.get('date_from', '').strip()
    date_to = request.GET.get('date_to', '').strip()

    if search:
        logs = logs.filter(
            Q(actor_username__icontains=search)
            | Q(description__icontains=search)
            | Q(target_label__icontains=search)
            | Q(ip_address__icontains=search)
        )
    if actor_id.isdigit():
        logs = logs.filter(actor_id=actor_id)
    if category in dict(ActivityLog.CATEGORY_CHOICES):
        logs = logs.filter(category=category)
    if action:
        logs = logs.filter(action=action)
    if result == 'success':
        logs = logs.filter(success=True)
    elif result == 'failed':
        logs = logs.filter(success=False)
    try:
        parsed_date_from = date.fromisoformat(date_from) if date_from else None
    except ValueError:
        parsed_date_from = None
        date_from = ''
    try:
        parsed_date_to = date.fromisoformat(date_to) if date_to else None
    except ValueError:
        parsed_date_to = None
        date_to = ''
    if parsed_date_from:
        logs = logs.filter(created_at__date__gte=parsed_date_from)
    if parsed_date_to:
        logs = logs.filter(created_at__date__lte=parsed_date_to)

    try:
        page_limit = int(request.GET.get('limit', 20))
    except (TypeError, ValueError):
        page_limit = 20
    if page_limit not in {20, 50, 100}:
        page_limit = 20

    paginator = Paginator(logs, page_limit)
    page_obj = paginator.get_page(request.GET.get('page', 1))
    query_params = request.GET.copy()
    query_params.pop('page', None)

    return render(request, 'activity_log.html', {
        'page_obj': page_obj,
        'page_limit': str(page_limit),
        'search': search,
        'selected_actor': actor_id,
        'selected_category': category,
        'selected_action': action,
        'selected_result': result,
        'date_from': date_from,
        'date_to': date_to,
        'users': get_user_model().objects.order_by('username'),
        'categories': ActivityLog.CATEGORY_CHOICES,
        'actions': ActivityLog.objects.order_by('action').values_list(
            'action', flat=True
        ).distinct(),
        'query_string': query_params.urlencode(),
    })


@login_required(login_url='accounts:login')
def notifikasi(request):
    return redirect("homepage:inbox")

@login_required(login_url='accounts:login')
@never_cache
@require_http_methods(["GET", "POST"])
def report(request):
    to_email = settings.EMAIL_TO_REPORT
    form = ReportForm(request.POST or None, request.FILES or None)

    if request.method == "POST" and form.is_valid():
        title = form.cleaned_data["title"]
        description = form.cleaned_data["description"]
        steps = form.cleaned_data["steps"]
        screenshot = form.cleaned_data.get("screenshot")

        user = request.user

        email_body = textwrap.dedent(f"""
BUG REPORT 

User: {user.username}
Email: {user.email}

Title: {title}

Description: 
{description}

Steps: 
{steps}
        """).strip()

        attachments = []
        attachment = encoded_attachment(screenshot)
        if attachment:
            attachments.append(attachment)
        email_queued = queue_email_message(
            subject=f"Report Bug {title} from PWU ARCHIVE",
            body=email_body,
            recipients=[to_email],
            attachments=attachments,
        )
        if not email_queued:
            messages.error(
                request,
                "Report belum dapat dikirim. Silakan coba lagi beberapa saat.",
            )
            return render(request, 'report.html', {'form': form})
        record_activity(
            request=request,
            category='SYSTEM',
            action='BUG_REPORT_QUEUED',
            description='Bug report queued for email delivery.',
            target_type='homepage.Report',
            target_label=title or 'Untitled report',
        )

        messages.success(request, "Report masuk antrean dan akan segera dikirim.")
        return redirect("homepage:dashboard")

    return render(request, 'report.html', {'form': form})
