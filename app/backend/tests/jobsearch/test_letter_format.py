import io
from datetime import date

from docx import Document

from app.jobsearch.writing import docs_render

PERSON = {"name": "Pat Example", "contact": ["Anytown, ST", "555-0100", "pat@example.com"], "roles": []}
LETTER = {"paragraphs": ["Dear Hiring Manager,", "First paragraph.", "Second paragraph.", "Sincerely,", "Pat Example"]}
DAY = date(2026, 10, 5)


def test_the_letter_file_has_no_tables_or_text_boxes():
    doc = Document(io.BytesIO(docs_render.letter_docx(LETTER, PERSON, "Globex", DAY)))
    assert not doc.tables and "<w:txbxContent" not in doc.element.xml
