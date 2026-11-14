from config import parse
def test_k():
    assert parse("a=1;b=two; c = 3")=={"a":"1","b":"two","c":"3"}
    assert parse("")=={}
    assert parse("x=1;;")=={"x":"1"}
