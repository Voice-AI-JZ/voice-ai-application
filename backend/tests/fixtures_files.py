"""Small in-memory documents of each supported type for upload/ingestion tests."""

from __future__ import annotations

import io

MARKDOWN_FAQ = """# Müller Haustechnik — Customer FAQ

## Emergency service
Our emergency call-out fee is 89 EUR on weekdays and 129 EUR at night, on weekends and on public holidays.
Emergencies include burst pipes, gas smells and complete heating failure. A technician arrives within 2 hours in Berlin.

## Warranty
All installations come with a 5-year warranty on labour. Boilers carry the manufacturer warranty, usually 2 years,
extendable to 10 years with our annual maintenance plan (WartungsPlus, product code WP-2040).

## Payment
We accept bank transfer, EC card and invoices payable within 14 days. Cash is accepted only for emergency call-outs.
"""


def make_pdf(text_lines: list[str]) -> bytes:
    """A minimal valid single-page PDF with extractable text (no external dependency)."""
    content = (
        "BT /F1 12 Tf 72 720 Td 14 TL "
        + " ".join(f"({line.replace('(', '[').replace(')', ']')}) Tj T*" for line in text_lines)
        + " ET"
    )
    objects = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        "/Resources << /Font << /F1 5 0 R >> >> >>",
        f"<< /Length {len(content)} >>\nstream\n{content}\nendstream",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = []
    for i, obj in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(f"{i} 0 obj\n{obj}\nendobj\n".encode("latin-1"))
    xref = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode())
    for off in offsets:
        out.write(f"{off:010d} 00000 n \n".encode())
    out.write(f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return out.getvalue()


def make_docx(paragraphs: list[tuple[str, str]]) -> bytes:
    """paragraphs: (style, text) with style 'Heading 1' / 'Heading 2' / 'Normal'."""
    from docx import Document

    doc = Document()
    for style, text in paragraphs:
        if style.startswith("Heading"):
            doc.add_heading(text, level=int(style.split()[-1]))
        else:
            doc.add_paragraph(text)
    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()
