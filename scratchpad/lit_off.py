#!/usr/bin/env python3
"""Return every illumination gate and modifier to dark.

Same rule pika_session applies on exit: gates and modifiers go to 0, never
to whatever was found at connect. Exposure is left where it is (the sweep
leaves it at the device default of 1000 anyway). Verifies by read-back.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                '..', 'tools'))
from probe_pika_protocol import (  # noqa: E402
    ILLUMINATION_GATES, XuTransport, build_get_property, build_heartbeat,
    build_set_property, describe_error, property_values)
from pika_state import find_default_node  # noqa: E402

MODIFIERS = (98, 178, 179, 192)


def main():
    node = find_default_node()
    t = XuTransport(node)
    t.get_len()
    t.transceive(build_heartbeat())
    changed = 0
    for pid in list(ILLUMINATION_GATES) + list(MODIFIERS):
        r = t.transceive(build_get_property(pid))
        values = property_values(r)
        if values and values[0]:
            w = t.transceive(build_set_property(pid, 0))
            print('  pid %d: %d -> 0 (%s)' % (pid, values[0],
                                              describe_error(w)))
            changed += 1
    # read back to confirm, not to trust
    still = []
    for pid in list(ILLUMINATION_GATES) + list(MODIFIERS):
        r = t.transceive(build_get_property(pid))
        values = property_values(r)
        if values and values[0]:
            still.append((pid, values[0]))
    print('dark' if not still else 'STILL LIT: %s' % still)


if __name__ == '__main__':
    main()
