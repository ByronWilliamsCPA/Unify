---
title: "Usage"
schema_type: common
status: published
owner: core-maintainer
purpose: "Usage guide for Foundry Unify."
tags:
  - guide
  - usage
---

Unify is an HTTP service. A caller, normally the pipeline orchestrator, asks it to process one trace once
Prepare-Doc or Prepare-Audio has written its output.

## Run it

```bash
git clone https://github.com/ByronWilliamsCPA/Unify
cd Unify
docker compose up -d --build
curl http://127.0.0.1:8000/health/ready
```

This setup uses local storage and needs no key. On Google Cloud Storage, set `FOUNDRY_UNIFY_API_KEY`: without it the
service does not start. See the [configuration guide](configuration.md#api).

## Process a trace

```bash
curl -X POST http://127.0.0.1:8000/v1/process \
  -H 'Content-Type: application/json' \
  -H "X-API-Key: $FOUNDRY_UNIFY_API_KEY" \
  -d '{"trace_id": "trace-001", "document_id": "doc_001", "source_track": "document", "env": "dev"}'
```

`source_track` is `document` or `audio`. `env` defaults to `dev`. The call returns when the DoclingDOM has been
written, which can take minutes for a long document.

`processing_status` is one of:

| Value | Meaning |
|-------|---------|
| `complete` | Every page was converted or is blank. |
| `partial` | Some pages failed. They are listed with `status: failed` and a warning. |
| `halted` | Prepare-Doc could not open the document. The DOM has no pages. |

A request that fails writes nothing, so an earlier good result stays in place.

## Read the output

The format is published as
[JSON Schema](https://github.com/ByronWilliamsCPA/Unify/blob/main/docs/schemas/doclingdom.schema.json), with an
example for each track beside it. A consumer should:

- leave out elements with `is_parasitic: true`; `parasitic_type` says why,
- treat a page with a low `reading_order_confidence` with care, and do not read null as a high one: it means the order
  was not measured, for example because most of the page's text lies inside pictures,
- use `heading_path` for context, `continues_from` to join a paragraph cut by a page break, and `linked_to` to
  keep a caption with its table or picture. The three are filled for documents; a transcript's context is in
  `audio_fields`,
- accept unknown fields, warning codes and parasitic types, which a later minor version may add.

## Ask for the status

```bash
curl -H "X-API-Key: $FOUNDRY_UNIFY_API_KEY" 'http://127.0.0.1:8000/v1/status/trace-001?env=dev'
```

Pass the same `env` as in the request: it defaults to `dev`. `status` is `processing`, `completed` or `failed`.
`completed` only means that a DoclingDOM exists. It may be `partial` or `halted`, so read its `processing_status` before
you treat the document as done. The status response does not carry that field.

## Handle errors

Every error body is `{error_code, trace_id, message, retryable, correlation_id}`.

| Situation | What to do |
|-----------|------------|
| `retryable` is `true` | Wait for `Retry-After` and send the same request. |
| 409 `ALREADY_PROCESSING` | The first request is still running. Ask the status route, or wait for `Retry-After`. A request sent after the first one finished processes the document again. |
| 503 `SHUTTING_DOWN` | The service stopped while the request was running. Send it again. |
| 4xx otherwise | Fix the input. `error_code` names the problem. |
| 500 | An operator must look. Quote `correlation_id`. |

Send `X-Correlation-ID` to have your own id in the logs and the response.
