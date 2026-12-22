"""Errors shown to the user carry a translation key the string files have."""

import json
from contextlib import contextmanager
from pathlib import Path

import pytest
from homeassistant.exceptions import HomeAssistantError

from custom_components.bticino_c3x2.api import DOMAIN

STRINGS = (
    Path(__file__).resolve().parents[1] / "custom_components" / DOMAIN / "strings.json"
)


def exception_messages():
    return {
        key: value["message"]
        for key, value in json.loads(STRINGS.read_text())["exceptions"].items()
    }


@contextmanager
def refused(key, error=HomeAssistantError, **placeholders):
    """Expect ``error`` with this translation key and its English message."""
    with pytest.raises(error) as raised:
        yield raised
    err = raised.value
    assert (err.translation_domain, err.translation_key) == (DOMAIN, key)
    assert key in exception_messages()
    assert (err.translation_placeholders or {}) == placeholders
