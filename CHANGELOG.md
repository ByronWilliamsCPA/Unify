# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.5.0] - 2026-12-26

### Added

- Long PDFs can be converted in page ranges, so that each range has `FOUNDRY_UNIFY_DOCLING_TIMEOUT_SECONDS` to itself.
  Off unless `FOUNDRY_UNIFY_DOCLING_PAGE_RANGE_SIZE` is set. A PDF original whose metadata reports more pages is
  converted one range after another and joined into one DOM; `engine_options` then records `page_range_size`. A
  paragraph cut by the end of a range is not joined, but its parts are linked with `continues_from` by the rule docling
  joins them by. Heading levels are ranked within each range, bookmarks included, so the output can differ from a whole
  conversion. Verified with docling-serve's local engine only. See the configuration guide.
- Developer tool `tools/render_overlay.py`: one SVG per page of a `DoclingDOM.json`, to check reading order, furniture
  flags and links by eye. See `docs/guides/layout-overlay.md`. The service neither runs nor ships it.

### Fixed

- A value in `docling_params` that cannot be read, or a `docling_params` that cannot be read at all, no longer takes the
  default silently: a `ROUTING_PARAM_NOT_APPLIED` warning names the field, without quoting the value.

## [0.4.0] - 2026-12-26

### Added

- `DoclingDOM.json` schema 1.1.0, published as JSON Schema with an example for each track. Files of 1.0.0 stay
  valid.
- Reading order checked against the page geometry, with `reading_order_confidence` where element positions allow. It
  replaces docling's order for right-to-left documents only. The confidence is null when most of a page's text lies
  inside pictures; a picture covering most of the page, or one that is itself flagged, is not counted as holding text.
  Right-to-left pages with single lines side by side report a lower confidence. A low confidence raises
  `LOW_READING_ORDER_CONFIDENCE`.
- Headers, footers and page numbers that repeat across pages are flagged with `parasitic_type`. In a repeated line, a
  page number after "page", "pg" or "p." may restart, and any other number may differ only if it advances with the
  pages. Headings must match exactly, apart from a page number written as "page N" or set apart by "|".
- Unify's own repetition check needs at least three pages, never flags footnotes or captions, does not count hidden
  text or comments as repetition, and leaves alone texts over 25 words (two Chinese, Japanese or Thai characters count
  as one) or 500 characters. Watermark, stamp and signature boxes from Prepare-Doc are used when present, within the
  same limits, and never flag tables.
- A margin line is also flagged when docling labelled the same line as a header or footer at the same place on a
  nearby page. A margin line that stands alike on a nearby page is never linked as part of a paragraph.
- `heading_path`, `continues_from` and `linked_to` on elements; captions and table notes stand beside their table or
  picture. Flagged elements enter neither `heading_path` nor `continues_from`. A path holds at most 8 headings and
  400 characters.
- Warning `TABLE_MAY_BE_TEXT_COLUMNS` for tables that look like text in columns. The table is kept.
- `vlm_assisted` through docling-serve's VLM pipeline for PDF and image files, off unless
  `FOUNDRY_UNIFY_VLM_ENABLED` is set. A failed VLM run falls back to the standard tier. When a VLM run loses pages or
  reads little, the standard pipeline runs too and supplies the pages it read better. Not yet tried against a server
  with VLM models.
- Prometheus metrics on `/metrics`, off unless `FOUNDRY_UNIFY_METRICS_ENABLED` is set.

### Fixed

- A word that a hyphen split at a page break stays on its first page and the rest of the paragraph goes to the next.
  Before, the whole paragraph stayed on the first page. The two parts are linked with `continues_from`.

## [0.3.1] - 2026-12-25

### Fixed

- On Windows, local storage reported refused access instead of a missing object when the name was a directory.

## [0.3.0] - 2026-12-25

The first release that does the work of pipeline stage 3.

### Added

- HTTP service: `POST /v1/process`, `GET /v1/status/{trace_id}`, liveness and readiness routes, optional API key and
  an allow-list of environments.
- Document track: conversion through docling-serve's task routes, mapping of Prepare-Doc's routing parameters, merge
  of the original file with corrected page images, failed and blank page reporting, and repair of multi-column text
  that docling read as an empty table (KI-002).
- Formatted paragraphs, list items and headings of office, HTML and Markdown files are one element each; formulas
  inside prose are wrapped in `$...$`. Numbers in office charts are kept. Reviewer comments and hidden source comments
  are marked `is_parasitic`; speaker notes and footnotes are part of the document.
- Coordinates are PDF points, also for slide decks. Spreadsheets report no page size or boxes.
- Audio track: speaker turns rebuilt in time order from the transcript, with timing and speaker on every element.
- `DoclingDOM.json` schema 1.0.0.
- Storage on Google Cloud Storage or a local directory. With cloud storage the service does not start without
  `FOUNDRY_UNIFY_API_KEY`, unless `FOUNDRY_UNIFY_ALLOW_UNAUTHENTICATED=true`.
- Container image and compose files; docling-serve pinned to 1.43.0. The production compose file gives the service
  4 GiB, sized for the default limits.

### Changed

- **Breaking:** `foundry_unify.middleware.security` and `foundry_unify.middleware.correlation` are replaced by
  `middleware.request_context` and `middleware.body_limit`. The service takes no URL and serves one internal caller,
  so SSRF filtering, rate limiting, CORS and host checks were removed.
- **Breaking:** settings are read with `get_settings()`; the module-level `settings` object is gone.
- The package version now follows the release. Earlier releases were all built as 0.1.0.

### Removed

- Unused dependencies that carried every open advisory: the `ml` extra (torch, torchvision, scikit-learn,
  tensorboard), `safety`, `jupyter`, `ipykernel`, `sqlalchemy` and `alembic`. The lock drops from 292 to 174 packages.

### Security

- Refreshed `uv.lock` and the Chainguard base image digests. `pip-audit` and Trivy (HIGH/CRITICAL) report no findings,
  and all `filelock` waivers are gone.

### Added

- CI: Claude Tier 0 baseline PR review caller (`.github/workflows/claude-baseline-review.yml`), a thin caller of the org reusable in `ByronWilliamsCPA/.github`. Part of the org-wide tiered-pr-review rollout.
- Initial project setup and structure

## [0.1.0] - TBD

### Added
- Initial project structure with Poetry package management
- Pydantic v2 JSON schema validation
- Structured logging with structlog and rich console output
- Pre-commit hooks (Ruff format, Ruff lint, BasedPyright, Bandit, Safety)
- Comprehensive test suite with pytest
- GitHub Actions CI/CD pipeline with quality gates
- CLI tool foundation
- License

### Documentation
- README with project overview and quick start
- CONTRIBUTING guidelines with development workflow
- References to ByronWilliamsCPA org-level Security Policy
- References to ByronWilliamsCPA org-level Code of Conduct

### Infrastructure
- Poetry dependency management with lock file
- pytest test framework with coverage reporting
- GitHub issue tracking and templates
- Automated dependency security scanning (Safety, Bandit)
- Code quality enforcement (Ruff, BasedPyright)
- CI/CD pipeline with multiple quality gates

### Security
- Bandit security linting
- Safety dependency vulnerability scanning
- Pre-commit hooks for security validation

[Unreleased]: https://github.com/williaby/foundry_unify/compare/v0.1.0...HEAD
[0.1.0]: https://github.com/williaby/foundry_unify/releases/tag/v0.1.0
