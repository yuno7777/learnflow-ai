"""Optional local OCR must preserve native PDF content and citation page boundaries."""

import io
import subprocess
from types import SimpleNamespace

import pytest
from pypdf import PageObject, PdfWriter

from learnflow.config import settings
from learnflow.errors import ValidationFailed
from learnflow.rag import ocr
from learnflow.rag.chunking import chunk_segments
from learnflow.rag.extract import Segment, extract


def _pdf(monkeypatch, *texts):
    writer = PdfWriter()
    for _ in texts:
        writer.add_blank_page(width=600, height=800)
    output = io.BytesIO()
    writer.write(output)
    pages = iter(texts)
    monkeypatch.setattr(PageObject, "extract_text", lambda self: next(pages))
    return output.getvalue()


def test_chunking_does_not_reassign_citations_to_next_page():
    segments = [Segment("Native policy text.", page=1), Segment("Scanned page text.", page=2)]
    chunks = chunk_segments(segments)
    assert [(c.text, c.page) for c in chunks] == [(s.text, s.page) for s in segments]


def test_ocr_is_opt_in_and_preserves_text_pages(monkeypatch):
    monkeypatch.setattr(settings, "ocr_enabled", False)
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("OCR was disabled"))
    assert extract(_pdf(monkeypatch, "Text", ""), ".pdf") == [Segment("Text", page=1)]
    with pytest.raises(ValidationFailed, match="OCR is disabled"):
        extract(_pdf(monkeypatch, ""), ".pdf")


def test_mixed_document_only_renders_empty_page(monkeypatch):
    monkeypatch.setattr(settings, "ocr_enabled", True)
    data = _pdf(monkeypatch, "Native", "  ", "Appendix")
    commands = []

    def run(command, **kwargs):
        commands.append(command[0])
        assert kwargs["timeout"] > 0 and kwargs["check"]
        if command[0] == "pdftoppm":
            assert command[command.index("-f") + 1] == "2"
            assert command[command.index("-l") + 1] == "2"
            assert "-singlefile" in command and "-scale-to" in command
            assert kwargs["input"] == data
            kwargs["stdout"].write(b"image")
        else:
            assert kwargs["stdin"].read() == b"image"
            kwargs["stdout"].write(b" Scanned policy.\n")

    monkeypatch.setattr(subprocess, "run", run)
    assert extract(data, ".pdf") == [
        Segment("Native", page=1),
        Segment("Scanned policy.", page=2),
        Segment("Appendix", page=3),
    ]
    assert commands == ["pdftoppm", "tesseract"]


def test_excess_scans_rejected_before_launching_tools(monkeypatch):
    monkeypatch.setattr(settings, "ocr_enabled", True)
    monkeypatch.setattr(settings, "ocr_max_pages", 1)
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("Limit not enforced"))
    with pytest.raises(ValidationFailed, match="OCR page limit"):
        extract(_pdf(monkeypatch, "", "text", ""), ".pdf")


def test_rendering_and_recognition_share_one_deadline(monkeypatch):
    monkeypatch.setattr(settings, "ocr_timeout_seconds", 10)
    clock = iter([0, 1, 7, 11])
    monkeypatch.setattr(ocr, "time", SimpleNamespace(monotonic=lambda: next(clock)))
    budgets = []

    def run(command, **kwargs):
        budgets.append(kwargs["timeout"])
        kwargs["stdout"].write(b"mock")

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(ValidationFailed, match="timed out"):
        list(ocr.recognize_pages(b"fake", [1, 2]))
    assert budgets == [9, 3]


def test_oversized_ocr_output_is_rejected(monkeypatch):
    monkeypatch.setattr(ocr, "MAX_TEXT_BYTES", 4)

    def run(command, **kwargs):
        kwargs["stdout"].write(b"bytes")

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(ValidationFailed, match="text exceeds the limit"):
        list(ocr.recognize_pages(b"fake", [1]))


@pytest.mark.parametrize(
    "error, message",
    [
        (FileNotFoundError(), "not installed"),
        (subprocess.TimeoutExpired("pdftoppm", 1), "timed out"),
        (subprocess.CalledProcessError(1, "pdftoppm"), "failed"),
    ],
)
def test_ocr_failure_does_not_silently_index_partial_pdf(monkeypatch, error, message):
    monkeypatch.setattr(settings, "ocr_enabled", True)

    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(subprocess, "run", fail)
    with pytest.raises(ValidationFailed, match=message):
        extract(_pdf(monkeypatch, "Native", ""), ".pdf")
