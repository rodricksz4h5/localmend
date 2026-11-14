TAX = {"food": 0.05, "default": 0.18}

def tax_rate(category):
    return TAX.get(category, TAX["default"])
