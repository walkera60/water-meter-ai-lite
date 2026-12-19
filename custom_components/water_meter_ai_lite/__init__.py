"""Local polling integration for Water Meter AI Lite."""
from datetime import datetime, timedelta
import logging
from zoneinfo import ZoneInfo

from aiohttp import ClientError
from homeassistant.components import persistent_notification
from homeassistant.const import CONF_URL
from homeassistant.core import SupportsResponse
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
import voluptuous as vol

from .const import DOMAIN, PLATFORMS

_LOGGER = logging.getLogger(__name__)
CHART_SERVICE = "chart_data"
CHART_PERIODS = ("last24h", "last30d", "last12w", "last12m", "calendar_year", "year_to_year")


def _chart_timestamps(period, selected, labels, timezone_name="Europe/Copenhagen"):
    """Return local-time bucket timestamps matching the meter's chart API."""
    from datetime import date

    tz = ZoneInfo(timezone_name)
    now = datetime.now(tz)
    if period == "last24h":
        anchor = date.fromisoformat(selected) if selected else now.date()
        if anchor == now.date():
            window_start = now.timestamp() - 24 * 3600
            starts = [datetime.fromtimestamp(window_start, tz)]
            boundary = datetime.fromtimestamp(window_start, tz).replace(
                minute=0, second=0, microsecond=0
            ).timestamp()
            if boundary <= window_start:
                boundary += 3600
            while boundary <= now.timestamp():
                starts.append(datetime.fromtimestamp(boundary, tz))
                boundary += 3600
            return [value.timestamp() * 1000 for value in starts]
        start = datetime.combine(anchor, datetime.min.time(), tz)
        end = datetime.combine(anchor + timedelta(days=1), datetime.min.time(), tz)
        count = int((end.timestamp() - start.timestamp()) // 3600)
        return [datetime.fromtimestamp(start.timestamp() + 3600 * i, tz).timestamp() * 1000
                for i in range(count)]
    if period == "last30d":
        anchor = date.fromisoformat(selected) if selected else now.date()
        end = datetime.combine(anchor, datetime.min.time(), tz)
        return [(end - timedelta(days=i)).timestamp() * 1000 for i in range(29, -1, -1)]
    if period == "last12w":
        anchor = date.fromisoformat(selected) if selected else now.date()
        monday = anchor - timedelta(days=anchor.weekday())
        end = datetime.combine(monday, datetime.min.time(), tz)
        return [(end - timedelta(weeks=i)).timestamp() * 1000 for i in range(11, -1, -1)]
    if period == "last12m":
        year, month = map(int, (selected or now.strftime("%Y-%m")).split("-"))
        starts = []
        for offset in range(11, -1, -1):
            y, m = year, month - offset
            while m <= 0:
                y -= 1
                m += 12
            starts.append(datetime(y, m, 1, tzinfo=tz))
        return [value.timestamp() * 1000 for value in starts]
    if period == "calendar_year":
        year = int(selected or now.year)
        return [datetime(year, month, 1, tzinfo=tz).timestamp() * 1000 for month in range(1, 13)]
    if period == "year_to_year":
        return [datetime(int(label), 1, 1, tzinfo=tz).timestamp() * 1000 for label in labels]
    raise HomeAssistantError("Ukendt diagramperiode")


async def async_setup_entry(hass, entry):
    session = async_get_clientsession(hass)
    base = entry.data[CONF_URL].rstrip("/")
    leak_state = {"active": False}
    notification_id = f"{DOMAIN}_{entry.entry_id}_possible_leak"

    async def update():
        try:
            async with session.get(f"{base}/api/status", timeout=10) as response:
                response.raise_for_status()
                data = await response.json()
                active = bool(data.get("automatic_recording")) and bool(data.get("possible_leak"))
                if active and not leak_state["active"]:
                    message = (
                        f"Vedvarende vandforbrug er målt til {data.get('leak_average_lpm')} L/min "
                        f"over {data.get('leak_observed_minutes')} min. Kontrollér vandinstallationen."
                    )
                    persistent_notification.async_create(
                        hass, message, title="Mulig vandlækage", notification_id=notification_id
                    )
                elif not active and leak_state["active"]:
                    persistent_notification.async_dismiss(hass, notification_id)
                leak_state["active"] = active
                return data
        except (ClientError, TimeoutError, ValueError) as err:
            raise UpdateFailed(str(err)) from err

    try:
        async with session.post(f"{base}/api/options", json={"time_zone": hass.config.time_zone}, timeout=10) as response:
            response.raise_for_status()
    except (ClientError, TimeoutError) as err:
        _LOGGER.warning("Could not sync Home Assistant timezone to water meter runtime: %s", err)

    coordinator = DataUpdateCoordinator(
        hass, _LOGGER, name=DOMAIN, update_method=update,
        update_interval=timedelta(seconds=30),
    )
    await coordinator.async_config_entry_first_refresh()
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator

    async def chart_data(call):
        period = call.data["period"]
        selected = call.data.get("selected")
        params = {"period": period}
        if selected:
            params["selected"] = selected
        try:
            async with session.get(f"{base}/api/chart", params=params, timeout=15) as response:
                response.raise_for_status()
                result = await response.json()
        except (ClientError, TimeoutError, ValueError) as err:
            raise HomeAssistantError(f"Vanddiagramdata kunne ikke hentes: {err}") from err
        bucket_timestamps = result.get("bucket_timestamps")
        if isinstance(bucket_timestamps, list) and len(bucket_timestamps) == len(result.get("labels", [])):
            result["timestamps"] = [float(value) * 1000 for value in bucket_timestamps]
        else:
            result["timestamps"] = _chart_timestamps(period, selected, result.get("labels", []), hass.config.time_zone)
        result["timezone"] = hass.config.time_zone
        return result

    if not hass.services.has_service(DOMAIN, CHART_SERVICE):
        hass.services.async_register(
            DOMAIN,
            CHART_SERVICE,
            chart_data,
            schema=vol.Schema({
                vol.Required("period"): vol.In(CHART_PERIODS),
                vol.Optional("selected"): str,
            }),
            supports_response=SupportsResponse.ONLY,
        )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass, entry):
    if unload_ok := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        hass.data[DOMAIN].pop(entry.entry_id)
        if not hass.data[DOMAIN]:
            hass.services.async_remove(DOMAIN, CHART_SERVICE)
    return unload_ok
