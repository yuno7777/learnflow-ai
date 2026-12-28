# Scanned PDF ingestion

The worker reads native PDF text first. With OCR enabled, only pages without extractable
text go through local Poppler and Tesseract. No OCR provider or API key is required.
The recognition language is English. A page with a text header and a scanned body still
uses its native text. Check extraction quality before relying on a scan.

## Enable

For Compose, set `OCR_ENABLED=true` in the root environment file and run
`docker compose up -d --build worker`. Use lowercase `true` for the build argument.
Only the worker image installs the additional packages. For a separately built worker,
use `--target worker --build-arg WITH_OCR=true` and set `OCR_ENABLED=true` at runtime.

For native ingestion, install `pdftoppm` and `tesseract` with English language data on
the worker PATH. The Debian packages are `poppler-utils`, `tesseract-ocr` and
`tesseract-ocr-eng`. Confirm `pdftoppm -v` and `tesseract --list-langs` work under
the worker account. Set `OCR_ENABLED=true` in the worker environment and restart it.
Reprocess existing scans to update their index.

## Limits and failure behavior

- `OCR_MAX_PAGES` defaults to 12 (1–100). All pages without native text count,
  including blank separators. Split oversized scans before retrying.
- `OCR_TIMEOUT_SECONDS` defaults to 60 (1–300) for all OCR commands in one document.
  This deadline excludes the initial native text parser and subsequent indexing.
- Each page renders separately in grayscale with a maximum side of 2,200 pixels.
  The worker checks raster size and caps recognized text at 256 KiB per page before
  reading it into memory. Temporary files close after each page. Apply memory, CPU
  and temporary storage limits to the worker as well.
- Missing tools, timeouts and command failures fail the extraction stage. Blank
  recognition results are ignored. A PDF without any readable text fails ingestion.
  Chunks keep the original one-based page number and never overlap across PDF pages.

To check the setup, upload a three-page PDF with a native paragraph on pages 1 and 3
and a scanned sentence on page 2. Confirm the extraction stage reports three readable
pages and that a query about the scanned sentence cites page 2.
