import argparse

def main(argv=None):
    p = argparse.ArgumentParser()
    p.add_argument("names", nargs="*")
    args = p.parse_args(argv)
    out = ", ".join(n.upper() for n in args.names)
    print(out)
    return out
