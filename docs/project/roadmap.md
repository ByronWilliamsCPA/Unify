---
title: "Roadmap"
schema_type: common
status: published
owner: core-maintainer
purpose: "Development roadmap for Foundry Unify."
tags:
  - project
  - roadmap
---

Unify turns documents and transcripts into one `DoclingDOM.json` for the next stage of the Foundry pipeline. It is built
in phases.

| Phase | What it adds | Status |
| --- | --- | --- |
| B0 | Repaired dependencies and required checks | Done |
| B1 | Documents through docling-serve and transcripts without OCR, behind one HTTP API | Released in 0.3.0 |
| B2 | Checked reading order with a confidence score; headers, footers and stamps flagged | Done in 0.4.0 |
| B3 | Repaired tables and pictures, linked captions and footnotes, specialist engines | Partly done: no specialist engines |
| B4 | VLM processing for difficult documents, metrics, production limits | Partly done: `vlm_assisted` and page ranges for long PDFs (both off by default), and metrics |

There are no dates. Some phases wait for the services before and after Unify.

- [Project plan](../planning/PROJECT-PLAN.md): tasks, acceptance criteria, risks and open questions
- [Development roadmap](../planning/roadmap.md): why the phases are in this order
- [Changelog](changelog.md): what has been released

Want to help? Start with the [contributing guide](../development/contributing.md).
