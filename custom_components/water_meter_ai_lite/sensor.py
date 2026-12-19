"""Small Home Assistant sensor set for Water Meter AI Lite."""
from datetime import datetime, timezone

from homeassistant.components.sensor import SensorEntity
from homeassistant.const import EntityCategory
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN

SENSORS = {
    "total": ("Samlet vandforbrug", "value_m3", "m³", "water", "total_increasing"),
    "flow": ("Aktuelt flow", "flow_lpm", "L/min", "volume_flow_rate", "measurement"),
    "today": ("Vandforbrug i dag", "today_m3", "m³", None, "measurement"),
    "yesterday": ("Vandforbrug i går", "yesterday_m3", "m³", None, "measurement"),
    "last_24_hours": ("Vandforbrug seneste 24 timer", "last_24_hours_m3", "m³", None, "measurement"),
    "week": ("Vandforbrug denne uge", "week_m3", "m³", None, "measurement"),
    "last_week": ("Vandforbrug sidste uge", "last_week_m3", "m³", None, "measurement"),
    "month": ("Vandforbrug denne måned", "month_m3", "m³", None, "measurement"),
    "last_month": ("Vandforbrug sidste måned", "last_month_m3", "m³", None, "measurement"),
    "year": ("Vandforbrug i år", "year_m3", "m³", None, "measurement"),
    "last_year": ("Vandforbrug sidste år", "last_year_m3", "m³", None, "measurement"),
    "price": ("Vandpris", "price_per_m3", "kr./m³", None, "measurement"),
    "water_price": ("Vandpris", "water_price_per_m3", "kr./m³", None, "measurement"),
    "wastewater_fee": ("Vandafledningsafgift", "wastewater_fee_per_m3", "kr./m³", None, "measurement"),
    "cost_today": ('Vandomkostning i dag', "cost_today", "kr.", None, "measurement"),
    "cost_yesterday": ('Vandomkostning i går', "cost_yesterday", "kr.", None, "measurement"),
    "cost_24_hours": ('Vandomkostning seneste 24 timer', "cost_last_24_hours", "kr.", None, "measurement"),
    "cost_week": ('Vandomkostning denne uge', "cost_week", "kr.", None, "measurement"),
    "cost_last_week": ('Vandomkostning sidste uge', "cost_last_week", "kr.", None, "measurement"),
    "cost_month": ('Vandomkostning denne måned', "cost_month", "kr.", None, "measurement"),
    "cost_last_month": ('Vandomkostning sidste måned', "cost_last_month", "kr.", None, "measurement"),
    "cost_year": ('Vandomkostning i år', "cost_year", "kr.", None, "measurement"),
    "cost_last_year": ('Vandomkostning sidste år', "cost_last_year", "kr.", None, "measurement"),
    "cost_total": ("Samlede registrerede vandudgifter", "cost_total", "kr.", None, "total"),
    "confidence": ("PP-OCR confidence, ukalibreret", "confidence", "%", None, "measurement"),
    "last_valid": ('Seneste gyldige aflæsningstidspunkt', "last_valid", None, "timestamp", None),
    "error": ("Aflæsningsstatus", "error", None, None, None),
    "calibration": ("Kalibreringsstatus", "calibration_state", None, None, None),
    "fallback_status": ("Fallback-status", "fallback_status", None, None, None),
    "leak_monitoring_status": ("L\u00e6kageoverv\u00e5gning", "leak_monitoring_status", None, None, None),
    "sample_status": ("Seneste kameraoptagelse", "status", None, None, None),
    "sample_time": ("Tidspunkt for seneste prøvebillede", "last_success", None, "timestamp", None),
    "sample_resolution": ("Prøvebilledets opløsning", "resolution", None, None, None),
    "sample_lcd_digits": ("PP-OCRv5 forslag, ubekræftet", "lcd_digits", None, None, None),
    "sample_lcd_confidence": ("PP-OCR confidence, ukalibreret", "lcd_confidence", "%", None, "measurement"),
    "sample_lcd_reason": ("Årsag til afvist prøvebillede", "lcd_error", None, None, None),
    "sd_error": ("microSD-status", "sd_error", None, None, None),
    "sd_capacity": ("microSD-kapacitet", "capacity_bytes", "GB", "data_size", "measurement"),
    "sd_used": ("microSD-brugt", "used_bytes", "GB", "data_size", "measurement"),
    "sd_free": ("microSD-ledigt", "free_bytes", "GB", "data_size", "measurement"),
    "sd_fill": ("microSD-pladsforbrug", "fill_percent", "%", None, "measurement"),
    "sd_images": ("Gemte microSD-billeder", "image_count", "billeder", None, "total_increasing"),
    "sd_oldest": ("Ældste microSD-billede", "oldest_image", None, None, None),
    "sd_newest": ("Nyeste microSD-billede", "newest_image", None, None, None),
    "sd_last_write": ("Seneste microSD-skrivning", "last_write_epoch", None, "timestamp", None),
    "sd_overwrite_count": ("Overskrevne microSD-billeder", "overwrite_count", "billeder", None, "total_increasing"),
    "sd_format_status": ("Formateringsstatus", "formatting", None, None, None),
}


def _error_state(data):
    """Return a real error or an explicit healthy state, never `unknown`."""
    error = data.get("error")
    return str(error) if error else "Ingen aktiv fejl"


async def async_setup_entry(hass, entry, async_add_entities):
    coordinator = hass.data[DOMAIN][entry.entry_id]
    async_add_entities([WaterSensor(coordinator, entry.entry_id, key, info) for key, info in SENSORS.items()])


class WaterSensor(CoordinatorEntity, SensorEntity):
    _attr_has_entity_name = True

    def __init__(self, coordinator, entry_id, key, info):
        super().__init__(coordinator)
        self.key=key; self.info=info
        self._attr_unique_id=f"{entry_id}_{key}"
        self._attr_name=info[0]
        self._attr_native_unit_of_measurement=info[2]
        self._attr_state_class=info[4]
        self._attr_device_class=info[3]
        if key.startswith(("sample_","sd_")) or key in {"camera_online","calibration","fallback_status","leak_monitoring_status"}:
            self._attr_entity_category=EntityCategory.DIAGNOSTIC
        self._attr_device_info={"identifiers":{(DOMAIN,entry_id)},"name":"Water Meter AI Lite",
                                "manufacturer":"Local","model":"Kamstrup Multical 21 reader"}

    @property
    def native_value(self):
        data=self.coordinator.data or {}
        if self.key=="error":
            # A missing error is a normal operating state, not an unavailable entity.
            return _error_state(data)
        if self.key=="total": return (data.get("last_valid") or {}).get("value_m3")
        if self.key=="last_valid":
            ts=(data.get("last_valid") or {}).get("timestamp")
            return datetime.fromtimestamp(ts,timezone.utc) if ts else None
        if self.key in {"fallback_status", "leak_monitoring_status"}:
            value=data.get(self.info[1], "ukendt")
            translations={"active":"Aktiv","monitoring":"Overv\u00e5ger","waiting":"Afventer historik","disabled":"Deaktiveret","paused":"Pauset","limited":"Begr\u00e6nset overv\u00e5gning","insufficient_data":"Afventer tilstr\u00e6kkelige data","unavailable":"Utilg\u00e6ngelig","invalid_data":"Ugyldige m\u00e5ledata"}
            return translations.get(value, value)
        if self.key=="confidence":
            value=(data.get("reading") or {}).get("confidence")
            return round(float(value)*100,1) if value is not None else None
        if self.key.startswith("sample_"):
            sample=data.get("sample") or {}
            value=sample.get(self.info[1])
            if self.key=="sample_time":
                return datetime.fromtimestamp(float(value),timezone.utc) if value else None
            if self.key=="sample_lcd_confidence" and value is not None: return round(float(value)*100,1)
            if self.key=="sample_lcd_reason": return value or "Ingen afvisningsgrund"
            return value
        if self.key=="sd_error": return (data.get("sd_card") or {}).get("error") or "Tilgængeligt"
        if self.key.startswith("sd_"):
            card=data.get("sd_card") or {}
            value=card.get(self.info[1])
            if self.key in {"sd_capacity","sd_used","sd_free"}:
                return round(float(value or 0)/1_000_000_000,3)
            if self.key=="sd_fill":
                capacity=float(card.get("capacity_bytes") or 0)
                return round(100*float(card.get("used_bytes") or 0)/capacity,1) if capacity>0 else None
            if self.key=="sd_last_write":
                return datetime.fromtimestamp(float(value),timezone.utc) if value else None
            if self.key=="sd_format_status":
                return "Formatering i gang" if value else ("Klar" if card.get("mounted") else "Ikke monteret")
            return value
        return data.get(self.info[1])

    @property
    def extra_state_attributes(self):
        data=self.coordinator.data or {}
        attrs={"stale":data.get("stale",True),"error":data.get("error")}
        if self.key=="total": attrs["last_valid"]=data.get("last_valid")
        if self.key.startswith("sample_"): attrs["sample"]=data.get("sample")
        if self.key.startswith("sd_"): attrs["sd_card"]=data.get("sd_card")
        return attrs
