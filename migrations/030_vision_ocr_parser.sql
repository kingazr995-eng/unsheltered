-- 030 · register macOS Vision OCR as a parser (local system framework; no model download)
BEGIN;
ALTER TABLE parsing_runs DROP CONSTRAINT IF EXISTS parsing_runs_parser_check;
ALTER TABLE parsing_runs ADD CONSTRAINT parsing_runs_parser_check
    CHECK (parser IN ('pymupdf', 'pdfplumber', 'docling', 'mineru', 'manual', 'vision-ocr'));
ALTER TABLE documents DROP CONSTRAINT IF EXISTS documents_parser_check;
ALTER TABLE documents ADD CONSTRAINT documents_parser_check
    CHECK (parser IN ('mineru', 'docling', 'manual', 'pymupdf', 'pdfplumber', 'vision-ocr'));
COMMIT;
