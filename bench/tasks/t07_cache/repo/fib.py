CALLS = 0

def fib(n):
    global CALLS
    CALLS += 1
    if n < 2:
        return n
    return fib(n - 1) + fib(n - 2)
