---
title: "ADR-002: Accept what the producers really write"
schema_type: planning
status: published
owner: core-maintainer
purpose: "Record which input fields Unify requires and which source it trusts for identity."
tags:
  - adr
  - architecture
  - decisions
component: Development-Tools
source: "Foundry Unify design spec, sections 5.1, 5.2 and 7"
---

- **Status**: Accepted
- **Date**: 2026-12-25

## Context

The spec was written against prose contracts. The producers do not follow them yet:

- Prepare-Doc's `DocumentMetadata` class has no `trace_id`, `source_track`, `processing_recommendation` or
  `processing_status`. None of these names occurs anywhere under its `src/` (checked at commit `eba4da1`).
- Its published JSON schemas do not match the class or each other, so real output fails validation against both.
- `dqs.degradation_score` has two opposite meanings. The class and the router read 0 as pristine. The calculator that
  fills it returns 1 for pristine. A clean document is therefore routed to the VLM pipeline.
- Prepare-Audio does not write `TranscriptMetadata.json` at all (checked at commit `8f3958c`).
- Ingest assigns `document_id`, but no Prepare-Doc path keeps it. It writes an id of its own.

An input model that follows the contract strictly would reject every document that exists today.

## Decision

- **The request is the authority on identity.** `trace_id` and `source_track` come from `POST /v1/process`. If the
  metadata also carries one of them and it differs, the request fails with `IDENTITY_MISMATCH`.
- `document_id` comes from the request too. Document metadata with another id is processed, with a
  `DOCUMENT_ID_MISMATCH` warning, because `trace_id` already selects the folder. A transcript with another id is still
  an `IDENTITY_MISMATCH`.
- `MISSING_SOURCE_TRACK` is returned when the request has no usable `source_track`, or when an audio file lacks it, as
  the audio contract demands. Document metadata without it is accepted.
- `DocumentMetadata.document_id` is the only required document field. Unknown fields are ignored. Null means absent.
- An optional value that nobody can interpret safely takes its default, usually null. It does not fail the document.
  The identity fields, `processing_status` and lists longer than any real document's are the exceptions, because a
  default there would skip a check.
- **Never route on `degradation_score`.** It is copied to the output for inspection. Only an explicit tier from the
  producer counts. `docling_params.pipeline` is not consulted for the tier, because the inverted score drives it.
- Audio input is checked for the three fields that have error codes in the contract. Everything else is optional.

## Alternatives considered

- **Validate against the published contract.** It is the clean design, but nothing would pass.
- **Wait for the producers.** Unify would stay blocked on two other teams. The output side can be built and tested now.
- **Guess the meaning of `degradation_score` from other fields.** A wrong guess silently sends good documents to the
  slowest path.

## Consequences

- Unify can run on today's Prepare-Doc output, as long as a readable file is in `00-source/` ([ADR-004](adr-004-input-file-per-document-class.md)).
- The caller must send the correct `trace_id`. It selects the folder, and Unify can detect a wrong one only when the
  input carries it.
- A producer regression can hide behind the tolerance. The output's warnings are the place to look for it.
- When the producers adopt the contract, no change is needed here. Stricter checks can then be added.
