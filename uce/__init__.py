"""UCE - Universal Conversion Engine.

Phase 1 core: document parsing, intermediate representation, and serialization.
"""

from .engine import convert_bytes, convert_file

__all__ = ["convert_bytes", "convert_file"]
