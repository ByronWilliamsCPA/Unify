---
title: "Overview"
schema_type: common
status: published
owner: core-maintainer
purpose: "Overview of Foundry Unify features and capabilities."
tags:
  - guide
  - overview
---

OCR orchestration and layout analysis service for the Foundry RAG pipeline

## Key Features

- One output shape for scanned, born-digital and spoken sources
- Page status and warnings, so a lost page is visible downstream
- A reading-order check, with a confidence for pages whose elements have positions
- Headers, footers and page numbers flagged; headings and page breaks recorded
- Google Cloud Storage and local directory backends
- API key, required with cloud storage, and an allow-list of environments

Specialist engines and the `vlm_validated` tier are planned, not built. See the [project plan](../planning/PROJECT-PLAN.md).

## Getting Started

1. **Installation**: See the [Configuration Guide](configuration.md)
2. **Usage**: Check the [Usage Guide](usage.md)
3. **API**: Browse the [API Reference](../api-reference.md)

## Architecture

For details on the project architecture, see [Architecture](../development/architecture.md).
