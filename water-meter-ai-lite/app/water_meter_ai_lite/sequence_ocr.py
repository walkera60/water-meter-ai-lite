"""Read the 5+3 LCD text as two sequences with a pretrained ONNX CRNN/CTC model.

This module is diagnostic-only until an independent live validation clears the
production gates. It uses the official PP-OCRv5 English mobile recognizer and
the meter's calibrated relative large/small display regions, not eight
individually detected character boxes.
"""
from __future__ import annotations

import time
from pathlib import Path

import cv2
import numpy as np


# Two contiguous sequence bands on the perspective-corrected LCD surround.
# These rectangles deliberately describe only the five-digit and three-digit
# groups; inference does not depend on eight individually detected glyphs.
LARGE_SEQUENCE_BAND = (0.049, 0.102, 0.687, 0.531)
SMALL_SEQUENCE_BAND = (0.738, 0.109, 0.223, 0.279)


class SequenceOCR:
    INPUT_HEIGHT = 48
    INPUT_WIDTH = 320
    MAX_IGNORED_SYMBOL_CONFIDENCE = 0.50
    # PP-OCRv5 English dictionary: digits 0-9 followed by letters and
    # punctuation. Preserve known punctuation in raw_text; dots, commas and
    # colons may be ignored only when the group still has its exact digit count.
    CHAR_BY_CLASS = {i + 1: str(i) for i in range(10)}
    CHAR_BY_CLASS.update({76: ".", 74: ",", 78: ":"})

    def __init__(self, model_path: str | Path, threads: int = 1):
        import onnxruntime as ort

        options = ort.SessionOptions()
        options.intra_op_num_threads = max(1, int(threads))
        options.inter_op_num_threads = 1
        options.execution_mode = ort.ExecutionMode.ORT_SEQUENTIAL
        options.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
        options.log_severity_level = 3
        self.session = ort.InferenceSession(str(model_path), sess_options=options,
                                            providers=["CPUExecutionProvider"])
        self.input_name = self.session.get_inputs()[0].name
        self.output_name = self.session.get_outputs()[0].name

    @classmethod
    def preprocess(cls, image: np.ndarray) -> np.ndarray:
        """PP-OCR text-line normalization, with aspect-preserving right padding."""
        if image is None or image.size == 0:
            raise ValueError("empty recognition image")
        if image.ndim == 2:
            image = cv2.cvtColor(image, cv2.COLOR_GRAY2BGR)
        h, w = image.shape[:2]
        scale = min(cls.INPUT_HEIGHT / max(1, h), cls.INPUT_WIDTH / max(1, w))
        nw = max(1, min(cls.INPUT_WIDTH, int(round(w * scale))))
        resized = cv2.resize(image, (nw, cls.INPUT_HEIGHT), interpolation=cv2.INTER_CUBIC if scale > 1 else cv2.INTER_AREA)
        value = resized.astype(np.float32) / 255.0
        value = (value - 0.5) / 0.5
        canvas = np.zeros((cls.INPUT_HEIGHT, cls.INPUT_WIDTH, 3), dtype=np.float32)
        canvas[:, :nw] = value
        return np.transpose(canvas, (2, 0, 1))[None]

    @classmethod
    def decode(cls, logits: np.ndarray) -> tuple[str, str, float, list[dict], list[dict]]:
        values = np.asarray(logits, dtype=np.float32)
        if values.ndim == 3:
            values = values[0]
        # Official PP-OCRv5 ONNX graphs return already-softmaxed CTC
        # probabilities. Accept logits too for compatible exported variants.
        sums = values.sum(axis=-1, keepdims=True)
        if values.min() >= 0 and np.allclose(sums, 1.0, atol=1e-3, rtol=1e-3):
            probabilities = values
        else:
            values = values - values.max(axis=-1, keepdims=True)
            probabilities = np.exp(values)
            probabilities /= np.maximum(probabilities.sum(axis=-1, keepdims=True), 1e-12)
        best = probabilities.argmax(axis=-1)
        scores = probabilities.max(axis=-1)
        output = []
        candidates = []
        previous = -1
        for index, confidence in zip(best.tolist(), scores.tolist()):
            if index != 0 and index != previous:
                char = cls.CHAR_BY_CLASS.get(index, "?")
                candidates.append({"class": int(index), "char": char, "confidence": float(confidence)})
                output.append(char)
            previous = index
        raw_text = "".join(output)
        text = "".join(char for char in output if char.isdigit())
        unknown = [x for x in candidates if x["char"] == "?"]
        confidence = float(np.mean([x["confidence"] for x in candidates])) if candidates else 0.0
        return text, raw_text, confidence, candidates, unknown

    def recognize(self, image: np.ndarray) -> dict:
        tensor = self.preprocess(image)
        started = time.perf_counter()
        raw = self.session.run([self.output_name], {self.input_name: tensor})[0]
        elapsed = (time.perf_counter() - started) * 1000
        text, raw_text, confidence, positions, unknown = self.decode(raw)
        return {"text": text, "raw_text": raw_text, "confidence": confidence, "positions": positions,
                "unknown_symbols": unknown, "elapsed_ms": elapsed}

    @staticmethod
    def _group(display: np.ndarray, band: tuple[float, float, float, float], padding: int = 3) -> np.ndarray:
        h, w = display.shape[:2]
        x, y, bw, bh = band
        x0 = max(0, int(x * w) - padding)
        y0 = max(0, int(y * h) - padding)
        x1 = min(w, int((x + bw) * w) + padding)
        y1 = min(h, int((y + bh) * h) + padding)
        return display[y0:y1, x0:x1]

    def recognize_display(self, corrected_display: np.ndarray, group_padding: int = 3) -> dict:
        """Recognize the two digit-size bands without localizing each glyph."""
        large_image = self._group(corrected_display, LARGE_SEQUENCE_BAND, group_padding)
        small_image = self._group(corrected_display, SMALL_SEQUENCE_BAND, group_padding)
        large = self.recognize(large_image)
        small = self.recognize(small_image)
        candidate = large["text"] + small["text"]
        unknown = large["unknown_symbols"] + small["unknown_symbols"]
        unknown_ok = all(x["confidence"] <= self.MAX_IGNORED_SYMBOL_CONFIDENCE for x in unknown)
        shape_ok = len(large["text"]) == 5 and len(small["text"]) == 3 and unknown_ok
        return {"candidate": candidate if shape_ok else None, "raw_candidate": candidate,
                "large": large, "small": small,
                "confidence": min(large["confidence"], small["confidence"]),
                "shape_ok": shape_ok, "ignored_symbol_count": len(unknown),
                "elapsed_ms": large["elapsed_ms"] + small["elapsed_ms"]}

    def recognize_display_adaptive(self, corrected_display: np.ndarray,
                                   threshold: float = .90) -> dict:
        """Use raw rectified pixels first; try bounded variants only if uncertain.

        Variant agreement is reported as diagnostic repeatability, never as
        independent evidence of correctness. A mismatch requests review or a
        fresh capture; it does not overwrite the baseline OCR result.
        """
        started=time.perf_counter()
        baseline=self.recognize_display(corrected_display)
        baseline_candidate=baseline.get("candidate")
        uncertain=(baseline_candidate is None or baseline.get("confidence",0)<threshold)
        attempts=[{"name":"raw","candidate":baseline_candidate,
                   "raw_candidate":baseline.get("raw_candidate"),
                   "confidence":baseline.get("confidence",0),
                   "elapsed_ms":baseline.get("elapsed_ms",0)}]
        if uncertain:
            gray=cv2.cvtColor(corrected_display,cv2.COLOR_BGR2GRAY) if corrected_display.ndim==3 else corrected_display
            variants=[("alternate_crop_padding",corrected_display,8)]
            illumination=cv2.GaussianBlur(gray,(0,0),max(3,min(gray.shape[:2])*.12))
            normalized=cv2.divide(gray,illumination,scale=128)
            clahe=cv2.createCLAHE(clipLimit=1.8,tileGridSize=(4,4)).apply(normalized)
            gamma_lut=np.array([round(((i/255.0)**.82)*255) for i in range(256)],dtype=np.uint8)
            enhanced=cv2.LUT(clahe,gamma_lut)
            # One combined light-normalized, contrast-enhanced, mildly scaled
            # fallback bounds worst-case sequence inference to three passes.
            enhanced=cv2.cvtColor(enhanced,cv2.COLOR_GRAY2BGR)
            enhanced=cv2.resize(enhanced,None,fx=1.15,fy=1.15,interpolation=cv2.INTER_CUBIC)
            variants.append(("normalized_clahe_gamma_scale_1_15",enhanced,3))
            for name,variant,padding in variants:
                result=self.recognize_display(variant,group_padding=padding)
                attempts.append({"name":name,"candidate":result.get("candidate"),
                                 "raw_candidate":result.get("raw_candidate"),
                                 "confidence":result.get("confidence",0),
                                 "elapsed_ms":result.get("elapsed_ms",0)})
        # Preserve baseline as primary. Expose a secondary suggestion only if
        # baseline failed the exact 5+3 shape and a variant yielded one.
        complete=[a for a in attempts if a["candidate"]]
        suggestion=baseline_candidate
        if suggestion is None and complete:
            suggestion=max(complete,key=lambda a:a["confidence"])["candidate"]
        candidates={a["candidate"] for a in complete}
        return {**baseline,"candidate":baseline_candidate,
                "adaptive_suggestion":suggestion if suggestion!=baseline_candidate else None,
                "baseline_candidate":baseline_candidate,
                "uncertain":uncertain,
                "recapture_recommended":bool(uncertain or not complete),
                "variant_candidates_agree":len(candidates)==1 if complete else False,
                "attempts":attempts,"adaptive_elapsed_ms":round((time.perf_counter()-started)*1000,2),
                "confidence_is_calibrated":False}
