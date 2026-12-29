"""Bounded JSON command line entry point. Does not echo input on failures."""
import argparse
import json
import sys
from .engine import InvalidInput, replay

MAX_BYTES = 2_000_000


def unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise InvalidInput("duplicate JSON key")
        result[key] = value
    return result


def reject_constant(_):
    raise InvalidInput("nonfinite JSON value")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Replay fictional claims events offline")
    parser.add_argument("command", choices=["replay"])
    parser.add_argument("file")
    args = parser.parse_args(argv)
    try:
        with open(args.file, "rb") as source:
            raw = source.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES:
            raise InvalidInput("document too large")
        document = json.loads(raw, object_pairs_hook=unique_pairs, parse_constant=reject_constant)
        print(json.dumps(replay(document), indent=2, sort_keys=True, allow_nan=False))
    except (OSError, ValueError, RecursionError):
        print("Invalid input; replay aborted.", file=sys.stderr)
        return 2
    return 0
