---
title: "Foundry Unify - Development Roadmap"
schema_type: planning
status: published
owner: core-maintainer
purpose: "The order of the phases, what each one unlocks, and what must be true before it starts."
tags:
  - planning
  - roadmap
component: Strategy
source: "Foundry Unify design spec, section 10, and the team handoff, section 12"
---

This page explains the order of the work. Tasks and acceptance criteria are in the [project plan](PROJECT-PLAN.md). There
are no dates, because the later phases depend on other teams.

## Order

```mermaid
flowchart LR
    B0["B0<br/>Foundation"] --> B1["B1<br/>Documents and audio"]
    B1 --> B2["B2<br/>Reading order, furniture"]
    B2 --> B3["B3<br/>Structure, links, specialists"]
    B1 --> B4["B4<br/>VLM tiers, production"]
```

| Phase | Status | Unlocks | Must be true before it starts |
| --- | --- | --- | --- |
| B0 | Done | Changes can be merged again | |
| B1 | Merged, one criterion open | Chunk can read real output for documents | B0 merged |
| B2 | Done | Chunk can trust the order and leave out page furniture | B1 merged |
| B3 | In progress | Multi-column pages, tables and captions are usable | B2 reading order; a decision on the first engine |
| B4 | In progress | Poor scans and handwriting; operation with metrics | B1 merged; docling-serve with VLM models |

B4 does not depend on B3. If poor scans matter more than tables, B4 can go first.

## Differences from the original phases

| Item | Originally | Now | Reason |
| --- | --- | --- | --- |
| Audio track | B1 and B2 | B1 | Needs no OCR, and the B1 checks already include it |
| KI-002, structure rule | B3 | B1 | Without it, multi-column text is lost |
| KI-002, geometry heuristic | B3 | B3, report-only first | Needs tuning on real pages |
| Watermark, stamp and signature flags | B2 or B3 | B2 | One flagging step for all types; detection is upstream |
| Accuracy targets | Gates for B2 to B4 | Evaluation backlog | No dataset |

The reasons are explained in [Improvements to the original plan](PROJECT-PLAN.md#improvements-to-the-original-plan).

## Releases

Versions follow [Semantic Versioning](https://semver.org/). The service is below 1.0.0 until Chunk has accepted the output
schema and one real document has passed through the whole pipeline. The version of the `DoclingDOM` schema is separate
from the version of the service.
