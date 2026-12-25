---
title: "Architecture"
schema_type: common
status: published
owner: core-maintainer
purpose: "Architecture documentation for Foundry Unify."
tags:
  - development
  - architecture
---

This document describes the architecture and design decisions for Foundry Unify.

## Pipeline Context

Unify is stage 3 of the five-repository Foundry pipeline. See the
[Pipeline Level 0](../architecture/pipeline-level-0.md) page for the pipeline and the
[Level 1 architecture](../architecture/diagrams/level-1/index.md) page for the planned design, phase plan, and build
status.

## Summary

Unify (package `foundry_unify`) is a layered service. It reads Prepare-Doc's `DocumentMetadata.json` or
Prepare-Audio's `TranscriptMetadata.json`, converts documents through docling-serve, and writes one
`DoclingDOM.json` for Chunk. The approved design is the
[Foundry Unify design spec](https://github.com/williaby/image-preprocessing-detector/blob/main/docs/superpowers/specs/2026-05-05-foundry-unify-design.md);
the places where this project departs from it are listed in the [project plan](../planning/PROJECT-PLAN.md).

| Package | Responsibility |
| --- | --- |
| `contracts/` | Input models that tolerate the real producers, and the output schema |
| `adapters/` | All I/O: object storage and the docling-serve client, behind Protocols |
| `routing/` | Which files to convert and with which options |
| `processing/` | docling output and transcripts to pages and elements |
| `service.py` | One document end to end; job registry |
| `api/`, `middleware/`, `app.py` | HTTP routes, error bodies, request limits |

## Design Principles

### 1. Type Safety

All code is fully typed with BasedPyright strict mode validation.

### 2. Structured Logging

Uses structlog for structured, JSON-formatted logs in production.

### 3. Configuration Management

Pydantic Settings for type-safe configuration from environment variables.

## Dependencies

See `pyproject.toml` for the complete dependency list.

## Architecture Decision Records

See the [architecture decision records](../planning/adr/README.md).
