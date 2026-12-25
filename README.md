# Unify (Foundry Unify)

This repository is **Unify**, stage 3 of the Foundry pipeline. The Python package is `foundry_unify`.

## Quality & Security
[![OpenSSF Scorecard](https://api.securityscorecards.dev/projects/github.com/ByronWilliamsCPA/Unify/badge)](https://securityscorecards.dev/viewer/?uri=github.com/ByronWilliamsCPA/Unify)
[![codecov](https://codecov.io/gh/ByronWilliamsCPA/Unify/graph/badge.svg)](https://codecov.io/gh/ByronWilliamsCPA/Unify)
[![Quality Gate Status](https://sonarcloud.io/api/project_badges/measure?project=ByronWilliamsCPA_foundry_unify&metric=alert_status)](https://sonarcloud.io/summary/new_code?id=ByronWilliamsCPA_foundry_unify)
[![Security Rating](https://sonarcloud.io/api/project_badges/measure?project=ByronWilliamsCPA_foundry_unify&metric=security_rating)](https://sonarcloud.io/summary/new_code?id=ByronWilliamsCPA_foundry_unify)
[![Maintainability Rating](https://sonarcloud.io/api/project_badges/measure?project=ByronWilliamsCPA_foundry_unify&metric=sqale_rating)](https://sonarcloud.io/summary/new_code?id=ByronWilliamsCPA_foundry_unify)
[![REUSE Compliance](https://github.com/ByronWilliamsCPA/Unify/actions/workflows/reuse.yml/badge.svg)](https://github.com/ByronWilliamsCPA/Unify/actions/workflows/reuse.yml)

## CI/CD Status
[![CI Pipeline](https://github.com/ByronWilliamsCPA/Unify/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/ByronWilliamsCPA/Unify/actions/workflows/ci.yml?query=branch%3Amain)
[![Security Analysis](https://github.com/ByronWilliamsCPA/Unify/actions/workflows/security-analysis.yml/badge.svg?branch=main)](https://github.com/ByronWilliamsCPA/Unify/actions/workflows/security-analysis.yml?query=branch%3Amain)
[![Documentation](https://github.com/ByronWilliamsCPA/Unify/actions/workflows/docs.yml/badge.svg?branch=main)](https://github.com/ByronWilliamsCPA/Unify/actions/workflows/docs.yml?query=branch%3Amain)
[![SBOM & Security Scan](https://github.com/ByronWilliamsCPA/Unify/actions/workflows/sbom.yml/badge.svg?branch=main)](https://github.com/ByronWilliamsCPA/Unify/actions/workflows/sbom.yml?query=branch%3Amain)
[![PR Validation](https://github.com/ByronWilliamsCPA/Unify/actions/workflows/pr-validation.yml/badge.svg)](https://github.com/ByronWilliamsCPA/Unify/actions/workflows/pr-validation.yml)
[![Release](https://github.com/ByronWilliamsCPA/Unify/actions/workflows/release.yml/badge.svg)](https://github.com/ByronWilliamsCPA/Unify/actions/workflows/release.yml)
[![PyPI Publish](https://github.com/ByronWilliamsCPA/Unify/actions/workflows/publish-pypi.yml/badge.svg)](https://github.com/ByronWilliamsCPA/Unify/actions/workflows/publish-pypi.yml)

## Project Info

[![Python 3.12](https://img.shields.io/badge/python-3.12-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Code style: Ruff](https://img.shields.io/endpoint?url=https://raw.githubusercontent.com/astral-sh/ruff/main/assets/badge/v2.json)](https://github.com/astral-sh/ruff)
[![Contributor Covenant](https://img.shields.io/badge/Contributor%20Covenant-2.1-4baaaa.svg)](https://github.com/ByronWilliamsCPA/.github/blob/main/CODE_OF_CONDUCT.md)

| | |
|---|---|
| **Author** | Byron Williams |
| **Created** | 2026-05-05 |
| **Repository** | [ByronWilliamsCPA/Unify](https://github.com/ByronWilliamsCPA/Unify) |

---

## Overview

Unify (package `foundry_unify`) is stage 3 of the Foundry RAG pipeline: an HTTP service that turns what
Prepare-Doc or Prepare-Audio wrote for a trace into one `DoclingDOM.json` that Chunk reads.

- **Documents** are converted by a separate [docling-serve](https://github.com/docling-project/docling-serve)
  instance. Unify picks the files to convert, maps Prepare-Doc's routing parameters, merges the results and
  records which pages failed.
- **Audio** transcripts are reordered into speaker turns in time order, with timing and speaker on every
  element. No conversion service is called.

Pages carry a reading-order confidence where element positions allow, and headers, footers and page numbers are flagged, so that Chunk
can leave them out. The output format is published as
[JSON Schema with examples](docs/schemas/). Status and plans are in the
[project plan](docs/planning/PROJECT-PLAN.md). Specialist OCR engines and the `vlm_validated` tier are not built
yet.

> The upstream services do not yet write everything their contracts describe. Unify accepts what Prepare-Doc
> writes today. No producer writes `TranscriptMetadata.json` yet, so the audio track is tested on fixtures only.

## Where this fits in the Foundry pipeline

The pipeline runs Ingest, then Prepare-Doc or Prepare-Audio, then Unify, then Chunk, and ends at chunks.
Embedding, vector storage and search belong to the application that consumes the chunks. See the
[Level 0](docs/architecture/pipeline-level-0.md) and [Level 1](docs/architecture/diagrams/level-1/index.md)
architecture pages.

## Quick Start

### Prerequisites

- Python 3.11 or newer (`requires-python = ">=3.11,<3.16"`)
- [UV](https://docs.astral.sh/uv/)
- Docker, for the compose setup

### Run with Docker Compose

This starts Unify on the local storage backend next to a pinned docling-serve:

```bash
docker compose up -d --build
curl http://127.0.0.1:8000/health/ready
```

The header of [docker-compose.yml](docker-compose.yml) shows how to copy upstream artifacts into the storage
volume.

### Run from source

```bash
uv sync --all-extras
mkdir -p var/storage
FOUNDRY_UNIFY_STORAGE_BACKEND=local uv run uvicorn foundry_unify.main:app --port 8000
```

Documents also need docling-serve at `FOUNDRY_UNIFY_DOCLING_SERVE_URL` (default `http://localhost:5001`).

### API

| Route | Purpose |
|-------|---------|
| `POST /v1/process` | Process one trace and wait for the result. |
| `GET /v1/status/{trace_id}?env=dev` | `processing`, `completed` or `failed`. |
| `GET /health`, `GET /health/live` | Liveness: answers from the process alone. |
| `GET /health/ready` | Storage and docling-serve: `ok`, `degraded` or `unavailable`. |

```bash
curl -X POST http://127.0.0.1:8000/v1/process \
  -H 'Content-Type: application/json' \
  -H "X-API-Key: $FOUNDRY_UNIFY_API_KEY" \
  -d '{"trace_id": "trace-001", "document_id": "doc_001", "source_track": "document", "env": "dev"}'
```

```json
{
  "trace_id": "trace-001",
  "document_id": "doc_001",
  "output_path": "gs://rag-pipeline-dev/trace-001/03-docling-dom/DoclingDOM.json",
  "processing_tier": "standard",
  "processing_status": "complete"
}
```

Errors have one shape: `{error_code, trace_id, message, retryable, correlation_id}`. The codes and their HTTP
statuses are listed in [core/errors.py](src/foundry_unify/core/errors.py).

### Storage layout

```text
{bucket}/{trace_id}/
  00-source/         original upload
  01-preprocessed/   DocumentMetadata.json and corrected page images (document track)
  02-transcribed/    TranscriptMetadata.json (audio track)
  03-docling-dom/    DoclingDOM.json (written by Unify)
```

### Configuration

Settings come from environment variables with the `FOUNDRY_UNIFY_` prefix, or a `.env` file.
[.env.example](.env.example) lists them all. The ones most deployments set:

| Variable | Default | Description |
|----------|---------|-------------|
| `FOUNDRY_UNIFY_API_KEY` | unset | When set, `/v1` requires it in `X-API-Key`. Set it in every shared environment; with the `gcs` backend the service does not start without it. |
| `FOUNDRY_UNIFY_ALLOW_UNAUTHENTICATED` | `false` | `true` starts the `gcs` backend without a key. |
| `FOUNDRY_UNIFY_ALLOWED_ENVIRONMENTS` | `dev,staging,prod` | Environments this deployment may read and write. |
| `FOUNDRY_UNIFY_STORAGE_BACKEND` | `gcs` | `gcs` or `local`. |
| `FOUNDRY_UNIFY_GCS_BUCKET_TEMPLATE` | `rag-pipeline-{env}` | Bucket name. |
| `FOUNDRY_UNIFY_DOCLING_SERVE_URL` | `http://localhost:5001` | docling-serve base URL. |
| `FOUNDRY_UNIFY_DOCLING_TIMEOUT_SECONDS` | `300` | Time limit for one converted file. |
| `FOUNDRY_UNIFY_MAX_CONCURRENT_DOCUMENTS` | `2` | More requests get 503 with `Retry-After`. |
| `FOUNDRY_UNIFY_LOG_LEVEL` | `INFO` | Log level. |

Run one replica: the job registry that answers `processing` and `failed` is held in memory.

## Supply Chain Security

This project implements enterprise-grade supply chain security with a multi-tier package index strategy and centralized secrets management.

### Security Architecture

```text
┌─────────────────────────────────────────────────────────────────┐
│                    Package Index Priority                        │
├─────────────────────────────────────────────────────────────────┤
│  1. Google Assured OSS (SLSA Level 3) - Third-party packages    │
│  2. Internal Artifact Registry - Organization packages           │
│  3. PyPI (fallback) - Packages not in tier 1 or 2               │
└─────────────────────────────────────────────────────────────────┘
```

### Quick Start

```bash
# Run the setup script
./scripts/setup-supply-chain.sh

# Or manually configure
gcloud auth login
gcloud auth application-default login
pip install keyrings.google-artifactregistry-auth
```

### Package Indexes

| Index | SLSA Level | Purpose | Default |
|-------|------------|---------|---------|
| PyPI | - | Standard packages | Yes (default) |
| Google Assured OSS | 3 | Verified third-party packages | Opt-in |
| Internal Registry | 2+ | Organization-maintained packages | Opt-in |

**How It Works:**

By default, all packages resolve from PyPI. After configuring GCP authentication, you can opt-in specific packages to use Assured OSS by uncommenting entries in `pyproject.toml`:

```toml
[tool.uv.sources]
numpy = { index = "assured-oss" }
pandas = { index = "assured-oss" }
requests = { index = "assured-oss" }
```

**Why This Matters:**

- **SLSA Level 3**: Build integrity, provenance, and tamper-proof artifacts
- **Supply Chain Protection**: Reduced risk of dependency confusion attacks
- **Compliance**: Meets enterprise security and audit requirements
- **Graceful Fallback**: Works without authentication, opt-in when ready

### Secrets Management with Infisical

Secrets are managed via [Infisical](https://infisical.com/) instead of environment variables or GitHub Secrets.

**Local Development:**

```bash
# Login to Infisical
infisical login

# Initialize project connection
infisical init

# Run commands with secrets injected
infisical run --env=dev -- uv run python main.py

# Or export secrets to local file
infisical export --env=dev > .env.local
```

**CI/CD Integration:**

- GitHub Actions use Infisical's Machine Identity authentication
- Secrets are injected at runtime, never stored in repositories
- Environment mapping: `main` → `prod`, `develop` → `staging`, `*` → `dev`

### SBOM & Attestation

Software Bill of Materials (SBOM) is generated on every release:

```bash
# Generate SBOM locally
uv run cyclonedx-py environment -o sbom.json

# Verify package attestation
pip-audit --require-hashes
```

**Automated via CI:**

- CycloneDX SBOM generated in JSON and XML formats
- Attestation attached to GitHub releases
- Vulnerability scanning with OSV database

### Setup Instructions

1. **Run the setup script** (recommended):

   ```bash
   ./scripts/setup-supply-chain.sh
   ```

2. **Or configure manually**:

   **Google Cloud Authentication:**

   ```bash
   gcloud auth login
   gcloud auth application-default login
   pip install keyrings.google-artifactregistry-auth
   ```

   **Infisical Setup:**

   ```bash
   # Install Infisical CLI
   # macOS
   brew install infisical/get-cli/infisical

   # Linux
   curl -1sLf 'https://dl.cloudsmith.io/public/infisical/infisical-cli/setup.deb.sh' | sudo -E bash
   sudo apt-get install infisical

   # Connect to project
   infisical login
   infisical init
   ```

3. **Configure CI/CD secrets in Infisical:**

   - `GCP_SA_KEY_BASE64`: Base64-encoded GCP service account key
   - `CODECOV_TOKEN`: Codecov upload token (if using Codecov)
   - `SONAR_TOKEN`: SonarCloud token (if using SonarCloud)

### Required GCP Permissions

| Role | Purpose |
|------|---------|
| `roles/artifactregistry.reader` | Read from Assured OSS and internal registry |
| `roles/artifactregistry.writer` | Publish to internal registry (CI only) |

### Troubleshooting

**Q: Packages not found in Assured OSS?**

- UV automatically falls back to PyPI - no action needed
- Check available packages: [Assured OSS Supported Packages](https://cloud.google.com/assured-open-source-software/docs/supported-packages)

**Q: Authentication errors with Artifact Registry?**

- Run `gcloud auth application-default login` to refresh credentials
- Verify service account has `Artifact Registry Reader` role
- Check keyring is installed: `pip install keyrings.google-artifactregistry-auth`

**Q: Infisical connection issues?**

- Verify `.infisical.json` has correct `workspaceId`
- Check your Infisical organization permissions
- For CI: Ensure `INFISICAL_CLIENT_ID` and `INFISICAL_CLIENT_SECRET` are set

**Q: How to verify supply chain setup?**

```bash
# Test package index access
./scripts/setup-supply-chain.sh  # Re-run to verify all checks pass
```

## Development

### Setup Development Environment

```bash
# Install all dependencies including dev tools
uv sync --all-extras

# Setup pre-commit hooks
uv run pre-commit install

# Install Qlty CLI for unified code quality checks
curl https://qlty.sh | bash

# Run tests
uv run pytest -v

# Run with coverage
uv run pytest --cov=foundry_unify --cov-report=html

# Run all quality checks (using Qlty)
qlty check

# Or use pre-commit
uv run pre-commit run --all-files
```

### Code Quality Standards

All code must meet these requirements:

- **Formatting**: Ruff (88 char limit)
- **Linting**: Ruff with PyStrict-aligned rules (see below)
- **Type Checking**: BasedPyright strict mode
- **Testing**: Pytest with 80%+ coverage
- **Security**: Bandit + dependency scanning
- **Documentation**: Docstrings on all public APIs

**Unified Quality Tool**: This project uses [Qlty](https://qlty.sh) to consolidate all quality checks into a single fast tool. See [`.qlty/qlty.toml`](.qlty/qlty.toml) for configuration.

### PyStrict-Aligned Ruff Configuration

This project uses **PyStrict-aligned Ruff rules** for stricter code quality enforcement beyond standard Python linting:

| Rule | Category | Purpose |
|------|----------|---------|
| **BLE** | Blind except | Prevent bare `except:` clauses |
| **EM** | Error messages | Enforce descriptive error messages |
| **SLF** | Private access | Prevent access to private members |
| **INP** | Implicit packages | Require explicit `__init__.py` |
| **ISC** | Implicit concatenation | Prevent implicit string concatenation |
| **PGH** | Pygrep hooks | Advanced pattern-based checks |
| **RSE** | Raise statement | Proper exception raising |
| **TID** | Tidy imports | Clean import organization |
| **YTT** | sys.version | Safe version checking |
| **FA** | Future annotations | Modern annotation syntax |
| **T10** | Debugger | No debugger statements in production |
| **G** | Logging format | Safe logging string formatting |

These rules catch bugs that standard linting misses and enforce production-quality code patterns.

### Claude Code Standards

This project includes standardized Claude Code configuration via git subtree:

**Directory Structure**:
```
.claude/
├── claude.md          # Project-specific Claude guidelines
└── standard/          # Standard Claude configuration (git subtree)
    ├── CLAUDE.md      # Universal development standards
    ├── commands/      # Custom slash commands
    ├── skills/        # Reusable skills
    └── agents/        # Specialized agents
```

**Updating Standards**:
```bash
# Pull latest standards from upstream
./scripts/update-claude-standards.sh

# Or manually
git subtree pull --prefix .claude/standard \
    https://github.com/williaby/.claude.git main --squash
```

**What's Included**:
- Universal development best practices
- Response-Aware Development (RAD) system for assumption tagging
- Agent assignment patterns and workflow
- Security requirements and pre-commit standards
- Git workflow and commit conventions

**Project-Specific Overrides**: Edit `.claude/claude.md` for project-specific guidelines. See [`.claude/README.md`](.claude/README.md) for details.

### Running Tests

```bash
# Run all tests
uv run pytest -v

# Run specific test file
uv run pytest tests/unit/test_module.py -v

# Run with coverage report
uv run pytest --cov=foundry_unify --cov-report=term-missing

# Run tests in parallel
uv run pytest -n auto
```

### Quality Checks with Qlty

**Recommended**: Use Qlty CLI for unified code quality checks.

```bash
# Run all quality checks (fast!)
qlty check

# Run checks on only changed files (fastest)
qlty check --filter=diff

# Run specific plugins only
qlty check --plugin ruff --plugin pyright

# Auto-format code
qlty fmt

# View current configuration
qlty config show
```

**Qlty runs all these tools in a single pass:**

**Python Quality:**

- Ruff (linting + formatting)
- BasedPyright (type checking)
- Bandit (security scanning)

**Security & Secrets:**

- Gitleaks (secrets detection)
- TruffleHog (entropy-based secrets detection)
- OSV Scanner (dependency vulnerabilities)
- Semgrep (advanced SAST)

**File & Configuration:**

- Markdownlint (markdown linting)
- Yamllint (YAML linting)
- Prettier (JSON, YAML, Markdown formatting)
- Actionlint (GitHub Actions workflows)
- Shellcheck (shell script linting)

**Container & Infrastructure** (if Docker enabled):

- Hadolint (Dockerfile linting)
- Trivy (container security scanning)
- Checkov (infrastructure as code security)

**Code Quality Metrics:**

- Complexity analysis (cyclomatic, cognitive)
- Code smells detection
- Maintainability scoring

### Individual Tool Commands (if needed)

```bash
# Format code
uv run ruff format src tests

# Lint and auto-fix
uv run ruff check --fix src tests

# Type checking
uv run basedpyright src

# Security scanning
uv run bandit -r src

# Dependency vulnerabilities
qlty check --plugin osv_scanner
```

## Project Structure

```text
Unify/
├── src/foundry_unify/
│   ├── api/            # /v1 routes, health, error bodies, API key
│   ├── adapters/       # Storage (GCS, local) and the docling-serve client
│   ├── contracts/      # Input models and the DoclingDOM schema
│   ├── processing/     # docling output and transcripts to DoclingDOM
│   ├── routing/        # Which files to convert, with which options
│   ├── middleware/     # Correlation id, security headers, body limit
│   ├── core/           # Settings, error codes, exceptions
│   ├── service.py      # One document end to end
│   └── app.py          # Application factory (main.py is the ASGI entry)
├── tests/              # Unit and integration tests with recorded fixtures
├── docs/               # Documentation and planning
├── Dockerfile
└── docker-compose.yml
```

## Documentation

- **[CONTRIBUTING.md](CONTRIBUTING.md)**: How to contribute to the project
- **[docs/planning/adr/README.md](docs/planning/adr/README.md)**: Architecture Decision Records
- **[docs/planning/project-plan-template.md](docs/planning/project-plan-template.md)**: Project planning guide

### Writing Documentation

- Use Markdown for all documentation
- Include code examples for clarity
- Update README.md when adding major features
- Record architecture decisions in [docs/planning/adr/](docs/planning/adr/README.md)

## Testing

### Testing Policy

All new functionality must include tests:

- **Unit tests**: Test individual functions/classes
- **Integration tests**: Test component interactions
- **Coverage**: Maintain 80%+ coverage
- **Markers**: Use pytest markers (`@pytest.mark.unit`, `@pytest.mark.integration`)

### Test Guidelines

```bash
# Run all tests
uv run pytest -v

# Run only unit tests
uv run pytest -v -m unit

# Run only integration tests
uv run pytest -v -m integration

# Run with coverage requirements
uv run pytest --cov=foundry_unify --cov-fail-under=80
```

## Security

### Security-First Development

- Validate all inputs
- Use secure defaults
- Scan dependencies regularly
- Report vulnerabilities responsibly

### Reporting Security Issues

Please report security vulnerabilities to byronawilliams@gmail.com rather than using the public issue tracker.

See the [ByronWilliamsCPA Security Policy](https://github.com/ByronWilliamsCPA/.github/blob/main/SECURITY.md) for complete disclosure policy and response timelines.

## Contributing

Contributions are welcome! Please see [CONTRIBUTING.md](CONTRIBUTING.md) for:

- Development setup
- Code quality standards
- Testing requirements
- Git workflow and commit conventions
- Pull request process

### Quick Checklist Before Submitting PR

- [ ] Code follows style guide (Ruff format + lint)
- [ ] All tests pass with 80%+ coverage
- [ ] BasedPyright type checking passes
- [ ] Docstrings added for new public APIs
- [ ] CHANGELOG.md updated (if significant change)
- [ ] Commits follow conventional commit format

## Versioning

This project uses [Semantic Versioning](https://semver.org/):

- **MAJOR** version: Incompatible API changes
- **MINOR** version: Backwards-compatible functionality additions
- **PATCH** version: Backwards-compatible bug fixes

Current version: **0.1.0**

### Automated Releases with Semantic Release

This project uses [python-semantic-release](https://python-semantic-release.readthedocs.io/) for automated versioning based on [Conventional Commits](https://www.conventionalcommits.org/).

**How it works:**

1. **Commit messages determine version bumps:**
   - `fix:` commits trigger a **PATCH** release (1.0.0 → 1.0.1)
   - `feat:` commits trigger a **MINOR** release (1.0.0 → 1.1.0)
   - `BREAKING CHANGE:` in commit body or `!` after type triggers **MAJOR** release (1.0.0 → 2.0.0)

2. **On merge to main:**
   - Analyzes commits since last release
   - Determines appropriate version bump
   - Updates version in `pyproject.toml`
   - Generates/updates `CHANGELOG.md`
   - Creates Git tag and GitHub Release
   - Publishes to PyPI (if configured)

**Commit message examples:**

```bash
# Patch release (bug fix)
git commit -m "fix: resolve null pointer in data parser"

# Minor release (new feature)
git commit -m "feat: add CSV export functionality"

# Major release (breaking change)
git commit -m "feat!: redesign API for better ergonomics

BREAKING CHANGE: API has been redesigned for improved usability.
See migration guide in docs/migration/v2.0.0.md"
```

**Configuration:** See `[tool.semantic_release]` in `pyproject.toml` for settings.

## Template Maintenance

This project was generated from a cookiecutter template and is managed with cruft.

### Updating from Template

To sync with the latest template changes:

```bash
# Preview changes first
cruft diff

# Apply updates (recommended: use the wrapper script)
./scripts/cruft-update.sh

# Or use cruft directly (requires manual cleanup)
cruft update
python scripts/cleanup_conditional_files.py
```

### Important: Cruft Update Limitations

**Cruft only syncs file contents** - it does NOT re-run post-generation hooks that clean up conditional files.

When you change feature flags in `.cruft.json` (e.g., disabling `include_api_framework`), the corresponding files are NOT automatically removed. You must run the cleanup script:

```bash
# Check for orphaned files
python scripts/check_orphaned_files.py

# Remove orphaned files
python scripts/cleanup_conditional_files.py

# Or preview what would be removed
python scripts/cleanup_conditional_files.py --dry-run
```

### Conditional Files

Files that may need cleanup when features are disabled:

| Feature | Files to Remove |
|---------|-----------------|
| `include_api_framework: no` | `src/*/api/`, `src/*/middleware/` |
| `include_sentry: no` | `src/*/core/sentry.py` |
| `include_background_jobs: no` | `src/*/jobs/` |
| `include_caching: no` | `src/*/core/cache.py` |
| `include_docker: no` | `Dockerfile`, `docker-compose*.yml` |
| `use_mkdocs: no` | `mkdocs.yml`, `docs/` |

The CI pipeline includes automated checks for orphaned files to prevent this issue.

## License

MIT License - see [LICENSE](LICENSE) for details.

## Support

- **Issues**: [GitHub Issues](https://github.com/ByronWilliamsCPA/Unify/issues)
- **Discussions**: [GitHub Discussions](https://github.com/ByronWilliamsCPA/Unify/discussions)
- **Email**: byronawilliams@gmail.com

## Acknowledgments

Thank you to all contributors and the open-source community!

---

**Made with by [Byron Williams](https://github.com/williaby)**
