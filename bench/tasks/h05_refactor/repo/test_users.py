import pytest
from users import validate_user, validate_admin

def test_ok():
    assert validate_user({"name": "a", "email": "a@b"})
    assert validate_admin({"name": "a", "email": "a@b", "level": 2})

def test_bad():
    with pytest.raises(ValueError):
        validate_user({"name": " ", "email": "a@b"})
    with pytest.raises(ValueError):
        validate_admin({"name": "a", "email": "a@b"})
