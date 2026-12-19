"""LCD surround localization and perspective rectification only.

No digit segmentation or character decoding is used by this module.
"""
from __future__ import annotations
from typing import Optional
import cv2
import numpy as np

cv2.setNumThreads(1)


def _order_quad(points: np.ndarray) -> np.ndarray:
    pts = points.astype("float32")
    center=pts.mean(axis=0)
    pts=pts[np.argsort(np.arctan2(pts[:,1]-center[1],pts[:,0]-center[0]))]
    # Give the perspective warp a stable top-left origin. Starting at whichever
    # long edge happened to be first in a contour rotates some valid panels by
    # 180 degrees even when the camera JPEG itself is upright.
    sums=pts.sum(axis=1)
    differences=np.diff(pts,axis=1).reshape(-1)
    return np.array([pts[np.argmin(sums)],pts[np.argmin(differences)],
                     pts[np.argmax(sums)],pts[np.argmax(differences)]],dtype="float32")

def _plausible_surround(points: np.ndarray, width: int, height: int) -> bool:
    """Reject small labels/barcodes before they can replace the LCD surround."""
    q=np.asarray(points,dtype=np.float32).reshape(-1,2)
    if q.shape!=(4,2) or not np.isfinite(q).all(): return False
    span=np.ptp(q,axis=0)
    if (q[:,0].min() < -width*.04 or q[:,0].max() > width*1.04 or
            q[:,1].min() < -height*.04 or q[:,1].max() > height*1.04):
        return False
    # A rotated camera frame swaps the expected horizontal/vertical spans.
    # Small synthetic/test crops and distant but valid panels can occupy less
    # than a third of frame height; reject labels by requiring a substantial
    # major span plus a minimum short span, irrespective of frame orientation.
    return bool(max(span)>=max(width,height)*.35 and min(span)>=min(width,height)*.16)

def _multical21_text_orientation(panel: np.ndarray) -> tuple[Optional[int], float]:
    """Use the fixed MULTICAL label band to resolve the panel's 180° ambiguity.

    The label is printed below the LCD. Segment-count scoring alone can prefer
    an upside-down crop because the text and a partial digit row resemble
    seven-segment patterns. Return None when the fixed text edge evidence is
    too weak to orient the panel safely.
    """
    if panel is None or panel.size == 0:
        return None, 0.0
    gray = cv2.cvtColor(panel, cv2.COLOR_BGR2GRAY) if panel.ndim == 3 else panel
    h, w = gray.shape[:2]
    if h < 80 or w < 160:
        return None, 0.0
    edges = cv2.Canny(cv2.GaussianBlur(gray, (3, 3), 0), 30, 100)
    x0, x1 = int(w * .04), int(w * .96)
    top = float(np.mean(edges[int(h * .02):int(h * .16), x0:x1] > 0))
    bottom = float(np.mean(edges[int(h * .78):int(h * .98), x0:x1] > 0))
    score = bottom - top
    if abs(score) < .006:
        return None, score
    return (0 if score > 0 else 180), score

def _find_quad(image: np.ndarray) -> Optional[np.ndarray]:
    h, w = image.shape[:2]
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    gray=cv2.createCLAHE(clipLimit=3.0,tileGridSize=(8,8)).apply(gray)
    blur = cv2.GaussianBlur(gray, (5,5), 0)
    edges = cv2.Canny(blur, 10, 70)
    # Close small gaps in the bezel so all four corners can be detected.
    edges = cv2.morphologyEx(edges, cv2.MORPH_CLOSE, np.ones((3,3),np.uint8))
    contours = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)[-2]
    candidates=[]
    rotated_rectangles=[]
    for cnt in contours:
        area=cv2.contourArea(cnt)
        if area < (h*w)*0.004 or area > (h*w)*0.92: continue
        rect=cv2.minAreaRect(cnt)
        rw,rh=rect[1]
        if min(rw,rh)<1 or max(rw,rh)/min(rw,rh)<1.25: continue
        fill=area/(rw*rh)
        if fill>=0.015:
            # Glare and blur can turn the LCD bezel into a rounded or 5+ point
            # contour. Rank by the fitted panel area; the LCD spans more of the
            # frame than isolated text, barcodes, or other narrow markings.
            rotated_rectangles.append((rw*rh,cv2.boxPoints(rect),fill))
        peri=cv2.arcLength(cnt,True)
        approx=cv2.approxPolyDP(cnt,0.025*peri,True)
        if len(approx)==4 and cv2.isContourConvex(approx):
            candidates.append((area,approx.reshape(4,2)))
    # On a meter, the LCD surround often has glare or interrupted edges, so
    # approxPolyDP produces false rectangles from the narrow status window.
    # Prefer the largest plausible landscape panel before considering those
    # smaller closed contours. The circular meter face is rejected by aspect.
    panel=[(area,box,fill) for area,box,fill in rotated_rectangles
           if max(w,h)>=640 and min(w,h)>=480 and (h*w*.04)<=area<=(h*w*.55)
           and 1.25<=max(cv2.minAreaRect(box)[1])/max(1,min(cv2.minAreaRect(box)[1]))<=2.65
           and _plausible_surround(box,w,h)]
    if panel:
        # A large incomplete meter-face edge can enclose several times the LCD
        # area. Prefer a well-supported rectangular contour over sheer size;
        # this avoids choosing the outer face/edge as the LCD surround after
        # camera rotation or glare interrupts the bezel.
        return max(panel,key=lambda x:x[0]*x[2])[1].astype("float32")
    if not candidates:
        # Never fall back to an arbitrary small sticker/barcode. Only allow a
        # panel-sized rectangle; otherwise report a miss for full reacquisition.
        plausible=[item for item in rotated_rectangles if _plausible_surround(item[1],w,h)]
        if not plausible: return None
        return max(plausible,key=lambda x:x[0]*x[2])[1].astype("float32")
    return max(candidates,key=lambda x:x[0])[1].astype("float32")

def _locate_display_once(image: np.ndarray, manual_roi: Optional[list[int]] = None,
                         perspective_correct: bool=True, calibration: Optional[dict]=None
                         ) -> Optional[tuple[np.ndarray, tuple[int,int,int,int], np.ndarray]]:
    """Find and rectify a display anywhere in the frame; a cached quad is only a search hint."""
    h, w = image.shape[:2]
    # A successful two-marker registration returns the frame to the saved
    # reference coordinates. Reuse its trusted quad directly for the normal
    # fast path; no whole-frame contour scan is needed.
    if calibration and calibration.get("reference_aligned") and calibration.get("shape")==[h,w] and calibration.get("quad_norm"):
        # Older calibrations stored cv2.boxPoints' arbitrary corner order.
        # Reorder it here before mapping to the canonical landscape rectangle.
        # This also migrates those calibrations in memory without discarding
        # their fixed reference patches.
        q=_order_quad(np.asarray(calibration["quad_norm"],dtype="float32")*np.array([w,h],dtype="float32"))
        if not _plausible_surround(q,w,h):
            calibration=None
        else:
            tl,tr,br,bl=q
            outw=max(40,int(max(np.linalg.norm(br-bl),np.linalg.norm(tr-tl))))
            outh=max(20,int(max(np.linalg.norm(tr-br),np.linalg.norm(tl-bl))))
            if outw < outh:
                q=np.array([q[1],q[2],q[3],q[0]],dtype="float32")
                outw,outh=outh,outw
            dst=np.array([[0,0],[outw-1,0],[outw-1,outh-1],[0,outh-1]],dtype="float32")
            warped=cv2.warpPerspective(image,cv2.getPerspectiveTransform(q,dst),(outw,outh)) if perspective_correct else image
            x=max(0,int(q[:,0].min())); y=max(0,int(q[:,1].min()))
            roi=(x,y,min(w-x,max(1,int(q[:,0].max()-x))),min(h-y,max(1,int(q[:,1].max()-y))))
            return warped,roi,q
    if manual_roi and len(manual_roi) == 4:
        x,y,rw,rh = map(int, manual_roi)
        if rw > 10 and rh > 10 and x >= 0 and y >= 0 and x+rw <= w and y+rh <= h:
            quad=np.array([[x,y],[x+rw,y],[x+rw,y+rh],[x,y+rh]],dtype="float32")
            return image[y:y+rh, x:x+rw].copy(), (x,y,rw,rh), quad

    quad=None
    # Search near the previous normalized corners first, then always retry the full frame.
    if calibration and calibration.get("shape") == [h,w] and calibration.get("quad_norm"):
        old=np.asarray(calibration["quad_norm"],dtype="float32") * np.array([w,h],dtype="float32")
        x0,y0=np.min(old,axis=0); x1,y1=np.max(old,axis=0)
        padx=max(12,int((x1-x0)*.55)); pady=max(12,int((y1-y0)*.55))
        lx0=max(0,int(x0-padx)); ly0=max(0,int(y0-pady))
        lx1=min(w,int(x1+padx)); ly1=min(h,int(y1+pady))
        if lx1-lx0>20 and ly1-ly0>20:
            local=_find_quad(image[ly0:ly1,lx0:lx1])
            if local is not None:
                local[:,0]+=lx0; local[:,1]+=ly0
                # A stale/local search can land on printed text or a barcode.
                # Treat those as a miss and continue with the full-frame search.
                if _plausible_surround(local,w,h): quad=local
    if quad is None:
        quad=_find_quad(image)
    if quad is None or not _plausible_surround(quad,w,h):
        return None
    q=_order_quad(quad)
    tl,tr,br,bl=q
    outw=max(40,int(max(np.linalg.norm(br-bl),np.linalg.norm(tr-tl))))
    outh=max(20,int(max(np.linalg.norm(tr-br),np.linalg.norm(tl-bl))))
    if outw < outh:
        q=np.array([q[1],q[2],q[3],q[0]],dtype="float32")
        outw,outh=outh,outw
    dst=np.array([[0,0],[outw-1,0],[outw-1,outh-1],[0,outh-1]],dtype="float32")
    if perspective_correct:
        warped=cv2.warpPerspective(image,cv2.getPerspectiveTransform(q,dst),(outw,outh))
    else:
        x0,y0=quad[:,0].min(),quad[:,1].min(); x1,y1=quad[:,0].max(),quad[:,1].max()
        warped=image[max(0,int(y0)):min(h,int(y1)),max(0,int(x0)):min(w,int(x1))].copy()
    x=max(0,int(quad[:,0].min())); y=max(0,int(quad[:,1].min()))
    roi=(x,y,min(w-x,max(1,int(quad[:,0].max()-x))),min(h-y,max(1,int(quad[:,1].max()-y))))
    # Store the same canonical TL, TR, BR, BL order used by the fast path.
    return warped,roi,q


def locate_display(image: np.ndarray, manual_roi: Optional[list[int]] = None,
                   perspective_correct: bool=True, calibration: Optional[dict]=None):
    """Fast saved-geometry/full-frame path; no OCR or glyph segmentation."""
    return _locate_display_once(image,manual_roi,perspective_correct,calibration)


def locate_display_rotated(image: np.ndarray, angles=None):
    """Try full-frame reacquisition at 15-degree steps after the normal path fails.

    The corrected panel comes from the rotated search frame. Corners are
    mapped back to the untouched camera JPEG so a saved reference remains
    valid on the next capture.
    """
    h,w=image.shape[:2]
    order=list(angles) if angles is not None else [x for delta in range(15,181,15) for x in (360-delta,delta)]
    center=(w/2.0,h/2.0)
    for angle in order:
        matrix=cv2.getRotationMatrix2D(center,float(angle),1.0)
        rotated=cv2.warpAffine(image,matrix,(w,h),flags=cv2.INTER_LINEAR,borderMode=cv2.BORDER_REPLICATE)
        found=_locate_display_once(rotated,perspective_correct=True,calibration=None)
        if found is None:
            continue
        panel,_,corners=found
        inverse=cv2.invertAffineTransform(matrix)
        original_corners=cv2.transform(np.asarray(corners,dtype=np.float32).reshape(-1,1,2),inverse).reshape(-1,2)
        x0=max(0,int(np.floor(original_corners[:,0].min()))); y0=max(0,int(np.floor(original_corners[:,1].min())))
        x1=min(w,int(np.ceil(original_corners[:,0].max()))); y1=min(h,int(np.ceil(original_corners[:,1].max())))
        if x1<=x0 or y1<=y0:
            continue
        yield panel,(x0,y0,x1-x0,y1-y0),original_corners,rotated,int(angle)
