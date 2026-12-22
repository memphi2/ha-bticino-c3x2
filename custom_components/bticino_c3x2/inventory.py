"""Inventory of configured functions and entrances learned from calls."""

from .equipment import MODELS, inventory_labels
from .manual import MANUAL, choices, entrance_actuator, function, selected
from .unit_platforms import unit_lock

FUNCTIONS = {
    **MODELS,
    "BNEU": "entrance",
    "BNDL": "lock",
    "BNSL": "light",
    "BNVL": "light",
    "BNGENINT": "general",
    "BNPAGER": "pager",
}


def _name(value):
    """Keep station names inside a single Markdown code span."""
    return "`" + " ".join(value.split()).replace("`", "ʼ") + "`"


def inventory_text(coordinator, labels, *, preview=None, options=None):
    """Use only the last identity-checked status, including its qualified addresses."""
    status = preview or (coordinator.data if coordinator else None)
    if status is None:
        return labels["unavailable"]
    rows = []
    if (
        not status.inventory
        or not coordinator.last_update_success
        or coordinator.modules_stale
    ):
        rows.append(labels["stale"] if status.inventory else labels["unavailable"])
    own = status.raw.get("station_address")
    if type(own) is int:
        rows.append(f"**{labels['station']}** · `{own}`")

    units = list(coordinator.units.units.values())
    if status.inventory:
        rows.append(f"**{labels['configured']}**")
        modules = (*status.outdoor_units, *status.targets, *status.equipment)
        manual = status.manual
        configured = [m for m in modules if m not in manual]
        if not configured:
            rows.append(labels["empty"])
        for module in (*configured, *manual):
            if manual and module == manual[0]:
                rows.append(f"**{labels['manual']}**")
            parts = [labels[FUNCTIONS[module.kind]], f"`{module.address}`"]
            if module.name and module.name != module.module_id:
                parts.insert(0, _name(module.name))
            if module.kind == "BNEU":
                if any(u.where == module.address and u.default for u in units):
                    parts.append(labels["default"])
            elif module.kind in ("BNDL", "BNOT"):
                for unit in units:
                    kind = FUNCTIONS[module.kind]
                    if selected(status, unit.where, kind) != "auto":
                        continue
                    target = (
                        unit_lock(status, unit)
                        if kind == "lock"
                        else entrance_actuator(status, unit.where)
                    )
                    if target == module:
                        parts.append(f"→ {labels['entrance']} `{unit.where}`")
            rows.append("- " + " · ".join(parts))

        entry = getattr(coordinator, "config_entry", None)
        if entry:
            if options is None:
                options = entry.options
            if not manual and options.get(MANUAL):
                rows.append(f"**{labels['manual']}**")
            for item in options.get(MANUAL, []):
                t = function(item)
                if t not in manual:
                    rows.append(
                        f"- {_name(t.name)} · `{t.address}` · {labels['blocked']}"
                    )
        for u in units:
            pair = []
            for kind in ("lock", "light", "actuator"):
                value = selected(status, u.where, kind)
                if value == "auto":
                    continue
                target = choices(status, kind).get(value)
                title = (
                    _name(target.name or labels[kind]) + f" (`{target.address}`)"
                    if target
                    else labels["none" if value == "none" else "blocked"]
                )
                pair.append(f"{labels[kind]} → {title}")
            if pair:
                rows.append(
                    f"**{labels['entrance']} `{u.where}`** · " + " · ".join(pair)
                )

    seen = [unit for unit in units if unit.source == "seen"]
    if seen:
        rows.append(f"**{labels['seen']}**")
        for unit in seen:
            name = _name(unit.name) if unit.name else labels["entrance"]
            rows.append(f"- {name} · `{unit.where}`")
    return "\n\n".join(rows)


async def inventory_page(hass, coordinator, **kwargs):
    return inventory_text(coordinator, await inventory_labels(hass), **kwargs)
