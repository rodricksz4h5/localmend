from shapes import Rectangle, Square
def test_n():
    assert Rectangle(2,3).area()==6; assert Rectangle(2,3).perimeter()==10
    s=Square(4); assert isinstance(s,Rectangle) and s.area()==16
