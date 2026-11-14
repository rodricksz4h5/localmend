def validate_user(d):
    if not isinstance(d.get("name"), str) or not d["name"].strip():
        raise ValueError("name required")
    if "@" not in str(d.get("email", "")):
        raise ValueError("bad email")
    return True

def validate_admin(d):
    if not isinstance(d.get("name"), str) or not d["name"].strip():
        raise ValueError("name required")
    if "@" not in str(d.get("email", "")):
        raise ValueError("bad email")
    if d.get("level", 0) < 1:
        raise ValueError("admin level required")
    return True
