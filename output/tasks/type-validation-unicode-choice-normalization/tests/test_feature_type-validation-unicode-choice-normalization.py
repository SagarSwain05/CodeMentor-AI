import inspect

import click
import pytest


def _choice_with_normalization(choices, normalization):
    assert "unicode_normalization" in inspect.signature(click.Choice).parameters, (
        "Choice must expose unicode_normalization"
    )
    return click.Choice(choices, unicode_normalization=normalization)


def test_choice_matches_canonically_equivalent_unicode():
    choice = _choice_with_normalization(("café",), "NFC")
    assert choice("cafe\u0301") == "café"


def test_choice_supports_compatibility_normalization():
    choice = _choice_with_normalization(("1",), "NFKC")
    assert choice("①") == "1"


def test_choice_rejects_unknown_unicode_normalization():
    assert "unicode_normalization" in inspect.signature(click.Choice).parameters, (
        "Choice must expose unicode_normalization"
    )
    with pytest.raises(ValueError, match="unicode_normalization"):
        click.Choice(("yes",), unicode_normalization="BAD")
