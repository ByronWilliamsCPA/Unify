---
title: "Layout Overlay"
schema_type: common
status: published
owner: core-maintainer
purpose: "How to draw and read page overlays of a DoclingDOM."
tags:
  - guide
  - tools
---

`tools/render_overlay.py` draws one SVG per page of a `DoclingDOM.json`, so you can check reading order, furniture
flags and links by eye. It is a developer tool: the service neither runs nor ships it.

## Draw a document

Run it from a checkout of the repository:

```bash
uv run python tools/render_overlay.py \
  var/storage/rag-pipeline-dev/trace-001/03-docling-dom/DoclingDOM.json \
  --out overlay/
```

It writes `overlay/page_0001.svg` and so on, named by page number. Open the files in a web browser. A file of the
same name is overwritten and no other file is removed, so use one output directory per document.

A DOM with no pages, as a halted document has, gives no SVG. The tool warns `dom_has_no_pages` with the processing
status and the warning codes. Read `halt_reason` and the warning messages in the JSON itself.

To see the page behind the boxes, name the directory that holds the page images:

```bash
uv run python tools/render_overlay.py DoclingDOM.json --out overlay/ --images 01-preprocessed/
```

The tool matches images by name only:

- The name is `page_` and four digits: `page_0000` is page 1, `page_0001` page 2. It ends in `.png`, `.jpg`,
  `.jpeg` or `.webp`. Letter case does not matter.
- It looks in the directory you name, and in its subdirectory named exactly like the DOM's `document_id`. An image in
  the subdirectory wins over one of the same name above it. No other directory is searched.
- A set without `page_0000` that has a file numbered like the last page is read as counted from 1, even when other
  pages are missing.
- Of two files whose names differ only in the ending, the one that sorts last is taken.

When pages are left without an image, the tool warns `page_images_missing` with their number. A matched file that is
over 50 MB, unreadable or not really a PNG, JPEG or WebP image is left out with `page_image_skipped`.

The service matches images differently. It also follows `corrected_image_path` in `DocumentMetadata.json`, searches
the subdirectory of the metadata's `document_id`, takes any image names in name order when there are as many images as
pages, and converts BMP and TIFF. It numbers only `.png` files, and gives up on some incomplete sets that the tool reads
as counted from 1. To draw images the tool does not match, copy them under `page_NNNN` names first.

An image must show the same page the boxes were measured on. A deskewed or turned copy of an original PDF page can
sit slightly off.

!!! warning
    An overlay holds the document's text and page images. Handle it like the document itself, and do not commit it.

## Read a page

The page is on the left, a list of its elements in reading order on the right. Boxes are drawn as the DOM holds
them, in PDF points from the top-left corner of the page.

| You see | It means |
|---------|----------|
| A coloured box with a tag such as `3 Text` | Reading-order position and element type. |
| A short line from a tag, ending in a dot | The tag could be read as another box's; the dot is inside its own. |
| Grey, hatched, dashed box; tag such as `8 PageFooter [page_number]` | Parasitic, with its `parasitic_type`. |
| Orange line with arrows | The elements that are not parasitic, joined in reading order, box centre to box centre. |
| Purple dashed line with an arrow | `linked_to` or `continues_from` on this page. It bends to stay off the orange. |
| `for p2-e6` in a tag | `linked_to`: the table or picture this caption or footnote belongs to. |
| `continues p1-e7`, `continued by p2-e2` | A `continues_from` link, seen from either end, also across pages. |
| `(no box)` in the list | The element has no position, as for audio and some office formats. |
| Dashed page outline | The DOM gives no page size. See below. |
| `!` lines above the list | Warnings for this page, and warnings for the whole document. |

A page without a size, such as a failed page, takes its outline from the boxes. With a page image the outline is at
least 800 x 800 pt and the image keeps its own shape, so the boxes may not line up with it.

No arrow head is drawn on a line between two boxes whose centres all but coincide.

Rest the pointer on a box, a tag or a list entry for the rest: heading path, confidence, engine, source label, the
box as the DOM has it and the text (its first 2000 characters).

## What to look for

- **Reading order:** follow the orange line. It runs through the middle of each box, wherever the tags are. A jump
  back up the page, or a zigzag between columns, is worth a look. Compare with `reading order confidence` in the
  header.
- **Furniture:** a running header that is not grey was missed; a grey paragraph was wrongly flagged.
- **Captions:** a caption typed `Text`, or without a `for` in its tag, is not linked to its table or picture.
- **Page breaks:** a paragraph cut by a break should say `continues` on the second page.

The tool reads the file through the output models of your checkout. It refuses a DOM with fields or values they do
not know, such as one written by a newer version of Unify.
