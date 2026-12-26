---
title: "Template Feedback"
schema_type: common
status: published
owner: core-maintainer
purpose: "Document template issues for upstream fixes."
tags:
  - feedback
  - template
---

> **Purpose**: Document issues discovered in this project that should be addressed in the [cookiecutter-python-template](https://github.com/ByronWilliamsCPA/cookiecutter-python-template).
>
> **Generated From**: cookiecutter-python-template v0.1.0
> **Project Created**: __PROJECT_CREATION_DATE__

---

## How to Use This File

When working on this project, if you discover any issue that originates from the template itself (not project-specific), add it here with the following format:

```markdown
### [Short Title]

- **Priority**: Critical / High / Medium / Low
- **Category**: [Configuration / Documentation / Tooling / Structure / CI/CD / Security / Other]
- **Discovered**: YYYY-MM-DD

**Issue**: [Clear description of what's wrong or missing]

**Context**: [How was this discovered? What were you trying to do?]

**Suggested Fix**: [What should the template do differently?]

**Affected Files**: [List template files that need changes]
```

---

## Feedback Items

<!-- Add your feedback below this line -->

### Checks that report success without checking anything

- **Priority**: Critical
- **Category**: CI/CD / Security
- **Discovered**: 2026-12-25

**Issue**: Several generated gates cannot fail, or do not run:

- The `trufflehog`, `qlty-check` and `qlty-full` hooks use `command -v tool && scan || echo "not installed"`. When the
  scan finds a problem it exits non-zero, so the `echo` runs and the hook passes with "not installed".
- `fips-compatibility.yml` reads `$?` after `script | tee`, which is the exit code of `tee`.
- `mutation-testing.yml` calls a reusable workflow that requests `pull-requests: write` from a caller that grants only
  `contents: read`. GitHub rejects the run before any job exists, so nothing is reported. It failed this way for six
  months.
- `[tool.mutmut]` uses mutmut 2 keys. mutmut 3 crashes on them. `.mutmut_config` is not read by any version.
- `python-compatibility.yml` leaves the org default `skip-schedule-if-idle-days: 14`, so the weekly matrix is skipped,
  and shown as passed, in exactly the quiet periods it is there for.
- `security-analysis.yml` passes `run-codeql: true`, but the org workflow starts no CodeQL job.

**Context**: Found by planting a violation for each gate and reading the run logs, instead of reading the configuration.

**Suggested Fix**: Test the tool with `if ! command -v`, use `${PIPESTATUS[0]}`, grant the permissions the reusable
workflow asks for, use mutmut 3 keys and drop `.mutmut_config`, set the idle limit to 0, and ship a `codeql.yml` or
start the job in the org workflow. Add a template test that plants a violation for each gate and expects a failure.

**Affected Files**: `.pre-commit-config.yaml`, `.github/workflows/fips-compatibility.yml`,
`.github/workflows/mutation-testing.yml`, `.github/workflows/python-compatibility.yml`,
`.github/workflows/security-analysis.yml`, `pyproject.toml`, `.mutmut_config`

### SLSA provenance is attached to the wrong release

- **Priority**: High
- **Category**: CI/CD / Security
- **Discovered**: 2026-12-25

**Issue**: `slsa-provenance.yml` runs after every push to main and picks the newest release when it finds no tag for the
commit. A later push that released nothing therefore replaced the provenance of v0.1.2 and v0.1.3 with the hashes of
different builds. `gh release view` still shows a provenance file, but verification of those two releases fails.

**Context**: Found by comparing each `multiple.intoto.jsonl` with the digests of the assets beside it.

**Suggested Fix**: Attest only when a tag points at the commit that was built, compare the artifact with the published
asset digests first, and skip the job otherwise.

**Affected Files**: `.github/workflows/slsa-provenance.yml`

### Released packages always carry version 0.1.0

- **Priority**: High
- **Category**: CI/CD
- **Discovered**: 2026-12-25

**Issue**: The release job runs `uv build` first and `semantic-release version --no-commit` afterwards. The computed
version reaches the git tag but never the package, so six releases ship different files named `foundry_unify-0.1.0`.

**Context**: Found by listing the assets of every release. A version derived from the tag does not help, because the
tag does not exist yet when the package is built.

**Suggested Fix**: In the org workflow, compute the version first, write it to `pyproject.toml` in the job, then build.
Until then this project sets the version by hand in each pull request that releases.

**Affected Files**: org `python-release.yml`, `pyproject.toml`

### Phantom CLI tests reference a non-existent `cli` module

- **Priority**: High
- **Category**: Tooling / CI/CD
- **Discovered**: 2026-05-28

**Issue**: `tests/test_example.py` ships a `TestCLI` class (12 tests) that imports
`foundry_unify.cli`, but the template generates no `cli` module and no
`[project.scripts]` console entry point. Every CLI test fails with
`ModuleNotFoundError: No module named '<package>.cli'`, and the dead code drags
total coverage well below the enforced 80% gate.

**Context**: Discovered while bringing CI to green. The org reusable CI workflow
never ran tests (it was failing at `startup_failure` for unrelated input-schema
reasons), so the broken CLI tests had been masked since project creation.

**Suggested Fix**: Either (a) gate the CLI scaffolding behind a cookiecutter
option (`include_cli`) that generates both the `cli` module and its tests
together, or (b) drop the CLI tests from the default `test_example.py` so
service-style projects without a CLI start green.

**Affected Files**: `{{cookiecutter.package_name}}/tests/test_example.py`,
`pyproject.toml` (`[project.scripts]`)

### Initial reusable-workflow callers pass inputs the org workflows no longer accept

- **Priority**: Critical
- **Category**: CI/CD
- **Discovered**: 2026-05-28

**Issue**: The generated `.github/workflows/ci.yml` passes
`enable-sonarcloud`, `sonarcloud-organization`, `sonarcloud-project-key`,
`enable-codecov`, and a `secrets:` block to `python-ci.yml@main`, and
`security-analysis.yml` passes `run-safety`. The org reusable workflows removed
these inputs/secrets, so every run fails at `startup_failure` (workflow-call
validation) on a freshly generated project.

**Context**: All CI was red from project creation; the failure mode (no logs,
parse-time rejection) made it look like an infra outage rather than a stale
caller contract.

**Suggested Fix**: Pin the caller workflows to the same org-workflow SHA the
template was validated against, and remove inputs/secrets the current org
workflows do not declare. Add a template CI smoke test that calls the org
workflows to catch contract drift.

**Affected Files**: `.github/workflows/ci.yml`,
`.github/workflows/security-analysis.yml`

---

### ADR template fails the template's own front matter validator

- **Priority**: Medium
- **Category**: Tooling
- **Discovered**: 2026-06-09

**Issue**: `docs/ADRs/adr-template.md` ships with `schema_type: adr`, but the
front matter contract in `tools/frontmatter_contract/models.py` only defines
`common`, `script`, `knowledge`, and `planning`. The `validate-front-matter`
pre-commit hook therefore fails on a freshly generated project the first time
any commit stages a file under `docs/`.

**Context**: Discovered while committing an unrelated docs change; the hook
uses `pass_filenames: false` and scans the whole `docs/` tree, so the
pre-existing template defect blocked the commit.

**Suggested Fix**: Either add an `AdrFM` schema to the contract (the template
already carries `component` and `source`, so it could subclass `PlanningFM`)
or ship the ADR template with `schema_type: planning`. Note the template also
uses ADR-vocabulary `status: proposed`, which the common schema rejects
(allowed: `draft`, `in-review`, `published`); a dedicated `AdrFM` schema
should carry the ADR status vocabulary (proposed/accepted/deprecated/
superseded). Also consider making the validator respect gitignored paths so
local-only notes under `docs/` do not fail validation.

**Affected Files**: `docs/ADRs/adr-template.md`,
`tools/frontmatter_contract/models.py`, `tools/validate_front_matter.py`

### Required-check workflows lack `on: merge_group`, deadlocking a merge queue

- **Priority**: High
- **Category**: CI/CD
- **Discovered**: 2026-10-02

**Issue**: The generated `ci.yml`, `pr-validation.yml`, `reuse.yml` and
`security-analysis.yml` trigger only on `pull_request` and `push`. When a branch
ruleset requires those checks and enables the merge queue, the queue creates a
`gh-readonly-queue/...` ref and waits for the required checks to report on it.
No workflow runs for the `merge_group` event, so the checks never report and the
queued PR stalls until it times out. With no bypass actor configured, nothing
can unstick it. `pr-validation.yml` also keys its concurrency group on
`github.event.pull_request.number`, which is null under `merge_group`, so every
merge-group run would share one group and cancel the others.

**Context**: Found while preparing the fleet keystone PR (#45) for a merge
queue. The fix added `merge_group:` to all four workflows and changed the
concurrency group to `pr-validation-${{ github.event.pull_request.number ||
github.ref }}`.

**Suggested Fix**: Ship `merge_group:` in the `on:` block of every workflow whose
job is a required status check, and make any concurrency group that references
`github.event.pull_request.*` fall back to `github.ref`. Add a template lint that
fails when a required-check workflow omits `merge_group`.

**Affected Files**: `.github/workflows/ci.yml`,
`.github/workflows/pr-validation.yml`, `.github/workflows/reuse.yml`,
`.github/workflows/security-analysis.yml`

### Pre-commit ruff rev and Dockerfile digests go stale; Renovate does not manage them

- **Priority**: Medium
- **Category**: Tooling / CI/CD
- **Discovered**: 2026-10-02

**Issue**: The template pins `astral-sh/ruff-pre-commit` to an arbitrary old
`rev` (v0.9.0 here) that is unrelated to the ruff version resolved in `uv.lock`.
The two drift apart, so the pre-commit hook and CI disagree about which rules
exist: v0.9.0 still raised A005 for submodules named after stdlib modules, a
rule ruff has since narrowed, and pre-commit failed on code that `ruff check`
accepted. Nothing updates the hook rev afterwards, because the shipped
`renovate.json` sets `enabledManagers` to `["pep621", "github-actions"]`, which
excludes the `pre-commit` and `dockerfile` managers. The pre-commit hook revs
and the Dockerfile base-image digests therefore go stale with no PR ever
opened.

**Context**: Found while aligning the toolchain on the fleet keystone PR (#45):
the hook rev had to be bumped by hand to match `uv.lock`, and the Chainguard
base-image digests in the Dockerfile were already out of date.

**Suggested Fix**: Add `pre-commit` and `dockerfile` to `enabledManagers` in
`renovate.json` (with digest pinning for Docker images), and add a CI or
pre-commit check that fails when the ruff-pre-commit `rev` differs from the ruff
version in `uv.lock`. Initialize the hook rev to the same ruff version as the
generated lockfile.

**Affected Files**: `renovate.json`, `.pre-commit-config.yaml`, `Dockerfile`

### Shipped `osv-scanner.toml` carries an ignore for a withdrawn advisory

- **Priority**: Medium
- **Category**: Security / CI/CD
- **Discovered**: 2026-10-02

**Issue**: The template's `osv-scanner.toml` ships `[[IgnoredVulns]]` entries
for CVE-2022-42969, PYSEC-2022-42969 and GHSA-w596-4wvx-j9j6 (the disputed `py`
ReDoS via interrogate). OSV later withdrew that advisory, and osv-scanner exits
non-zero on ignore entries that no longer match anything ("has unused
ignores"), so the scan fails on a freshly generated project through no fault of
the project's dependencies. The matching `[tool.pip-audit].ignore-vuln` entry
had the same problem.

**Context**: Found when the OSV scan failed on the fleet keystone PR (#45) with
no dependency change. The fix removed all three ignores and the pip-audit entry
and recorded the history in `docs/known-vulnerabilities.md`.

**Suggested Fix**: Ship `osv-scanner.toml` and `[tool.pip-audit].ignore-vuln`
with no pre-populated advisory ignores, only the commented format example.
Document that every ignore needs a matching `docs/known-vulnerabilities.md`
entry and must be removed when the advisory is withdrawn or fixed; consider a
scheduled job that runs osv-scanner and flags unused ignores early.

**Affected Files**: `osv-scanner.toml`, `pyproject.toml`
(`[tool.pip-audit]`), `docs/known-vulnerabilities.md`

---

### `REUSE.toml` does not annotate `.mcp.json`

- **Priority**: Low
- **Category**: Licensing / Tooling
- **Discovered**: 2026-10-03

**Issue**: The template's `REUSE.toml` CC0-1.0 config block covers `*.toml`,
`*.yml`, `*.yaml` and named dotfiles, but not `.mcp.json`. Adding the standard
Claude Code project MCP config makes `reuse lint` fail, which blocks the
required "Check REUSE Compliance" check.

**Context**: Found when PR #41 added `.mcp.json` (context7 and sonarqube
servers) and the REUSE check failed with no other change.

**Suggested Fix**: Add `".mcp.json"` to the CC0-1.0 config path list in the
template's `REUSE.toml`, or ship the `.mcp.json` the fleet standard expects so
the annotation and the file arrive together.

**Affected Files**: `REUSE.toml`

---

### Template ships a duplicate `python-ci.yml` call and a gate job coupled to it

- **Priority**: High
- **Category**: CI/CD
- **Discovered**: 2026-10-03

**Issue**: The template's `pr-validation.yml` calls the org-level
`python-ci.yml` reusable through a `core-validation` job, and `ci.yml` calls the
same reusable through its `ci` job. Every pull request therefore runs the full
Python CI (quality, unit, integration, security tests, coverage, LLM
governance, matrix) twice. The `Dependency & Standards Validation` gate in
`pr-validation.yml` lists `core-validation` in `needs:` and its only `exit 1`
keys off that job's result, so removing the duplicate job also removes the
gate's only failure path unless the gate is rewritten at the same time.

**Context**: Found while removing the duplicate call in PR #46. Review showed
that dropping `core-validation` left a required check that could never fail,
and that the header comment overstated enforcement.

**Suggested Fix**: Call `python-ci.yml` from `ci.yml` only. Keep
`pr-validation.yml` for supplementary checks (dead code, link check) and have
its gate job exit 1 unless every job in `needs:` reports `success` (same
pattern as the `CI Gate` job in `ci.yml`), so the gate fails closed on infra
failure, cancellation or skip. Do not let a vulture crash pass as "no dead
code": treat exit codes of 2 or more as failures.

**Affected Files**: `.github/workflows/pr-validation.yml`,
`.github/workflows/ci.yml`

### Unused heavyweight extras (`safety`, `jupyter`, `ml`) turn required gates red

- **Priority**: High
- **Category**: Configuration / Security
- **Discovered**: 2026-12-25

**Issue**: The template puts `safety`, `jupyter` and `ipykernel` in the `dev` extra and ships an `ml` extra (torch,
torchvision, scikit-learn, tensorboard) plus `sqlalchemy` and `alembic` in `api`, whether or not the project uses them.
CI installs `--all-extras` and fails on any advisory, so unrelated CVEs in packages nobody imports block every merge.

**Context**: `main` was red on 30 advisories. All of them came from these packages: `filelock` (held below 4.0 by
`safety`), `pillow` (torchvision), `soupsieve` and `tornado` (jupyter). No workflow or hook ever ran `safety`. Removing
the unused packages cut the lock from 292 to 174 packages and the virtual environment from 6.2 GB to about 0.6 GB.

**Suggested Fix**: Drop `safety` (pip-audit and OSV-Scanner already gate), make `jupyter` and `ml` opt-in cookiecutter
flags that default to off, move `sqlalchemy`/`alembic` to a separate `db` extra, and declare `httpx` in `dev` because
`starlette.testclient` needs it and it only arrived through `safety` and `jupyterlab`.

**Affected Files**: `pyproject.toml`, `osv-scanner.toml`, `CONTRIBUTING.md`, `CLAUDE.md`

### Generated service scaffold cannot start

- **Priority**: High
- **Category**: Docker / Configuration
- **Discovered**: 2026-12-25

**Issue**: With the container options turned on, the generated files do not make a runnable service:

- `Dockerfile` syncs without the `api` extra, so the image has neither `fastapi` nor `uvicorn`.
- Its `CMD` names `<package>.main:app`, which the template does not generate.
- `utils/logging.py` imports the correlation middleware, so logging needs Starlette even without the web extra.
- `docker-compose.yml` has a `volumes:` key holding only comments, which `docker compose config` rejects. The
  production override combines `container_name` with `deploy.replicas`, keeps the development bind mounts because an
  empty list does not clear them, and health-checks with `curl`, which the image does not have.
- Compose, `.env.example` and the configuration guide set `LOG_LEVEL` and `JSON_LOGS`; `Settings` reads only the
  prefixed names, so they are ignored without a word.

**Context**: Found by reviewing the scaffold before building the first real service on it.

**Suggested Fix**: Make web dependencies runtime dependencies when a service is requested, generate `main.py`, and add
a template test that builds the image, starts it and calls a health route, and runs `docker compose config` on both
files.

**Affected Files**: `Dockerfile`, `docker-compose.yml`, `docker-compose.prod.yml`, `.env.example`,
`pyproject.toml`, `src/<package>/utils/logging.py`, `docs/guides/configuration.md`

### Generated FastAPI middleware and health router have defects

- **Priority**: High
- **Category**: Security
- **Discovered**: 2026-12-25

**Issue**:

- `CLAUDE.md` says to add the correlation middleware first. Starlette makes the last one added the outermost, so
  refusals from the rate limiter and SSRF filter carry no correlation id and no security headers.
- There are no exception handlers. An unhandled error is a plain-text 500 that bypasses every middleware.
- The rate limiter defaults to 10 requests a second per client address on every path, health probes included.
- The SSRF middleware checks only query parameters, although its docstring names bodies too, and misses many forms of
  loopback and metadata addresses.
- Client-supplied correlation ids are logged and echoed without any length or character check.
- CORS is installed with `allow_credentials=True` even when no origin is configured.
- `/health/ready` answers 200 when no check is registered, runs checks one after another without a timeout, and
  returns exception text to unauthenticated callers.
- `setup_logging()` leaves standard library records, including uvicorn's, outside the JSON format.
- Nothing authenticates, although the exception classes for it exist.

**Context**: Each point was reproduced against the generated code.

**Suggested Fix**: Ship one outermost pure-ASGI middleware for ids, headers and the last-resort error, a body size
limit, an optional API key compared in constant time, and a readiness probe with timeouts that returns fixed status
words. Leave SSRF filtering and rate limiting out unless the project asks for them, and test the whole stack rather
than each class alone.

**Affected Files**: `src/<package>/middleware/`, `src/<package>/api/health.py`, `src/<package>/utils/logging.py`,
`CLAUDE.md`

---

### Shipped front matter validator fails the project's own lint

- **Priority**: Low
- **Category**: Tooling
- **Discovered**: 2026-12-25

**Issue**: `ruff check .` reports SIM102 (nested `if`) in `tools/validate_front_matter.py`, a file the template ships.

**Context**: The documented pre-commit command `uv run ruff check .` cannot pass on a generated project.

**Suggested Fix**: Combine the two conditions, and run the project's full lint command on a freshly generated project in
the template's CI.

**Affected Files**: `tools/validate_front_matter.py`

---

### Generated projects carry documents that are not true of them

- **Priority**: Medium
- **Category**: Documentation
- **Discovered**: 2026-12-25

**Issue**: The template ships a summary of its own configuration files with a path on the author's machine, an OpenSSF
page claiming fuzzing that does not exist, and a compatibility guide claiming a Python version that the package
refuses to install on.

**Context**: Found while reviewing the repository. The three files were removed.

**Suggested Fix**: Do not ship template working notes, and generate compliance and compatibility claims only from
what the generated project is configured to do.

**Affected Files**: `CONFIG_TEMPLATES_SUMMARY.md`, `docs/OPENSSF_COMPLIANCE.md`, `docs/PYTHON_COMPATIBILITY.md`,
`configs/.gitkeep`

---

### Dead code check fails when vulture finds dead code

- **Priority**: Medium
- **Category**: CI
- **Discovered**: 2026-12-25

**Issue**: The step treats any vulture exit code of 2 or more as a crash. vulture reports dead code with 3, so the
advisory check fails a required job the first time it finds anything.

**Context**: A pull request added `Protocol` classes, whose parameter names vulture reports as unused.

**Suggested Fix**: Fail only on exit codes other than 0 and 3, and test the step against a file with dead code.

**Affected Files**: `.github/workflows/pr-validation.yml`

---

### `.gitignore` ignores every directory called `output`

- **Priority**: Medium
- **Category**: Configuration
- **Discovered**: 2026-12-25

**Issue**: The rule `output/` matches at any depth, so a test fixture directory of that name is silently left out of
the commit.

**Context**: A test passed locally and would have failed in a fresh clone because its fixture was never committed.

**Suggested Fix**: Anchor the rule to the repository root (`/output/`), and do the same for other generic names.

**Affected Files**: `.gitignore`

---

### Documentation site ships a second changelog that is never updated

- **Priority**: Low
- **Category**: Documentation
- **Discovered**: 2026-12-26

**Issue**: The template generates `docs/project/changelog.md` as a stub next to the root `CHANGELOG.md`. Nothing
updates it.

**Context**: After releases 0.3.0 and 0.4.0 the documentation site still listed only the initial project structure.

**Suggested Fix**: Generate the site page as a pointer to, or an include of, the root `CHANGELOG.md`.

**Affected Files**: `docs/project/changelog.md`

---

## Submitting Feedback

Once you've collected feedback, you can:

1. **Create an issue** in the [cookiecutter-python-template repository](https://github.com/ByronWilliamsCPA/cookiecutter-python-template/issues)
2. **Submit a PR** if you have fixes for the template
3. **Share this file** with the template maintainers

When submitting, reference this project as the source of the feedback.
