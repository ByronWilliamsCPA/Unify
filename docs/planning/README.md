---
title: "Project Planning Documents"
schema_type: planning
status: published
owner: core-maintainer
purpose: "Index of project planning documentation."
tags:
  - planning
  - documentation
component: Context
source: "Project initialization"
---

Planning documents for Unify (package `foundry_unify`). The approved
[design spec](https://github.com/williaby/image-preprocessing-detector/blob/main/docs/superpowers/specs/2026-05-05-foundry-unify-design.md)
is the authority on intent. These documents record what this repository builds and where it differs.

## Documents

| Document | Answers | Update it when |
| --- | --- | --- |
| [Project plan](PROJECT-PLAN.md) | What is done, what is next, what is blocked, what changed from the original plan | A task is merged, or a question is answered |
| [Vision and scope](project-vision.md) | Why Unify exists and what it will not do | The scope changes |
| [Technical specification](tech-spec.md) | How the service behaves: API, input, output, settings | Behaviour changes |
| [Roadmap](roadmap.md) | Why the phases are in this order | A phase moves |
| [Decision records](adr/README.md) | Why a choice was made | A decision is made or replaced |

`project-plan-template.md` is the empty template from the project generator. It is not part of the site.

## Rules

- State facts. Mark anything inferred or assumed.
- Check a task only when it is merged to `main`.
- Link to code for field lists. Do not copy them.
- When code and these documents disagree, fix one of them in the same pull request.

These files are not covered by the front matter hook, which skips `docs/planning/`. They follow the same format, and
`mkdocs build --strict` checks their links.
