# Home Assistant integration quality

This is a self-assessment of the custom integration against the
[Home Assistant rules](https://contributors.home-assistant.io/core/quality-scale/rules/).
Platinum is the target. No official rating is claimed. Each tier includes
all lower tiers. The table names a review point for each rule. A reference
to a file identifies where to verify behavior. It does not certify every path.

## Verification status

The CI summary lists every Python module with missing coverage data or
at most 95% of its statements exercised. It uses counts before rounding.
A passing workflow guarantees the enforced checks only. The strict typing
command in the architecture guide lists the enforced modules.

| Local check | Result at review |
| --- | --- |
| Python tests | 3,778 passed in the full run plus 7 additional tests, no skips |
| Line coverage | 22,999 of 24,588 statements (93.537% combined) |
| Above 95% per module | 94 of 153 modules |
| Strict typing in CI | 58 modules pass |
| Strict typing across the package | 4,609 errors across 95 modules |

To close the gaps, start with shared types used by the coordinator, panel
and media clients. Check their callers with the full-package command below.
For each remaining coverage row, inspect the missing lines and add tests
through setup, services or entity behavior. Promote passing modules to the
workflow checks. Before claiming a tier, verify every open rule in that tier
and the tiers below it.

## Bronze

| Rule | Evidence or open review |
| --- | --- |
| action-setup | The integration registers actions in `async_setup` before entries load. |
| appropriate-polling | `coordinator.py` refreshes once per minute. Call events have a separate stream. |
| brands | The custom component packages `brand/icon.png`. Core brand acceptance remains unverified. |
| common-modules | Shared station access in `api.py`, HTTP operations in `agent_client.py`, updates in `coordinator.py`. |
| config-flow | `config_flow.py` provides UI setup and options. |
| config-flow-test-coverage | CI requires every line of `config_flow.py`. Review delegated forms separately. |
| dependency-transparency | See the manifest and [installation requirements](../c3x2/1-setup.md). Review the in-tree station client against Core library requirements. |
| docs-actions | [Action parameters and examples](../reference.md#actions). |
| docs-conditions | Not applicable. No custom automation condition platform is registered. |
| docs-high-level-description | [Project overview](../../README.md). |
| docs-installation-instructions | [Install and add a station](../c3x2/1-setup.md). |
| docs-removal-instructions | [End RAM mode and remove](../c3x2/4-update-and-removal.md#remove). |
| docs-triggers | [Device triggers](../reference.md#device-triggers) lists filters and event types. |
| entity-event-setup | `event.py` attaches entity listeners when added to HA. Check removal in lifecycle tests. |
| entity-unique-id | Check registration and rediscovery in `tests/test_ha_entry.py` with the station identity unchanged. |
| has-entity-name | Station and outdoor platforms use entity names relative to the device. Review all platform classes on additions. |
| runtime-data | The config entry owns its coordinator through `entry.runtime_data`. |
| test-before-configure | Setup checks station identity and firmware before creating the entry. |
| test-before-setup | Setup checks agent readiness and the first refresh. Unavailable stations retry. |
| unique-config-entry | Discovery and manual setup use the same station identity. |

## Silver

| Rule | Evidence or open review |
| --- | --- |
| action-exceptions | Review service handlers in `services.py` and target rejection in `service_target.py` for translated HA errors. |
| config-entry-unloading | `tests/test_lifecycle.py` checks teardown. `tests/test_agent_link.py` covers pending requests and socket closure. |
| docs-configuration-parameters | [Options](../reference.md#options) and [settings guide](../c3x2/configuration.md). |
| docs-installation-parameters | [Station connection fields](../c3x2/1-setup.md#add-the-station). |
| entity-unavailable | Coordinator failures propagate through coordinator entities. Review push-only platforms separately. |
| integration-owner | The manifest declares a code owner. Core ownership has not been reviewed upstream. |
| log-when-unavailable | `StationCoordinator` raises `UpdateFailed`. Check first failure and recovery logging with Core. |
| parallel-updates | Platforms set `PARALLEL_UPDATES`. Zero delegates concurrency to the integration. |
| reauthentication-flow | `ConfigEntryAuthFailed` and the reauthentication steps recover credentials without creating a new entry. |
| test-coverage | Open. Check each module separately with the commands below. |

## Gold

| Rule | Evidence or open review |
| --- | --- |
| devices | `devices.py` and `unit_entity.py` provide station and child device identifiers. |
| diagnostics | `diagnostics.py` exports selected fields. Test privacy and disconnected status in `tests/test_status.py`. |
| discovery | The manifest advertises Zeroconf discovery and the setup flow validates announcements. |
| discovery-update-info | `async_step_zeroconf` follows a changed host for the same identity via `_follow`. |
| docs-data-update | [Update intervals and reconnection](../c3x2/2-use.md#when-values-update). |
| docs-examples | [Automation examples](../c3x2/2-use.md#automations). |
| docs-known-limitations | [Requirements](../c3x2/1-setup.md#requirements) and [panel limits](../c3x2/panel-cards.md). |
| docs-supported-devices | [Supported station and release](../../README.md#before-installing). |
| docs-supported-functions | [Entities](../reference.md#entities) and [actions](../reference.md#actions). |
| docs-troubleshooting | [Troubleshooting](../c3x2/3-troubleshooting.md). |
| docs-use-cases | [Use the station](../c3x2/2-use.md). |
| dynamic-devices | Inventory updates notify listeners and add newly detected outdoor units. See `equipment.py` and `event.py`. |
| entity-category | Check configuration and diagnostic categories against the entity reference. |
| entity-device-class | Check class and unit combinations on registered entities in `tests/test_ha_entry.py`. |
| entity-disabled-by-default | Review defaults for optional events and diagnostic sensors in `event.py` and `sensor.py`. |
| entity-translations | `strings.json` and English and German translations are checked by `tests/test_translations.py`. |
| exception-translations | Connection errors use `repair_issues.py`. Audit action and platform errors for complete coverage. |
| icon-translations | `icons.json` maps entity keys to icons. Check for platform overrides. |
| reconfiguration-flow | `async_step_reconfigure` updates the existing station connection. |
| repair-issues | `repair_issues.py` and `repairs.py` manage issue creation, recovery and repair flows. |
| stale-devices | Inventory reconciliation and `async_remove_config_entry_device` protect active devices. |

## Platinum

| Rule | Evidence or open review |
| --- | --- |
| async-dependency | Agent HTTP and SSH use aiohttp and AsyncSSH. Review blocking file and media work in the remaining async call paths. |
| inject-websession | `AgentClient` accepts an injected session or an entry-owned pool. Setup uses the HA session. A loaded entry can close its own TLS connections on disconnect without disrupting other entries. Test reuse, reset and unload in `tests/test_agent_link.py`. |
| strict-typing | Open. CI checks selected modules. Full-package mypy must pass before this rule can be met. |

## Reproduce the checks

Use the [development environment](architecture.md#home-assistant-quality-checks)
and run from the project root. Keep the report outside the source tree.

```sh
python -m mypy --strict --explicit-package-bases --follow-imports=silent --enable-error-code deprecated custom_components/bticino_c3x2
python -m pytest -q --cov=custom_components.bticino_c3x2 --cov-report=term-missing
python -m coverage report --precision=2 --sort=cover
```

Check for skipped tests and missing modules. Each module needs more than
95% coverage. An aggregate percentage cannot establish this. Setup needs
full coverage, including recovery paths. CI checks the station client, status API, device registration and triggers, audio equalization, bus parsing, input controls, lock and alarm permissions, panel translations,
inventory, action events, forecasts, tile options, chart history, rendering and power statistics individually. It requires full
line coverage in the modules listed in the [architecture guide](architecture.md#home-assistant-quality-checks).
The remaining modules still need their own checks. The Python checks do not exercise physical station hardware.
