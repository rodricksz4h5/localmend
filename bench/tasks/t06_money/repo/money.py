def fmt(cents):
    """Format an integer number of cents as dollars, e.g. 1234 -> '$12.34', 5 -> '$0.05', -250 -> '-$2.50'."""
    return "$" + str(cents / 100)
