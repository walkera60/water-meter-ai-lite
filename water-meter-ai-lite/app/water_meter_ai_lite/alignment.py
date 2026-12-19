"""Small, RAM-friendly two-marker image registration for meter samples."""
from __future__ import annotations

import base64

import cv2
import numpy as np

cv2.setNumThreads(1)

PATCH = 64


def _orb():
    return cv2.ORB_create(nfeatures=1200, scaleFactor=1.2, nlevels=6,
                          edgeThreshold=5, patchSize=15, fastThreshold=2)


def make_calibration(image, reading):
    """Store two small static crops outside the LCD and the display geometry."""
    if reading.corners is None or reading.roi is None:
        return None, "LCD corners unavailable"
    h, w = image.shape[:2]
    x, y, rw, rh = map(int, reading.roi)
    if w < 640 or h < 480 or rw < w * .50 or rh < h * .30:
        return None, "candidate is too small to calibrate"
    # These two areas bracket the display: a fixed high-contrast meter-face
    # mark at left and the printed scale at right. Search small bands so the
    # selected 64px crops exclude the changing LCD digits.
    py = min(h - PATCH, max(0, y + int(rh * .27)))
    left_x = max(0, x - PATCH - int(rw * .23))
    right_x = min(w - PATCH, x + rw + int(rw * .10))
    boxes = [(left_x, py, PATCH, PATCH), (right_x, py, PATCH, PATCH)]
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    detector = _orb()
    refs = []
    for label, (px, yy, pw, ph) in zip(("left", "right"), boxes):
        patch = gray[yy:yy + ph, px:px + pw]
        keypoints, descriptors = detector.detectAndCompute(patch, None)
        if descriptors is None or len(keypoints) < 8:
            return None, f"{label} reference area has too few stable features"
        ok, encoded = cv2.imencode(".png", patch)
        if not ok:
            return None, f"{label} reference crop could not be encoded"
        refs.append({"name": label, "xywh": [px, yy, pw, ph],
                     "features": len(keypoints),
                     "png": base64.b64encode(encoded.tobytes()).decode("ascii")})
    if abs((boxes[1][0] + PATCH / 2) - (boxes[0][0] + PATCH / 2)) < w * .55:
        return None, "reference areas are not far enough apart"
    corners = np.asarray(reading.corners, dtype=np.float32)
    return {"shape": [h, w], "quad_norm": (corners / np.array([w, h], dtype=np.float32)).tolist(),
            "roi": list(reading.roi), "rotation": reading.rotation,
            "decimal_places": 3, "reference_patches": refs,
            "updated": None, "source": "two fixed meter-face references"}, None


def align_to_reference(image, calibration):
    """Map a new frame to the saved reference frame using two separated patches."""
    refs = calibration.get("reference_patches") if calibration else None
    if not refs or len(refs) != 2 or calibration.get("shape") != list(image.shape[:2]):
        return None, {"used": False, "reason": "two reference areas unavailable"}
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY) if image.ndim == 3 else image
    detector = _orb()
    query_keypoints, query_descriptors = detector.detectAndCompute(gray, None)
    if query_descriptors is None:
        return None, {"used": False, "reason": "no features in current frame"}
    matcher = cv2.BFMatcher(cv2.NORM_HAMMING)
    source_points, target_points, labels = [], [], []
    per_marker = []
    for ref in refs:
        patch_bytes = base64.b64decode(ref["png"])
        patch = cv2.imdecode(np.frombuffer(patch_bytes, dtype=np.uint8), cv2.IMREAD_GRAYSCALE)
        if patch is None:
            return None, {"used": False, "reason": "saved reference crop is invalid"}
        ref_keypoints, ref_descriptors = detector.detectAndCompute(patch, None)
        if ref_descriptors is None:
            per_marker.append(0)
            continue
        pairs = matcher.knnMatch(ref_descriptors, query_descriptors, k=2)
        good = [a for pair in pairs if len(pair) == 2 for a, b in [pair]
                if a.distance < .78 * b.distance and a.distance <= 72]
        per_marker.append(len(good))
        rx, ry = ref["xywh"][:2]
        for match in good:
            source_points.append(query_keypoints[match.trainIdx].pt)
            local = ref_keypoints[match.queryIdx].pt
            target_points.append((local[0] + rx, local[1] + ry))
            labels.append(ref["name"])
    if min(per_marker, default=0) < 3 or len(source_points) < 8:
        return None, {"used": False, "reason": "both fixed references were not matched",
                      "matches_per_reference": per_marker}
    source = np.asarray(source_points, dtype=np.float32)
    target = np.asarray(target_points, dtype=np.float32)
    matrix, mask = cv2.findHomography(source, target, cv2.RANSAC, 3.5)
    if matrix is None or mask is None or not np.isfinite(matrix).all():
        return None, {"used": False, "reason": "reference homography could not be estimated",
                      "matches_per_reference": per_marker}
    inlier = mask.ravel().astype(bool)
    inliers_by_marker = [sum(bool(inlier[i]) and labels[i] == ref["name"] for i in range(len(labels)))
                         for ref in refs]
    count = int(inlier.sum())
    if count < 7 or min(inliers_by_marker, default=0) < 2 or count / len(labels) < .35:
        return None, {"used": False, "reason": "reference match is ambiguous",
                      "matches_per_reference": per_marker, "inliers": count}
    h, w = gray.shape[:2]
    aligned = cv2.warpPerspective(image, matrix, (w, h), flags=cv2.INTER_LINEAR,
                                  borderMode=cv2.BORDER_REPLICATE)
    inverse = np.linalg.inv(matrix)
    marker_polygons = []
    for ref in refs:
        x, y, pw, ph = ref["xywh"]
        poly = np.float32([[[x, y], [x + pw, y], [x + pw, y + ph], [x, y + ph]]])
        marker_polygons.append(cv2.perspectiveTransform(poly, inverse)[0].tolist())
    return aligned, {"used": True, "reason": "two-reference perspective correction",
                     "matches_per_reference": per_marker, "inliers": count,
                     "inliers_per_reference": inliers_by_marker,
                     "matrix": matrix.tolist(), "marker_polygons": marker_polygons}
