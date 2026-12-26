---
title: "Foundry Unify - Technical Specification"
schema_type: planning
status: published
owner: core-maintainer
purpose: "How the Unify service behaves: API, input, output, settings, security, failures and tests."
tags:
  - planning
  - architecture
  - specifications
component: Development-Tools
source: "Foundry Unify design spec, and the shared modules of Phase B1"
---

This page describes the service as it is built: Phase B1 and what B2 to B4 have added so far. The code is the
reference for field lists. The approved
[design spec](https://github.com/williaby/image-preprocessing-detector/blob/main/docs/superpowers/specs/2026-05-05-foundry-unify-design.md)
is the authority on intent, and [section 9](#9-differences-from-the-design-spec) lists where this differs.

## 1. Architecture

One request processes one trace, from storage to storage:

```mermaid
flowchart LR
    REQ["POST /v1/process"] --> META["Read metadata"]
    META -->|document| PLAN["Plan: files, options, tier"]
    PLAN --> CONV["Convert through docling-serve"]
    CONV --> PARSE["Parse and repair"]
    PARSE --> DOM["Assemble DoclingDOM"]
    META -->|audio| NORM["Normalize transcript"]
    NORM --> DOM
    DOM --> WRITE["Write to storage"]
```

| Package | Responsibility |
| --- | --- |
| `api/` | HTTP routes, request and response models, error body. No business logic |
| `jobs.py` | Admits, tracks and refuses jobs |
| `contracts/` | Data models for each boundary: `document`, `audio`, `docling` (its response), `output` |
| `routing/` | Which files to convert, with which docling-serve options, at which tier. Pure functions |
| `processing/` | docling JSON to pages and elements, structure repair, layout analysis, transcript ordering, assembly. No I/O |
| `adapters/` | All I/O: storage (Google Cloud Storage or a local directory) and the docling-serve client |
| `middleware/` | Correlation id, response headers, body size limit |
| `core/` | Settings, error codes, exceptions |
| `utils/` | Logging |

Storage and conversion are behind two `Protocol` classes, `ArtifactStore` and `DocumentConverter`. Everything between
them is plain synchronous code that runs in a worker thread
([ADR-005](adr/adr-005-ports-and-threads.md)). The [Level 1 page](../architecture/diagrams/level-1/index.md) has the
component diagram from the spec.

## 2. HTTP API

| Method and path | Purpose |
| --- | --- |
| `POST /v1/process` | Process one trace and wait for the result |
| `GET /v1/status/{trace_id}?env=` | State of a trace: processing, completed or failed |
| `GET /health/live` | The process answers. Never calls another service |
| `GET /health/ready` | Reports storage and docling-serve. 503 only when storage is unusable |
| `GET /metrics` | Prometheus metrics. Only with `METRICS_ENABLED`, and without a key |

`POST /v1/process` takes `trace_id`, `document_id`, `source_track` (`document` or `audio`) and `env` (`dev`, `staging` or
`prod`, default `dev`). On success it returns 200 with `trace_id`, `document_id`, `output_path`, `processing_tier` and
`processing_status`. A 200 does not mean that every page is there: `processing_status` is `complete`, `partial` or
`halted`.

The call can take minutes, because it waits for docling-serve. A caller that loses the connection can ask the status
route, with the same `env` (default `dev`). There, `completed` only means that a DOM exists, so the caller reads its
`processing_status`. Repeating a finished request is safe: it runs again and replaces the output
([ADR-006](adr/adr-006-jobs-and-idempotency.md)).

**Versioning**: `/v1` is the API version. New optional fields and new error codes may appear in `/v1`. Any other change
needs `/v2`.

### Error codes

An error response has `error_code`, `trace_id`, `message` and `retryable`. Callers should act on the code and the flag,
not on the message. The table is defined in `core/errors.py` ([ADR-007](adr/adr-007-error-codes.md)).

| Code | HTTP | Retry | Meaning |
| --- | --- | --- | --- |
| `MISSING_SOURCE_TRACK` | 422 | no | `source_track` is missing or unknown, in the request or in an audio file |
| `MISSING_DOCLING_DOM` | 422 | no | The transcript has no usable `docling_document` |
| `EMPTY_TRANSCRIPT` | 422 | no | `transcription.full_text` is missing or blank |
| `INVALID_REQUEST` | 422 | no | The request is malformed |
| `UNAUTHORIZED` | 401 | no | The API key is missing or wrong |
| `ENVIRONMENT_NOT_ALLOWED` | 403 | no | This deployment does not serve that `env` |
| `NOT_FOUND` | 404 | no | Unknown route or trace |
| `PAYLOAD_TOO_LARGE` | 413 | no | The request body is too large |
| `INVALID_METADATA` | 422 | no | The metadata file is not usable |
| `IDENTITY_MISMATCH` | 422 | no | The input belongs to another trace or track, or the transcript to another document |
| `ARTIFACT_NOT_FOUND` | 404 | no | A needed file is not in storage |
| `ARTIFACT_TOO_LARGE` | 422 | no | A file, or its conversion result, is over the configured limit |
| `SOURCE_AMBIGUOUS` | 422 | no | Several files could be the original |
| `CONVERSION_FAILED` | 422 | no | docling could not convert any page |
| `ALREADY_PROCESSING` | 409 | yes | This trace is being processed now. Sending it again later runs it again |
| `SERVICE_BUSY` | 503 | yes | All slots are in use |
| `SHUTTING_DOWN` | 503 | yes | The service stopped while the request was running |
| `STORAGE_UNAVAILABLE` | 503 | yes | Storage did not answer |
| `DOCLING_UNAVAILABLE` | 503 | yes | docling-serve did not answer |
| `DOCLING_BAD_RESPONSE` | 502 | yes | docling-serve sent something unusable |
| `DOCLING_TIMEOUT` | 504 | yes | The conversion took too long |
| `STORAGE_DENIED` | 500 | no | Unify may not access the bucket. An operator must act |
| `DOCLING_REJECTED` | 500 | no | docling-serve refused the request. An operator must act |
| `INTERNAL_ERROR` | 500 | no | A defect in Unify |

## 3. Input

Every stage shares one bucket per environment. Paths are defined in `adapters/storage.py`.

| Prefix | Unify | Content |
| --- | --- | --- |
| `{trace_id}/00-source/` | reads | The original file |
| `{trace_id}/01-preprocessed/` | reads | `DocumentMetadata.json`, corrected page images |
| `{trace_id}/02-transcribed/` | reads | `TranscriptMetadata.json` |
| `{trace_id}/03-docling-dom/` | writes | `DoclingDOM.json` |

**Tolerance.** The real producers write less than the contracts say ([ADR-002](adr/adr-002-tolerate-the-real-producer.md)):

- The request decides `trace_id` and `source_track`. A different value in the metadata is an error.
- The request also decides `document_id`. Prepare-Doc makes up its own, so document metadata with another one is
  processed with a `DOCUMENT_ID_MISMATCH` warning. A transcript with another one is refused.
- Document metadata needs only `document_id`. Unknown fields are ignored, and null counts as absent.
- Both naming styles are read, for example `dqs.degradation_score` and `quality_assessment.degradation_score`.
- An unusable optional value takes its default: a score outside 0 to 1, an unknown tier or an unknown PDF type, for
  example, becomes null. A routing parameter that is dropped this way is named in a warning.
- Audio needs `source_track`, a `docling_document` with text, and `transcription.full_text`.

**File choice.** The original is converted in one request. A scan is converted from its corrected page images instead,
if every page has one. A hybrid PDF adds the images of its pages mapped as scanned. OCR is on wherever a page may lack
a text layer ([ADR-004](adr/adr-004-input-file-per-document-class.md)). With `DOCLING_PAGE_RANGE_SIZE` set, a PDF
original longer than that is converted one page range per request and the results are joined before anything else
happens to them; heading levels and paragraphs that cross a range can differ from a whole conversion
([configuration](../guides/configuration.md#long-pdfs)).

**Halted documents.** If Prepare-Doc reports `halted` or `failed`, for example for an encrypted PDF, Unify converts
nothing and writes a DOM with status `halted` and the reason. That DOM also replaces a complete one from an earlier
run; whether it should is an [open decision](PROJECT-PLAN.md#risks).

**Tier.** Only an explicit tier in the metadata counts. The tier asked for is recorded in `requested_tier`, the tier
that ran in `processing_tier`, and a difference between them has a `TIER_FALLBACK` warning. With `VLM_ENABLED`, PDFs and page
images of a document that asks for a VLM tier run through docling-serve's VLM pipeline (`vlm_assisted`). Office and HTML
files have none and run `standard`. If the VLM run fails, the standard one runs. If it loses pages or reads little, the
standard one runs too and supplies the pages it read better
([configuration](../guides/configuration.md#vlm-tier)). `vlm_validated` is not built.

## 4. Output

`DoclingDOM.json`, schema version 1.1.0, is defined in `contracts/output.py`
([ADR-003](adr/adr-003-doclingdom-schema.md)) and published in
[`docs/schemas`](https://github.com/ByronWilliamsCPA/Unify/tree/main/docs/schemas). It is the same for both tracks.

| Object | Holds |
| --- | --- |
| `DoclingDOM` | Schema version, ids, track, status, creation time, metadata, pages, warnings |
| `ProcessingMetadata` | Requested and actual tier, page count, source file, upstream quality, options sent, version |
| `PageDOM` | Number, status, size, elements, and scores for reading order, layout, OCR and text layer |
| `LayoutElement` | Id, type, text, box, reading order, parasitic flag and type, heading path, links, provenance, table grid or audio fields |

Rules for consumers:

- Null means "not measured". It does not mean bad, and it does not mean good.
- Page numbers and `reading_order` start at 1. `reading_order` restarts on each page.
- Boxes are PDF points from the top-left corner. Spreadsheets have no page size and no boxes, and are not checked
  against the producer's page count.
- In a hybrid document, a corrected page image is scaled to the size of the original page. In an image-only document the
  unit follows the file's resolution (72 dpi if the file states none), so Prepare-Doc should write the DPI into its
  images.
- A paragraph, list item or heading that docling split by formatting is one element. Its `docling_ref` can point to a
  group. A picture element holds the data of an office chart as Markdown and as a table grid. Its caption is a separate
  element.
- `processing_status` is `complete`, `partial` (at least one page was lost) or `halted`. A lost page has status `failed`.
- `is_parasitic` marks page furniture, hidden content and review comments. It is kept for provenance and should not go
  into chunks; `parasitic_type` says why. Speaker notes of presentations, and footnotes, are part of the document.
- Running headers and footers are detected heuristically. A margin line whose number changes without following the
  pages is kept (a restarting bare "1/2", a page word other than page, pg or p., a restarting number in a heading, a
  print time with seconds). Content can be flagged when its number follows the pages by chance, when digits are joined
  to letters (INV000123), when only a cited page differs ("see p. 4"), or when a short line repeats exactly. Chinese,
  Japanese or Thai lines longer than about 50 characters are never flagged by repetition.
- A margin line is also flagged when docling labelled the same line as a header or footer at the same place on a
  nearby page. A margin line that stands alike on a nearby page is never linked as the start or end of a paragraph.
- A word that a hyphen split at a page break stays on the page where it starts. The two parts of a text that docling
  had joined across pages are linked with `continues_from`.
- Documents only: `heading_path` lists the headings above an element (at most 8 and 400 characters; a longer heading is
  cut at 200), `continues_from` names the paragraph that a page break cut, and `linked_to` names the table or picture
  of a caption or note.
- `reading_order_confidence` is null where the order was not measured, which includes pages whose text lies mostly
  inside pictures. A low value also raises `LOW_READING_ORDER_CONFIDENCE`. On right-to-left pages, label and value
  rows are read column by column; such pages report a low value, as may a right-to-left page of two genuine columns of
  one-line items.
- A figure covering more than 80% of a page counts as background, so a lower-case label in it can be linked as a
  continuation.
- `TABLE_MAY_BE_TEXT_COLUMNS` marks a table that may be columns of text; it is kept.
- `warnings` has stable codes. `ROUTING_PARAM_NOT_APPLIED`, for example, names a setting that had no effect.
  `PAGE_TEXT_REDUCED` marks a page image used although it has less than half the text of the original page.
  `READING_ORDER_UNRELIABLE` marks text recovered from a false table that stands in columns.
- Ignore unknown fields, warning codes and parasitic types. Reject an unknown major version.

## 5. Configuration

Settings are read from environment variables with the prefix `FOUNDRY_UNIFY_`, or from a `.env` file. All of them, with
defaults, are in `core/config.py`. These matter most in a deployment:

| Setting | Default | Note |
| --- | --- | --- |
| `API_KEY` | none | Set it in every shared environment. Required with `gcs` |
| `ALLOW_UNAUTHENTICATED` | false | Start on `gcs` without a key |
| `ALLOWED_ENVIRONMENTS` | `dev,staging,prod` | Restrict it to the environment of the deployment |
| `STORAGE_BACKEND` | `gcs` | `local` for development, with `LOCAL_STORAGE_ROOT` |
| `GCS_BUCKET_TEMPLATE` | `rag-pipeline-{env}` | Must contain `{env}` if several environments are allowed |
| `DOCLING_SERVE_URL` | `http://localhost:5001` | http or https, without credentials |
| `DOCLING_API_KEY` | none | Sent as `X-Api-Key` when set |
| `DOCLING_TIMEOUT_SECONDS` | 300 | For one converted file or page range. No limit covers a whole document |
| `DOCLING_PAGE_RANGE_SIZE` | 0 | Pages per request for a longer PDF; 0 converts it whole |
| `MAX_CONCURRENT_DOCUMENTS` | 2 | More requests get 503 |
| `MAX_PARALLEL_PAGES` | 4 | Page images converted at once for one document |
| `DOCS_ENABLED` | true | Turn it off in production |
| `VLM_ENABLED` | false | Needs a docling-serve with VLM models |
| `VLM_PRESET` | none | docling-serve's default preset when unset |
| `METRICS_ENABLED` | false | `/metrics` has no key, so keep it off a public network |

The size limits start with `MAX_`. Their defaults are chosen to fit a 4 GiB container; the
[configuration guide](../guides/configuration.md#memory) has the sizes. Invalid settings stop the service at startup.

## 6. Security

All values from requests, from upstream JSON and from docling-serve are untrusted
([ADR-008](adr/adr-008-api-security.md)).

- **Access**: an API key for `/v1`, required to start on cloud storage, and an allow-list of environments.
- **Paths**: `trace_id` must match `[A-Za-z0-9][A-Za-z0-9._-]{0,127}`. `ArtifactPath` rejects unsafe names, and every
  backend gets its paths from it.
- **Outbound calls**: only to the configured docling-serve address and the storage backend. No address comes from input.
- **Size limits**: request body, metadata, source file and conversion result.
- **docling's JSON**: walked with checks for cycles, missing references and wrong types.
- **Responses**: fixed messages. Upstream text, addresses and paths go to the log only.
- **Logs**: ids and counts. No document text and no secrets.
- **Transport**: TLS belongs to the proxy or platform in front of the service.

## 7. Failure handling

| Situation | Result |
| --- | --- |
| Some pages fail in docling | DOM with status `partial`. The lost pages are marked `failed` |
| No page can be converted | `CONVERSION_FAILED`. Nothing is written |
| docling-serve is down or too slow | Limited retries, then a retryable error. Nothing is written |
| A file is not converted within its time limit | `DOCLING_TIMEOUT`, also when docling returns the pages it finished. For long documents raise `DOCLING_TIMEOUT_SECONDS`, or set `DOCLING_PAGE_RANGE_SIZE` for PDFs |
| Upload succeeds, but docling reports `failure` with HTTP 200 | Treated as a failure. The body is always checked |
| A routing setting has no equivalent, or cannot be read | Warning in the DOM. Processing continues |
| Low signal-to-noise ratio in a recording | `AUDIO_QUALITY_LOW` warning. Processing continues |
| Unify restarts during a job | The job is lost, and the earlier output stays. The caller must repeat the request |
| An attempt fails after an earlier success | The earlier output stays unchanged |
| docling-serve drops a page of a damaged PDF but reports success | Known gap: page numbers can shift, see the [risks](PROJECT-PLAN.md#risks) |
| docling-serve reports success for a page it could not read | Known gap: the page is written as `blank`, without a warning |

Liveness does not depend on other services, so an outage of docling-serve cannot restart Unify.

## 8. Testing

- **Fixtures before mocks.** `tests/fixtures/docling/real_*` were recorded from docling-serve 1.43.0. Files named
  `synthetic_*` were written by hand for cases that the sample lacks. Document fixtures come from Prepare-Doc's own
  classes, and audio fixtures from audio-processor's own code in a hand-made envelope.
- **Two seams.** Tests replace the storage and the converter, and patch nothing else.
- **Wire tests** check the exact field names sent to docling-serve, because a wrong name fails silently.
- **Contract tests** check every error code in the table and every documented shape of the producers' files.
- No test needs a network, a GPU or a cloud account. A check against a live docling-serve is manual; see the
  [last record](../development/live-run.md).
- A CI workflow builds the image, starts it on the local backend and asks its health routes.
- Coverage must be at least 80 percent. Ruff and BasedPyright (strict) must report no errors.

## 9. Differences from the design spec

| Spec | Here | Why |
| --- | --- | --- |
| `to_cli_args()` applied to docling | Parameters mapped to docling-serve options | [ADR-001](adr/adr-001-docling-serve-async-http.md) |
| Sync convert route, page by page | Task routes, whole file | [ADR-001](adr/adr-001-docling-serve-async-http.md), [ADR-004](adr/adr-004-input-file-per-document-class.md) |
| Identity required in the metadata | Identity from the request | [ADR-002](adr/adr-002-tolerate-the-real-producer.md) |
| Output without version, nulls or audio data | Versioned schema (now 1.1.0) with additions | [ADR-003](adr/adr-003-doclingdom-schema.md) |
| `docling-core` at runtime | Own tolerant parser | [ADR-005](adr/adr-005-ports-and-threads.md) |
| Stub classes for later phases | Added when a phase needs them | [ADR-005](adr/adr-005-ports-and-threads.md) |
| Three error codes | One table with retry advice | [ADR-007](adr/adr-007-error-codes.md) |
| No authentication | API key, required with cloud storage | [ADR-008](adr/adr-008-api-security.md) |
| KI-002 repair in B3, by confidence | Structure rule in B1, no confidence | [ADR-009](adr/adr-009-layout-error-signals.md) |
| Audio passed through as it is | Turns rebuilt from timing | [ADR-010](adr/adr-010-audio-mapping.md) |
| `/health` checks docling-serve and storage | Liveness and readiness are separate | [Plan](PROJECT-PLAN.md#smaller-corrections) |
| Settings without a prefix | `FOUNDRY_UNIFY_` prefix | The template already uses it |
