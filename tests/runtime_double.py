"""A stand-in for the entry's coordinator with its declared fields."""

from types import SimpleNamespace

# No intercom request of this entry, and no translated model names.
IDLE = {
    "intercom_pending": None,
    "intercom_call": None,
    "intercom_timeout": None,
    "intercom_ending": False,
    "equipment_labels": {},
}


def idle_runtime(**fields):
    # A feed without the station's intercom session.
    feed = SimpleNamespace(sessions=SimpleNamespace(kind=None, intercom=None))
    return SimpleNamespace(**{**IDLE, "feed": feed, **fields})
