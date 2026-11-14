from money import fmt
def test_m():
    assert fmt(1234)=="$12.34"; assert fmt(5)=="$0.05"; assert fmt(-250)=="-$2.50"; assert fmt(100)=="$1.00"
