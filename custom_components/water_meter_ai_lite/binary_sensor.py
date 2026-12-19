from homeassistant.components.binary_sensor import BinarySensorEntity,BinarySensorDeviceClass
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from .const import DOMAIN

ITEMS={"camera":("Kamera online","camera_online","connectivity"),"sd_available":("microSD tilgængeligt","sd_available","connectivity"),"sd_mounted":("microSD monteret","sd_mounted","connectivity"),"sd_overwrite":("Automatisk microSD-overskrivning","sd_overwrite_active","running"),"sd_formatting":("Formatering af microSD i gang","sd_formatting","running"),"sd_error_state":("Fejl ved microSD","sd_error_active","problem"),"leak":("Mulig vandlækage","possible_leak","problem"),"stale":("Målerstand forældet","stale","problem"),"sample_overexposed":("Prøvebillede muligvis overeksponeret","sample_overexposed","problem")}
async def async_setup_entry(hass,entry,async_add_entities):
    c=hass.data[DOMAIN][entry.entry_id]
    async_add_entities([WaterBinary(c,entry.entry_id,key,*info) for key,info in ITEMS.items()])
class WaterBinary(CoordinatorEntity,BinarySensorEntity):
    _attr_has_entity_name=True
    def __init__(self,c,eid,key,name,field,device):
        super().__init__(c); self.key=key; self.field=field; self._attr_name=name; self._attr_unique_id=f'{eid}_{key}'; self._attr_device_class=device
        self._attr_device_info={"identifiers":{(DOMAIN,eid)},"name":"Water Meter AI Lite","manufacturer":"Local","model":"Kamstrup Multical 21 reader"}
    @property
    def is_on(self):
        data=self.coordinator.data or {}
        if self.key=="sd_available": return bool((data.get("sd_card") or {}).get("available",False))
        if self.key=="sd_mounted": return bool((data.get("sd_card") or {}).get("mounted",False))
        if self.key=="sd_overwrite": return bool((data.get("sd_card") or {}).get("overwrite_active",False))
        if self.key=="sd_formatting": return bool((data.get("sd_card") or {}).get("formatting",False))
        if self.key=="sd_error_state":
            card=data.get("sd_card") or {}
            return bool(card.get("error") and not card.get("available"))
        if self.key=="sample_overexposed": return bool(((data.get("sample") or {}).get("overexposed")))
        return bool(data.get(self.field,False))
    @property
    def available(self):
        if self.key=="sample_overexposed":
            return (self.coordinator.data or {}).get("sample",{}).get("overexposed") is not None
        if self.key.startswith("sd_"):
            return (self.coordinator.data or {}).get("sd_card") is not None
        if self.key=="leak":
            return "leak_monitoring_status" in (self.coordinator.data or {})
        return super().available
    @property
    def extra_state_attributes(self):
        data=self.coordinator.data or {}
        if self.key=="leak":
            return {"gennemsnit_l_min":data.get("leak_average_lpm"),
                    "observeret_minutter":data.get("leak_observed_minutes"),
                    "minimum_l_min":data.get("leak_lpm"),
                    "krævet_varighed_min":data.get("leak_duration_minutes")}
        return {"stale":data.get("stale",True),"error":data.get("error")}
