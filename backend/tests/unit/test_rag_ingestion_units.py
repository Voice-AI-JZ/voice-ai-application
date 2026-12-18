from __future__ import annotations

import math

from app.rag.chunking import MAX_CHUNK_TOKENS, chunk_sections, count_tokens
from app.rag.embeddings import MockEmbedder
from app.rag.extract import Section, extract
from app.workers.dispatcher import backoff_seconds
from tests.fixtures_files import MARKDOWN_FAQ, make_docx, make_pdf


def test_markdown_sections_follow_heading_hierarchy() -> None:
    sections = extract("text/markdown; charset=utf-8", MARKDOWN_FAQ.encode())
    headings = [s.heading for s in sections]
    assert "Müller Haustechnik — Customer FAQ > Emergency service" in headings
    assert "Müller Haustechnik — Customer FAQ > Warranty" in headings
    emergency = next(s for s in sections if s.heading.endswith("Emergency service"))
    assert "89 EUR" in emergency.text


def test_pdf_extraction_keeps_page_numbers() -> None:
    sections = extract("application/pdf", make_pdf(["Price list", "Boiler service costs 149 EUR"]))
    assert len(sections) == 1
    assert sections[0].page == 1
    assert "149 EUR" in sections[0].text
    assert sections[0].heading == "Price list"


def test_docx_extraction_uses_heading_styles() -> None:
    data = make_docx(
        [
            ("Heading 1", "Cancellation"),
            ("Normal", "Free up to 24 hours before."),
            ("Heading 1", "Parking"),
            ("Normal", "Customer parking in the courtyard."),
        ]
    )
    sections = extract("application/vnd.openxmlformats-officedocument.wordprocessingml.document", data)
    assert [(s.heading, s.text) for s in sections] == [
        ("Cancellation", "Free up to 24 hours before."),
        ("Parking", "Customer parking in the courtyard."),
    ]


def test_plain_text_single_section() -> None:
    assert extract("text/plain; charset=utf-8", b"  hello   world \r\n") == [Section(heading=None, text="hello world")]


def test_chunks_have_contextual_header_and_respect_limits() -> None:
    paragraph = "The technician checks the boiler pressure, the expansion vessel and the flue gas values. "
    long_text = "\n\n".join(paragraph * 4 for _ in range(30))
    chunks = chunk_sections("Service manual.pdf", [Section(heading="Annual inspection", text=long_text, page=3)])
    assert len(chunks) > 3
    for i, chunk in enumerate(chunks):
        assert chunk.index == i
        assert chunk.content.startswith("Document: Service manual.pdf | Section: Annual inspection\n")
        assert chunk.token_count == count_tokens(chunk.content)
        assert chunk.token_count <= 450
        assert chunk.page == 3
    # consecutive chunks overlap (continuity across boundaries)
    first_tail = chunks[0].content.split("\n")[-1]
    assert first_tail in chunks[1].content


def test_oversized_single_paragraph_is_hard_split() -> None:
    text = "word " * 3000  # one paragraph, no sentence breaks
    chunks = chunk_sections("big.txt", [Section(heading=None, text=text)])
    assert all(c.token_count <= MAX_CHUNK_TOKENS + 10 for c in chunks)
    assert all(c.content.strip() for c in chunks)


def test_no_empty_chunks() -> None:
    assert chunk_sections("empty.md", [Section(heading="Nothing", text="   ")]) == []


def test_mock_embedder_deterministic_normalised_and_semantic_ish() -> None:
    embedder = MockEmbedder(dim=1536)
    a1, a2, b = embedder.embed_texts(
        ["emergency call-out fee at night", "emergency call-out fee at night", "warranty on boilers"]
    )
    assert a1 == a2
    assert len(a1) == 1536
    assert math.isclose(sum(v * v for v in a1), 1.0, rel_tol=1e-9)
    q = embedder.embed_texts(["how much is the emergency fee"])[0]

    def cos(x, y):
        return sum(i * j for i, j in zip(x, y, strict=True))

    assert cos(q, a1) > cos(q, b)


def test_backoff_grows_and_caps() -> None:
    assert [backoff_seconds(n) for n in (1, 2, 3)] == [2, 4, 8]
    assert backoff_seconds(20) == 600
