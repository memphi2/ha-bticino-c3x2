"""The actions on a ring: answer, hang up, reply, record and check a phrase.

Names, fields and checks follow ``bticino_c300x`` ``services.py``.
"""

from functools import partial

import probatio as vol
from homeassistant.auth.permissions.const import POLICY_CONTROL
from homeassistant.core import HomeAssistant, SupportsResponse, callback
from homeassistant.exceptions import HomeAssistantError, Unauthorized, UnknownUser
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er

from . import call_actions, reception, ring_capture, ring_decision
from .agent_client import PICTURE_RANGES
from .api import DOMAIN
from .contract_base import StationError
from .door_session import live_camera_unique_id
from .media_actions import media_action
from .next_ring import arm_next_ring, unlock_call
from .picture_profiles import storage_key
from .service_target import TARGET_FIELDS, invalid, resolve_service_target

_CALL_ID = vol.All(cv.string, vol.Length(min=1, max=64))
_MESSAGE = vol.All(
    cv.string, vol.Strip, vol.Length(min=1, max=call_actions.MAX_MESSAGE)
)


async def _authorize(hass, call, entry, camera_control):
    """The card's rule: control of the entrance camera. Files are for administrators."""
    user_id = call.context.user_id
    if not user_id:
        return
    user = await hass.auth.async_get_user(user_id)
    if user is None:
        raise UnknownUser(context=call.context)
    if user.is_admin:
        return
    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id(
        "camera", DOMAIN, live_camera_unique_id(entry)
    )
    entity = registry.async_get(entity_id) if entity_id else None
    if (
        not camera_control
        or entity is None
        or entity.disabled_by
        or not user.permissions.check_entity(entity_id, POLICY_CONTROL)
    ):
        raise Unauthorized(context=call.context)


def _picture_fields(data):
    if data.pop("reset", False):
        if "control" in data:
            raise vol.Invalid("Reset and adjustment are mutually exclusive")
        data["reset"] = True
    if "control" in data:
        value = data["value"]
        if (
            type(value) not in (int, float)
            or value not in PICTURE_RANGES[data["control"]]
        ):
            raise vol.Invalid("Value outside the selected control's range or step")
        data["value"] = int(value)
    return data


def _picture_error(key="picture_unavailable"):
    return HomeAssistantError(translation_domain=DOMAIN, translation_key=key)


# What the card tells apart: a setting the station kept, or a busy station.
# Either way it keeps its last values; anything else ends the controls.
_PICTURE_ERRORS = {
    "picture_not_applied": "picture_not_applied",
    "media_busy": "picture_busy",
}


async def _picture(hass, target, *, picture_session=None, **fields):
    stream = target.entry.runtime_data.door_stream
    if (
        not stream
        or not stream.picture_session
        or (picture_session is not None and stream.picture_session != picture_session)
        or stream.kind not in ("call", "view")
        or (target.unit_id is not None and not stream.shows(target.unit_id))
    ):
        raise _picture_error()
    session = stream.session
    if not session or not session.active or session.owner is None or session.tvcc:
        raise _picture_error()
    try:
        values = await session.client.camera_picture(session.owner, **fields)
    except StationError as err:
        raise _picture_error(
            _PICTURE_ERRORS.get(str(err), "picture_unavailable")
        ) from err
    if stream.session is not session or not session.active:
        raise _picture_error()
    if fields:
        entry = target.entry
        profile = getattr(stream, "picture_profile", "shared")
        key = storage_key(profile)
        saved = entry.options.get(key, {} if profile == "shared" else values)
        options = dict(entry.options)
        if fields.get("reset"):
            if profile == "shared":
                options.pop(key, None)
            else:
                # Day and Night each set their own values at a view: the
                # driver's ones as well, so that the other's do not stay.
                options[key] = dict(values)
        else:
            control = fields["control"]
            options[key] = {**saved, control: values[control]}
        if options != entry.options:
            hass.config_entries.async_update_entry(entry, options=options)
    return values


async def _answer(hass, target, **data):
    await call_actions.answer(target.entry, data.get("call_id"), target.unit_id)


async def _hang_up(hass, target, **data):
    await call_actions.hang_up(target.entry, data.get("call_id"), target.unit_id)


async def _reply(
    hass, target, *, message, call_id=None, tts_engine=None, language=None
):
    return await call_actions.reply(
        hass,
        target.entry,
        message,
        call_id,
        target.unit_id,
        engine=tts_engine,
        language=language,
    )


async def _capture(hass, target, **data):
    return await ring_capture.capture(
        hass, target.entry, unit_id=target.unit_id, **data
    )


async def _notify(hass, target, *, message, wake=False):
    panel = getattr(target.entry.runtime_data, "smart_home", None)
    if panel is None:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="panel_unavailable"
        )
    await panel.notify(message, wake)


async def _evaluate(hass, target, **data):
    await ring_decision.evaluate(hass, target, **data)


async def _handle(hass, action, camera_control, call):
    target = resolve_service_target(hass, call)
    await _authorize(hass, call, target.entry, camera_control)
    data = {key: value for key, value in call.data.items() if key not in TARGET_FIELDS}
    if action is unlock_call:
        button = call.data.get("entity_id")
        if isinstance(button, list) and len(button) == 1:
            button = button[0]
        if not isinstance(button, str) or not button.startswith("button."):
            raise invalid("target_unsupported")
        data["button"] = button
    if action is unlock_call and call.context.user_id:
        user = await hass.auth.async_get_user(call.context.user_id)
        if not user or not user.permissions.check_entity(
            data["button"], POLICY_CONTROL
        ):
            raise Unauthorized(context=call.context)
    if action is reception.receive:
        data["context"] = call.context
    return await action(hass, target, **data)


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register station actions once, independently of loaded entries."""
    for name, action, camera_control, response, fields in (
        *(
            (
                f"{verb}_{name}",
                partial(media_action, kind=kind),
                True,
                SupportsResponse.NONE,
                {
                    vol.Optional("duration_seconds", default=30): vol.All(
                        vol.Coerce(int), vol.Range(min=1, max=600)
                    )
                }
                if verb == "start"
                else {},
            )
            for verb in ("start", "stop")
            for name, kind in (("live_view", "view"), ("home_call", "home_call"))
        ),
        (
            "unlock_call",
            unlock_call,
            True,
            SupportsResponse.NONE,
            {vol.Required("call_id"): _CALL_ID},
        ),
        (
            "arm_next_ring",
            arm_next_ring,
            False,
            SupportsResponse.NONE,
            {
                vol.Optional("minutes", default=5): vol.All(
                    vol.Coerce(float), vol.In(range(31)), vol.Coerce(int)
                )
            },
        ),
        (
            "panel_message",
            _notify,
            False,
            SupportsResponse.NONE,
            {
                vol.Required("message"): vol.All(
                    cv.string, vol.Strip, vol.Length(min=1, max=48)
                ),
                vol.Optional("wake", default=False): cv.boolean,
            },
        ),
        (
            "camera_picture",
            _picture,
            True,
            SupportsResponse.OPTIONAL,
            {
                vol.Optional("picture_session"): vol.Match(r"^[0-9a-f]{24}$"),
                vol.Inclusive("control", "setting"): vol.In(tuple(PICTURE_RANGES)),
                vol.Inclusive("value", "setting"): object,
                vol.Optional("reset"): bool,
            },
        ),
        (
            "answer_call",
            _answer,
            True,
            SupportsResponse.NONE,
            {vol.Optional("call_id"): _CALL_ID},
        ),
        (
            "hangup_call",
            _hang_up,
            True,
            SupportsResponse.NONE,
            {vol.Optional("call_id"): _CALL_ID},
        ),
        (
            "reply_to_call",
            _reply,
            True,
            SupportsResponse.OPTIONAL,
            {
                vol.Optional("call_id"): _CALL_ID,
                vol.Required("message"): _MESSAGE,
                vol.Optional("tts_engine"): cv.entity_domain("tts"),
                vol.Optional("language"): cv.string,
            },
        ),
        (
            "receive_visitor",
            reception.receive,
            False,
            SupportsResponse.OPTIONAL,
            {
                vol.Required("call_id"): _CALL_ID,
                vol.Required("pipeline_id"): vol.All(str, vol.Length(min=1, max=64)),
                vol.Required("greeting"): _MESSAGE,
                vol.Required("phrase"): vol.All(_MESSAGE, vol.Match(r"(?s).*\w")),
                vol.Required("reply"): _MESSAGE,
                vol.Required("fallback"): _MESSAGE,
                vol.Optional("listen_seconds", default=8): vol.All(
                    vol.Coerce(int), vol.Range(min=2, max=15)
                ),
            },
        ),
        (
            "capture_doorbell_call",
            _capture,
            False,
            SupportsResponse.OPTIONAL,
            {
                vol.Optional("capture_mode", default="ring"): vol.In(
                    ring_capture.MODES
                ),
                vol.Optional("call_id"): _CALL_ID,
                vol.Optional("output_path"): cv.string,
                vol.Optional(
                    "duration_seconds", default=ring_capture.DEFAULT_SECONDS
                ): vol.All(
                    vol.Coerce(int),
                    vol.Range(
                        min=ring_capture.MIN_SECONDS, max=ring_capture.MAX_SECONDS
                    ),
                ),
                vol.Optional("include_audio", default=True): cv.boolean,
                vol.Optional("wav_output_dir"): cv.string,
                vol.Optional("announcement_path"): cv.string,
            },
        ),
        (
            "evaluate_ring_analysis",
            _evaluate,
            False,
            SupportsResponse.NONE,
            {
                vol.Required("expected_phrase"): cv.string,
                vol.Optional("capture_path"): cv.string,
                vol.Optional("decision_path"): cv.string,
                vol.Optional("unlock_on_match", default=False): cv.boolean,
            },
        ),
    ):
        schema = vol.Schema(
            vol.All({**TARGET_FIELDS, **fields}, vol.AtLeastOne(*cv.TARGET_ID_KEYS))
        )
        if name == "camera_picture":
            schema = vol.Schema(vol.All(schema, _picture_fields))
        hass.services.async_register(
            DOMAIN,
            name,
            partial(_handle, hass, action, camera_control),
            schema,
            supports_response=response,
        )
