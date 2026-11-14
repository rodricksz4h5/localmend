import billing

def handler(xs):
    return {'total': billing.calc_total(xs)}
