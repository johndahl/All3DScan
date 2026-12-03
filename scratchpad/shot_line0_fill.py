#!/usr/bin/env python3
"""One-shot BENCH-01 helper: stream with line-mode-0 AND the gate-156 fill.

BENCH-01 wants the laser lines and the steel rule's graduations visible in
the same frames, so the rule becomes an in-image mm scale. The sweep preset
alone leaves the rule dark; the fill alone kills the lines. This injects a
combined preset into probe_pika_protocol.PRESETS (the same dict object
pika_session checks its --lit choices against) and runs pika_session with
it. Everything else - work mode, warmup skip, restore-on-exit - is
pika_session's own behaviour, untouched.
"""
import os
import sys

_TOOLS = os.path.join(os.path.dirname(os.path.abspath(__file__)), '..', 'tools')
sys.path.insert(0, _TOOLS)
import probe_pika_protocol as pp  # noqa: E402

pp.PRESETS['line0-fill'] = {192: 0, 3: 1, 156: 1}

sys.argv = ['pika_session'] + sys.argv[1:]
import pika_session  # noqa: E402

pika_session.main()
