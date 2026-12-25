---
title: "Foundry Unify - Project Vision and Scope"
schema_type: planning
status: published
owner: core-maintainer
purpose: "What Unify is for, what it will not do, and how we will know that it works."
tags:
  - planning
  - scope
component: Strategy
source: "Foundry Unify design spec, sections 1 and 10, and the team handoff"
---

The approved
[design spec](https://github.com/williaby/image-preprocessing-detector/blob/main/docs/superpowers/specs/2026-05-05-foundry-unify-design.md)
is the authority on intent. This page records the scope this repository builds.

## 1. Problem

The Foundry pipeline accepts scans, digital documents and recordings. They arrive at Unify in two unrelated shapes: a
description of a document with its file, or a transcript. Chunk, the next stage, should not need to know the difference.
Someone has to run layout analysis and OCR where it is needed, and turn both inputs into one structure with a known order,
page numbers and honest quality signals.

## 2. What Unify does

- Reads `DocumentMetadata.json` (Prepare-Doc) or `TranscriptMetadata.json` (Prepare-Audio) from object storage.
- Sends documents to a remote docling-serve for layout analysis and OCR. Runs no OCR for audio.
- Repairs known layout errors, checks the reading order, and flags page furniture such as headers and footers.
- Writes one `DoclingDOM.json` for Chunk.

[Pipeline Level 0](../architecture/pipeline-level-0.md) shows the neighbours, and
[Level 1](../architecture/diagrams/level-1/index.md) shows the components.

**Who uses it**: the pipeline's orchestrator calls the API. Chunk reads the file. There are no human users.

## 3. Scope

| In scope | Out of scope | Who does it |
| --- | --- | --- |
| Orchestrating docling-serve, later specialist engines | Running OCR or layout models inside Unify | docling-serve |
| One output schema for both tracks | Choosing between texts from two engines (fusion) | Chunk |
| Flagging headers, footers, stamps and watermarks | Removing them from chunks | Chunk |
| Reporting quality signals, or null when there are none | Trust scores and hallucination risk | Chunk |
| Using corrected page images | Correcting images, assessing image quality | Prepare-Doc |
| Ordering a transcript by time | Transcription and speaker detection | Prepare-Audio |
| | Embedding, search and answers | Applications |

## 4. How we will know it works

Each measure can be checked in this repository. The [project plan](PROJECT-PLAN.md) has the full criteria per phase.

- A document and a transcript, each from a test fixture, become valid `DoclingDOM.json` files through the HTTP API.
- No setting from Prepare-Doc is dropped silently. It is applied, or the output says that it was not.
- No page is lost silently. A failed page is in the output and marked.
- No score is invented. A value that was not measured is null.
- A failed attempt never replaces a good result.
- Every failure has a code that tells the caller whether a retry can help.

Accuracy targets (layout, tables, word errors) are not measures of this project yet. They need a labelled dataset that
does not exist, and most of them describe docling's models.

## 5. Constraints and assumptions

- docling-serve is a separate service. Its version and models are chosen by the deployment.
- One bucket per environment, one trace per document, and the path layout of Pipeline Level 0.
- One replica of Unify, because running jobs are tracked in memory.
- The producers do not write everything the contracts describe. The
  [plan](PROJECT-PLAN.md#1-the-upstream-services-do-not-write-what-the-contracts-say) lists the gaps.
- Assumed, not confirmed: Ingest leaves the original file in `00-source/`, and the orchestrator sends the ids.
