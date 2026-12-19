"""Numeric Water Meter AI Lite controls exposed as native HA entities."""

from homeassistant.components.number import NumberEntity, NumberMode
from homeassistant.const import CONF_URL, EntityCategory
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN


CONTROLS = {
    "led": ("Kameralys", "led", "%", 0, 100, 1, "/api/camera/settings"),
    "water_price": ("Vandpris", "water_price_per_m3", "kr./m³", 0, 100000, 0.01, "/api/tariff"),
    "sewer_fee": ("Vandafledningsafgift", "wastewater_fee_per_m3", "kr./m³", 0, 100000, 0.01, "/api/tariff"),
    "max_flow": ("Maksimalt vandflow", "max_flow_lpm", "L/min", 0.1, 1000, 0.1, "/api/options"),
    "leak_flow": ("Lækagegrænse", "leak_lpm", "L/min", 0, 100, 0.1, "/api/options"),
    "leak_duration": ("Lækagevarighed", "leak_duration_minutes", "min", 1, 1440, 1, "/api/options"),
    "leak_max_continuous": ("Maksimalt sammenh\u00e6ngende l\u00e6kageforbrug", "leak_max_continuous_liters", "L", 0, 100000, 1, "/api/options"),
    "leak_high_flow": ("Gr\u00e6nse for h\u00f8jt flow", "leak_high_flow_lpm", "L/min", 0, 1000, 0.1, "/api/options"),
    "fallback_delay": ("Fallbackforsinkelse", "fallback_delay_minutes", "min", 1, 1440, 1, "/api/options"),
    "fallback_history": ("Fallbackhistorik", "fallback_history_days", "d", 7, 365, 1, "/api/options"),
    "capture_interval": ("Fotointerval", "interval_seconds", "s", 60, 3600, 60, "/api/options"),
}


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = hass.data[DOMAIN][entry.entry_id]
    session = async_get_clientsession(hass)
    async_add_entities([
        WaterNumber(coordinator, entry.entry_id, entry.data[CONF_URL], session, key, spec)
        for key, spec in CONTROLS.items()
    ])


class WaterNumber(CoordinatorEntity, NumberEntity):
    _attr_has_entity_name = True
    _attr_mode = NumberMode.BOX
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator, entry_id, base, session, key, spec):
        super().__init__(coordinator)
        self.key = key
        self.field = spec[1]
        self.path = spec[6]
        self.base = base.rstrip("/")
        self.session = session
        self._attr_name = spec[0]
        self._attr_native_unit_of_measurement = spec[2]
        self._attr_native_min_value = spec[3]
        self._attr_native_max_value = spec[4]
        self._attr_native_step = spec[5]
        self._attr_unique_id = f"{entry_id}_{key}"
        self._attr_device_info = {
            "identifiers": {(DOMAIN, entry_id)},
            "name": "Water Meter AI Lite",
            "manufacturer": "Local",
            "model": "Kamstrup Multical 21 reader",
        }

    @property
    def native_value(self):
        data = self.coordinator.data or {}
        if self.key == "led":
            return (data.get("camera_settings") or {}).get("led", 50)
        return data.get(self.field)

    async def async_set_native_value(self, value):
        data = self.coordinator.data or {}
        value = int(value) if self.key in {"led", "leak_duration", "leak_max_continuous", "fallback_delay", "fallback_history", "capture_interval"} else float(value)
        if self.path == "/api/tariff":
            current = float(data.get("water_price_per_m3", 0))
            sewer = float(data.get("wastewater_fee_per_m3", 0))
            body = {
                "water_price_per_m3": value if self.key == "water_price" else current,
                "wastewater_fee_per_m3": value if self.key == "sewer_fee" else sewer,
            }
        else:
            body = {("led" if self.key == "led" else self.field.replace("interval_seconds", "interval")): value}
        try:
            async with self.session.post(self.base + self.path, json=body, timeout=15) as response:
                result = await response.json()
                if response.status >= 400:
                    raise HomeAssistantError(result.get("error", "Indstillingen kunne ikke gemmes"))
        except HomeAssistantError:
            raise
        except Exception as exc:
            raise HomeAssistantError(f"Indstillingen kunne ikke gemmes: {exc}") from exc
        await self.coordinator.async_request_refresh()
