import argparse
from todo.model import Task

def build(argv):
    p = argparse.ArgumentParser()
    p.add_argument("title")
    a = p.parse_args(argv)
    return Task(a.title)
