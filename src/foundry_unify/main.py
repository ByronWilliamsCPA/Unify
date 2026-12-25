"""ASGI entry point: ``uvicorn foundry_unify.main:app``."""

from foundry_unify.app import create_app

app = create_app()
