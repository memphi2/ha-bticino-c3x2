"""Decide whether a visitor said the expected phrase in a ring recording.

Ported from ``bticino_c300x`` (``ring_decision.py``, ``ring_capture_ledger.py``
and ``use_cases/ring_analysis.py``). The words come from the built-in
transcription in the recording's metadata file; no speech-to-text entity is
asked here. A recording counts for a minute and opens a door at most once.
"""

import json
import unicodedata
from datetime import UTC, datetime, timedelta
from threading import Lock

from homeassistant.exceptions import HomeAssistantError
from homeassistant.util.file import write_utf8_file_atomic

from .call_registry import entry_call_registry
from .capture_files import METADATA_NAME, failed, media_root, safe_path
from .capture_transcript import write_metadata
from .control import press_target
from .service_target import invalid
from .stt_transcribe import transcript_text
from .unit_platforms import unit_lock

MAX_AGE = timedelta(seconds=60)
MAX_USED = 256
_APOSTROPHES = frozenset("'’ʼ‘`´")
_RESERVATION = Lock()


def spoken_words(text):
    """The words of a text: case folded, without punctuation, single blanks.

    An apostrophe goes without a blank (it's, l'amico); every other
    punctuation mark or symbol separates words like a blank does.
    """
    folded = unicodedata.normalize(
        "NFKC", unicodedata.normalize("NFKC", text).casefold()
    )
    return " ".join(
        "".join(
            ""
            if char in _APOSTROPHES
            else " "
            if unicodedata.category(char)[0] in "PSZC"
            else char
            for char in folded
        ).split()
    )


def phrase_match(transcript, expected):
    """Whether the whole transcript is the phrase; more or fewer words never match."""
    phrase = spoken_words(expected)
    return bool(phrase) and spoken_words(transcript) == phrase


def _metadata(hass, requested):
    path = safe_path(
        hass, requested or media_root(hass) / METADATA_NAME, "capture_path"
    )
    if not path.name.endswith(".capture.json"):
        raise failed("path_wrong_type", field="capture_path", type=".capture.json")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as err:
        raise failed("capture_metadata_unreadable") from err
    if not isinstance(data, dict) or not isinstance(data.get("capture_id"), str):
        raise failed("capture_metadata_unreadable")
    return path, data


def _fresh(stamp, now):
    try:
        return timedelta(0) <= now - datetime.fromisoformat(stamp) <= MAX_AGE
    except (TypeError, ValueError):
        return False


def _used(hass, now):
    """The recordings used within the last minute and the file that lists them."""
    path = safe_path(
        hass, media_root(hass) / "analysis" / "used_captures.json", "used_captures.json"
    )
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        captures = {
            capture: used
            for capture, used in data["captures"].items()
            if _fresh(used, now)
        }
    except FileNotFoundError:
        captures = {}
    except (OSError, ValueError, TypeError, KeyError, AttributeError) as err:
        # Without its list a recording could open the door a second time.
        raise failed("used_captures_unreadable") from err
    return path, captures


def reserve(hass, capture_id):
    """Note the recording as used before the door is opened; False if it was."""
    with _RESERVATION:
        now = datetime.now(UTC)
        path, captures = _used(hass, now)
        if capture_id in captures:
            return False
        if len(captures) >= MAX_USED:
            raise failed("used_captures_full")
        captures[capture_id] = now.isoformat()
        _write_used(path, captures)
        return True


def release(hass, capture_id):
    """Take the note back: the door was not opened with this recording."""
    with _RESERVATION:
        path, captures = _used(hass, datetime.now(UTC))
        if captures.pop(capture_id, None) is not None:
            _write_used(path, captures)


def _write_used(path, captures):
    path.parent.mkdir(parents=True, exist_ok=True)
    write_utf8_file_atomic(
        str(path), json.dumps({"version": 1, "captures": captures}), private=True
    )


def decide(hass, expected, capture_path=None, decision_path=None):
    """Compare a fresh, unused recording with the phrase and write the decision."""
    target = safe_path(
        hass,
        decision_path or media_root(hass) / "analysis" / "decision.json",
        "decision_path",
    )
    if target.suffix.lower() != ".json":
        raise failed("path_wrong_type", field="decision_path", type=".json")
    now = datetime.now(UTC)
    reasons = []
    path, data = capture_path, {}
    try:
        path, data = _metadata(hass, capture_path)
    except HomeAssistantError:
        reasons.append("capture_metadata_unavailable")
    transcript = transcript_text(data.get("transcript")) or ""
    if data:
        if not _fresh(data.get("created_at"), now):
            reasons.append("capture_stale")
        if not transcript:
            # No speech-to-text entity is chosen, it failed, or nobody spoke.
            reasons.append("capture_not_transcribed")
        try:
            if data["capture_id"] in _used(hass, now)[1]:
                reasons.append("capture_already_used")
        except HomeAssistantError:
            reasons.append("capture_ledger_unavailable")
    said = phrase_match(transcript, expected)
    decision = {
        "created_at": now.isoformat(),
        "matched": said and not reasons,
        "phrase_match": said,
        "capture_guardrails_ok": not reasons,
        "capture_guardrail_reasons": reasons,
        "capture_id": data.get("capture_id"),
        "capture_path": str(path or ""),
        "capture_entry_id": data.get("entry_id"),
        "expected_phrase": expected,
        "transcript": transcript,
    }
    target.parent.mkdir(parents=True, exist_ok=True)
    write_metadata(target, decision)
    return decision["matched"], data


async def evaluate(
    hass,
    target,
    *,
    expected_phrase,
    capture_path=None,
    decision_path=None,
    unlock_on_match=False,
):
    """Write the decision and, if asked to, open the door of the unit that rang."""
    matched, data = await hass.async_add_executor_job(
        decide, hass, expected_phrase, capture_path, decision_path
    )
    if not (matched and unlock_on_match):
        return
    entry, unit_id = target.entry, target.unit_id
    if data.get("entry_id") != entry.entry_id:
        raise failed("ring_capture_other_station")
    rang = data.get("unit_id")
    if data.get("capture_mode") != "ring" or not isinstance(rang, str):
        raise invalid("ring_capture_unit_unknown")
    if unit_id is not None and rang != unit_id:
        raise invalid("ring_capture_other_unit")
    # The door of the unit that rang, never of a unit that rings later.
    registry = entry_call_registry(entry)
    unit = registry.unit(rang) if registry is not None else None
    lock = unit_lock(entry.runtime_data.data, unit) if unit is not None else None
    if lock is None:
        raise invalid("ring_capture_no_door")
    if await hass.async_add_executor_job(reserve, hass, data["capture_id"]):
        try:
            await press_target(hass, entry, lock)
        except HomeAssistantError as err:
            # With an unknown outcome the door may have opened.
            if err.translation_key != "command_outcome_unknown":
                await hass.async_add_executor_job(release, hass, data["capture_id"])
            raise
