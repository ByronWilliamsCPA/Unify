---
title: "Level 1: Unify Architecture"
schema_type: common
status: published
owner: core-maintainer
purpose: "Planned component layers, inputs, output, phase plan, and build status for Unify."
tags:
  - architecture
  - overview
---

Unify is stage 3 of the [Foundry pipeline](../../pipeline-level-0.md). The design below comes from the approved
[Foundry Unify design spec](https://github.com/williaby/image-preprocessing-detector/blob/main/docs/superpowers/specs/2026-05-05-foundry-unify-design.md).
The status table at the end says which parts are built.

## Role

Unify receives one of two inputs and always produces one output shape:

| Direction | Artifact | Source or consumer |
| --- | --- | --- |
| Input, document track | `DocumentMetadata.json`, the original file and any corrected page images | Prepare-Doc (`00-source/`, `01-preprocessed/`) |
| Input, audio track | `TranscriptMetadata.json` (carries a pre-assembled `docling_document`) | Prepare-Audio (`02-transcribed/`) |
| Output | `DoclingDOM.json` | Chunk (`03-docling-dom/`) |

The document track runs OCR through docling-serve. The audio track skips OCR and normalizes the transcript to the
same DOM, so Chunk never needs to know which track produced it.

## Components

```mermaid
flowchart TB
    subgraph api["api"]
        P["POST /v1/process<br/>GET /health<br/>GET /v1/status/trace_id"]
    end
    subgraph routing["routing (Protocols)"]
        TR["TierRouter"]
        SD["SpecialistDispatcher"]
    end
    subgraph processing["processing (Protocols)"]
        DA["DomAssembler"]
        AN["AudioNormalizer"]
        MH["MitigationHook list"]
    end
    subgraph adapters["adapters"]
        OCR["OCR interface"]
        DS["docling-serve client"]
        ST["Storage interface"]
    end
    subgraph contracts["contracts"]
        CD["DocumentMetadata"]
        CA["TranscriptMetadata"]
        CO["DoclingDOM"]
    end
    IN1["DocumentMetadata.json<br/>corrected pages"]
    IN2["TranscriptMetadata.json"]
    OUT["03-docling-dom/<br/>DoclingDOM.json"]

    IN1 --> ST
    IN2 --> ST
    P --> TR
    P --> AN
    TR --> OCR
    OCR --> DS
    SD --> OCR
    OCR --> DA
    MH --> DA
    DA --> ST
    AN --> ST
    ST --> OUT
    contracts -.-> processing
    contracts -.-> adapters
```

The OCR interface is how the document track reaches docling-serve; the spec's concrete adapters are a docling-serve
HTTP client and a Google Cloud Storage adapter. In the spec, `contracts` is the only layer that changes when upstream
schemas change, `adapters` hold all I/O, `api` delegates immediately, and all interfaces are Python `Protocol`
classes injected with FastAPI `Depends()`. The code has `Protocol` classes for storage and conversion, and the
application's lifespan hands the service to the routes.

## Request flow

1. `POST /v1/process` receives `trace_id`, `document_id`, `source_track`, and `env`.
2. The storage adapter downloads the metadata file. A missing `source_track` is a hard error
   (`MISSING_SOURCE_TRACK`).
3. Document track: the tier is picked, and the original file is converted in one request with the routing parameters
   of `DocumentMetadata`. A scan is converted from its corrected page images instead, if every page has one, and a
   hybrid PDF adds the images of its scanned pages. The parser repairs known layout errors, layout analysis orders and
   flags the elements, and the assembler builds the DOM.
4. Audio track: the audio normalizer converts the transcript to a DOM with no OCR. A missing `docling_document` is a
   hard error (`MISSING_DOCLING_DOM`).
5. The storage adapter writes `DoclingDOM.json` to `03-docling-dom/` and the API returns the output path.

## Phase plan

This table is from the spec. The [project plan](../../../planning/PROJECT-PLAN.md) has the phases as they are
being built.

| Phase | Scope |
| --- | --- |
| B1 | Package skeleton with stubs behind every interface, docling-serve client, storage adapter, `POST /v1/process` |
| B2 | Audio normalization, graph-based reading order with confidence, parasitic content (headers, footers) flagging |
| B3 | Specialist OCR engines (tables, formulas, handwriting, code), KI-002 and KI-003 mitigations enabled |
| B4 | VLM tiers (`vlm_assisted`, `vlm_validated`) and VLM validation in the tier router |

B1 is done when the five integration checks in the spec pass (born-digital PDF to DOM, routing parameters applied,
audio passthrough, and the two error codes).

## Build status

Verified against `src/foundry_unify/` in this repository.

| Item | Status |
| --- | --- |
| `contracts/` models, storage adapters (GCS and local), docling-serve client | Built (B1) |
| Source selection, routing parameters, DOM assembly, audio normalizer | Built (B1) |
| `POST /v1/process`, `GET /v1/status/{trace_id}`, health routes, app factory | Built (B1) |
| Tier selection | `standard`, or `vlm_assisted` when enabled; other requests fall back with a warning |
| Geometric reading order, furniture detection, heading paths, caption links (B2) | Built |
| `vlm_assisted` with fallback, metrics (B4) | Built, off by default |
| Known-error handling: false tables (KI-002) and text inside pictures (KI-003) | Built, in the parser and layout passes, not as hooks |
| Specialist OCR and its dispatcher, `vlm_validated` (B3, B4) | Specified, not built |

The package has `api/`, `contracts/`, `adapters/`, `routing/`, `processing/`, `service.py` and `app.py`.
Wire-level contracts are in `docs/development/RAG Pipeline/` in
[image-preprocessing-detector](https://github.com/williaby/image-preprocessing-detector).
