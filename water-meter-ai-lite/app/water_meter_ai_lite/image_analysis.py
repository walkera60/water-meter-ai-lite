"""Frame localization and PP-OCRv5 sequence recognition worker.

The active read path localizes one LCD surround and recognizes its two text
bands (five large digits, then three small digits). It does not run segment
decoding, per-glyph detection, or legacy CNN inference.
"""
from __future__ import annotations

import base64
import json
import struct
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import cv2
import numpy as np

from .display_locator import locate_display, locate_display_rotated, _multical21_text_orientation
from .alignment import align_to_reference, make_calibration

cv2.setNumThreads(1)


def _b64_jpeg(frame, quality=82):
    if frame is None or frame.size == 0:
        return None
    ok, encoded = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, quality])
    return base64.b64encode(encoded.tobytes()).decode("ascii") if ok else None


def _resources():
    out={"cpu_seconds":round(time.process_time(),4)}
    try:
        with open("/proc/self/status",encoding="ascii") as status:
            for line in status:
                if line.startswith(("VmRSS:","VmHWM:")):
                    key,value=line.split(":",1)
                    out[key]=round(int(value.strip().split()[0])/1024,2)
    except (OSError,ValueError,IndexError):
        out.update({"VmRSS":None,"VmHWM":None})
    return {"rss_mb":out.pop("VmRSS",None),"peak_rss_mb":out.pop("VmHWM",None),**out}


def _rotate_panel(panel, angle):
    if angle % 360 == 0:
        return panel
    if angle % 360 == 180:
        return cv2.rotate(panel,cv2.ROTATE_180)
    return cv2.rotate(panel,{90:cv2.ROTATE_90_CLOCKWISE,270:cv2.ROTATE_90_COUNTERCLOCKWISE}[angle%360])


def _sequence_regions(panel):
    """Use only the two stable group bands; keep the two size classes separate."""
    from .sequence_ocr import LARGE_SEQUENCE_BAND, SMALL_SEQUENCE_BAND
    h,w=panel.shape[:2]
    screen=panel[:max(1,int(h*.76)),:]
    def crop(band,padding=3):
        x,y,bw,bh=band
        x0=max(0,int(x*w)-padding); y0=max(0,int(y*h)-padding)
        x1=min(w,int((x+bw)*w)+padding); y1=min(screen.shape[0],int((y+bh)*h)+padding)
        return screen[y0:y1,x0:x1]
    return screen,crop(LARGE_SEQUENCE_BAND),crop(SMALL_SEQUENCE_BAND)


def _analyze_orientation(panel, orientation, model):
    oriented=_rotate_panel(panel,orientation)
    screen,large,small=_sequence_regions(oriented)
    # Preview always shows unmodified LCD pixels. Adaptive variants are local
    # temporary inputs; no result from another variant becomes independent proof.
    result=model.recognize_display_adaptive(screen)
    return oriented,screen,large,small,result


def analyze(raw: bytes, calibration: dict | None=None, ai_enabled: bool=False) -> dict:
    image=cv2.imdecode(np.frombuffer(raw,dtype=np.uint8),cv2.IMREAD_COLOR)
    if image is None:
        raise ValueError("camera returned an undecodable JPEG")
    height,width=image.shape[:2]
    gray=cv2.cvtColor(image,cv2.COLOR_BGR2GRAY)
    quality={"brightness":round(float(np.mean(gray)),1),
             "highlights":round(float(np.count_nonzero(gray>=248)/gray.size),4),
             "sharpness":round(float(cv2.Laplacian(gray,cv2.CV_64F).var()),1),
             "p98":round(float(np.percentile(gray,98)),1),
             "clipped_ratio":round(float(np.count_nonzero(gray>=250)/gray.size),5),
             "scope":"full_frame"}
    aligned,alignment=align_to_reference(image,calibration) if calibration else (None,{"used":False,"reason":"no saved references"})
    working=aligned if aligned is not None else image
    hint={**calibration,"reference_aligned":True} if aligned is not None else calibration
    located=locate_display(working,calibration=hint)
    rotation_candidates=iter(locate_display_rotated(image))
    rotation_scan_angle=None
    recovered=False
    if located is None and aligned is not None:
        located=locate_display(image,calibration=calibration)
        aligned=None; recovered=located is not None
        alignment={**alignment,"used":False,"recovered":recovered,"reason":"reference aligned frame failed LCD localization; searched original frame"}
    if located is None and calibration:
        located=locate_display(image,calibration=None)
        recovered=located is not None
        alignment={**alignment,"used":False,"recovered":recovered,"fallback":"full-frame-search"}
    frame_h,frame_w=image.shape[:2]
    def candidate_size_ok(item):
        if item is None:return False
        candidate_panel,candidate_roi,_=item
        if max(frame_w,frame_h)<640 or min(frame_w,frame_h)<480:return True
        pw,ph=candidate_panel.shape[1],candidate_panel.shape[0]
        return (max(candidate_roi[2],candidate_roi[3])>=max(frame_w,frame_h)*.50 and
                min(candidate_roi[2],candidate_roi[3])>=min(frame_w,frame_h)*.30 and
                max(pw,ph)<=max(frame_w,frame_h)*.85)
    if not candidate_size_ok(located):
        located=None
        for panel_rot,roi_rot,corners_rot,_rotated,scan_angle in rotation_candidates:
            if candidate_size_ok((panel_rot,roi_rot,corners_rot)):
                located=(panel_rot,roi_rot,corners_rot);rotation_scan_angle=scan_angle
                alignment={**alignment,"used":False,"fallback":"full-frame-15-degree-search","rotation_correction":scan_angle}
                recovered=True;break
    if located is None:
        return {"resolution":f"{width}x{height}","quality":quality,
                "diagnostic":{"found":False,"digits":None,"confidence":0,"rotation":0,"roi":None,"corners":None,"error":"LCD-omramningen blev ikke fundet","localization":{"quality_passes":0,"confidence":0},"orientation":{}},
                "alignment":alignment,"calibration":None,"calibration_error":"LCD not found",
                "ai_diagnostics":{"status":"afventer LCD-lokalisering"},
                "display_jpeg":None,"recognized_jpeg":None,"large_roi_jpeg":None,
                "fraction_roi_jpeg":None,"reference_jpeg":_b64_jpeg(image)}
    panel,roi,corners=located
    text_angle,text_score=_multical21_text_orientation(panel)
    orientation_candidates=[text_angle,180-int(text_angle)] if text_angle is not None else [0,180]
    ai={"model":"PP-OCRv5 English mobile_rec ONNX","status":"PP-OCRv5 sekvensgenkendelse"}
    display=screen=large=small=None
    try:
        from .sequence_ocr import SequenceOCR
        model_path=Path(__file__).resolve().parents[1]/"training"/"models"/"en_PP-OCRv5_mobile_rec.onnx"
        model=SequenceOCR(model_path,threads=1)
        attempts=[]
        for angle in orientation_candidates:
            candidate=_analyze_orientation(panel,int(angle or 0),model)
            oriented_i,screen_i,large_i,small_i,result_i=candidate
            attempts.append((int(angle or 0),oriented_i,screen_i,large_i,small_i,result_i))
            if result_i.get("shape_ok"):
                break
        # If both reading directions fail on the first localized panel, search
        # the full image in 15-degree increments. A candidate is accepted only
        # after PP-OCR forms both required sequences; geometry alone cannot
        # replace the last valid calibration.
        if not any(item[-1].get("shape_ok") for item in attempts):
            for panel_rot,roi_rot,corners_rot,_rotated,scan_angle in rotation_candidates:
                if not candidate_size_ok((panel_rot,roi_rot,corners_rot)):
                    continue
                fixed_angle,_score=_multical21_text_orientation(panel_rot)
                fallback_angles=[fixed_angle,180-int(fixed_angle)] if fixed_angle is not None else [0,180]
                fallback_result=None
                for fallback_angle in fallback_angles:
                    candidate=_analyze_orientation(panel_rot,int(fallback_angle or 0),model)
                    oriented_i,screen_i,large_i,small_i,result_i=candidate
                    attempts.append((int(fallback_angle or 0),oriented_i,screen_i,large_i,small_i,result_i))
                    if result_i.get("shape_ok"):
                        fallback_result=(oriented_i,screen_i,large_i,small_i,result_i)
                        break
                if fallback_result is not None:
                    panel,roi,corners=panel_rot,roi_rot,corners_rot
                    rotation_scan_angle=scan_angle
                    text_angle=fixed_angle
                    alignment={**alignment,"used":False,"fallback":"full-frame-15-degree-search",
                               "rotation_correction":scan_angle,"recovered":True}
                    recovered=True
                    break
        valid=[x for x in attempts if x[-1].get("shape_ok")]
        chosen=max(valid or attempts,key=lambda x:(float(x[-1].get("confidence") or 0),-x[0]))
        angle,display,screen,large,small,result=chosen
        candidate=result.get("candidate")
        ai.update({"mode":"two contiguous text bands: 5 large + 3 small",
                   "candidate":candidate,"raw_candidate":result.get("raw_candidate"),
                   "shape_ok":bool(result.get("shape_ok")),
                   "confidence":round(float(result.get("confidence") or 0),4),
                   "confidence_is_calibrated":False,"uncertain":bool(result.get("uncertain")),
                   "recapture_recommended":bool(result.get("recapture_recommended")),
                   "attempts":result.get("attempts",[]),"adaptive_elapsed_ms":result.get("adaptive_elapsed_ms"),
                   "large":result.get("large"),"small":result.get("small"),
                   "orientation_degrees":angle,"orientation_source":"fixed LCD surround text" if text_angle is not None else "sequence shape and confidence",
                   "orientation_candidates_tested":[x[0] for x in attempts],
                   "inference_ms":round(float(result.get("adaptive_elapsed_ms",0)),2),
                   "affects_meter_or_history":False})
        if not result.get("shape_ok"):
            ai["status"]="afvist: PP-OCR fandt ikke præcis 5+3 cifre"
    except Exception as exc:
        angle=int(text_angle or 0); display=_rotate_panel(panel,angle)
        screen,large,small=_sequence_regions(display)
        ai.update(status="PP-OCR utilgængelig",error=str(exc)[:180],affects_meter_or_history=False)
    # Store calibration only after the actual model returned the required 5+3
    # sequence, with a non-ambiguous orientation and two static references.
    calibration_candidate=None; calibration_error=None
    if ai.get("candidate") and ai.get("shape_ok"):
        pseudo=SimpleNamespace(corners=corners,roi=roi,rotation=float(ai.get("orientation_degrees",text_angle) or 0))
        calibration_candidate,calibration_error=make_calibration(image,pseudo)
    overlay=display.copy() if display is not None else panel.copy()
    from .sequence_ocr import LARGE_SEQUENCE_BAND,SMALL_SEQUENCE_BAND
    for label,band,color in (("5 STORE",LARGE_SEQUENCE_BAND,(0,220,0)),("3 SMÅ",SMALL_SEQUENCE_BAND,(0,180,255))):
        h,w=overlay.shape[:2]; x,y,bw,bh=band
        p1=(int(x*w),int(y*h)); p2=(int((x+bw)*w),int((y+bh)*h))
        cv2.rectangle(overlay,p1,p2,color,2); cv2.putText(overlay,label,(p1[0],max(14,p1[1]-3)),cv2.FONT_HERSHEY_SIMPLEX,.45,color,1,cv2.LINE_AA)
    reference_overlay=image.copy()
    polygons=alignment.get("marker_polygons") if alignment.get("used") else None
    if polygons:
        for polygon in polygons:
            cv2.polylines(reference_overlay,[np.asarray(polygon,dtype=np.int32).reshape(-1,1,2)],True,(0,255,255),2,cv2.LINE_AA)
    if calibration_candidate:
        for ref in calibration_candidate.get("reference_patches",[]):
            x,y,pw,ph=ref["xywh"]; cv2.rectangle(reference_overlay,(x,y),(x+pw,y+ph),(0,255,255),2)
    quality.update({"display_brightness":round(float(np.mean(cv2.cvtColor(display,cv2.COLOR_BGR2GRAY) if display.ndim==3 else display)),1) if display is not None else None})
    candidate_text=str(ai.get("candidate") or "")
    display_text=(candidate_text[:5]+"."+candidate_text[5:]) if len(candidate_text)==8 and candidate_text.isdigit() else None
    diagnostic={"found":display is not None,"digits":display_text,"confidence":ai.get("confidence",0),
                "digit_confidences":[],"rotation":float(ai.get("orientation_degrees",0) or 0),
                "roi":list(roi),"corners":corners.tolist(),
                "error":None if ai.get("candidate") else ai.get("status"),
                "sequence_regions":{"large":True,"small":True},"localization":{"status":"LCD-sekvensområder fundet" if display is not None else "ikke fundet","confidence":1.0 if display is not None else 0.0,"quality_passes":2 if display is not None else 0},
                "orientation":{"fixed_text_angle":text_angle,"fixed_text_score":round(float(text_score),4),"sequence_angle":ai.get("orientation_degrees")}}
    return {"resolution":f"{width}x{height}","quality":quality,"diagnostic":diagnostic,
            "alignment":{**alignment,"recovered":recovered},"calibration":calibration_candidate,
            "calibration_error":calibration_error,"ai_diagnostics":{"sequence_ocr":ai,"status":ai.get("status")},
            "display_jpeg":_b64_jpeg(display),"recognized_jpeg":_b64_jpeg(overlay),
            "large_roi_jpeg":_b64_jpeg(large),"fraction_roi_jpeg":_b64_jpeg(small),
            "reference_jpeg":_b64_jpeg(reference_overlay,78),
            "worker_resources":_resources() if ai_enabled else None}


def main():
    try:
        header=sys.stdin.buffer.read(4)
        if len(header)!=4: raise ValueError("missing image analysis header")
        size=struct.unpack("!I",header)[0]
        if size>1_000_000: raise ValueError("analysis metadata exceeds size limit")
        metadata=json.loads(sys.stdin.buffer.read(size) or b"{}")
        raw=sys.stdin.buffer.read(4_000_000)
        output=analyze(raw,metadata.get("calibration"),bool(metadata.get("ai_enabled",False)))
        sys.stdout.write(json.dumps(output,separators=(",",":")))
    except Exception as exc:
        sys.stdout.write(json.dumps({"error":str(exc)[:240]},separators=(",",":")))
        sys.exit(1)


if __name__=="__main__":
    main()
