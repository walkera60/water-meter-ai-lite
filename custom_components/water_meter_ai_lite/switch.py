"""Persistent control for automatic water consumption recording."""
from homeassistant.components.switch import SwitchEntity
from homeassistant.const import CONF_URL, EntityCategory
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([AutomaticRecordingSwitch(
        coordinator, entry.entry_id, entry.data[CONF_URL], async_get_clientsession(hass)
    ), ControlSwitch(coordinator, entry.entry_id, entry.data[CONF_URL], async_get_clientsession(hass),
                     "fallback_enabled", "Automatisk fallback-estimering", "backup-restore"),
        ControlSwitch(coordinator, entry.entry_id, entry.data[CONF_URL], async_get_clientsession(hass),
                     "leakage_enabled", "L\u00e6kageoverv\u00e5gning", "water-alert"),
    ])


class AutomaticRecordingSwitch(CoordinatorEntity, SwitchEntity):
    _attr_has_entity_name = True
    _attr_name = "Automatisk vandregistrering"

    def __init__(self, coordinator, entry_id, base, session):
        super().__init__(coordinator)
        self.base = base.rstrip("/")
        self.session = session
        self._attr_unique_id = f"{entry_id}_automatic_recording"
        self._attr_icon = "mdi:water-sync"
        self._attr_device_info = {
            "identifiers": {(DOMAIN, entry_id)},
            "name": "Water Meter AI Lite",
            "manufacturer": "Local",
            "model": "Kamstrup Multical 21 reader",
        }

    @property
    def is_on(self):
        return bool((self.coordinator.data or {}).get("automatic_recording", False))

    async def _set(self, enabled):
        try:
            async with self.session.post(
                f"{self.base}/api/recording", json={"enabled": enabled}, timeout=10
            ) as response:
                result = await response.json()
                if response.status >= 400:
                    raise HomeAssistantError(result.get("error", "Kunne ikke ændre registrering"))
        except HomeAssistantError:
            raise
        except Exception as exc:
            raise HomeAssistantError(f"Kunne ikke ændre vandregistrering: {exc}") from exc
        await self.coordinator.async_request_refresh()

    async def async_turn_on(self, **kwargs):
        await self._set(True)

    async def async_turn_off(self, **kwargs):
        await self._set(False)


class ControlSwitch(CoordinatorEntity, SwitchEntity):
    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator, entry_id, base, session, field, name, icon):
        super().__init__(coordinator)
        self.field, self.base, self.session = field, base.rstrip("/"), session
        self._attr_name = name
        self._attr_icon = f"mdi:{icon}"
        self._attr_unique_id = f"{entry_id}_{field}"
        self._attr_device_info = {
            "identifiers": {(DOMAIN, entry_id)}, "name": "Water Meter AI Lite",
            "manufacturer": "Local", "model": "Kamstrup Multical 21 reader",
        }

    @property
    def is_on(self):
        return bool((self.coordinator.data or {}).get(self.field, True))

    async def _set(self, enabled):
        try:
            async with self.session.post(f"{self.base}/api/options", json={self.field: enabled}, timeout=10) as response:
                result = await response.json()
                if response.status >= 400:
                    raise HomeAssistantError(result.get("error", "Indstillingen kunne ikke gemmes"))
        except HomeAssistantError:
            raise
        except Exception as exc:
            raise HomeAssistantError(f"Indstillingen kunne ikke gemmes: {exc}") from exc
        await self.coordinator.async_request_refresh()

    async def async_turn_on(self, **kwargs):
        await self._set(True)

    async def async_turn_off(self, **kwargs):
        await self._set(False)
