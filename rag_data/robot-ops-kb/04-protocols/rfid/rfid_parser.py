"""RFID parser skeleton.

Fill in frame boundaries, length semantics and checksum only after consulting
the exact RFID module protocol. This placeholder intentionally does not guess
a vendor-specific frame format.
"""

from dataclasses import dataclass


@dataclass
class ParseResult:
    ok: bool
    command: int | None = None
    payload: bytes = b""
    error: str | None = None


def parse_frame(frame: bytes) -> ParseResult:
    """Parse one complete frame according to the confirmed module protocol."""
    if not frame:
        return ParseResult(ok=False, error="empty frame")

    # TODO: validate header
    # TODO: validate length
    # TODO: validate checksum
    # TODO: extract command and payload
    return ParseResult(ok=False, error="protocol not configured")
