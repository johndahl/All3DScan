#!/usr/bin/env python3
"""Leave the Pika's laser lines lit, unattended, for bench reading.

BENCH-01 step: the operator reads span distances off a steel rule held on
the card while the lines are projected. pika_session only lights them for
the seconds it streams, so this applies the sweep's own preset
(line-mode-0, exposure untouched at 1000) and exits, leaving the unit lit.

Run lit_off.py (or any pika_session run, which restores on exit) when
finished. This deliberately does not restore - that is its whole point.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                '..', 'tools'))
from pika_capture import illuminate  # noqa: E402
from pika_state import find_default_node  # noqa: E402


def main():
    node = find_default_node()
    print("illumination on %s: 'line-mode-0' (exposure untouched)" % node)
    illuminate(node, 'line-mode-0', 0)
    print("left lit; run scratchpad/lit_off.py when the reading is done")


if __name__ == '__main__':
    main()
