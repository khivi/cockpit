"""Claude Code statusLine entry: stash session caches from stdin, then pipe the blob through cship."""

from __future__ import annotations

import sys

from cockpit.lib.claude import stash_from_stdin
from cockpit.lib.cship import invoke_cship


def main() -> int:
    blob = b""
    if not sys.stdin.isatty():
        try:
            blob = sys.stdin.buffer.read()
        except OSError:
            blob = b""
    mutated, sid = stash_from_stdin(blob)
    return invoke_cship(mutated, sid)


if __name__ == "__main__":
    sys.exit(main())
