import re
from io import BytesIO

from django.contrib.auth import get_user_model
from django.template.loader import render_to_string
from PIL import Image, ImageOps
from pypdf import PdfReader, PdfWriter
from pypdf.errors import PdfReadError
from weasyprint import HTML

from accounts.directory import member_division

from .models import BRIEFING_ATTENDANCE_EXCLUSIONS


def attendance_pages(attachment):
    with attachment.open("rb") as source:
        if attachment.name.lower().endswith(".pdf"):
            return PdfReader(BytesIO(source.read()))

        with Image.open(source) as image:
            photo = ImageOps.exif_transpose(image).convert("RGBA")
        photo.thumbnail((1180, 1694), Image.Resampling.LANCZOS)
        # A4 at 150 DPI, with a white margin around the scan.
        page = Image.new("RGB", (1240, 1754), "white")
        page.paste(photo, ((page.width - photo.width) // 2, (page.height - photo.height) // 2), photo)
        pdf = BytesIO()
        page.save(pdf, format="PDF", resolution=150)
        pdf.seek(0)
        return PdfReader(pdf)


def briefing_minutes_pdf(entry):
    writer = PdfWriter()
    attachment_unavailable = False
    if entry.signature_image:
        try:
            for page in attendance_pages(entry.signature_image).pages:
                writer.add_page(page, excluded_keys=("/AA", "/Annots", "/B"))
        except (OSError, ValueError, PdfReadError):
            writer = PdfWriter()
            attachment_unavailable = True

    attendee_divisions = {member_division(user) for user in entry.attendees.all()}
    roster = get_user_model().objects.filter(is_active=True).exclude(BRIEFING_ATTENDANCE_EXCLUSIONS)
    roster_divisions = {member_division(user) for user in roster.only("division", "username")}
    notes = []
    for line in entry.content.splitlines():
        text = line.strip()
        item = re.match(r"^(\d+[.)]|[-•])\s+(.+)$", text)
        notes.append(item.groups() if item else ("", text))

    html = render_to_string("monitoring/briefing_minutes_pdf.html", {
        "entry": entry,
        "attendee_divisions": sorted(attendee_divisions, key=str.casefold),
        "all_divisions_attended": bool(roster_divisions) and roster_divisions <= attendee_divisions,
        "notes": notes,
        "attachment_unavailable": attachment_unavailable,
    })
    minutes = HTML(string=html).write_pdf()
    if not writer.pages:
        return BytesIO(minutes)

    for index, page in enumerate(PdfReader(BytesIO(minutes)).pages):
        writer.insert_page(page, index)
    output = BytesIO()
    writer.write(output)
    output.seek(0)
    return output
