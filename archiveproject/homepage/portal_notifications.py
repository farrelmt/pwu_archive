"""Permission-scoped attention counts for the system chooser."""
from django.db.models import Q
from django.utils import timezone

from accounts.access import has_system_access
from .services import inbox_disposisi_for_user


def system_notification_counts(user):
    counts = dict.fromkeys(('archive', 'koperasi', 'risk', 'inventory', 'monitoring'), 0)
    if not user.is_authenticated or not user.is_active:
        return counts
    if has_system_access(user, 'archive'):
        counts['archive'] = inbox_disposisi_for_user(user).count()
    if has_system_access(user, 'koperasi'):
        from koperasi.access import accessible_companies, roles_for_user
        from koperasi.models import Member, Loan, BusinessTransaction
        roles = roles_for_user(user)
        companies = accessible_companies(user).filter(is_active=True)
        if user.is_superuser or roles.intersection({'admin', 'manager', 'chairman', 'savings_treasurer'}):
            counts['koperasi'] += Member.objects.filter(company__in=companies, status='pending').count()
            counts['koperasi'] += Loan.objects.filter(member__company__in=companies, status='submitted').count()
        if user.is_superuser or roles.intersection({'admin', 'manager', 'chairman', 'business_treasurer'}):
            counts['koperasi'] += BusinessTransaction.objects.filter(company__in=companies, status='submitted').count()
    if has_system_access(user, 'risk'):
        from risk_management.access import risks_for_user
        counts['risk'] = risks_for_user(user).filter(target_date__lt=timezone.localdate()).exclude(status='closed').count()
    if has_system_access(user, 'inventory'):
        from inventory.access import can_manage_inventory
        from inventory.models import InventoryReport
        reports = InventoryReport.objects.exclude(status='resolved')
        if not can_manage_inventory(user):
            reports = reports.filter(reporter=user)
        counts['inventory'] = reports.count()
    if has_system_access(user, 'monitoring'):
        from monitoring.models import Assignment
        tasks = Assignment.objects.exclude(status='done')
        tasks = tasks.filter(Q(responsible=user) | Q(collaborators__user=user))
        counts['monitoring'] = tasks.distinct().count()
    return counts
