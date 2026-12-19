import time
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from homeassistant.components.camera import Camera
from homeassistant.const import CONF_URL
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from .const import DOMAIN

IMAGES={"original":("Originalt vandmålerbillede","original.jpg"),
        "display":("Korrigeret LCD-display","display.jpg"),
        "archive":("Seneste billede i SD-arkivet",None)}

async def async_setup_entry(hass,entry,async_add_entities):
    coordinator=hass.data[DOMAIN][entry.entry_id]
    base=entry.data[CONF_URL]
    session=async_get_clientsession(hass)
    async_add_entities([WaterImageCamera(coordinator,entry.entry_id,key,name,filename,base,session)
                        for key,(name,filename) in IMAGES.items()])

class WaterImageCamera(CoordinatorEntity,Camera):
    _attr_has_entity_name=True
    _attr_content_type="image/jpeg"
    def __init__(self,coordinator,entry_id,key,name,filename,base,session):
        super().__init__(coordinator)
        # CoordinatorEntity does not initialize Camera's token/WebRTC fields.
        # HA 2026.12 reads those fields when the entity is added.
        Camera.__init__(self)
        self._attr_unique_id=f"{entry_id}_{key}_image"
        self._attr_name=name
        self.filename=filename
        self.base=base.rstrip("/")
        self.session=session
        self._attr_device_info={"identifiers":{(DOMAIN,entry_id)},"name":"Water Meter AI Lite",
                                "manufacturer":"Local","model":"Kamstrup Multical 21 reader"}
    async def async_camera_image(self,width=None,height=None):
        try:
            if self.filename is None:
                archive=getattr(self.coordinator,"archive_state",{})
                images=archive.get("images") or []
                index=int(archive.get("index",len(images)-1))
                selected=(images[index] if images and 0<=index<len(images) else None)
                path=selected.get("path") if selected else None
                if not path and not archive.get("date"):
                    card=(self.coordinator.data or {}).get("sd_card") or {}
                    path=card.get("newest_image")
                if not path or not path.lower().endswith(".jpg"):
                    return None
                url=f"{self.base}/archive-image"
                # The SD path itself is the cache identity. Do not generate a
                # different URL for the same selected archive image.
                params={"path":path}
            else:
                url=f"{self.base}/media/{self.filename}"
                params={"_":str(time.time_ns())}
            async with self.session.get(url, params=params,
                                        headers={"Cache-Control":"no-cache"},timeout=20) as response:
                if response.status!=200: return None
                return await response.read()
        except Exception:
            return None

    @property
    def extra_state_attributes(self):
        if self.filename is None:
            archive=getattr(self.coordinator,"archive_state",{})
            images=archive.get("images") or []
            index=int(archive.get("index",len(images)-1))
            selected=(images[index] if images and 0<=index<len(images) else None)
            card=((self.coordinator.data or {}).get("sd_card") or {})
            path=(selected.get("path") if selected else
                  None if archive.get("date") else card.get("newest_image"))
            stamp=(selected.get("timestamp") if selected else None)
            if stamp is None:
                from .archive import archive_timestamp
                stamp=archive_timestamp(path)
            timezone_name=getattr(self.coordinator.hass.config,"time_zone","Europe/Copenhagen")
            captured=None
            if stamp is not None:
                captured=datetime.fromtimestamp(float(stamp),timezone.utc).astimezone(ZoneInfo(timezone_name))
            date_count=int(archive.get("date_count") or 0)
            offset=int(archive.get("offset") or 0)
            return {"archive_date":archive.get("date"),"archive_path":path,
                    "archive_image_id":path,"archive_timestamp":stamp,
                    "archive_capture_time":captured.isoformat() if captured else None,
                    "archive_reading":(archive.get("reading")
                                       if (archive.get("reading") or {}).get("path")==path
                                       else {"path":path,"decision":"unknown","value_liters":None,
                                             "value_m3":None,"confidence":None,"reason":None}),
                    "archive_position":offset+index+1 if selected else None,
                    "archive_count":date_count,
                    "archive_total_count":int(card.get("image_count") or 0),
                    "archive_can_previous":bool(archive.get("can_previous")),
                    "archive_can_next":bool(archive.get("can_next")),
                    "archive_error":archive.get("error")}
        if self.filename!="original.jpg": return None
        sample=(self.coordinator.data or {}).get("sample") or {}
        return {"sample_status":sample.get("status","waiting"),
                "sample_timestamp":sample.get("last_success"),
                "sample_attempted_at":sample.get("attempted_at"),
                "sample_resolution":sample.get("resolution"),
                "sample_sharpness":sample.get("sharpness"),
                "sample_highlight_ratio":sample.get("highlight_ratio"),
                "sample_clipped_ratio":sample.get("clipped_ratio"),
                "sample_overexposed":sample.get("overexposed"),
                "sample_stale":sample.get("stale",True),
                "sample_error":sample.get("error"),
                "quality_scope":"full_frame",
                "lcd_candidate":sample.get("lcd_digits"),
                "lcd_confidence":sample.get("lcd_confidence"),
                "ai_diagnostics":sample.get("ai_diagnostics"),
                "calibration_state":(self.coordinator.data or {}).get("calibration_state")}
