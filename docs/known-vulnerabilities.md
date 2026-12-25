---
title: "Known Vulnerabilities"
schema_type: common
status: published
owner: core-maintainer
purpose: "Track accepted dependency vulnerabilities that cannot be immediately resolved."
tags:
  - security
  - dependencies
---

> **Purpose**: Document dependency vulnerabilities that `pip-audit` reports but
> cannot be immediately fixed. Every entry under Accepted Vulnerabilities must
> correspond to an ID listed in `[tool.pip-audit].ignore-vuln` in
> `pyproject.toml`; resolved entries are kept under Resolved for history.
> Review quarterly; no entry ages past 60 days without reassessment. The
> OpenSSF release gate blocks releases for any vulnerability older than 60 days
> regardless of status.

## Accepted Vulnerabilities

None. `[tool.pip-audit].ignore-vuln` is empty, and `osv-scanner.toml` and
`dependency-review.yml` carry no waivers.

## Resolved

Entries below are kept for history. They no longer correspond to any
`ignore-vuln` id.

### `filelock` - 40 advisories capped behind `safety` (resolved 2026-12-25)

- **Package**: `filelock` 3.32.7, upgraded to 4.7.0
- **Status**: Resolved. The 13 advisories accepted on 2026-10-31 had grown to 40 by 2026-12-25, and the 27
  new ones failed both required gates (`CI Gate`, `Security Gate Validation`).
- **Resolution**: `safety` was the only package capping `filelock` below 4.0. No workflow, hook or script ran
  it (`pip-audit` and OSV-Scanner do the gating), so it was removed from the `dev` and `supply-chain` extras
  and every waiver was deleted. This is the "or `safety` is replaced" branch of the original remediation plan.

### `pillow`, `soupsieve`, `tornado` (resolved 2026-12-25)

- **Resolution**: None of these was used. `pillow` came from the `ml` extra (torch, torchvision, tensorboard),
  which nothing in `src/` imports: Unify calls docling-serve over HTTP and needs no local ML stack.
  `soupsieve` and `tornado` came from `jupyter`, and the repository has no notebooks. Both were removed.

### PYSEC-2026-3740 / GHSA-8mgp-746c-j5xp - `nltk` path traversal (resolved 2026-10-31)

- **Package**: `nltk` 3.10.3, upgraded to 3.10.4
- **Resolution**: nltk 3.10.4 is clean in OSV (it also fixes GHSA-j456-xh4h-cpf2).
  The pip-audit, osv-scanner and dependency-review waivers were removed in the
  same change, because osv-scanner exits non-zero on ignores that match nothing.

### PYSEC-2022-42969 - `py` ReDoS in `py.path.svnwc` (resolved 2026-09-03)

- **Package**: `py` 1.11.0
- **Status**: Resolved. No longer an accepted vulnerability.
- **Resolution**: OSV withdrew the advisory on 2026-06-09 as disputed. The
  paired `[tool.pip-audit].ignore-vuln` entry and the `osv-scanner.toml`
  ignores (CVE-2022-42969, PYSEC-2022-42969, GHSA-w596-4wvx-j9j6) were removed
  in the same change, because osv-scanner exits non-zero on ignore entries that
  no longer match anything.
