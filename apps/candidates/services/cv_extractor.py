from pathlib import Path
from docx import Document
from pypdf import PdfReader


def extract_cv_text(file_path: str) -> str:
    path = Path(file_path)
    suffix = path.suffix.lower()

    if suffix == ".pdf":
        reader = PdfReader(str(path))
        text = "\n".join(page.extract_text() or "" for page in reader.pages)
    elif suffix == ".docx":
        document = Document(str(path))
        paragraphs = [p.text for p in document.paragraphs if p.text.strip()]
        table_text = [
            " | ".join(cell.text.strip() for cell in row.cells)
            for table in document.tables
            for row in table.rows
        ]
        text = "\n".join(paragraphs + table_text)
    else:
        raise ValueError("Unsupported file type. Upload a PDF or DOCX.")

    text = "\n".join(line.strip() for line in text.splitlines() if line.strip())
    if not text:
        raise ValueError(
            "No readable text was found. This may be a scanned PDF; OCR support is not configured yet."
        )
    return text[:100_000]
