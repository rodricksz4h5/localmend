import csv
import sys

def load(path):
    with open(path, newline="") as f:
        return list(csv.DictReader(f))

def summarize(rows):
    totals = {}
    for r in rows:
        totals[r["region"]] = totals.get(r["region"], 0) + int(r["amount"])
    return totals

if __name__ == "__main__":
    print(summarize(load(sys.argv[1])))
