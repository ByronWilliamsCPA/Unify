"""Foundry Unify.

OCR orchestration and layout analysis service for the Foundry RAG pipeline
"""

from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version("foundry-unify")
except PackageNotFoundError:  # running from a source tree that was never installed
    __version__ = "0.0.0"
__author__ = "Byron Williams"
__email__ = "byronawilliams@gmail.com"

__all__ = [
    "__author__",
    "__email__",
    "__version__",
]
