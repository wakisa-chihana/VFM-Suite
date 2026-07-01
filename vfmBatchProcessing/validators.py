import logging
import mimetypes
import os
import re
from pathlib import Path

from django.core.exceptions import ValidationError

from .virus_scanner import scan_file

logger = logging.getLogger(__name__)

MAX_UPLOAD_SIZE = int(os.environ.get('BATCH_MAX_UPLOAD_SIZE', str(5 * 1024 * 1024)))

ALLOWED_CSV_EXTENSIONS = {'.csv'}
ALLOWED_EXCEL_EXTENSIONS = {'.xlsx', '.xlsm', '.xltx', '.xltm'}
ALLOWED_DOCUMENT_EXTENSIONS = {'.pdf', '.jpg', '.jpeg', '.png', '.gif', '.webp', '.xlsx', '.xlsm', '.xltx', '.xltm', '.csv'}

ALLOWED_CSV_TYPES = {'text/csv', 'text/plain', 'application/csv', 'application/vnd.ms-excel'}
ALLOWED_EXCEL_TYPES = {
    'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    'application/vnd.ms-excel.sheet.macroEnabled.12',
    'application/vnd.openxmlformats-officedocument.spreadsheetml.template',
    'application/vnd.ms-excel.template.macroEnabled.12',
}
ALLOWED_DOCUMENT_TYPES = ALLOWED_CSV_TYPES | ALLOWED_EXCEL_TYPES | {
    'application/pdf',
    'image/jpeg',
    'image/png',
    'image/gif',
    'image/webp',
}

DANGEROUS_FORMULA_PATTERN = re.compile(r"^\s*=\s*(?:cmd|powershell|shell|dde|hyperlink\s*\(|webservice\s*\()", re.IGNORECASE)
CSV_FORMULA_PREFIXES = ('=', '+', '-', '@')
MAGIC_SIGNATURES = {
    '.pdf': (b'%PDF-',),
    '.jpg': (b'\xff\xd8\xff',),
    '.jpeg': (b'\xff\xd8\xff',),
    '.png': (b'\x89PNG\r\n\x1a\n',),
    '.gif': (b'GIF87a', b'GIF89a'),
    '.webp': (b'RIFF',),
    '.xlsx': (b'PK\x03\x04',),
    '.xlsm': (b'PK\x03\x04',),
    '.xltx': (b'PK\x03\x04',),
    '.xltm': (b'PK\x03\x04',),
}


def _extension(filename):
    return Path(filename or '').suffix.lower()


def _mime_type(uploaded_file):
    guessed, _ = mimetypes.guess_type(uploaded_file.name or '')
    return (getattr(uploaded_file, 'content_type', '') or guessed or '').lower()


def _validate_size(uploaded_file):
    if not uploaded_file:
        raise ValidationError('No file uploaded')
    if uploaded_file.size > MAX_UPLOAD_SIZE:
        mb = MAX_UPLOAD_SIZE / 1024 / 1024
        raise ValidationError(f'File size must not exceed {mb:g}MB')
    if uploaded_file.size <= 0:
        raise ValidationError('Uploaded file is empty')


def _validate_type(uploaded_file, allowed_extensions, allowed_types, label):
    ext = _extension(uploaded_file.name)
    mime = _mime_type(uploaded_file)
    if ext not in allowed_extensions:
        raise ValidationError(f'{label} has an unsupported file extension')
    if mime and mime not in allowed_types:
        raise ValidationError(f'{label} has an unsupported MIME type: {mime}')


def _validate_magic(uploaded_file):
    ext = _extension(uploaded_file.name)
    signatures = MAGIC_SIGNATURES.get(ext)
    if not signatures:
        return
    header = _peek(uploaded_file, 16)
    if ext == '.webp':
        if not (header.startswith(b'RIFF') and header[8:12] == b'WEBP'):
            raise ValidationError('Supporting document content does not match its file type')
        return
    if not any(header.startswith(signature) for signature in signatures):
        raise ValidationError('Uploaded file content does not match its file type')


def _scan(uploaded_file):
    if not scan_file(uploaded_file):
        raise ValidationError('File failed malware scan')


def _peek(uploaded_file, size=65536):
    position = uploaded_file.tell() if hasattr(uploaded_file, 'tell') else None
    try:
        if hasattr(uploaded_file, 'seek'):
            uploaded_file.seek(0)
        return uploaded_file.read(size)
    finally:
        if position is not None and hasattr(uploaded_file, 'seek'):
            uploaded_file.seek(position)


def validate_csv_content(uploaded_file):
    sample = _peek(uploaded_file)
    text = sample.decode('utf-8-sig', errors='ignore')
    for line_number, line in enumerate(text.splitlines(), start=1):
        for cell in line.split(','):
            if cell.strip().startswith(CSV_FORMULA_PREFIXES):
                raise ValidationError(f'CSV contains a spreadsheet formula-like value near line {line_number}; prefix it with an apostrophe if intentional')


def validate_excel_content(uploaded_file):
    try:
        from openpyxl import load_workbook
    except Exception:
        logger.warning('openpyxl is unavailable; skipping Excel formula inspection')
        return

    position = uploaded_file.tell() if hasattr(uploaded_file, 'tell') else None
    try:
        if hasattr(uploaded_file, 'seek'):
            uploaded_file.seek(0)
        workbook = load_workbook(uploaded_file, read_only=True, data_only=False)
        for sheet in workbook.worksheets:
            for row in sheet.iter_rows(max_row=2000):
                for cell in row:
                    value = cell.value
                    if isinstance(value, str) and DANGEROUS_FORMULA_PATTERN.match(value):
                        raise ValidationError(f'Excel file contains a dangerous formula in {sheet.title}!{cell.coordinate}')
    finally:
        if position is not None and hasattr(uploaded_file, 'seek'):
            uploaded_file.seek(position)


def validate_batch_upload_file(uploaded_file):
    _validate_size(uploaded_file)
    ext = _extension(uploaded_file.name)
    if ext in ALLOWED_CSV_EXTENSIONS:
        _validate_type(uploaded_file, ALLOWED_CSV_EXTENSIONS, ALLOWED_CSV_TYPES, 'Batch upload')
        validate_csv_content(uploaded_file)
    elif ext in ALLOWED_EXCEL_EXTENSIONS:
        _validate_type(uploaded_file, ALLOWED_EXCEL_EXTENSIONS, ALLOWED_EXCEL_TYPES, 'Batch upload')
        _validate_magic(uploaded_file)
        validate_excel_content(uploaded_file)
    else:
        raise ValidationError('Batch upload must be a CSV or supported Excel file')
    _scan(uploaded_file)


def validate_supporting_document(uploaded_file):
    _validate_size(uploaded_file)
    _validate_type(uploaded_file, ALLOWED_DOCUMENT_EXTENSIONS, ALLOWED_DOCUMENT_TYPES, 'Supporting document')
    _validate_magic(uploaded_file)
    ext = _extension(uploaded_file.name)
    if ext in ALLOWED_CSV_EXTENSIONS:
        validate_csv_content(uploaded_file)
    elif ext in ALLOWED_EXCEL_EXTENSIONS:
        validate_excel_content(uploaded_file)
    _scan(uploaded_file)
