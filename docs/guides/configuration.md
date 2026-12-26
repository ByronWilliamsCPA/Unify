---
title: "Configuration"
schema_type: common
status: published
owner: core-maintainer
purpose: "Configuration guide for Foundry Unify."
tags:
  - guide
  - configuration
---

Unify reads its settings from environment variables with the `FOUNDRY_UNIFY_` prefix, and from a `.env` file in
the working directory. Environment variables win over the file, and an empty value counts as not set.
[`.env.example`](https://github.com/ByronWilliamsCPA/Unify/blob/main/.env.example) lists every setting with its
default.

## API

| Variable | Default | Description |
|----------|---------|-------------|
| `FOUNDRY_UNIFY_API_KEY` | unset | When set, `/v1` requires it in the `X-API-Key` header. Required with `gcs`. |
| `FOUNDRY_UNIFY_ALLOW_UNAUTHENTICATED` | `false` | Start on the `gcs` backend without a key. |
| `FOUNDRY_UNIFY_ALLOWED_ENVIRONMENTS` | `dev,staging,prod` | Environments this deployment may read and write. |
| `FOUNDRY_UNIFY_DOCS_ENABLED` | `true` | Serve `/docs`, `/redoc` and `/openapi.json`. |
| `FOUNDRY_UNIFY_METRICS_ENABLED` | `false` | Serve Prometheus metrics on `/metrics`, without authentication. |
| `FOUNDRY_UNIFY_MAX_REQUEST_BYTES` | `65536` | Largest request body. |
| `FOUNDRY_UNIFY_MAX_CONCURRENT_DOCUMENTS` | `2` | Further requests get 503 with `Retry-After`. See [Memory](#memory). |
| `FOUNDRY_UNIFY_MAX_PARALLEL_PAGES` | `4` | Page images converted at once per document. |

Without `FOUNDRY_UNIFY_API_KEY`, anyone who reaches the service can use it. Set it in every shared environment.
With the `gcs` backend, which is the default, the service does not start without one. An empty value counts as not
set. Set `FOUNDRY_UNIFY_ALLOW_UNAUTHENTICATED=true` only where something in front of the service controls access.

## Storage

| Variable | Default | Description |
|----------|---------|-------------|
| `FOUNDRY_UNIFY_STORAGE_BACKEND` | `gcs` | `gcs` or `local`. |
| `FOUNDRY_UNIFY_GCS_BUCKET_TEMPLATE` | `rag-pipeline-{env}` | Bucket name; `{env}` comes from the request. |
| `FOUNDRY_UNIFY_LOCAL_STORAGE_ROOT` | `var/storage` | Root of the local backend. It must exist. |
| `FOUNDRY_UNIFY_STORAGE_TIMEOUT_SECONDS` | `60` | Time limit for one storage call. |
| `FOUNDRY_UNIFY_MAX_METADATA_BYTES` | `16777216` | Largest upstream metadata file or transcript. |
| `FOUNDRY_UNIFY_MAX_SOURCE_BYTES` | `134217728` | Largest source file or page image. See [Memory](#memory). |

The GCS backend uses Application Default Credentials. It needs permission to list, read and create objects in each
allowed environment's bucket, and to replace an existing `DoclingDOM.json`.

## docling-serve

| Variable | Default | Description |
|----------|---------|-------------|
| `FOUNDRY_UNIFY_DOCLING_SERVE_URL` | `http://localhost:5001` | Base URL. |
| `FOUNDRY_UNIFY_DOCLING_API_KEY` | unset | Sent as `X-Api-Key`. |
| `FOUNDRY_UNIFY_DOCLING_TIMEOUT_SECONDS` | `300` | Time for one file from upload to result. See below. |
| `FOUNDRY_UNIFY_DOCLING_REQUEST_TIMEOUT_SECONDS` | `60` | Time limit for one HTTP exchange. |
| `FOUNDRY_UNIFY_DOCLING_POLL_INTERVAL_SECONDS` | `2` | Pause between status polls. |
| `FOUNDRY_UNIFY_DOCLING_MAX_ATTEMPTS` | `3` | Tries per exchange on transient failures. See below. |
| `FOUNDRY_UNIFY_MAX_DOCLING_RESPONSE_BYTES` | `67108864` | Largest conversion result. See [Memory](#memory). |
| `FOUNDRY_UNIFY_DOCLING_PAGE_RANGE_SIZE` | `0` | Convert a longer PDF in ranges of this many pages; `0` converts every file whole. See [Long PDFs](#long-pdfs). |
| `FOUNDRY_UNIFY_VLM_ENABLED` | `false` | Use the VLM pipeline for PDF and image files that ask for a VLM tier; other formats run `standard`. See [VLM tier](#vlm-tier). |
| `FOUNDRY_UNIFY_VLM_PRESET` | unset | VLM model preset. If unset, Unify asks for `default`, which is docling-serve's `DOCLING_SERVE_DEFAULT_VLM_PRESET`. |

docling-serve is told to stop after 90% of the time left for a file. A file it cannot finish in that fails with
`DOCLING_TIMEOUT` and nothing is written, so that pages cut off by the limit never replace a complete result. Raise
`FOUNDRY_UNIFY_DOCLING_TIMEOUT_SECONDS` for long documents: retrying alone does not help them.

The limit applies to each converted file, and none applies to a whole document. A PDF is one file, so a long one needs a
higher value, or [page ranges](#long-pdfs). A scan converted from page images is one file per page: each page gets the
full limit, and the request can take many times longer. Set the caller's HTTP timeout with that in mind.

An upload gets at most `FOUNDRY_UNIFY_DOCLING_MAX_ATTEMPTS` tries, because it may start a conversion. Status and
result requests change nothing, so while docling-serve is unreachable or busy they are repeated for up to 60 s,
which covers a restart.

The client ignores proxy environment variables, so that documents cannot be rerouted through a proxy by accident.
Unify is tested against docling-serve 1.43.0. Pin the version you deploy.

The stock image ships a limited set of Tesseract language packs. For Arabic, Persian, Urdu or Hebrew documents,
add the `ara`, `fas`, `urd` and `heb` packs to the docling-serve image.

## Long PDFs

A PDF that docling-serve cannot convert within `FOUNDRY_UNIFY_DOCLING_TIMEOUT_SECONDS` fails however often it is
retried. Set `FOUNDRY_UNIFY_DOCLING_PAGE_RANGE_SIZE`, for example to `50`, to convert a PDF whose metadata reports more
pages than that in ranges of that many pages. The ranges are converted one after another, each with the whole time
limit, and the results are joined into one DOM. `0`, the default, converts every file whole.

Page ranges are verified with docling-serve's local engine only (its default, tried against docling-serve 1.43.0). Leave
the setting at `0` with another engine until you have tried it there. On the Ray engine with PDF page slicing on
(`DOCLING_SERVE_ENG_RAY_ENABLE_PDF_PAGE_SLICE_FANOUT`, off by default), a page count so much too high that a range
starts past the last page is an internal task error and not a page failure: the document would fail with the retryable
`DOCLING_UNAVAILABLE` on every attempt, although it converts with the setting at `0`. This comes from reading
docling-jobkit 3.11.0, not from a run. The RQ engine has not been tried.

- Only a PDF original is split, never page images, other formats or a file sent to the VLM pipeline. When a VLM run
  falls back to `standard`, that run is split.
- The metadata must give the number of pages (`num_pages`, or its list of pages). The last range runs to the end of the
  file, so no page is lost when the number is too low; the pages beyond it are then all in the last range, which may
  take too long. When the number is too high, the local engine marks the extra pages `failed`, as without ranges.
- The request takes as long as all ranges together, and holds one of the `MAX_CONCURRENT_DOCUMENTS` places meanwhile.
  Set the caller's HTTP timeout with that in mind. Small ranges add overhead: every range uploads the whole file again.
- A range that fails fails the file, as the whole file would have, and the pages of the other ranges are not kept. The
  request then fails and nothing is written, with one exception that also applies without ranges: when docling-serve
  returns a failed result (not a timeout, nor a result over the size limit) for a PDF that also has page images, a
  `partial` DOM is written from those images and replaces an earlier one. Pages that cannot be parsed do not fail a
  range: they are marked `failed` and the rest is kept. The log record `converting_page_range` before a failure names
  the range.
- The results of all ranges together are held to `MAX_DOCLING_RESPONSE_BYTES`. Each range may only use what the ranges
  before it have left, and the document is refused while the range that passes the limit is still arriving. The
  [memory](#memory) formula does not change.

docling sees one range at a time, so the DOM can differ from that of a whole conversion:

- **PDF bookmarks do not protect heading levels across ranges.** docling ranks the headings of one range among
  themselves, with or without bookmarks. A range that starts inside a chapter can rank its sections as high as chapters:
  their `heading_level` then says chapter, and their `heading_path` lacks the chapter, until the next chapter heading.
  Long documents with chapters longer than a range are the ones affected. Use the largest range size that converts
  within the deadline.
- A paragraph is not joined across the end of a range. Unify applies the rule docling joins by there and links the two
  parts with `continues_from`: the first part ends in a lower-case letter from a to z, a comma or a hyphen, the second
  starts with a Latin letter, and tables, pictures, captions, footnotes, headers, footers and blank pages between them
  are looked past. The texts stay in two elements, so a word split by a hyphen stays in two pieces. A table or picture
  above the rest of the paragraph on its page stays first in the element order; a whole conversion lists the rest of the
  paragraph before it. Because of that order, links to the following page can also differ.
- `docling_ref` numbers the items of the joined ranges, so it can differ from that of a whole conversion.
- `engine_options` records the planned `page_range_size`.

## VLM tier

The VLM pipeline runs for PDF and image files whose metadata asks for a VLM tier; other formats run `standard` and say
so with `TIER_FALLBACK`. A VLM run that fails falls back to `standard`, unless the cause would stop that pipeline too,
such as an unreachable docling-serve or a source file over the size limit.

The standard pipeline also runs when the VLM run loses a page, or when at least half of the pages have no readable text,
meaning no text besides furniture, hidden text and comments. A two-sided scan with blank backs is one such document. A
request that runs both pipelines takes the time of both.

The two results are combined page by page. A VLM page is kept unless the standard pipeline converted the page and the
VLM pipeline did not, or read more than twice as much readable text on it, or found something on a page that the VLM
pipeline reported as blank. On an element with text, an `ocr_engine_provenance` that starts with `vlm` says the VLM
pipeline read it; any other value, including none, says the standard pipeline did. An element without text has none. A
`TIER_FALLBACK` warning names the pages taken from the standard run, or only counts them when they are scattered; when
no page with content is left from the VLM run, it says that the standard tier ran. The reported tier is `vlm_assisted`
while any page with content comes from the VLM run, and `standard` otherwise. Text that docling joined across pages and
Unify could not divide stays on its first page, so it can appear twice when those two pages come from different
pipelines.

If the standard run fails, the VLM result is written, with a `CONVERSION_ERROR` warning, only when the failure is about
the file (it cannot be converted, or its result is over the size limit) and the VLM run converted at least one page.
Otherwise the request fails and nothing is written, so that a later attempt can do better.

A `num_pages` in the metadata that is higher than the file's real page count makes the extra pages count as lost. The
standard pipeline then runs too, and if it fails for a reason that is not about the file, such as a timeout, nothing is
written although the VLM pipeline read every real page.

## Memory

The production compose file gives the container 4 GiB (`mem_limit`). Three settings decide the peak:

```text
150 MiB + MAX_CONCURRENT_DOCUMENTS x (MAX_SOURCE_BYTES + 22 x MAX_DOCLING_RESPONSE_BYTES)
```

A document's source file stays in memory while docling-serve converts it. Parsing the result takes about 11 times the
result's size when it is mostly tables, and about 22 times when it is mostly short pieces of text. Very short items
under long headings take up to about 37 times, because each element carries its heading path. With the defaults the
formula gives about 3.1 GiB, and about 5 GiB with 37 in place of 22: raise `mem_limit` if such documents are expected.
It counts one conversion per document: a scan converted from page images runs `MAX_PARALLEL_PAGES` at once, but each
image and its result cover one page. In a test with a 2 GiB limit, two documents at once, each with a 128 MiB source and
a 63 MiB result of short text items, went over it. A larger file or result than the limits is refused with
`ARTIFACT_TOO_LARGE`, which a retry cannot change. Before raising one of the three settings, or lowering `mem_limit`,
work the formula again. A container that runs out of memory loses every job in progress.

With the VLM tier on, a request that runs both pipelines holds two results, so count 44 in place of 22. The defaults
then need about 6 GiB: raise `mem_limit` to `6g`, or lower `FOUNDRY_UNIFY_MAX_DOCLING_RESPONSE_BYTES` to 32 MiB.

## Logging and audio

| Variable | Default | Description |
|----------|---------|-------------|
| `FOUNDRY_UNIFY_LOG_LEVEL` | `INFO` | `DEBUG` to `CRITICAL`. |
| `FOUNDRY_UNIFY_JSON_LOGS` | `false` | One JSON object per line. The container image turns this on. |
| `FOUNDRY_UNIFY_INCLUDE_TIMESTAMP` | `true` | Add a timestamp to each record. |
| `FOUNDRY_UNIFY_AUDIO_SNR_WARNING_DB` | `10` | Below this signal-to-noise ratio the DOM carries a warning. |

Document text is never written to the log.

## Running it

Run one worker and one replica. The registry that answers `processing` and `failed` on the status route is held in
memory, and so is the guard against processing one trace twice at once.
