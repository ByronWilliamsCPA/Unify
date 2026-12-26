---
title: "ADR-009: Detect false tables and pictures by structure, not by confidence"
schema_type: planning
status: published
owner: core-maintainer
purpose: "Record which signals Unify uses to repair known docling layout errors, and in which phase."
tags:
  - adr
  - architecture
  - decisions
component: Development-Tools
source: "Foundry Unify design spec, sections 6.5 and 11; KI-002, KI-003 and KI-008"
---

- **Status**: Accepted
- **Date**: 2026-12-25

## Context

docling's layout models sometimes read multi-column text as a table (KI-002) and dense text as a picture (KI-003). A
false table also takes its text out of the reading order (KI-008). The spec plans the repairs for B3. For tables it
proposes to demote a **low-confidence** table that has **no rows or columns**. Neither test works on real responses:

- **There is no table confidence.** docling-serve 1.43.0 reports scores per page. An element carries only its page and
  position. The page-level `table_score` exists in the schema, but no code assigns it, and it was null in every
  recorded response.
- **A false table arrives as 1 x 1, not as 0 x 0.** When docling finds no grid, it returns one empty cell that points to
  a group holding the swallowed text.
- **0 x 0 is not proof of a false table.** A page image with a genuine table, converted with OCR off, came back as 0 x 0.

## Decision

- **Structure gate, in B1.** A table with a single empty cell that refers to another item is not a table. What it refers
  to is put back on the page. Only this shape triggers the gate.
- **Geometry gate, in B3.** Real grids filled with running prose need a heuristic: prose flow from cell to cell, words
  per cell, column width and share of numbers. It starts in a report-only mode, which adds a warning and changes
  nothing. A wrong demotion destroys a real table, while a missed one is no worse than today.
- **Picture gate, in B3.** Where docling already found dense text inside a picture, that text is promoted. A picture
  without any text is left alone and can be marked for review.
- Confidence is not used by any gate.

## Alternatives considered

- **Keep both repairs in B3.** The structure gate is a fixed rule with no tuning, and without it multi-column pages lose
  text in B1.
- **Use the page score as a stand-in for table confidence.** One number for the page cannot say which table is wrong.
- **Demote every small table.** It would destroy glossaries and simple forms.

## Consequences

- KI-002 is only partly fixed in B1. False tables with a real grid remain until B3.
- Text put back from a false table keeps docling's order, which can interleave columns. B1 does not reorder it, because
  the same shape also holds label and value pairs. It adds a `READING_ORDER_UNRELIABLE` warning instead. B2 keeps that
  decision. It tried reordering such text from the geometry when every piece looked like a paragraph, and review showed
  values parted from their labels on wide pages and text moving from one false table into the next. Reordering waits
  for a way to tell paragraphs from cells.
- KI-003 cases that exist only as pixels need a vision model. They stay open until B4 at the earliest.
- The B3 thresholds come from hand-made examples. They must be checked on the ten KI-002 pages before the geometry gate
  is allowed to change output.
