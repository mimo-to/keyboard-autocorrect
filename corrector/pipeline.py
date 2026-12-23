#!/usr/bin/env python3
import sys


def correct_text(text: str) -> str:
    return text


def main() -> int:
    sys.stdout.write(correct_text(sys.stdin.read()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
