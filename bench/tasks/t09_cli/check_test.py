import json
from tool import main
def test_c():
    assert main(["a","b"])=="A, B"
    assert json.loads(main(["--json","a","b"]))==["A","B"]
