from text import slugify
def test_s():
    assert slugify("Hello, World!")=="hello-world"
    assert slugify("  A  b--c ")=="a-b-c"
    assert slugify("x")=="x"
