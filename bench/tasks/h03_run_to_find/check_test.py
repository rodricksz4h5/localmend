from report import summarize, load
def test_r():
    t = summarize(load("sales.csv"))
    assert abs(t["north"] - 175) < 1e-9 and abs(t["south"] - 1450.5) < 1e-9 and t.get("east", 0) == 0
