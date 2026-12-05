"""
Identifiers.
"""

import os
import time
import uuid


def uuid7() -> uuid.UUID:
    """
    A UUIDv7 (RFC 9562): the first 48 bits are the time in milliseconds, the rest is random, so new ids sort after old
    ones. Python 3.13 has no uuid.uuid7() (it arrives in 3.14).
    """
    milliseconds = time.time_ns() // 1_000_000
    random_bits = int.from_bytes(os.urandom(10), "big")  # 80 bits: 12 go after the version, 62 after the variant
    value = (
        (milliseconds & (2**48 - 1)) << 80
        | 0x7 << 76
        | ((random_bits >> 62) & 0xFFF) << 64
        | 0b10 << 62
        | (random_bits & (2**62 - 1))
    )
    return uuid.UUID(int=value)
