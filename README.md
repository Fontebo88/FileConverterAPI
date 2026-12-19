<<<<<<< HEAD
# UCE – Universal Conversion Engine (Phase 1)

Phase 1 implements a private document conversion engine with a REST API.

## Supported formats (current)

- `txt` (read/write)
- `md` (read/write)
- `html` (read/write)
- `rtf` (basic read/write)
- `docx` (basic read/write, OOXML WordprocessingML via ZIP/XML)
- `pdf` (read via pypdfium2/pdfium engine for accurate text decoding and layout; write: simple PDF text objects/streams)
- `png`, `jpg`/`jpeg`, `gif`, `bmp`, `webp`, `tiff` (read-only image inputs; converted to DOCX with the picture embedded, and to text/HTML/Markdown/RTF/PDF as a labelled image block)

The engine uses a format-specific parser -> intermediate document representation -> format-specific writer pipeline. No external document-conversion engines or conversion APIs are used.

## Formatting preservation (PDF/DOCX/HTML -> DOCX)

When converting to `docx`, the following formatting is preserved:

- Font size (`w:sz`), bold/italic (`w:b`/`w:i`) per run (PDF: from font weight/name and the text matrix scale).
- Text color (`w:color`) from PDF color operators (`rg`/`g`/`k`), DOCX run properties, and HTML `color` styles/attributes.
- Alignment (`w:jc`) from PDF text positioning, DOCX `w:jc`, and HTML `text-align`.
- Line spacing: absolute leading (PDF baseline gaps or `TL`, emitted with `w:lineRule="exact"`) or multiple of 12pt (HTML `line-height` unitless), plus paragraph spacing before/after.
- Tables: tables embedded in source DOCX/HTML are preserved; vector-drawn tables in PDFs are rebuilt as `w:tbl` blocks. PDF tables are detected from thin horizontal/vertical rules (pdfium path objects) connected into grids, with text runs assigned to the grid cells; arbitrary boxes/frames are ignored.
- Images: embedded PDF images (pdfium image objects) are extracted at original resolution — JPEG streams kept as-is, other encodings re-encoded as PNG — embedded as `word/media/*` and placed in reading order; display size is preserved. Small glyph-like images inside a text line stay inline in that paragraph; larger figures become their own blocks. DOCX/HTML images keep their display dimensions on round-trip.
- Standalone images -> DOCX: `png`, `jpg`/`jpeg`, `gif`, `bmp`, `webp`, `tiff` files become a Word document containing the picture, centered. PNG and regular JPEG data is embedded byte-for-byte; other formats are re-encoded as PNG (transparency preserved). Display size is 96 DPI (pixels × 0.75 pt), accounting for EXIF orientation and scaled down proportionally to fit the page's 6.5" × 9" content area; large images are never upscaled.

PDF parsing uses `pypdfium2` (pdfium) as the primary backend for text extraction, font styles, geometry, table rules, and images. A lightweight content-stream parser runs alongside it only to recover fill colors and `TL` leading (it applies the `cm`/`q`/`Q` transformation matrix so positions line up with pdfium), and also serves as a fallback when `pypdfium2` is unavailable.

## Project structure

```text
api/
  main.py            # FastAPI transport (private API)
uce/
  model.py           # Intermediate document representation
  detect.py          # Format detection / validation
  storage.py         # In-memory / temp-file input handling
  engine.py          # Conversion orchestration
  parsers/           # Format parsers (txt, md, html, rtf)
  writers/           # Format serializers (txt, md, html, rtf)
tests/
  smoke_test.py      # Basic engine + API smoke test
```

## Install

```powershell
pip install -r requirements.txt
```

## Run the API

Set a private API key, then start the server:

```powershell
$env:UCE_API_KEY="your-private-secret"
uvicorn api.main:app --reload
```

Open the web UI or the interactive docs:

- Web UI: `http://127.0.0.1:8000/` (or open `uce/conversion_frontend.html` directly)
- Swagger docs: `http://127.0.0.1:8000/docs`

## API usage

`POST /api/v1/convert` (multipart form)

- `file`: uploaded document (documents or images)
- `target_format`: `txt`, `md`, `html`, `rtf`, `docx`, or `pdf`
- Header: `Authorization: Bearer <UCE_API_KEY>`

Example (PowerShell + curl):

```powershell
curl -X POST "http://127.0.0.1:8000/api/v1/convert" `
  -H "Authorization: Bearer your-private-secret" `
  -F "file=@sample.txt" `
  -F "target_format=html" `
  --output converted.html
```

## Use as a Python library

```python
from uce.engine import convert_bytes, convert_file

# Bytes API
output, fmt = convert_bytes("input.md", b"# Hello\n\nWorld", "html")

# File API
convert_file("input.md", "html", "output.html")
```

## CLI

```powershell
python -m uce formats
python -m uce convert input.md --to html -o output.html
```

## Deploy on Vercel

This repository is pre-configured for Vercel's FastAPI preset:

- `pyproject.toml` sets `[tool.vercel] entrypoint = "api.main:app"` and lists every runtime dependency (`pypdfium2` and `pillow` included); `.python-version` pins Python 3.12.
- `vercel.json` sets the function's `maxDuration` to 60 seconds and excludes `tests/` and `sdk/` from the function bundle.
- `GET /` serves the conversion UI from the same FastAPI function, so UI and API share one origin (no CORS configuration needed in production).

### Deploy from the Vercel dashboard (recommended)

1. Push this repository to GitHub (`Fontebo88/FileConverterAPI`).
2. In Vercel, choose **Add New → Project** and import the repository. Vercel auto-detects the **FastAPI** framework preset; keep the Root Directory as `./` and leave Build Command / Output Directory empty.
3. Add environment variables before deploying (Production, and Preview if desired):
   - `UCE_API_KEY` = your secret. Use `dev-local-key` to match the UI default, or a stronger key.
   - Optionally `UCE_MAX_UPLOAD_BYTES` (defaults to `4400000` on Vercel).
4. Click **Deploy**. The app is served at `https://<project>.vercel.app/`; the health check is `/health`.

### Deploy with the Vercel CLI

```powershell
npm install -g vercel
vercel login
vercel link
vercel env add UCE_API_KEY production   # paste your key when prompted
vercel --prod
```

### Using the UI after deployment

- UI: `https://<project>.vercel.app/`
- If `UCE_API_KEY` differs from `dev-local-key`, enter the key in the **API key** field on the page (it is saved in the browser), or open the UI once with `?key=YOUR_KEY`.
- API: `POST https://<project>.vercel.app/api/v1/convert` with `Authorization: Bearer <UCE_API_KEY>`.

### Vercel limits

- **Request body:** 4.5 MB on Vercel Functions. The API automatically caps uploads at 4.4 MB on Vercel (10 MB locally/self-hosted) and returns a clear error above that. Larger files need a non-serverless host.
- **Duration:** `maxDuration` is 60 s in `vercel.json` (Hobby allows up to 300 s; raise the value if needed).
- **Stateless:** conversions run in memory (uploads over 1 MB use `/tmp`), so no persistent storage is required.

## Notes

- Uploaded filenames are never used as internal storage paths.
- Small files are processed in memory; larger uploads use temporary disk-backed handling.
- Size limit: 10 MB locally; 4.4 MB on Vercel (platform request-body limit).
- PDF reading requires `pypdfium2` and image support requires `pillow` (both listed in `requirements.txt`); PDF writing remains a simple built-in text/vector writer.
