import numpy as np

from water_meter_ai_lite.sequence_ocr import SequenceOCR


def probabilities(*classes):
    result=np.zeros((1,len(classes),438),dtype=np.float32)
    for i,klass in enumerate(classes):
        result[0,i,klass]=.99
        result[0,i,0 if klass else 1]=.01
    return result


def test_ctc_decoder_preserves_digits_and_separator():
    text,raw,confidence,positions,unknown=SequenceOCR.decode(probabilities(1,2,0,3,76,4))
    assert text=="0123"
    assert raw=="012.3"
    assert confidence>.9
    assert not unknown
    assert positions[3]["char"]=="."


def test_ctc_decoder_preserves_unknown_symbol_as_uncertain():
    text,raw,_,_,unknown=SequenceOCR.decode(probabilities(1,0,437,2,3,4))
    assert text=="0123"
    assert raw=="0?123"
    assert len(unknown)==1
    assert unknown[0]["class"]==437


def test_adaptive_reader_uses_only_ppocr_sequence(monkeypatch):
    reader=SequenceOCR.__new__(SequenceOCR)
    outcomes=iter([
        {"candidate":"00048355","raw_candidate":"00048355","confidence":.996,
         "large":{"text":"00048"},"small":{"text":"355"},"elapsed_ms":50},
        *[{"candidate":"00048355","raw_candidate":"00048355","confidence":.99,
           "large":{"text":"00048"},"small":{"text":"355"},"elapsed_ms":50} for _ in range(4)],
    ])
    monkeypatch.setattr(reader,"recognize_display",lambda image,**kwargs:next(outcomes))
    result=reader.recognize_display_adaptive(np.zeros((120,420,3),dtype=np.uint8))
    assert result["candidate"]=="00048355"
    assert "segment_candidate" not in result
    assert result["recapture_recommended"] is False
    assert result["confidence_is_calibrated"] is False
    assert len(result["attempts"])==1


def test_adaptive_reader_skips_variants_when_raw_sequence_is_confident_and_agrees(monkeypatch):
    reader=SequenceOCR.__new__(SequenceOCR)
    called=[]
    monkeypatch.setattr(reader,"recognize_display",lambda image:(called.append(1) or {
        "candidate":"00048355","raw_candidate":"00048355","confidence":.996,
        "large":{"text":"00048"},"small":{"text":"355"},"elapsed_ms":50}))
    result=reader.recognize_display_adaptive(np.zeros((120,420,3),dtype=np.uint8))
    assert len(called)==1
    assert result["recapture_recommended"] is False
