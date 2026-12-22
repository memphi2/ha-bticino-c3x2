"""Entity names, icons and errors come from the string files, in both languages."""

import json
import re
import string
from pathlib import Path
from types import SimpleNamespace

import yaml
from homeassistant.helpers import selector

from custom_components.bticino_c3x2 import (
    assist,
    number,
    repair_issues,
    sensor,
    services,
)

ROOT = Path(__file__).resolve().parents[1] / "custom_components" / "bticino_c3x2"


def _json(name):
    return json.loads((ROOT / name).read_text(encoding="utf-8"))


def test_no_text_has_a_key_twice():
    def unique(pairs):
        keys = [key for key, _ in pairs]
        assert len(keys) == len(set(keys)), sorted(
            key for key in set(keys) if keys.count(key) > 1
        )
        return dict(pairs)

    for name in ("strings.json", "translations/en.json", "translations/de.json"):
        json.loads((ROOT / name).read_text(encoding="utf-8"), object_pairs_hook=unique)


def _keys(value):
    if not isinstance(value, dict):
        return None
    return {key: _keys(item) for key, item in value.items()}


def _placeholders(value, path=()):
    if isinstance(value, dict):
        for key, item in value.items():
            yield from _placeholders(item, (*path, key))
    else:
        assert value.strip(), path
        names = {field for _, field, _, _ in string.Formatter().parse(value) if field}
        yield path, names


def test_english_is_the_strings_file_and_german_has_every_text():
    strings = (ROOT / "strings.json").read_bytes()
    assert (ROOT / "translations" / "en.json").read_bytes() == strings
    english, german = json.loads(strings), _json("translations/de.json")
    assert german.keys() == english.keys()
    for section in english:
        assert _keys(german[section]) == _keys(english[section])
        # Each translation fills the same placeholders as the English text.
        assert dict(_placeholders(german[section])) == dict(
            _placeholders(english[section])
        )


def _source():
    return "\n".join(path.read_text() for path in ROOT.glob("*.py"))


def test_every_raised_error_has_a_message_and_every_message_is_raised():
    messages = set(_json("strings.json")["exceptions"])
    raised = set(
        re.findall(
            r'translation_domain=DOMAIN,\s*translation_key="([a-z_]+)"', _source()
        )
    )
    raised |= set(re.findall(r'\b(?:invalid|failed)\(\s*"([a-z_]+)"', _source()))
    raised |= set(re.findall(r'\b_error\(\s*\w+,\s*"([a-z_]+)"', _source()))
    # Keys chosen at run time.
    raised |= {"station_unverified", "picture_unavailable"}
    raised |= set(services._PICTURE_ERRORS.values())
    raised |= {key for key, _ in assist.LACKING.values()}
    raised |= repair_issues.CONNECTION_PROBLEMS | {"station_error"}
    assert raised == messages


def test_every_entity_key_has_a_name():
    entity = _json("strings.json")["entity"]
    named = {key for platform in entity.values() for key in platform}
    literal = set(re.findall(r'_attr_translation_key = "([a-z_]+)"', _source()))
    literal |= {"open_door", "staircase_light"}
    literal |= set(sensor.METRIC_DESCRIPTIONS) | set(number.VOLUMES)
    assert literal <= named
    assert set(number.VOLUMES) <= set(entity["number"])
    for key in ("open_door", "staircase_light"):
        assert "{target}" in entity["button"][key]["name"]


def test_icons_belong_to_named_entities_and_the_service():
    icons = _json("icons.json")
    entity = _json("strings.json")["entity"]
    for platform, keys in icons["entity"].items():
        for key, icon in keys.items():
            assert key in entity[platform], (platform, key)
            assert re.fullmatch(r"mdi:[a-z0-9-]+", icon["default"])
    services = yaml.safe_load((ROOT / "services.yaml").read_text())
    assert set(icons["services"]) == set(services)
    # The card tells locks and lights apart by these keys, not by the icon.
    assert icons["entity"]["button"]["door"]["default"] == "mdi:door-open"
    assert icons["entity"]["button"]["open_door"]["default"] == "mdi:door-open"
    assert icons["entity"]["button"]["staircase_light"]["default"] == "mdi:lightbulb"
    # No entity sets its icon in code.
    assert "_attr_icon" not in _source()


def flatten_sections(page):
    return {
        section: {
            k: v
            for block in (page, *page.get("sections", {}).values())
            for k, v in block.get(section, {}).items()
        }
        for section in ("data", "data_description")
    }


def test_every_option_identifies_its_default_in_both_languages():
    device_fields = {
        "station_photo_seconds",
        "station_jpeg_quality",
        "stream_gop",
        "stream_qp_max",
        "picture_size",
        "stream_fps",
        "stream_bitrate",
        "station_patches",
        "internet_check",
        "free_channel",
        "door_hum_filter",
        "door_noise_mode",
        "door_voice_mode",
        "door_level_mode",
        "door_disable_cng",
        "door_duplex",
        "door_disable_postfilter",
    }
    for path, ha, device in (
        ("strings.json", "Default", "Device default"),
        ("translations/de.json", "Standard", "Gerätestandard"),
    ):
        texts = _json(path)
        for group in ("config", "options"):
            for key, step in texts[group]["step"].items():
                for section in step.get("sections", {}).values():
                    assert section["description"].startswith((ha, device))
                step = flatten_sections(step)
                for field in step.get("data", {}):
                    description = step["data_description"][field]
                    expected = device if field in device_fields else ha
                    assert (
                        description.startswith(expected + " ")
                        and "HA-Standard" not in description
                        and "HA default" not in description
                    ), field
        for key, step in texts["options"]["step"].items():
            for field, description in step.get("data_description", {}).items():
                if key in texts["config"]["step"]:
                    assert (
                        texts["config"]["step"][key]["data_description"][field]
                        == description
                    )
        pages = {k: flatten_sections(v) for k, v in texts["options"]["step"].items()}
        # Without a device choice the gain and noise strength name no device value.
        for field in ("door_gain_db", "door_noise_reduction_db"):
            text = pages["door_sound"]["data_description"][field]
            assert text.startswith(ha + " ") and device not in text, field
        for key, label in pages["audio_expert"]["data"].items():
            origin = (
                ("Gerät" if path.endswith("de.json") else "Device")
                if key in device_fields
                else "HA"
            )
            assert label.endswith(f" · {origin}")
        for field in (
            "door_hum_filter",
            "door_noise_mode",
            "door_voice_mode",
            "door_level_mode",
        ):
            choices = texts["selector"][field]["options"]
            default = "station" if field == "door_noise_mode" else "off"
            assert device in choices[default]
            assert all(
                "HA-Standard" not in label and "HA default" not in label
                for label in choices.values()
            )


def test_audio_recommendations_match_the_new_entry_in_both_languages():
    from custom_components.bticino_c3x2.audio_options import PAGES, recommended_audio
    from custom_components.bticino_c3x2.door_sound import CHOICES

    settings = recommended_audio()
    for path, marker, on, off in (
        ("strings.json", "Default", "On", "Off"),
        ("translations/de.json", "Standard", "Ein", "Aus"),
    ):
        texts = _json(path)
        for area, fields in PAGES.items():
            for field in fields:
                tip = flatten_sections(texts["options"]["step"][area])[
                    "data_description"
                ][field]
                value = settings[field]
                if field in CHOICES:
                    labels = texts["selector"][field]["options"]
                    label = labels[value].split(" (")[0].split(" · ")[0]
                    assert label in tip.split(". ")[0]
                    assert marker.lower() in labels[value].lower()
                else:
                    label = (
                        (on if value else off) if type(value) is bool else f"{value} dB"
                    )
                    assert tip.split(". ")[0].endswith(" " + label)


def test_every_trigger_field_has_a_label():
    import asyncio

    from custom_components.bticino_c3x2 import device_trigger as trigger

    fields = set()
    for kind in trigger.TYPES:
        capabilities = asyncio.run(
            trigger.async_get_trigger_capabilities(None, {"type": kind})
        )
        for field, validator in capabilities["extra_fields"].schema.items():
            fields.add(str(field))
            if isinstance(validator, trigger.SelectSelector):
                key = validator.config["translation_key"]
                labels = _json("strings.json")["selector"][key]["options"]
                options = set(validator.config["options"])
                if key == "event_source":
                    assert kind in trigger.SOURCES
                    assert options == set(trigger.SOURCES[kind])
                    assert labels.keys() == set().union(*trigger.SOURCES.values())
                else:
                    assert labels.keys() == options
    for name in ("strings.json", "translations/en.json", "translations/de.json"):
        texts = _json(name)["device_automation"]
        assert set(texts["extra_fields"]) == fields
        assert set(texts["trigger_type"]) == set(trigger.TYPES)


def test_session_errors_have_translated_sensor_states():
    from custom_components.bticino_c3x2.session_diagnostics import SESSION_ERRORS

    for language in ("en", "de"):
        errors = _json(f"translations/{language}.json")["entity"]["sensor"][
            "active_session"
        ]["state_attributes"]["last_session_error"]["state"]
        assert set(SESSION_ERRORS) == set(errors)
        assert all(errors.values())


def test_session_fields_and_values_are_translated():
    from custom_components.bticino_c3x2 import session_diagnostics as session

    sensors = _json("strings.json")["entity"]["sensor"]
    fields = sensors["active_session"]["state_attributes"]
    assert session.SessionDiagnostics().attributes().keys() <= fields.keys()
    assert set(session._SCS_LABELS.values()) == set(fields["scs_context"]["state"])
    assert session._STAGES == set(fields["last_error_stage"]["state"])


def test_service_fields_and_choices_are_translated():
    texts = _json("strings.json")
    actions = yaml.safe_load((ROOT / "services.yaml").read_text())
    registered = {}

    def register(domain, name, handler, schema, **options):
        registered[name] = schema

    services.async_setup_services(
        SimpleNamespace(services=SimpleNamespace(async_register=register))
    )
    assert actions.keys() == registered.keys() == texts["services"].keys()
    for service, schema in actions.items():
        fields = schema.get("fields", {})
        assert fields.keys() == texts["services"][service].get("fields", {}).keys()
        data = {"device_id": "station"}
        for name, field in fields.items():
            validate = selector.selector(field["selector"])
            if "default" in field:
                validate(field["default"])
            if field.get("required"):
                data[name] = "example"
        normalized = registered[service](data)
        assert {k: v for k, v in normalized.items() if k not in data} == {
            k: v["default"] for k, v in fields.items() if "default" in v
        }

        labels = texts["services"][service]
        for field, spec in fields.items():
            assert labels["fields"][field]["name"]
            if select := spec.get("selector", {}).get("select"):
                key = select["translation_key"]
                assert set(select["options"]) == set(texts["selector"][key]["options"])
