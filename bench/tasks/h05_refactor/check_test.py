import inspect, pytest, users
def test_f():
    assert hasattr(users, "_check_basics")
    assert "_check_basics" in inspect.getsource(users.validate_user)
    assert "_check_basics" in inspect.getsource(users.validate_admin)
    assert inspect.getsource(users).count('"bad email"') == 1
    assert users.validate_admin({"name": "a", "email": "a@b", "level": 1})
    for bad in ({"name": "", "email": "a@b"}, {"name": "a", "email": "ab"}):
        with pytest.raises(ValueError):
            users.validate_user(bad)
    with pytest.raises(ValueError):
        users.validate_admin({"name": "a", "email": "a@b", "level": 0})
