"""Manual sample capture and full-frame self-calibration controls."""
import time

from homeassistant.components.button import ButtonEntity
from homeassistant.const import CONF_URL
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .archive import async_move, async_select_edge
from .const import DOMAIN

BUTTONS = {
    "capture": ("Tag prøvebillede", "/api/sample"),
    "calibrate": ("Start selvkalibrering", "/api/calibrate"),
    "archive_previous": ("Forrige billede i SD-arkiv", "archive_previous"),
    "archive_next": ("Næste billede i SD-arkiv", "archive_next"),
    "archive_oldest": ("Ældste billede i SD-arkiv", "archive_oldest"),
    "archive_newest": ("Nyeste billede i SD-arkiv", "archive_newest"),
}


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = hass.data[DOMAIN][entry.entry_id]
    base = entry.data[CONF_URL]
    session = async_get_clientsession(hass)
    async_add_entities([
        WaterButton(coordinator, entry.entry_id, key, name, path, session, base)
        for key, (name, path) in BUTTONS.items()
    ])


class WaterButton(CoordinatorEntity, ButtonEntity):
    _attr_has_entity_name = True

    def __init__(self, coordinator, entry_id, key, name, path, session, base):
        super().__init__(coordinator)
        self._attr_name = name
        self._attr_unique_id = f"{entry_id}_{key}"
        self.path = path
        self.session = session
        self.base = base.rstrip("/")
        self._attr_device_info = {
            "identifiers": {(DOMAIN, entry_id)}, "name": "Water Meter AI Lite",
            "manufacturer": "Local", "model": "Kamstrup Multical 21 reader",
        }

    async def async_press(self):
        if self.path in {"archive_previous", "archive_next"}:
            await async_move(self.coordinator, self.session, self.base,
                             -1 if self.path == "archive_previous" else 1)
            return
        if self.path in {"archive_oldest", "archive_newest"}:
            await async_select_edge(self.coordinator, self.session, self.base,
                                    "oldest" if self.path == "archive_oldest" else "newest")
            return
        if self.path == "/api/capture":
            data = dict(self.coordinator.data or {})
            sample = dict(data.get("sample") or {})
            sample.update(status="capturing", attempted_at=time.time(),
                          stale=bool(sample.get("last_success")), error=None)
            data["sample"] = sample
            self.coordinator.async_set_updated_data(data)
        try:
            async with self.session.post(self.base + self.path, json={}, timeout=90) as response:
                result = await response.json()
                if response.status >= 400:
                    raise HomeAssistantError(result.get("error", "Kamerafunktionen fejlede"))
        finally:
            await self.coordinator.async_request_refresh()
