---
title: "Live Run Against docling-serve"
schema_type: common
status: published
owner: core-maintainer
purpose: "Record of a manual run of Unify against a real docling-serve, and what it did not cover."
tags:
  - development
  - testing
  - integration
---

Tests replay recorded responses, so a run against a real server is manual. This page records the one made on
2026-12-26, from 02:54:53 to 02:55:24 UTC.

## Setup

| Item | Value |
| --- | --- |
| Unify | Version 0.4.0, commit `f2dad9f`, with the same `src/` as `db39728` on `main`, run with uvicorn from a checkout |
| docling-serve | 1.43.0, with docling 2.159.2, on the same host, standard pipeline |
| Storage | Local directory backend, no API key |
| Input | Eight small files made for testing, sent one after another to `POST /v1/process` |

## Results

All eight requests returned HTTP 200, each with `processing_status` `complete` and tier `standard`. No page failed or
came out blank.

| Trace | Input | Pages | Elements | Warnings |
| --- | --- | --- | --- | --- |
| `t-report` | Born-digital PDF: running header and footer, two columns, a table with a caption | 4 | 26 | none |
| `t-pdf` | Born-digital PDF: two columns under a centred title, a table | 2 | 12 | none |
| `t-letter` | Born-digital PDF letter of filler text with a footer | 2 | 8 | none |
| `t-kv` | Born-digital PDF: a ruled table of labels and values, OCR and tables off | 1 | 13 | `READING_ORDER_UNRELIABLE` |
| `t-docx` | Word: a heading, body text, a numbered item, inline formulas | 1 | 4 | none |
| `t-pptx` | One slide with a speaker note and a reviewer comment | 1 | 4 | none |
| `t-xlsx` | Workbook: one sheet with a table and a chart | 1 | 3 | none |
| `t-scan` | `image_only` metadata with one page image of typed lines | 1 | 2 | none |

What the written files show:

- **`t-report`**: the header and footer lines are flagged on all four pages. On pages 3 and 4 docling returned the
  footer and page number as one element. The paragraph cut by the first page break is linked, and so is the caption to
  its 5 x 3 table. The six short paragraphs of page 3 came out as one element and a separate last line.
- **`t-pdf`**: every word is there, and the 4 x 4 table is kept. **The reading order of page 1 is wrong**: the centred
  title comes after the left column. This is docling's order, which Unify keeps for left-to-right documents.
- **`t-letter`**: every word is there, but the date, addressee, greeting and body of page 1 are one element of about
  4,200 characters, and docling labelled the sender's address line a section header. The text that runs on to page 2 is
  linked.
- **`t-kv`**: with table structure off, the table became twelve text elements, row by row, after the heading.
- **`t-docx`**: four elements, formulas wrapped in `$...$`. A Word file has no page size or boxes.
- **`t-pptx`**: the speaker note is kept as text and the reviewer comment is flagged `comment`.
- **`t-xlsx`**: the table, the chart title and the chart with its data as a grid. No page size or boxes.
- **`t-scan`**: the page image was converted, not the stand-in PDF in `00-source/`. OCR read both blocks correctly, and
  the title came out as plain text, not as a heading. The image states no resolution, so the page is 1275 x 1650 units.

## Not covered

- Google Cloud Storage. Only the local backend was used.
- A deployed stack: no container image, compose stack, API key, TLS proxy or other pipeline service.
- The VLM pipeline and VLM models.
- Real documents and real scans or photographs. The inputs are small and clean.
- The audio track, which does not call docling-serve.
- Failure paths (timeouts, partial conversions, outages), concurrent requests, large files and speed.
