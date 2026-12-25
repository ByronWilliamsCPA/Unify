"""The optional API key that guards ``/v1``."""

from __future__ import annotations

import hmac
from typing import TYPE_CHECKING, Annotated

from fastapi import Security
from fastapi.security import APIKeyHeader

from foundry_unify.core.errors import ErrorCode
from foundry_unify.core.exceptions import AuthenticationError

if TYPE_CHECKING:
    from collections.abc import Callable, Coroutine

    from pydantic import SecretStr

API_KEY_HEADER = "X-API-Key"

_api_key = APIKeyHeader(name=API_KEY_HEADER, auto_error=False)


def require_api_key(
    expected: SecretStr,
) -> Callable[[str | None], Coroutine[None, None, None]]:
    """Build the dependency that refuses requests without the key.

    Args:
        expected (SecretStr): The configured key.

    Returns:
        Callable[[str | None], Coroutine[None, None, None]]: A FastAPI dependency.
    """
    wanted = expected.get_secret_value().encode()

    async def check(
        provided: Annotated[str | None, Security(_api_key)] = None,
    ) -> None:
        # #CRITICAL: security: the comparison must not reveal how much of a guess was
        # right, and must not fail on a header with non-ASCII bytes.
        # #VERIFY: compare bytes in constant time. Starlette decodes headers as
        # latin-1, so encoding them that way restores what the caller sent.
        if provided is None or not hmac.compare_digest(
            provided.encode("latin-1"), wanted
        ):
            msg = f"A valid {API_KEY_HEADER} header is required"
            raise AuthenticationError(msg, error_code=ErrorCode.UNAUTHORIZED)

    return check
