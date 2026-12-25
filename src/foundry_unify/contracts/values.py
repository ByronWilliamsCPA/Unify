"""Cleaning of untrusted JSON values, shared by the input models and parsers."""

from __future__ import annotations


def valid_unicode(value: str) -> str:
    """Replace half surrogate pairs, which cannot be written as UTF-8.

    JSON may escape one half of a pair and Python accepts it, so without this a
    finished document would fail only when it is saved.

    Args:
        value (str): Text from JSON.

    Returns:
        str: The text with each half pair replaced by U+FFFD.
    """
    return value.encode("utf-16-le", "surrogatepass").decode("utf-16-le", "replace")


def text_or_none(value: object) -> str | None:
    """Keep a string that says something.

    Args:
        value (object): The raw JSON value.

    Returns:
        str | None: The text, or None when it is blank or not a string.
    """
    if not isinstance(value, str) or not value.strip():
        return None
    return valid_unicode(value)
