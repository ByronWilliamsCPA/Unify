---
title: "Foundry Unify - Project Plan"
schema_type: planning
status: published
owner: core-maintainer
purpose: "Phases, tasks and acceptance criteria for Unify, and what changed from the original plan."
tags:
  - planning
  - roadmap
  - project
component: Strategy
source: "Foundry Unify design spec, team handoff, and the review of 2026-12-25"
---

This plan combines the [vision](project-vision.md), the [technical specification](tech-spec.md), the
[roadmap](roadmap.md) and the [ADRs](adr/README.md). The approved
[design spec](https://github.com/williaby/image-preprocessing-detector/blob/main/docs/superpowers/specs/2026-05-05-foundry-unify-design.md)
stays the authority on intent. Where this plan differs, the reason is listed under
[Improvements to the original plan](#improvements-to-the-original-plan).

A task is checked only when it is merged to `main`.

## Status

| Phase | Goal | Status |
| --- | --- | --- |
| B0 | Required checks pass again, unused packages removed | Done, [PR 56](https://github.com/ByronWilliamsCPA/Unify/pull/56) |
| B1 | One document or transcript in, one valid `DoclingDOM.json` out | Done, [PR 59](https://github.com/ByronWilliamsCPA/Unify/pull/59), released in 0.3.0 |
| B2 | Trustworthy reading order; headers, footers and stamps flagged | Done, [PR 62](https://github.com/ByronWilliamsCPA/Unify/pull/62), version 0.4.0. One item declined |
| B3 | Tables, pictures, captions and footnotes repaired and linked; specialist engines | In progress: no specialist engine yet |
| B4 | VLM tiers, metrics, limits for production | In progress: `vlm_assisted`, metrics, page overlays and page ranges are done |

**The main risk is not in this repository.** No upstream service writes the files that Unify's contracts describe. The
document track can work with what Prepare-Doc writes today. The audio track cannot receive any real input until
Prepare-Audio delivers its file.

## Improvements to the original plan

The review compared the plan with the producers' source code and with docling-serve 1.43.0. Problems are listed by
importance.

### 1. The upstream services do not write what the contracts say

- **Problem**: Prepare-Doc has no `trace_id`, `source_track` or processing tier in its output, and never writes the
  corrected page images. Prepare-Audio does not write `TranscriptMetadata.json` at all.
- **Why it matters**: A service built strictly to the contract rejects every document. Nothing works end to end, and
  tests with invented inputs would hide it.
- **Change**: Identity comes from the request. Only `document_id` is required in document metadata. Unify can convert the
  original file from `00-source/`. The missing outputs are [open questions](#open-questions-for-owners-of-other-repos)
  for their owners. See [ADR-002](adr/adr-002-tolerate-the-real-producer.md) and
  [ADR-004](adr/adr-004-input-file-per-document-class.md).

### 2. The degradation score is inverted between two parts of Prepare-Doc

- **Problem**: The calculator returns 1 for a pristine document. The router reads 0 as pristine.
- **Why it matters**: Clean documents are sent to the slow VLM pipeline, and unreadable ones to the standard one. The
  tier thresholds in the plan (0.3 and 0.6) depend on this score.
- **Change**: Unify never routes on it. Only an explicit tier counts. The score is copied to the output unchanged.

### 3. `to_cli_args()` cannot drive the HTTP API

- **Problem**: The B1 gate asks for this method to be applied. It returns command line flags. docling-serve takes form
  fields with other names, and ignores an unknown name without an error.
- **Why it matters**: The gate could be ticked while no setting has any effect. The client recommended as a starting
  point has this fault: it gets Markdown or a 422, never the JSON document.
- **Change**: The gate now reads: every routing parameter either appears in the encoded request under its docling-serve
  name, or is reported as `ROUTING_PARAM_NOT_APPLIED`. See [ADR-001](adr/adr-001-docling-serve-async-http.md).

### 4. The sync route stops at 120 seconds

- **Problem**: The plan uses `POST /v1/convert/file` with a 300 second client timeout. The server answers 504 after 120
  seconds by default, and the job keeps running.
- **Why it matters**: Every long document fails, and each retry adds load.
- **Change**: Submit, poll and fetch through the task routes, with one deadline in Unify.

### 5. The structure repair for false tables moves to B1, and confidence is dropped

- **Problem**: Multi-column text read as a table (KI-002, high severity) is planned for B3, using table confidence. No
  such value exists in the response. The planned test for "no rows or columns" also misses the real shape, which is a
  1 x 1 table.
- **Why it matters**: Without the repair, text from multi-column pages disappears into an empty table cell. That is data
  loss in the first release.
- **Change**: A fixed structure rule ships in B1. The heuristic for tables with a real grid stays in B3 and starts in
  report-only mode. See [ADR-009](adr/adr-009-layout-error-signals.md).

### 6. One request per document replaces page-by-page conversion

- **Problem**: The spec converts each page image separately.
- **Why it matters**: Born-digital text would be read back with OCR. Repeated headers, continued paragraphs and heading
  levels cannot be seen on a single page.
- **Change**: The original file is converted in one request. Page images replace a scan only when every page has one, and
  a hybrid PDF adds the images of its pages mapped as scanned. OCR is on wherever a page may lack a text layer.

### 7. Audio moves into B1, and its order is rebuilt

- **Problem**: The spec lists audio in both B1 and B2, and says to pass the DOM through as it is. That DOM groups text by
  speaker, not by turn.
- **Why it matters**: Passed through, a conversation loses its order, and questions are separated from their answers.
- **Change**: The audio track is built in B1. Turns are rebuilt from start times. See
  [ADR-010](adr/adr-010-audio-mapping.md).

### 8. There was no plan for authentication or API versioning

- **Problem**: The spec defines an API that uses compute and writes to production storage, with no caller check. Ids from
  the request become storage paths without validation. Nothing says how the API or its errors may change.
- **Why it matters**: Anyone on the network could overwrite a result. A crafted id could reach another prefix.
- **Change**: An API key, required with cloud storage, an allow-list of environments and one place that validates paths.
  The `/v1` prefix is the API version: new optional fields and new error codes are compatible, anything else needs `/v2`. See
  [ADR-008](adr/adr-008-api-security.md) and [ADR-007](adr/adr-007-error-codes.md).

### 9. The docling-serve version is not pinned

- **Problem**: The reference deployment uses the `:latest` image.
- **Why it matters**: Field names and response shapes have changed between releases. A restart can change behaviour with
  no change in this repository, and nobody can say which version produced a result.
- **Change**: Tests replay responses recorded from 1.43.0. The deployment should pin that version, or another one after
  the recordings are repeated against it.

### 10. A failed re-run could destroy a good result

- **Problem**: The plan does not say what happens when a trace is processed twice, or fails the second time.
- **Why it matters**: Orchestrators repeat requests. An empty result could replace a good one.
- **Change**: Failed attempts write nothing. A second request for a running trace gets 409, and a request beyond the
  limit gets 503. See [ADR-006](adr/adr-006-jobs-and-idempotency.md).

### 11. The job registry limits Unify to one replica

- **Problem**: The spec has a status route but no store behind it.
- **Why it matters**: The state is in memory. A second replica would not see the first one's jobs.
- **Change**: This is accepted for now and written down. A shared store is a B4 task, needed only if one replica is not
  enough.

### 12. The output schema needs a version and fields for audio

- **Problem**: The spec's schema has no version and no place for speaker and timing data. It requires a box on every
  element.
- **Why it matters**: Chunk cannot detect a breaking change. Applications must reject audio chunks without
  `audio_fields`, so all audio would be lost at the last step.
- **Change**: `schema_version` 1.0.0, an optional `audio_fields` object, nullable boxes, and page status and warnings.
  All are additions. **The Chunk team must accept them.** See [ADR-003](adr/adr-003-doclingdom-schema.md).

### 13. `layout_confidence` had three meanings

- **Problem**: The sources use it as "low on failure", "0 on failure" and "1.0 by default".
- **Why it matters**: docling gives a blank page a layout score of 0.0. Read as a failure, every blank page would trigger
  fallback chunking. A default of 1.0 claims a check that never happened.
- **Change**: It means one thing: docling's own layout score, or null when nothing was measured. Failure is shown by the
  page `status`, not by a number.

### 14. Parasitic elements are flagged, not removed

- **Problem**: One source says to exclude headers, footers and watermarks from `pages[].elements[]`. Others say to keep
  and flag them.
- **Why it matters**: Removal cannot be undone downstream, and Chunk has exceptions for some document types.
- **Change**: Unify keeps every element and sets `is_parasitic`. Leaving them out of chunks is Chunk's acceptance test.

### 15. Fusion belongs to Chunk

- **Problem**: The handoff has Unify cross-validate two engines and the archived plans have it merge them. ADR-0029 in
  image-preprocessing-detector gives fusion and trust scoring to Chunk.
- **Why it matters**: Two services would pick winners by different rules.
- **Change**: In B4, Unify may run a second engine and store its text as an alternate with an agreement figure. It never
  chooses between them.

### 16. Some acceptance targets cannot be measured

- **Problem**: The plan gates phases on layout mAP, table TEDS, word error rate and reading order F1. We found no labelled
  dataset for them. The first three measure docling's models, not Unify's code. The latency targets assume a GPU, while
  the reference deployment files run docling on the CPU.
- **Why it matters**: A gate that nobody can run is either ignored or ticked without evidence.
- **Change**: Each phase below has criteria that this repository's tests can check. The quality targets move to
  [Evaluation backlog](#evaluation-backlog).

### Smaller corrections

- **Health checks**: the spec's `GET /health` is a liveness check that calls docling-serve. An outage there would restart
  Unify again and again. Liveness no longer depends on other services; readiness does.
- **ONNX models**: the handoff says Unify must load five classifiers. The approved spec does not include them, and
  Prepare-Doc is meant to deliver their results. They are out of scope.
- **`docling-core`**: dropped as a runtime dependency. It rejects documents from a newer server than the installed
  library. See [ADR-005](adr/adr-005-ports-and-threads.md).
- **Phase B1 checks**: the handoff lists ten and the spec lists five. The five are used here. The others are assigned to
  the phase that builds the feature.

## Phases

### B0: Repair the foundation (done)

- [x] Remove packages that nothing uses and that carried the open security advisories
- [x] Delete the waivers for those advisories
- [x] Refresh the pinned container base images
- [x] Required checks pass on `main`

### B1: Documents and audio, end to end

Merged in [PR 59](https://github.com/ByronWilliamsCPA/Unify/pull/59) and released in 0.3.0. The last acceptance criterion,
one routing test per field, is met since 0.5.0.

- [x] Contracts: tolerant input models, `DoclingDOM` 1.0.0, error codes, settings
- [x] Storage adapters: Google Cloud Storage and local directory
- [x] docling-serve client on the task routes, with deadline, retries and size limits
- [x] Routing: file selection, parameter mapping, tier selection (B1 runs `standard`; B4 added `vlm_assisted`)
- [x] Parser for docling's JSON and assembly of the DOM, with failed and blank pages
- [x] KI-002 structure gate
- [x] Audio normalizer
- [x] API: `POST /v1/process`, `GET /v1/status/{trace_id}`, health routes, API key, error body
- [x] Job registry with 409 and 503
- [x] Container image and compose files that start the service
- [x] Documentation of the running service

**Depends on**: B0. No upstream change is needed for the document track.

**Acceptance criteria**

- [x] A recorded two-page docling-serve response becomes a `DoclingDOM.json` in storage that validates against the models
- [x] Each field of `DoclingRoutingParams` is found in the encoded request or in a warning, one test case per field
- [x] An audio fixture with two speakers gives utterances in time order and makes no call to docling-serve
- [x] A missing `source_track` returns 422 `MISSING_SOURCE_TRACK`; audio without a DOM returns 422 `MISSING_DOCLING_DOM`
- [x] A failed re-run leaves the earlier output unchanged, byte for byte
- [x] A partly failed conversion keeps the good pages and marks the lost page `failed`
- [x] The liveness route answers while a conversion is running
- [x] The built image starts and answers its liveness route (the `Container Start` workflow)
- [x] Coverage is at least 80 percent, and Ruff and BasedPyright report no errors
- [x] One manual run against a live docling-serve is recorded, with its version:
  [live run record](../development/live-run.md)

### B2: Reading order and page furniture

- [x] Publish the DoclingDOM JSON Schema and a sample file for each track, and test that they match the models
- [x] Reading order from element geometry, used as a check on docling's order and as a replacement on right-to-left
  pages
- [x] `reading_order_confidence`, documented as a heuristic
- [x] Footnotes after the main text, captions next to their table or picture
- [x] Repeated headers, footers and page numbers found across pages
- [x] `parasitic_type`, and use of upstream watermark, stamp and signature boxes when they are present
- [x] Heading path, and a link between paragraphs that continue on the next page
- [x] A test that no document text is logged at INFO level

**Declined**: putting text recovered from a false table in order by geometry. It keeps docling's order, because the same
shape also holds label and value pairs ([ADR-009](adr/adr-009-layout-error-signals.md)).

**Depends on**: B1. Upstream boxes can be tested only on hand-made input until Prepare-Doc emits them.

**Acceptance criteria**

- [x] The geometry order is exact on a set of synthetic layouts: one, two and three columns, wide titles, figures, footnotes
- [x] Property tests: the result is a permutation of the input, the geometry order does not depend on input order, and
  scores stay in 0 to 1
- [x] A watermark box that covers a whole page does not flag the body text under it
- [x] A two-page document produces no repeated-header findings
- [x] The schema version is 1.1.0, and a 1.0.0 file still validates

### B3: Structure repair, links and specialist engines

- [x] KI-002 geometry gate: report-only, as the warning `TABLE_MAY_BE_TEXT_COLUMNS`
- [x] KI-003: text docling finds inside a picture is kept as text. A picture without such text needs a picture
  inspector, which is not built
- [x] Caption and footnote links from docling's references (no fallback by geometry)
- [ ] Dispatch table from element type to engine, as a pure function
- [ ] Engine registry with fallback: if an engine is missing or fails, docling's text stays and the fallback is recorded
- [ ] First specialist engine behind the registry

**Depends on**: B2, because demoted tables need the geometric reading order. The first engine depends on a decision about
which one and where it runs.

**Acceptance criteria**

- [x] The genuine tables in the test fixtures are never demoted
- [x] In report-only mode the output differs only by warnings
- [ ] Every row of the dispatch table and every fallback reason has a test
- [ ] Provenance always names the engine that produced the text, not the one that was requested

### B4: VLM tiers and production readiness

- [x] `vlm_assisted`: conversion of PDF and image files with docling-serve's VLM pipeline, with fallback to `standard`,
  page by page where the VLM result falls short. Off by default; not yet run against a server with VLM models
- [ ] `vlm_validated`: both pipelines, the second text stored as an alternate with an agreement figure
- [x] Prometheus metrics for documents, pages, stage times and fallbacks (`unify_vlm_fallbacks_total{reason}`)
- [x] Optional page overlays that show boxes, labels and order, as a developer tool
  ([layout overlay](../guides/layout-overlay.md))
- [x] Split very large files by page range and merge the results
- [ ] Performance baseline on the real deployment
- [ ] Shared job store, only if more than one replica is needed

**Depends on**: B1 for the tiers. The VLM pipeline needs a docling-serve instance with the VLM models installed.

**Acceptance criteria**

- [x] When a VLM task fails or is lost, the document completes, reports tier `standard` and carries `TIER_FALLBACK`. An
  unreachable docling-serve is still a 503
- [x] The output never claims a VLM tier that did not run
- [x] No metric label contains a trace id, document id or file name
- [x] Assembling a synthetic document of 100 pages with 50 elements each takes under 5 seconds, docling excluded
- [ ] The baseline is written down with hardware, docling-serve version and document set

### Evaluation backlog

These targets come from the handoff. They need a labelled dataset and an owner before they can gate anything.

- [ ] Agree on a dataset and a labelling guide
- [ ] Reading order pairwise F1 (target 0.85)
- [ ] Table structure TEDS (0.90), layout mAP (0.82) and word error rate, as measures of the chosen docling models

### Repository repairs outside the phases

The CI review of 2026-12-25 reported these. None blocked a phase, but each weakened the safety net.

- [x] Checks that could report success after a failure: the FIPS workflow and the local secret-scan hooks
- [x] The security test job selected no tests: tests are now marked `security`
- [x] No recent CodeQL run: a workflow now runs it. Leave CodeQL default setup off
- [x] The scheduled mutation test failed at startup
- [x] Releases were tagged while the package version stayed 0.1.0: bump `version` in each `feat` or `fix` change,
  because the release workflow builds before it tags
- [ ] The releases v0.1.2 and v0.1.3 carry the wrong SLSA provenance files. An owner must replace them
- [ ] The SonarCloud gate does not block and fails on `main`
- [ ] The Codecov threshold is reported but not enforced

## Risks

| Risk | Likelihood | Impact | Response |
| --- | --- | --- | --- |
| Producers adopt a contract that differs from both today's output and the document | Medium | High | Tolerant input models; agree on a sample file with each team before they build |
| docling-serve changes its fields or response | High while unpinned | High | Pin the image; replay recorded responses; repeat the recordings on each upgrade |
| Chunk rejects the schema additions | Low | High | Get acceptance before Chunk builds on the schema (now 1.1.0); additions are optional |
| Long documents exceed the deadline on CPU | Medium | Medium | The deadline is a setting; PDFs can be converted in page ranges (`DOCLING_PAGE_RANGE_SIZE`); measure in B4 |
| A structure repair damages a genuine table | Low in B1, medium in B3 | High | One fixed shape in B1; report-only mode in B3 |
| Unify restarts during a conversion | Medium | Low | Nothing is written until the end; the caller retries |
| Unsupported OCR language makes the conversion fail | Medium | Medium | Send only languages the engine supports; report the rest as not applied |
| A re-run whose metadata says `processing_status` `failed` replaces a complete DOM with a halted one that has no pages | Low | High | **Owner decision**: keep the earlier DOM in this case, or keep replacing it, as the specification says |
| For some damaged PDFs docling-serve reports success with a page missing, so the text of a later page can carry an earlier page number | Low | High | Open. Seen with hand-made files on 1.43.0. With a page count in the metadata the last page is marked `failed`; without one nothing shows the loss |
| For some damaged PDFs docling-serve reports success with a page it could not read, which Unify writes as `blank` on a `complete` document | Low | High | Open. Seen with a hand-made file on 1.43.0 (a broken content stream). No warning is raised, with or without a page count |

Likelihood is a judgement, not a measurement.

## Blocked on others

| What | Blocked on | Can we work around it? |
| --- | --- | --- |
| Audio with real recordings | Prepare-Audio writing `TranscriptMetadata.json` | No. Fixtures only |
| Corrected scans | Prepare-Doc writing page images | Yes. The original file is converted instead |
| VLM and hybrid routing by quality | Prepare-Doc fixing the score and emitting a tier and page types | Partly. Only an explicit tier routes (`vlm_assisted` when enabled, else `standard`), and docling decides where OCR is needed |
| Watermark, stamp and signature flags | Prepare-Doc emitting detected elements | No. docling has no such labels |
| Reproducible results | Deployment pinning docling-serve | Partly. Tests use one recorded version |
| End-to-end release | Chunk accepting the output schema (1.1.0) | No |

## Open questions for owners of other repos

| # | Owner | Question | Why it blocks | Default until answered |
| --- | --- | --- | --- | --- |
| 1 | Prepare-Doc | Which end of `degradation_score` is good? | Quality-based tiers route clean and bad documents the wrong way round | Never used for routing |
| 2 | Prepare-Doc | Will the output carry a tier, `trace_id` and `source_track`? | Unify cannot select a tier or detect a wrong file | Ids from the request; tier `standard` |
| 3 | Prepare-Doc | When will corrected page images be written, under what name and number base? | A wrong guess shifts every page by one | Convert the original from `00-source/` |
| 4 | Prepare-Doc | Is `page_type_map` 0-based or 1-based, and is it a list or an object? | Hybrid documents mix text pages and scans | Both accepted; 0-based unless the keys can only be 1-based |
| 5 | Prepare-Doc | Which published JSON schema is valid? Real output fails both | Neither side can test the contract | Unify's own tolerant models |
| 6 | Prepare-Audio | Who builds `TranscriptMetadata.json`, and when? | There is no audio input | Built to the contract, tested on fixtures |
| 7 | Prepare-Audio | Will the file use `full_text` (contract) or `transcript` (code)? | The contract makes `full_text` a hard error when missing | `full_text` is required |
| 8 | Prepare-Audio | Is 10 dB the agreed limit for the quality warning? | The contract gives no number | 10 dB, configurable |
| 9 | Chunk | Do you accept schema 1.1.0: version, `audio_fields`, null scores and boxes, page status, links, warnings? | Chunk is the only consumer | Written as described |
| 10 | Chunk | May audio times and speaker be null when the source has none? | The chunk contract types them as plain values | Null, with a warning |
| 11 | Chunk | Do you merge short speaker turns? One heading per turn can give very small chunks | Affects retrieval quality | One heading per turn |
| 12 | Chunk | Below what reading order confidence do you switch to fallback chunking? | The score needs a common meaning | Null where not measured; below 0.5 Unify warns `LOW_READING_ORDER_CONFIDENCE` |
| 13 | Deployment | Which docling-serve version runs, and can it be pinned? | The API differs between versions | Tested with 1.43.0 only |
| 14 | Deployment | Will docling-serve require an API key? | Unify must send one | Sent only when configured |
| 15 | Deployment | Which OCR languages and VLM models are installed? | Unsupported ones make a conversion fail | docling's default engine; no VLM |
| 16 | Deployment | Will Unify run as a single replica, and who calls it? | The job registry and the retry rules depend on it | One replica; the caller retries 503 |
