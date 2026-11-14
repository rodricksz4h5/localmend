import pytest
from account import Account
def test_v():
    a=Account(10)
    assert a.withdraw(3)==7
    for bad in (0,-1,100):
        with pytest.raises(ValueError): a.withdraw(bad)
    assert a.balance==7
