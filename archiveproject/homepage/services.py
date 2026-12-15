from django.db.models import Q

from disposisi.models import Disposisi
from disposisi.access import PROCESSED_STATUSES, SHARED_STATUSES, recipient_role_for_user


def inbox_disposisi_for_user(user):
    """Return documents on which the current user needs to take action."""
    if not user.is_authenticated:
        return Disposisi.objects.none()

    filters = Q()
    if user.is_superuser:
        filters |= Q(
            status_pengajuan__in=[
                'DIAJUKAN', 'DIISI', 'DIBAGIKAN', 'VERIFIKASI',
            ]
        )
    else:
        if user.role == 'direktur_utama':
            filters |= Q(
                status_pengajuan='DIAJUKAN',
                tujuan='DIRUT',
            ) | Q(
                status_pengajuan='DIAJUKAN',
                tujuan='DIREKSI',
                isi_disposisi_dirut='',
            )
        elif user.role in {'direktur', 'direktur_umum'}:
            filters |= Q(
                status_pengajuan='DIAJUKAN',
                tujuan='DIR',
            ) | Q(
                status_pengajuan='DIAJUKAN',
                tujuan='DIREKSI',
                isi_disposisi_dirut__gt='',
                dirut_reviewed_at__isnull=False,
            )

        if user.role == 'sekretaris':
            filters |= Q(status_pengajuan__in=['DIISI', 'VERIFIKASI']) | Q(
                status_pengajuan='DIAJUKAN',
                tujuan='DIREKSI',
                isi_disposisi_dirut__gt='',
                dirut_reviewed_at__isnull=True,
            )

        recipient_role = recipient_role_for_user(user)
        if (
            recipient_role in dict(Disposisi.SHARE_ROLE_CHOICES)
            and recipient_role not in Disposisi.INFORMATIONAL_RECIPIENT_ROLES
        ):
            filters |= Q(
                status_pengajuan='DIBAGIKAN',
                shared_recipients__role=recipient_role,
                shared_recipients__agreed_at__isnull=True,
            )

    letter_actions = Q()
    if user.is_superuser:
        letter_actions = Q(status_pengajuan__in=['TUNGGU_TTD', 'TERIMA_TTD'])
    elif user.role == 'sekretaris':
        letter_actions = Q(status_pengajuan='TERIMA_TTD')
    elif user.role == 'direktur_utama':
        letter_actions = Q(status_pengajuan='TUNGGU_TTD', tujuan='DIRUT')
    elif user.role in {'direktur', 'direktur_umum'}:
        letter_actions = Q(status_pengajuan='TUNGGU_TTD', tujuan='DIR')

    if not (filters or letter_actions):
        return Disposisi.objects.none()
    disposition_methods = Q(tipe_disposisi='ONLINE') | Q(
        tipe_disposisi='OFFLINE',
        status_pengajuan__in=['DIISI', 'DIBAGIKAN', 'VERIFIKASI'],
    )
    actions = filters & disposition_methods if filters else Q(pk__in=[])
    if letter_actions:
        actions |= letter_actions & Q(document_type__in=Disposisi.SIMPLE_ARCHIVE_TYPES)
    return Disposisi.objects.filter(actions).distinct()


def related_disposisi_for_user(user):
    """Return every document related to the current user, including completed ones."""
    if not user.is_authenticated:
        return Disposisi.objects.none()

    if user.can_view_all_archive:
        return Disposisi.objects.all()

    filters = Q()
    if user.role == 'direktur_utama':
        filters |= Q(
            tujuan__in=['DIRUT', 'DIREKSI'],
            status_pengajuan__in=PROCESSED_STATUSES,
        )
    elif user.role in {'direktur', 'direktur_umum'}:
        filters |= Q(
            tujuan__in=['DIR', 'DIREKSI'],
            status_pengajuan__in=PROCESSED_STATUSES,
        )

    recipient_role = recipient_role_for_user(user)
    if recipient_role in dict(Disposisi.SHARE_ROLE_CHOICES):
        filters |= Q(
            shared_recipients__role=recipient_role,
            status_pengajuan__in=SHARED_STATUSES,
        )

    if not filters:
        return Disposisi.objects.none()
    return Disposisi.objects.filter(filters).distinct()
