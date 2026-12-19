"""Monotonic and flow-bound guard for water meter readings."""
def validate_value(value: float, confidence: float, previous: tuple[float,float] | None,
                   elapsed_seconds: float, max_flow_lpm: float, min_confidence: float,
                   require_first_confirmation: bool=True, decimal_places: int=3) -> tuple[bool,str|None]:
    if confidence < min_confidence:
        return False,"confidence below threshold"
    if abs(value-round(value, max(0, int(decimal_places)))) > 1e-9:
        return False,"value does not match configured meter precision"
    if previous is None:
        return (False,"first reading needs confirmation") if require_first_confirmation else (True,None)
    prior,_timestamp=previous
    delta=value-prior
    # A cumulative mechanical register cannot go down; even a tiny OCR-created
    # decrement is rejected so the total_increasing history never moves back.
    if delta < 0:
        return False,"meter value decreased"
    max_delta=max_flow_lpm*max(1.0,elapsed_seconds)/60.0/1000.0
    if delta>max_delta+1e-9:
        return False,"rise exceeds configured maximum flow"
    return True,None
