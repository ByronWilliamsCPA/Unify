---
title: "API Reference"
schema_type: common
status: published
owner: core-maintainer
purpose: "API documentation for Foundry Unify."
tags:
  - api
  - reference
---

Complete API documentation for Foundry Unify.

The HTTP routes are described in the [usage guide](guides/usage.md). A running service also serves its OpenAPI
schema at `/openapi.json` and an interactive page at `/docs`.

## Service

::: foundry_unify.app
    options:
      show_root_heading: true
      members_order: source

::: foundry_unify.service
    options:
      show_root_heading: true
      members_order: source

## Output schema

::: foundry_unify.contracts.output
    options:
      show_root_heading: true
      members_order: source

## Input models

::: foundry_unify.contracts.document
    options:
      show_root_heading: true
      members_order: source

::: foundry_unify.contracts.audio
    options:
      show_root_heading: true
      members_order: source

## Errors

::: foundry_unify.core.errors
    options:
      show_root_heading: true
      members_order: source

## Settings

::: foundry_unify.core.config
    options:
      show_root_heading: true
      members_order: source
