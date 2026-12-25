"""Stand-ins for docling-serve."""

from __future__ import annotations

from dataclasses import dataclass, field
from threading import Lock
from typing import TYPE_CHECKING, Any

from foundry_unify.contracts.docling import ConvertResponse

if TYPE_CHECKING:
    from foundry_unify.routing.conversion import ConversionOptions


@dataclass
class FakeConverter:
    """Returns canned responses by file name, or raises canned exceptions.

    Attributes:
        responses (dict[str, dict[str, Any] | Exception]): Response body or exception
            per file name.
        calls (list[tuple[str, bytes, ConversionOptions]]): Every conversion asked for.
        check_error (Exception | None): Raised by ``check`` when set.
    """

    responses: dict[str, dict[str, Any] | Exception] = field(default_factory=dict)
    calls: list[tuple[str, bytes, ConversionOptions]] = field(default_factory=list)
    check_error: Exception | None = None
    _lock: Lock = field(default_factory=Lock)

    def convert(
        self, file_name: str, content: bytes, options: ConversionOptions
    ) -> ConvertResponse:
        with self._lock:
            self.calls.append((file_name, content, options))
        response = self.responses[file_name]
        if isinstance(response, Exception):
            raise response
        return ConvertResponse.model_validate(response)

    def check(self) -> None:
        if self.check_error is not None:
            raise self.check_error
