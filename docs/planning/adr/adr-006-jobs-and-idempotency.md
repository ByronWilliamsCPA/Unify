---
title: "ADR-006: In-process job registry and idempotent output"
schema_type: planning
status: published
owner: core-maintainer
purpose: "Record how Unify handles repeated, concurrent and failed requests."
tags:
  - adr
  - architecture
  - decisions
component: Development-Tools
source: "Foundry Unify design spec, section 7"
---

- **Status**: Accepted
- **Date**: 2026-12-25

## Context

The spec has a synchronous `POST /v1/process` and a `GET /v1/status/{trace_id}`. It does not say where the status is
kept, what a second request for the same trace does, or what happens to an existing result when a new attempt fails.
Orchestrators repeat requests after a timeout, so these cases will occur.

## Decision

- **One output per trace.** The path is fixed: `{trace_id}/03-docling-dom/DoclingDOM.json`. A successful run replaces
  the earlier file in one atomic write.
- **A failed attempt writes nothing.** A good result from an earlier run stays in place. A document that Prepare-Doc
  halted, for example because it is encrypted, is a result and not a failure: Unify writes a DOM with status `halted`.
- **Status comes from two places.** A registry in memory knows the running and recently failed traces. The presence of
  the output file shows finished work, and it survives a restart.
- **A second request for a running trace gets 409** (`ALREADY_PROCESSING`), marked as retryable. Two jobs would race
  for one file.
- **A request beyond the limit gets 503** (`SERVICE_BUSY`), marked as retryable. Unify does not queue. The caller already
  has a retry policy, and a hidden queue would hold connections open.

## Alternatives considered

- **Return 202 and let the caller poll.** It suits long jobs better, but it changes the spec's response contract, and a
  restart would lose accepted work without a durable queue. It is worth another look when a real orchestrator exists.
- **Keep job state in Redis or a database.** It is needed for more than one replica. Today there is one.
- **Return the existing result for a repeated trace.** A re-run is often deliberate, for example after an upgrade.

## Consequences

- **Unify must run as one process with one replica.** Two replicas would not see each other's running jobs. The last
  successful write would win.
- After a restart the reason for an earlier failure is gone. The status is then "not found" unless an output exists.
- The caller must accept a response that takes minutes, and must handle 409 and 503.
- No time limit covers a whole document. `docling_timeout_seconds` limits each converted file, so a scan converted from
  page images can run for many times that. A limit for the whole document would discard the pages already converted and
  fail the same way on every retry. The remedy for long documents is the 202 design above.
- `completed` from the status route means that a DOM exists. Whether it is partial or halted is in the DOM.
