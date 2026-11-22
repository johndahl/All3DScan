#!/usr/bin/env python3
"""Ask a Creality Pika what state it is actually in, and change nothing.

Milestone 2 of the plan ends with "no path leaves a stream or emitter running".
That is a claim about the device, and so far the only evidence for it is unit
tests run against a fake unit (`PikaSessionTests` in `tests/test_python_tools.py`
- refused write, Ctrl-C mid-session, cable pulled, stream dying with the gates
set). Those tests say the tool *tries*; only the unit says whether it *did*.

So this is the question, asked of the unit, in one command and with an exit code:

    are any emitters lit, and is the work mode the one that was there before?

It is the check to run between the repeated cold and warm starts the milestone
asks for, and after anything that died - a killed run, a traceback, an unplug
and replug. `pika_session.py` reports what it did on its own way out; it cannot
report what a *previous* process left, and a run that was SIGKILLed never had a
finally in which to report anything at all.

What it reads
-------------
Everything is a GET. Nothing here sends a write opcode, and a test asserts that
against the opcodes actually put on the wire, not against the source text:

  * the nine illumination gates (3, 6, 152, 153, 156, 157, 158, 219, 221) -
    a gate held non-zero is light, which is the thing that must not survive a run
  * the four modifiers (98, 178, 179, 192) - non-zero is *state*, not light.
    Prop 192 is pinned by the work mode: in `Speckle Scan` the unit holds it at 6
    and refuses every write to it, so a 6 here is the mode, not a leftover. It is
    reported and not counted against cleanliness
  * IR exposure (2026) - reported for context; a raised exposure is not light
  * the current work mode, property 1043 with `GET_STRUCTURE_DATA_V1_1` (27) -
    the same read `pika_session.py` takes at connect, so `--expect-mode` can be
    answered with what that run would have restored

The one thing this tool must not do
-----------------------------------
Read a property it could not read as zero. A gate whose GET was refused, or that
declared fewer than the five int32s a GET reply carries, is **unknown**, and an
audit that called unknown "off" would certify a lit scanner as clean. Unknowns
make the audit fail, and are named.

Exit codes
----------
    0  every gate read and zero, and the mode is as expected
    1  something is lit, something could not be read, or the mode is not what
       --expect-mode asked for
    2  there is no unit to ask (no node, or the node would not open)
"""
import argparse
import errno
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from probe_pika_protocol import (  # noqa: E402
    ILLUMINATION_GATES, ILLUMINATION_MODIFIERS,
    PIKA_PRODUCT_ID, PIKA_VENDOR_ID, PROP_EXPOSURE, XuTransport,
    build_get_property, build_heartbeat, describe_error, property_values)
from pika_session import PROP_CURRENT_DEPTH_ALG_MODE, read_current_mode  # noqa: E402

#: Opcodes that change the device. This tool must never put one on the wire:
#: 2 SET_PROPERTY, 4 SET_STRUCTURE_DATA, 19 (a write in the SDK's table),
#: 28 SET_STRUCTURE_DATA_V1_1 (the work-mode write), and the calibration
#: rewrites 32/33/34. `tests/test_python_tools.py` asserts none of these appear
#: in an audit run, by recording the opcode of every request the tool sends.
FORBIDDEN_OPCODES = frozenset({2, 4, 19, 28, 32, 33, 34})


def echo(message):
    """The default log: line-buffered, so a hang shows which read it reached."""
    print(message, flush=True)


def read_int_property(transport, prop_id):
    """One GET_PROPERTY, reported honestly.

    `readable` is False when the reply carried an error *or* when it answered OK
    but declared fewer than the 20 bytes the five int32s need. The second case
    is the one that would otherwise be missed: the transfer buffer is always the
    full negotiated length, so a property the device does not report looks like
    a plausible zero unless the declared length is consulted.
    """
    out = {'prop': prop_id, 'readable': False, 'value': None, 'limits': None,
           'error_text': ''}
    r = transport.transceive(build_get_property(prop_id))
    out['error_text'] = describe_error(r['error'])
    if r['error']:
        return out
    values = property_values(r)
    if values is None:
        out['error_text'] = ('answered OK but declared %d bytes, fewer than the '
                             '20 a GET reply needs' % r.get('declared', 0))
        return out
    cur, mx, mn, dflt, step = values
    out['readable'] = True
    out['value'] = cur
    out['limits'] = {'max': mx, 'min': mn, 'default': dflt, 'step': step}
    return out


def audit(transport, expect_mode=None, log=echo):
    """Read the unit's state and judge it. Never writes.

    Returns a report dict. `clean` is True only when every gate was read and
    reads zero and, if `expect_mode` was given, the unit's current mode name
    matches it. An unreadable gate is a failure, not an absence.
    """
    report = {'gates': [], 'modifiers': [], 'exposure': None, 'mode': None,
              'lit': [], 'unknown': [], 'expect_mode': expect_mode,
              'mode_matches': None, 'clean': False, 'warnings': []}

    transport.get_len()
    # The heartbeat is what every read path in this repo sends first
    # (`pika_session.py`, `probe_pika_protocol.py --read-only`); it is opcode 5,
    # not a write, and skipping it is how a unit that has gone quiet between
    # sessions starts answering nothing at all.
    beat = transport.transceive(build_heartbeat())
    if beat['error']:
        report['warnings'].append('heartbeat: %s' % describe_error(beat['error']))

    for pid in ILLUMINATION_GATES:
        entry = read_int_property(transport, pid)
        report['gates'].append(entry)
        if not entry['readable']:
            report['unknown'].append(pid)
        elif entry['value']:
            report['lit'].append(pid)

    for pid in ILLUMINATION_MODIFIERS:
        entry = read_int_property(transport, pid)
        report['modifiers'].append(entry)
        if not entry['readable']:
            report['warnings'].append('modifier %d: %s'
                                      % (pid, entry['error_text']))

    report['exposure'] = read_int_property(transport, PROP_EXPOSURE)
    if not report['exposure']['readable']:
        report['warnings'].append('exposure %d: %s'
                                  % (PROP_EXPOSURE,
                                     report['exposure']['error_text']))

    current = read_current_mode(transport)
    report['mode'] = {
        'property': current['property'],
        'error_text': current['error_text'],
        'readable': not current['error'] and bool(current['mode']),
        'name': (current['mode'] or {}).get('name'),
        'checksum': (current['mode'] or {}).get('checksum'),
        'option_code': (current['mode'] or {}).get('option_code'),
        'cmd_ver': current['cmd_ver'],
        'warnings': current['warnings'],
    }
    if expect_mode is not None:
        # A name compare, not a checksum compare: the checksum is per-unit and
        # per-firmware, which is exactly why `pika_session.py` resolves names
        # against the unit's own 4034 list instead of carrying one.
        got = (report['mode']['name'] or '').strip().lower()
        want = expect_mode.strip().lower()
        report['mode_matches'] = bool(got) and (got == want or want in got)

    report['clean'] = (not report['lit'] and not report['unknown']
                       and report['mode_matches'] is not False)
    return report



def format_report(report, log):
    """Print the audit in the shape the other Pika tools report in."""
    log('illumination gates (a non-zero gate is light):')
    for entry in report['gates']:
        if not entry['readable']:
            log('  gate  %-4d UNKNOWN - %s' % (entry['prop'],
                                               entry['error_text']))
        else:
            log('  gate  %-4d %d%s'
                % (entry['prop'], entry['value'],
                   '' if entry['value'] == 0 else '  <- LIT'))
    log("modifiers (non-zero is the work mode's own state, not light):")
    for entry in report['modifiers']:
        if not entry['readable']:
            log('  mod   %-4d UNKNOWN - %s' % (entry['prop'],
                                               entry['error_text']))
        else:
            log('  mod   %-4d %d' % (entry['prop'], entry['value']))

    exposure = report['exposure']
    if exposure and exposure['readable']:
        log('exposure %d: %d (device range %d..%d, default %d)'
            % (PROP_EXPOSURE, exposure['value'], exposure['limits']['min'],
               exposure['limits']['max'], exposure['limits']['default']))
    else:
        log('exposure %d: UNKNOWN - %s'
            % (PROP_EXPOSURE,
               exposure['error_text'] if exposure else 'not read'))

    mode = report['mode']
    if mode and mode['readable']:
        log('work mode %d: %r (optionCode %s, checksum %s)'
            % (mode['property'], mode['name'], mode['option_code'],
               mode['checksum']))
    else:
        log('work mode %d: unreadable - %s'
            % (PROP_CURRENT_DEPTH_ALG_MODE,
               mode['error_text'] if mode else 'not read'))
    for warning in (mode or {}).get('warnings', []):
        log('  warning: %s' % warning)
    if report['expect_mode'] is not None:
        log('expected mode %r: %s'
            % (report['expect_mode'],
               'matches' if report['mode_matches'] else 'DOES NOT MATCH'))
    for warning in report['warnings']:
        log('  warning: %s' % warning)

    if report['lit']:
        log('LIT GATES LEFT RUNNING: %s' % (report['lit'],))
    if report['unknown']:
        log('GATES THAT COULD NOT BE READ (not counted as off): %s'
            % (report['unknown'],))
    log('state: %s' % ('clean' if report['clean'] else 'NOT CLEAN'))


def find_default_node():
    from probe_pika_protocol import find_pika_nodes  # noqa: PLC0415
    for _interface, pair in sorted(find_pika_nodes().items()):
        if pair.get('capture'):
            return pair['capture']
    raise OSError(errno.ENODEV,
                  'no Creality Pika (%04x:%04x) capture node in sysfs - is it '
                  'plugged in?' % (PIKA_VENDOR_ID, PIKA_PRODUCT_ID))


def main():
    ap = argparse.ArgumentParser(
        description="Read a Pika unit's illumination and work-mode state and "
                    'say whether anything was left running. Read-only.')
    ap.add_argument('--node', default=None,
                    help='XU-bearing capture node; discovered from sysfs when '
                         'omitted')
    ap.add_argument('--expect-mode', default=None, metavar='NAME',
                    help='also fail if the unit\'s current work mode is not this '
                         '(a name, or a unique part of one, e.g. "Speckle")')
    ap.add_argument('--json', action='store_true',
                    help='print the report as JSON instead of prose, so an '
                         'acceptance loop can consume it')
    ap.add_argument('--quiet', action='store_true',
                    help='print nothing but the verdict, for a loop that only '
                         'wants the exit code')
    args = ap.parse_args()

    log = (lambda _m: None) if args.quiet else echo
    node = args.node
    if node is None:
        try:
            node = find_default_node()
        except OSError as exc:
            print('%s' % exc, file=sys.stderr)
            return 2

    transport = None
    try:
        transport = XuTransport(node)
    except OSError as exc:
        print('cannot open %s: %s' % (node, exc), file=sys.stderr)
        return 2
    try:
        report = audit(transport, expect_mode=args.expect_mode, log=log)
    except OSError as exc:
        # The unit leaving the bus mid-audit is not a verdict about the previous
        # run: say what happened and exit 2, rather than reporting a clean or
        # dirty state that was never read.
        print('%s stopped answering mid-audit: %s' % (node, exc), file=sys.stderr)
        return 2
    finally:
        # Unconditional, and in its own finally: a handle left open on the XU
        # node leaves every later run unable to open the device at all, which
        # reads as a dead scanner rather than as a missed cleanup.
        transport.close()

    report['node'] = node
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        log('')
        format_report(report, log)
    return 0 if report['clean'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
