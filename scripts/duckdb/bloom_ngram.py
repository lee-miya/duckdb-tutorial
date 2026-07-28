"""
Bloom-filter helpers for character n-gram substring prefiltering.

Signature stored as little-endian UBIGINT limbs packed into bytes (BLOB).
"""

from __future__ import annotations

import struct
from array import array


def iter_ngrams(text: str, n: int = 3) -> list[str]:
    if n <= 0:
        raise ValueError("n must be positive")
    if len(text) < n:
        return []
    return [text[i : i + n] for i in range(len(text) - n + 1)]


def _fnv1a_u32(data: str, salt: int) -> int:
    h = (0x811C9DC5 ^ (salt & 0xFFFFFFFF)) & 0xFFFFFFFF
    for ch in data:
        h ^= ord(ch) & 0xFFFF
        h = (h * 0x01000193) & 0xFFFFFFFF
    return h


def _bit_index(gram: str, salt: int, m_bits: int) -> int:
    return _fnv1a_u32(gram, salt) % m_bits


def bloom_from_text(
    text: str,
    *,
    n: int = 3,
    m_bits: int = 1024,
    k: int = 3,
) -> bytes:
    if m_bits % 64 != 0:
        raise ValueError("m_bits must be multiple of 64")
    limbs_n = m_bits // 64
    bits = array("Q", [0] * limbs_n)
    length = len(text)
    if length >= n:
        grams = {text[i : i + n] for i in range(length - n + 1)}
        for gram in grams:
            for salt in range(k):
                idx = _bit_index(gram, salt, m_bits)
                bits[idx // 64] |= 1 << (idx % 64)
    return struct.pack(f"<{limbs_n}Q", *bits)


def unpack_limbs(blob: bytes, limbs_n: int) -> tuple[int, ...]:
    return struct.unpack(f"<{limbs_n}Q", blob)


def bloom_blob_may_contain(
    blob: bytes,
    needle: str,
    *,
    n: int = 3,
    m_bits: int = 1024,
    k: int = 3,
) -> bool:
    grams = iter_ngrams(needle, n)
    if not grams:
        return True
    limbs = unpack_limbs(blob, m_bits // 64)
    for gram in grams:
        for salt in range(k):
            idx = _bit_index(gram, salt, m_bits)
            if (limbs[idx // 64] & (1 << (idx % 64))) == 0:
                return False
    return True


def required_bit_masks(needle: str, n: int, m_bits: int, k: int) -> list[int]:
    """Per-limb OR masks of bits that must be set for needle's n-grams."""
    limbs_n = m_bits // 64
    masks = [0] * limbs_n
    grams = iter_ngrams(needle, n)
    if not grams:
        return masks
    for gram in grams:
        for salt in range(k):
            idx = _bit_index(gram, salt, m_bits)
            masks[idx // 64] |= 1 << (idx % 64)
    return masks
