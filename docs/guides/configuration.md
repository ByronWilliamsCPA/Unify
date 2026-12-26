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
| `FOUNDRY_UNIFY_VLM_ENABLED` | `false` | Use the VLM pipeline for PDF and image files that ask for a VLM tier; other formats run `standard`. See [VLM tier](#vlm-tier). |
| `FOUNDRY_UNIFY_VLM_PRESET` | unset | VLM model preset. If unset, Unify asks for `default`, which is docling-serve's `DOCLING_SERVE_DEFAULT_VLM_PRESET`. |

docling-serve is told to stop after 90% of the time left for a file. A file it cannot finish in that fails with
`DOCLING_TIMEOUT` and nothing is written, so that pages cut off by the limit never replace a complete result. Raise
`FOUNDRY_UNIFY_DOCLING_TIMEOUT_SECONDS` for long documents: retrying alone does not help them.

The limit applies to each converted file, and none applies to a whole document. A PDF is one file, so a long one needs a
higher value. A scan converted from page images is one file per page: each page gets the full limit, and the request can
take many times longer. Set the caller's HTTP timeout with that in mind.

An upload gets at most `FOUNDRY_UNIFY_DOCLING_MAX_ATTEMPTS` tries, because it may start a conversion. Status and
result requests change nothing, so while docling-serve is unreachable or busy they are repeated for up to 60 s,
which covers a restart.

The client ignores proxy environment variables, so that documents cannot be rerouted through a proxy by accident.
Unify is tested against docling-serve 1.43.0. Pin the version you deploy.

The stock image ships a limited set of Tesseract language packs. For Arabic, Persian, Urdu or Hebrew documents,
add the `ara`, `fas`, `urd` and `heb` packs to the docling-serve image.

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
pipeline read it; any other value, including none, says the standard pipeline did. A `TIER_FALLBACK` warning names the
pages taken from the standard run, or only counts them when they are scattered; when no page with content is left from
the VLM run, it says that the standard tier ran. The reported tier is `vlm_assisted` while any page with content comes
from the VLM run, and `standard` otherwise. Text that docling joined across pages and Unify could not divide stays on
its first page, so it can appear twice when those two pages come from different pipelines.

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
