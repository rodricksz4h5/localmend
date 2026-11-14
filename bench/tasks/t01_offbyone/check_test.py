from pager import paginate
def test_p():
    assert paginate([1,2,3,4,5],1,2)==[1,2]
    assert paginate([1,2,3,4,5],3,2)==[5]
    assert paginate([],1,3)==[]
