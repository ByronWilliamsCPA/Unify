---
title: "ADR-007: One table of error codes, statuses and retry advice"
schema_type: planning
status: published
owner: core-maintainer
purpose: "Record how failures are reported to callers and what callers may rely on."
tags:
  - adr
  - api
  - decisions
component: Development-Tools
source: "Foundry Unify design spec, section 7"
---

- **Status**: Accepted
- **Date**: 2026-12-25

## Context

The contracts define three error codes: `MISSING_SOURCE_TRACK`, `MISSING_DOCLING_DOM` and `EMPTY_TRANSCRIPT`. They cover
bad input only. A workflow that calls Unify also has to know whether a retry can help, and an operator has to know who
must act. Neither is answered by a bare 500 or by a message text.

Error text is also a leak. docling-serve and the storage library put internal addresses and paths in their messages.

## Decision

- Every failure has one code from the `ErrorCode` enum. One table in `core/errors.py` maps the code to an HTTP status
  and a `retryable` flag. The full list is in the [technical specification](../tech-spec.md#error-codes).
- The codes fall into three groups: the caller must change something (4xx), try again later (502, 503 or 504), and an
  operator must fix the deployment (500). One 4xx code belongs to the second group: 409 `ALREADY_PROCESSING` is
  `retryable`, because the same request succeeds once the running job has ended.
- The response body keeps the spec's fields: `error_code`, `trace_id` and `message`. It adds `retryable`.
- Validation errors from the web framework use the same body. Otherwise a missing `source_track` would return the
  framework's own format, and `MISSING_SOURCE_TRACK` would never be seen.
- Messages are fixed sentences. Details such as upstream text, URLs and paths go to the log, not to the response.

## Alternatives considered

- **HTTP status codes only.** 422 covers nine different causes with different owners.
- **The `application/problem+json` format.** It is a good standard, but the spec already defines a body and other teams
  have read it.

## Consequences

- Callers can automate on `error_code` and `retryable`, and must not parse `message`.
- Adding a code is compatible. Changing the meaning or the status of a code is a breaking API change.
- Finding the cause of a failure needs the logs. The correlation id links the two.
