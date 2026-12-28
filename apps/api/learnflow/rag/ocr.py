"""Opt-in local OCR for PDF pages without a text layer."""

import subprocess
import time
from collections.abc import Iterator
from tempfile import TemporaryFile

from ..config import settings
from ..errors import ValidationFailed

MAX_SIDE = 2200
MAX_TEXT_BYTES = 256 * 1024


def recognize_pages(data: bytes, pages: list[int]) -> Iterator[tuple[int, str]]:
    """Render one grayscale page at a time under a shared document deadline."""
    if len(pages) > settings.ocr_max_pages:
        raise ValidationFailed(
            f"OCR page limit exceeded ({settings.ocr_max_pages}). Split the PDF and retry."
        )
    deadline = time.monotonic() + settings.ocr_timeout_seconds

    def remaining() -> float:
        seconds = deadline - time.monotonic()
        if seconds <= 0:
            raise ValidationFailed("PDF OCR timed out. Split the PDF and retry.")
        return seconds

    for page in pages:
        try:
            with TemporaryFile() as image, TemporaryFile() as output:
                subprocess.run(
                    [
                        "pdftoppm",
                        "-f",
                        str(page),
                        "-l",
                        str(page),
                        "-singlefile",
                        "-scale-to",
                        str(MAX_SIDE),
                        "-gray",
                        "-",
                    ],
                    input=data,
                    stdout=image,
                    stderr=subprocess.DEVNULL,
                    check=True,
                    timeout=remaining(),
                )
                if not 0 < image.tell() <= MAX_SIDE * MAX_SIDE + 1024:
                    raise ValidationFailed(f"Invalid OCR raster size on PDF page {page}")
                image.seek(0)
                subprocess.run(
                    ["tesseract", "stdin", "stdout", "-l", "eng"],
                    stdin=image,
                    stdout=output,
                    stderr=subprocess.DEVNULL,
                    check=True,
                    timeout=remaining(),
                )
                if output.tell() > MAX_TEXT_BYTES:
                    raise ValidationFailed(f"OCR text exceeds the limit on PDF page {page}")
                output.seek(0)
                text = output.read().decode("utf-8", errors="replace").strip()
        except FileNotFoundError as exc:
            raise ValidationFailed("PDF OCR tools are not installed on this worker") from exc
        except subprocess.TimeoutExpired as exc:
            raise ValidationFailed("PDF OCR timed out. Split the PDF and retry.") from exc
        except (subprocess.CalledProcessError, OSError) as exc:
            raise ValidationFailed(f"OCR failed on PDF page {page}") from exc
        yield page, text
