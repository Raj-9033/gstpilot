import pytest

from app.rules.gstin import check_char, is_valid

# Publicly documented example GSTINs (GST portal / tax guides) with correct check characters.
KNOWN_VALID = ["27AAPFU0939F1ZV", "29AAGCB7383J1Z4"]


@pytest.mark.parametrize("g", KNOWN_VALID)
def test_known_valid(g):
    assert is_valid(g)


@pytest.mark.parametrize("g", KNOWN_VALID)
def test_every_wrong_check_char_rejected(g):
    for c in "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        assert is_valid(g[:14] + c) == (c == g[14])


@pytest.mark.parametrize("bad", ["", "27AAPFU0939F1Z", "27AAPFU0939F1ZVX", "27aapfu0939f1zv",
                                 "2XAAPFU0939F1ZV", "27AAPFU0939F0ZV", "27AAPFU0939F1YV"])
def test_bad_format(bad):
    assert not is_valid(bad)


def test_single_digit_typo_caught():
    g = KNOWN_VALID[0]
    typo = g[:7] + ("1" if g[7] != "1" else "2") + g[8:]
    assert check_char(typo[:14]) != g[14]
