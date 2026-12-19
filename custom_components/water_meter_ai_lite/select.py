"""On-demand HA-local date selector for the ESP32 SD-card archive."""

from homeassistant.components.select import SelectEntity
from homeassistant.const import CONF_URL
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .archive import archive_date_options, async_load_date
from .const import DOMAIN


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = hass.data[DOMAIN][entry.entry_id]
    if not hasattr(coordinator, "archive_state"):
        coordinator.archive_state = {
            "date": None, "images": [], "index": -1, "offset": 0,
            "date_count": 0, "error": None,
        }
    async_add_entities([
        WaterArchiveDate(coordinator, entry.entry_id, entry.data[CONF_URL],
                         async_get_clientsession(hass))
    ])


class WaterArchiveDate(CoordinatorEntity, SelectEntity):
    _attr_has_entity_name = True
    _attr_name = "Dato i SD-billedarkiv"
    _attr_icon = "mdi:calendar-image"

    def __init__(self, coordinator, entry_id, base, session):
        super().__init__(coordinator)
        self.base = base.rstrip("/")
        self.session = session
        self._attr_unique_id = f"{entry_id}_sd_archive_date"
        self._attr_device_info = {
            "identifiers": {(DOMAIN, entry_id)}, "name": "Water Meter AI Lite",
            "manufacturer": "Local", "model": "Kamstrup Multical 21 reader",
        }

    @property
    def options(self):
        card = (self.coordinator.data or {}).get("sd_card") or {}
        return archive_date_options(card, self.hass.config.time_zone)

    @property
    def current_option(self):
        selected = self.coordinator.archive_state.get("date")
        options = self.options
        # A select entity with options but a None current_option renders
        # "Unknown" in Lovelace. Default the untouched archive to newest local day.
        return selected if selected in options else (options[-1] if options else None)

    @property
    def available(self):
        card = (self.coordinator.data or {}).get("sd_card") or {}
        return bool(card.get("available")) and bool(self.options)

    @property
    def extra_state_attributes(self):
        return {"error": self.coordinator.archive_state.get("error")}

    async def async_select_option(self, option):
        try:
            if not await async_load_date(self.coordinator, self.session, self.base, option, newest=True):
                # Empty days remain selectable, but they explicitly clear the
                # current image rather than leaving an unrelated old image shown.
                return
        except Exception as exc:
            state = self.coordinator.archive_state
            state.update(date=option, images=[], index=-1, offset=0,
                         date_count=0, error=str(exc))
            self.coordinator.async_set_updated_data(dict(self.coordinator.data or {}))
            raise HomeAssistantError(f"SD-arkivet kunne ikke læses: {exc}") from exc
