"""Manage local buttons and entrance assignments from the options menu."""

from dataclasses import replace

import probatio as vol
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.selector import SelectSelector, TextSelector

from .api import DOMAIN
from .equipment import equipment_identifier, inventory_labels
from .manual import (
    KINDS,
    LINKS,
    MANUAL,
    MAX_FUNCTIONS,
    apply_functions,
    check_target,
    choices,
    function,
    reference,
)
from .unit_entity import unit_unique_id
from .unit_platforms import unit_lock


def dropdown(values):
    return SelectSelector(
        {"options": [{"value": key, "label": label} for key, label in values.items()]}
    )


def button_ids(entry):
    runtime = entry.runtime_data
    locks = {u.id: unit_lock(runtime.data, u) for u in runtime.units.units.values()}
    ids = {
        ("button", unit_unique_id(entry, key, "door")) for key, t in locks.items() if t
    }
    ids.update(
        ("event", unit_unique_id(entry, key, "door_event"))
        for key, t in locks.items()
        if t
    )
    ids.update(
        ("button", f"{entry.unique_id}_{t.kind}_{t.module_id}")
        for t in runtime.data.targets
        if t not in locks.values()
    )
    return ids


class InventoryFlow:
    """Keep edits in HA. Always validate against the current entry."""

    def _inventory_ready(self):
        runtime = getattr(self.config_entry, "runtime_data", None)
        return (
            runtime
            and runtime.last_update_success
            and runtime.data.inventory
            and not runtime.modules_stale
        )

    async def _save_inventory(self, items, links):
        for key, value in ((MANUAL, items), (LINKS, links)):
            self._stage({key: value} if value else {}, () if value else (key,))
        return await self.async_step_inventory()

    def _preview_inventory(self):
        status = self.config_entry.runtime_data.data
        base = replace(
            status,
            manual=(),
            assignments={},
            targets=tuple(t for t in status.targets if t not in status.manual),
            equipment=tuple(t for t in status.equipment if t not in status.manual),
        )
        return apply_functions(base, self._area_options)

    async def _apply_inventory(self, opts):
        if not self._inventory_ready():
            return self.async_abort(reason="inventory_unavailable")
        entry = self.config_entry
        previous = button_ids(entry)
        before = entry.runtime_data.data
        removed = {
            equipment_identifier(entry, t) for t in before.manual if t.kind == "BNOT"
        }
        self.hass.config_entries.async_update_entry(entry, options=opts)
        if (
            await self.hass.config_entries.async_reload(entry.entry_id)
            and self._inventory_ready()
        ):
            current = entry.runtime_data.data
            devices = dr.async_get(self.hass)
            present = {
                equipment_identifier(entry, t)
                for t in current.equipment
                if t.kind == "BNOT"
            }
            for identifier in removed - present:
                device = devices.async_get_device_by_identifier(
                    identifier, entry.entry_id
                )
                if device:
                    devices.async_remove_device(device.id)
            # Remove only buttons and events displaced by this edit.
            registry = er.async_get(self.hass)
            for domain, unique in previous - button_ids(entry):
                entity = registry.async_get_entity_id(domain, DOMAIN, unique)
                if (
                    entity
                    and registry.async_get(entity).config_entry_id == entry.entry_id
                ):
                    registry.async_remove(entity)
        return self.async_create_entry(data=None)

    async def async_step_manual_functions(self, user_input=None):
        if not self._inventory_ready():
            return self.async_abort(reason="inventory_unavailable")
        items = self._area_options.get(MANUAL, [])
        labels = await inventory_labels(self.hass)
        values = {"add": labels["add"]}
        for item in items:
            t = function(item)
            values[reference(t)] = f"{t.name} · {labels[KINDS[t.kind]]} · {t.address}"
        if user_input is not None:
            selection = user_input["function"]
            self._editing = next(
                (i for i in items if reference(function(i)) == selection), None
            )
            if selection != "add" and not self._editing:
                return self.async_abort(reason="inventory_changed")
            return await self.async_step_manual_function()
        return self.async_show_form(
            step_id="manual_functions",
            data_schema=vol.Schema(
                {vol.Required("function", default="add"): dropdown(values)}
            ),
        )

    async def async_step_manual_function(self, user_input=None):
        if not self._inventory_ready():
            return self.async_abort(reason="inventory_unavailable")
        entry = self.config_entry
        items = list(self._area_options.get(MANUAL, []))
        links = dict(self._area_options.get(LINKS, {}))
        old = self._editing
        errors = {}
        if old and old not in items:
            return self.async_abort(reason="inventory_changed")
        if user_input is not None:
            index = items.index(old) if old else len(items)
            if old:
                items.pop(index)
            try:
                target = None
                if not (old and user_input.get("remove")):
                    target = function(user_input)
                    if len(items) >= MAX_FUNCTIONS:
                        raise ValueError("function_limit")
                    check_target(
                        target, entry.runtime_data.data, [function(i) for i in items]
                    )
                    items.insert(
                        index,
                        {
                            "name": target.name,
                            "kind": target.kind,
                            "address": target.address,
                        },
                    )
                if old and (
                    not target or reference(function(old)) != reference(target)
                ):
                    # Do not silently reassign an entrance to a different address.
                    key = reference(function(old))
                    links = {
                        where: {k: ("none" if v == key else v) for k, v in pair.items()}
                        for where, pair in links.items()
                    }
            except ValueError as err:
                errors["base"] = str(err)
            else:
                return await self._save_inventory(items, links)
        labels = await inventory_labels(self.hass)
        fields = {
            vol.Required(
                "kind", default=(user_input or old or {}).get("kind", "BNSL")
            ): dropdown({k: labels[v] for k, v in KINDS.items()}),
            vol.Required("name"): TextSelector(),
            vol.Required("address"): TextSelector(),
        }
        if old:
            fields[vol.Required("remove", default=False)] = bool
        return self.async_show_form(
            step_id="manual_function",
            errors=errors,
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(fields), user_input or old or {}
            ),
        )

    async def async_step_assign_entrance(self, user_input=None):
        if not self._inventory_ready():
            return self.async_abort(reason="inventory_unavailable")
        units = self.config_entry.runtime_data.units.units.values()
        labels = await inventory_labels(self.hass)
        values = {u.where: f"{u.name or labels['entrance']} · {u.where}" for u in units}
        if not values:
            return self.async_abort(reason="no_entrances")
        if user_input is not None:
            self._entrance = user_input["entrance"]
            return await self.async_step_assign_buttons()
        return self.async_show_form(
            step_id="assign_entrance",
            data_schema=vol.Schema({vol.Required("entrance"): dropdown(values)}),
        )

    async def async_step_assign_buttons(self, user_input=None):
        entry = self.config_entry
        where = self._entrance
        if not self._inventory_ready() or where not in {
            u.where for u in entry.runtime_data.units.units.values()
        }:
            return self.async_abort(reason="inventory_changed")
        labels = await inventory_labels(self.hass)
        status = self._preview_inventory()
        links = dict(self._area_options.get(LINKS, {}))
        fields = {}
        errors = {}
        for kind in ("lock", "light", "actuator"):
            values = {k: labels[k] for k in ("auto", "none")}
            values.update(
                {
                    ref: f"{t.name or labels[kind]} · {t.address}"
                    for ref, t in choices(status, kind).items()
                }
            )
            if user_input and user_input[kind] not in values:
                return self.async_abort(reason="inventory_changed")
            default = links.get(where, {}).get(kind, "auto")
            fields[
                vol.Required(kind, default=default if default in values else "none")
            ] = dropdown(values)
        if user_input:
            lock = user_input["lock"]
            if lock not in ("auto", "none") and any(
                pair.get("lock") == lock
                for addr, pair in links.items()
                if addr != where
            ):
                errors["lock"] = "lock_assigned"
            else:
                links.pop(where, None)
                if pair := {k: v for k, v in user_input.items() if v != "auto"}:
                    links[where] = pair
                return await self._save_inventory(
                    self._area_options.get(MANUAL, []), links
                )
        return self.async_show_form(
            step_id="assign_buttons",
            description_placeholders={"address": where},
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(fields), user_input or {}
            ),
            errors=errors,
        )
