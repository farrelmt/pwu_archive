from django.db.models import Q

from .models import Disposisi


PROCESSED_STATUSES = {
    "DIAJUKAN", "DIISI", "DIBAGIKAN", "VERIFIKASI", "SELESAI", "TUNGGU_TTD", "TERIMA_TTD",
}
SHARED_STATUSES = {"DIBAGIKAN", "VERIFIKASI", "SELESAI"}


def recipient_role_for_user(user):
    if user.username == 'wirajatim_kso':
        return 'wirajatim_kso'
    return user.role


def visible_disposisi_for_user(user):
    """Return only dispositions the user is authorized to read."""
    queryset = Disposisi.objects.all()
    if not user.is_authenticated:
        return queryset.none()

    if user.can_view_all_archive:
        return queryset

    filters = Q()
    if user.can_approve_disposisi:
        if user.role == "direktur_utama":
            filters |= Q(
                tujuan__in=["DIRUT", "DIREKSI"],
                status_pengajuan__in=PROCESSED_STATUSES,
            )
        elif user.role in {"direktur", "direktur_umum"}:
            filters |= Q(
                tujuan__in=["DIR", "DIREKSI"],
                status_pengajuan__in=PROCESSED_STATUSES,
            )

    recipient_role = recipient_role_for_user(user)
    if recipient_role in dict(Disposisi.SHARE_ROLE_CHOICES):
        filters |= Q(
            shared_recipients__role=recipient_role,
            status_pengajuan__in=SHARED_STATUSES,
        )

    if not filters:
        return queryset.none()
    return queryset.filter(filters).distinct()
