CODES = {"SAVE10": 10, "HALF": 50}

def apply_discount(amount, code):
    """Apply a percentage discount code. Unknown or missing codes change nothing."""
    if code is None:
        return amount
    pct = CODES.get(code, 0)
    return amount - amount * pct / 10
