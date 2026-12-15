"""Normalize existing Surat Masuk and Nota Dinas agenda codes.

Dry run by default. Apply only with the state hash printed by a dry run.
Original spreadsheet values in ``legacy_data`` are left untouched.
"""

import argparse
from collections import Counter
import hashlib
import json
import os
import re
import sys

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'archiveproject.settings')
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import django
django.setup()

from django.db import transaction
from disposisi.models import Disposisi


def normalized_agenda(value, document_type):
    parts = (value or '').strip().split('/')
    if len(parts) < 3 or not parts[0]:
        return None
    number = parts[0]
    match = re.fullmatch(r'(\d+)(\.\d+)?', number)
    if match:
        number = f'{int(match.group(1)):03d}{match.group(2) or ""}'
    suffix = parts[2:] if parts[1].upper() in {'SM', 'ND'} else parts[1:]
    if len(suffix) == 1:
        combined = re.fullmatch(r'([IVXLCDM]+)(\d{4})', suffix[0], re.I)
        if combined:
            suffix = [combined.group(1), combined.group(2)]
    if len(suffix) != 2 or not suffix[0] or not re.fullmatch(r'\d{4}', suffix[1]):
        return None
    code = Disposisi.AGENDA_CODES[document_type]
    return number, f'{number}/{code}/{suffix[0]}/{suffix[1]}'


def state_digest(rows):
    payload = [(row.pk, row.document_type, row.id_agenda, row.nomor_agenda) for row in rows]
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False).encode()).hexdigest()


def plan(rows):
    changes = []
    skipped = Counter()
    skipped_rows = []
    for row in rows:
        parsed = normalized_agenda(row.nomor_agenda, row.document_type)
        if parsed is None:
            skipped[row.document_type] += 1
            skipped_rows.append((row.pk, row.document_type, row.nomor_agenda))
            continue
        agenda_id, agenda_number = parsed
        if row.id_agenda != agenda_id or row.nomor_agenda != agenda_number:
            row.id_agenda = agenda_id
            row.nomor_agenda = agenda_number
            changes.append(row)
    return changes, skipped, skipped_rows


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--expected-state')
    args = parser.parse_args()
    queryset = Disposisi.objects.filter(
        document_type__in=Disposisi.AGENDA_CODES,
    ).order_by('pk')
    if args.apply:
        with transaction.atomic():
            rows = list(queryset.select_for_update())
            digest = state_digest(rows)
            if digest != args.expected_state:
                raise SystemExit('Agenda data changed since dry run; no records updated')
            changes, skipped, skipped_rows = plan(rows)
            Disposisi.objects.bulk_update(changes, ['id_agenda', 'nomor_agenda'], batch_size=250)
            print('APPLIED', len(changes), 'records; skipped', skipped_rows)
    else:
        rows = list(queryset)
        digest = state_digest(rows)
        changes, skipped, skipped_rows = plan(rows)
        print('STATE_SHA256', digest)
        print('RECORDS', len(rows), 'CHANGES', len(changes), dict(Counter(row.document_type for row in changes)))
        print('SKIPPED', skipped_rows)
        print('EXAMPLES', [(row.document_type, row.pk, row.nomor_agenda) for row in changes[:8]])


if __name__ == '__main__':
    main()
