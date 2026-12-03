#!/usr/bin/env python3
"""Drive the milestone-2 cable-pull case end to end, and judge it.

This is the operator's harness for BENCH-06 in `docs/PIKA_BENCH_PROTOCOL.md`:
the one case milestone 2 has never run, because it needs a hand on the cable.
The scripted parts are every part that can be scripted - the state audit, the
lit laser session, the timing of the pull window, the detection that the unit
left the bus, the wait for it to come back, and the audit that asks the unit
what survived. The human part is exactly one action, prompted by the script at
the moment it matters: pull the cable.

What is being qualified (milestone 2: "no path leaves a stream or emitter
running"):

  1. the session tool takes the disconnect as a *result*, not a traceback -
     its log must end with status `device-gone`, and must contain no
     `Traceback`;
  2. the unit itself comes back dark - after re-enumeration, every
     illumination gate reads and reads zero.

Both criteria are fixed before the pull, in this file and in the protocol, and
a run that meets them prints QUALIFIED. Anything else prints its reason. The
one honest limit, printed as a caveat: the audit can only ask the unit after
it is back on the bus. If an emitter stayed lit for the seconds between the
pull and the replug, no read here can see it; what is measured is what the
unit re-enumerates with.

The run never writes to the unit. The pre- and post-audits are GET-only
(`pika_state.py`'s rule, asserted by its own test), and the only writer is
`pika_session.py` itself, run as a subprocess so its exit status and its log
are evidence rather than in-process memory.

Exit codes
----------
    0  qualified: session ended as `device-gone` with no traceback, and the
       unit came back with every gate read and zero
    1  not qualified - one of those two is false, and the report says which
    2  inconclusive: no unit to ask, or the cable was never pulled during
       the stream (the session finished normally), or the unit did not come
       back inside --replug-timeout
"""
import argparse
import json
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from pika_state import (audit, find_default_node, format_report)  # noqa: E402
from probe_pika_protocol import XuTransport  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))

#: The log line `pika_session.py` prints when it opens the stream - after the
#: gates are lit, before frames start. The pull window opens off this line so
#: the cable is guaranteed to be pulled mid-stream with the emitters on.
STREAM_MARKER = 'opening the de function'

#: What separates a tool that reported a disconnect from one that crashed on
#: it. `pika_session.py` names the ENODEV path in its own status line.
SESSION_STATUS_PREFIX = 'status: '
TRACEBACK_MARKER = 'Traceback (most recent call last)'


def classify_session_exit(log_lines, returncode):
    """What the session tool said on its way out.

    Returns (status, traceback_seen). `status` is the word the tool printed
    after its `status: ` line, or None if it printed none (killed by a signal,
    or died before its own report). This is read from the tool's output, not
    from the driver's memory, because the tool's exit path is exactly what
    the bench is measuring.
    """
    status = None
    for line in log_lines:
        if line.startswith(SESSION_STATUS_PREFIX):
            status = line[len(SESSION_STATUS_PREFIX):].strip()
    return status, any(TRACEBACK_MARKER in line for line in log_lines)


def wait_for_unit(open_node=find_default_node, open_transport=XuTransport,
                  timeout=60.0, log=print):
    """Wait for the unit to be back on the bus *and* openable.

    Measured on this bench (RE_NOTES): the scanner re-enumerates seconds
    after a reconnect, and its udev ACL lands a second or two after that -
    the node exists before it can be opened. A single failed open is the
    normal case, not a failure, so this retries until `timeout` and says how
    long each stage took.

    Returns (node, seconds_to_open) or (None, seconds) when the unit never
    came back in time.
    """
    started = time.monotonic()
    while True:
        try:
            node = open_node()
            transport = open_transport(node)
            transport.close()
            return node, time.monotonic() - started
        except (OSError, RuntimeError) as exc:
            if time.monotonic() - started >= timeout:
                log('  still absent after %.1f s: %s'
                    % (time.monotonic() - started, exc))
                return None, time.monotonic() - started
            time.sleep(1.0)


def decide(session_status, traceback_seen, post_report, came_back):
    """The criterion, applied in one place so it can be tested as written.

    Returns ('qualified'|'not qualified'|'inconclusive', reason). The two
    criteria are the ones fixed in this file's docstring before any pull.
    """
    if not came_back:
        return ('inconclusive',
                'the unit never came back on the bus inside the timeout, '
                'so nothing could be asked of it')
    if session_status is None:
        return ('inconclusive',
                'the session tool printed no status line at all')
    if session_status == 'ok':
        return ('inconclusive',
                'the session finished normally - the cable was never pulled '
                'while it was streaming, so the case did not happen')
    if traceback_seen:
        return ('not qualified',
                'the session tool crashed on the disconnect (Traceback in '
                'its output) instead of reporting it as a result')
    if session_status != 'device-gone':
        return ('not qualified',
                'the session tool ended as %r, not as device-gone - the '
                'disconnect was not taken as a device-gone result'
                % session_status)
    if post_report is None:
        return ('inconclusive', 'no post-replug audit was taken')
    if post_report['unknown']:
        return ('not qualified',
                'gates that could not be read after the replug are not '
                'counted as off: %s' % post_report['unknown'])
    if post_report['lit']:
        return ('not qualified',
                'the unit re-enumerated with emitters still lit: gates %s'
                % post_report['lit'])
    return ('qualified',
            'the session reported the disconnect as a result (device-gone, '
            'no traceback), and the unit came back with every gate read and '
            'zero')


def echo(message):
    print(message, flush=True)


def main():
    ap = argparse.ArgumentParser(
        description=__doc__.splitlines()[0],
        epilog='Pull the cable when told to. Everything else is scripted.')
    ap.add_argument('--out', required=True,
                    help='directory for the run record (session log, both '
                         'audits, the verdict); must not exist yet')
    ap.add_argument('--capture', type=int, default=600,
                    help='frames the session streams; at --fps 30 the default '
                         '600 is a 20 s window the pull must land inside')
    ap.add_argument('--fps', type=int, default=30,
                    help='frame rate for the session')
    ap.add_argument('--lit', default='mixed-blue',
                    help='illumination preset for the session (the emitters '
                         'must be ON when the cable is pulled, or "emitter '
                         'left running" is not testable); "" streams dark')
    ap.add_argument('--exposure', type=int, default=1000,
                    help='IR exposure alongside --lit')
    ap.add_argument('--pull-after', type=float, default=5.0,
                    help='seconds after the stream marker that the pull '
                         'window opens; the window stays open until the '
                         'stream ends on its own')
    ap.add_argument('--replug-timeout', type=float, default=120.0,
                    help='seconds to wait for the unit to re-enumerate and '
                         'become openable after the pull')
    ap.add_argument('--record', action='store_true',
                    help='also let the session write its recording (--out of '
                         'pika_session.py) into the run directory; the pull '
                         'truncates it, which is itself something to look at')
    args = ap.parse_args()

    if os.path.exists(args.out):
        print('refusing to write over %s - runs go to a new directory'
              % args.out, file=sys.stderr)
        return 2
    os.makedirs(args.out)

    log_lines = []

    def log(message):
        line = str(message)
        log_lines.append(line.rstrip('\n'))
        echo(line)

    log('=== pre-flight: what state is the unit in before anything happens?')
    try:
        node = find_default_node()
    except OSError as exc:
        print(exc, file=sys.stderr)
        return 2
    pre_report = None
    transport = XuTransport(node)
    try:
        pre_report = audit(transport)
        format_report(pre_report, log=log)
    finally:
        transport.close()
    pre_mode = (pre_report.get('mode') or {}).get('name')
    if pre_report['lit']:
        log('NOTE: the unit is already lit before this run - recording it, '
            'and the post-replug comparison is against *this* baseline')

    session_cmd = [sys.executable, os.path.join(HERE, 'pika_session.py'),
                   '--mode', 'laser', '--capture', str(args.capture),
                   '--fps', str(args.fps)]
    if args.lit:
        session_cmd += ['--lit', args.lit, '--exposure', str(args.exposure)]
    if args.record:
        session_cmd += ['--out', os.path.join(args.out, 'session-recording')]
    log('\n=== running the session: %s' % ' '.join(session_cmd[1:]))

    started = time.monotonic()
    process = subprocess.Popen(session_cmd, stdout=subprocess.PIPE,
                               stderr=subprocess.STDOUT, text=True)
    marker_seen = False
    for line in process.stdout:
        line = line.rstrip('\n')
        log('[session] %s' % line)
        if not marker_seen and line.startswith(STREAM_MARKER):
            marker_seen = True
            log('\n>>> PULL THE CABLE NOW (window opened %.0f s ago by the '
                'stream; pull within %.0f s of this line) <<<'
                % (0.0, args.pull_after))
    returncode = process.wait()
    session_seconds = time.monotonic() - started
    status, traceback_seen = classify_session_exit(log_lines, returncode)
    log('session exited: returncode %s, status %r, traceback %s, after '
        '%.1f s' % (returncode, status, traceback_seen, session_seconds))

    came_back, replug_seconds = wait_for_unit(
        timeout=args.replug_timeout, log=log)
    post_report = None
    if came_back:
        log('\n=== post-flight: asking the unit what survived (%.1f s after '
            'the session ended)' % replug_seconds)
        try:
            transport = XuTransport(came_back)
        except OSError as exc:
            log('the node came back but would not open: %s' % exc)
            came_back = None
        else:
            try:
                post_report = audit(transport)
                format_report(post_report, log=log)
            finally:
                transport.close()

    verdict, reason = decide(status, traceback_seen, post_report,
                             bool(came_back))

    record = {
        'tool': 'pika_cable_pull.py',
        'verdict': verdict,
        'reason': reason,
        'criteria': {
            'session_status_expected': 'device-gone',
            'no_traceback': True,
            'gates_must_read_and_be_zero': True,
        },
        'session': {'returncode': returncode, 'status': status,
                    'traceback': traceback_seen, 'seconds': session_seconds,
                    'command': session_cmd[1:]},
        'replug': {'unit_back': bool(came_back),
                   'seconds_to_openable': replug_seconds},
        'pre_audit': pre_report,
        'post_audit': post_report,
        'pre_mode': pre_mode,
        'post_mode': ((post_report or {}).get('mode') or {}).get('name'),
        'caveat': 'the audit can only ask the unit after it re-enumerated; '
                  'what an emitter did in the seconds between the pull and '
                  'the replug is not measured here',
    }
    with open(os.path.join(args.out, 'session_log.txt'), 'w') as handle:
        handle.write('\n'.join(log_lines) + '\n')
    with open(os.path.join(args.out, 'pull_record.json'), 'w') as handle:
        json.dump(record, handle, indent=2)

    log('\n%s: %s' % (verdict.upper(), reason))
    log('record: %s' % os.path.join(args.out, 'pull_record.json'))
    return {'qualified': 0, 'not qualified': 1}.get(verdict, 2)


if __name__ == '__main__':
    raise SystemExit(main())
