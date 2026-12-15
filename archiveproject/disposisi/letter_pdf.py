from io import BytesIO
from threading import Lock

from PIL import Image, ImageOps
from pypdf import PageObject, PdfReader, PdfWriter
from pypdf.errors import PdfReadError
from pypdf.generic import DecodedStreamObject, NameObject
import pypdfium2 as pdfium


_pdfium_lock = Lock()


def letter_pdf_bytes(document):
    with document.open('rb') as source:
        content = source.read()
    if document.name.lower().endswith('.pdf'):
        return content

    with Image.open(BytesIO(content)) as image:
        output = BytesIO()
        ImageOps.exif_transpose(image).convert('RGB').save(output, format='PDF', resolution=150)
        return output.getvalue()


def open_letter_pdf(document):
    reader = PdfReader(BytesIO(letter_pdf_bytes(document)))
    if reader.is_encrypted or not reader.pages:
        raise PdfReadError('PDF surat tidak dapat dibuka.')
    return reader


def render_signature_page(document, page_number):
    content = letter_pdf_bytes(document)
    output = BytesIO()
    # PDFium does not support concurrent calls from threads in the same process.
    with _pdfium_lock, pdfium.PdfDocument(content) as pdf:
        if not 1 <= page_number <= len(pdf):
            raise IndexError
        page = pdf[page_number - 1]
        try:
            width, height = page.get_size()
            if min(width, height) < 1:
                raise ValueError('Ukuran halaman tidak valid.')
            bitmap = page.render(scale=1400 / max(width, height))
            try:
                bitmap.to_pil().save(output, format='PNG')
            finally:
                bitmap.close()
        finally:
            page.close()
    return output.getvalue()


def add_signature(reader, page_number, strokes):
    if not 1 <= page_number <= len(reader.pages):
        raise IndexError
    writer = PdfWriter(clone_from=reader)
    page = writer.pages[page_number - 1]
    if page.rotation:
        page.transfer_rotation_to_content()

    left = max(float(page.cropbox.left), float(page.mediabox.left))
    bottom = max(float(page.cropbox.bottom), float(page.mediabox.bottom))
    width = min(float(page.cropbox.right), float(page.mediabox.right)) - left
    height = min(float(page.cropbox.top), float(page.mediabox.top)) - bottom
    if min(width, height) <= 0:
        raise ValueError('Ukuran halaman tidak valid.')

    instructions = ['q', '0.06 0.12 0.26 RG', f'{min(width, height) * 0.004:.3f} w', '1 J', '1 j']
    for stroke in strokes:
        for index, (x, y) in enumerate(stroke):
            operator = 'm' if index == 0 else 'l'
            instructions.append(f'{x * width:.3f} {(1 - y) * height:.3f} {operator}')
        instructions.append('S')
    instructions.append('Q')

    overlay = PageObject.create_blank_page(width=width, height=height)
    stream = DecodedStreamObject()
    stream.set_data('\n'.join(instructions).encode('ascii'))
    overlay[NameObject('/Contents')] = stream
    page.merge_translated_page(overlay, left, bottom)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()
