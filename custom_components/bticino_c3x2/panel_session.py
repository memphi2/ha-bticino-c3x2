"""One bounded Smart Home window over the entry's authenticated SSH channel."""

import asyncio
import logging
import re
from time import monotonic, time

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_state_change_event

from . import (
    api,
    panel_camera,
    panel_design,
    panel_energy,
    panel_entry,
    panel_language,
    panel_pages,
    panel_render,
    panel_scripts,
    panel_tiles,
)
from .api import DOMAIN
from .assist import CALL_EVENTS
from .device_installer import check_station
from .display_overlay import ALARM_ACTION, ALARM_FAV
from .door_session import live_view_enabled
from .option_draft import PANEL_KEYS
from .panel_access import Access, shortcut_action
from .panel_boards import Boards, visible_tabs
from .panel_catalog import Catalog
from .panel_conditions import dependencies
from .panel_details import WEATHER, header
from .panel_extras import POWER, Agenda, TileForecasts
from .panel_favourite import ROOT, Favourite
from .panel_history import Charts
from .panel_launch import _attach_command, _exit_reason, _prepare_upload
from .panel_ssh import PanelSSH
from .panel_visitors import Visitors
from .smart_home import (
    ASSIST,
    DEFAULT_RETURN,
    LISTEN,
    ONLINE_MAPS,
    OPTION,
    PAGES,
    RETURN_AFTER,
    RETURN_TIMES,
    VISITORS,
    WALL_EDIT,
    _text,
    detail_rows,
    dispatch,
    slots,
    tile,
)

VISITOR_PAGE = panel_pages.VISITOR
HEADER_SLOT = panel_pages.first_slot(panel_pages.ENERGY) + 1
_LOGGER = logging.getLogger(__name__)
# How long the window waits for an action before it takes the next press.
ACTION_SECONDS = 5
# Leave half the panel watchdog window for transport delays.
HEARTBEAT_SECONDS = 4
REFRESH_SECONDS = 2
# Pauses in seconds after the first and further failed starts in a row.
PAUSES = (2, 5, 15, 30, 60)


def _press_kind(message):
    """Name a panel press by its kind only, without any value it carries."""
    command = message.partition(" ")[2]
    for prefix, kind in (
        ("=", "entry"),
        ("!", "inline"),
        ("^", "style"),
        ("gesture", "gesture"),
        ("range ", "range"),
    ):
        if command.startswith(prefix):
            return kind
    return command if command in ("press", "step-", "step+") else "other"


def _area(hass, key):
    if not key.startswith("cover.") or not isinstance(hass, HomeAssistant):
        return None
    if not (entity := er.async_get(hass).async_get(key)):
        return None
    area_id = entity.area_id
    if (
        not area_id
        and entity.device_id
        and (device := dr.async_get(hass).async_get(entity.device_id))
    ):
        area_id = dr.async_get_effective_area_id(hass, device)
    if area_id and (area := ar.async_get(hass).async_get_area(area_id)):
        return area.name
    return None


class _LightDrag:
    """Keep only the newest target while a light is still responding."""

    def __init__(self, session):
        self.session = session
        self.task = self.pending = self.control = None

    async def submit(self, visible, message, expanded):
        match = re.fullmatch(
            r"([0-9]{1,3}) (set|hs|\^?range|\?[a-f0-9]{10}) [0-9]{1,4}(?: [0-9]{1,3})?",
            message,
        )
        if not match or not visible.get(int(match[1]), "").startswith("light."):
            await self.flush()
            return False
        control = (visible[int(match[1])], match[2], expanded)
        if self.control != control:
            await self.flush()
        self.control = control
        self.pending = (visible, message, expanded)
        if not self.task or self.task.done():
            self.task = self.session.hass.async_create_task(self._run())
        return True

    async def _run(self):
        while self.pending and self.session.idle():
            current, self.pending = self.pending, None
            try:
                async with asyncio.timeout(ACTION_SECONDS):
                    await self.session._act(*current)
            except TimeoutError:
                _LOGGER.debug("Light adjustment timed out")

    async def flush(self):
        if self.task:
            await self.task
            self.task = None
        self.pending = None


class PanelSession:
    def __init__(self, hass, entry):
        self.hass = hass
        self.entry = entry
        self.ssh = PanelSSH(hass, entry)
        self.panel_version: str | None = None
        self.coordinator = entry.runtime_data
        self.feed = self.coordinator.feed
        self._deferred = False
        self._alarm_start = False
        self._interrupted = None
        self.last_exit = None
        self.last_failure = None
        self.last_camera = None
        self._camera = None
        self.last_seconds = None
        self.last_heartbeat = None
        self.notice = None
        # Writes the voice assistant's lines while the panel can take them.
        self._voice = None
        self._layout()
        self.changed = asyncio.Event()
        self.charts = Charts(self.hass, self.changed)
        self.energy = None
        shortcut = bool(entry.options.get(LISTEN) and live_view_enabled(entry.options))
        self.display = Favourite(self, shortcut=shortcut)
        self.favourite = self.display if shortcut else None
        # Failed starts in a row.
        self.failures = 0
        self._retry = None
        self.supervisor = None
        self.waiting = None
        self.reattaching = False
        self._recover_window = True
        self.started = None

        self.task = None

    def _layout(self):
        self._layout_options = self.entry.options
        self.weather = self.entry.options.get(WEATHER)
        self.mapping = slots(self.entry.options.get(OPTION, {}))
        self.tabs, self.labels, self.custom = panel_pages.navigation(
            self.entry.options, self.mapping, self.hass
        )
        if self.entry.options.get(POWER):
            self.mapping[panel_pages.first_slot(panel_pages.ENERGY)] = "_power"
        if self.entry.options.get(VISITORS, True):
            for slot in range(4):
                self.mapping[panel_pages.first_slot(VISITOR_PAGE) + slot] = (
                    f"_visit{slot}"
                )

        self.tabs = [
            n
            for n in panel_pages.with_special(self.tabs, self.entry.options)
            if panel_pages.first_slot(n) in self.mapping
        ]

    def voice(self, data):
        """Lines of the voice assistant, for an open panel that shows them."""
        if self._voice is not None:
            self._voice(data)

    def sound_in_use(self):
        """A camera view on the panel plays its sound or has its microphone open."""
        view = self._camera
        if view is None:
            return False
        sound, talk = view.sound, view.talk
        return bool(
            (sound is not None and sound.present and not sound.muted)
            or (talk is not None and talk.busy)
        )

    async def notify(self, message: str, wake: bool) -> None:
        if not self.idle():
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="panel_busy"
            )
        if (
            not self.started
            or not self.started.done()
            or self.started.cancelled()
            or not self.started.result()
        ):
            if not wake:
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="panel_unavailable"
                )
            await self.open()
        self.notice = (_text(message), monotonic() + 12)
        self.changed.set()

    @callback
    def start(self):
        if self.favourite:
            self.listen()
        self.display.start()

    @callback
    def listen(self):
        if self.mapping and self.supervisor is None:
            self._recover_window = True
            self.supervisor = self.entry.async_create_background_task(
                self.hass, self._watch(), "C3X2 panel listener"
            )

    async def close(self):
        self.stop()
        await self.display.close()

    @callback
    def stop(self):
        self.display.request_stop()
        if self.supervisor:
            self.supervisor.cancel()
        self.lost()

    async def _watch(self):
        while True:
            if not self.feed.ready and not self.feed.closed:
                await self.feed.connected.wait()
                self.failures = 0
            if self.task or not self.idle():
                await asyncio.sleep(2)
                continue
            started = self._start(True)
            try:
                await asyncio.shield(self.task)
            except asyncio.CancelledError:
                if asyncio.current_task().cancelling():
                    raise
            if not self.favourite and not self._recover_window:
                self.supervisor = None
                return
            if not self.feed.ready:
                continue
            if started.done() and not started.cancelled() and started.result():
                await asyncio.sleep(0.25)
            elif self.failures:
                await self._retry_after(PAUSES[min(self.failures, len(PAUSES)) - 1])
            elif self.idle():
                await asyncio.sleep(2)

    async def _retry_after(self, delay):
        """End a failed start's pause early on a new agent connection."""
        wake = asyncio.Event()
        self._retry = wake
        self.feed.listeners.add(self)
        try:
            async with asyncio.timeout(delay):
                await wake.wait()
        except TimeoutError:
            pass
        finally:
            self.feed.listeners.discard(self)
            self._retry = None

    def _failed(self, message, *args):
        """Warn once, then wait longer before each further start."""
        self.failures += 1
        _LOGGER.log(
            logging.WARNING if self.failures == 1 else logging.DEBUG, message, *args
        )

    def idle(self):
        return (
            self.coordinator.last_update_success
            and self.feed.ready
            and not self.feed.closed
            and self.feed.sessions.kind in (None, "idle")
            and not self.feed.sessions.busy
            and self.coordinator.data.identity == self.entry.unique_id
            and self.coordinator.data.firmware == api.SUPPORTED_FIRMWARE
        )

    @callback
    def check(self):
        if not self.idle():
            if self._camera:
                self._camera.ended(
                    "display_busy" if self.feed.sessions.busy else "station_not_idle"
                )
            self.lost()

    @callback
    def received(self, kind, address=None):
        if kind == "ready" and self._retry is not None:
            self.failures = 0
            self._retry.set()
        if kind in CALL_EVENTS:
            self._interrupted = "feed_reset" if kind == "ready" else "incoming_call"
            if self._camera:
                self._camera.ended("feed_reset" if kind == "ready" else "incoming_call")
            self.lost()

    @callback
    def lost(self):
        if self._retry is not None and not self.feed.ready:
            self._retry.set()
        if not self.feed.ready:
            self._interrupted = "feed_disconnected"
        elif not self.coordinator.last_update_success:
            self._interrupted = "status_unavailable"
        if self._camera and not self.feed.ready:
            self._camera.ended("feed_disconnected")
        if self.task:
            self.task.cancel()

    @callback
    def refresh(self, event):
        self.changed.set()

    def _start(self, favourite):
        started = self.started = asyncio.get_running_loop().create_future()
        self.task = self.entry.async_create_background_task(
            self.hass, self._run(started, favourite), "C3X2 Smart Home"
        )

        @callback
        def ended(task):
            if (
                not self.favourite
                and not self.display.stop.is_set()
                and started.done()
                and not started.cancelled()
                and started.result()
                and self.last_exit not in ("back", "idle_timeout")
            ):
                self.listen()
            self.notice = None
            self.task = None
            self.started = None
            if not started.done():
                started.set_result(False)

        self.task.add_done_callback(ended)
        return started

    def _check(self, line):
        """Keep the start check the panel names before it exits."""
        if line.startswith(b"FAIL ") and line.endswith(b"\n") and len(line) <= 32:
            self.last_failure = line[5:-1].decode("ascii", "replace")
        return line

    async def open(self):
        if not self.mapping or not self.idle():
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="panel_not_idle"
            )
        if not self.display.ready.is_set():
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="panel_display_pending"
            )
        if self.task:
            if not self.waiting:
                raise HomeAssistantError(
                    translation_domain=DOMAIN, translation_key="panel_starting"
                )
            started = self.started
            self.waiting.stdin.write(b"o")
            self.waiting = None
        else:
            started = self._start(False)
        try:
            async with asyncio.timeout(25):
                if not await started:
                    raise HomeAssistantError(
                        translation_domain=DOMAIN, translation_key="panel_open_failed"
                    )
        except TimeoutError:
            self.lost()
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="panel_open_timeout"
            ) from None
        except asyncio.CancelledError:
            self.lost()
            raise

    def _needs_handover(self, index=None):
        """Prepare the option to hand over only when the user requests live video."""
        settings = self.entry.options.get(panel_camera.OPTION, {})
        if settings.get("mode") == "still":
            return False
        for key in self.mapping.values() if index is None else (self.mapping[index],):
            if not key.startswith("camera."):
                continue
            if key == settings.get("primary"):
                key = settings["alternate"]
            row = er.async_get(self.hass).async_get(key)
            if row and (
                row.platform == "bticino_c300x"
                or panel_camera.remote_station(self.hass, self.entry, row)
            ):
                return True
        return False

    async def _wait_for_open(self, proc):
        self.waiting = proc
        if self.favourite:
            self.display.wakeup.set()
        pressed = False
        try:
            while self.idle():
                try:
                    line = await asyncio.wait_for(
                        proc.stdout.readline(), 5 if pressed else 20
                    )
                except TimeoutError:
                    if self.waiting is None:
                        if pressed:
                            return False
                        # Pressed just now: its answer is still on the way.
                        pressed = True
                        continue
                    self.failures = 0
                    proc.stdin.write(b"p")
                    await proc.stdin.drain()
                    continue
                if self._check(line).startswith(b"FAIL "):
                    continue
                if not self.idle():
                    return False
                if self.entry.options is not self._layout_options:
                    self._layout()
                self._alarm_start = line == b"ALARM\n"
                if self._alarm_start:
                    if (
                        not self.entry.options.get(ALARM_FAV)
                        or panel_pages.ALARM not in self.tabs
                    ):
                        return False
                elif line != b"OPEN\n":
                    self._failed("Smart Home could not wait for the station's tile")
                    return False
                self.failures = 0
                local_tile = self.waiting is proc and self._needs_handover()
                self._deferred = local_tile
                self.waiting = None
                if self.favourite and not self.display.ready.is_set():
                    return False
                proc.stdin.write(b"tile\n" if local_tile else b"go\n")
                await proc.stdin.drain()
                return True
            return False
        finally:
            self.waiting = None

    async def _reattach(self, ssh, started, digest):
        """Reclaim only our own display lease, then send a new snapshot."""
        self.reattaching = True
        self.display.wakeup.set()
        try:
            async with asyncio.timeout(15):
                await self.display.ready.wait()
            if not self.idle():
                return
            async with ssh.create_process(
                _attach_command(digest), encoding=None
            ) as proc:
                async with asyncio.timeout(12):
                    mode = await proc.stdout.readline()
                if mode not in (b"WINDOW\n", b"TILE\n") or not self.idle():
                    return
                self._alarm_start = False
                self._deferred = mode == b"TILE\n"
                await self.exchange(proc, started)
        finally:
            self.reattaching = False

    async def _run(self, started, favourite):
        self.feed.listeners.add(self)
        self.feed.sessions.listeners.add(self.check)
        remove = self.coordinator.async_add_listener(self.check)
        try:
            if not self.idle():
                return
            async with self.ssh.acquire() as ssh:
                try:
                    await check_station(ssh, self.entry.unique_id)
                except api.StationError as err:
                    if str(err) == "wrong_station":
                        return
                    raise
                if not self.idle():
                    return
                command, payload, digest = await self.hass.async_add_executor_job(
                    _prepare_upload, favourite
                )
                if not self.idle():
                    return
                async with asyncio.timeout(8):
                    window = await ssh.run(
                        f"test -S {ROOT}/window.sock && grep -Fq {ROOT}/window.sock /proc/net/unix && echo window",
                        encoding=None,
                    )
                if not self.idle():
                    return
                if window.stdout == b"window\n":
                    await self._reattach(ssh, started, digest)
                    return
                if favourite and not self.favourite:
                    self._recover_window = False
                    return
                async with ssh.create_process(command, encoding=None) as proc:
                    proc.stdin.write(payload)
                    del payload
                    await proc.stdin.drain()
                    self._deferred = False
                    self._alarm_start = False
                    if favourite and not await self._wait_for_open(proc):
                        return
                    try:
                        await self.exchange(proc, started)
                    finally:
                        proc.close()
        except (
            *api.SSH_ERRORS,
            api.StationError,
            ValueError,
            HomeAssistantError,
        ) as err:
            self._failed("Smart Home closed (%s)", type(err).__name__)
        except Exception:
            self.failures += 1
            _LOGGER.exception("Smart Home closed unexpectedly")
        finally:
            remove()
            self.feed.listeners.discard(self)
            self.feed.sessions.listeners.discard(self.check)

    def _panel_ready(self, line):
        if line == b"READY\n":
            self.panel_version = None
            return True
        if not (line.startswith(b"READY ") and line.endswith(b"\n") and line.isascii()):
            return False
        version = line[6:-1].decode("ascii")
        if not api.AGENT_VERSION.fullmatch(version):
            return False
        self.panel_version = version
        return True

    def _layout_current(self):
        options = self.entry.options
        return options is self._layout_options or all(
            options.get(k) == self._layout_options.get(k)
            for k in PANEL_KEYS | {RETURN_AFTER}
        )

    async def _act(self, visible, message, expanded=None, catalog=None, agenda=None):
        """One press. Whatever fails here belongs to the entity, not the window."""
        if not self._layout_current():
            return
        try:
            if message == "EXTRA":
                if (
                    expanded is None
                    or expanded not in visible
                    or panel_pages.page_for(expanded) != panel_pages.ALARM
                    or not visible[expanded].startswith("alarm_control_panel.")
                ):
                    return
                key = self.entry.options.get(ALARM_ACTION)
                if action := shortcut_action(self.hass, key):
                    await self.hass.services.async_call(
                        action[1], action[2], {"entity_id": key}, blocking=True
                    )
                return
            slot, _, command = message.partition(" ")
            if (
                expanded == -1
                and slot.isdecimal()
                and int(slot) in visible
                and (
                    command.startswith(("gesture", "range ", "!", "^"))
                    or command in ("step-", "step+", "press")
                )
            ):
                return await panel_tiles.activate(
                    self.hass, self.entry.options, visible[int(slot)], command
                )
            await dispatch(
                self.hass,
                visible,
                message,
                expanded=expanded,
                scripts=self.entry.options.get(panel_scripts.SCRIPTS, ()),
                catalog=catalog,
            )
            if (
                agenda
                and agenda.key
                and agenda.key == visible.get(expanded)
                and message.startswith(f"{expanded} =")
            ):
                agenda.select(agenda.key, agenda.preferred)
                self.changed.set()
        except ValueError as err:
            # The state changed since the panel drew the control. The text of
            # the error can quote what was typed on the panel: never log it.
            _LOGGER.debug(
                "Smart Home press ignored (%s, %s)",
                type(err).__name__,
                _press_kind(message),
            )
        except Exception as err:  # noqa: BLE001 - somebody else's code
            _LOGGER.warning("Smart Home action failed (%s)", type(err).__name__)

    async def exchange(self, proc, started):
        clock = asyncio.get_running_loop().time
        start = clock()
        self._interrupted = None
        try:
            resume = None
            while True:
                result = await self._exchange(proc, started, resume)
                if not isinstance(result, tuple):
                    self.last_exit = result or "invalid_message"
                    break
                self._layout()
                if not self.idle():
                    self.last_exit = "station_not_idle"
                    break
                if not self.tabs:
                    self.last_exit = "no_pages"
                    break
                resume = result if result[0] in self.tabs else (self.tabs[0], 0)
        except asyncio.CancelledError:
            if self._interrupted:
                self.last_exit = self._interrupted
            elif self.display.state == "disconnected":
                self.last_exit = "connection_lost"
            else:
                self.last_exit = "cancelled" if self.idle() else "station_not_idle"
            raise
        except (ValueError, HomeAssistantError, TimeoutError):
            self.last_exit = "request_failed"
            raise
        except api.SSH_ERRORS:
            self.last_exit = "connection_lost"
            raise
        finally:
            if self.coordinator.assist and self.entry.options.get(ASSIST, True):
                self.coordinator.assist.closed()
            self.last_seconds = round(clock() - start, 1)
            if (
                self.last_camera
                and self.last_camera.get("end") == "panel_exit"
                and "exit" not in self.last_camera
            ):
                self.last_camera["exit"] = self.last_exit

    async def _exchange(self, proc, started, resume=None):
        if resume is None and (
            self.entry.options is not self._layout_options
            or any(
                room.get("area")
                for room in self.entry.options.get(panel_pages.ROOMS, ())
            )
        ):
            self._layout()
        by_page = [[] for _ in range(VISITOR_PAGE + 1)]
        for slot in self.mapping:
            by_page[panel_pages.page_for(slot)].append(slot)
        counts = [len(group) for group in by_page]
        conditions = {
            key
            for r in self.custom.values()
            if r.get("card") == "conditional"
            for key in dependencies(r["settings"])
        }
        styles = panel_tiles.settings(self.entry.options)
        shown = visible_tabs(self.tabs, self.custom, self.hass.states, styles)

        page = (
            resume[0]
            if resume is not None
            else panel_pages.ALARM
            if self._alarm_start
            else shown[0]
        )
        if page in self.tabs and page not in shown:
            page = shown[0]

        self._alarm_start = False
        extra = self.entry.options.get(ALARM_ACTION)
        de = panel_language.german(self.hass)
        agenda = Agenda(self.hass, self.changed, de)
        forecasts = TileForecasts(self.hass, self.changed, de)
        catalog = Catalog(self.hass, self.changed, de, self.mapping.values())
        previous_choices = previous_page = None
        energy = None

        async def energy_page():
            nonlocal energy
            if energy is None:
                sources = await panel_energy.sources(self.hass)
                if self.energy is None or self.energy.sources != sources:
                    self.energy = panel_energy.Energy(self.hass, self.changed, sources)
                energy = self.energy
                energy.configure(self.entry.options, de)
            return energy

        charts = self.charts
        cameras = panel_camera.CameraView(self.hass, self.entry, proc.stdin)

        custom = self.custom
        grids = {
            n: spec
            for n, room in custom.items()
            if (spec := panel_pages.grid(room, counts[n]))
        }

        for n in (0, 4):
            if counts[n] > 8:
                grids[n] = panel_pages.grid({}, counts[n])
        for n in (1, 2):
            if counts[n] > 4:
                grids[n] = (4, 2)
        if counts[panel_pages.CAMERAS] > 4:
            grids[panel_pages.CAMERAS] = (2, 2)

        def valid_offset(page, offset):
            if page in grids:
                cols, rows = grids[page]
                return 0 <= offset < counts[page] and offset % (cols * rows) == 0
            if page == panel_pages.CLIMATE:
                return 0 <= offset < max(1, counts[page] - 1) and offset % 4 == 0
            return page == VISITOR_PAGE or offset == 0

        boards = Boards(
            self.hass,
            styles,
            self.changed,
            de,
            {n: room for n, room in custom.items() if room.get("card")},
            statistics=charts.statistics,
            online_maps=self.entry.options.get(ONLINE_MAPS, False),
        )
        self._camera = cameras

        def remember_camera(report):
            self.last_camera = report

        cameras.on_start = remember_camera
        expanded = -1
        access = Access(self.hass, self.entry.options, self.changed)
        visible = {}
        unsubscribe = None
        last = {}
        rendered = panel_render.RenderCache()

        def previews():
            if boards.room:
                return {}
            if expanded >= 0:
                return visible
            return {
                i: key
                for i, key in visible.items()
                if key.startswith(("camera.", "image.", "_visit"))
                and (
                    key not in styles
                    or (
                        styles[key].get("show_entity_picture")
                        and panel_tiles.visible(styles[key], self.hass.states.get(key))
                    )
                )
            }

        last_controls_state = None
        cached_details = b""
        units = getattr(getattr(self.hass, "config", None), "units", None)
        unit = getattr(units, "temperature_unit", "°C")

        active_page = None
        playback = False
        visit_offset = 0
        refresh_seconds = HEARTBEAT_SECONDS

        def next_refresh():
            return max(0.25, 1 - time() % 1) if boards.seconds else refresh_seconds

        def pause_page():
            nonlocal unsubscribe
            if unsubscribe:
                unsubscribe()
                unsubscribe = None
            charts.select({})
            cameras.select({}, -1)
            forecasts.select(())
            boards.select(None, {})
            agenda.select(None)
            catalog.select(None)
            access.select(None)
            if energy:
                energy.stop()

        def watch_page():
            nonlocal unsubscribe, refresh_seconds
            if unsubscribe:
                unsubscribe()
            boards.select(active_page if expanded < 0 else None, visible)
            if expanded >= 0:
                boards.location(visible)
            detail_key = visible.get(expanded)
            forecasts.navigate(
                agenda,
                visible.values() if expanded < 0 and not boards.room else (),
                detail_key,
                styles.get(detail_key, {}).get("forecast_type", "auto"),
            )
            access.select(
                detail_key, modes=styles.get(detail_key, {}).get("alarm_modes")
            )
            catalog.select(visible.get(expanded))
            keys = {key for key in visible.values() if not key.startswith("_")}
            # Static overview tiles update on HA events or at the heartbeat.
            refresh_seconds = (
                REFRESH_SECONDS
                if boards.room
                or expanded >= 0
                or any(
                    key.startswith("weather.")
                    or panel_render.tick(self.hass.states.get(key), styles.get(key))
                    is not None
                    for key in keys
                )
                else HEARTBEAT_SECONDS
            )
            keys.update(conditions)
            keys.update(boards.keys())
            if "_power" in visible.values():
                keys.update(energy.watched())
            elif energy:
                energy.stop()
            if self.weather:
                keys.add(self.weather)
            if extra and active_page == panel_pages.ALARM and expanded in self.mapping:
                keys.add(extra)
            unsubscribe = (
                async_track_state_change_event(self.hass, list(keys), self.refresh)
                if keys
                else None
            )

        def select(page, offset, room, detail, *, play=False):
            nonlocal visible, expanded, active_page, playback
            nonlocal visit_offset
            visit_offset = offset
            playback = play
            expanded = detail
            indices = by_page[page].copy() if 0 <= page < len(by_page) else []
            if not indices or not valid_offset(page, offset):
                raise ValueError("Invalid panel page")
            if (
                detail == HEADER_SLOT
                and self.weather
                and self.weather.startswith(("weather.", "sensor."))
            ):
                indices = [HEADER_SLOT]
            elif detail >= 0:
                if detail not in indices or self.mapping[detail] in (
                    "_power",
                    "_empty",
                ):
                    raise ValueError("Invalid panel detail")
                indices = [detail]
            elif page in grids:
                cols, rows = grids[page]
                indices = indices[offset : offset + cols * rows]
            elif page == 3:
                if room not in indices:
                    raise ValueError("Invalid panel room")
                indices.remove(room)
                indices = [room, *indices[offset : offset + 4]]
            if not indices:
                raise ValueError("Empty panel page")
            visible = {
                i: self.weather if i == HEADER_SLOT else self.mapping[i]
                for i in indices
            }
            if detail < 0 and custom.get(page, {}).get("card") in ("clock", "date"):
                visible = {}
            if page == VISITOR_PAGE:
                cameras.visitors.load(
                    offset, refresh=active_page != page, overview=detail < 0
                )
                if detail < 0 and cameras.visitors.total > 4:
                    first = panel_pages.first_slot(page)
                    visible.update({first + i: f"_visit{i}" for i in range(4, 8)})
            if page == panel_pages.ENERGY and active_page != page:
                energy.select(energy.start)
            active_page = page
            cameras.ended("navigation")
            charts.select({})
            cameras.select({}, -1)
            watch_page()
            rendered.clear()
            last.clear()
            self.changed.set()

        sent = None
        stage = "starting"

        async def send():
            nonlocal previous_page, shown
            nonlocal sent, stage, last_controls_state, cached_details, previous_choices
            while self.idle():
                if design is not None:
                    proc.stdin.write(b".\n")
                    await proc.stdin.drain()
                    try:
                        await asyncio.wait_for(editor_closed.wait(), HEARTBEAT_SECONDS)
                    except TimeoutError:
                        pass
                    continue
                stage = "rendering"
                self.changed.clear()
                pending = []
                snapshot = not last
                if conditions:
                    tabs = visible_tabs(self.tabs, custom, self.hass.states, styles)
                    if tabs != shown or snapshot:
                        shown = tabs
                        pending.append(
                            ("TABS " + "".join(f"{n:X}" for n in shown) + "\n").encode()
                        )
                if active_page == panel_pages.ALARM and expanded in self.mapping:
                    # "-" clears an action the wall editor removed.
                    action = shortcut_action(self.hass, extra) if extra else None
                    label = _text(action[0]) if action else "-"
                    if last.get("alarm_action") != label:
                        last["alarm_action"] = label
                        pending.append(f"EXTRA {label}\n".encode())
                if snapshot and active_page == VISITOR_PAGE:
                    current_view = visible
                    await cameras.visitors.check_recordings(self.hass, visible)
                    if visible is not current_view:
                        continue
                    pending.append(f"VISITS {cameras.visitors.total}\n".encode())
                if boards.room:
                    if snapshot:
                        if boards.room["card"] == "map":
                            label = ""
                            if expanded >= 0:
                                state = self.hass.states.get(visible[expanded])
                                label = _text(state.name) if state else "-"
                            pending.append(f"MAP {active_page}\t{label}\n".encode())
                        else:
                            pending.append(f"BOARD {active_page}\n".encode())
                    frame = boards.update()
                    if frame:
                        if boards.room["card"] != "map" and boards.paged != last.get(
                            "paged", False
                        ):
                            last["paged"] = boards.paged
                            pending.append(
                                b"BOARD_PAGES\n" if boards.paged else b"BOARD_SINGLE\n"
                            )
                        pending.append(
                            panel_camera.packet(
                                panel_pages.first_slot(active_page),
                                "B",
                                988,
                                424,
                                frame,
                                boards.serial,
                            )
                        )
                    elif frame == b"":
                        pending.append(b"BOARD_ERROR\n")
                # Fullscreen navigation needs picture metadata across all banks,
                # but only the selected source belongs in previews and subscriptions.
                if snapshot and visible.get(expanded, "").startswith(
                    ("camera.", "image.")
                ):
                    for i in by_page[active_page]:
                        key = self.mapping[i]
                        if i != expanded and key.startswith(("camera.", "image.")):
                            pending.append(
                                tile(
                                    i,
                                    key,
                                    self.hass.states.get(key),
                                    unit,
                                    style=styles.get(key),
                                    de=de,
                                    hass=self.hass,
                                )
                            )
                for index, key in visible.items() if not boards.room else ():
                    if key.startswith("_visit"):
                        if not snapshot:
                            continue
                        row = cameras.visitors.row(index, de)
                    elif key == "_power":
                        row = energy.line()
                        extra_rows = energy.extras()
                        if extra_rows != last.get("energy"):
                            pending.append(extra_rows)
                            last["energy"] = extra_rows
                    elif key == "_empty":
                        label = (
                            "Keine passenden Geräte" if de else "No matching devices"
                        )
                        row = tile(index, "empty.room", None, de=de).replace(
                            b"empty.room", label.encode()
                        )
                    else:
                        state = self.hass.states.get(key)
                        style = styles.get(key) if expanded < 0 else None
                        if (
                            expanded >= 0
                            and key.startswith("sensor.")
                            and "unit" in styles.get(key, {})
                        ):
                            style = {"entity": key, "unit": styles[key]["unit"]}
                        forecast = (
                            panel_tiles.forecast_enabled(style, state)
                            if key.startswith("weather.")
                            else None
                        )
                        if not forecast and key in forecasts.feeds:
                            forecasts.select(forecasts.feeds.keys() - {key})
                        area = _area(self.hass, key)
                        if not forecast and rendered.unchanged(
                            index, state, area, style
                        ):
                            continue
                        row = tile(
                            index,
                            key,
                            state,
                            unit,
                            area,
                            style=style,
                            de=de,
                            hass=self.hass,
                            forecasts=forecasts if forecast else None,
                        )
                    if row != last.get(index):
                        pending.append(row)
                        last[index] = row
                if not boards.room and (snapshot or (styles and pending)):
                    plots = {
                        i: k
                        for i, k in visible.items()
                        if k.startswith("sensor.")
                        and (
                            expanded >= 0
                            or k not in styles
                            or (
                                panel_tiles.needs_plot(styles[k])
                                and panel_tiles.visible(
                                    styles[k], self.hass.states.get(k)
                                )
                            )
                        )
                    }
                    if snapshot or plots != last.get("plots"):
                        charts.select(plots, styles)
                        last["plots"] = plots
                for index, plot in charts.update().items():
                    if last.get(("plot", index)) != plot:
                        pending.append(plot)
                        last["plot", index] = plot
                if self.notice or last.get("notice"):
                    text = (
                        self.notice[0]
                        if self.notice and monotonic() < self.notice[1]
                        else ""
                    )
                    if text != last.get("notice"):
                        pending.append((">" + text + "\n").encode())
                        last["notice"] = text
                    if not text:
                        self.notice = None
                if (
                    expanded >= 0
                    and not boards.room
                    and not visible[expanded].startswith("_")
                ):
                    agenda_rows = agenda.update()
                    if agenda_rows != last.get("agenda"):
                        pending.append(agenda_rows or b"=\n")
                        last["agenda"] = agenda_rows
                    current = self.hass.states.get(visible[expanded])
                    choices = catalog.update(current)
                    if (
                        snapshot
                        or current is not last_controls_state
                        or choices is not previous_choices
                        or previous_page != catalog.page
                    ):
                        previous_choices = choices
                        cached_details = detail_rows(
                            current,
                            hass=self.hass,
                            de=de,
                            catalog=catalog,
                            scripts=self.entry.options.get(panel_scripts.SCRIPTS, ()),
                        )
                        previous_page = catalog.page
                        last_controls_state = current
                    controls = cached_details + access.rows(_text, de=de)
                    if controls != last.get(-2):
                        pending.append(controls)
                        last[-2] = controls
                top = header(
                    self.hass.states.get(self.weather) if self.weather else None
                )
                if top != last.get(-1):
                    pending.append(top)
                    last[-1] = top
                remaining = (
                    HEARTBEAT_SECONDS - (monotonic() - sent) if sent is not None else 0
                )
                if not pending and not snapshot and remaining > 0:
                    stage = "waiting"
                    try:
                        await asyncio.wait_for(
                            self.changed.wait(), min(next_refresh(), remaining)
                        )
                    except TimeoutError:
                        pass
                    continue
                if design is not None:
                    continue
                pending.append(b"+\n" if snapshot else b".\n")
                proc.stdin.write(b"".join(pending))
                if not resuming and (snapshot or (styles and expanded < 0)):
                    sources = previews()
                    if snapshot or sources != last.get("previews"):
                        cameras.select(sources, expanded, play=playback)
                        last["previews"] = sources
                stage = "draining"
                await proc.stdin.drain()
                sent = monotonic()
                stage = "waiting"
                try:
                    await asyncio.wait_for(self.changed.wait(), next_refresh())
                except TimeoutError:
                    pass

        design = None
        editor_closed = asyncio.Event()
        delay = self.entry.options.get(RETURN_AFTER, DEFAULT_RETURN)
        if delay not in RETURN_TIMES:
            delay = DEFAULT_RETURN

        def layout(command="", *, applying=False):
            proc.stdin.write(
                (
                    ("!D" if de else "!E")
                    + "".join("0123456789ABCDEFG"[n] for n in counts)
                    + ":"
                    + "".join(
                        f"{tab:X}"
                        for tab in [*shown, *(k for k in self.tabs if k not in shown)]
                    )
                    + ":"
                    + delay
                    + "\n"
                    + self.labels
                    + "".join(
                        f"GRID {n} {cols} {rows}\n" for n, (cols, rows) in grids.items()
                    )
                    + ("DESIGN ON\n" if self.entry.options.get(WALL_EDIT, True) else "")
                    + ("ASSIST ON\n" if assist_shown and not applying else "")
                    + command
                ).encode()
            )

        # The button needs the satellite entity that runs the conversation.
        assist_shown = bool(
            self.entry.options.get(ASSIST, True) and self.coordinator.assist is not None
        )

        def tell_voice(data):
            if design is None:
                proc.stdin.write(data)

        def show_voice():
            """From here the panel takes the voice assistant's lines."""
            if assist_shown:
                self._voice = tell_voice
                voice = self.coordinator.assist
                tell_voice((voice.lines() if voice else b"") or b"ASSIST 0 0\n")

        resuming = False
        start_offset = 0
        if resume is not None:
            proc.stdin.write(b"DESIGN SAVED\n")
            if page in grids:
                cols, rows = grids[page]
                size = cols * rows
                start_offset = min(resume[1], counts[page] - 1) // size * size
            suffix = f" {start_offset}" if start_offset else ""
            layout(f"APPLY {page}{suffix}\n", applying=True)
        else:
            layout(f"START {page}\n" if page != shown[0] else "")
        if page == panel_pages.ENERGY:
            await energy_page()
        select(
            page,
            start_offset,
            panel_pages.first_slot(panel_pages.CLIMATE),
            panel_pages.first_slot(page) if page == panel_pages.ALARM else -1,
        )
        writer = asyncio.create_task(send())
        self.last_heartbeat = None
        lights = _LightDrag(self)

        async def run_action(message):
            # A longer action goes on, also when the window closes.
            task = self.hass.async_create_task(
                self._act(visible, message, expanded, catalog, agenda)
            )
            done, _ = await asyncio.wait([task], timeout=ACTION_SECONDS)
            if done and not task.cancelled() and (action := task.result()):
                if action == "assist":
                    if assist_shown and (voice := self.coordinator.assist):
                        voice.tap(True)
                    return
                for target in shown:
                    key = tuple(PAGES)[target] if target < len(PAGES) else target
                    if action == panel_pages.destination(key, self.custom):
                        proc.stdin.write(f"JUMP {active_page} {target}\n".encode())
                        await proc.stdin.drain()
                        break

        async def read():
            line = self._check(await proc.stdout.readline())
            while line.startswith(b"FAIL "):
                line = self._check(await proc.stdout.readline())
            if line == b"END 7\n":
                self.last_heartbeat = {
                    "phase": stage,
                    "seconds_since_drain": round(monotonic() - sent, 2)
                    if sent is not None
                    else None,
                    "view": "detail" if expanded >= 0 else "overview",
                    "sender": "running",
                }
                if writer.done():
                    error = None if writer.cancelled() else writer.exception()
                    self.last_heartbeat["sender"] = (
                        type(error).__name__ if error else "stopped"
                    )
            return line

        try:
            async with asyncio.timeout(12):
                line = await read()
            ready = (
                line == b"APPLIED\n" if resume is not None else self._panel_ready(line)
            )
            if not ready:
                return _exit_reason(line) or "startup_failed"
            if not self.idle():
                return "station_not_idle"
            if resume is None:
                started.set_result(True)
            self.failures = 0
            show_voice()
            while True:
                line = await read()
                if reason := _exit_reason(line):
                    return reason
                if writer.done():
                    writer.result()
                    return "sender_stopped"
                if not line:
                    return "connection_lost"
                if not self.idle():
                    return "station_not_idle"
                if line.startswith(b"D "):
                    if not self.entry.options.get(WALL_EDIT, True):
                        return "invalid_message"
                    if line in (b"D OPEN\n", b"D ADD\n") and design is None:
                        insert = line == b"D ADD\n"
                        if insert and (
                            active_page not in custom
                            or custom[active_page].get("card")
                            or tuple(visible.values()) != ("_empty",)
                        ):
                            return "invalid_message"
                        if expanded >= 0 and active_page != panel_pages.ALARM:
                            return "invalid_message"
                        words = await self.hass.async_add_executor_job(
                            panel_design.labels, de
                        )
                        if not self.idle() or not self.entry.options.get(
                            WALL_EDIT, True
                        ):
                            return "station_not_idle"
                        editor_closed.clear()
                        design = panel_design.Design(self.hass, self.entry, de, words)
                        pause_page()
                        self.changed.set()
                        response = design.start(
                            active_page, visit_offset, custom.get(active_page)
                        )
                        if (
                            insert
                            and design.view == design.preview
                            and design.room
                            and not design.ids
                            and not design.extras()
                        ):
                            design.go(design.insert)
                            response = design.render()
                    elif design is not None and not design.closed:
                        response = design.handle(line)
                        if design.saved:
                            return design.page_index, design.grid_offset
                        if design.closed:
                            if not self._layout_current():
                                # Discarded draft positions do not identify saved rooms.
                                previous = custom.get(active_page)
                                if previous:
                                    rooms = self.entry.options.get(
                                        panel_pages.ROOMS, []
                                    )
                                    for index, room in enumerate(
                                        rooms, len(panel_pages.PAGES)
                                    ):
                                        if room["name"].strip() == previous["name"]:
                                            return index, visit_offset
                                    return -1, 0
                                return active_page, visit_offset
                            design = None
                            watch_page()
                            rendered.clear()
                            last.clear()
                            editor_closed.set()
                            self.changed.set()
                    else:
                        return "invalid_message"
                    proc.stdin.write(response)
                    if design is None:
                        show_voice()
                    await proc.stdin.drain()
                    continue
                if design is not None:
                    continue
                if not self._layout_current():
                    if line.startswith((b"V ", b"R ")):
                        # Navigation is waiting for a full snapshot of the old slots.
                        return "layout_changed"
                    self.notice = (
                        "Layout geändert. Smart Home neu öffnen."
                        if de
                        else "Layout changed. Reopen Smart Home.",
                        monotonic() + 12,
                    )
                    self.changed.set()
                    continue
                if line.startswith(b"A ") and len(line) <= 72 and line.endswith(b"\n"):
                    if line.isascii():
                        access.perform(line[:-1].decode("ascii"))
                    del line
                    continue
                message = panel_entry.command(line)
                if message is None:
                    return
                if message.startswith("Q "):
                    fields = message.split()[1:]
                    if (
                        active_page not in shown
                        or len(fields) not in (1, 2)
                        or not all(v.isdecimal() and len(v) <= 2 for v in fields)
                    ):
                        continue
                    target = int(fields[0])
                    at = shown.index(active_page)
                    start = 0
                    if len(fields) == 2:
                        start = int(fields[1])
                        cols, height = grids.get(target, (1, 4))
                        if (
                            target != active_page
                            or expanded >= 0
                            or (target not in grids and target != panel_pages.CLIMATE)
                            or abs(start - visit_offset) != cols * height
                            or not valid_offset(target, start)
                        ):
                            continue
                    elif target == active_page or target not in (
                        shown[at - 1],
                        shown[(at + 1) % len(shown)],
                    ):
                        continue
                    rows = []
                    if target == panel_pages.ENERGY:
                        rows.append((await energy_page()).line(visible=False))
                    elif target in grids or not custom.get(target, {}).get("card"):
                        journal = None
                        if target == VISITOR_PAGE:
                            journal = Visitors(self.entry)
                            journal.load()
                        limit = counts[target]
                        if target in grids:
                            cols, height = grids[target]
                            limit = cols * height
                        elif target == panel_pages.CLIMATE:
                            limit = 5
                        indices = by_page[target]
                        if target == panel_pages.CLIMATE and len(fields) == 2:
                            selected = next(iter(visible))
                            indices = [i for i in indices if i != selected]
                            limit = 4
                        for i in indices[start : start + limit]:
                            key = self.mapping[i]
                            if journal:
                                row = journal.row(i, de)
                            elif key.startswith("_"):
                                continue
                            else:
                                row = tile(
                                    i,
                                    key,
                                    self.hass.states.get(key),
                                    unit,
                                    _area(self.hass, key),
                                    style=styles.get(key),
                                    de=de,
                                    hass=self.hass,
                                )
                            rows.append(b"PEEK " + row)
                    proc.stdin.write(
                        b"".join(rows) + f"SHOW {' '.join(fields)}\n".encode()
                    )
                    await proc.stdin.drain()
                    continue
                if message.startswith("TURN "):
                    parts = message.split()
                    if (
                        len(parts) == 3
                        and parts[1].isdecimal()
                        and parts[2] in ("1", "-1")
                    ):
                        boards.turn(int(parts[1]), int(parts[2]))
                    continue
                if message.startswith("M "):
                    parts = message.split()
                    if len(parts) == 7 and all(
                        v.removeprefix("-").isdecimal() and len(v) <= 6
                        for v in parts[1:]
                    ):
                        boards.gesture(*map(int, parts[1:]))
                    continue
                if message.startswith("B "):
                    parts = message.split()
                    if (
                        not boards.room
                        or len(parts) != 4
                        or not all(v.isdecimal() for v in parts[1:])
                    ):
                        continue
                    selected = boards.touch(*map(int, parts[1:]))
                    if isinstance(selected, tuple) and selected[0] == "power":
                        await self._act(visible, f"{selected[1]} power", expanded)
                    elif selected in visible and expanded < 0:
                        key = visible[selected]
                        style = styles.get(key, {})
                        action = panel_tiles.gesture_value(
                            key, style.get("tap_action", "default")
                        )
                        if action == "none":
                            continue
                        if action not in ("default", "more-info"):
                            state = self.hass.states.get(key)
                            if (
                                not state
                                or not panel_tiles.visible(style, state)
                                or not panel_tiles.supported_gesture(
                                    key, style["tap_action"]
                                )
                            ):
                                continue
                            message = f"{selected} " + (
                                "power" if action == "toggle" else "gesture0"
                            )
                            await run_action(message)
                            continue
                        role = "CAM" if key.startswith("camera.") else "ROW"
                        proc.stdin.write(f"OPEN {selected} {role}\n".encode())
                        await proc.stdin.drain()
                    continue
                if message.startswith(("S ", "T ")):
                    cameras.control(message)
                    continue
                if message.startswith("H "):
                    voice = self.coordinator.assist
                    if assist_shown and voice and message in ("H 0", "H 1"):
                        voice.tap(message == "H 1")
                    continue
                if boards.room and not message.startswith("V "):
                    continue
                if message.partition(" ")[0] == "CAMERA_ERROR":
                    cameras.decoder_failed(message.partition(" ")[2])
                    continue
                if message.startswith("W "):
                    # Only move the thumbnail window. Keep the page subscription
                    # and the header intact throughout a continuous scroll.
                    requested = message[2:]
                    if (
                        active_page == VISITOR_PAGE
                        and expanded < 0
                        and requested.isdecimal()
                        and len(requested) <= 4
                        and int(requested) % 2 == 0
                        and int(requested) <= 2 * ((cameras.visitors.total - 3) // 2)
                        and cameras.visitors.total > 4
                    ):
                        cameras.select({}, -1)
                        visit_offset = int(requested)
                        cameras.visitors.load(
                            visit_offset, refresh=False, overview=True
                        )
                        await cameras.visitors.check_recordings(self.hass, visible)
                        rows = b"".join(cameras.visitors.row(i, de) for i in visible)
                        proc.stdin.write(b"VISIT_ROW\n" + rows + b"+\n")
                        cameras.select(previews(), -1)
                        await proc.stdin.drain()
                    continue
                if message.startswith("E "):
                    parts = message.split()
                    if (
                        energy
                        and "_power" in visible.values()
                        and len(parts) == 3
                        and all(k.isdecimal() for k in parts[1:])
                        and energy.select(int(parts[1]), int(parts[2]))
                    ):
                        watch_page()
                        self.changed.set()
                    continue
                if message.startswith("L "):
                    if catalog.key and catalog.key == visible.get(expanded):
                        requested_page = message.removeprefix(f"L {expanded} ")
                        if requested_page.isdecimal():
                            catalog.turn(int(requested_page))
                    continue
                if message.startswith("P "):
                    if agenda.key and agenda.key == visible.get(expanded):
                        requested_page = message.removeprefix(f"P {expanded} ")
                        if requested_page.isdecimal():
                            agenda.turn(int(requested_page))
                    continue
                if message.startswith("F "):
                    if agenda.key and agenda.key == visible.get(expanded):
                        for period in (1, 2, 4):
                            if message == f"F {expanded} {period}":
                                agenda.choose(period)
                    continue
                if message.startswith(("V ", "R ")):
                    parts = message.split()
                    if len(parts) != 5:
                        return
                    target, offset, room, detail = map(int, parts[1:])
                    if (
                        assist_shown
                        and self.coordinator.assist
                        and self.mapping.get(detail, "").startswith(
                            ("camera.", "_visit")
                        )
                    ):
                        # A camera's view and a recording have the sound to themselves.
                        await self.coordinator.assist.stop()
                    if target == panel_pages.ENERGY and target in self.tabs:
                        await energy_page()
                    if parts[0] == "R":
                        if (
                            target == active_page == VISITOR_PAGE
                            and detail in visible
                            and visible[detail].startswith("_visit")
                            and offset == visit_offset
                        ):
                            select(target, offset, room, detail, play=True)
                        continue
                    if (
                        self._deferred
                        and detail >= 0
                        and panel_pages.page_for(detail) == target
                        and detail in self.mapping
                        and self._needs_handover(detail)
                    ):
                        if (
                            not valid_offset(target, offset)
                            or panel_pages.page_for(room) != panel_pages.CLIMATE
                        ):
                            return "invalid_message"
                        # Stop all producers before giving the input pipe back to the launcher.
                        self._voice = None
                        pause_page()
                        writer.cancel()
                        await asyncio.gather(writer, return_exceptions=True)
                        await cameras.close()
                        if not self.idle():
                            return "station_not_idle"
                        proc.stdin.write(b"HANDOVER\n")
                        await proc.stdin.drain()
                        async with asyncio.timeout(15):
                            reply = await read()
                        if reply != b"CAMERA_READY\n":
                            return _exit_reason(reply) or "display_not_ready"
                        if not self.idle():
                            return "station_not_idle"
                        self._deferred = False
                        resuming = True
                        layout(f"RESUME {target} {offset} {room} {detail}\n")
                        # Restore arrow targets without subscribing to hidden tiles.
                        for i, key in self.mapping.items():
                            if (
                                panel_pages.page_for(i) == target
                                and i != detail
                                and key.startswith(("camera.", "image."))
                            ):
                                proc.stdin.write(
                                    tile(
                                        i,
                                        key,
                                        self.hass.states.get(key),
                                        unit,
                                        style=styles.get(key),
                                        de=de,
                                        hass=self.hass,
                                    )
                                )
                        select(target, offset, room, detail)
                        writer = asyncio.create_task(send())
                        async with asyncio.timeout(12):
                            reply = await read()
                        if not self._panel_ready(reply):
                            return _exit_reason(reply) or "startup_failed"
                        if not self.idle():
                            return "station_not_idle"
                        resuming = False
                        show_voice()
                        cameras.select(previews(), expanded)
                        continue
                    select(target, offset, room, detail)
                    continue
                if await lights.submit(visible, message, expanded):
                    continue
                await run_action(message)
        finally:
            self._voice = None
            pause_page()
            writer.cancel()
            self._camera = None
            cameras.ended("panel_exit")
            await asyncio.gather(writer, return_exceptions=True)
            await lights.flush()
            await boards.close()
            await catalog.close()
            await forecasts.close()
            await agenda.close()
            # Release the display before waiting on a slow remote camera.
            if cameras.jobs and not self.idle():
                proc.stdin.close()
            await cameras.close()
            await charts.close()
            if energy:
                await energy.close()
