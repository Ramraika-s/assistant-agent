# Personal Knowledge Vault (`data/`)

Drop your local PDFs, Word documents, Excel spreadsheets, CSVs, Markdown notes, code snippets, or images into this folder so `assistant-agent` can automatically index and search them locally (strictly gitignored — only `README.md` and `.gitkeep` are tracked).

## Recommended Subfolders
- `data/pdfs/` — PDF manuals, papers, invoices, and reports (parsed to Markdown via `pymupdf4llm`)
- `data/docs/` — Word documents (`.docx`), Markdown (`.md`), and plain text notes
- `data/files/` — Excel workbooks (`.xlsx`/`.xlsm`), CSV/TSV tables, JSON/YAML/TOML, and code files
- `data/images/` — Local screenshots and images (`.png`, `.jpg`, `.webp`; searchable by path/name and inspectable via local Vision)

Files added, modified, or deleted here are incrementally hot-indexed on the next `data.list`, `data.search`, or `data.read` call with zero daemon restart.
