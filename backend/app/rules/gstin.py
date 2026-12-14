"""GSTIN format and check digit.

A GSTIN is 15 characters: 2-digit state code, the holder's 10-character PAN, an entity
number (1-9, A-Z), the letter 'Z', and a check character computed from the first 14.
"""

import re

CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"  # value of a character = its index (0-35)
PATTERN = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$")


def check_char(first14: str) -> str:
    """Multiply each value by 1,2,1,2,...; add (p // 36) + (p % 36) for each product;
    the check value is (36 - total % 36) % 36."""
    total = 0
    for i, ch in enumerate(first14):
        p = CHARS.index(ch) * (2 if i % 2 else 1)
        total += p // 36 + p % 36
    return CHARS[(36 - total % 36) % 36]


def is_valid(gstin: str) -> bool:
    return bool(PATTERN.match(gstin)) and gstin[14] == check_char(gstin[:14])


def state_code(gstin: str) -> str:
    return gstin[:2]
