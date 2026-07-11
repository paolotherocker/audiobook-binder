"""
audiobook_binder

Combine chapter-based audio files (MP3, M4A/M4B, AAC, FLAC, WAV, OGG,
Opus, WMA, and more) into a single M4A audiobook with embedded chapter
markers.
"""

from .core import main

__version__ = "1.0.0"
__all__ = ["main"]
