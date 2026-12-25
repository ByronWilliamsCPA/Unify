---
title: "Foundry Unify"
schema_type: common
status: published
owner: core-maintainer
purpose: "Documentation home page for Foundry Unify."
tags:
  - documentation
  - home
---

OCR orchestration and layout analysis service for the Foundry RAG pipeline

Unify reads what Prepare-Doc or Prepare-Audio wrote for a trace and writes one `DoclingDOM.json` for Chunk.
Documents are converted by docling-serve; audio transcripts are rebuilt into speaker turns.

## Quick Start

```bash
git clone https://github.com/ByronWilliamsCPA/Unify
cd Unify
docker compose up -d --build
curl http://127.0.0.1:8000/health/ready
```

See the [usage guide](guides/usage.md) for requests and the [configuration guide](guides/configuration.md) for
settings.

## Documentation

- [User Guide](guides/overview.md) - Getting started and usage
- [API Reference](api-reference.md) - Complete API documentation
- [Development](development/architecture.md) - Architecture and contributing
- [Project](project/roadmap.md) - Roadmap and changelog

## License

This project is licensed under the MIT License - see the [LICENSE](project/license.md) file for details.
