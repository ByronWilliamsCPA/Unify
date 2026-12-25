---
title: "Architecture Decision Records"
schema_type: planning
status: published
owner: core-maintainer
purpose: "Index of architecture decisions, and how to add one."
tags:
  - adr
  - architecture
  - decisions
component: Context
source: "Project initialization"
---

An Architecture Decision Record (ADR) explains one choice: what we decided, what else we considered, and what it costs
us. This is the only ADR directory in the repository.

| ADR | Decision | Status | Date |
| --- | --- | --- | --- |
| [001](adr-001-docling-serve-async-http.md) | Convert documents through docling-serve's async HTTP API | Accepted | 2026-12-25 |
| [002](adr-002-tolerate-the-real-producer.md) | Accept what the producers really write; the request decides identity | Accepted | 2026-12-25 |
| [003](adr-003-doclingdom-schema.md) | DoclingDOM schema 1.0.0; null means not measured | Accepted | 2026-12-25 |
| [004](adr-004-input-file-per-document-class.md) | Convert the original file, except for scanned pages with a corrected image | Accepted | 2026-12-25 |
| [005](adr-005-ports-and-threads.md) | Ports and adapters, synchronous code, no docling-core at runtime | Accepted | 2026-12-25 |
| [006](adr-006-jobs-and-idempotency.md) | In-process job registry and idempotent output | Accepted | 2026-12-25 |
| [007](adr-007-error-codes.md) | One table of error codes, statuses and retry advice | Accepted | 2026-12-25 |
| [008](adr-008-api-security.md) | API key, strict identifiers, no SSRF or rate-limit middleware | Accepted | 2026-12-25 |
| [009](adr-009-layout-error-signals.md) | Detect false tables and pictures by structure, not by confidence | Accepted | 2026-12-25 |
| [010](adr-010-audio-mapping.md) | Rebuild speaker turns from timing on the audio track | Accepted | 2026-12-25 |

## Add a decision

Write one when a choice would be expensive to reverse, affects another team, or will be questioned later.

1. Copy the newest ADR to `adr-NNN-short-title.md`, using the next number.
2. Keep the sections Context, Decision, Alternatives considered and Consequences. One page is enough.
3. Set the status to Proposed. Change it to Accepted when the pull request is approved.
4. Add a row to the table above and an entry to `nav` in `mkdocs.yml`.

Do not rewrite an accepted decision. Write a new ADR, set the old one to "Superseded by ADR-NNN", and link both ways. A
decision that no longer applies and has no replacement gets the status Deprecated and one sentence that says why.
