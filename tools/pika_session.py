#!/usr/bin/env python3
"""Run one Creality Pika work-mode session and leave the unit clean.

Milestone 2 of the plan is "a safe, reliable laser-mode session": get the
pattern onto the sensor without the vendor app, and make sure no path -
success, error, Ctrl-C, yanking the cable - leaves a stream or an emitter
running.

What the captures say the sequence is
-------------------------------------
Both full captures do the same thing, and the fixture slices pin the bytes:

  1. read the unit's own mode list - property 4034, opcodes 26/29/30/31.
     This unit answers three: "Laser Lines Scan", "Speckle Scan",
     "Factory Calibration".
  2. read the current mode - property 1043 (OB_STRUCT_CURRENT_DEPTH_ALG_MODE)
     with GET_STRUCTURE_DATA_V1_1 (27). The reply is cmdVer then the same
     52-byte record layout as a 4034 entry.
  3. write the chosen 4034 entry back to 1043 with SET_STRUCTURE_DATA_V1_1
     (28). In the laser capture this lands 33 ms after the 4034 read and is
     answered 4 ms later.
  4. only then negotiate the stream: the IF1 commit is 328 ms after the write
     and the first bulk bytes on endpoint 0x81 are 601 ms after it. In the
     speckle capture the endpoints go quiet for ~2.5 s straddling the write,
     so the switch is not instantaneous and a stream opened straight across it
     is opening a device that is busy.

Two things this makes concrete, both now handled by the transport:

  * The write frame is 66 bytes (8-byte header + propertyId + cmdVer + the
    52-byte record). It does not fit the 64-byte control every small property
    frame uses, and sending it there truncates it inside the mode name. The
    app sends it on selector 1 (GET_LEN 512, wLength 512); XuTransport picks
    the narrowest control that fits.
  * The record is the unit's own 4034 entry - name, checksum, option code -
    never a checksum remembered from a capture. A firmware that ships other
    modes still works, and "Factory Calibration" is reachable by name instead
    of by a value copied out of someone else's unit.

What is deliberately not done here
----------------------------------
The vendor app also writes a dozen properties around the switch (5, 81, 156,
158, 159, 161, 164, 183, 192, 2022, 2024, fan 62/110). Those are its own
exposure and fan policy, not part of selecting a mode, and copying them would
be guessing at fields this project has not measured. This tool writes 1043 and
nothing else. The calibration-rewriting opcodes (4, 32/33/34) are not
implemented anywhere.

The mode is restored on the way out unless --keep-mode says otherwise, because
a tool that leaves the unit in "Laser Lines Scan" hands a changed device to
everything that runs next, including the vendor app. The restore is confirmed by
a second read of 1043 after a settle, not the first one: measured on this unit
2026-11-22, the read immediately after the restore write agreed and the unit was
back in the selected mode seconds later. A run whose mode did not stick exits 1
as `mode-not-restored`. tools/pika_state.py is the independent check of the same
claim, and it is what caught this.
"""
import argparse
import errno
import os
import signal
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from probe_pika_protocol import (  # noqa: E402
    EXPOSURE_MAX, EXPOSURE_MIN, PRESETS, PROP_CURRENT_DEPTH_ALG_MODE,
    WARMUP_FRAMES, WORK_MODE_RECORD_BYTES, XuTransport,
    build_get_structure_data_v1_1, build_heartbeat, build_set_work_mode,
    describe_error)
from pika_calibration import decode_work_mode_record  # noqa: E402
from pika_mode_probe import read_work_modes  # noqa: E402

#: Shorthand for the modes this unit is known to ship. The name is still
#: resolved against the unit's own 4034 list, so an alias is a way of typing
#: less, not a way of hardcoding a checksum.
MODE_ALIASES = {
    'laser': 'Laser Lines Scan',
    'laser-lines': 'Laser Lines Scan',
    'lines': 'Laser Lines Scan',
    'speckle': 'Speckle Scan',
    'factory': 'Factory Calibration',
    'calibration': 'Factory Calibration',
}

#: How long the app lets the unit settle between the write and the stream.
#: Measured: commit 328 ms after the write, first bytes 601 ms after it.
SETTLE_SECONDS = 0.4

#: How long to wait before reading 1043 a second time after a restore write.
#: Measured on this unit 2026-11-22: a Speckle->Laser restore read back
#: 'Laser Lines Scan' immediately, and the state audit run seconds later found
#: the unit answering 'Speckle Scan' again. The first agreement is the switch
#: still landing, not the settled mode.
RESTORE_CONFIRM_SECONDS = 3.0


class SessionError(RuntimeError):
    """The session could not be run, or could not be run safely."""


class DeviceBusy(SessionError):
    """The unit refused the write because something is using it.

    A redundant or badly-timed structure write answers DEVICE_BUSY, and in the
    captures the endpoints go quiet for seconds around a mode switch. Either
    way the answer is "stop the streams first", not "retry harder".
    """


class Interrupted(Exception):
    """Raised by the signal handler so cleanup runs through the finally."""


# ---------------------------------------------------------------------------
# Pure decision helpers - no device, so they are testable on their own
# ---------------------------------------------------------------------------

def resolve_mode(modes, wanted):
    """Pick one entry out of the unit's own 4034 list.

    Matching is exact name, then alias, then a unique case-insensitive
    substring. Anything ambiguous is an error that lists what is available:
    selecting the wrong work mode is not a failure worth recovering from
    silently.
    """
    if not modes:
        raise SessionError('the unit reported no work modes')
    names = [m['name'] for m in modes]
    needle = (wanted or '').strip().lower()
    if not needle:
        raise SessionError('no mode requested (available: %s)' % ', '.join(names))
    for mode in modes:
        if mode['name'].lower() == needle:
            return mode
    alias = MODE_ALIASES.get(needle)
    if alias:
        for mode in modes:
            if mode['name'].lower() == alias.lower():
                return mode
    hits = [m for m in modes if needle in m['name'].lower()]
    if len(hits) == 1:
        return hits[0]
    if len(hits) > 1:
        raise SessionError("'%s' matches several of this unit's modes: %s"
                           % (wanted, ', '.join(m['name'] for m in hits)))
    raise SessionError("this unit has no mode matching '%s' (it reports: %s)"
                       % (wanted, ', '.join(names)))


def needs_write(current, target):
    """True unless the unit already reports the mode being asked for.

    Compared on the checksum, which is what the unit itself uses to name a
    mode. Skipping the redundant write matters: a structure write the unit
    already satisfies is exactly the case that answers DEVICE_BUSY.
    """
    if not current or not current.get('mode'):
        return True
    return current['mode'].get('checksum') != target.get('checksum')


def verify_selection(read_back, target):
    """Did the unit take the mode? Judged on what it now reports."""
    if not read_back or not read_back.get('mode'):
        return False, 'read-back of %d returned no record' % PROP_CURRENT_DEPTH_ALG_MODE
    got = read_back['mode']
    if got.get('checksum') != target.get('checksum'):
        return False, ('unit reports %r (checksum %s), asked for %r (checksum %s)'
                       % (got.get('name'), got.get('checksum'),
                          target.get('name'), target.get('checksum')))
    return True, 'unit reports %r' % got.get('name')


# ---------------------------------------------------------------------------
# The device side
# ---------------------------------------------------------------------------

def echo(message):
    """The default log: line-buffered, so progress is visible before a hang."""
    print(message, flush=True)


def read_current_mode(transport, prop=PROP_CURRENT_DEPTH_ALG_MODE):
    """Read the unit's current work mode with opcode 27.

    Returns {'cmd_ver', 'record', 'mode', ...}. `record` is the raw 52 bytes,
    which is what makes the restore byte-exact rather than a re-derivation
    from the list.
    """
    r = transport.transceive(build_get_structure_data_v1_1(prop))
    out = {'property': prop, 'error': r['error'],
           'error_text': describe_error(r['error']),
           'cmd_ver': None, 'record': b'', 'mode': None, 'warnings': []}
    if r['error']:
        return out
    data = r.get('data', b'')
    if len(data) < 2:
        out['warnings'].append('declared %d bytes, cmdVer needs 2' % len(data))
        return out
    out['cmd_ver'] = int.from_bytes(data[:2], 'little')
    record = data[2:]
    if len(record) < WORK_MODE_RECORD_BYTES:
        out['warnings'].append('record is %d bytes, expected %d'
                               % (len(record), WORK_MODE_RECORD_BYTES))
        return out
    out['record'] = record[:WORK_MODE_RECORD_BYTES]
    decoded, warnings = decode_work_mode_record(out['record'])
    out['mode'] = decoded
    out['warnings'].extend(warnings)
    return out


def write_work_mode(transport, mode, cmd_ver=0,
                    prop=PROP_CURRENT_DEPTH_ALG_MODE):
    """Write one 4034 entry to the current-mode property and report the reply.

    The frame is 66 bytes, so set_cur() would move it to a wide control on its
    own; use_wide_request() is called first only so the control chosen is
    visible in the log rather than decided inside the ioctl path.
    """
    request = build_set_work_mode(mode, prop_id=prop)
    transport.use_wide_request(len(request))
    control = 'sel%s/%s' % (transport.request_selector, transport.request_length)
    r = transport.transceive(request)
    if r['error'] == 0x0003:
        raise DeviceBusy('the unit answered DEVICE_BUSY to the %r write - '
                         'streams or another client are using the unit'
                         % mode['name'])
    return {'request': request, 'control': control, 'error': r['error'],
            'error_text': describe_error(r['error'])}


def read_property_value(transport, prop_id):
    """One GET_PROPERTY of an int property: the value it holds, or None.

    None means unreadable, not zero. `property_values()` is what keeps that
    distinction: the transfer buffer is always the full negotiated length, so a
    property the device does not report would otherwise read as a plausible zero.
    A channel that will not answer is unreadable the same way - this runs inside
    a finally, where raising would replace the status the run is reporting with a
    traceback. tools/pika_state.py audits the same properties the same way.
    """
    from probe_pika_protocol import (  # noqa: PLC0415
        build_get_property, property_values)
    try:
        values = property_values(transport.transceive(build_get_property(prop_id)))
    except XuError:
        return None
    return None if values is None else values[0]


def recheck_mode_pinned_properties(transport, unrestored, log=echo):
    """Re-read what the illumination teardown could not set, once the mode is back.

    Some properties are held by the work mode rather than left set by this run.
    Measured on this unit 2026-11-22: prop 192 answers DEVICE_BUSY to every write
    while the unit is in 'Speckle Scan' and reads 0 by itself once the mode is
    back in 'Laser Lines Scan'. The gates go dark before the mode goes back - the
    order pika_capture uses, state after emitters - so a write refused there says
    the mode was still pinning the property, not that the bench was left lit.
    Reporting the refusal rather than the unit is the difference between a run
    that exits 1 over a clean device and one that says what the device is.

    Returns the properties that still read elsewhere than they were asked for,
    which is the only part of the list the run has to report.
    """
    still = []
    for prop, _held, want in unrestored:
        now = read_property_value(transport, prop)
        if now == want:
            log('  prop %d reads %d again now the mode is back: it was held by '
                'the work mode, not left set by this run' % (prop, now))
        else:
            log('  prop %d still reads %s, asked for %d' % (prop, now, want))
            still.append((prop, now, want))
    return still


def restore_mode(transport, previous, log=echo):
    """Put the mode back from the record read at connect, best-effort.

    Never raises: by the time this runs the caller is already leaving, and a
    restore failure has to be reported rather than replace the reason for
    leaving. An ENODEV here means the unit was unplugged mid-run, which is not
    something a write can fix.
    """
    if not previous or not previous.get('mode'):
        log('  restore: nothing was read from %d, so there is nothing to put '
            'back' % PROP_CURRENT_DEPTH_ALG_MODE)
        return False
    mode = previous['mode']
    try:
        write_work_mode(transport, mode, cmd_ver=previous.get('cmd_ver') or 0)
        check = read_current_mode(transport)
        if check['error']:
            log('  restore: %r written, but re-reading %d failed (%s)'
                % (mode['name'], PROP_CURRENT_DEPTH_ALG_MODE, check['error_text']))
            return False
        ok, why = verify_selection(check, mode)
        log('  restore: %s' % why)
        if not ok:
            return False
        # The first agreement is not the settled state. Measured on this unit
        # (2026-11-22): the read above said 'Laser Lines Scan', the run printed
        # `restored: True` and exited 0, and the state audit run seconds later
        # found the unit back in 'Speckle Scan' - the mode the run had selected.
        # A mode write is still landing when the first GET agrees, so the read
        # is repeated after a settle and the second answer is the one reported.
        time.sleep(RESTORE_CONFIRM_SECONDS)
        settled = read_current_mode(transport)
        if settled['error']:
            log('  restore: %r read back, but the confirming read failed (%s) '
                '- the mode is not confirmed' % (mode['name'],
                                                 settled['error_text']))
            return False
        holds, why_holds = verify_selection(settled, mode)
        if not holds:
            log('  restore: %s - the unit left %r again after the first read '
                'back, so the mode was not put back' % (why_holds,
                                                        mode['name']))
            return False
        log('  restore: still %r %.1f s later'
            % (mode['name'], RESTORE_CONFIRM_SECONDS))
        return True
    except OSError as exc:
        if exc.errno == errno.ENODEV:
            log('  restore: the unit is gone (ENODEV) - nothing left to restore')
        else:
            log('  restore failed: %s' % exc)
        return False
    except SessionError as exc:
        log('  restore: %s' % exc)
        return False


def install_signal_handlers():
    """Turn SIGINT/SIGTERM into an exception so the finally still runs.

    The default SIGINT behaviour is usually survivable, but it only interrupts
    at a bytecode boundary and any cleanup not written BaseException-safe can
    be skipped; SIGTERM has no exception at all, so a plain `kill` would end
    the process with the mode changed and possibly the projector lit.
    """
    def handler(signum, _frame):
        raise Interrupted('caught %s' % signal.Signals(signum).name)

    installed = {}
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            installed[sig] = signal.signal(sig, handler)
        except (ValueError, OSError):
            pass        # not the main thread, or the signal is not available
    return installed


def restore_signal_handlers(installed):
    for sig, previous in installed.items():
        try:
            signal.signal(sig, previous)
        except (ValueError, OSError, TypeError):
            pass


# ---------------------------------------------------------------------------
# One session, with cleanup on every way out
# ---------------------------------------------------------------------------

def stream_evidence(node_pair, fps, frames, skip, log, pgm=None, out=None,
                    interface=None, role=None, illumination=None):
    """Open the infrared function and report what the sensor actually sees.

    Selecting a mode is only worth anything if the pattern reaches the sensor,
    and "the write was accepted" does not prove that. pattern_signature()
    reports measured projections and run lengths - line-like, speckle-like,
    lit, or dark - rather than asserting a mode name from the label written.

    `pgm` writes the brightest frame sampled to that path: the classifier's
    numbers say a frame is not dark, and only the pixels can say what it is.

    `out` writes the whole capture as a `pika_capture.py --out` recording, so
    the run can be re-read by `pika_replay.py`. Without it the session's answer
    to "what does this mode look like" exists only as a live report and cannot
    be worked on offline.

    `illumination` is what the run asked the emitters to do next to what the
    device was actually holding when the stream opened. It goes into the
    manifest because the pattern the frames hold depends on it: the measured
    pattern contribution is 0.79 levels at exposure 200 and 7.19 at 3000, so a
    recording whose exposure is unknown cannot be compared with one whose
    exposure is known.
    """
    from pika_capture import capture, write_recording  # noqa: PLC0415
    from pika_mode_probe import pattern_signature, save_pgm  # noqa: PLC0415

    kept, packets, info = capture(node_pair, ('GREY', 1280, 960), fps,
                                  frames, skip=skip)
    log('  streamed %d frames from %s (%s %dx%d, %d B/frame, %d short)'
        % (len(kept), info['node'], info['fourcc'], info['width'],
           info['height'], info['frame_bytes'], info['short_frames']))
    kinds = {}
    brightest = None
    for _seq, data, _clock in kept:
        signature = pattern_signature(data, info['width'], info['height'])
        kinds[signature['kind']] = kinds.get(signature['kind'], 0) + 1
        if brightest is None or signature['mean'] > brightest[0]:
            brightest = (signature['mean'], data, signature)
    log('  what the sensor saw: %s'
        % (', '.join('%s x%d' % kv for kv in sorted(kinds.items())) or 'nothing'))
    if brightest is not None:
        log('  brightest frame: mean %.1f, max %d, %s'
            % (brightest[0], brightest[2]['max'], brightest[2]['kind']))
        if pgm:
            save_pgm(pgm, brightest[1], info['width'], info['height'])
            log('  wrote %s (brightest frame, mean %.1f)' % (pgm, brightest[0]))
    recording = None
    if out:
        # The live report says what the sensor saw while the run was running;
        # the recording is what lets the same question be asked again offline.
        recording = write_recording(out, interface, role, info, kept, packets,
                                    illumination=illumination)
        log('  wrote %s and manifest.json (%d buffers)' % (recording, len(kept)))
    return {'frames': len(kept), 'kinds': kinds, 'setup': info,
            'brightest_mean': brightest[0] if brightest else None,
            'recording': recording}


def run_session(args, log=echo):
    """Read the modes, select one, optionally stream, always put it back.

    `log` is a parameter rather than a bare print() because the report is the
    tool's product: what a caller - a test, or the next tool to wrap this -
    needs to see is which write went out, whether the unit agreed, and whether
    it was put back.
    """
    result = {'node': args.node, 'status': 'ok', 'wrote': False,
              'verified': False, 'restored': None, 'selected': None,
              'previous': None, 'left_unrestored': None}
    transport = None
    previous = None
    illumination = None
    handlers = install_signal_handlers()
    try:
        transport = XuTransport(args.node)
        transport.get_len()
        transport.transceive(build_heartbeat())

        listing = read_work_modes(transport)
        if not listing['modes']:
            # Measured: a 4034 read straight after another session can come
            # back with no entries at all - the unit is still settling from the
            # previous run's restore, and the plan notes the endpoints going
            # quiet for seconds around a switch. One retry, said out loud,
            # separates that from a unit that genuinely reports no modes.
            log('4034 came back with no work modes; retrying once after 1 s')
            for warning in listing['warnings']:
                log('  warning: %s' % warning)
            time.sleep(1.0)
            listing = read_work_modes(transport)
        modes = listing['modes']
        result['mode_list'] = listing
        if not modes:
            # Nothing can be selected from an empty list, and selecting nothing
            # means nothing was written - which is the safe outcome, not a
            # reason to hand back a traceback.
            result['status'] = 'mode-list-unreadable'
            for warning in listing['warnings']:
                log('  warning: %s' % warning)
            log('4034 still reports no work modes - there is nothing to select '
                'and nothing has been written')
            return result
        log('this unit reports %d work mode%s (%d bytes, complete=%s):'
            % (len(modes), '' if len(modes) == 1 else 's',
               listing['bytes_read'], listing['complete']))
        for mode in modes:
            log('  %-20s optionCode=%-3s checksum=%s'
                % (mode['name'], mode['option_code'], mode['checksum']))
        for warning in listing['warnings']:
            log('  warning: %s' % warning)
        if args.list_only:
            return result

        target = resolve_mode(modes, args.mode)
        result['selected'] = target
        log('asked for %r -> this unit\'s entry %r (checksum %s)'
            % (args.mode, target['name'], target['checksum']))

        previous = read_current_mode(transport)
        result['previous'] = previous
        if previous['error']:
            log('current mode %d: refused (%s) - the restore will have nothing '
                'to put back' % (previous['property'], previous['error_text']))
        else:
            log('current mode: %r (cmdVer %d)'
                % ((previous['mode'] or {}).get('name'), previous['cmd_ver']))

        if args.dry_run:
            request = build_set_work_mode(target)
            log('dry run: would write %d bytes to %d on the narrowest control '
                'that fits: %s' % (len(request), PROP_CURRENT_DEPTH_ALG_MODE,
                                   request.hex()))
            return result

        if needs_write(previous, target):
            written = write_work_mode(transport, target,
                                      cmd_ver=(previous.get('cmd_ver') or 0))
            result['wrote'] = True
            log('wrote %d bytes to %d on %s -> %s'
                % (len(written['request']), PROP_CURRENT_DEPTH_ALG_MODE,
                   written['control'], written['error_text']))
            if written['error']:
                result['status'] = 'write-refused'
                return result

            time.sleep(args.settle)
            check = read_current_mode(transport)
            ok, why = verify_selection(check, target)
            result['verified'] = ok
            result['after'] = check
            log('after %.1f s: %s' % (args.settle, why))
            if not ok:
                result['status'] = 'not-verified'
                return result
        else:
            log('%r is already the current mode - no write sent (a redundant '
                'structure write is what answers DEVICE_BUSY)' % target['name'])
            if not args.capture:
                return result
            # Stream anyway: "what does the sensor see in this mode" is worth
            # asking about a mode the unit is already in, and it is the control
            # for a run that does write. Nothing was written, so the finally
            # has no mode to put back - only the gates, if --lit set any.

        if args.capture:
            from probe_pika_protocol import find_pika_nodes  # noqa: PLC0415
            from pika_capture import (illuminate, illumination_record,  # noqa: PLC0415
                                      pick_function, read_illumination_state)
            interface, node_pair, role = pick_function(find_pika_nodes(), 'de')
            applied = None
            if args.lit:
                # Measured: the mode write alone lights nothing. Thirty frames
                # streamed 12 s after a verified switch to 'Laser Lines Scan'
                # were all dark/ambient. The illumination gates are the only
                # emitters this project has measured, so --lit is how the mode
                # write and the gates get tried together - and the frame
                # classification below is what says whether it worked.
                log('illuminating: preset %r%s'
                    % (args.lit,
                       '' if not args.exposure
                       else ', exposure %d' % args.exposure))
                illumination = illuminate(node_pair['capture'], args.lit,
                                          args.exposure)
                applied = read_illumination_state(illumination[0])
            log('opening the de function (interface %s) %.1f s after the write'
                % (interface, args.settle))
            try:
                result['stream'] = stream_evidence(node_pair, args.fps,
                                                   args.capture, args.skip, log,
                                                   args.pgm, args.out,
                                                   interface, role,
                                                   illumination_record(args.lit,
                                                                      args.exposure,
                                                                      applied))
            except SessionError:
                # SessionError is a RuntimeError, and the outer handler below
                # already knows what to do with it. Only the V4L2 side - which
                # raises bare RuntimeError from pika_capture - is reclassified
                # here; swallowing a protocol error as a stream failure would
                # lose which control the unit refused.
                raise
            except RuntimeError as exc:
                # A stream that will not start is a result the run reports, not
                # a crash it prints. Measured on this unit (2026-11-22): one run
                # in twelve answered no frame at all, and the traceback that came
                # out of it read as a broken tool rather than as a device that
                # did not deliver - and it buried the fact that the gates were
                # still put back by the finally below. The state audit, not this
                # process, is what says whether the unit came out clean.
                result['status'] = 'stream-failed'
                log('  stream failed: %s' % exc)
        return result
    except Interrupted as exc:
        result['status'] = 'interrupted'
        log('%s - cleaning up before exiting' % exc)
        return result
    except DeviceBusy as exc:
        result['status'] = 'device-busy'
        log('%s' % exc)
        return result
    except SessionError as exc:
        # A decode or protocol failure is reported, not raised: the finally
        # below still closes the transport, and a traceback from a tool whose
        # whole job is leaving the device clean reads as if it had not.
        result['status'] = 'session-error'
        log('%s' % exc)
        return result
    except OSError as exc:
        if exc.errno == errno.ENODEV:
            result['status'] = 'device-gone'
            log('the unit left the bus mid-session (ENODEV) - there is nothing '
                'left to restore, and that is not a failure of this tool')
        else:
            result['status'] = 'io-error'
            log('I/O error: %s' % exc)
        return result
    finally:
        restore_signal_handlers(handlers)
        if illumination is not None:
            # Dark first, and by the same rule pika_capture uses: the gates go
            # back to zero, not to whatever was found at connect, so a run that
            # died here cannot hand a lit scanner - and a wrong baseline - to
            # the next one.
            from pika_capture import teardown_illumination  # noqa: PLC0415
            def mark_cleanup_failure(status, detail):
                # Only an otherwise-clean run gets downgraded by the cleanup:
                # a unit that left the bus mid-session fails its teardown too,
                # and calling that 'restore-failed' would blame this tool for
                # the cable, while a refused write already says what went wrong.
                if result['status'] == 'ok':
                    result['status'] = status
                log(detail)

            try:
                unrestored = teardown_illumination(*illumination)
                if unrestored:
                    # The gates are what this tool lit, and the device left some
                    # property elsewhere than it was found. Saying "restored"
                    # over that would be the one lie this tool cannot tell: the
                    # next run reads whatever is left as its own baseline.
                    result['left_unrestored'] = unrestored
                    mark_cleanup_failure(
                        'left-unrestored',
                        'illumination gates NOT all restored: %s' % (unrestored,))
                else:
                    log('illumination gates restored to dark')
            except OSError as exc:
                mark_cleanup_failure('restore-failed',
                                     'illumination teardown failed: %s' % exc)
        if transport is not None:
            try:
                if (result['wrote'] and not args.keep_mode
                        and result['status'] != 'device-gone'):
                    log('putting the unit back the way it was found')
                    result['restored'] = restore_mode(transport, previous, log)
                    if result['restored'] is False and result['status'] == 'ok':
                        # The run did what it was asked and the gates went dark,
                        # but the unit is not in the mode it was found in. That
                        # is the one claim this tool exists to make, so it has to
                        # be a claim it can fail on: measured on this unit, a run
                        # printed `restored: True` and exited 0 with the unit left
                        # in the mode the run had selected.
                        result['status'] = 'mode-not-restored'
                        log('the unit was NOT put back in the mode it was found '
                            'in - run tools/pika_state.py to see where it is')
                    if result['restored'] and result['left_unrestored']:
                        # Only a mode that came back can unpin what it was
                        # holding. A run that failed to restore the mode has no
                        # basis for re-judging the gates, and keeps its warning.
                        result['left_unrestored'] = recheck_mode_pinned_properties(
                            transport, result['left_unrestored'], log)
                        if (not result['left_unrestored']
                                and result['status'] == 'left-unrestored'):
                            result['status'] = 'ok'
                            log('the unit is dark and back in the mode it was '
                                'found in: the refused write was the work mode '
                                'holding its own property')
                elif args.keep_mode and result['wrote']:
                    log('--keep-mode: leaving the unit in %r'
                        % (result['selected'] or {}).get('name'))
            finally:
                # The close is unconditional and in its own finally: a leaked
                # handle on the XU node leaves every later run unable to open
                # the device at all, which reads as a dead scanner rather than
                # as a missed cleanup.
                transport.close()


def find_default_node():
    from probe_pika_protocol import find_pika_nodes  # noqa: PLC0415
    for _interface, pair in sorted(find_pika_nodes().items()):
        if pair.get('capture'):
            return pair['capture']
    raise SessionError('no Creality Pika capture node on the bus')


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--node', default=None,
                    help='a V4L2 node on the Pika (default: the first found)')
    ap.add_argument('--mode', default='laser',
                    help="work mode to select, by this unit's own name or an "
                         "alias (%s)" % ', '.join(sorted(MODE_ALIASES)))
    ap.add_argument('--list', dest='list_only', action='store_true',
                    help='read 4034 and exit without writing anything')
    ap.add_argument('--dry-run', action='store_true',
                    help='read the modes and print the write, do not send it')
    ap.add_argument('--capture', type=int, default=0,
                    help='after selecting, stream this many frames from the '
                         'infrared function and classify what the sensor sees')
    ap.add_argument('--fps', type=int, default=30,
                    help='frame rate to negotiate for --capture')
    ap.add_argument('--skip', type=int, default=8,
                    help='frames to discard as warm-up before classifying')
    ap.add_argument('--settle', type=float, default=SETTLE_SECONDS,
                    help='seconds to leave the unit after the write before '
                         'reading back and streaming. Default %.1f s, which is '
                         'what the app leaves between the write and its first '
                         'bulk bytes; the notes record a ~10 s line-mode '
                         'settle, so raising this is how that is tested'
                         % SETTLE_SECONDS)
    ap.add_argument('--pgm', default=None,
                    help='with --capture, write the brightest streamed frame to '
                         'this PGM path for inspection')
    ap.add_argument('--out', default=None,
                    help='with --capture, write the whole capture as a '
                         'pika_capture.py recording (frames.raw + manifest.json) '
                         'to this directory, so pika_replay.py can read it back')
    ap.add_argument('--keep-mode', action='store_true',
                    help='leave the unit in the selected mode instead of '
                         'restoring what was found at connect')
    ap.add_argument('--lit', default=None, choices=sorted(PRESETS),
                    help='with --capture, apply this illumination preset after '
                         'the mode write, and put the gates back to dark on the '
                         'way out whatever the run does')
    ap.add_argument('--exposure', type=int, default=0,
                    help='IR exposure (%d..%d) to set alongside --lit; 0 leaves '
                         'it alone' % (EXPOSURE_MIN, EXPOSURE_MAX))
    args = ap.parse_args()
    if args.settle < 0:
        ap.error('--settle cannot be negative')
    if args.exposure and not EXPOSURE_MIN <= args.exposure <= EXPOSURE_MAX:
        ap.error('--exposure must be 0 (leave it alone) or %d..%d'
                 % (EXPOSURE_MIN, EXPOSURE_MAX))
    if args.lit and not args.capture:
        # Setting a gate with no stream running is the one thing this tool must
        # not do quietly: nothing would observe it, and the run would end with
        # an emitter lit that the next run reads as its baseline.
        ap.error('--lit needs --capture: without frames there is no evidence '
                 'the emitter is lit, only a gate left set')
    if args.pgm and not args.capture:
        ap.error('--pgm needs --capture: there is no frame to write otherwise')
    if args.out and not args.capture:
        ap.error('--out needs --capture: there is nothing streamed to record '
                 'otherwise, and a directory with no buffers in it reads as a '
                 'capture rather than as a mistake')
    if args.lit and args.skip < WARMUP_FRAMES:
        args.skip = WARMUP_FRAMES
        print('  --lit: raising --skip to %d (measured projector warm-up)'
              % args.skip)
    if args.node is None:
        try:
            args.node = find_default_node()
        except SessionError as exc:
            print(exc, file=sys.stderr)
            return 2
    result = run_session(args)
    print('\nstatus: %s' % result['status'])
    if result['wrote']:
        print('wrote: yes  verified: %s  restored: %s'
              % (result['verified'], result['restored']))
    return 0 if result['status'] == 'ok' else 1


if __name__ == '__main__':
    raise SystemExit(main())




