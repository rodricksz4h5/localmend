import json
from todo.model import Task

def dump(tasks):
    return json.dumps([{"title": t.title, "done": t.done} for t in tasks])

def load(s):
    return [Task(d["title"], d["done"]) for d in json.loads(s)]
