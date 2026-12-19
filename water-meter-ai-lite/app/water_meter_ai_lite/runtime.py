"""Persistent acquisition, validation and tiny HTTP UI for the add-on."""
from __future__ import annotations
import base64, hashlib, json, os, subprocess, sys, threading, time, urllib.request, urllib.error, sqlite3, logging, struct, uuid, math
from functools import wraps
import re
from urllib.parse import urlsplit, urlunsplit, urlencode, parse_qs, quote
from logging.handlers import RotatingFileHandler
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from .validation import validate_value

LOG=logging.getLogger("water_meter_ai_lite")
DATA=Path(os.getenv("DATA_DIR","/data")); DATA.mkdir(parents=True,exist_ok=True)
OPTIONS_PATH=Path(os.getenv("OPTIONS_PATH","/data/options.json"))


def _db_serialized(method):
    """Serialize complete operations on the shared sqlite connection.

    sqlite3 connections are not safe for overlapping cursors/transactions, even
    when check_same_thread=False. RLock permits nested database helpers while
    keeping each response/transaction on one consistent connection state.
    """
    @wraps(method)
    def wrapped(self,*args,**kwargs):
        # A few lightweight consumers/tests construct a service around an
        # existing connection without running __init__; preserve safety there.
        lock=getattr(self,"db_lock",None)
        if lock is None:
            lock=threading.RLock()
            self.db_lock=lock
        with lock:
            return method(self,*args,**kwargs)
    return wrapped


def _finite_number(value):
    """Convert nullable legacy/database values without propagating bad rows."""
    if value is None or isinstance(value,bool): return None
    try:
        number=float(value)
        return number if math.isfinite(number) else None
    except (TypeError,ValueError,OverflowError):
        return None


def _archive_utc_timestamp(path):
    """Decode the ESP32's UTC FAT path without treating it as local time."""
    parts=str(path or "").split("/")
    if len(parts)<6 or parts[-1].count(".")!=1 or not parts[-1].upper().endswith(".JPG"):
        return None
    match=re.fullmatch(r"(\d{2})(\d{2})(\d{2})\d{2}\.JPG",parts[-1],re.IGNORECASE)
    if not match: return None
    try:
        stamp=datetime(int(parts[-4]),int(parts[-3]),int(parts[-2]),
                       int(match.group(1)),int(match.group(2)),int(match.group(3)),tzinfo=timezone.utc)
        return stamp.timestamp()
    except (ValueError,OverflowError):
        return None


def _utc_dates_for_local_date(date_value, tz):
    """UTC archive folders intersecting one HA-local calendar date."""
    from datetime import date as _date, timedelta as _td
    local_date=_date.fromisoformat(str(date_value))
    start=datetime.combine(local_date,datetime.min.time(),tz).astimezone(timezone.utc)
    end=datetime.combine(local_date+_td(days=1),datetime.min.time(),tz).astimezone(timezone.utc)
    first=start.date(); last=(end-_td(microseconds=1)).date()
    dates=[]; current=first
    while current<=last:
        dates.append(current.isoformat()); current+=_td(days=1)
    return dates,start.timestamp(),end.timestamp()

def _analyze_sample(raw: bytes, calibration: dict | None = None,
                    ai_diagnostics: bool = False) -> dict:
    """Run one diagnostic frame in a disposable, one-thread vision process."""
    metadata=json.dumps({"calibration":calibration,"ai_enabled":ai_diagnostics},separators=(",",":")).encode("utf-8")
    proc=subprocess.run([sys.executable,"-m","water_meter_ai_lite.image_analysis"],
                        input=struct.pack("!I",len(metadata))+metadata+raw,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                        timeout=35,check=False)
    if proc.returncode:
        detail=proc.stderr.decode("utf-8","replace")[-800:]
        raise RuntimeError(f"diagnostic image worker exited {proc.returncode}: {detail}")
    try: return json.loads(proc.stdout)
    except (ValueError,TypeError) as exc:
        raise RuntimeError("diagnostic image worker returned invalid output") from exc
APP_VERSION="1.0.0-beta.1"
DEFAULTS={"camera_url":"http://water-meter-cam.local:8080/","interval":300,"digits":8,"decimal_places":3,
          "max_flow_lpm":60,"min_confidence":0.72,"rotation":None,"roi":None,"price_per_m3":0.0,
          "water_price_per_m3":0.0,"wastewater_fee_per_m3":0.0,
          "camera_timeout":20,"retry_count":3,"leakage_enabled":True,
          "leak_lpm":0.5,"leak_duration_minutes":30,"leak_max_continuous_liters":100,
          "leak_high_flow_lpm":15.0,"fallback_enabled":True,"fallback_delay_minutes":15,
          "fallback_history_days":28,"time_zone":"Europe/Copenhagen",
          "perspective_correction":True}

class MeterService:
    def __init__(self,start_worker=True):
        try: stored_options=json.loads(OPTIONS_PATH.read_text(encoding="utf-8"))
        except Exception: stored_options={}
        try: runtime_options=json.loads((DATA/"runtime-options.json").read_text(encoding="utf-8"))
        except Exception: runtime_options={}
        if not isinstance(runtime_options,dict): runtime_options={}
        self.options={**DEFAULTS,**stored_options,**runtime_options}
        # Migrate the former combined tariff without changing its effective price.
        legacy_price=float(self.options.get("price_per_m3",0) or 0)
        if (("water_price_per_m3" not in runtime_options and "wastewater_fee_per_m3" not in runtime_options and
             "water_price_per_m3" not in stored_options and "wastewater_fee_per_m3" not in stored_options) or
            (float(self.options.get("water_price_per_m3",0) or 0)==0 and
             float(self.options.get("wastewater_fee_per_m3",0) or 0)==0 and legacy_price>0)):
            self.options["water_price_per_m3"]=legacy_price
            self.options["wastewater_fee_per_m3"]=0.0
        interval_migrated=False
        if int(self.options.get("interval",300))==60 and "interval" not in runtime_options:
            self.options["interval"]=300
            interval_migrated=True
        self.options["price_per_m3"]=self.effective_tariff()
        # Camera URL is supplied by the user; public defaults never assume a LAN address.
        if int(self.options.get("camera_timeout",8))<10: self.options["camera_timeout"]=20
        self.lock=threading.Lock(); self.capture_condition=threading.Condition(self.lock); self.busy=False
        self.archive_scan_lock=threading.Lock()
        self.archive_cache={}
        self._profile_cache=None
        self.images={"original.jpg":None,"display.jpg":None,"recognized.jpg":None,
                     "reference-points.jpg":None,"large-roi.jpg":None,
                     "fraction-roi.jpg":None,"sample.jpg":None}
        self.sample={"status":"waiting","attempted_at":None,"last_success":None,"resolution":None,
                     "sharpness":None,"brightness":None,"highlight_ratio":None,"clipped_ratio":None,
                     "overexposed":None,"lcd_digits":None,"lcd_confidence":None,
                     "lcd_error":None,"lcd_rotation":None,"lcd_found":False,
                     "stale":True,"error":None}
        self.sd_card={"mounted":False,"available":False,"capacity_bytes":0,"used_bytes":0,"free_bytes":0,
                      "image_count":0,"oldest_image":"","newest_image":"","last_write_epoch":None,
                      "overwrite_active":True,"overwrite_count":0,"formatting":False,
                      "error":"Ikke kontrolleret"}
        self.camera_quality={"brightness":None,"highlights":None,"sharpness":None}
        self.status={"reading":None,"last_valid":None,"error":"Afventer fÃ¸rste optagelse","failures":0,"online":False,"cpu_percent":0,"ram_mb":0,"stale":True,"calibration_state":"Afventer fÃ¸rste billede","calibration_failures":0}
        self.db_lock=threading.RLock()
        dbpath=DATA/"readings.db"
        self.production_state_path=DATA/"production-state.json"
        self.production_state={"automatic_recording":False,"recording_state":"paused",
            "last_problem":None,"events":[]}
        try:
            saved_state=json.loads(self.production_state_path.read_text(encoding="utf-8"))
            if isinstance(saved_state,dict): self.production_state.update(saved_state)
        except (OSError,ValueError,TypeError): pass
        # 2.1 replaces induction/service gates with one persistent recording switch.
        # Archive the old workflow once, retain its start/baseline history, and
        # migrate an old paused state to OFF without inventing a new baseline.
        legacy_state_path=DATA/"production-state-2.0-archive.json"
        if self.production_state.get("mode") in {"induction","service"} or "paused" in self.production_state:
            if not legacy_state_path.exists():
                try: legacy_state_path.write_text(json.dumps(self.production_state,ensure_ascii=False,indent=2),encoding="utf-8")
                except OSError as exc: LOG.warning("could not archive legacy induction state: %s",exc)
            if "automatic_recording" not in self.production_state:
                self.production_state["automatic_recording"]=not bool(self.production_state.get("paused",True))
            self.production_state["mode"]="normal"
            self.production_state.pop("paused",None)
            self.production_state.pop("pause_reason",None)
            self.production_state.pop("days_remaining",None)
            self.production_state.pop("induction_ready",None)
            for key in ("accepted_readings","suspicious_total","consecutive_suspicious","started_at_epoch","started_at_utc"):
                self.production_state.pop(key,None)
            try: self._save_production_state()
            except OSError as exc: LOG.error("could not persist recording-switch migration: %s",exc)
        self.production_state.setdefault("automatic_recording",False)
        self.production_state.setdefault("fallback_watch_since",time.time() if self.production_state.get("automatic_recording") else None)
        self.production_state.setdefault("fallback_status","monitoring" if self.production_state.get("automatic_recording") else "paused")
        self.production_state["mode"]="normal"
        self.production_state.pop("paused",None)
        self.production_state.pop("pause_reason",None)
        if not self.production_state.get("automatic_recording"):
            self.production_state["recording_state"]="paused"
        self.history_available=dbpath.exists()
        self.db=sqlite3.connect(dbpath,timeout=30,check_same_thread=False)
        self.db.execute("PRAGMA busy_timeout=30000")
        self.db.execute("CREATE TABLE IF NOT EXISTS readings(ts REAL PRIMARY KEY,value_m3 REAL NOT NULL,confidence REAL NOT NULL,cost REAL NOT NULL)")
        self.db.execute("CREATE TABLE IF NOT EXISTS corrections(ts REAL PRIMARY KEY,value_m3 REAL NOT NULL)")
        self.db.execute("CREATE TABLE IF NOT EXISTS tariff_history(effective_ts REAL PRIMARY KEY,water_price REAL NOT NULL,sewer_fee REAL NOT NULL,total_price REAL NOT NULL)")
        self.db.execute("CREATE TABLE IF NOT EXISTS outage_distributions(reading_ts REAL PRIMARY KEY,payload TEXT NOT NULL)")
        # Numeric OCR metadata is kept separately from the SD-card JPEG archive.
        # The path is the stable image identity used by the Lovelace archive.
        self.db.execute("CREATE TABLE IF NOT EXISTS archive_readings(path TEXT PRIMARY KEY,ts REAL NOT NULL,value_liters INTEGER,confidence REAL,decision TEXT NOT NULL,reason TEXT,source TEXT NOT NULL,image_id TEXT)")
        self.db.execute("CREATE INDEX IF NOT EXISTS idx_archive_readings_ts ON archive_readings(ts)")
        self.db.commit()
        if not self.db.execute("SELECT 1 FROM tariff_history LIMIT 1").fetchone():
            self.db.execute("INSERT INTO tariff_history VALUES(?,?,?,?)",
                (time.time(),float(self.options.get("water_price_per_m3",0)),
                 float(self.options.get("wastewater_fee_per_m3",0)),self.effective_tariff()))
            self.db.commit()
        legacy_training_path=DATA/"training-settings.json"
        try:
            legacy_training=json.loads(legacy_training_path.read_text(encoding="utf-8"))
        except (OSError,ValueError,TypeError):
            legacy_training={}
        if legacy_training.get("enabled") or legacy_training.get("fast_mode_enabled"):
            legacy_training.update(enabled=False,fast_mode_enabled=False,
                disabled_at_utc=datetime.now(timezone.utc).isoformat(),
                disabled_reason="AI-training collector retired in version 2.0.0")
            try: legacy_training_path.write_text(json.dumps(legacy_training),encoding="utf-8")
            except OSError as exc: LOG.error("could not disable legacy training collector: %s",exc)
        self.last_calibration=None
        try: self.last_calibration=json.loads((DATA/"calibration.json").read_text(encoding="utf-8"))
        except Exception: pass
        # Manual comparison reference is deliberately volatile and separate
        # from meter history and price calculations.
        try: self.camera_settings={"led":50,"ae":0,"gain":3,**json.loads((DATA/"camera-settings.json").read_text())}
        except Exception: self.camera_settings={"led":50,"ae":0,"gain":3}
        if self.history_available:
            row=self.db.execute("SELECT ts,value_m3 FROM readings WHERE ts IS NOT NULL AND value_m3 IS NOT NULL ORDER BY ts DESC LIMIT 1").fetchone()
            if row: self.status.update(last_valid={"timestamp":row[0],"value_m3":row[1]},reading={"value_m3":row[1],"confidence":None})
        # Remove the old fixed JPEG cache once; new source and derived images
        # exist only in process memory and on the ESP32-CAM SD card.
        for name in ("original.jpg","display.jpg","recognized.jpg"):
            try: (DATA/name).unlink(missing_ok=True)
            except OSError as exc: LOG.warning("could not remove legacy image %s: %s",name,exc)
        self.stop_event=threading.Event(); self.worker=None
        self.worker_autostart=bool(start_worker)
        if interval_migrated:
            try: self.save_options()
            except OSError as exc: LOG.warning("could not persist migrated five-minute interval: %s",exc)
        # Monitoring runs continuously in both switch states; OFF suppresses
        # only ledger writes, never capture, OCR, LED, or SD archival.
        if start_worker:
            self.worker=threading.Thread(target=self.loop,daemon=True); self.worker.start()
        self.measure_resources()

    def _save_production_state(self):
        tmp=self.production_state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.production_state,ensure_ascii=False,indent=2),encoding="utf-8")
        os.replace(tmp,self.production_state_path)

    def _save_calibration_atomic(self, calibration):
        """Persist only a validated calibration, with rollback-safe replacement."""
        path=DATA/"calibration.json"
        tmp=path.with_suffix(".tmp")
        tmp.write_text(json.dumps(calibration,ensure_ascii=False,separators=(",",":")),encoding="utf-8")
        os.replace(tmp,path)

    def _record_production_problem(self,reason,image_id=None,candidates=None):
        now=time.time(); state=self.production_state
        event={"timestamp":now,"timestamp_local":datetime.fromtimestamp(now,self.local_timezone()).isoformat(),
            "type":"rejected","reason":str(reason or "Usikker aflÃ¦sning"),"image_id":image_id,"candidates":candidates}
        state.setdefault("events",[]).append(event); state["events"]=state["events"][-100:]
        state["last_problem"]=event
        try: self._save_production_state()
        except OSError as exc: LOG.error("could not persist production rejection: %s",exc)

    def _record_production_success(self,value_liters,image_ids,timestamp=None):
        now=float(timestamp or time.time())
        state=self.production_state
        state.setdefault("events",[]).append({"timestamp":now,
            "timestamp_local":datetime.fromtimestamp(now,self.local_timezone()).isoformat(),
            "type":"accepted","value_liters":int(value_liters),"image_ids":image_ids})
        state["events"]=state["events"][-100:]
        try: self._save_production_state()
        except OSError as exc: LOG.error("could not persist production acceptance: %s",exc)

    @_db_serialized
    def _save_archive_reading(self,sample,decision,reason=None):
        """Store numeric OCR metadata for this exact SD path, never image bytes."""
        if not isinstance(sample,dict): return False
        path=sample.get("archive_path")
        stamp=_finite_number(sample.get("captured_at_epoch"))
        if not isinstance(path,str) or not path.startswith("/WATERMTR/") or ".." in path or stamp is None:
            return False
        seq=((sample.get("ai_diagnostics") or {}).get("sequence_ocr") or {})
        value=self._sequence_value(seq)
        confidence=_finite_number(seq.get("confidence"))
        image_id=sample.get("image_id")
        try:
            self.db.execute("INSERT OR REPLACE INTO archive_readings VALUES(?,?,?,?,?,?,?,?)",
                (path,stamp,value,confidence,str(decision or "unknown"),str(reason)[:240] if reason else None,
                 str(sample.get("capture_source") or "unknown"),str(image_id) if image_id else None))
            # Keep metadata bounded; SD retains only a few thousand images.
            self.db.execute("DELETE FROM archive_readings WHERE path NOT IN (SELECT path FROM archive_readings ORDER BY ts DESC LIMIT 10000)")
            self.db.commit()
            return True
        except sqlite3.Error as exc:
            self.db.rollback()
            LOG.warning("archive OCR metadata could not be saved: %s",exc)
            return False

    def _archive_path_for_capture(self,timestamp):
        path=self.sd_card.get("newest_image") if isinstance(self.sd_card,dict) else None
        file_timestamp=_archive_utc_timestamp(path)
        stamp=_finite_number(timestamp)
        return path if file_timestamp is not None and stamp is not None and abs(file_timestamp-stamp)<=10 else None

    @_db_serialized
    def archive_reading(self,path):
        """Read OCR metadata tied to one SD path; never substitute the live meter value."""
        if not isinstance(path,str) or not path.startswith("/WATERMTR/") or ".." in path or not path.lower().endswith(".jpg"):
            return {"path":path,"reading":None}
        row=self.db.execute("SELECT ts,value_liters,confidence,decision,reason,source,image_id FROM archive_readings WHERE path=?",(path,)).fetchone()
        if row:
            stamp=_finite_number(row[0]); liters=row[1] if isinstance(row[1],int) else None
            return {"path":path,"timestamp":stamp,"value_liters":liters,
                "value_m3":liters/1000 if liters is not None else None,
                "confidence":_finite_number(row[2]),"decision":row[3],"reason":row[4],
                "source":row[5],"image_id":row[6],"match":"archive_path"}
        # Older accepted images predate the metadata table. Their SQLite
        # reading timestamps are the only durable association; match narrowly.
        archive_stamp=_archive_utc_timestamp(path)
        if archive_stamp is not None:
            match=self.db.execute("SELECT ts,value_m3,confidence FROM readings WHERE ts BETWEEN ? AND ? ORDER BY ABS(ts-?) LIMIT 1",
                (archive_stamp-10,archive_stamp+10,archive_stamp)).fetchone()
            if match and abs(float(match[0])-archive_stamp)<=10:
                return {"path":path,"timestamp":_finite_number(match[0]),"value_liters":round(float(match[1])*1000),
                    "value_m3":float(match[1]),"confidence":_finite_number(match[2]),"decision":"accepted",
                    "reason":None,"source":"historical_database","image_id":None,"match":"reading_timestamp"}
            # Recent rejected frames retain their source image ID and candidate
            # in the production event journal. Match by the frame's UTC time.
            matches=[]
            for event in self.production_state.get("events",[]):
                if not isinstance(event,dict) or event.get("type")!="rejected": continue
                event_ts=_finite_number(event.get("timestamp"))
                if event_ts is not None and abs(event_ts-archive_stamp)<=10: matches.append((abs(event_ts-archive_stamp),event))
            if matches:
                event=min(matches,key=lambda item:item[0])[1]
                candidates=event.get("candidates") if isinstance(event.get("candidates"),dict) else {}
                liters=candidates.get("candidate_liters")
                liters=liters if isinstance(liters,int) else None
                return {"path":path,"timestamp":archive_stamp,"value_liters":liters,
                    "value_m3":liters/1000 if liters is not None else None,
                    "confidence":_finite_number(candidates.get("confidence")),"decision":"rejected",
                    "reason":event.get("reason"),"source":"production_event","image_id":event.get("image_id"),
                    "match":"event_timestamp"}
        return {"path":path,"timestamp":archive_stamp,"value_liters":None,"value_m3":None,
                "confidence":None,"decision":"unknown","reason":None,"source":None,"image_id":None,
                "match":None}

    def set_recording_enabled(self,body):
        enabled=body.get("enabled")
        if not isinstance(enabled,bool): return {"error":"enabled skal vÃ¦re true eller false"},400
        previous=bool(self.production_state.get("automatic_recording",False))
        self.production_state.update(automatic_recording=enabled,
            recording_state="active" if enabled else "paused",
            recording_changed_at_utc=datetime.now(timezone.utc).isoformat(),
            fallback_watch_since=time.time() if enabled else None,
            fallback_status="monitoring" if enabled else "paused")
        try: self._save_production_state()
        except OSError as exc:
            self.production_state.update(automatic_recording=previous,
                recording_state="active" if previous else "paused")
            return {"error":f"Registreringsstatus kunne ikke gemmes: {exc}"},500
        return {"automatic_recording":enabled,"history_changed":False,
                "recording_state":self.production_state["recording_state"]},200

    def effective_tariff(self):
        return round(float(self.options.get("water_price_per_m3",0) or 0)+
                     float(self.options.get("wastewater_fee_per_m3",0) or 0),6)

    def save_options(self):
        persisted={key:self.options[key] for key in (
            "interval","water_price_per_m3","wastewater_fee_per_m3","price_per_m3",
            "max_flow_lpm","leakage_enabled","leak_lpm","leak_duration_minutes",
            "leak_max_continuous_liters","leak_high_flow_lpm","fallback_enabled",
            "fallback_delay_minutes","fallback_history_days","time_zone") if key in self.options}
        path=DATA/"runtime-options.json"
        tmp=path.with_suffix(".tmp")
        tmp.write_text(json.dumps(persisted,ensure_ascii=False,indent=2),encoding="utf-8")
        os.replace(tmp,path)

    def local_timezone(self):
        name=str(self.options.get("time_zone") or "Europe/Copenhagen")
        try: return ZoneInfo(name)
        except Exception: return ZoneInfo("Europe/Copenhagen")

    @_db_serialized
    def _record_tariff_change(self, effective_ts=None):
        ts=float(effective_ts or time.time())
        self.db.execute("INSERT OR REPLACE INTO tariff_history VALUES(?,?,?,?)",
            (ts,float(self.options.get("water_price_per_m3",0)),
             float(self.options.get("wastewater_fee_per_m3",0)),self.effective_tariff()))
        self.db.commit()

    @_db_serialized
    def _tariff_at(self, ts):
        row=self.db.execute("SELECT total_price FROM tariff_history WHERE effective_ts<=? ORDER BY effective_ts DESC LIMIT 1",(float(ts),)).fetchone()
        return float(row[0]) if row else self.effective_tariff()

    @_db_serialized
    def _profile_rates(self, now=None, force=False):
        """Hourly litres/hour from short, real accepted intervals; zeros count as observations."""
        now=float(now or time.time())
        cached=self._profile_cache
        if not force and cached and 0<=now-cached[0]<60 and cached[1]==int(self.options.get("fallback_history_days",28)):
            return cached[2],cached[3]
        days=max(1,int(self.options.get("fallback_history_days",28)))
        cutoff=now-days*86400; interval=max(60,int(self.options.get("interval",300)))
        rows=self.db.execute("SELECT ts,value_m3 FROM readings WHERE ts>=? ORDER BY ts",(cutoff,)).fetchall()
        tz=self.local_timezone(); buckets={}
        for (ta,va),(tb,vb) in zip(rows,rows[1:]):
            ta=_finite_number(ta);tb=_finite_number(tb);va=_finite_number(va);vb=_finite_number(vb)
            if None in (ta,tb,va,vb): continue
            dt=tb-ta;delta=(vb-va)*1000
            if dt<=0 or dt>max(900,interval*3) or delta<0: continue
            cursor=ta
            while cursor<tb:
                local=datetime.fromtimestamp(cursor,tz)
                local_hour=local.replace(minute=0,second=0,microsecond=0)
                next_hour=local_hour.timestamp()+3600
                edge=min(tb,next_hour);seconds=edge-cursor
                key=(local.weekday(),local.hour,local.weekday()>=5,local.date().isoformat())
                item=buckets.setdefault(key,[0.0,0.0])
                item[0]+=delta*seconds/dt;item[1]+=seconds
                cursor=edge
        profiles={"weekday":{},"daytype":{},"hour":{}}
        for (weekday,hour,is_weekend,day), (litres,seconds) in buckets.items():
            for name,key in (("weekday",(weekday,hour)),("daytype",(is_weekend,hour)),("hour",hour)):
                item=profiles[name].setdefault(key,[0.0,0.0,set()])
                item[0]+=litres;item[1]+=seconds;item[2].add(day)
        result={}
        for weekday in range(7):
            for hour in range(24):
                is_weekend=weekday>=5
                candidates=(("same_weekday",profiles["weekday"].get((weekday,hour))),
                            ("same_daytype",profiles["daytype"].get((is_weekend,hour))),
                            ("same_hour",profiles["hour"].get(hour)))
                for source,item in candidates:
                    if item and item[1]>=1800 and len(item[2])>=2:
                        result[(weekday,hour,is_weekend)]=(item[0]*3600/item[1],source);break
        self._profile_cache=(now,days,profiles,result)
        return profiles,result

    def _hour_rate(self, local_hour, profile_result):
        key=(local_hour.weekday(),local_hour.hour,local_hour.weekday()>=5)
        if key in profile_result: return profile_result[key]
        return None

    def _estimate_slices(self,start,end,profile_result=None,total_liters=None):
        """Allocate a period by the historical local-hour profile; deterministic and proportional."""
        start=float(start);end=float(end)
        if end<=start: return []
        if profile_result is None: _,profile_result=self._profile_rates(end)
        tz=self.local_timezone(); cursor=start; weighted=[]; sources=[]
        while cursor<end:
            local=datetime.fromtimestamp(cursor,tz); hour_start=local.replace(minute=0,second=0,microsecond=0)
            edge=min(end,hour_start.timestamp()+3600)
            rate=self._hour_rate(hour_start,profile_result)
            weight=(rate[0] if rate else 0.0)*(edge-cursor)/3600
            weighted.append([cursor,edge,weight]); sources.append(rate[1] if rate else None);cursor=edge
        if total_liters is None:
            total_liters=sum(x[2] for x in weighted)
        if sum(x[2] for x in weighted)<=0:
            for item in weighted: item[2]=end-start
        denominator=sum(x[2] for x in weighted)
        remain=max(0.0,float(total_liters or 0)); slices=[]
        for i,(a,b,w) in enumerate(weighted):
            liters=remain if i==len(weighted)-1 else max(0.0,float(total_liters or 0))*w/denominator
            remain=max(0.0,remain-liters)
            cost=self._cost_for_interval(a,b,liters)
            slices.append({"start":a,"end":b,"liters":liters,"cost_dkk":cost,"profile":sources[i]})
        return slices

    @_db_serialized
    def _cost_for_interval(self,start,end,liters):
        if end<=start or liters<=0: return 0.0
        changes=self.db.execute("SELECT effective_ts FROM tariff_history WHERE effective_ts>? AND effective_ts<? ORDER BY effective_ts",(start,end)).fetchall()
        bounds=[float(start)]+[float(row[0]) for row in changes]+[float(end)];total=0.0
        for a,b in zip(bounds,bounds[1:]):
            total+=liters*(b-a)/(end-start)*self._tariff_at((a+b)/2)/1000.0
        return round(total,6)

    @_db_serialized
    def _fallback_slices(self,now=None):
        now=float(now or time.time())
        if not self.production_state.get("automatic_recording") or not self.options.get("fallback_enabled",True): return []
        prev=self.status.get("last_valid")
        watch=self.production_state.get("fallback_watch_since")
        if not prev or watch is None: return []
        start=max(float(prev["timestamp"]),float(watch));delay=max(1,int(self.options.get("fallback_delay_minutes",15)))*60
        if now-start<delay: return []
        _,profile=self._profile_rates(now)
        slices=self._estimate_slices(start,now,profile)
        return [s for s in slices if s.get("profile") is not None]

    def _update_fallback(self,now=None):
        now=float(now or time.time())
        if not self.production_state.get("automatic_recording"):
            state="paused"
        elif not self.options.get("fallback_enabled",True): state="disabled"
        else:
            prev=self.status.get("last_valid");watch=self.production_state.get("fallback_watch_since")
            delay=max(1,int(self.options.get("fallback_delay_minutes",15)))*60
            age=now-max(float(prev["timestamp"]) if prev else now,float(watch or now))
            state="active" if age>=delay and self._fallback_slices(now) else "waiting" if age>=delay else "monitoring"
        if state!=self.production_state.get("fallback_status"):
            self.production_state["fallback_status"]=state
            self.production_state["fallback_updated_at"]=now
            try: self._save_production_state()
            except OSError as exc: LOG.warning("fallback status could not be saved: %s",exc)
        return state

    @staticmethod
    def _sequence_value(sequence):
        if not isinstance(sequence,dict): return None
        large=sequence.get("large") or {}; small=sequence.get("small") or {}
        a=str(large.get("text") or "").strip(); b=str(small.get("text") or "").strip()
        if len(a)!=5 or len(b)!=3 or not (a+b).isdigit(): return None
        return int(a+b)

    @classmethod
    def _calibration_candidate_is_valid(cls,analyzed):
        """Require a correctly oriented PP-OCR 5+3 sequence before saving geometry."""
        diagnostic=analyzed.get("diagnostic") or {}
        localization=diagnostic.get("localization") or {}
        orientation=diagnostic.get("orientation") or {}
        sequence=((analyzed.get("ai_diagnostics") or {}).get("sequence_ocr") or {})
        references=(analyzed.get("calibration") or {}).get("reference_patches") or []
        oriented=(orientation.get("fixed_text_angle") is not None or orientation.get("sequence_angle") is not None)
        return bool(diagnostic.get("found") and sequence.get("shape_ok") and
                    int(localization.get("quality_passes",0) or 0)>=2 and oriented and
                    cls._sequence_value(sequence) is not None and not sequence.get("uncertain") and
                    not sequence.get("recapture_recommended") and float(sequence.get("confidence",0) or 0)>=.90 and
                    len(references)>=2)

    def _frame_quality_for_sequence(self,frame):
        """Check physical-frame evidence independently of OCR agreement."""
        return bool(frame and frame.get("candidate_liters") is not None and frame.get("shape_ok") and
            frame.get("lcd_found") and int(frame.get("localization_quality_passes",0) or 0)>=2 and
            frame.get("orientation_ok") and float(frame.get("sharpness",0) or 0)>=2.0 and
            20<=float(frame.get("brightness",0) or 0)<=240 and
            float(frame.get("clipped_ratio",0) or 0)<=.05)

    def _recapture_sequence_is_credible(self,first,second):
        """Check two frames by time/flow; exact textual equality is not required."""
        if not (self._frame_quality_for_sequence(first) and self._frame_quality_for_sequence(second)):
            return False
        first_value=int(first["candidate_liters"]); second_value=int(second["candidate_liters"])
        if second_value<first_value: return False
        first_ts=float(first.get("timestamp") or 0); second_ts=float(second.get("timestamp") or 0)
        if first_ts<=0 or second_ts<=first_ts: return False
        if (bool(second.get("uncertain")) or bool(second.get("recapture_recommended")) or
            float(second.get("confidence",0) or 0)<max(.90,float(self.options.get("min_confidence",.72)))):
            return False
        previous=self.status.get("last_valid")
        if not previous: return False
        previous_value=int(round(float(previous["value_m3"])*1000))
        previous_ts=float(previous["timestamp"])
        if first_ts<previous_ts or first_value<previous_value: return False
        # Meter values are quantized to whole liters. One liter of register
        # quantization is allowed in addition to the configured physical flow.
        max_flow=float(self.options.get("max_flow_lpm",60))
        pair_limit=max_flow*(second_ts-first_ts)/60.0+1.0
        if second_value-first_value>pair_limit: return False
        prior_elapsed=max(1.0,second_ts-previous_ts)
        accepted,_=validate_value(second_value/1000.0,float(second.get("confidence",0) or 0),
            (float(previous["value_m3"]),previous_ts),prior_elapsed,max_flow,
            float(self.options.get("min_confidence",.72)),False,int(self.options.get("decimal_places",3)))
        return bool(accepted)

    @classmethod
    def _sequence_frame_metadata(cls,analyzed,timestamp):
        diagnostic=analyzed.get("diagnostic") or {}
        localization=diagnostic.get("localization") or {}
        orientation=diagnostic.get("orientation") or {}
        sequence=((analyzed.get("ai_diagnostics") or {}).get("sequence_ocr") or {})
        quality=analyzed.get("quality") or {}
        return {"timestamp":float(timestamp),"candidate_liters":cls._sequence_value(sequence),
            "confidence":float(sequence.get("confidence",0) or 0),"shape_ok":bool(sequence.get("shape_ok")),
            "uncertain":bool(sequence.get("uncertain")),"recapture_recommended":bool(sequence.get("recapture_recommended")),
            "lcd_found":bool(diagnostic.get("found")),
            "localization_quality_passes":int(localization.get("quality_passes",0) or 0),
            "orientation_ok":orientation.get("sequence_angle") is not None or orientation.get("fixed_text_angle") is not None,
            "sharpness":float(quality.get("sharpness",0) or 0),
            "brightness":float(quality.get("brightness",0) or 0),
            "clipped_ratio":float(quality.get("clipped_ratio",0) or 0)}

    def _camera_endpoint(self,port,path):
        parsed=urlsplit(self.options["camera_url"])
        return urlunsplit((parsed.scheme,f"{parsed.hostname}:{port}",path,"",""))

    def archive_for_local_date(self,date_value,offset=0,newest=False):
        """Return SD images whose UTC timestamps fall on an HA-local date.

        ESP32 archive folders are intentionally UTC. A local date can cross
        two UTC folders, so fetch those folders on demand and filter by the
        runtime's synced HA timezone before returning a paged result.
        """
        try:
            utc_dates,start_ts,end_ts=_utc_dates_for_local_date(date_value,self.local_timezone())
            offset=max(0,int(offset)); page_size=100; image_count=int(self.sd_card.get("image_count") or 0)
            cache_key=(str(date_value),image_count,str(self.sd_card.get("newest_image") or ""))
            cached=self.archive_cache.get(cache_key)
            if cached and time.monotonic()<cached[0]:
                images=cached[1]
            else:
                images=None
            if images is None:
                # Multiple dashboard sessions can request the same local day at
                # once. Serialize the SD index scan and re-check the short-lived
                # RAM-only metadata cache after acquiring the lock.
                with self.archive_scan_lock:
                    cached=self.archive_cache.get(cache_key)
                    if cached and time.monotonic()<cached[0]:
                        images=cached[1]
                    else:
                        images=[]
                        for utc_date in utc_dates:
                            page_offset=0
                            while True:
                                query=urlencode({"date":utc_date,"offset":page_offset})
                                req=urllib.request.Request(self._camera_endpoint(8081,"/api/images")+"?"+query,
                                    headers={"Connection":"close","Cache-Control":"no-store"})
                                with urllib.request.urlopen(req,timeout=12) as response:
                                    data=json.loads(response.read(65536))
                                if not isinstance(data,dict) or not data.get("available"):
                                    raise RuntimeError(data.get("error") or "SD-arkivet er ikke tilgængeligt")
                                items=data.get("images") or []
                                for item in items:
                                    stamp=_archive_utc_timestamp(item.get("path"))
                                    if stamp is not None and start_ts<=stamp<end_ts:
                                        images.append({**item,"timestamp":stamp})
                                matched=int(data.get("match_count") or 0)
                                page_offset+=len(items)
                                if not items or page_offset>=matched: break
                        images.sort(key=lambda item:(item["timestamp"],item.get("path","")))
                        # The cache contains metadata only (paths/times/sizes),
                        # never JPEG bytes, and is invalidated by a new SD index tail.
                        self.archive_cache={cache_key:(time.monotonic()+30,images)}
            if newest and offset==0:
                offset=max(0,((len(images)-1)//page_size)*page_size) if images else 0
            selected=images[offset:offset+page_size]
            return {"available":True,"image_count":image_count,"match_count":len(images),
                    "offset":offset,"truncated":offset+len(selected)<len(images),
                    "timezone":str(self.options.get("time_zone","Europe/Copenhagen")),
                    "images":[{"path":item["path"],"size":item.get("size",0),
                               "timestamp":item["timestamp"]} for item in selected]},200
        except (ValueError,TypeError,OverflowError) as exc:
            return {"available":False,"images":[],"error":f"Ugyldig lokal arkivdato: {exc}"},400
        except Exception as exc:
            return {"available":False,"images":[],"error":f"SD-arkivet kunne ikke læses: {str(exc)[:180]}"},502

    def refresh_sd_status(self):
        """Fetch one small SD status document; never fetch or persist image bytes here."""
        try:
            with urllib.request.urlopen(self._camera_endpoint(8081,"/api/status"),timeout=3) as response:
                payload=json.loads(response.read(8192))
            if not isinstance(payload,dict): raise ValueError("SD-status var ikke et objekt")
            keys=("mounted","available","capacity_bytes","used_bytes","free_bytes","image_count",
                  "indexed_jpeg_bytes","average_jpeg_bytes","allocation_unit_bytes",
                  "oldest_image","newest_image","last_write_epoch","overwrite_active","overwrite_count",
                  "formatting","error","save_pending","save_queue_depth","save_failures",
                  "save_queue_drops","archive_root_exists","card_type")
            current=dict(self.sd_card)
            current.update({key:payload[key] for key in keys if key in payload})
            current.setdefault("indexed_jpeg_bytes",0)
            current["average_jpeg_bytes"]=float(current.get("indexed_jpeg_bytes") or 0)/max(1,int(current.get("image_count") or 0))
            current["interval_seconds"]=int(self.options.get("interval",300))
            current["estimated_archive_days"]=(int(current.get("image_count") or 0)*current["interval_seconds"]/86400)
            current["last_checked_epoch"]=time.time()
            self.sd_card=current
            return current
        except Exception as exc:
            current=dict(self.sd_card)
            current.update(mounted=False,available=False,error=f"SD-kortstatus kunne ikke hentes: {str(exc)[:180]}",
                           last_checked_epoch=time.time())
            self.sd_card=current
            return current

    def sd_diagnostics(self,offset=0,limit=50):
        try:
            query=urlencode({"offset":max(0,int(offset)),"limit":max(1,min(100,int(limit)))})
            req=urllib.request.Request(self._camera_endpoint(8081,"/api/diagnostics?"+query),
                headers={"Connection":"close","Cache-Control":"no-store"})
            with urllib.request.urlopen(req,timeout=12) as response:
                data=json.loads(response.read(32768))
            data["diagnostics_source"]="ESP32-CAM SD_MMC"
            return data,200
        except Exception as exc:
            return {"error":f"SD-diagnostik kunne ikke hentes: {str(exc)[:180]}"},502

    def test_sd_fifo(self,confirmation):
        if confirmation!="RUN FIFO SELF TEST":
            return {"error":"Skriv prÃ¦cist RUN FIFO SELF TEST; produktionsarkivet blev ikke berÃ¸rt",
                    "production_archive_touched":False},400
        with self.capture_condition:
            if self.busy:
                return {"error":"Kamera eller SD-arkiv er optaget; FIFO-test blev ikke startet"},409
            self.busy=True
        try:
            req=urllib.request.Request(self._camera_endpoint(8081,"/admin/fifo-test"),
                data=b"RUN FIFO SELF TEST",method="POST",
                headers={"Content-Type":"text/plain; charset=utf-8","Connection":"close"})
            with urllib.request.urlopen(req,timeout=30) as response:
                result=json.loads(response.read(8192))
            self.refresh_sd_status()
            return {"fifo_test":result,"sd_card":dict(self.sd_card)},200 if result.get("ok") else 502
        except Exception as exc:
            return {"error":f"Isoleret FIFO-test fejlede: {str(exc)[:180]}",
                    "production_archive_touched":False},502
        finally:
            with self.capture_condition:
                self.busy=False
                self.capture_condition.notify_all()

    def format_sd_card(self,confirmation):
        if confirmation!="FORMAT\u00c9R SD-KORT":
            return {"error":"Exact confirmation required; nothing changed","history_changed":False},400
        state=self.production_state
        was_enabled=bool(state.get("automatic_recording",False))
        if was_enabled:
            state.update(automatic_recording=False,recording_state="paused")
            try: self._save_production_state()
            except OSError as exc: return {"error":f"Could not pause capture safely: {exc}","history_changed":False},500
        with self.capture_condition:
            wait=max(35,int(self.options.get("camera_timeout",20))+15)
            if self.busy and not self.capture_condition.wait_for(lambda:not self.busy,timeout=wait):
                return {"error":"Camera remained busy; SD card was not formatted","history_changed":False},409
            self.busy=True
        try:
            card=self.refresh_sd_status()
            if not card.get("mounted"):
                return {"error":"SD card is not mounted; nothing was formatted","sd_card":card,"history_changed":False},409
            request=urllib.request.Request(self._camera_endpoint(8081,"/admin/format"),
                data="FORMAT\u00c9R SD-KORT".encode("utf-8"),method="POST",
                headers={"Content-Type":"text/plain; charset=utf-8","Connection":"close"})
            with urllib.request.urlopen(request,timeout=120) as response:
                result=json.loads(response.read(8192))
            card=self.refresh_sd_status()
            if not result.get("ok") or not card.get("mounted") or not card.get("available"):
                return {"error":result.get("error") or card.get("error") or "Post-format check failed",
                        "sd_card":card,"history_changed":False},502
            if was_enabled:
                state.update(automatic_recording=True,recording_state="active")
                self._save_production_state()
            return {"ok":True,"sd_card":card,"history_changed":False,
                    "automatic_recording":bool(state.get("automatic_recording"))},200
        except Exception as exc:
            self.refresh_sd_status()
            return {"error":f"SD format or verification failed: {str(exc)[:180]}",
                    "sd_card":dict(self.sd_card),"history_changed":False,
                    "automatic_recording":False},502
        finally:
            with self.capture_condition:
                self.busy=False
                self.capture_condition.notify_all()

    def capture(self):
        """Capture and OCR every interval; the switch gates only ledger writes."""
        if not self.production_state.get("automatic_recording",False):
            data,code=self.capture_sample(capture_source="monitoring")
            self._update_fallback()
            sample=(data or {}).get("sample") or {}
            seq=((sample.get("ai_diagnostics") or {}).get("sequence_ocr") or {})
            value=self._sequence_value(seq)
            self.status["reading"]={"value_liters":value,"value_m3":value/1000 if value is not None else None,
                "display":sample.get("lcd_digits"),"confidence":seq.get("confidence"),
                "model":"PP-OCRv5 English mobile_rec ONNX","inference_ms":seq.get("inference_ms"),
                "recording":"paused"}
            return self.public_status(),code

        sample_data,code=self.capture_sample(capture_source="automatic")
        sample=(sample_data or {}).get("sample") or {}
        if code!=200 or sample.get("status")!="ready":
            reason=(sample_data or {}).get("error") or sample.get("error") or "Camera capture failed"
            self.status.update(error=reason)
            self._record_production_problem(reason,sample.get("image_id"))
            self._update_fallback()
            return self.public_status(),code

        sequence=((sample.get("ai_diagnostics") or {}).get("sequence_ocr") or {})
        value_liters=self._sequence_value(sequence)
        localization=sample.get("sequence_localization") or {}
        orientation=sample.get("orientation_diagnostics") or {}
        quality=self.camera_quality or {}
        recapture=sample.get("adaptive_recapture") or {}
        reason=None
        if value_liters is None: reason="PP-OCRv5 did not return exactly 5+3 digits"
        elif not sample.get("lcd_found") or not sequence.get("shape_ok"): reason="LCD or digit rows were not located"
        elif int(localization.get("quality_passes",0) or 0)<2: reason="Digit-row quality check failed"
        elif orientation.get("sequence_angle") is None and orientation.get("fixed_text_angle") is None: reason="Display orientation is uncertain"
        elif sequence.get("uncertain"): reason="PP-OCRv5 marked the reading uncertain"
        elif recapture.get("attempted") and not recapture.get("candidates_agree") and not recapture.get("credible_sequence"):
            reason="Repeated captures disagreed"
        elif sequence.get("recapture_recommended") and not recapture.get("attempted"): reason="An extra capture is required"
        elif float(sequence.get("confidence",0) or 0)<max(.90,float(self.options.get("min_confidence",.72))): reason="OCR confidence is below the acceptance threshold"
        elif float(quality.get("sharpness",0) or 0)<2.0 or not 20<=float(quality.get("brightness",0) or 0)<=240: reason="Image focus or exposure is insufficient"
        elif float(quality.get("clipped_ratio",0) or 0)>.05: reason="Too many clipped highlights"

        previous=self.status.get("last_valid")
        if reason is None and previous is None: reason="No stored baseline; automatic recording cannot establish a new baseline"
        candidate=value_liters/1000.0 if value_liters is not None else None
        confidence=float(sequence.get("confidence",0) or 0)
        digits=(f"{value_liters//1000:05d}.{value_liters%1000:03d}" if value_liters is not None else None)
        accepted=False
        reading_timestamp=float(sample.get("captured_at_epoch") or sample.get("last_success") or time.time())
        if reason is None:
            accepted,why=self.validate(candidate,confidence,reading_timestamp)
            if not accepted: reason=why or "Reading rejected by meter validation"
        self.status["reading"]={"value_m3":candidate,
            "value_liters":value_liters,"display":digits,"digits":digits,
            "confidence":confidence,"model":"PP-OCRv5 English mobile_rec ONNX",
            "inference_ms":sequence.get("inference_ms"),"timestamp":reading_timestamp,
            "recording":"active" if reason is None else "rejected",
            "error":reason}
        if reason is None:
            if sample.get("captured_at_epoch") is not None: self.commit(candidate,confidence,reading_timestamp)
            else: self.commit(candidate,confidence)
            self.status["error"]=None
            self._record_production_success(value_liters,[sample.get("image_id")],reading_timestamp)
        else:
            self.status["error"]=reason
            self._record_production_problem(reason,sample.get("image_id"),
                {"candidate_liters":value_liters,"confidence":confidence,"image_ids":[sample.get("image_id")]})
            self._update_fallback()
        self._save_archive_reading(sample,"accepted" if reason is None else "rejected",reason)
        self.measure_resources()
        return self.public_status(),200

    def capture_sample(self,capture_source="manual"):
        """Capture one original JPEG; derived diagnostics remain RAM-only/read-only."""
        attempted=time.time()
        with self.capture_condition:
            wait_seconds=max(30,int(self.options.get("camera_timeout",20))+10)
            if self.busy and not self.capture_condition.wait_for(lambda:not self.busy,timeout=wait_seconds):
                self.sample={**self.sample,"status":"error","attempted_at":attempted,
                             "stale":self.images.get("sample.jpg") is not None,
                             "error":"A camera request remained active past the wait limit"}
                return self.public_status(),409
            self.busy=True
            self.sample={**self.sample,"status":"capturing","attempted_at":attempted,
                         "image_id":None,"image_sha256":None,
                         "stale":self.images.get("sample.jpg") is not None,"error":None}
        try:
            # The ESPHome camera's capture-start/end callbacks control GPIO4
            # using the selected brightness and switch it off after the frame.
            time.sleep(.8)  # let the camera settle before requesting a frame
            raw=None; transfer_error=None; declared_length=None; received_length=0; attempts=0
            camera_frame_validated=False
            for attempt in range(3):  # initial request plus at most two retries
                attempts=attempt+1
                try:
                    req=urllib.request.Request(self.options["camera_url"],headers={
                        "User-Agent":"WaterMeterAILite/1.2.2-sample",
                        "Cache-Control":"no-cache","Connection":"close"})
                    with urllib.request.urlopen(req,timeout=int(self.options["camera_timeout"])) as response:
                        header=(response.headers.get("Content-Length") if getattr(response,"headers",None) else None)
                        declared_length=int(header) if header and str(header).isdigit() else None
                        if declared_length is not None and (declared_length<4 or declared_length>4_000_000):
                            raise ValueError(f"invalid JPEG Content-Length {declared_length}")
                        raw=response.read(4_000_001)
                    received_length=len(raw)
                    if received_length>4_000_000:
                        raise ValueError("JPEG exceeds 4 MB limit")
                    if declared_length is not None and received_length!=declared_length:
                        raise ValueError(f"incomplete JPEG: Content-Length {declared_length}, received {received_length}")
                    if received_length<4 or raw[:2]!=b"\xff\xd8" or raw[-2:]!=b"\xff\xd9":
                        raise ValueError(f"incomplete or invalid JPEG markers ({received_length} bytes)")
                    camera_frame_validated=True
                    transfer_error=None
                    break
                except Exception as exc:
                    transfer_error=exc
                    if attempt<2:
                        time.sleep(.25*(attempt+1))
            if transfer_error is not None:
                raise ValueError(f"JPEG transfer failed after {attempts} attempts: {transfer_error}") from transfer_error
            first_frame_timestamp=time.time()
            sd_deadline=time.monotonic()+2.5
            self.refresh_sd_status()
            while self.sd_card.get("save_pending") and time.monotonic()<sd_deadline:
                time.sleep(.1)
                self.refresh_sd_status()
            force_full_search=capture_source=="calibration"
            analyzed=_analyze_sample(raw,None if force_full_search else self.last_calibration,
                                     ai_diagnostics=True)
            first_frame=self._sequence_frame_metadata(analyzed,first_frame_timestamp)
            recapture_info={"attempted":False,"reason":None,"selected":1,
                            "first_frame":first_frame,"selected_timestamp":first_frame_timestamp}
            # At uncertainty, take one sequential fresh physical frame. The
            # frame ID is assigned only after choosing the retained JPEG, so
            # PC review and the pre-review PP-OCR record stay unambiguous.
            first_sequence=((analyzed.get("ai_diagnostics") or {}).get("sequence_ocr") or {})
            if first_sequence.get("recapture_recommended"):
                recapture_info.update(attempted=True,reason="Usikker aflÃ¦sning; anmoder om Ã©t nyt billede")
                retry_raw=None; retry_error=None; retry_length=None; retry_received=0; retry_attempts=0
                for retry in range(3):
                    retry_attempts=retry+1
                    try:
                        req=urllib.request.Request(self.options["camera_url"],headers={
                            "User-Agent":"WaterMeterAILite/1.2.14-retry",
                            "Cache-Control":"no-cache","Connection":"close"})
                        with urllib.request.urlopen(req,timeout=int(self.options["camera_timeout"])) as response:
                            header=response.headers.get("Content-Length") if getattr(response,"headers",None) else None
                            retry_length=int(header) if header and str(header).isdigit() else None
                            retry_raw=response.read(4_000_001)
                        retry_received=len(retry_raw)
                        if retry_received>4_000_000: raise ValueError("JPEG exceeds 4 MB limit")
                        if retry_length is not None and retry_received!=retry_length:
                            raise ValueError(f"incomplete JPEG: Content-Length {retry_length}, received {retry_received}")
                        if retry_received<4 or retry_raw[:2]!=b"\xff\xd8" or retry_raw[-2:]!=b"\xff\xd9":
                            raise ValueError("incomplete or invalid JPEG markers")
                        retry_error=None; break
                    except Exception as exc:
                        retry_error=exc
                        if retry<2: time.sleep(.25*(retry+1))
                if retry_error is None and retry_raw:
                    second_frame_timestamp=time.time()
                    second=_analyze_sample(retry_raw,None if force_full_search else self.last_calibration,
                        ai_diagnostics=True)
                    first_seq=(analyzed.get("ai_diagnostics") or {}).get("sequence_ocr") or {}
                    second_seq=(second.get("ai_diagnostics") or {}).get("sequence_ocr") or {}
                    second_frame=self._sequence_frame_metadata(second,second_frame_timestamp)
                    first_rank=(bool(first_seq.get("candidate")),float(first_seq.get("confidence",0)))
                    second_rank=(bool(second_seq.get("candidate")),float(second_seq.get("confidence",0)))
                    candidates_agree=bool(first_seq.get("candidate") and
                                          first_seq.get("candidate")==second_seq.get("candidate"))
                    credible_sequence=self._recapture_sequence_is_credible(first_frame,second_frame)
                    recapture_info.update(second_candidate=second_seq.get("candidate"),
                        first_candidate=first_seq.get("candidate"),
                        candidates_agree=candidates_agree,
                        credible_sequence=credible_sequence,
                        second_frame=second_frame,
                        second_inference_ms=second_seq.get("inference_ms"),
                        retry_transfer_attempts=retry_attempts)
                    # Prefer the later frame when it is itself trustworthy and
                    # the pair is chronological and flow-plausible. Exact
                    # equality is useful but not required; a credible rise is
                    # valid while water is flowing. Otherwise capture() rejects
                    # unresolved disagreement as before.
                    if credible_sequence or second_rank>first_rank:
                        raw=retry_raw; analyzed=second
                        declared_length=retry_length; received_length=retry_received
                        attempts=retry_attempts; recapture_info["selected"]=2
                        recapture_info["selected_timestamp"]=second_frame_timestamp
                else:
                    recapture_info["error"]=str(retry_error)[:180]
            if recapture_info.get("selected")==2:
                sd_deadline=time.monotonic()+2.5
                self.refresh_sd_status()
                while self.sd_card.get("save_pending") and time.monotonic()<sd_deadline:
                    time.sleep(.1)
                    self.refresh_sd_status()
            width,height=map(int,analyzed["resolution"].split("x"))
            quality=analyzed["quality"]
            image_id=uuid.uuid4().hex
            image_sha256=hashlib.sha256(raw).hexdigest()
            self.images["sample.jpg"]=raw
            # Keep the existing original-camera entity as the sample preview;
            # this preserves its entity_id and makes the sample the single
            # latest source image available to HA.
            self.images["original.jpg"]=raw
            # Service-mode OCR is diagnostic only: it writes images and a
            # candidate to RAM, never updates the reading or cost database.
            result=analyzed["diagnostic"]
            self.images["display.jpg"]=base64.b64decode(analyzed["display_jpeg"]) if analyzed.get("display_jpeg") else None
            self.images["recognized.jpg"]=base64.b64decode(analyzed["recognized_jpeg"]) if analyzed.get("recognized_jpeg") else None
            self.images["reference-points.jpg"]=base64.b64decode(analyzed["reference_jpeg"]) if analyzed.get("reference_jpeg") else None
            self.images["large-roi.jpg"]=base64.b64decode(analyzed["large_roi_jpeg"]) if analyzed.get("large_roi_jpeg") else None
            self.images["fraction-roi.jpg"]=base64.b64decode(analyzed["fraction_roi_jpeg"]) if analyzed.get("fraction_roi_jpeg") else None
            self.camera_quality=quality
            self.status["online"]=True
            last_success=time.time()
            selected_timestamp=float(recapture_info.get("selected_timestamp") or first_frame_timestamp)
            captured_at=datetime.fromtimestamp(selected_timestamp,timezone.utc).isoformat()
            self.sample={"status":"ready","attempted_at":attempted,"last_success":last_success,
                         "image_id":image_id,"image_sha256":image_sha256,"captured_at_utc":captured_at,
                         "captured_at_epoch":selected_timestamp,
                         "capture_source":capture_source,
                         "transfer_attempts":attempts,"content_length":declared_length,
                         "received_length":received_length,
                         "resolution":f"{width}x{height}","sharpness":quality["sharpness"],
                         "brightness":quality["brightness"],"highlight_ratio":quality["highlights"],
                         "clipped_ratio":quality["clipped_ratio"],
                         "lcd_found":result.get("found",False),
                         "lcd_digits":result.get("digits"),
                         "lcd_confidence":round(float(result.get("confidence",0)),3),
                         "sequence_localization":result.get("localization",{}),
                         "orientation_diagnostics":result.get("orientation",{}),
                         "lcd_error":result.get("error"),
                         "lcd_rotation":result.get("rotation",0),
                         "ai_diagnostics":analyzed.get("ai_diagnostics",{"status":"not available"}),
                         "worker_resources":analyzed.get("worker_resources"),
                         "adaptive_recapture":recapture_info,
                         "archive_path":self._archive_path_for_capture(selected_timestamp),
                         "lcd_roi":result.get("roi"),
                         "alignment_used":bool(analyzed.get("alignment",{}).get("used")),
                         "alignment_status":analyzed.get("alignment",{}).get("reason"),
                         "alignment_fallback":analyzed.get("alignment",{}).get("fallback"),
                         "calibration_recovered":bool(analyzed.get("alignment",{}).get("recovered")),
                         "reference_matches":analyzed.get("alignment",{}).get("matches_per_reference"),
                         "calibration_error":analyzed.get("calibration_error"),
                         "overexposed":bool(quality["p98"]>=250 and quality["clipped_ratio"]>=.005),
                         "stale":False,"error":None}
            if capture_source!="automatic":
                candidate_value=self._sequence_value(((self.sample.get("ai_diagnostics") or {}).get("sequence_ocr") or {}))
                diagnostic_reason=(self.sample.get("lcd_error") or
                    ("PP-OCRv5 did not return exactly 5+3 digits" if candidate_value is None else
                     "Billedet er analyseret, men ikke valideret som automatisk måleraflæsning"))
                self._save_archive_reading(self.sample,"diagnostic",diagnostic_reason)
            # Retired approval statistics: keep only the current AI diagnostics.
            candidate=analyzed.get("calibration")
            localization=result.get("localization") or {}
            if candidate and self._calibration_candidate_is_valid(analyzed):
                candidate["updated"]=time.time()
                try:
                    self._save_calibration_atomic(candidate)
                except OSError as exc:
                    LOG.error("could not atomically save validated display geometry: %s",exc)
                    self.sample["calibration_updated"]=False
                    self.sample["calibration_error"]="Kalibreringen blev fundet, men kunne ikke gemmes sikkert"
                    self.status["calibration_state"]="Gemt kalibrering bevaret; den nye kunne ikke gemmes"
                else:
                    self.last_calibration=candidate
                    self.status["calibration_state"]="To referenceomr?der gemt; n?ste billede bruger referencejustering"
                    self.status["calibration_failures"]=0
                    self.sample["reference_areas"]=[r["xywh"] for r in candidate.get("reference_patches",[])]
                    self.sample["calibration_updated"]=True
            else:
                self.sample["calibration_updated"]=False
                alignment=analyzed.get("alignment",{})
                if alignment.get("used"):
                    self.status["calibration_state"]="ReferenceomrÃ¥der matchede; gemt displaygeometri genbruges"
                    self.status["calibration_failures"]=0
                elif self.last_calibration:
                    self.status["calibration_failures"]+=1
                    reason=str(alignment.get("reason") or "referencejustering fejlede")[:80]
                    self.status["calibration_state"]=f"Gemt kalibrering bevaret; automatisk sÃ¸gning efter displayet er aktiv ({reason})"
                else:
                    self.status["calibration_state"]="Ingen gemt kalibrering; hele billedet sÃ¸ges automatisk igen"
            LOG.info("sample photo ready: %s, sharpness %.1f, LCD match %.2f (diagnostic)",
                     self.sample["resolution"],quality["sharpness"],result["confidence"])
            self.measure_resources()
            return self.public_status(),200
        except Exception as exc:
            self.sample={**self.sample,"status":"error","attempted_at":attempted,
                         "image_id":None,"image_sha256":None,
                         "stale":self.images.get("sample.jpg") is not None,"error":str(exc)[:240]}
            # A valid camera JPEG proves the transport/camera is online even if
            # a local decoder or OCR worker subsequently fails. Keep camera
            # availability separate from recognition health in HA.
            self.status["online"]=camera_frame_validated
            LOG.warning("sample photo failed: %s",exc)
            return self.public_status(),200
        finally:
            self.measure_resources()
            with self.capture_condition:
                self.busy=False
                self.capture_condition.notify_all()

    def calibrate_current_sample(self):
        """Rebuild the two marker templates from the latest RAM-only sample."""
        with self.capture_condition:
            raw=self.images.get("sample.jpg")
            if raw is None: return {"error":"take a sample photo before calibrating"},409
            if self.busy: return {"error":"camera or image analysis is already active"},409
            self.busy=True
        try:
            analyzed=_analyze_sample(raw,None,
                                     ai_diagnostics=True)
            candidate=analyzed.get("calibration")
            diagnostic=analyzed.get("diagnostic") or {}
            localization=diagnostic.get("localization") or {}
            if not candidate or not self._calibration_candidate_is_valid(analyzed):
                self.sample["calibration_error"]=analyzed.get("calibration_error") or "two stable reference areas not found"
                self.status["calibration_state"]="Kalibreringen er usikker; tidligere reference er bevaret"
                return {"sample":self.sample,"error":self.sample["calibration_error"],"history_written":False},409
            candidate["updated"]=time.time()
            self.last_calibration=candidate
            try: (DATA/"calibration.json").write_text(json.dumps(candidate))
            except OSError as exc: LOG.warning("could not persist display calibration: %s",exc)
            result=analyzed["diagnostic"]
            self._apply_analysis_to_sample(analyzed)
            self.sample.update({"lcd_found":result.get("found",False),"lcd_digits":result.get("digits"),
                                "lcd_confidence":result.get("confidence",0),
                                "sequence_localization":result.get("localization",{}),
                                "lcd_error":result.get("error"),"lcd_rotation":result.get("rotation",0),
                                "lcd_roi":result.get("roi"),
                                "reference_areas":[r["xywh"] for r in candidate["reference_patches"]],
                                "calibration_updated":True,"calibration_error":None,
                                "alignment_used":False,"alignment_status":"calibrated from current sample"})
            self.sample["ai_diagnostics"]=analyzed.get("ai_diagnostics",{"status":"not available"})
            self.status["calibration_state"]="two reference areas saved from current sample"
            return {"sample":self.sample,"calibration_state":self.status["calibration_state"],
                    "history_written":False},200
        except Exception as exc:
            LOG.warning("manual sample calibration failed: %s",exc)
            return {"error":str(exc)[:240],"history_written":False},500
        finally:
            self.measure_resources()
            with self.capture_condition:
                self.busy=False
                self.capture_condition.notify_all()

    @staticmethod
    def _calibration_view(calibration):
        if not isinstance(calibration,dict): return None
        return {"rotation":calibration.get("rotation"),"roi":calibration.get("roi"),
                "reference_areas":[p.get("xywh") for p in calibration.get("reference_patches",[]) if isinstance(p,dict)],
                "updated":calibration.get("updated")}

    def calibration_test(self):
        state=self.production_state
        was_enabled=bool(state.get("automatic_recording",False))
        previous_calibration=json.loads(json.dumps(self.last_calibration)) if self.last_calibration else None
        if was_enabled:
            state.update(automatic_recording=False,recording_state="paused")
            try: self._save_production_state()
            except OSError as exc:
                state.update(automatic_recording=True,recording_state="active")
                return {"error":f"Could not pause automatic recording: {exc}","history_written":False},500
        with self.capture_condition:
            wait=max(35,int(self.options.get("camera_timeout",20))+15)
            if self.busy and not self.capture_condition.wait_for(lambda:not self.busy,timeout=wait):
                return {"error":"Camera remained busy; calibration did not run",
                        "automatic_recording":False,"history_written":False},409
        previous_view=self._calibration_view(previous_calibration)
        data,code=self.capture_sample(capture_source="calibration")
        sample=dict((data or {}).get("sample") or {})
        candidate=self.last_calibration
        sequence=((sample.get("ai_diagnostics") or {}).get("sequence_ocr") or {})
        check={"calibration":candidate,"ai_diagnostics":sample.get("ai_diagnostics"),
            "diagnostic":{"found":sample.get("lcd_found"),"localization":sample.get("sequence_localization"),
                          "orientation":sample.get("orientation_diagnostics")}}
        passed=(code==200 and sample.get("status")=="ready" and sample.get("lcd_found") and
                self._sequence_value(sequence) is not None and not sequence.get("uncertain") and
                sample.get("calibration_updated") is True and self._calibration_candidate_is_valid(check))
        if not passed:
            self.last_calibration=previous_calibration
            try:
                if previous_calibration is None: (DATA/"calibration.json").unlink(missing_ok=True)
                else: self._save_calibration_atomic(previous_calibration)
            except OSError as exc: LOG.error("calibration rollback failed: %s",exc)
            self.status["calibration_state"]="Selvkalibrering fejlede; tidligere kalibrering er bevaret"
            state.update(automatic_recording=False if was_enabled else False,recording_state="paused")
            try: self._save_production_state()
            except OSError: pass
            outcome="failed_previous_preserved" if previous_calibration else "failed_no_calibration"
        else:
            current_view=self._calibration_view(candidate)
            outcome="automatic_reacquisition_saved" if current_view!=previous_view else "full_search_validated"
            if was_enabled:
                state.update(automatic_recording=True,recording_state="active")
                try: self._save_production_state()
                except OSError as exc:
                    state.update(automatic_recording=False,recording_state="paused")
                    try: self._save_production_state()
                    except OSError: pass
                    return {"error":f"Calibration passed but recording state could not be restored: {exc}",
                            "automatic_recording":False,"history_written":False},500
        test={"previous_calibration":previous_view,"new_calibration":self._calibration_view(self.last_calibration),
              "auto_reacquired":outcome=="automatic_reacquisition_saved","previous_preserved":not passed,
              "candidate":sample.get("lcd_digits"),"confidence":sample.get("lcd_confidence"),
              "outcome":outcome,"passed":passed,"full_search":True,"history_written":False,
              "recording_was_enabled":was_enabled,
              "resumed":bool(passed and was_enabled and state.get("automatic_recording"))}
        self.sample["calibration_test"]=test
        response=self.public_status(); response["sample"]=dict(self.sample)
        response["production_state"]=dict(state)
        return response,200 if passed else (code if code!=200 else 409)

    def _apply_analysis_to_sample(self,analyzed):
        """Replace volatile derived preview images from one unchanged source JPEG."""
        result=analyzed["diagnostic"]
        self.images["display.jpg"]=base64.b64decode(analyzed["display_jpeg"]) if analyzed.get("display_jpeg") else None
        self.images["recognized.jpg"]=base64.b64decode(analyzed["recognized_jpeg"]) if analyzed.get("recognized_jpeg") else None
        self.images["reference-points.jpg"]=base64.b64decode(analyzed["reference_jpeg"]) if analyzed.get("reference_jpeg") else None
        self.images["large-roi.jpg"]=base64.b64decode(analyzed["large_roi_jpeg"]) if analyzed.get("large_roi_jpeg") else None
        self.images["fraction-roi.jpg"]=base64.b64decode(analyzed["fraction_roi_jpeg"]) if analyzed.get("fraction_roi_jpeg") else None
        self.sample.update({"lcd_found":result.get("found",False),"lcd_digits":result.get("digits"),
            "lcd_confidence":result.get("confidence",0),
            "lcd_error":result.get("error"),"lcd_rotation":result.get("rotation",0),
            "sequence_localization":result.get("localization",{}),
            "ai_diagnostics":analyzed.get("ai_diagnostics"),
            "calibration_state":self.status.get("calibration_state"),
            "stale":False,"error":None})



    def validate(self,value,confidence,at_timestamp=None):
        prev=self.status.get("last_valid")
        previous=(float(prev["value_m3"]),float(prev["timestamp"])) if prev else None
        stamp=float(at_timestamp or time.time())
        elapsed=max(1,stamp-previous[1]) if previous else 1
        return validate_value(value,confidence,previous,elapsed,float(self.options["max_flow_lpm"]),
                              float(self.options["min_confidence"]),False,
                              int(self.options["decimal_places"]))

    @_db_serialized
    def commit(self,value,confidence,timestamp=None):
        ts=float(timestamp or time.time()); prev=self.status.get("last_valid"); slices=[]; interval=0.0
        if prev:
            start=float(prev["timestamp"]); interval=max(0.0,ts-start)
            liters=max(0,round((float(value)-float(prev["value_m3"]))*1000))
            if interval>max(600,int(self.options.get("interval",300))*2) and liters>0:
                _,profile=self._profile_rates(ts,force=True)
                slices=self._estimate_slices(start,ts,profile,total_liters=liters)
            else:
                slices=[{"start":start,"end":ts,"liters":liters,
                         "cost_dkk":self._cost_for_interval(start,ts,liters),"profile":None}]
        cost=round(sum(float(s["cost_dkk"]) for s in slices),6) if prev else 0.0
        threshold=max(600,int(self.options.get("interval",300))*2)
        payload=json.dumps(slices,separators=(",",":")) if slices and interval>threshold and sum(float(x.get("liters",0)) for x in slices)>0 else None
        try:
            self.db.execute("BEGIN IMMEDIATE")
            self.db.execute("INSERT INTO readings VALUES(?,?,?,?)",(ts,float(value),float(confidence),cost))
            if payload: self.db.execute("INSERT INTO outage_distributions VALUES(?,?)",(ts,payload))
            self.db.commit()
        except Exception:
            self.db.rollback(); raise
        if prev and interval>threshold and round((float(value)-float(prev["value_m3"]))*1000)>0:
            state=self.production_state; liters=max(0,round((float(value)-float(prev["value_m3"]))*1000))
            state.setdefault("events",[]).append({"type":"estimated_outage_interval",
                "from_timestamp":float(prev["timestamp"]),"to_timestamp":ts,
                "documented_delta_liters":liters,"documented_cost_dkk":cost,
                "tariff_dkk_per_m3":self.effective_tariff(),
                "time_distribution":"estimated; historical local-hour profile",
                "note":"Samlet m\u00e5lerdifference er faktisk; tidsfordelingen er estimeret."})
            state["events"]=state["events"][-100:]
            try: self._save_production_state()
            except OSError as exc: LOG.error("estimated outage metadata could not be saved: %s",exc)
        self.production_state.update(fallback_status="monitoring",fallback_watch_since=ts)
        try: self._save_production_state()
        except OSError as exc: LOG.warning("fallback recovery state could not be saved: %s",exc)
        self.status.update(last_valid={"timestamp":ts,"value_m3":float(value)},error=None,stale=False)

    @_db_serialized
    def correct(self,value,body=None):
        body=body or {}
        if body.get("physical_confirmation") is not True or body.get("confirmation")!="KORRIGER SENESTE AFLÆSNING":
            return {"error":"Kontrollér måleren, markér den fysiske kontrol, og skriv KORRIGER SENESTE AFLÆSNING"},400
        try:
            liters=int(value)
            if float(value)!=liters: raise ValueError
        except (TypeError,ValueError): return {"error":"MÃ¥lerstanden skal angives som hele liter"},400
        if isinstance(value,bool) or not 0<=liters<=99_999_999: return {"error":"MÃ¥lerstanden er uden for det gyldige omrÃ¥de"},400
        row=self.db.execute("SELECT ts,value_m3,confidence,cost FROM readings WHERE ts IS NOT NULL AND value_m3 IS NOT NULL ORDER BY ts DESC LIMIT 1").fetchone()
        if not row: return {"error":"Der er ingen seneste mÃ¥leraflÃ¦sning at korrigere"},409
        new_value=liters/1000.0
        prior=self.db.execute("SELECT value_m3 FROM readings WHERE ts IS NOT NULL AND value_m3 IS NOT NULL AND ts<? ORDER BY ts DESC LIMIT 1",(row[0],)).fetchone()
        if prior and new_value<float(prior[0]): return {"error":"Korrektionen mÃ¥ ikke vÃ¦re lavere end den foregÃ¥ende mÃ¥lerstand"},409
        if self.db.execute("SELECT 1 FROM readings WHERE ts>? LIMIT 1",(row[0],)).fetchone():
            return {"error":"Kun den seneste aflÃ¦sning kan korrigeres her; senere historik skal bevares"},409
        self.db.execute("INSERT INTO corrections(ts,value_m3) VALUES(?,?)",(time.time(),float(row[1])))
        old_delta=max(0,float(row[1])-float(prior[0])) if prior else 0.0
        historical_rate=float(row[3])/old_delta if old_delta>0 else self.effective_tariff()
        new_cost=max(0,new_value-float(prior[0]))*historical_rate if prior else 0.0
        self.db.execute("UPDATE readings SET value_m3=?,cost=? WHERE ts=?",(new_value,new_cost,row[0])); self.db.commit()
        self.status["last_valid"]={"timestamp":row[0],"value_m3":new_value}
        self.status["reading"]={**(self.status.get("reading") or {}),"value_m3":new_value,
            "value_liters":liters,"confidence":1.0,"manually_corrected":True}
        self.production_state.setdefault("events",[]).append({"timestamp":time.time(),
            "timestamp_local":datetime.now(self.local_timezone()).isoformat(),
            "type":"manual_correction","old_liters":round(float(row[1])*1000),"new_liters":liters})
        self.production_state["events"]=self.production_state["events"][-100:]
        self._save_production_state()
        return self.public_status(),200

    @_db_serialized
    def update_options(self,body):
        allowed=set(DEFAULTS); opts={k:v for k,v in body.items() if k in allowed}
        for key in ("fallback_enabled","leakage_enabled"):
            if key in opts and not isinstance(opts[key],bool): return {"error":f"{key} skal v?re true eller false"},400
        try:
            if "time_zone" in opts: ZoneInfo(str(opts["time_zone"]))
            if "fallback_delay_minutes" in opts and not 1<=int(opts["fallback_delay_minutes"])<=1440: raise ValueError
            if "fallback_history_days" in opts and not 7<=int(opts["fallback_history_days"])<=365: raise ValueError
            if "leak_lpm" in opts and not 0<=float(opts["leak_lpm"])<=100: raise ValueError
            if "leak_duration_minutes" in opts and not 1<=int(opts["leak_duration_minutes"])<=1440: raise ValueError
            if "leak_max_continuous_liters" in opts and not 0<=float(opts["leak_max_continuous_liters"])<=100000: raise ValueError
            if "leak_high_flow_lpm" in opts and not 0<=float(opts["leak_high_flow_lpm"])<=1000: raise ValueError
        except (TypeError,ValueError,KeyError): return {"error":"En eller flere indstillinger ligger uden for det tilladte omr?de"},400
        if "price_per_m3" in opts and not ({"water_price_per_m3","wastewater_fee_per_m3"}&opts.keys()):
            opts["water_price_per_m3"]=opts["price_per_m3"]; opts["wastewater_fee_per_m3"]=0.0
        previous=dict(self.options)
        tariff_changed=bool({"water_price_per_m3","wastewater_fee_per_m3"}&opts.keys()) and (
            float(opts.get("water_price_per_m3",self.options.get("water_price_per_m3",0)))!=float(self.options.get("water_price_per_m3",0)) or
            float(opts.get("wastewater_fee_per_m3",self.options.get("wastewater_fee_per_m3",0)))!=float(self.options.get("wastewater_fee_per_m3",0)))
        self.options.update(opts)
        if tariff_changed: self.options["price_per_m3"]=self.effective_tariff()
        try:
            self.save_options()
            if tariff_changed: self._record_tariff_change()
        except Exception as exc:
            self.options=previous
            try: self.save_options()
            except OSError: pass
            return {"error":f"Indstillingen kunne ikke gemmes: {exc}"},500
        self._update_fallback(); return self.public_status(),200

    @_db_serialized
    def update_tariff(self,body):
        try:
            water=float(body.get("water_price_per_m3")); sewer=float(body.get("wastewater_fee_per_m3"))
            if not all(0<=v<=100_000 for v in (water,sewer)): raise ValueError
        except (TypeError,ValueError,AttributeError):
            return {"error":"Indtast b?de vandpris og vandafledningsafgift som bel?b i kr./m?"},400
        previous=dict(self.options)
        changed=(water!=float(self.options.get("water_price_per_m3",0)) or sewer!=float(self.options.get("wastewater_fee_per_m3",0)))
        self.options.update(water_price_per_m3=water,wastewater_fee_per_m3=sewer,
                            price_per_m3=round(water+sewer,6))
        try:
            self.save_options()
            if changed: self._record_tariff_change()
        except Exception as exc:
            self.options=previous
            try: self.save_options()
            except OSError: pass
            return {"error":f"Taksten kunne ikke gemmes: {exc}"},500
        return {"water_price_per_m3":water,"wastewater_fee_per_m3":sewer,
                "price_per_m3":self.effective_tariff(),"effective_at":time.time(),"history_changed":False},200

    def set_camera_settings(self,body):
        try:
            led=int(body.get("led",self.camera_settings.get("led",50)))
            ae=int(body.get("ae",self.camera_settings.get("ae",0)))
            gain=int(body.get("gain",self.camera_settings.get("gain",3)))
        except (TypeError,ValueError): return {"error":"LED, eksponering og gain skal vÃ¦re heltal"},400
        if not 0<=led<=100 or not -2<=ae<=2 or not 1<=gain<=4:
            return {"error":"LED skal vÃ¦re 0â€“100 %, eksponering âˆ’2â€“2 og gain 1â€“4"},400
        settings={"led":led,"ae":ae,"gain":gain}
        try:
            target=self._camera_endpoint(8081,"/settings")+"?"+urlencode(settings)
            with urllib.request.urlopen(target,timeout=3) as response:
                response.read(256)
            self.camera_settings=settings
            (DATA/"camera-settings.json").write_text(json.dumps(settings),encoding="utf-8")
            return {"camera_settings":settings,"camera_online":True},200
        except Exception as exc:
            return {"error":f"Kameraindstillinger kunne ikke opdateres: {str(exc)[:160]}","camera_online":False},502

    @_db_serialized
    def public_status(self):
        s=dict(self.status); now=time.time(); prev=s.get("last_valid"); age=now-prev["timestamp"] if prev else None
        s["stale"]=age is None or age>max(180,int(self.options["interval"])*3)
        self._update_fallback(now)
        fallback=self._fallback_slices(now)
        s["fallback_enabled"]=bool(self.options.get("fallback_enabled",True))
        s["fallback_delay_minutes"]=int(self.options.get("fallback_delay_minutes",15))
        s["fallback_history_days"]=int(self.options.get("fallback_history_days",28))
        s["time_zone"]=str(self.options.get("time_zone","Europe/Copenhagen"))
        s["fallback_status"]=self.production_state.get("fallback_status","inactive")
        s["fallback_liters"]=round(sum(float(x["liters"]) for x in fallback),2)
        s["fallback_cost_dkk"]=round(sum(float(x["cost_dkk"]) for x in fallback),4)
        s["leakage_enabled"]=bool(self.options.get("leakage_enabled",True))
        s["leak_max_continuous_liters"]=float(self.options.get("leak_max_continuous_liters",100))
        s["leak_high_flow_lpm"]=float(self.options.get("leak_high_flow_lpm",15))
        rows=self.db.execute("SELECT ts,value_m3,cost FROM readings WHERE ts IS NOT NULL AND value_m3 IS NOT NULL ORDER BY ts DESC LIMIT 2").fetchall()
        s["flow_lpm"]=None
        if len(rows)>1:
            dt=rows[0][0]-rows[1][0]
            if dt>0: s["flow_lpm"]=max(0,(rows[0][1]-rows[1][1])*60000/dt)
        s["camera_online"]=bool(s.get("online"))
        s["water_price_per_m3"]=float(self.options.get("water_price_per_m3",0))
        s["wastewater_fee_per_m3"]=float(self.options.get("wastewater_fee_per_m3",0))
        s["price_per_m3"]=self.effective_tariff()
        s["interval_seconds"]=int(self.options.get("interval",300))
        s["max_flow_lpm"]=float(self.options.get("max_flow_lpm",60))
        s["leak_lpm"]=float(self.options.get("leak_lpm",0.5))
        s["leak_duration_minutes"]=int(self.options.get("leak_duration_minutes",30))
        s["reading_age_seconds"]=age
        s["app_version"]=APP_VERSION
        s["sd_card"]=dict(self.sd_card)
        s["camera_settings"]=dict(self.camera_settings)
        s["camera_quality"]=dict(self.camera_quality)
        s["calibration_persisted"]=(DATA/"calibration.json").exists()
        s["sample"]=dict(self.sample)
        s["automatic_recording"]=bool(self.production_state.get("automatic_recording",False))
        s["recording_state"]="active" if s["automatic_recording"] else "paused"
        s["production_state"]={"automatic_recording":s["automatic_recording"],
            "recording_state":s["recording_state"],"last_problem":self.production_state.get("last_problem"),
            "last_problem":self.production_state.get("last_problem")}
        try: s["gallery_url"]=self._camera_endpoint(8081,"/")
        except Exception: s["gallery_url"]=None
        s.update(self.period_stats())
        s.update(self.leak_status(now))
        return s

    @_db_serialized
    def leak_status(self, now=None):
        """Detect sustained measured flow, not total use in a rolling wall-clock window."""
        now = float(time.time() if now is None else now)
        duration = max(1, int(self.options.get("leak_duration_minutes", 30))) * 60
        interval = max(10, int(self.options.get("interval", 300)))
        minimum = max(0.0, float(self.options.get("leak_lpm", .5)))
        max_liters = max(0.0, float(self.options.get("leak_max_continuous_liters", 100)))
        high_limit = max(0.0, float(self.options.get("leak_high_flow_lpm", 15)))
        # Meter images have litre quantisation. A few equal readings
        # are expected at low flows; a measured dry interval is not.
        dry_seconds = min(300, max(120, 60 / max(minimum, .25) + 60))
        fresh_seconds = max(180, 3 * interval)
        # Match the recording logic: positive intervals longer than this are
        # distributed estimates and cannot prove continuous flow.
        max_gap = max(600, 2 * interval)
        volume_seconds = min(duration, 15 * 60)
        high_seconds = min(duration, 10 * 60)

        def result(status, possible=False, rate=None, elapsed=0, liters=0,
                   high=False, latest=None):
            return {"possible_leak": bool(possible), "leak_average_lpm": rate,
                    "leak_observed_minutes": round(elapsed / 60, 1),
                    "leak_monitoring_status": status, "high_flow": bool(high),
                    "leak_continuous_liters": round(liters, 1),
                    "leak_minimum_lpm": minimum,
                    "leak_max_continuous_liters": max_liters,
                    "leak_high_flow_lpm": high_limit,
                    "latest_flow_lpm": latest}

        if not self.options.get("leakage_enabled", True):
            self._last_confirmed_leak = False
            return result("disabled")
        production = getattr(self, "production_state", {"automatic_recording": True})
        if not production.get("automatic_recording"):
            self._last_confirmed_leak = False
            return result("paused")
        # A data outage must not silently clear an already confirmed alarm.
        previous_alarm = getattr(self, "_last_confirmed_leak", False)
        try:
            latest = self.db.execute(
                "SELECT ts,value_m3 FROM readings WHERE ts IS NOT NULL AND "
                "value_m3 IS NOT NULL AND ts<=? ORDER BY ts DESC LIMIT 1", (now,)
            ).fetchone()
            if not latest or now - latest[0] > fresh_seconds or production.get("fallback_status") == "active":
                return result("limited", previous_alarm)
            end = latest[0]
            # Anchor to last accepted reading, so polling between photos cannot
            # change a healthy state or an alarm merely by moving a window.
            start = end - max(duration, 24 * 3600) - max_gap - dry_seconds
            baseline = self.db.execute(
                "SELECT ts,value_m3 FROM readings WHERE ts IS NOT NULL AND value_m3 IS NOT NULL "
                "AND ts<? ORDER BY ts DESC LIMIT 1", (start,)
            ).fetchone()
            inside = self.db.execute(
                "SELECT ts,value_m3 FROM readings WHERE ts IS NOT NULL AND value_m3 IS NOT NULL "
                "AND ts>=? AND ts<=? ORDER BY ts", (start, end)
            ).fetchall()
            points = ([baseline] if baseline else []) + inside
            estimated = {row[0] for row in self.db.execute(
                "SELECT reading_ts FROM outage_distributions WHERE reading_ts>=? AND reading_ts<=?",
                (start, end)
            )}
            if len(points) < 2:
                return result("insufficient_data", previous_alarm)

            run_start = last_positive = None
            liters = 0.0
            positive_count = 0
            high_start = None
            high_count = 0
            latest_rate = None
            status = "active"
            for a, b in zip(points, points[1:]):
                dt = b[0] - a[0]
                delta = round((b[1] - a[1]) * 1000, 6)
                if dt <= 0 or delta < 0 or b[0] in estimated or dt > max_gap:
                    # Missing/estimated/corrected intervals never bridge an
                    # event. A subsequent valid measurement starts afresh.
                    run_start = last_positive = high_start = None
                    liters = 0.0
                    positive_count = high_count = 0
                    latest_rate = None
                    status = "invalid_data" if delta < 0 or dt <= 0 else "limited"
                    continue
                status = "active"
                latest_rate = delta * 60 / dt
                if delta <= 0:
                    high_start = None
                    high_count = 0
                    if last_positive is None or b[0] - last_positive >= dry_seconds:
                        run_start = last_positive = None
                        liters = 0.0
                        positive_count = 0
                    continue
                if run_start is None:
                    run_start = a[0]
                last_positive = b[0]
                liters += delta
                positive_count += 1
                if high_limit > 0 and latest_rate >= high_limit:
                    if high_start is None:
                        high_start = a[0]
                    high_count += 1
                else:
                    high_start = None
                    high_count = 0

            if status != "active":
                return result(status, previous_alarm)
            elapsed = end - run_start if run_start is not None else 0
            rate = liters * 60 / elapsed if elapsed > 0 else 0.0
            high = (high_start is not None and high_count >= 2
                    and end - high_start >= high_seconds)
            # One-litre resolution: allow only half a litre rounding error in
            # the full-duration threshold, never zero consumption.
            sustained = (elapsed >= duration and positive_count >= 2
                         and liters > 0 and liters + .5 >= minimum * elapsed / 60)
            excessive = (max_liters > 0 and liters >= max_liters
                         and positive_count >= 2 and elapsed >= volume_seconds)
            possible = sustained or excessive or high or (previous_alarm and run_start is not None)
            self._last_confirmed_leak = possible
            return result("active", possible, round(rate, 3), elapsed, liters,
                          high, round(latest_rate, 3) if latest_rate is not None else None)
        except (sqlite3.Error, TypeError, ValueError, OverflowError):
            return result("unavailable", previous_alarm)

    @_db_serialized
    def period_stats(self):
        return self._period_stats_at()

    @_db_serialized
    def _period_stats_at(self,now=None):
        if not self.history_available or not self.db.execute("SELECT 1 FROM readings LIMIT 1").fetchone():
            return {k:0 for k in ("today_m3","yesterday_m3","week_m3","last_week_m3","last_7_days_m3","last_30_days_m3","last_24_hours_m3","month_m3","last_month_m3","year_m3","last_year_m3","cost_total","cost_today","cost_yesterday","cost_week","cost_last_week","cost_month","cost_last_month","cost_year","cost_last_year","cost_last_24_hours")}
        tz=self.local_timezone(); now=now.astimezone(tz) if now else datetime.now(tz)
        def period(start,end=None):
            a=start.timestamp(); b=end.timestamp() if end else now.timestamp()
            before=self.db.execute("SELECT value_m3 FROM readings WHERE ts IS NOT NULL AND value_m3 IS NOT NULL AND ts<? ORDER BY ts DESC LIMIT 1",(a,)).fetchone()
            first=self.db.execute("SELECT value_m3 FROM readings WHERE ts IS NOT NULL AND value_m3 IS NOT NULL AND ts>=? AND ts<? ORDER BY ts LIMIT 1",(a,b)).fetchone()
            last=self.db.execute("SELECT value_m3 FROM readings WHERE ts IS NOT NULL AND value_m3 IS NOT NULL AND ts>=? AND ts<? ORDER BY ts DESC LIMIT 1",(a,b)).fetchone()
            costs=self.db.execute("SELECT COALESCE(SUM(cost),0) FROM readings WHERE ts>=? AND ts<?",(a,b)).fetchone()[0]
            value=0.0
            if last:
                base=before[0] if before else first[0]
                value=max(0.0,last[0]-base)
            costs=float(costs)
            for event in self._estimated_intervals():
                ea=float(event.get("from_timestamp",0)); eb=float(event.get("to_timestamp",0))
                if eb<=ea or ea>=b or eb<=a: continue
                delta=float(event.get("documented_delta_liters",0))/1000.0
                event_cost=float(event.get("documented_cost_dkk",0))
                # The endpoint commit already attributes the full gap to eb.
                # Remove that point attribution, then prorate the documented
                # total over the elapsed interval for calendar statistics.
                if a<=eb<b:
                    value=max(0.0,value-delta)
                    costs=max(0.0,costs-event_cost)
                if event.get("distribution"):
                    for part in event["distribution"]:
                        pa=float(part.get("start",ea)); pb=float(part.get("end",eb))
                        overlap=max(0.0,min(b,pb)-max(a,pa))
                        if overlap and pb>pa:
                            value+=float(part.get("liters",0))/1000*overlap/(pb-pa)
                            costs+=float(part.get("cost_dkk",0))*overlap/(pb-pa)
                else:
                    overlap=max(0.0,min(b,eb)-max(a,ea))
                    fraction=overlap/(eb-ea)
                    value+=delta*fraction
                    costs+=event_cost*fraction
            for part in self._fallback_slices(now.timestamp()):
                pa=float(part["start"]); pb=float(part["end"]); overlap=max(0.0,min(b,pb)-max(a,pa))
                if overlap and pb>pa:
                    value+=float(part["liters"])/1000*overlap/(pb-pa)
                    costs+=float(part["cost_dkk"])*overlap/(pb-pa)
            return value,costs
        midnight=now.replace(hour=0,minute=0,second=0,microsecond=0)
        yesterday=midnight.replace(day=midnight.day)-__import__('datetime').timedelta(days=1)
        week=midnight-__import__('datetime').timedelta(days=midnight.weekday())
        month=midnight.replace(day=1); year=midnight.replace(month=1,day=1)
        last_week_start=week-__import__('datetime').timedelta(days=7)
        last_month_end=month
        last_month_start=(month.replace(day=1)-__import__('datetime').timedelta(days=1)).replace(day=1)
        last_year_start=year.replace(year=year.year-1)
        today,cost_today=period(midnight); yd,cost_yesterday=period(yesterday,midnight)
        seven,_=period(now-__import__('datetime').timedelta(days=7)); thirty,_=period(now-__import__('datetime').timedelta(days=30))
        week_m,cost_week=period(week); month_m,cost_month=period(month); year_m,cost_year=period(year)
        last24,cost24=period(now-__import__('datetime').timedelta(hours=24))
        last_week_m,last_week_cost=period(last_week_start,week)
        last_month_m,last_month_cost=period(last_month_start,last_month_end)
        last_year_m,last_year_cost=period(last_year_start,year)
        cost_total=self.db.execute("SELECT COALESCE(SUM(cost),0) FROM readings").fetchone()[0]
        return {"today_m3":today,"yesterday_m3":yd,"week_m3":week_m,"last_week_m3":last_week_m,
                "last_7_days_m3":seven,"last_30_days_m3":thirty,"last_24_hours_m3":last24,
                "month_m3":month_m,"last_month_m3":last_month_m,"year_m3":year_m,"last_year_m3":last_year_m,
                "cost_today":cost_today,"cost_yesterday":cost_yesterday,"cost_week":cost_week,"cost_last_week":last_week_cost,
                "cost_month":cost_month,"cost_last_month":last_month_cost,"cost_year":cost_year,"cost_last_year":last_year_cost,
                "cost_last_24_hours":cost24,"cost_total":float(cost_total)}

    @_db_serialized
    def chart_buckets(self, period: str, selected: str | None = None):
        """Return local-time buckets using stored readings and locked costs.

        Missing buckets remain null. Estimated outage intervals are allocated
        by elapsed time and marked separately; current tariffs never reprice history.
        """
        from datetime import date as _date, timedelta as _td
        tz=self.local_timezone()
        now=datetime.now(tz)
        # Keep the older chart API names functional for clients that have not
        # refreshed their page yet.
        legacy_period=period in ("hour","day","week","month","year")
        if period=="hour": period="last24h"
        elif period=="day": period="legacy_month"
        elif period=="week": period="legacy_weeks"
        elif period in ("month","year"): period="calendar_year"
        try:
            if period in ("last24h", "last30d", "last12w"):
                anchor=datetime.fromisoformat(selected).date() if selected else now.date()
                if period == "last24h":
                    if anchor == now.date():
                        # Keep the exact rolling 24-hour window, but split it
                        # at local clock-hour boundaries. The previous
                        # implementation used 24 rolling 60-minute windows
                        # (for example 13:06–14:06) and the UI displayed only
                        # the start hour, so a 14:00 reading appeared under 13.
                        end_ts=now.timestamp()
                        window_start=end_ts-24*3600
                        starts=[datetime.fromtimestamp(window_start,tz)]
                        first=datetime.fromtimestamp(window_start,tz).replace(minute=0,second=0,microsecond=0)
                        boundary=first.timestamp()
                        if boundary<=window_start: boundary+=3600
                        while boundary<=end_ts:
                            starts.append(datetime.fromtimestamp(boundary,tz))
                            boundary+=3600
                        live_24h=True
                    else:
                        day_start=datetime.combine(anchor,datetime.min.time(),tz).timestamp()
                        day_end=datetime.combine(anchor+_td(days=1),datetime.min.time(),tz).timestamp()
                        count=int((day_end-day_start)//3600)
                        starts=[datetime.fromtimestamp(day_start+3600*i,tz) for i in range(count)]
                        live_24h=False
                    labels=[x.strftime("%H") for x in starts]
                elif period == "last30d":
                    starts=[datetime.combine(anchor-_td(days=n),datetime.min.time(),tz) for n in range(29,-1,-1)]
                    labels=[x.strftime("%d/%m") for x in starts]
                else:
                    week=anchor-_td(days=anchor.weekday())
                    starts=[datetime.combine(week-_td(weeks=n),datetime.min.time(),tz) for n in range(11,-1,-1)]
                    labels=[f"U{x.isocalendar().week:02d}" for x in starts]
            elif period == "last12m":
                year,month=map(int,(selected or now.strftime("%Y-%m")).split("-"))
                starts=[]
                for n in range(11,-1,-1):
                    y,m=year,month-n
                    while m<=0: y-=1; m+=12
                    starts.append(datetime(y,m,1,tzinfo=tz))
                labels=[x.strftime("%b %y") for x in starts]
            elif period == "legacy_month":
                year,month=map(int,(selected or now.strftime("%Y-%m")).split("-"))
                starts=[datetime(year,month,d,tzinfo=tz) for d in range(1,__import__('calendar').monthrange(year,month)[1]+1)]
                labels=[str(x.day) for x in starts]
            elif period == "legacy_weeks":
                year=int(selected or now.year)
                first=_date.fromisocalendar(year,1,1); d=first; starts=[]
                while d.isocalendar().year==year:
                    starts.append(datetime.combine(d,datetime.min.time(),tz)); d+=_td(days=7)
                labels=[f"U{x.isocalendar().week:02d}" for x in starts]
            elif period == "calendar_year":
                year=int(selected or now.year)
                starts=[datetime(year,m,1,tzinfo=tz) for m in range(1,13)]
                labels=[x.strftime("%b") for x in starts]
            elif period == "year_to_year":
                rows=self.db.execute("SELECT ts,value_m3,cost FROM readings ORDER BY ts").fetchall()
                years=sorted({datetime.fromtimestamp(r[0],tz).year for r in rows})
                end_year=int(selected or now.year)
                first_year=years[0] if years else end_year
                starts=[datetime(y,1,1,tzinfo=tz) for y in range(first_year,end_year+1)]
                labels=[str(x.year) for x in starts]
            else:
                raise ValueError("Ukendt diagramperiode")
        except (ValueError,TypeError,OverflowError):
            raise ValueError("Ugyldig valgt periode")

        ends=[]
        for i,start in enumerate(starts):
            if i+1<len(starts): end=starts[i+1]
            elif period == "last24h" and live_24h: end=now
            elif period == "last24h": end=datetime.fromtimestamp(start.timestamp()+3600,tz)
            elif period == "last30d" or period == "legacy_month": end=start+_td(days=1)
            elif period == "last12w" or period == "legacy_weeks": end=start+_td(days=7)
            elif period == "year_to_year": end=datetime(start.year+1,1,1,tzinfo=tz)
            elif period in ("last12m","calendar_year"):
                end=datetime(start.year+1,1,1,tzinfo=tz) if start.month==12 else datetime(start.year,start.month+1,1,tzinfo=tz)
            else: raise ValueError("Ukendt diagramperiode")
            ends.append(end)

        rows=self.db.execute("SELECT ts,value_m3,cost FROM readings ORDER BY ts").fetchall()
        # Older databases may contain readings written before a price was
        # available. Keep those costs unknown; converting NULL to 0 would turn
        # missing financial history into a documented zero-cost interval.
        # A few legacy rows can have a NULL meter value as well as (or instead
        # of) an unknown cost. Keep those rows in the bucket for their cost
        # status, but never let them break the whole chart or act as a meter
        # baseline. An interval with no usable meter values stays unknown.
        meter_rows=[]
        for ts,value,cost in rows:
            ts=_finite_number(ts)
            if ts is None: continue
            value=_finite_number(value); cost=_finite_number(cost)
            meter_rows.append((ts,value,cost))
        values=[]; costs=[]; presence=[]; cost_unknown=[]
        for start,end in zip(starts,ends):
            before=[r for r in meter_rows if r[0]<start.timestamp()]
            bucket=[r for r in meter_rows if start.timestamp()<=r[0]<end.timestamp()]
            if bucket:
                valid_before=[r for r in before if r[1] is not None]
                valid_bucket=[r for r in bucket if r[1] is not None]
                if valid_bucket:
                    base=valid_before[-1][1] if valid_before else valid_bucket[0][1]
                    known_delta=bool(valid_before) or len(valid_bucket)>1
                    values.append(max(0.0,valid_bucket[-1][1]-base) if known_delta else None)
                else:
                    known_delta=False
                    values.append(None)
                # Reading costs are already locked historical values. Keep a
                # first-in-period cost row as recorded; estimated intervals
                # replace only the endpoint allocation below.
                unknown_cost=any(r[2] is None for r in bucket)
                costs.append(None if unknown_cost else sum(r[2] for r in bucket))
                cost_unknown.append(unknown_cost)
                presence.append(known_delta)
            else:
                values.append(None); costs.append(0.0); presence.append(False); cost_unknown.append(False)

        estimated=[False for _ in starts]
        fallback_water=[None for _ in starts]; fallback_cost=[None for _ in starts]; fallback_flags=[False for _ in starts]
        for event in self._estimated_intervals():
            ea=float(event.get("from_timestamp",0)); eb=float(event.get("to_timestamp",0))
            if eb<=ea: continue
            delta=float(event.get("documented_delta_liters",0))/1000.0
            event_cost=float(event.get("documented_cost_dkk",0))
            for i,(start,end) in enumerate(zip(starts,ends)):
                event_overlap=max(0.0,min(end.timestamp(),eb)-max(start.timestamp(),ea))
                if not event_overlap: continue
                if start.timestamp()<=eb<end.timestamp():
                    values[i]=max(0.0,(values[i] or 0.0)-delta)
                    if not cost_unknown[i]:
                        costs[i]=max(0.0,(costs[i] or 0.0)-event_cost)
                if event.get("distribution"):
                    for part in event["distribution"]:
                        pa=float(part.get("start",ea)); pb=float(part.get("end",eb))
                        overlap=max(0.0,min(end.timestamp(),pb)-max(start.timestamp(),pa))
                        if overlap and pb>pa:
                            fraction=overlap/(pb-pa)
                            values[i]=(values[i] or 0.0)+float(part.get("liters",0))/1000*fraction
                            if not cost_unknown[i]:
                                costs[i]=(costs[i] or 0.0)+float(part.get("cost_dkk",0))*fraction
                else:
                    overlap=max(0.0,min(end.timestamp(),eb)-max(start.timestamp(),ea))
                    if overlap:
                        fraction=overlap/(eb-ea)
                        values[i]=(values[i] or 0.0)+delta*fraction
                        if not cost_unknown[i]:
                            costs[i]=(costs[i] or 0.0)+event_cost*fraction
                presence[i]=True; estimated[i]=True
        for part in self._fallback_slices(now.timestamp()):
            pa=float(part["start"]);pb=float(part["end"])
            for i,(start,end) in enumerate(zip(starts,ends)):
                overlap=max(0.0,min(end.timestamp(),pb)-max(start.timestamp(),pa))
                if overlap and pb>pa:
                    fraction=overlap/(pb-pa)
                    fallback_water[i]=(fallback_water[i] or 0.0)+float(part["liters"])/1000*fraction
                    fallback_cost[i]=(fallback_cost[i] or 0.0)+float(part["cost_dkk"])*fraction
                    fallback_flags[i]=True;presence[i]=True
        totals=[None if not presence[i] else (values[i] or 0.0)+(fallback_water[i] or 0.0) for i in range(len(starts))]
        total_costs=[None if not presence[i] or cost_unknown[i] else (costs[i] or 0.0)+(fallback_cost[i] or 0.0) for i in range(len(starts))]
        cost_complete=all(not cost_unknown[i] for i in range(len(starts)) if presence[i])
        return {"period":("hour" if period=="last24h" and legacy_period else "day" if period=="legacy_month" else "week" if period=="legacy_weeks" else "year" if legacy_period else period),"labels":labels,"water_m3":totals,"cost_dkk":total_costs,
                "water_measured_m3":values,"water_fallback_m3":fallback_water,
                "cost_measured_dkk":costs,"cost_fallback_dkk":fallback_cost,
                "estimated":estimated,"estimated_distribution":estimated,"fallback":fallback_flags,
                "has_data":presence,
                # Epoch seconds keep chart labels and browser timezone
                # conversion tied to exactly the backend's HA-local buckets.
                "bucket_timestamps":[start.timestamp() for start in starts],
                "bucket_details":[start.strftime("%Y-%m-%d %H:%M %z") for start in starts],
                "total_m3":sum(v for v in totals if v is not None),
                "total_measured_m3":sum(v for v in values if v is not None),
                "total_fallback_m3":sum(v or 0 for v in fallback_water),
                "total_cost_dkk":sum(v for v in total_costs if v is not None) if cost_complete else None,
                "cost_data_complete":cost_complete,
                "total_measured_cost_dkk":sum(v for v in costs if v is not None),
                "total_fallback_cost_dkk":sum(v or 0 for v in fallback_cost),"unit":"m\u00b3"}

    @_db_serialized
    def _estimated_intervals(self):
        """Return historical outage corrections, preferring the transactional SQLite record."""
        events=[]; seen=set()
        # Materialize before querying readings: nested use of one active cursor
        # was one source of sqlite3.InterfaceError on concurrent chart requests.
        rows=self.db.execute("SELECT reading_ts,payload FROM outage_distributions ORDER BY reading_ts").fetchall()
        for reading_ts,payload in rows:
            end=_finite_number(reading_ts)
            if end is None or payload is None: continue
            try: slices=json.loads(payload)
            except (TypeError,ValueError): continue
            if not isinstance(slices,list) or not slices: continue
            prior=self.db.execute("SELECT ts FROM readings WHERE ts<? ORDER BY ts DESC LIMIT 1",(end,)).fetchone()
            start=_finite_number(prior[0]) if prior else None
            if start is None or end<=start: continue
            valid_slices=[]
            for item in slices:
                if not isinstance(item,dict): continue
                a=_finite_number(item.get("start")); b=_finite_number(item.get("end"))
                amount=_finite_number(item.get("liters")); charge=_finite_number(item.get("cost_dkk"))
                if a is None or b is None or amount is None or charge is None or b<=a: continue
                valid_slices.append({**item,"start":a,"end":b,"liters":amount,"cost_dkk":charge})
            if not valid_slices: continue
            liters=sum(x["liters"] for x in valid_slices)
            cost=sum(x["cost_dkk"] for x in valid_slices)
            events.append({"type":"estimated_outage_interval","from_timestamp":start,"to_timestamp":end,
                           "documented_delta_liters":liters,"documented_cost_dkk":cost,"distribution":valid_slices})
            seen.add(round(end,3))
        for event in self.production_state.get("events",[]):
            if not isinstance(event,dict) or event.get("type")!="estimated_outage_interval": continue
            amount=_finite_number(event.get("documented_delta_liters")); start=_finite_number(event.get("from_timestamp")); end=_finite_number(event.get("to_timestamp"))
            if amount is None or amount<=0 or start is None or end is None or end<=start: continue
            event={**event,"from_timestamp":start,"to_timestamp":end,"documented_delta_liters":amount,
                   "documented_cost_dkk":_finite_number(event.get("documented_cost_dkk")) or 0.0}
            if round(end,3) in seen: continue
            events.append(event)
        return events

    @_db_serialized
    def history_rows(self):
        rows=self.db.execute('SELECT ts,value_m3,cost FROM readings ORDER BY ts DESC LIMIT 1000').fetchall()
        return [{"timestamp":r[0],"value_m3":r[1],"cost":r[2]} for r in rows if _finite_number(r[0]) is not None]

    def measure_resources(self):
        try:
            with open('/proc/self/status') as f:
                rss=next(int(line.split()[1]) for line in f if line.startswith('VmRSS:'))
            self.status["ram_mb"]=round(rss/1024,1)
        except Exception: pass
        try:
            now=time.monotonic(); cpu=time.process_time()
            old=getattr(self,'_cpu',(now,cpu)); dt=now-old[0]; dcpu=cpu-old[1]
            if dt>=.05: self.status['cpu_percent']=round(100*max(0,dcpu)/dt,1)
            self._cpu=(now,cpu)
        except Exception: pass

    def prune(self):
        # Overwrite a fixed set of latest artifacts; no unbounded image archive.
        for log in DATA.glob("*.log"):
            try:
                if log.stat().st_size>1_000_000: log.write_text("")
            except OSError: pass

    def loop(self):
        next_capture=time.monotonic()
        while not self.stop_event.is_set():
            try:
                now=time.monotonic()
                if now>=next_capture:
                    self.capture()
                    next_capture=time.monotonic()+max(10,int(self.options.get("interval",300)))
                else:
                    self._update_fallback(); self.measure_resources()
                self.stop_event.wait(min(60,max(1,next_capture-time.monotonic())))
            except Exception as exc:
                # A transient DB/statistics error must not kill the acquisition
                # worker. Back off and retry on the next normal cycle.
                LOG.exception("Water Meter AI worker cycle failed; it will retry")
                self.status["error"]=f"Midlertidig fejl i aflæsningstråden: {str(exc)[:180]}"
                self.status["failures"]=int(self.status.get("failures",0) or 0)+1
                next_capture=time.monotonic()+max(10,int(self.options.get("interval",300)))
                self.stop_event.wait(min(60,max(1,next_capture-time.monotonic())))


SERVICE=None
INDEX = Path(__file__).with_name('calibration.html').read_text(encoding='utf-8')

class Handler(BaseHTTPRequestHandler):
    def log_message(self,fmt,*args): LOG.info(fmt,*args)
    def send(self,body,status=200,ctype="application/json"):
        raw=body if isinstance(body,bytes) else body.encode('utf-8') if isinstance(body,str) else json.dumps(body,ensure_ascii=False).encode()
        self.send_response(status); self.send_header('Content-Type',ctype); self.send_header('Content-Length',str(len(raw)))
        self.send_header('Cache-Control','no-store, no-cache, must-revalidate, max-age=0')
        if ctype.startswith('image/'):
            self.send_header('Cache-Control','no-store, no-cache, must-revalidate, max-age=0')
            self.send_header('Pragma','no-cache'); self.send_header('Expires','0')
        self.end_headers(); self.wfile.write(raw)
    def do_GET(self):
        if self.path=='/': return self.send(INDEX,ctype='text/html; charset=utf-8')
        if self.path in ('./api/status','/api/status'): return self.send(SERVICE.public_status())
        parsed=urlsplit(self.path)
        if parsed.path in ('/api/sd/status','./api/sd/status'):
            return self.send(SERVICE.refresh_sd_status())
        if parsed.path in ('/api/sd/diagnostics','./api/sd/diagnostics'):
            query=parse_qs(parsed.query)
            data,code=SERVICE.sd_diagnostics((query.get('offset') or [0])[0],(query.get('limit') or [50])[0])
            return self.send(data,code)
        if self.path.startswith('/media/'):
            path=urlsplit(self.path).path
            name=Path(path).name
            parts=path.strip('/').split('/')
            data=SERVICE.images.get(name)
            if data is not None: return self.send(data,ctype='image/jpeg')
            return self.send({"error":"image not available"},404)
        if parsed.path in ('/api/archive','./api/archive'):
            try:
                args=parse_qs(parsed.query)
                if args.get("date"):
                    result,code=SERVICE.archive_for_local_date(args["date"][0],
                        (args.get("offset") or [0])[0],newest=(args.get("edge") or [""])[0]=="newest")
                    return self.send(result,code)
                target=SERVICE._camera_endpoint(8081,"/api/images")
                with urllib.request.urlopen(target,timeout=12) as response:
                    return self.send(response.read(65536),ctype='application/json')
            except Exception as exc: return self.send({"available":False,"images":[],"error":str(exc)},502)
        if parsed.path in ('/api/archive-reading','./api/archive-reading'):
            path=(parse_qs(parsed.query).get("path") or [""])[0]
            return self.send(SERVICE.archive_reading(path))
        if self.path.startswith('/archive-image?'):
            path=parse_qs(urlsplit(self.path).query).get('path',[''])[0]
            if not (path.startswith('/WATERMTR/') or path.startswith('/water-meter/')) or '..' in path or not path.lower().endswith('.jpg'):
                return self.send({"error":"invalid archive path"},400)
            try:
                # ESP-IDF httpd_query_key_value leaves %2F encoded. Keep path
                # separators literal; generated FAT 8.3 paths contain no spaces.
                url=SERVICE._camera_endpoint(8081,"/image")+"?path="+quote(path,safe="/")
                with urllib.request.urlopen(url,timeout=10) as response:
                    content_type=(response.headers.get("Content-Type") or "").lower()
                    length=response.headers.get("Content-Length")
                    declared=int(length) if length and length.isdigit() else None
                    if content_type and "image/jpeg" not in content_type:
                        raise ValueError(f"camera returned unexpected content type {content_type[:80]}")
                    if declared is not None and not 4<=declared<=4_000_000:
                        raise ValueError(f"camera returned invalid JPEG length {declared}")
                    jpeg=response.read(4_000_001)
                if len(jpeg)>4_000_000:
                    raise ValueError("camera archive JPEG exceeds the 4 MB limit")
                if declared is not None and len(jpeg)!=declared:
                    raise ValueError(f"incomplete JPEG: expected {declared} bytes, received {len(jpeg)}")
                if len(jpeg)<4 or jpeg[:2]!=b"\xff\xd8" or jpeg[-2:]!=b"\xff\xd9":
                    raise ValueError("camera archive returned incomplete or invalid JPEG markers")
                return self.send(jpeg,ctype='image/jpeg')
            except Exception as exc: return self.send({"error":f"archive image unavailable: {exc}"},502)
        if self.path in ('./api/history','/api/history'):
            return self.send(SERVICE.history_rows())
        if parsed.path in ('./api/chart','/api/chart'):
            args=parse_qs(parsed.query)
            try:
                result=SERVICE.chart_buckets(args.get('period',['day'])[0],args.get('selected',[None])[0])
                return self.send(result)
            except ValueError as exc:
                return self.send({"error":str(exc)},400)
        self.send({"error":"not found"},404)
    def do_POST(self):
        try:
            n=int(self.headers.get('Content-Length','0'))
            if n<0 or n>6_000_000: return self.send({"error":"request body exceeds 6 MB limit"},413)
            body=json.loads(self.rfile.read(n) or b'{}')
            if not isinstance(body,dict): return self.send({"error":"request body must be a JSON object"},400)
        except (ValueError,TypeError,json.JSONDecodeError): return self.send({"error":"request body is invalid JSON"},400)
        path=urlsplit(self.path).path
        if self.path in ('./api/capture','/api/capture'): data,code=SERVICE.capture(); return self.send(data,code)
        if self.path in ('./api/sample','/api/sample'): data,code=SERVICE.capture_sample(); return self.send(data,code)
        if self.path in ('./api/correct','/api/correct'): data,code=SERVICE.correct(body.get('value_liters',body.get('value')),body); return self.send(data,code)
        if self.path in ('./api/recording','/api/recording'):
            data,code=SERVICE.set_recording_enabled(body); return self.send(data,code)
        if self.path in ('./api/options','/api/options'):
            result=SERVICE.update_options(body)
            return self.send(result[0],result[1]) if isinstance(result,tuple) else self.send(result)
        if self.path in ('./api/tariff','/api/tariff'):
            data,code=SERVICE.update_tariff(body); return self.send(data,code)
        if self.path in ('./api/camera/settings','/api/camera/settings'):
            data,code=SERVICE.set_camera_settings(body); return self.send(data,code)
        if self.path in ('./api/sd/format','/api/sd/format'):
            data,code=SERVICE.format_sd_card(body.get('confirmation')); return self.send(data,code)
        if self.path in ('./api/sd/fifo-test','/api/sd/fifo-test'):
            data,code=SERVICE.test_sd_fifo(body.get('confirmation')); return self.send(data,code)
        if self.path in ('./api/calibrate','/api/calibrate','./api/calibration/test','/api/calibration/test'):
            data,code=SERVICE.calibration_test(); return self.send(data,code)
        self.send({"error":"not found"},404)

if __name__=='__main__':
    handler=RotatingFileHandler(DATA/"water_meter.log",maxBytes=1_000_000,backupCount=1,encoding='utf-8')
    logging.basicConfig(level=logging.INFO,format='%(asctime)s %(levelname)s %(message)s',handlers=[logging.StreamHandler(),handler])
    SERVICE=MeterService()
    ThreadingHTTPServer(('0.0.0.0',8099),Handler).serve_forever()
