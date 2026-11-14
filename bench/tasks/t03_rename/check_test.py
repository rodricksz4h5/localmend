import pathlib
def test_r():
    import billing, report, api
    assert billing.compute_total([1,2])==3
    assert not hasattr(billing,"calc_total")
    assert report.report([1,2])=="Total: 3"
    assert api.handler([2,2])=={"total":4}
    assert "calc_total" not in "".join(p.read_text() for p in pathlib.Path(".").glob("*.py") if p.name!="test_check.py")
