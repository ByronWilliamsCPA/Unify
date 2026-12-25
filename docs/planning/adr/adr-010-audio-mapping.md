---
title: "ADR-010: Rebuild speaker turns from timing on the audio track"
schema_type: planning
status: published
owner: core-maintainer
purpose: "Record how a transcript becomes a DoclingDOM and why the upstream order is not used."
tags:
  - adr
  - architecture
  - decisions
component: Development-Tools
source: "Foundry Unify design spec, section 6.4; Prepare-Audio contract"
---

- **Status**: Accepted
- **Date**: 2026-12-25

## Context

The contract says Prepare-Audio delivers a finished DOM and Unify passes it through "as-is after normalization". The
envelope with that DOM is not produced yet, but audio-processor does build the DOM, so its shape is known:

- **It is grouped by speaker, not by turn.** All of speaker 1's utterances come first, then all of speaker 2's. A
  conversation A, B, A, B comes out as A, A, B, B. Passed through, answers would be separated from their questions.
- Timing and speaker data sit in prefixed metadata keys (`audio__start_ms`), not in the plain keys of the contract.
- The summary is not in the DOM. It is in the transcription result.
- There are no pages and no positions.

The spec puts audio in both B1 (acceptance checks) and B2 (class name). It needs no OCR and no network.

## Decision

- Build the audio track in **B1**.
- Order utterances by start time. A run of utterances by one speaker becomes one heading followed by its texts. If the
  producer later emits real turns, the result is the same.
- An utterance without timing keeps its place next to its neighbours. Its times stay null, with a `TIMING_MISSING`
  warning. Unify does not invent times.
- Put the summary first, once, marked `is_summary`.
- When `source_file` is a `gs://` object, it becomes `source.uri` and its base name `source.file_name`, as for a
  document. Anything else is kept as the file name only, and `source.uri` is the transcript.
- Use one page, numbered 1, with null boxes and `ocr_applied: false`. The tier is `standard`.
- Text is never rewritten. Blank utterances are dropped and counted.
- Accept both the prefixed and the plain metadata keys.
- Check errors in a fixed order: `MISSING_SOURCE_TRACK`, `MISSING_DOCLING_DOM`, `EMPTY_TRANSCRIPT`.
- Add `AUDIO_QUALITY_LOW` below 10 dB signal-to-noise ratio. The contract gives no number. This is audio-processor's own
  limit for "fair" quality, and it is a setting.

## Alternatives considered

- **Pass the DOM through unchanged.** The order would be wrong for every recording with more than one speaker.
- **Rebuild from the transcript's utterance list.** The contract makes the DOM the source and forbids replacing it.
- **Leave audio in B2.** The spec's own B1 checks include it, and nothing in B2 is needed for it.

## Consequences

- The audio track is tested on DOMs produced by audio-processor's own code inside a hand-made envelope. It has not run
  on a real delivery, because none exists.
- Short exchanges produce many small sections. Chunk may have to merge them. This is an open question for that team.
