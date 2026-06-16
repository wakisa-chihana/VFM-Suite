import csv
import html
import io
from typing import List

MAX_TEXT_CHARS = 30000
MAX_ROWS = 80
MAX_COLS = 12


class PreviewExtractionError(RuntimeError):
    pass


def _truncate(value: str, limit: int = MAX_TEXT_CHARS) -> str:
    value = value or ''
    if len(value) <= limit:
        return value
    return value[:limit] + '\n\n… Preview truncated for performance.'


def render_document_preview_html(document) -> str:
    ext = (document.file_type or '').lower().lstrip('.')
    data = bytes(document.document_data or b'')
    if not data:
        raise PreviewExtractionError('Document content not found.')

    if ext in {'docx'}:
        return _render_docx(data)
    if ext in {'xlsx', 'xlsm', 'xltx', 'xltm'}:
        return _render_xlsx(data)
    if ext == 'csv':
        return _render_csv(data)
    if ext in {'pptx'}:
        return _render_pptx(data)
    if ext in {'txt', 'log'}:
        return _render_text(data)
    raise PreviewExtractionError('This file type does not have an extracted preview.')


def _page(title: str, body: str, subtitle: str = '') -> str:
    return f"""
<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <style>
    html, body {{ margin:0; background:#f8fafc; color:#111827; font-family: Arial, Helvetica, sans-serif; }}
    body {{ padding: 28px; }}
    .page {{ max-width: 960px; margin: 0 auto; background: #fff; border: 1px solid #e5e7eb; border-radius: 14px; box-shadow: 0 18px 50px rgba(15,23,42,.10); overflow: hidden; }}
    .header {{ padding: 18px 22px; border-bottom: 1px solid #e5e7eb; background: linear-gradient(180deg,#fff,#fafafa); }}
    h1 {{ margin:0; font-size: 16px; line-height: 1.35; }}
    .subtitle {{ margin-top:4px; font-size:12px; color:#6b7280; }}
    .content {{ padding: 24px; }}
    p {{ margin: 0 0 12px; line-height: 1.65; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 12px; }}
    th, td {{ border: 1px solid #e5e7eb; padding: 8px 10px; text-align: left; vertical-align: top; }}
    th {{ background: #f9fafb; font-weight: 700; position: sticky; top: 0; }}
    .sheet-title, .slide-title {{ margin: 20px 0 10px; font-size: 13px; font-weight: 700; color: #374151; }}
    .text-block {{ white-space: pre-wrap; line-height: 1.65; font-size: 14px; }}
    .muted {{ color:#6b7280; font-size:12px; }}
  </style>
</head>
<body>
  <article class="page">
    <header class="header"><h1>{html.escape(title)}</h1>{f'<div class="subtitle">{html.escape(subtitle)}</div>' if subtitle else ''}</header>
    <main class="content">{body}</main>
  </article>
</body>
</html>
"""


def _render_docx(data: bytes) -> str:
    try:
        from docx import Document
    except ImportError as exc:
        raise PreviewExtractionError('python-docx is not installed.') from exc
    doc = Document(io.BytesIO(data))
    parts: List[str] = []
    for paragraph in doc.paragraphs:
        text = paragraph.text.strip()
        if text:
            parts.append(f'<p>{html.escape(text)}</p>')
    for table in doc.tables[:5]:
        rows = []
        for row in table.rows[:MAX_ROWS]:
            cells = ''.join(f'<td>{html.escape(cell.text.strip())}</td>' for cell in row.cells[:MAX_COLS])
            rows.append(f'<tr>{cells}</tr>')
        if rows:
            parts.append('<table>' + ''.join(rows) + '</table>')
    body = ''.join(parts) or '<p class="muted">No readable text was found in this Word document.</p>'
    return _page('Word document preview', body, 'Extracted text preview')


def _render_xlsx(data: bytes) -> str:
    try:
        import openpyxl
    except ImportError as exc:
        raise PreviewExtractionError('openpyxl is not installed.') from exc
    wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    sections = []
    for sheet in wb.worksheets[:5]:
        rows_html = []
        for index, row in enumerate(sheet.iter_rows(max_row=MAX_ROWS, max_col=MAX_COLS, values_only=True)):
            tag = 'th' if index == 0 else 'td'
            cells = ''.join(f'<{tag}>{html.escape("" if value is None else str(value))}</{tag}>' for value in row)
            rows_html.append(f'<tr>{cells}</tr>')
        sections.append(f'<div class="sheet-title">Sheet: {html.escape(sheet.title)}</div><table>{"".join(rows_html)}</table>')
    return _page('Excel workbook preview', ''.join(sections) or '<p class="muted">No readable cells were found.</p>', 'Showing first rows and columns')


def _render_csv(data: bytes) -> str:
    text = data.decode('utf-8-sig', errors='replace')
    reader = csv.reader(io.StringIO(text))
    rows_html = []
    for index, row in enumerate(reader):
        if index >= MAX_ROWS:
            break
        tag = 'th' if index == 0 else 'td'
        cells = ''.join(f'<{tag}>{html.escape(cell)}</{tag}>' for cell in row[:MAX_COLS])
        rows_html.append(f'<tr>{cells}</tr>')
    return _page('CSV preview', '<table>' + ''.join(rows_html) + '</table>', 'Showing first rows and columns')


def _render_pptx(data: bytes) -> str:
    try:
        from pptx import Presentation
    except ImportError as exc:
        raise PreviewExtractionError('python-pptx is not installed.') from exc
    prs = Presentation(io.BytesIO(data))
    sections = []
    for idx, slide in enumerate(prs.slides[:30], start=1):
        texts = []
        for shape in slide.shapes:
            if hasattr(shape, 'text') and shape.text.strip():
                texts.append(html.escape(shape.text.strip()))
        slide_text = '<br>'.join(texts) or '<span class="muted">No readable text on this slide.</span>'
        sections.append(f'<div class="slide-title">Slide {idx}</div><div class="text-block">{slide_text}</div>')
    return _page('PowerPoint preview', ''.join(sections), 'Extracted slide text preview')


def _render_text(data: bytes) -> str:
    text = _truncate(data.decode('utf-8-sig', errors='replace'))
    return _page('Text preview', f'<div class="text-block">{html.escape(text)}</div>')
