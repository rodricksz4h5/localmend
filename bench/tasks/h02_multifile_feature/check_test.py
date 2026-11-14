import json
from todo.model import Task
from todo.store import dump, load
from todo.cli import build
def test_m():
    assert Task("a").priority == 3
    t = load(dump([Task("x", True, 1)]))[0]
    assert (t.title, t.done, t.priority) == ("x", True, 1)
    assert load(json.dumps([{"title": "old", "done": False}]))[0].priority == 3
    assert build(["hi", "--priority", "5"]).priority == 5 and build(["hi"]).priority == 3
