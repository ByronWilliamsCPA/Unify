---
title: "ADR-004: Convert the original file, except for scanned pages with a corrected image"
schema_type: planning
status: published
owner: core-maintainer
purpose: "Record which stored file Unify sends to docling-serve for each kind of document."
tags:
  - adr
  - architecture
  - decisions
component: Development-Tools
source: "Foundry Unify design spec, section 7; team handoff, section 6"
---

- **Status**: Accepted
- **Date**: 2026-12-25

## Context

The spec converts a document page by page from the corrected page images in `01-preprocessed/`. That has three problems:

- **The images do not exist.** Prepare-Doc computes corrections, but no code path writes the corrected pages for Unify.
  A design that needs them cannot process any document today.
- **An image has no text layer.** A born-digital PDF would be rendered and read back with OCR, which loses exact text.
- **Pages lose their neighbours.** Repeated headers, paragraphs that continue on the next page, and heading levels can
  only be found in the whole document.

## Decision

Send whole files when possible, in one request per file.

| Document | What Unify converts |
| --- | --- |
| Born-digital PDF, office formats, or no classification | The original from `00-source/` |
| Scanned (`image_only`), every page has a corrected image | The images only, one request per page, with OCR on |
| Scanned, some or all images missing | The original only, with OCR on |
| Hybrid PDF | The original, plus the images of the pages `page_type_map` marks as scanned |
| Original missing | The images, but only if they cover every page |
| Neither | `ARTIFACT_NOT_FOUND` |

- When an image and the original both cover a page, the image wins, because it has been deskewed.
- Missing images are reported as `PAGE_IMAGES_INCOMPLETE`, not as an error. A scan is not stitched together from the
  original and a partial set of images.
- A hybrid PDF is read with OCR unless every page is known to be born-digital. Prepare-Doc does not write
  `page_type_map` today, so no page image is used for it and OCR finds the scanned pages in the original.
- Pages that `page_type_map` marks as scanned count as scanned even when the PDF type is absent.
- If the original cannot be identified among several files, the request fails with `SOURCE_AMBIGUOUS`. Unify does not
  guess.
- OCR is always on for page images. Without it an image would come back empty.
- Where this overrides Prepare-Doc's `ocr_enabled: false`, the output carries `ROUTING_PARAM_NOT_APPLIED`. OCR is not
  forced over pages that have text unless Prepare-Doc asked for that.

## Alternatives considered

- **Page images only, as in the spec.** Nothing would work until Prepare-Doc changes.
- **The original only.** It is simpler and would work today, but it would ignore the corrections once they exist, and
  skewed scans are the case that needs them.
- **Merge the images into one PDF first.** It would keep the document whole. It adds an image library and a second
  copy of large files. It can be added later behind the same plan object.

## Consequences

- Unify works with today's Prepare-Doc output, if Ingest leaves the original in `00-source/`.
- The two kinds of input use different coordinates. Page sizes from the converted file are kept with each page.
- For scans made of page images, whole-document features such as repeated headers must be computed by Unify in B2.
- docling-serve gets one request per page for such scans. `max_parallel_pages` limits how many run at once.
