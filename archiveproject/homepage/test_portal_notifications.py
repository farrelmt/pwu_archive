from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.template.loader import render_to_string
from django.test import TestCase
from django.utils import timezone
from monitoring.models import Assignment, AssignmentCollaborator
from .portal_notifications import system_notification_counts


class PortalNotificationTests(TestCase):
    def test_anonymous_has_no_counts(self):
        self.assertFalse(any(system_notification_counts(AnonymousUser()).values()))

    def test_monitoring_counts_only_own_unfinished_tasks_once(self):
        user = get_user_model().objects.create_user(username='badge-user', role='employee')
        other = get_user_model().objects.create_user(username='badge-other', role='employee')
        fields = dict(title='Task', start_date=timezone.localdate(), due_date=timezone.localdate(), division='IT', created_by=other)
        task = Assignment.objects.create(responsible=user, **fields)
        AssignmentCollaborator.objects.create(assignment=task, user=user)
        Assignment.objects.create(responsible=other, **fields)
        Assignment.objects.create(responsible=user, status='done', **fields)
        counts = system_notification_counts(user)
        self.assertEqual(counts['monitoring'], 1)
        self.assertEqual(counts['archive'], 0)
        self.assertEqual(counts['koperasi'], 0)
        self.assertEqual(counts['risk'], 0)
        self.assertEqual(counts['inventory'], 0)

    def test_badge_hidden_at_zero_and_caps_display_only(self):
        template = 'includes/system_notification_badge.html'
        self.assertNotIn('system-notification-badge', render_to_string(template, {'count': 0}))
        html = render_to_string(template, {'count': 125, 'label': 'Tugas'})
        self.assertIn('99+', html)
        self.assertIn('125 — Tugas', html)
