---
title: "ADR-008: API key, strict identifiers, no SSRF or rate-limit middleware"
schema_type: planning
status: published
owner: core-maintainer
purpose: "Record the security controls on the HTTP API and the template controls that were left out."
tags:
  - adr
  - security
  - decisions
component: Development-Tools
source: "Review of the template middleware, 2026-12-25"
---

- **Status**: Accepted
- **Date**: 2026-12-25

## Context

The spec does not mention authentication. `POST /v1/process` uses compute and writes to a shared bucket, and the caller
picks the environment. The project template brings two controls that look relevant but do not fit:

- Its SSRF middleware inspects query strings for URLs. Unify's API accepts no URL.
- Its rate limiter allows 60 requests per minute per client address, health checks included. All traffic comes from one
  orchestrator, so a normal batch would be throttled, and a probe could be refused.

The real input risk is elsewhere. `trace_id` and file names from other services become object keys and local paths.

## Decision

- **API key, required with cloud storage.** When `api_key` is set, every `/v1` route requires it in `X-API-Key`,
  compared in constant time. Health routes stay open. With the `gcs` backend the service refuses to start without a key,
  unless `allow_unauthenticated` is set. With the `local` backend the key is optional, and without one the service logs
  a warning at startup.
- **Environment allow-list.** A deployment refuses an `env` it is not configured for (`ENVIRONMENT_NOT_ALLOWED`).
- **Strict identifiers.** `trace_id` must match a fixed pattern. Every storage path is built in one place, which rejects
  separators, dot segments and control characters.
- **Size limits** on request bodies, metadata, source files and docling-serve responses.
- **The docling-serve address comes from settings only.** It may not contain credentials.
- **Limit concurrency, not request rate.** docling-serve is the scarce resource ([ADR-006](adr-006-jobs-and-idempotency.md)).
- Do not install the SSRF and rate-limit middleware.

## Alternatives considered

- **An optional key everywhere, with a startup warning.** This was the first decision. It made the open state the default:
  a secret that resolved to nothing exposed the production bucket, and only a log line said so.
- **A key mandatory everywhere.** It blocks local use, where nothing shared is at risk.
- **Identity tokens or mutual TLS.** Better where the platform offers them. They need a decision on the platform, which
  has not been made.
- **Keep the rate limiter with higher limits.** It would protect nothing that the concurrency limit does not.

## Consequences

- A deployment without a key is open to its network, so one on cloud storage has to ask for that explicitly.
- Replacing a key needs a restart, and there is only one key at a time.
- Rate limits against abuse, if ever needed, belong in the gateway in front of Unify.
