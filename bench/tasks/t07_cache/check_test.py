import fib
def test_f():
    assert fib.fib(30)==832040
    assert fib.CALLS < 200
