"""Replace archive records with the four populated sheets of the 2026 workbook.

Run from /app with ``python scripts/import_secretariat_2026.py PATH`` for a
dry run. Applying requires the workbook hash, archive state hash, and current
record count observed in that dry run.
"""

import argparse
from collections import Counter
from datetime import date, datetime
from io import BytesIO
import hashlib
import json
import os
import re
import sys
from urllib.parse import urlparse

os.environ.setdefault('DJANGO_SETTINGS_MODULE', 'archiveproject.settings')
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import django
django.setup()

from django.db import connection, transaction
from django.utils.html import escape
from openpyxl import load_workbook
from disposisi.models import Disposisi, DisposisiLog, DisposisiRecipient


SHEETS = {
    'Surat Masuk': 'surat_masuk',
    'Nota Dinas': 'nota_dinas',
    'Surat Keluar': 'surat_keluar',
    'Surat TugasKuasa': 'surat_tugas_kuasa',
}
MONTHS = {
    'januari': 1, 'janauri': 1, 'jamuari': 1, 'februari': 2,
    'maret': 3, 'april': 4, 'mei': 5, 'juni': 6, 'june': 6,
    'juli': 7, 'agustus': 8, 'agustsu': 8, 'september': 9,
    'septemebr': 9, 'oktober': 10, 'okotber': 10, 'okotober': 10,
    'november': 11, 'novemebr': 11, 'desember': 12,
}
ARCHIVE_MODELS = (Disposisi, DisposisiLog, DisposisiRecipient)


def archive_state():
    """Fingerprint every archive row and the records that deletion cascades to."""
    digest = hashlib.sha256()
    for model in ARCHIVE_MODELS:
        digest.update(model._meta.label.encode())
        fields = [field.attname for field in model._meta.concrete_fields]
        for row in model.objects.order_by('pk').values_list(*fields).iterator():
            digest.update(json.dumps(
                row, default=str, sort_keys=True,
                separators=(',', ':'),
            ).encode())
            digest.update(b'\n')
    return digest.hexdigest()


def lock_archive_tables():
    if connection.vendor == 'postgresql':
        tables = ', '.join(
            connection.ops.quote_name(model._meta.db_table)
            for model in ARCHIVE_MODELS
        )
        with connection.cursor() as cursor:
            cursor.execute(f'LOCK TABLE {tables} IN EXCLUSIVE MODE')


def text(value):
    if value is None:
        return ''
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, datetime):
        return value.date().isoformat()
    return str(value).strip()


def parse_date(value):
    if isinstance(value, datetime):
        value = value.date()
    if isinstance(value, date):
        return value if 1900 <= value.year <= 2035 else None
    raw = text(value)
    if not raw or raw == '-':
        return None
    match = re.fullmatch(r'(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})', raw)
    if match:
        month = MONTHS.get(match.group(2).lower())
        if month:
            try:
                parsed = date(int(match.group(3)), month, int(match.group(1)))
                return parsed if 1900 <= parsed.year <= 2035 else None
            except ValueError:
                pass
    for pattern in ('%d/%m/%Y', '%d-%m-%Y', '%Y-%m-%d'):
        try:
            parsed = datetime.strptime(raw, pattern).date()
            return parsed if 1900 <= parsed.year <= 2035 else None
        except ValueError:
            pass
    return None


def json_value(value):
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value


def hyperlink(cell):
    target = cell.hyperlink.target if cell.hyperlink else ''
    if target and urlparse(target).scheme == 'https' and urlparse(target).netloc == 'drive.google.com':
        return target
    return ''


def tujuan_code(raw):
    value = text(raw).casefold()
    if 'direksi' in value or value in {'direki', 'direkso', 'direkai', 'dreksi', 'drireksi', 'direkasi'}:
        return 'DIREKSI'
    if 'dirut' in value or 'direktur utama' in value or 'dierut' in value:
        return 'DIRUT'
    if value == 'dir' or 'direktur' in value:
        return 'DIR'
    return ''


def rich_text(value):
    return '<p>' + escape(text(value)).replace('\n', '<br>') + '</p>' if text(value) else ''


def row_values(sheet, row_number, row):
    headers = [text(cell.value) or f'Kolom {i}' for i, cell in enumerate(sheet[1], 1)]
    values = {}
    for i, value in enumerate(row):
        if value is None or text(value) == '':
            continue
        label = headers[i] if i < len(headers) else f'Kolom {i + 1}'
        if label in values:
            label = f'{label} ({i + 1})'
        values[label] = json_value(value)
    return values


def is_record(sheet_name, row):
    if sheet_name in {'Surat Masuk', 'Nota Dinas'}:
        # Ignore spreadsheet formatting rows containing only a static suffix.
        return any(text(row[i]) for i in range(len(row)) if i != 2)
    return any(text(value) for value in row)


def make_record(sheet, row_number, row):
    name = sheet.title
    kind = SHEETS[name]
    incoming = kind in {'surat_masuk', 'nota_dinas'}
    if incoming:
        agenda_id = text(row[1])
        suffix = text(row[2])
        document_col = 14 if kind == 'surat_masuk' else 13
        cover_col = document_col - 1
        received = parse_date(row[0])
        letter_date = parse_date(row[3])
        number = text(row[4]) if kind == 'surat_masuk' else ''
        sender = text(row[5 if kind == 'surat_masuk' else 4])
        attachment = text(row[6 if kind == 'surat_masuk' else 5])
        target = tujuan_code(row[7 if kind == 'surat_masuk' else 6])
        subject = text(row[9 if kind == 'surat_masuk' else 8])
        disposition_target = text(row[11 if kind == 'surat_masuk' else 10])
        disposition_text = rich_text(row[12 if kind == 'surat_masuk' else 11])
        agenda = f'{agenda_id}{suffix}' if agenda_id else ''
        if kind == 'nota_dinas':
            agenda = agenda.replace('/SM/', '/ND/', 1)
        recipient = ''
    else:
        agenda_id = text(row[1])
        agenda = agenda_id
        received = parse_date(row[0])
        letter_date = received
        number = agenda_id
        sender = text(row[2]) if kind == 'surat_tugas_kuasa' else ''
        attachment = text(row[4]) if kind == 'surat_keluar' else ''
        target = ''
        subject = text(row[5 if kind == 'surat_tugas_kuasa' else 3])
        recipient = text(row[3 if kind == 'surat_tugas_kuasa' else 2])
        disposition_target = recipient[:255]
        disposition_text = ''
        document_col = 9
        cover_col = None

    document_cell = sheet.cell(row_number, document_col + 1)
    cover_url = hyperlink(sheet.cell(row_number, cover_col + 1)) if cover_col is not None else ''
    values = row_values(sheet, row_number, row)
    if recipient:
        values['Penerima lengkap'] = recipient
    return Disposisi(
        document_type=kind,
        tanggal_surat_diterima=received,
        tanggal_surat=letter_date,
        id_agenda=agenda_id,
        nomor_agenda=agenda,
        nomor_surat=number,
        pengirim=sender,
        lampiran=attachment,
        tujuan=target,
        tembusan=text(row[8 if kind == 'surat_masuk' else 7 if kind == 'nota_dinas' else 6 if kind == 'surat_tugas_kuasa' else 5]),
        perihal=subject,
        tujuan_disposisi=disposition_target,
        isi_disposisi=disposition_text,
        tipe_disposisi='BELUM',
        status_pengajuan='ARSIP',
        dokumen_surat_masuk='',
        source_document_url=hyperlink(document_cell),
        source_cover_url=cover_url,
        legacy_data={
            'sheet': name,
            'row': row_number,
            'document_name': text(document_cell.value),
            'values': values,
        },
        is_legacy_import=True,
    )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('workbook')
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--expected-sha256')
    parser.add_argument('--expected-existing', type=int)
    parser.add_argument('--expected-state')
    args = parser.parse_args()
    with open(args.workbook, 'rb') as source:
        workbook_bytes = source.read()
    digest = hashlib.sha256(workbook_bytes).hexdigest()
    workbook = load_workbook(BytesIO(workbook_bytes), read_only=False, data_only=True)
    missing = set(SHEETS) - set(workbook.sheetnames)
    if missing:
        raise SystemExit(f'Missing sheets: {sorted(missing)}')

    records = []
    skipped = Counter()
    for sheet_name in SHEETS:
        sheet = workbook[sheet_name]
        for row_number in range(2, sheet.max_row + 1):
            row = tuple(cell.value for cell in sheet[row_number])
            if is_record(sheet_name, row):
                records.append(make_record(sheet, row_number, row))
            elif any(value is not None for value in row):
                skipped[sheet_name] += 1

    counts = Counter(record.document_type for record in records)
    link_counts = Counter(record.document_type for record in records if record.source_document_url)
    undated = Counter(record.document_type for record in records if record.tanggal_surat_diterima is None)
    existing = Disposisi.objects.count()
    state = archive_state()
    print('Workbook SHA256:', digest)
    print('Existing archive records:', existing)
    print('Archive state SHA256:', state)
    print('Import records:', len(records), dict(counts))
    print('Linked documents:', dict(link_counts))
    print('Missing received date:', dict(undated))
    print('Ignored suffix-only formatting rows:', dict(skipped))

    if not args.apply:
        print('DRY RUN: no database changes made')
        return
    if not args.expected_sha256 or args.expected_existing is None or not args.expected_state:
        parser.error('--apply requires --expected-sha256, --expected-existing, and --expected-state from the dry run')
    if args.expected_sha256 != digest:
        raise SystemExit('Workbook changed since dry run; import aborted')
    with transaction.atomic():
        lock_archive_tables()
        existing = Disposisi.objects.count()
        state = archive_state()
        if args.expected_existing != existing or args.expected_state != state:
            raise SystemExit('Archive changed since dry run; import aborted')
        Disposisi.objects.all().delete()
        Disposisi.objects.bulk_create(records, batch_size=250)
        if Disposisi.objects.count() != len(records):
            raise RuntimeError('Imported record count mismatch; transaction rolled back')
    print('APPLIED: replaced archive records in one transaction')


if __name__ == '__main__':
    main()
