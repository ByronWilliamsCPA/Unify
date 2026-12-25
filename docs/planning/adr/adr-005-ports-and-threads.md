---
title: "ADR-005: Ports and adapters, synchronous code, no docling-core at runtime"
schema_type: planning
status: published
owner: core-maintainer
purpose: "Record how the code is layered, how it runs concurrently, and why it parses docling JSON itself."
tags:
  - adr
  - architecture
  - decisions
component: Development-Tools
source: "Foundry Unify design spec, sections 3, 4, 6 and 8"
---

- **Status**: Accepted
- **Date**: 2026-12-25

## Context

The spec asks for layers behind `Protocol` classes, injected into the API. It also lists `docling-core` as a runtime
dependency. Two things had to be settled: how blocking work runs in an async web framework, and who parses docling's
JSON.

An earlier B1 branch made blocking storage and HTTP calls inside `async` handlers. A liveness request then took two
seconds while a two-second conversion ran. With conversions that last minutes, an orchestrator would restart the
container in the middle of a document.

`docling-core` refuses a document whose schema version is newer than the installed library. A docling-serve upgrade
could then stop the pipeline.

## Decision

- **Two ports.** `ArtifactStore` for storage and `DocumentConverter` for docling-serve. Each is a `Protocol`. Adapters
  hold all I/O. Contracts, routing and processing do none.
- **Two storage adapters**, Google Cloud Storage and a local directory, so the service runs without a cloud account.
- **Synchronous code.** Ports are synchronous and thread safe. The API runs a document in a worker thread, so health
  checks stay responsive.
- **Small tolerant models for docling's response.** `contracts/docling.py` types the envelope. The document inside stays
  a plain mapping, and Unify's own parser walks it. The walk must survive cycles, missing references and unknown labels.
- **Protocols only where there are two implementations or an I/O boundary.** The spec's stub classes for later phases
  are not created until a phase needs them.

## Alternatives considered

- **Async throughout.** The Google Cloud Storage client is synchronous, so its calls would need threads anyway.
- **A job queue with separate workers.** It is the right answer for several replicas or long backlogs. It adds a broker
  that nothing else needs yet.
- **Parse with `docling-core`.** It offers a complete model, but it couples our upgrades to the server's.

## Consequences

- Tests replace the two ports with in-memory versions and patch nothing inside the service.
- Each running document holds one thread. `max_concurrent_documents` limits how many run at once.
- Unify must follow changes in the parts of docling's JSON that it reads. Recorded responses guard this for 1.43.0.
