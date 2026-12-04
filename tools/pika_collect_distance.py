#!/usr/bin/env python3
"""Walk the bench through the distance sweep the scene fit needs.

Why this exists
---------------
`pika_scene.py --fit` needs runs at several *different* distances, each with a
closed-gate control of the same scene, each labelled with the distance the tape
measure said. That is the only way the fit can be wrong rather than merely
consistent, and it is the half of milestone 4 the bench has not done: every
`lines1000-*` recording on this desk sits at one 200 mm placement, which groups
into lines and fits into nothing.

The commands are not the hard part. The numbers are. A `--distance-mm 200` typed
from memory when the target actually stood at 213 mm is a data point no
downstream check can find: the fit divides by it, the slope comes out smooth, and
the holdout inherits the error. So this tool asks for the number off the tape
rather than off the plan, and records both - what was asked for and what was
measured - beside every capture.

One placement, in order
-----------------------
  1. The unit is audited first (`pika_state.py`). A gate left lit by an earlier
     run is in both the control and the lit run, and the subtraction takes the
     projector out of the pattern along with it.
  2. The prompt says where to put the target and waits. Between placements the
     unit is dark: every capture is its own `pika_session.py` run, and each one
     puts the gates back to zero in its `finally`.
  3. The measured distance is typed in. It has to be a positive finite number,
     and for a training placement it has to be at least `--min-separation-mm`
     away from every other training distance: two runs at one distance say
     nothing about where the line goes as the target moves.
  4. A closed-gate control run (`--lit off`) and then a lit run (`--lit
     line-mode-0`) at the same exposure. `line-mode-0` is what the bench has
     actually measured seven lines with; `192=6` on its own throws nothing.
  5. The lit run is measured against its control and written as scene.json, and
     the summary is checked before the next placement is asked for: line-like
     shape, traced lines present, the control actually dark, the projector
     actually contributing, the same axis and the same set of lines as the
     placements before it. A sweep the fit will refuse at the end is caught here,
     while the rig is still set up and the target is still in the room.
  6. The run's illumination read-back is compared with the first placement's.
     Runs at different settings are different experiments and the fit refuses
     them; learning that after five placements is five placements wasted.

Repeats
-------
`--repeats N` puts a second (and third) capture of every placement in the plan,
labelled `-r2`, `-r3`. Nothing moves for those: the same target, in the same
clamp, at the same tape reading, captured again. The gap between the two readings
is the error bar every distance number in the sweep inherits - without it the
holdout error is one draw, and there is no way to say whether 2.5 mm is the rig
or the toolchain. An empty line at a repeat means "no repeat for this placement":
the sweep carries on and the fit reports no repeatability.

Resume
------
Every placement is written to `<session>/collect.json` as it finishes, so an
interrupted sweep resumes where it stopped instead of asking the bench to
remember. A finished placement is not captured again unless `--overwrite`.

Exit codes
----------
    0  every placement captured, and the fit came back 'validated'
    1  a capture or measurement failed, or the sweep was stopped partway
    2  there is no unit to ask, or the arguments are not a sweep
    3  the sweep is complete and the fit was not validated
"""
import argparse
import json
import math
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SESSION_TOOL = os.path.join(HERE, 'pika_session.py')
SCENE_TOOL = os.path.join(HERE, 'pika_scene.py')
STATE_TOOL = os.path.join(HERE, 'pika_state.py')
MANIFEST_NAME = 'collect.json'

#: The sweep the plan asks for: three distances to fit through, one held out of
#: it, and one beyond it to show whether the line keeps holding outside the range.
DEFAULT_DISTANCES = [150.0, 175.0, 200.0, 250.0, 300.0]
DEFAULT_HOLDOUT_MM = 250.0
#: The acceptance the milestone is judged against, fixed here rather than chosen
#: after the error is printed.
DEFAULT_MAX_ERROR_MM = 10.0
DEFAULT_EXPOSURE = 1000
#: Measured on this unit: 192=0 with gate 3 open throws the seven vertical lines.
DEFAULT_PRESET = 'line-mode-0'
DEFAULT_FRAMES = 32
DEFAULT_SKIP = 10
DEFAULT_FPS = 30

#: How far the typed distance may sit from the requested one before the operator
#: has to say the rig really is there. A large deviation is not a typo, but it is
#: a sweep that no longer spans what was asked for.
TAPE_TOLERANCE_MM = 15.0
#: Two training distances closer than this are one distance for fitting purposes.
MIN_SEPARATION_MM = 5.0
#: A closed-gate control whose mean difference is above this is not dark: the
#: gates were not shut, and the subtraction is then taking the projector out.
DARK_CONTROL_MAX = 5.0
#: A lit run whose difference correlates this strongly with the closed-gate
#: control is the sensor's standing offset, not the projector.
CONTROL_CORRELATION_MAX = 0.95
#: What fraction of the frame may sit at the clip before the run is refused: a
#: clipped pixel has no centroid, and the level it stands for is unknown.
CLIPPED_FRACTION_MAX = 0.005


def parse_args(argv=None):
    ap = argparse.ArgumentParser(
        description=__doc__.splitlines()[0],
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--session', default='captures/m4', metavar='DIR',
                    help='directory to collect the sweep into (default '
                         '%(default)s); each placement becomes a recording '
                         'directory and a scene.json inside it')
    ap.add_argument('--distances', type=float, nargs='+',
                    default=list(DEFAULT_DISTANCES), metavar='MM',
                    help='the placements to walk through, in the order the '
                         'bench should do them (default %s)'
                         % ' '.join('%g' % d for d in DEFAULT_DISTANCES))
    ap.add_argument('--holdout-mm', type=float, default=DEFAULT_HOLDOUT_MM,
                    metavar='MM',
                    help='the distance to keep out of the fit and recover from '
                         'it; it still has to be one of --distances, because a '
                         'holdout that was never captured is a fit that was '
                         'never scored (default %g)' % DEFAULT_HOLDOUT_MM)
    ap.add_argument('--max-error-mm', type=float, default=DEFAULT_MAX_ERROR_MM,
                    metavar='MM',
                    help='how far the recovered holdout may sit from the tape '
                         'and still count as recovered. Fixed before the sweep, '
                         'not chosen after the error is printed (default %g)'
                         % DEFAULT_MAX_ERROR_MM)
    ap.add_argument('--repeats', type=int, default=1, metavar='N',
                    help='extra captures of each placement, to put an error bar '
                         'on the sweep rather than leave the holdout error as '
                         'one draw (default %(default)s)')
    ap.add_argument('--preset', default=DEFAULT_PRESET,
                    help='illumination preset for the lit runs (default '
                         '%(default)s)')
    ap.add_argument('--exposure', type=int, default=DEFAULT_EXPOSURE,
                    help='IR exposure for the control and the lit run alike, so '
                         'the subtraction is a subtraction (default %(default)s)')
    ap.add_argument('--frames', type=int, default=DEFAULT_FRAMES,
                    help='frames to stream per capture (default %(default)s)')
    ap.add_argument('--skip', type=int, default=DEFAULT_SKIP,
                    help='frames to discard as warm-up per capture (default '
                         '%(default)s)')
    ap.add_argument('--fps', type=int, default=DEFAULT_FPS,
                    help='frame rate to negotiate (default %(default)s)')
    ap.add_argument('--node', default=None,
                    help="the unit's control node; found if not given")
    ap.add_argument('--tape-tolerance-mm', type=float,
                    default=TAPE_TOLERANCE_MM, metavar='MM',
                    help='how far a typed distance may sit from the requested '
                         'placement before it is asked for again (default '
                         '%(default)s)')
    ap.add_argument('--min-separation-mm', type=float,
                    default=MIN_SEPARATION_MM, metavar='MM',
                    help='the least distance between two training placements '
                         '(default %(default)s)')
    ap.add_argument('--overwrite', action='store_true',
                    help='capture a placement again even if this session '
                         'already has it finished')
    ap.add_argument('--skip-state-check', action='store_true',
                    help='do not audit the unit before starting (the audit is '
                         'what says a previous run did not leave a gate lit)')
    ap.add_argument('--yes', action='store_true',
                    help='skip the setup checklist prompt; the measured '
                         'distances are still asked for, because they are what '
                         'the fit is made of')
    ap.add_argument('--plan-only', action='store_true',
                    help='print the placements and stop: no unit is opened and '
                         'nothing is written')
    ap.add_argument('--dry-run', action='store_true',
                    help='print the commands each placement would run and stop')
    return ap.parse_args(argv)


def same_mm(first, second):
    """Whether two labels name one placement.

    Distances are typed by hand, so 250 and 250.0 are one placement and an exact
    float compare must not keep them apart.
    """
    if first is None or second is None:
        return False
    return math.isclose(float(first), float(second), rel_tol=1e-9, abs_tol=1e-6)


def parse_distance(text):
    """A distance the tape could have said, or None.

    The fit divides by this number, so a zero is a crash and a negative or a nan
    is a slope with the wrong sign. All three are one keystroke away at a bench
    where the hands are holding a target, which is where they get caught.
    """
    if text is None:
        return None
    try:
        value = float(str(text).strip())
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value) or value <= 0.0:
        return None
    return value


def placement_plan(distances, holdout_mm=None, repeats=0):
    """The placements to walk through, in the order the bench should do them.

    The holdout is kept out of the fit by `pika_scene.py --fit`, not by being
    left uncaptured: it still gets a control, a lit run and a distance typed off
    the tape, because a distance the operator guessed is not a check on anything.
    """
    plan = []
    for distance in distances:
        role = 'holdout' if same_mm(distance, holdout_mm) else 'train'
        for repeat in range(1 + max(0, int(repeats))):
            plan.append({
                'requested_mm': float(distance), 'role': role, 'repeat': repeat,
                'label': 'flat-%gmm%s' % (
                    distance, '' if repeat == 0 else '-r%d' % (repeat + 1))})
    return plan


def sweep_problems(distances, holdout_mm, max_error_mm, repeats):
    """Why these arguments are not a sweep, as a list of sentences.

    Checked here rather than left to the fit at the end: the expensive part of a
    sweep is the bench, and an argument that cannot produce a fit should say so
    before the target is clamped down.
    """
    problems = []
    if not distances:
        problems.append('no distances were given: there is nothing to place')
    if len(set(round(float(d), 3) for d in distances)) != len(distances):
        problems.append('--distances repeats one distance; two runs at one '
                        'distance say nothing about where the line goes as the '
                        'target moves')
    for distance in distances:
        if parse_distance(distance) is None:
            problems.append('--distances carries %r, which is not a positive, '
                            'finite number of millimetres' % (distance,))
    if parse_distance(holdout_mm) is None:
        problems.append('--holdout-mm %r is not a distance' % (holdout_mm,))
    elif not any(same_mm(distance, holdout_mm) for distance in distances):
        problems.append('--holdout-mm %g is not one of --distances, so no run '
                        'would be taken at it and the fit would never be scored'
                        % holdout_mm)
    if max_error_mm is None or not math.isfinite(float(max_error_mm)) \
            or float(max_error_mm) < 0.0:
        problems.append('--max-error-mm %r is not a tolerance' % (max_error_mm,))
    if int(repeats) < 0:
        problems.append('--repeats cannot be negative')
    training = [distance for distance in distances
                if not same_mm(distance, holdout_mm)]
    if len(training) < 2:
        problems.append('only %d training distance(s): a line needs two or more '
                        'distances to go through' % len(training))
    return problems


def distance_problems(distance, placement, captured, min_separation,
                      tape_tolerance):
    """Why this measured distance cannot go into the sweep, as a list.

    A repeat of one placement is the same distance twice and is not a clash; two
    *different* training placements that land within `min_separation` of each
    other are, because the fit would then be going through distances it cannot
    tell apart. A typed distance far from the requested one is not a typo - the
    rig may genuinely be there - but it is a sweep that no longer spans what was
    asked for, so it is said out loud and confirmed rather than accepted quietly.
    """
    problems = []
    if abs(distance - placement['requested_mm']) > tape_tolerance:
        problems.append('%g mm is more than %g mm from the %g mm this placement '
                        'asked for'
                        % (distance, tape_tolerance, placement['requested_mm']))
    if placement['role'] == 'train':
        for other in captured:
            if other.get('role') != 'train':
                continue
            if other.get('measured_mm') is None:
                continue
            # The placement this one repeats, and any other repeat of it: one
            # target, one clamp, one distance - which is what a repeat is for.
            # Matched on the requested placement rather than the label, because
            # `-r2` is not the label of the placement it repeats: matching on
            # labels never fires, and the operator is told that the only correct
            # answer at a repeat is a clash.
            if same_mm(other.get('requested_mm'), placement['requested_mm']):
                continue
            if abs(other['measured_mm'] - distance) < min_separation:
                problems.append('%g mm is within %g mm of %s, already captured '
                                'at %g mm'
                                % (distance, min_separation, other['label'],
                                   other['measured_mm']))
    return problems


#: What the operator typed instead of a distance.
STOP = object()
SKIP = object()

SETUP_CHECKLIST = """Before the first placement:
  - the target is a flat matte card, clamped to the rig, square to the unit
  - the rig measures from one reference plane every time, and the tape reads
    millimetres to at least half a millimetre
  - nothing else moves between placements: not the unit, not the lamp, not the
    clamp - only the target's distance
  - the unit is dark and in the mode it was found in, which the audit below is
    what says
The unit emits nothing while you answer: every capture is its own session run
and puts the gates back to dark on the way out whatever it does."""


def first_reading(captured, placement):
    """The capture this repeat is a second reading of, if the sweep has one.

    Matched on the requested placement, not the label: `-r2` belongs to the same
    target in the same clamp as the placement it is named after, and the pair of
    them is one measurement taken twice rather than two measurements.
    """
    for entry in captured:
        if (entry.get('role') == placement['role']
                and entry.get('measured_mm') is not None
                and same_mm(entry.get('requested_mm'),
                            placement['requested_mm'])
                and int(entry.get('repeat') or 0) < int(placement['repeat'])):
            return entry
    return None


def ask_line(ask, prompt):
    """One answer, with the end of the input read as a request to stop.

    The sweep is usually driven by a person at a keyboard, but it is also driven
    through a pipe, and a session whose answers run out is a session that is not
    going to be finished. Reading the end of the input as "q" stops it in the
    same words the operator would have typed; a traceback over the same event
    buries the record of what was already captured.
    """
    try:
        return str(ask(prompt)).strip()
    except EOFError:
        return 'q'


def ask_measured(placement, captured, args, ask, log, taken_now=None):
    """The distance the tape says for one placement, or STOP or SKIP.

    Asked, not assumed. The number the fit divides by is the distance the target
    actually stood at; the requested placement is only where the rig was aimed,
    and recording it as though it were the measurement is exactly the
    false-precision this sweep exists to avoid.

    A repeat is asked for in different words, because the bench does something
    different with it: nothing. Left with the same prompt as a fresh placement,
    `flat-150mm-r2` reads as "go and put the target back at 150 mm", which invites
    the operator to move something that was not meant to move - or to give up on
    the repeat, which is the error bar the sweep then does not have.

    `taken_now` says which placements this run captured itself. A repeat of a
    placement captured in an earlier run cannot be a second reading of one
    placement - the target has been taken off the rig and put back since - so it
    is asked for as a re-setting, and said to be one. Two numbers out of the same
    directory that mean different things is how a bench starts believing figures
    it has no business believing.
    """
    taken_now = taken_now or set()
    log('')
    log('%s - %s' % (placement['label'],
                     'held out of the fit and recovered from it'
                     if placement['role'] == 'holdout'
                     else 'fitted through'))
    if placement['repeat']:
        original = first_reading(captured, placement)
        named = original['label'] if original else 'the placement before it'
        if original and original['label'] in taken_now:
            log('  Repeat %d of %s: the target does NOT move.'
                % (placement['repeat'] + 1, named))
            log('  Do not unclamp, re-aim or re-tape anything. This is a second '
                'reading of one placement, and the gap between the two readings '
                'is the error bar on every distance number in this sweep.')
            log('  Type what you typed for %s (%g mm), unless you took the tape '
                'to the rig again.' % (named, original['measured_mm']))
        else:
            log('  Repeat %d of %s, asked for in a later run than that capture: '
                'the target has come off the rig since, so this cannot be a '
                'second reading of one placement.'
                % (placement['repeat'] + 1, named))
            log('  Put it back at %s and clamp it the way it was clamped before, '
                'then read the tape. The gap that produces includes how well the '
                'target goes back, which is a wider bar than a back-to-back '
                'repeat; the fit reports both in the same place, and only the '
                'back-to-back one is the toolchain on its own.'
                % ('%g mm' % original['measured_mm'] if original
                   else 'the distance this placement asks for'))
        log('  An empty line means no repeat for this placement: the sweep loses '
            'the error bar on it and carries on. q stops the sweep.')
    else:
        log('  Put the target at %g mm, clamp it down, then read the tape.'
            % placement['requested_mm'])
        log('  Type the measured millimetres. An empty line skips this placement; '
            "q stops the sweep.")
    while True:
        answer = ask_line(ask, '  measured mm > ')
        if answer.lower() in ('q', 'quit', 'stop'):
            return STOP
        if answer == '':
            return SKIP
        distance = parse_distance(answer)
        if distance is None:
            log('  %r is not a distance: type a positive, finite number of '
                'millimetres, like 175 or 174.5' % answer)
            continue
        problems = distance_problems(distance, placement, captured,
                                     args.min_separation_mm,
                                     args.tape_tolerance_mm)
        if not problems:
            return distance
        for problem in problems:
            log('  %s' % problem)
        again = ask_line(ask, '  type it again, or y to take it anyway > ')
        if again.lower() in ('y', 'yes'):
            log('  taken, with the problem above recorded beside it')
            return distance


def ask_tape(placement, args, ask, log):
    """The tape reading that belongs to a capture already on disk.

    The bench prompt asks for a target to be put down and clamped. This one is
    already down, already clamped when it was captured, and already in the can;
    the only thing missing is the number that went with it, so asking for the
    placement again would send someone back to the rig for a number that is
    either written down somewhere or gone.
    """
    log('  the frames of this placement are already on disk, and the sweep '
        'record does not say what the tape said for them. Type that reading - '
        'the target does not move and the emitters do not run. An empty line '
        'leaves this placement out of the sweep; q stops the sweep.')
    while True:
        answer = ask_line(ask, '  tape mm > ')
        if answer.lower() in ('q', 'quit', 'stop'):
            return STOP
        if answer == '':
            return SKIP
        distance = parse_distance(answer)
        if distance is None:
            log('  %r is not a distance: type a positive, finite number of '
                'millimetres, like 175 or 174.5' % answer)
            continue
        if abs(distance - placement['requested_mm']) > args.tape_tolerance_mm:
            log('  %g mm is %g mm away from the %g mm this capture was taken '
                'for; that is recorded as a deviation, not argued about'
                % (distance, distance - placement['requested_mm'],
                   placement['requested_mm']))
        return distance


def session_command(args, out_dir, lit):
    """One capture: mode select, gates, stream, restore - in one process.

    `pika_session.py` rather than `pika_capture.py`, because it is the tool that
    selects the unit's own 'Laser Lines Scan' entry, verifies the write, and puts
    both the mode and the gates back whatever the run does. A sweep that leaves
    the unit in the laser mode changes what the next run finds there.
    """
    cmd = [sys.executable, SESSION_TOOL, '--mode', 'laser',
           '--capture', str(args.frames), '--skip', str(args.skip),
           '--fps', str(args.fps), '--lit', lit, '--out', out_dir]
    if args.exposure:
        cmd += ['--exposure', str(args.exposure)]
    if args.node:
        cmd += ['--node', args.node]
    return cmd


def scene_command(recording, control, distance_mm, label):
    """Measure one lit recording against its own closed-gate control."""
    return [sys.executable, SCENE_TOOL, recording, '--control', control,
            '--distance-mm', '%g' % float(distance_mm), '--label', label,
            '--write', '--json']


def fit_command(session_dir, placements, args):
    """The fit over everything the sweep captured, scored against the holdout."""
    return ([sys.executable, SCENE_TOOL, '--fit']
            + [os.path.join(session_dir, entry['label'], 'scene.json')
               for entry in placements]
            + ['--holdout-mm', '%g' % args.holdout_mm,
               '--max-error-mm', '%g' % args.max_error_mm, '--json'])


def run_command(cmd, log=print, timeout=900):
    """Run one tool invocation, echoing it, and hand back (code, output).

    The command is printed because this script's product is a bench record: the
    next person needs to see what ran, not what was meant to run. On success only
    stdout comes back, because the caller parses it as JSON; a failure brings the
    diagnostics along too, because that is the only place they are written.
    """
    log('$ %s' % ' '.join(cmd))
    try:
        done = subprocess.run(cmd, capture_output=True, text=True,
                              timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        return 1, '%s' % exc
    if done.returncode == 0:
        return 0, (done.stdout or '').strip()
    return done.returncode, ((done.stdout or '') + '\n'
                             + (done.stderr or '')).strip()


def read_illumination(recording_dir):
    """What the device held during one capture, from that capture's manifest.

    The fit compares this across runs and refuses a sweep whose settings moved.
    Reading it here is what turns that into a message at the second placement
    instead of a verdict after the fifth.
    """
    try:
        with open(os.path.join(recording_dir, 'manifest.json')) as handle:
            return json.load(handle).get('illumination') or {}
    except (OSError, ValueError):
        return {}


def check_control(summary):
    """Whether the closed-gate control of one run was actually dark.

    A control with the gates open is not a control: subtracting it takes the
    projector out of the pattern and leaves the sensor's own standing difference
    labelled as a measurement.
    """
    control = summary.get('control')
    if not control:
        return ['the run was measured without a closed-gate control, so the '
                'standing difference between the two tagged buffers is still '
                'inside the pattern being fitted']
    if control.get('mean') is None:
        return ['the control delivered no difference to subtract']
    if control['mean'] > DARK_CONTROL_MAX:
        return ['the closed-gate control is not dark: its mean difference is '
                '%.2f levels, over the %.1f allowed. The gates were not shut, '
                'and the subtraction takes the projector out of the pattern '
                'along with it' % (control['mean'], DARK_CONTROL_MAX)]
    return []


def check_lit(summary, previous=None):
    """Whether one lit capture is usable as a distance data point.

    `previous` is the last placement that passed: the axis has to agree with
    it, because a row and a column are not two readings of one quantity. The
    traced line count is deliberately not gated here. It used to be, on the
    claim that the fit refuses a sweep whose runs count differently; measured
    on 2026-12-05 that claim is false for the fit that runs now - a sweep
    whose 250 mm run traced 8 tracks against 7 at 150 and 200 fitted and
    scored through position-based identity decoding. The count is still
    reported at the placement, because an aiming slip and a fan set drifting
    across the frame edge look the same from the frame, and the operator can
    decide to retake one run while still at the rig.
    """
    problems = list(check_control(summary))
    shape = summary.get('shape') or {}
    if not shape.get('line_like'):
        problems.append('the pattern is not line-like (%s): a row matched across '
                        'a field of blobs is a match between grains of one '
                        'field, and a straight line through those is arithmetic, '
                        'not triangulation' % shape.get('note', 'see shape'))
    tracks = summary.get('tracks') or []
    if not tracks:
        problems.append('no line was traced, so there is no position to fit')
    if int(summary.get('observations') or 0) < 2:
        problems.append('only %s lit/ambient pair(s) paired in the run: a '
                        'position read once has nothing to agree with'
                        % summary.get('observations'))
    pixels = int(summary.get('width') or 0) * int(summary.get('height') or 0)
    clipped = int(summary.get('lit_clipped_pixels') or 0)
    if pixels and clipped > CLIPPED_FRACTION_MAX * pixels:
        problems.append('%.3f%% of the lit pixels are at the clip: a clipped '
                        'pixel has no centroid and the level it stands for is '
                        'unknown, so lower the exposure'
                        % (100.0 * clipped / pixels))
    correlation = (summary.get('control') or {}).get('correlation')
    if correlation is not None and correlation >= CONTROL_CORRELATION_MAX:
        problems.append("the lit difference correlates %.2f with the closed-gate "
                        "control: what this run measured is the sensor's "
                        "standing offset, not the projector" % correlation)
    if previous:
        if (previous.get('axis') and summary.get('line_axis')
                and summary['line_axis'] != previous['axis']):
            problems.append('the lines run %s here and %s in %s: a column and a '
                            'row are not two readings of one quantity, and the '
                            'fit refuses a sweep that mixes them'
                            % (summary['line_axis'], previous['axis'],
                               previous['label']))
    return problems


def settings_problem(record, first):
    """Why one capture was not taken under the settings the sweep started with.

    A distance fit assumes the only thing that moved between runs is where the
    target stands. Exposure and the gate writes change what the pattern looks
    like on the sensor, so a sweep that drifts mid-way is two experiments and the
    fit refuses them - which is why it is caught here, at the placement that
    caused it, rather than in the verdict afterwards.
    """
    if not record or not first:
        return None

    def signature(entry):
        return json.dumps({'preset': entry.get('preset'),
                           'as_read_back': entry.get('as_read_back') or {}},
                          sort_keys=True)

    if signature(record) == signature(first):
        return None
    return ('this run was taken under different device settings than the first '
            'placement (%s vs %s). The fit refuses runs at different settings, '
            'so the sweep has to be taken again without touching exposure or '
            'the gates' % (signature(record), signature(first)))


def load_session(session_dir):
    """The record of a sweep already under way, or None if there is none."""
    try:
        with open(os.path.join(session_dir, MANIFEST_NAME)) as handle:
            manifest = json.load(handle)
    except (OSError, ValueError):
        return None
    return manifest if isinstance(manifest, dict) else None


def save_session(session_dir, manifest):
    """Write the sweep record, through a temporary file and a rename.

    A sweep interrupted mid-write would otherwise leave a truncated manifest, and
    the resume that follows would read it as "nothing captured yet" and start
    asking again for placements that are already in the can.
    """
    os.makedirs(session_dir, exist_ok=True)
    path = os.path.join(session_dir, MANIFEST_NAME)
    temporary = path + '.tmp'
    with open(temporary, 'w') as handle:
        json.dump(manifest, handle, indent=1)
    os.replace(temporary, path)
    return path


def run_fit(args, captured, log, run_fn):
    """The fit over everything captured, and what it may be believed for.

    The exit code is `pika_scene.py`'s own, so the sweep's verdict is the same
    number a script would see from running the fit by hand: 0 only for a holdout
    recovered inside the tolerance fixed before the sweep started.
    """
    code, out = run_fn(fit_command(args.session, captured, args))
    try:
        fit = json.loads(out)
    except ValueError:
        log(out)
        return code, None
    try:
        # The report is the fit tool's own words, not a paraphrase of them: the
        # verdict line is what the operator reads and what the exit code is for.
        from pika_scene import format_fit  # noqa: PLC0415
        format_fit(fit, log=log)
    except ImportError:
        log(json.dumps(fit, indent=1))
    if code:
        log('  note: this is the legacy single-camera scene fit, a '
            'consistency check over ranks. A per-camera sweep is gated '
            'by its own fit instead: pika_depth.py --calibrate '
            '<captures> --per-camera --tracer curves (see the bench '
            'procedure for the pinned options).')
    return code, fit


def record_placement(manifest, placement, status, measured_mm=None,
                     problems=None, summary=None, recording=None,
                     control=None, illumination=None):
    """One placement's line in the sweep record - replaced, not appended.

    Replaced because a resume re-walks every placement in the plan: a second pass
    over one already captured has to overwrite its entry rather than sit beside it
    as a second answer for the same placement. Both the requested placement and
    the measured distance are kept, because the difference between them is a fact
    about the rig that no later tool can recover.
    """
    entry = {
        'label': placement['label'],
        'requested_mm': placement['requested_mm'],
        'measured_mm': measured_mm,
        'deviation_mm': (round(measured_mm - placement['requested_mm'], 3)
                         if measured_mm is not None else None),
        'role': placement['role'],
        'repeat': placement['repeat'],
        'status': status,
        'problems': list(problems or []),
        'recording': recording,
        'control': control,
        'scene': (os.path.join(recording, 'scene.json') if recording else None),
        'illumination': illumination or {},
    }
    if summary:
        control_note = summary.get('control') or {}
        entry.update({
            'axis': summary.get('line_axis'),
            'tracks': len(summary.get('tracks') or []),
            'observations': summary.get('observations'),
            'pattern_mean': summary.get('pattern_mean'),
            'control_mean': control_note.get('mean'),
            'control_correlation': control_note.get('correlation'),
            'line_like': (summary.get('shape') or {}).get('line_like'),
        })
    entries = manifest.setdefault('placements', [])
    for index, existing in enumerate(entries):
        if existing.get('label') == placement['label']:
            entries[index] = entry
            return entry
    entries.append(entry)
    return entry


def done_entry(manifest, label):
    """The finished capture for one placement label, if this session has one."""
    for entry in manifest.get('placements') or []:
        if entry.get('label') == label and entry.get('status') == 'done':
            return entry
    return None


def entry_for(manifest, label):
    """Whatever the sweep record says about one label, under any status.

    `done_entry` answers "is this placement in the can". This answers "has this
    placement been tried at all", which is what a skip has to know before it is
    allowed to write over a record.
    """
    for entry in manifest.get('placements') or []:
        if entry.get('label') == label:
            return entry
    return None


def frames_on_disk(args, label):
    """Whether one placement's frames are already sitting in the session.

    The frames and the measurement of them are two different purchases: the
    frames cost the bench - the target, the clamp, the tape, the emitters - and
    the measurement costs a second. Anything with both a lit run and its control
    on disk can be measured again without the bench, which is what makes a
    refusal that came from the tool fixable without going back to the rig.
    """
    for directory in (os.path.join(args.session, label),
                      os.path.join(args.session, label) + '-control'):
        if not os.path.exists(os.path.join(directory, 'frames.raw')):
            return False
    return True


def capture_one(args, placement, measured, previous, first_illumination,
                log, run_fn):
    """One placement: control, lit run, then the measurement of both.

    Returns (status, problems, summary, recording, control, illumination). The
    order is not incidental: the control is taken first and the lit run second,
    with the unit dark in between, so the two see the same scene rather than the
    scene and then the scene as the emitters left it.
    """
    recording = os.path.join(args.session, placement['label'])
    control = recording + '-control'
    for out_dir, lit in ((control, 'off'), (recording, args.preset)):
        code, out = run_fn(session_command(args, out_dir, lit))
        if code != 0:
            log(out)
            return ('failed', ['the capture into %s did not complete (exit %d)'
                               % (out_dir, code)], None, recording, control,
                    read_illumination(recording))
    return measure_one(args, placement, measured, previous, first_illumination,
                       log, run_fn)


def measure_one(args, placement, measured, previous, first_illumination,
                log, run_fn):
    """Measure one placement's frames, already on disk, and whether it holds up.

    The measurement is the half that can be redone for free. A placement the
    measurement refused is therefore not a placement that has to be captured
    again, and re-measuring everything on disk is what keeps a resumed sweep
    comparable with itself: the counts the fit checks are the ones the code
    running now reads, not the ones some earlier version wrote down.
    """
    recording = os.path.join(args.session, placement['label'])
    control = recording + '-control'
    code, out = run_fn(scene_command(recording, control, measured,
                                     placement['label']))
    if code != 0:
        log(out)
        return ('failed', ['measuring %s against its control failed (exit %d)'
                           % (recording, code)], None, recording, control,
                read_illumination(recording))
    try:
        summary = json.loads(out)
    except ValueError:
        return ('failed', ['the measurement of %s came back as something that '
                           'is not a scene summary' % recording], None,
                recording, control, read_illumination(recording))
    problems = check_lit(summary, previous)
    illumination = read_illumination(recording)
    drift = settings_problem(illumination, first_illumination)
    if drift:
        problems.append(drift)
    return ('done' if not problems else 'rejected'), problems, summary, \
        recording, control, illumination


def needs_bench(manifest, args, placement):
    """Whether one placement still has to be captured rather than measured.

    The state check and the setup checklist are both about the unit: a gate left
    lit poisons the next control run, and the checklist is what gets the target
    in front of it. Neither is needed for a placement whose frames are already
    on disk, and asking for them there is how a re-measure turns into a trip
    back to the rig.
    """
    if args.overwrite:
        return True
    if frames_on_disk(args, placement['label']):
        return False
    return not done_entry(manifest, placement['label'])


def main(argv=None, ask=input, log=print, run_fn=None):
    """Walk the bench through the sweep and hand the result to the fit.

    `ask`, `log` and `run_fn` are arguments rather than globals for the same
    reason the fit's `log` is: the only way to test a tool that drives a bench is
    to answer it and watch it without a bench.
    """
    args = parse_args(argv)
    run_fn = run_fn or run_command
    problems = sweep_problems(args.distances, args.holdout_mm,
                              args.max_error_mm, args.repeats)
    if problems:
        for problem in problems:
            log('ERROR: %s' % problem)
        return 2
    plan = placement_plan(args.distances, args.holdout_mm, args.repeats)
    log('placements: %s' % ', '.join(
        '%s%s' % (entry['label'], '' if entry['role'] == 'train'
                  else ' (holdout)') for entry in plan))
    log('fit through the rest, recover %g mm from it, accept it to within %g mm'
        % (args.holdout_mm, args.max_error_mm))
    if any(entry['repeat'] for entry in plan):
        log('the -rN placements are second captures of the placement above them: '
            'the target does not move, and the gap between the two readings is '
            'the error bar on every distance in this sweep')
    if args.plan_only:
        for entry in plan:
            log('  %-16s %s' % (entry['label'], entry['role']))
        return 0
    for tool in (SESSION_TOOL, SCENE_TOOL):
        if not os.path.exists(tool):
            log('ERROR: %s is not there, and this sweep is built out of it'
                % tool)
            return 2
    manifest = load_session(args.session) or {}
    if manifest.get('placements'):
        log('resuming %s: %d placement(s) already captured'
            % (args.session, sum(1 for entry in manifest['placements']
                                 if entry.get('status') == 'done')))
    for placement in plan:
        # A capture on disk that this sweep is not going to use is the most
        # expensive confusion available at a bench: the rig was set up, the
        # emitters ran, and the fit will never see any of it. Said here, before
        # anything is asked for, rather than left for whoever reads the
        # directory afterwards.
        if done_entry(manifest, placement['label']):
            continue
        if frames_on_disk(args, placement['label']) and not args.overwrite:
            # Not an orphan after all: a placement whose frames are on disk is
            # measured again from them, so the capture is going into the fit.
            continue
        scene = os.path.join(args.session, placement['label'], 'scene.json')
        if not os.path.exists(scene):
            continue
        earlier = entry_for(manifest, placement['label'])
        log('WARNING: %s has a measurement on disk (%s)%s, and this sweep will '
            'not fit it. --overwrite takes it again; leaving it out means the '
            'capture was paid for and never used'
            % (placement['label'], scene,
               ' - the record says %s' % earlier['status'] if earlier else ''))
    # The tolerance is fixed before the sweep, so resuming with a different one
    # is moving the goal posts after seeing the error. The recorded value wins,
    # and says so out loud.
    if manifest.get('max_error_mm') is not None and not math.isclose(
            float(manifest['max_error_mm']), float(args.max_error_mm)):
        log('WARNING: this session was started with --max-error-mm %g, and that '
            'is what the verdict will be judged against; the %g just typed is '
            'ignored. A tolerance chosen after the error is printed is not a '
            'tolerance' % (manifest['max_error_mm'], args.max_error_mm))
        args.max_error_mm = float(manifest['max_error_mm'])
    manifest.update({'distances': [float(d) for d in args.distances],
                     'holdout_mm': float(args.holdout_mm),
                     'max_error_mm': float(args.max_error_mm),
                     'preset': args.preset, 'exposure': int(args.exposure),
                     'placements': manifest.get('placements') or []})
    if args.dry_run:
        for placement in plan:
            log('')
            log('%s at %g mm' % (placement['label'],
                                 placement['requested_mm']))
            for suffix, lit in (('-control', 'off'), ('', args.preset)):
                log('  %s' % ' '.join(session_command(
                    args, os.path.join(args.session,
                                      placement['label'] + suffix), lit)))
            log('  %s' % ' '.join(scene_command(
                os.path.join(args.session, placement['label']),
                os.path.join(args.session, placement['label'] + '-control'),
                placement['requested_mm'], placement['label'])))
        log('')
        log('nothing was run and nothing was written: --dry-run')
        return 0
    bench_needed = any(needs_bench(manifest, args, placement)
                       for placement in plan)
    if not bench_needed:
        log('')
        log('every placement of this plan is already captured, so the unit is '
            'not touched: no state check, no checklist, no emitters. What runs '
            'is the measurement of the frames already on disk.')
    if not args.skip_state_check and bench_needed:
        code, out = run_fn([sys.executable, STATE_TOOL, '--quiet'])
        if code != 0:
            log(out)
            log('ERROR: the unit did not come back clean (exit %d). A gate left '
                'lit by an earlier run is in both the control and the lit run, '
                'and the subtraction takes the projector out of the pattern '
                'along with it. Fix that, or pass --skip-state-check if you '
                'know better.' % code)
            return 2
    if not args.yes:
        log('')
        log(SETUP_CHECKLIST)
        if ask_line(ask, 'start the sweep? [y/N] > ').lower() not in (
                'y', 'yes'):
            log('nothing was captured')
            return 1
    captured, previous, first_illumination, stopped = [], None, None, False
    taken_now = set()
    for placement in plan:
        existing = done_entry(manifest, placement['label'])
        on_disk = frames_on_disk(args, placement['label'])
        re_measured = bool(on_disk and not args.overwrite)
        if existing and not on_disk and not args.overwrite:
            log('')
            log('%s already captured at %g mm - not taken again (--overwrite '
                'would)' % (existing['label'], existing['measured_mm']))
            captured.append(existing)
            previous = existing
            first_illumination = (first_illumination
                                  or existing.get('illumination'))
            continue
        measured = None
        if re_measured:
            # The bench paid for these frames already. Measuring them again is
            # not taking them again: no target, no clamp, no emitters - and the
            # counts the fit compares are the ones the code running now reads,
            # not the ones some earlier version of the tracer wrote down. A
            # placement the measurement refused is therefore fixable without
            # going back to the rig.
            log('')
            log('%s is already captured in %s: it is measured again from the '
                'frames on disk, not taken again'
                % (placement['label'],
                   os.path.join(args.session, placement['label'])))
            measured = (entry_for(manifest, placement['label'])
                        or {}).get('measured_mm')
            if measured is None:
                measured = ask_tape(placement, args, ask, log)
        if measured is None:
            measured = ask_measured(placement, captured, args, ask, log,
                                    taken_now)
        if measured is STOP:
            stopped = True
            break
        if measured is SKIP:
            earlier = entry_for(manifest, placement['label'])
            if earlier and earlier.get('recording'):
                # Skipping is not forgetting. There is a capture on disk under
                # this label and a reason in the record for why it was not taken
                # into the sweep; blanking that record would leave a directory
                # the next person cannot account for and no way to find out why.
                log('  %s skipped: the capture already on disk (%s, last '
                    'recorded %s) stays out of the fit, and collect.json keeps '
                    'saying why' % (placement['label'], earlier['recording'],
                                    earlier['status']))
            else:
                record_placement(manifest, placement, 'skipped')
                save_session(args.session, manifest)
            continue
        run_one = measure_one if re_measured else capture_one
        status, problems, summary, recording, control, illumination = \
            run_one(args, placement, measured, previous, first_illumination,
                    log, run_fn)
        entry = record_placement(manifest, placement, status,
                                 measured_mm=measured, problems=problems,
                                 summary=summary, recording=recording,
                                 control=control, illumination=illumination)
        save_session(args.session, manifest)
        if status != 'done':
            for problem in problems:
                log('  %s' % problem)
            log('  %s was not taken into the sweep. Fix it and run this again: '
                'placements already captured are not asked for twice.'
                % placement['label'])
            return 1
        log('  %s at %g mm: %d line(s) traced along %s over %s pair(s), '
            'pattern mean %.1f levels'
            % (placement['label'], measured, entry['tracks'], entry['axis'],
               entry['observations'], entry['pattern_mean'] or 0.0))
        if (previous and previous.get('tracks')
                and entry.get('tracks') != previous['tracks']):
            log('  note: %d lines traced here and %d in %s. Rank renumbers '
                'when a line set drifts across the frame edge - at these '
                'distances it is usually the other camera\'s set at the fan '
                'edge, seen in the raw frames at 20-46 levels. The fit '
                'decodes identity by position, not rank, and its holdout '
                'is the gate; the sweep continues.'
                % (entry['tracks'], previous['tracks'], previous['label']))
        captured.append(entry)
        if not re_measured:
            # Only a placement whose emitters ran in this run counts as taken
            # now. A repeat of a placement whose frames came off the rig in an
            # earlier run is not a second reading of one placement, and calling
            # it one would report the toolchain's error bar for a number that
            # also carries how well the target went back on.
            taken_now.add(entry['label'])
        previous = entry
        first_illumination = first_illumination or illumination
    if stopped:
        log('')
        log('stopped with %d of %d placements captured; nothing was fitted'
            % (len(captured), len(plan)))
        return 1
    training = [entry for entry in captured if entry['role'] == 'train']
    if len(training) < 2:
        log('ERROR: only %d training placement(s) captured, so there is no line '
            'to fit and nothing to score it against. Nothing was fitted.'
            % len(training))
        return 1
    log('')
    code, fit = run_fit(args, captured, log, run_fn)
    if fit is not None:
        manifest['fit'] = {'status': fit.get('status'),
                           'holdout_max_error_mm': fit.get(
                               'holdout_max_error_mm'),
                           'max_error_mm': fit.get('max_error_mm'),
                           'exit_code': code}
        save_session(args.session, manifest)
    if code == 0:
        log('')
        log('%s holds the sweep: %g mm came back to within %g mm of the tape.'
            % (args.session, args.holdout_mm, args.max_error_mm))
    return code


if __name__ == '__main__':
    sys.exit(main())









