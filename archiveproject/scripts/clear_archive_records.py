"""Delete every archive document and its linked records after a guarded dry run."""

import argparse
import os
import sys

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'archiveproject.settings')
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import django
django.setup()

from django.db import transaction
from django.db.models import Count
from disposisi.models import Disposisi


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--expected-count', type=int)
    args = parser.parse_args()

    if args.apply:
        if args.expected_count is None:
            parser.error('--expected-count is required with --apply')
        with transaction.atomic():
            documents = Disposisi.objects.select_for_update()
            count = len(list(documents.values_list('pk', flat=True)))
            if count != args.expected_count:
                raise SystemExit(f'Archive changed: expected {args.expected_count}, found {count}; nothing deleted')
            documents.delete()
            if Disposisi.objects.exists():
                raise RuntimeError('Archive is not empty; transaction rolled back')
        print(f'DELETED {count} archive documents and linked records')
    else:
        print('DOCUMENTS', Disposisi.objects.count())
        print('BY_TYPE', list(
            Disposisi.objects.values('document_type')
            .annotate(count=Count('pk'))
            .order_by('document_type')
        ))
        print('DRY RUN: no records deleted')


if __name__ == '__main__':
    main()
