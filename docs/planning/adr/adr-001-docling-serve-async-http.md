---
title: "ADR-001: Convert documents through docling-serve's async HTTP API"
schema_type: planning
status: published
owner: core-maintainer
purpose: "Record why Unify calls docling-serve over HTTP and why it uses the task routes."
tags:
  - adr
  - architecture
  - decisions
component: Development-Tools
source: "Foundry Unify design spec, sections 3, 4 and 7"
---

- **Status**: Accepted
- **Date**: 2026-12-25

## Context

The spec puts layout analysis and OCR in docling-serve, a separate service, and points to an existing HTTP client as a
starting point. We compared that client with docling-serve 1.43.0, the newest release at the time. Three facts matter:

- **The names differ.** The client sends `file`, `output_format`, `ocr` and `tables`. The server expects `files`,
  `to_formats`, `do_ocr` and `do_table_structure`. A wrong upload field gives a 422. A wrong option is ignored without
  an error, and the default output is Markdown, so the JSON document comes back null with HTTP 200.
- **The sync route gives up after 120 seconds.** `POST /v1/convert/file` answers 504 after `max_sync_wait` (default
  120 s), but the job keeps running. A longer client timeout does not help, and a retry starts a second job.
- **HTTP 200 does not mean success.** A corrupt file returns 200 with `status: "failure"`.

The spec also asks for `DoclingRoutingParams.to_cli_args()` to be applied. That method builds flags for the `docling`
command line. An HTTP API does not take flags.

## Decision

- Call docling-serve over HTTP. Do not install docling in Unify.
- Use the task routes: submit to `/v1/convert/file/async`, poll `/v1/status/poll/{task_id}`, then fetch
  `/v1/result/{task_id}`. Unify enforces its own deadline for the whole conversion.
- Send exactly one file per request. Two files return a ZIP archive.
- Map each routing parameter to a docling-serve option. A parameter with no equivalent (`psm`, `page_batch_size`,
  `pipeline=legacy`) produces a `ROUTING_PARAM_NOT_APPLIED` warning in the output. It never fails the document.
- Read `status` and `errors` in the result body before using the content.
- Retry only transient failures, and never assume that a timed-out submit did not start a job.

## Alternatives considered

- **Run docling inside Unify.** It would remove the network hop. It would also put several gigabytes of models and
  libraries in the image and tie every Unify release to a docling release.
- **Use the sync route.** It is simpler, but any document that needs more than two minutes fails every time.
- **Copy the existing client.** It cannot get a JSON document from this server version.

## Consequences

- Unify stays small, and docling-serve can be upgraded or scaled alone.
- Unify depends on field names it does not own. Tests assert the encoded request body and replay recorded responses.
  The recordings come from 1.43.0. Other versions are untested.
- The reference compose files use the `:latest` image, so the deployed version is unknown. It should be pinned. See the
  [open questions](../PROJECT-PLAN.md#open-questions-for-owners-of-other-repos).
- Tasks live in docling-serve's memory with its default engine. If it restarts, the conversion is lost and the caller
  must retry.
