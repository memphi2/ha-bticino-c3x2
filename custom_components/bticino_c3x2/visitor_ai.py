"""Describe a visitor image in one sentence with the chosen AI Task entity.

Ported from ``bticino_c300x`` ``visitor_ai.py``. Nothing is sent while no
entity is chosen. A description runs beside the ring and the image, once per
visit.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import TYPE_CHECKING

from homeassistant.exceptions import HomeAssistantError

from .api import DOMAIN
from .stt_transcribe import one_line

if TYPE_CHECKING:
    from .coordinator import StationConfigEntry


CONF_AI_TASK_ENTITY = "ai_task_entity"
CONF_AI_INSTRUCTIONS = "ai_instructions"
MAX_INSTRUCTIONS = 1000
MAX_DESCRIPTION = 255
DESCRIBE_TIMEOUT = 30
TASK_NAME = "Visitor description"
DEFAULT_INSTRUCTIONS = (
    "This picture was taken by the camera of a door station when someone rang the "
    "doorbell. Describe in one short sentence of at most 120 characters who or what "
    "is at the door. Describe only what can be seen. Do not guess who a person is and "
    "do not name anyone. Answer with the sentence only, in the language with the code "
    '"{language}".'
)
_LOGGER = logging.getLogger(__name__)


def ai_task_entity(entry: StationConfigEntry) -> str | None:
    value = entry.options.get(CONF_AI_TASK_ENTITY)
    return value if isinstance(value, str) and value.startswith("ai_task.") else None


def description_text(value):
    return one_line(value, MAX_DESCRIPTION)


def snapshot_media_id(entry_id, name):
    """The media-source id of a stored visitor image."""
    return f"media-source://{DOMAIN}/snapshot/{entry_id}/{name}"


def instructions_for(hass, entry):
    """The user's instructions, or the built-in ones in Home Assistant's language."""
    custom = entry.options.get(CONF_AI_INSTRUCTIONS)
    if isinstance(custom, str) and custom.strip():
        return custom
    return DEFAULT_INSTRUCTIONS.format(language=hass.config.language or "en")


class VisitorDescriber:
    """One description per visit, stored in the visitor journal."""

    def __init__(self, hass, entry, journal, published):
        self.hass = hass
        self.entry = entry
        self.journal = journal
        self._published = published
        self.tasks = set()
        self._visits = set()
        self._warned = set()
        self.closed = False

    def snapshot_attached(self, visit):
        """Start the one description of a visit whose image has just been stored."""
        entity = ai_task_entity(self.entry)
        record = self.journal.records.get(visit)
        if (
            self.closed
            or entity is None
            or visit in self._visits
            or record is None
            or record["snapshot"] is None
            or record["description"]
        ):
            return
        # Forget visits the journal has dropped; one run per visit it still has.
        self._visits &= self.journal.records.keys()
        self._visits.add(visit)
        task = self.entry.async_create_background_task(
            self.hass,
            self._describe(visit, entity, record["snapshot"]["name"]),
            f"{DOMAIN}_visitor_description_{visit}",
        )
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def _describe(self, visit, entity, image):
        try:
            # Loaded only when used: AI Task is optional in Home Assistant.
            from homeassistant.components import ai_task

            async with asyncio.timeout(DESCRIBE_TIMEOUT):
                result = await ai_task.async_generate_data(
                    self.hass,
                    task_name=TASK_NAME,
                    entity_id=entity,
                    instructions=instructions_for(self.hass, self.entry),
                    attachments=[
                        {
                            "media_content_id": snapshot_media_id(
                                self.entry.entry_id, image
                            ),
                            "media_content_type": "image/jpeg",
                        }
                    ],
                )
        except TimeoutError:
            self._failed("timeout")
            return
        except (ImportError, KeyError):
            self._failed("ai_task_unavailable")
            return
        except HomeAssistantError as err:
            self._failed(f"refused:{type(err).__name__}")
            return
        except Exception as err:  # noqa: BLE001 - the entity is somebody else's code
            self._failed(f"error:{type(err).__name__}")
            return
        text = description_text(getattr(result, "data", None))
        if text is None:
            self._failed("no_text")
            return
        if self.closed or not self.journal.set_description(visit, text, time.time()):
            return
        self._warned.clear()
        self._published()

    def _failed(self, cause):
        """Warn once per cause until a description succeeds; never image or prompt."""
        if cause not in self._warned and not self.closed:
            self._warned.add(cause)
            _LOGGER.warning("C3X2 visitor image could not be described (%s)", cause)

    def close(self):
        self.closed = True
        for task in self.tasks:
            task.cancel()
