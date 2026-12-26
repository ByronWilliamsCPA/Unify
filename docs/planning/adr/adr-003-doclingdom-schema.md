---
title: "ADR-003: DoclingDOM schema 1.0.0, and null means not measured"
schema_type: planning
status: published
owner: core-maintainer
purpose: "Record the shape of the output artifact, how it is versioned, and how missing scores are shown."
tags:
  - adr
  - architecture
  - decisions
component: Development-Tools
source: "Foundry Unify design spec, section 5.3"
---

- **Status**: Accepted
- **Date**: 2026-12-25

## Context

`DoclingDOM.json` is the only artifact Chunk reads from Unify. The spec defines its base shape in section 5.3. That
shape has gaps:

- It has no version, so Chunk cannot detect a breaking change.
- It has no place for speaker and timing data. The Chunk contract says applications must reject an audio chunk without
  `audio_fields`.
- It requires a bounding box on every element. Audio has none.
- It requires a confidence for reading order. docling-serve reports scores per page and per document only. It has no
  score for a single element or table.

The Chunk contract already says that null means "not scored", and that a default such as 1.0 must not be written.

## Decision

- Keep the spec's shape and names. Add fields; do not rename or remove any.
- Write `schema_version`, starting at `1.0.0`. An optional addition bumps the minor version. A removal, a rename or a
  change of type or meaning bumps the major version. Consumers ignore unknown fields and reject an unknown major.
- **Null means "not measured".** Unify never invents a score.
- Boxes are PDF points from the top-left corner of the page. A box is null when no position is known. docling mixes two
  origins in one document, so each box is converted by its own origin field.
- Page numbers start at 1. A page that failed stays in the list with status `failed`, so later page numbers stay right.
- Audio uses one page and an optional `audio_fields` object on each element.
- Conditions that do not stop processing go to a `warnings` list with stable codes.

The definition is `contracts/output.py`. The models reject unknown fields on construction, so a typo fails a test.

## Alternatives considered

- **Pass docling's own JSON through.** Chunk would then depend on docling's schema, and audio would not fit.
- **Follow section 5.3 exactly.** Chunk could not build valid audio chunks, and scores would have to be made up.
- **Use 1.0 or 0.0 as a default score.** Both are statements about quality that nobody checked.

## Consequences

- Chunk must handle null in every score and in `bbox`.
- Chunk has not reviewed the additions yet. If it asks for a change before it goes live, 1.0.0 can still be corrected.
- B2 and B3 add fields (heading path, links, parasitic type) as version 1.1.0.
- The published JSON Schema leaves unknown fields allowed and warning codes and parasitic types open, so that a reader
  which validates against it takes the next minor version.
