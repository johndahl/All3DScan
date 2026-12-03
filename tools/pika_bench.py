#!/usr/bin/env python3
"""Walk the bench through the protocols in `docs/PIKA_BENCH_PROTOCOL.md`.

Why this exists
---------------
The protocol is a procedure a person carries out at a bench: a rule against a
card, a mark at a height, three readings without moving anything. None of that
can be automated, and anything that pretends otherwise is worse than no tool at
all. What *can* be done is everything standing around it - audit the unit, take
the capture and its control, measure it, load the fit, work out what the fit
predicts for the placement actually on the rig rather than the one the plan
asked for, score the reading, and write the record.

That surrounding work is exactly what gets skipped or mis-typed when someone is
holding a rule in one hand, and it is where a bench record goes wrong: a span
scored at the nominal distance instead of the measured one, a reading taken at
the top of the lines and scored against a prediction made at the principal row,
a calibration written on top of the artifact the notes are written against. This
tool runs those steps, asks for each manual reading by name, and keeps the raw
answer and the calculated value in different parts of the record.

What it will not do
-------------------
  - Invent a reading. A blank answer leaves the field blank and the experiment
    incomplete; it does not fall back to the nominal value.
  - Write over anything. A session directory that already has a record in it is
    resumed (`--resume`) or refused. The scoring artifact goes inside the
    session directory, never beside `captures/m4/depth_calibration_geometry.json`,
    which stays byte-identical.
  - Decide that a pass is a pass. The verdict is arithmetic against tolerances
    given on the command line before the reading, and every reason for it is
    written into the record and the sheet.
  - Run without a unit unless `--dry-run`, which rehearses the whole procedure,
    prompts included, and sends nothing to the device.

Answers
-------
Every manual reading is asked for by a name printed beside the prompt
(`[span_1]`, `[mark_row]`, ...). `--answers FILE` supplies them from a JSON
object with those names as keys, which is what makes a rehearsal reproducible
and lets the judgement in here be tested. An answer file that runs out falls
back to the keyboard, and the end of the keyboard reads as `q`, as it does in
`pika_collect_distance.py`.

Reading the card
----------------
bench01 does not assume which way the lines run. It reads that off the capture
- vertical lines are separated along x and are read at a column, horizontal
ones along y and read at a row - and names the axis in every prompt, in the
record and in the sheet, because a mark read off the wrong axis is a number
that means nothing. The traced lines come from the capture's tracks, the same
records the fit is fitted over, so the ranks the prediction is keyed by are the
ranks the tracing drew. The neighbour gaps are a shape check and not a gate:
the fit's own gaps differ from one another by a few per cent, which no rule at
a bench can rank, so a mismatch is recorded as a warning that the line
identities may be wrong, while the span is still scored on its own arithmetic.

Subcommands
-----------
    audit    audit the unit and open a session record; drives nothing
    bench01  the lateral scale at one measured distance (BENCH-01)
    bench02  the distance sweep, taken by `pika_collect_distance.py` (BENCH-02)
    bench03  the line-presence matrix over three distances (BENCH-03)
    sheet    re-render `bench_results.md` from a record already on disk

Exit codes
----------
    0  the experiment ran and its decision passed
    1  a step failed, or the session was stopped or left incomplete
    2  the arguments, the unit, or the geometry artifact refused to start
    3  the experiment ran end to end and the decision did not pass
"""
import argparse
import datetime
import hashlib
import json
import math
import os
import statistics
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if HERE not in sys.path:
    sys.path.insert(0, HERE)

STATE_TOOL = os.path.join(HERE, 'pika_state.py')
SESSION_TOOL = os.path.join(HERE, 'pika_session.py')
SCENE_TOOL = os.path.join(HERE, 'pika_scene.py')
LOOK_TOOL = os.path.join(HERE, 'pika_look.py')
DEPTH_TOOL = os.path.join(HERE, 'pika_depth.py')
COLLECT_TOOL = os.path.join(HERE, 'pika_collect_distance.py')

RECORD_NAME = 'bench.json'
SHEET_NAME = 'bench_results.md'
CALIBRATION_NAME = 'depth_calibration_geometry.json'

DEFAULT_GEOMETRY = os.path.join(ROOT, 'captures', 'm4',
                                'depth_calibration_geometry.json')
DEFAULT_EXPOSURE = 1000
DEFAULT_PRESET = 'line-mode-0'
DEFAULT_FRAMES = 32
DEFAULT_SKIP = 10
DEFAULT_FPS = 30

# The fit predicts the span at the principal row, not at the top of the traced
# lines. At 250 mm the predicted span moves under 0.6 mm within +-100 rows of
# that height and several millimetres at the ends of the lines, so a mark
# further away than this is scored against a number that is not the one made.
MAX_HEIGHT_ROWS = 100.0

# The protocol's own words: three readings that disagree by more than this make
# the result inconclusive whatever the scoring tool says about the span.
MAX_SPREAD_MM = 1.0

# The prediction is for the seven lines the fit traced. Fewer on the card and
# the span is across a different set of lines.
MIN_LINES = 7

STOP = object()
SKIP = object()



def utc_now():
    """The timestamp used everywhere in the record, in one format."""
    return datetime.datetime.now(datetime.timezone.utc).strftime(
        '%Y-%m-%dT%H:%M:%SZ')


def number(text):
    """A finite float from an answer, or None."""
    try:
        value = float(str(text).strip())
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def sha256(path):
    """The hash of an artifact, so "unchanged" is a checked thing."""
    try:
        digest = hashlib.sha256()
        with open(path, 'rb') as handle:
            for block in iter(lambda: handle.read(1 << 20), b''):
                digest.update(block)
        return digest.hexdigest()
    except OSError:
        return None


def run_command(cmd, log=print, timeout=900):
    """Run one tool invocation, echoing it, and hand back (code, output).

    Same contract as `pika_collect_distance.py`: the command is printed because
    this script's product is a bench record, and a failure brings the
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


def load_answers(path, log=print):
    """The scripted answers, or {} if none were given."""
    if not path:
        return {}
    try:
        with open(path) as handle:
            answers = json.load(handle)
    except (OSError, ValueError) as exc:
        log('ERROR: --answers %s cannot be read: %s' % (path, exc))
        return {}
    if not isinstance(answers, dict):
        log('ERROR: --answers %s has to hold a JSON object of '
            '{prompt name: answer}' % path)
        return {}
    return dict(answers)


def read_json(path):
    """A JSON file, or None if it is missing or unreadable."""
    try:
        with open(path) as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return None


class Bench:
    """One bench session: the record, the prompts, and the tools it drives."""

    def __init__(self, args, log=print, ask=input, run_fn=None):
        self.args = args
        self.log = log
        self.ask = ask
        self.run = run_fn or run_command
        self.answers = load_answers(args.answers, log)
        self.used = set()
        self.record = {}

    # ---------------------------------------------------------------- record

    def start(self, protocol, title):
        """Open the session directory and its record, or resume one."""
        session = self.args.session
        path = os.path.join(session, RECORD_NAME)
        existing = read_json(path)
        if existing is not None:
            if not self.args.resume:
                self.log('ERROR: %s already holds a %s session. Pass --resume '
                         'to carry on with it, or pick another --session: the '
                         'captures in there are not overwritten.'
                         % (session, existing.get('protocol')))
                return False
            if existing.get('protocol') != protocol:
                self.log('ERROR: %s is a %s session, not %s.'
                         % (session, existing.get('protocol'), protocol))
                return False
            self.record = existing
            self.log('resuming %s in %s: %d reading(s) already in the record'
                     % (protocol, session, len(self.record.get('raw') or [])))
            return True
        if os.path.isdir(session) and os.listdir(session):
            self.log('ERROR: %s is not empty and has no %s in it. Nothing is '
                     'written into a directory this tool did not open.'
                     % (session, RECORD_NAME))
            return False
        self.record = {
            'protocol': protocol,
            'title': title,
            'session': session,
            'started_utc': utc_now(),
            'dry_run': bool(self.args.dry_run),
            'operator': '',
            'instruments': [],
            'raw': [],
            'calculated': [],
            'commands': [],
            'artifacts': [],
            'checks': [],
            'warnings': [],
            'notes': [],
            'decision': {'status': 'incomplete', 'reasons': []},
        }
        os.makedirs(session, exist_ok=True)
        self.save()
        return True

    def save(self):
        """Write the record through a temporary file and a rename.

        A session interrupted mid-write would otherwise leave a truncated
        record, and the resume that follows would read it as "nothing done yet"
        and ask the bench again for readings that were already taken.
        """
        self.record['updated_utc'] = utc_now()
        path = os.path.join(self.args.session, RECORD_NAME)
        temporary = path + '.tmp'
        with open(temporary, 'w') as handle:
            json.dump(self.record, handle, indent=1)
        os.replace(temporary, path)
        return path

    def raw_value(self, prompt_id, answer, value, unit, note=None):
        """One reading exactly as it came off the instrument.

        The answer is kept as typed as well as parsed: '249.5', 'about 249.5'
        and '249.50' are different acts at a bench, and the parsed float alone
        cannot tell them apart afterwards.
        """
        entry = {
            'id': prompt_id,
            'answer': answer,
            'value': value,
            'unit': unit,
            'instrument': self.record.get('primary_instrument'),
            'taken_utc': utc_now(),
        }
        if note:
            entry['note'] = note
        for item in self.record['raw']:
            if item['id'] == prompt_id:
                item.update(entry)
                self.save()
                return entry
        self.record['raw'].append(entry)
        self.save()
        return entry

    def calculated(self, name, value, from_ids, formula):
        """A number that was computed, kept apart from the number that was read.

        The separation is the point: a calculated value inherits every error in
        the readings it names, and a record that stores only the result cannot
        say afterwards which of them it came from.
        """
        self.record['calculated'].append({
            'name': name,
            'value': value,
            'from': list(from_ids),
            'formula': formula,
            'computed_utc': utc_now(),
        })
        self.save()

    def artifact(self, path, role):
        """An artifact this session wrote, with its hash."""
        self.record['artifacts'].append({'path': path, 'role': role,
                                         'sha256': sha256(path)})
        self.save()

    def check(self, name, ok, detail=''):
        """One precondition, said plainly and kept in the record."""
        self.record['checks'].append({'name': name, 'ok': bool(ok),
                                      'detail': detail})
        self.log('  [%s] %s%s' % ('ok' if ok else 'NO', name,
                                  ': %s' % detail if detail else ''))
        self.save()
        return bool(ok)

    def warn(self, name, detail=''):
        """Something worth reading later that does not decide the result.

        Kept out of `checks` on purpose: a check that failed is a reason the
        experiment did not pass, and a bench observation that is merely
        surprising is not. Putting the two in one list is how a run ends up
        marked failed for the wrong thing.
        """
        self.record.setdefault('warnings', []).append(
            {'name': name, 'detail': detail, 'utc': utc_now()})
        self.log('  [warn] %s%s' % (name, ': %s' % detail if detail else ''))
        self.save()

    def note(self, text):
        self.record['notes'].append({'text': text, 'utc': utc_now()})
        self.save()

    # --------------------------------------------------------------- prompts

    def ask_answer(self, prompt_id, text):
        """One answer, by name, from the answer file or the keyboard.

        The name is printed with the prompt so `--answers` can be written
        against what the screen actually said rather than against a guess at
        it, and so the record says which question an answer belongs to.
        """
        if prompt_id in self.answers:
            answer = str(self.answers[prompt_id]).strip()
            self.used.add(prompt_id)
            self.log('%s\n  [%s answer] %s'
                     % (text, 'dry' if self.args.dry_run else 'given',
                        answer))
        else:
            self.log('%s\n  [%s]' % (text, prompt_id))
            try:
                answer = str(self.ask('  > ')).strip()
            except EOFError:
                # The end of the keyboard is the same request as typing q: a
                # session whose answers run out is not going to be finished,
                # and a traceback over it buries the record of what was
                # already taken.
                answer = 'q'
        if answer.lower() in ('q', 'quit', 'stop'):
            return STOP
        if answer == '':
            return SKIP
        return answer

    def ask_number(self, prompt_id, text, minimum=None, maximum=None,
                   expect=None):
        """One numeric reading, or STOP / SKIP.

        `expect` is a sentence about a plausible-but-surprising answer. It is
        asked about, not overridden: the bench is allowed to read 96.0 mm when
        the fit predicts 88.3 - that is what a wrong focal length looks like -
        but the fact that it did has to be in the record rather than in the
        operator's memory.
        """
        while True:
            answer = self.ask_answer(prompt_id, text)
            if answer is STOP or answer is SKIP:
                return answer
            value = number(answer)
            if value is None:
                self.log('  %r is not a number: type the reading as read, '
                         'like 249.5' % answer)
                continue
            if minimum is not None and value < minimum:
                self.log('  %g is below the %g this reading has to be above'
                         % (value, minimum))
                continue
            if maximum is not None and value > maximum:
                self.log('  %g is above the %g this reading has to be below'
                         % (value, maximum))
                continue
            if expect:
                self.log('  %s' % expect)
                again = self.ask_answer('%s_confirm' % prompt_id,
                                        '  type y to take it as read, or '
                                        'anything to give it again')
                if str(again).lower() not in ('y', 'yes'):
                    continue
                self.note('%s was taken outside what the fit expects: %s'
                          % (prompt_id, expect))
            return self.raw_value(prompt_id, answer, value, self.args.units)

    def ask_instruments(self):
        """What is on the bench, before anything is read with it.

        A span of 88.5 mm means nothing without the rule it came off and what
        that rule resolves to: the 2% band is 1.77 mm wide at 250 mm, so an
        instrument reading to half a millimetre is most of the answer.
        """
        self.log('')
        self.log('What is being measured with? Name each instrument, what it '
                 'reads to, and its calibration or traceability. An empty '
                 'line ends the list.')
        instruments = []
        while True:
            index = len(instruments) + 1
            name = self.ask_answer('instrument_%d_name' % index,
                                   'Instrument %d (name):' % index)
            if name is STOP or name is SKIP:
                break
            resolution = self.ask_answer('instrument_%d_resolution' % index,
                                         '  what it reads to, and its '
                                         'calibration or traceability:')
            instruments.append({
                'name': name,
                'resolution': resolution if isinstance(resolution, str)
                else '',
            })
        self.record['instruments'] = instruments
        if instruments:
            self.record['primary_instrument'] = instruments[0]['name']
        self.save()
        return instruments

    def ask_operator(self):
        """Who is doing this. A record with no name on it belongs to nobody."""
        answer = self.ask_answer('operator', 'Who is at the bench?')
        if isinstance(answer, str):
            self.record['operator'] = answer
        self.save()

    # -------------------------------------------------------------- commands

    def command(self, argv, role, timeout=900, quiet=False):
        """Drive one tool, and record that it was driven.

        The record carries the argv, the exit code and the wall time, because
        the sheet has to be able to say what ran and what it returned without
        anyone running it again.
        """
        argv = [str(part) for part in argv]
        if self.args.dry_run:
            self.log('$ [dry run] %s' % ' '.join(argv))
            self.record['commands'].append({'argv': argv, 'role': role,
                                            'exit_code': None, 'seconds': 0.0,
                                            'dry_run': True, 'output': ''})
            self.save()
            return 0, ''
        started = time.time()
        code, out = self.run(argv,
                             self.log if not quiet else (lambda line: None),
                             timeout)
        self.record['commands'].append({
            'argv': argv,
            'role': role,
            'exit_code': code,
            'seconds': round(time.time() - started, 2),
            'output': out if len(out) < 4000 else out[:4000] + ' ...',
        })
        self.save()
        return code, out


# ------------------------------------------------------- the fit being scored

def load_geometry(path, log=print):
    """The fit a reading is scored against, or None with the reason why not.

    The artifact is the record of a sweep already done, not something this tool
    recomputes: recomputing it here would let the number being scored drift from
    the number the notes quote, which is the failure the protocol's "existing
    artifacts are never overwritten" rule exists to stop.
    """
    calibration = read_json(path)
    if calibration is None:
        log('ERROR: cannot read the geometry artifact %s. It is the fit the '
            'reading is scored against; --geometry points at another one.'
            % path)
        return None
    lines = calibration.get('lines') or []
    if not calibration.get('intrinsics') or len(lines) < 2:
        log('ERROR: %s has %d fitted line(s) and %s intrinsics, so it makes no '
            'lateral prediction to score a span against.'
            % (path, len(lines), 'no' if not calibration.get('intrinsics')
               else 'usable'))
        return None
    return calibration


def geometry_block(calibration, path):
    """What the artifact is, in the form the sheet prints.

    `read_axis` is the axis the shape term of each fitted line is read at, and
    `separation_axis` the axis the span is measured along - the two are always
    different, and which is the row depends on whether the lines run top to
    bottom or left to right. Saying it once here is what stops every later
    message from guessing.
    """
    intrinsics = calibration.get('intrinsics') or {}
    horizontal = calibration.get('axis') == 'horizontal'
    return {
        'path': path,
        'sha256': sha256(path),
        'status': calibration.get('status'),
        'axis': calibration.get('axis'),
        'fitted_range_mm': calibration.get('fitted_range_mm'),
        'max_error_mm': calibration.get('max_error_mm'),
        'lines': len(calibration.get('lines') or []),
        'read_axis': 'column' if horizontal else 'row',
        'separation_axis': 'row' if horizontal else 'column',
        'read_principal': (intrinsics.get('cx') if horizontal
                           else intrinsics.get('cy')),
        'principal_row': intrinsics.get('cy'),
        'principal_column': intrinsics.get('cx'),
        'focal': (intrinsics.get('fy') if horizontal
                  else intrinsics.get('fx')),
        'focal_key': 'fy' if horizontal else 'fx',
        'intrinsics_source': intrinsics.get('source'),
        'caveat': intrinsics.get('caveat'),
    }


def span_at_height(calibration, distance_mm, read_at=None):
    """Where the fitted planes put their lines on a target, at a chosen height.

    `pika_depth.lateral_prediction` reads each line's shape term at the
    principal coordinate of the axis the lines are separated along - the row
    for lines running top to bottom, the column for lines running left to
    right. Asking it for the span at some other height is then a matter of
    moving that one coordinate, which keeps the arithmetic in one place instead
    of restating it here as a second version that can drift from the first.
    """
    try:
        import pika_depth  # noqa: PLC0415 - numpy comes in with it
    except ImportError as exc:
        return {'error': 'pika_depth cannot be imported: %s' % exc}
    if read_at is None:
        return pika_depth.lateral_prediction(calibration, distance_mm)
    shifted = json.loads(json.dumps(calibration))
    intrinsics = shifted.get('intrinsics')
    if not intrinsics:
        return None
    key = 'cx' if calibration.get('axis') == 'horizontal' else 'cy'
    intrinsics[key] = float(read_at)
    return pika_depth.lateral_prediction(shifted, distance_mm)


def gaps_of(prediction):
    """The neighbour gaps of a prediction, in millimetres.

    They come back in the order the fit lists its lines - `line-0^line-1`,
    `line-1^line-2`, and so on - which is rank across the frame, not left to
    right on the card. The two usually agree and are not guaranteed to: the
    labels are printed beside the numbers so the reading is entered against the
    same pair it is compared with.

    The pattern of gaps is what names the lines: matching it against what the
    rule says is how the outermost traced line on the card gets identified
    rather than assumed.
    """
    if not prediction:
        return []
    return [round(float(gap['mm']), 3)
            for gap in prediction.get('spacing_mm') or []]


def gap_pairs(prediction):
    """The label of each gap `gaps_of` returns, in the same order."""
    if not prediction:
        return []
    return [str(gap.get('pair')) for gap in prediction.get('spacing_mm') or []]


# ------------------------------------------------------------------ the unit

def audit_unit(bench, closing=False):
    """The audit the protocol opens with, and the one it closes with.

    A gate left lit by an earlier run sits in both the control and the lit
    capture, and the subtraction takes the projector out of the pattern along
    with it. Checking that is the difference between a measurement and a
    picture of nothing.
    """
    argv = [sys.executable, STATE_TOOL, '--json']
    if bench.args.node:
        argv += ['--node', bench.args.node]
    if bench.args.expect_mode:
        argv += ['--expect-mode', bench.args.expect_mode]
    code, out = bench.command(argv, 'unit audit (closing)' if closing
                               else 'unit audit')
    # The audit report is the captured stdout of the state tool, not a file:
    # read_json() opens paths, so handing it this text always returned None
    # and a clean unit was reported NOT CLEAN. Parse what was captured.
    try:
        report = json.loads(out) if out.strip().startswith('{') else None
    except ValueError:
        report = None
    if report is None:
        report = {'raw': out, 'clean': False}
    summary = {
        'clean': bool(report.get('clean')),
        'lit_gates': report.get('lit') or [],
        'unreadable_gates': report.get('unknown') or [],
        'exposure': (report.get('exposure') or {}).get('value'),
        'mode': (report.get('mode') or {}).get('name'),
        'exit_code': code,
    }
    bench.record['closing_audit' if closing else 'unit_audit'] = summary
    bench.save()
    bench.log('  unit %s: lit gates %s, exposure %s, mode %s'
              % ('clean' if summary['clean'] else 'NOT CLEAN',
                 summary['lit_gates'] or 'none', summary['exposure'],
                 summary['mode']))
    if closing:
        return summary['clean']
    if not bench.check('unit is dark and every gate was read', summary['clean'],
                       'lit %s, unreadable %s'
                       % (summary['lit_gates'] or 'none',
                          summary['unreadable_gates'] or 'none')):
        bench.log('  A gate left running is in the control and in the lit run, '
                  'and the subtraction takes the projector out of both. Sort '
                  'that out before anything is measured.')
    return summary['clean']


# ------------------------------------------------------- capture and measure

def capture_pair(bench, label, distance_mm=None, exposure=None, settle=None):
    """One lit run and its closed-gate control, into the session directory.

    Two separate `pika_session.py` runs, each putting the gates back to dark in
    its own `finally`: a control taken by switching the gates off part-way
    through one run is a different run, and the difference between two different
    runs is not a measurement of one scene.

    `exposure` and `settle` override the session defaults for one cell of the
    dropout matrix, where the whole point is that one setting moved.
    """
    lit_dir = os.path.join(bench.args.session, '%s-lit' % label)
    control_dir = os.path.join(bench.args.session, '%s-control' % label)
    for out_dir, lit in ((control_dir, False), (lit_dir, True)):
        argv = [sys.executable, SESSION_TOOL, '--mode', 'laser',
                '--capture', bench.args.frames, '--skip', bench.args.skip,
                '--fps', bench.args.fps,
                '--lit', bench.args.preset if lit else 'off',
                '--exposure', bench.args.exposure if exposure is None
                else exposure, '--out', out_dir]
        if settle is not None:
            argv += ['--settle', settle]
        if bench.args.node:
            argv += ['--node', bench.args.node]
        code, out = bench.command(argv, '%s %s capture'
                                  % (label, 'lit' if lit else 'control'),
                                  timeout=1800)
        if code:
            bench.log('  the %s capture failed (exit %d): %s'
                      % ('lit' if lit else 'control', code, out))
            return None, None
        bench.artifact(out_dir, '%s %s recording'
                       % (label, 'lit' if lit else 'closed-gate control'))
    return lit_dir, control_dir


def measure_pair(bench, label, distance_mm=None):
    """Measure the lit run against its control, and trace the lines.

    `pika_look.py --trace` runs as well because the operator has to see which
    lines the tool traced before putting a rule against them: the reading is of
    lines on a card, and the record has to be able to say the same lines were
    there when the rule was laid across them.
    """
    lit_dir = os.path.join(bench.args.session, '%s-lit' % label)
    control_dir = os.path.join(bench.args.session, '%s-control' % label)
    argv = [sys.executable, SCENE_TOOL, lit_dir, '--control', control_dir,
            '--label', label, '--write', '--json']
    if distance_mm is not None:
        argv += ['--distance-mm', '%g' % float(distance_mm)]
    code, out = bench.command(argv, '%s measurement' % label, timeout=1800)
    if code:
        bench.log('  measuring %s failed (exit %d): %s' % (label, code, out))
        return None
    summary_path = os.path.join(lit_dir, 'scene.json')
    summary = read_json(summary_path)
    if summary is None:
        bench.log('  %s was written but cannot be read back' % summary_path)
        return None
    bench.artifact(summary_path, '%s scene measurement' % label)
    bench.command([sys.executable, LOOK_TOOL, lit_dir, '--trace',
                   '--out', os.path.join(bench.args.session,
                                         '%s-traced.png' % label)],
                  '%s traced-line overlay' % label, timeout=600)
    bench.save()
    return summary


def line_positions(summary):
    """The tracked lines: where they sit, and the height range they cover.

    `line_axis` says which axis the numbers live on, and it is not the axis the
    key names suggest: when the lines run top to bottom the finder worked on the
    transposed frame, so a track's `mid` is a column and its `rows` pairs run
    (row, column). Read the pair the other way round and the mark gets placed
    along the line instead of across it, which is the difference between scoring
    a reading at the height it was taken at and scoring it at a place on the
    card nobody looked at.

    The tracks, not the raw per-observation `lines`, are what get matched
    against the fit: a track is one physical line carried across the
    observations and carries the rank (`id`) the fitted line is named by, while
    `lines` is every peak found in every single frame and counts one line twice
    when it wobbles.
    """
    vertical = summary.get('line_axis') == 'vertical'
    tracks = summary.get('tracks') or []
    if tracks:
        positions = sorted(float(track.get('mid') or 0.0) for track in tracks)
        read = []
        for track in tracks:
            rows = [pair[0] for pair in (track.get('rows') or [])
                    if isinstance(pair, (list, tuple)) and len(pair) >= 1]
            if rows:
                read.append((min(rows), max(rows)))
        ids = sorted('line-%s' % track.get('id') for track in tracks)
    else:
        # No tracks: fall back to the per-observation line records. Their
        # `first_column`/`last_column` are the run *along* the line in the frame
        # the finder worked on, which is the read axis in both orientations -
        # for vertical lines that frame is transposed, so those keys hold rows.
        # `min_row`/`max_row` are the across extent, which is where the line
        # sits, not how far it runs; using them for the read range would put the
        # mark along the line instead of across it.
        lines = summary.get('lines') or []
        positions = sorted(float(line.get('center') or 0.0) for line in lines)
        read = [(float(line.get('first_column') or 0.0),
                 float(line.get('last_column') or 0.0)) for line in lines]
        ids = []
    return {
        'count': len(positions),
        'ids': ids,
        'positions': [round(position, 2) for position in positions],
        'gaps': [round(second - first, 2)
                 for first, second in zip(positions, positions[1:])],
        'axis': summary.get('line_axis'),
        # The axis the lines are separated along, which is the axis the rule is
        # laid across, and the axis the mark is placed on - the other one.
        'separation_axis': 'column' if vertical else 'row',
        'read_axis': 'row' if vertical else 'column',
        'read_range': ([round(min(low for low, _ in read), 1),
                        round(max(high for _, high in read), 1)] if read
                       else None),
        'observations': summary.get('observations'),
        'pattern_mean': summary.get('pattern_mean'),
    }


# ------------------------------------------------------------------ scoring

def scoring_command(geometry, span_mm, distance_mm, out_path):
    """The scoring run, built out of the artifact instead of retyped.

    The captures it refits are the ones the artifact says it was fitted from,
    plus the holdout pair the artifact names. Typing that list from memory is
    how a span ends up scored against a different fit than the one that made the
    prediction it is being compared with, and two fits can disagree by more than
    the band the span is being judged against.
    """
    captures = []
    for source in geometry.get('sources') or []:
        path = source.get('capture')
        if path and path not in captures:
            captures.append(path)
    holdout_mm = None
    for source in (geometry.get('holdout') or {}).get('captures') or []:
        path = source.get('capture')
        if path and path not in captures:
            captures.append(path)
        if holdout_mm is None:
            holdout_mm = source.get('distance_mm')
    argv = [sys.executable, DEPTH_TOOL, '--calibrate']
    for capture in captures:
        argv.append(capture if os.path.isabs(capture)
                    else os.path.join(ROOT, capture))
    if holdout_mm is not None:
        argv += ['--holdout-mm', '%g' % float(holdout_mm)]
    if geometry.get('max_error_mm') is not None:
        argv += ['--max-error-mm', '%g' % float(geometry['max_error_mm'])]
    intrinsics = (geometry.get('intrinsics') or {}).get('source')
    if intrinsics:
        argv += ['--intrinsics', intrinsics if os.path.isabs(intrinsics)
                 else os.path.join(ROOT, intrinsics)]
    argv += ['--lateral-span-mm', '%g' % float(span_mm),
             '--lateral-distance-mm', '%g' % float(distance_mm),
             '--write', out_path, '--json']
    return argv, holdout_mm


def score_span(bench, geometry, span_mm, distance_mm):
    """Score the span, into a new artifact inside the session directory.

    `captures/m4/depth_calibration_geometry.json` is the record the notes are
    written against and is never written to; the scored calibration goes beside
    the readings it was scored from, which is where anyone reading the sheet
    will look for it.
    """
    out_path = os.path.join(bench.args.session, CALIBRATION_NAME)
    argv, holdout_mm = scoring_command(geometry, span_mm, distance_mm,
                                       out_path)
    code, out = bench.command(argv, 'lateral scale scoring', timeout=1800)
    calibration = read_json(out_path) or {}
    bench.record['scoring'] = {
        'exit_code': code,
        'artifact': out_path,
        'holdout_mm': holdout_mm,
        'depth_status': calibration.get('status'),
        'lateral': calibration.get('lateral'),
        'lateral_scale': calibration.get('lateral_scale'),
        'problems': calibration.get('problems') or [],
        'report': out,
    }
    bench.artifact(out_path, 'scored calibration (written by this session)')
    score = calibration.get('lateral_scale')
    if score:
        bench.log('  %.2f mm read against %.2f mm predicted: %+.2f mm '
                  '(%.2f%%), %s'
                  % (score['measured_span_mm'], score['predicted_span_mm'],
                     score['error_mm'], 100.0 * score['error_fraction'],
                     score['status']))
        bench.log('  focal behind the prediction %.1f px; the span implies '
                  '%.1f px' % (score['intrinsics_focal'],
                               score['implied_focal']))
    else:
        bench.log('  the span was not scored (exit %d): %s'
                  % (code, out or 'no report'))
    return code, score


def gap_label(pairs, index):
    """Which pair of lines a gap sits between, or its position if unnamed.

    The gaps are keyed by the fit's own line ranks, and those ranks are not
    left to right on the card. Printing `line-4^line-5` rather than `position
    4` is what lets the person at the bench say which pair they measured
    instead of counting from whichever end they started at.
    """
    if pairs and index < len(pairs):
        return str(pairs[index])
    return 'position %d' % index


def gap_verdict(predicted, measured, pairs=None):
    """Whether the gaps read off the card are the gaps the fit predicts.

    Both sets are in millimetres at the same distance, so they are comparable
    as they stand, and both are in the fit's own line order. What names the
    lines is the *shape* of the pattern - which gap is the widest, which the
    narrowest - because a wrong focal length stretches all the gaps together
    and leaves the shape alone. A shape that does not match means the lines
    being measured are not the lines the fit traced: a line dropped, or two
    merged into one on the card.

    The shape test is deliberately not a tolerance on the gap sizes. These
    gaps differ from each other by a few per cent, which a steel rule at a
    bench cannot reliably rank, so a mismatch is reported as a warning about
    which lines are which and never on its own as a failed measurement.
    """
    if not predicted or not measured:
        return None
    if len(predicted) != len(measured):
        return {'matched': False,
                'reason': '%d gap(s) were read and the fit predicts %d, so the '
                          'lines on the card are not the lines the fit traced'
                          % (len(measured), len(predicted))}
    differences = [round(abs(float(read) - float(expect)), 3)
                   for read, expect in zip(measured, predicted)]
    widest_read = measured.index(max(measured))
    widest_expected = predicted.index(max(predicted))
    narrowest_read = measured.index(min(measured))
    narrowest_expected = predicted.index(min(predicted))
    matched = (widest_read == widest_expected
               and narrowest_read == narrowest_expected)
    mismatched = []
    if widest_read != widest_expected:
        mismatched.append('the widest gap read %s, where the fit puts its '
                          'widest at %s'
                          % (gap_label(pairs, widest_read),
                             gap_label(pairs, widest_expected)))
    if narrowest_read != narrowest_expected:
        mismatched.append('the narrowest read %s, against %s in the fit'
                          % (gap_label(pairs, narrowest_read),
                             gap_label(pairs, narrowest_expected)))
    return {
        'pairs': list(pairs or []),
        'predicted_mm': [round(float(value), 3) for value in predicted],
        'measured_mm': [round(float(value), 3) for value in measured],
        'difference_mm': differences,
        'max_difference_mm': max(differences),
        'widest_gap_position': widest_read,
        'narrowest_gap_position': narrowest_read,
        'widest_gap_pair': gap_label(pairs, widest_read),
        'narrowest_gap_pair': gap_label(pairs, narrowest_read),
        'matched': matched,
        'reason': '' if matched else '; '.join(mismatched),
    }


# ---------------------------------------------------------------- decision

def decide(bench):
    """The verdict, against tolerances fixed before the reading was taken.

    Every reason is a sentence in the record. A verdict that is a number with
    no reasons attached is the thing that makes a bench record unarguable with
    six months later.
    """
    reasons = []
    for check in bench.record.get('checks') or []:
        if not check['ok']:
            reasons.append('precondition failed: %s%s'
                           % (check['name'],
                              ' (%s)' % check['detail'] if check['detail']
                              else ''))
    tolerances = bench.record.get('tolerances') or {}
    max_spread = float(tolerances.get('max_spread_mm', MAX_SPREAD_MM))
    spread = bench.record.get('span_spread_mm')
    if spread is not None and spread > max_spread:
        reasons.append('the readings disagree by %.2f mm, more than the %.2f mm '
                       'fixed before they were taken: inconclusive until the '
                       'disagreement has a name' % (spread, max_spread))
    scoring = bench.record.get('scoring') or {}
    score = scoring.get('lateral_scale')
    if scoring.get('exit_code') not in (0, None):
        reasons.append('the scoring run exited %s, so the span was not scored '
                       'cleanly' % scoring.get('exit_code'))
    if not score:
        reasons.append('no lateral_scale block was written, so the span was '
                       'never scored against a prediction')
    elif score.get('status') != 'consistent':
        reasons.append('the span is %s of the prediction: %.2f mm read against '
                       '%.2f mm predicted, %.2f%% off'
                       % (score.get('status'), score.get('measured_span_mm'),
                          score.get('predicted_span_mm'),
                          100.0 * score.get('error_fraction', 0.0)))
    if not (bench.record.get('closing_audit') or {}).get('clean', True):
        reasons.append('the unit was left with gates running')
    status = 'pass' if not reasons else 'fail'
    bench.record['decision'] = {
        'status': status,
        'reasons': reasons,
        'tolerances': tolerances,
        'decided_utc': utc_now(),
    }
    bench.save()
    bench.log('')
    bench.log('DECISION: %s' % status.upper())
    for reason in reasons:
        bench.log('  - %s' % reason)
    return 0 if status == 'pass' else 3


# ------------------------------------------------------------------ BENCH-01

SETUP_CHECKLIST = """The rig, before anything is read:
  - a flat matte card, clamped square to the unit, with a mark across it at the
    height the tool is about to name
  - the distance taken from one reference plane every time, on a tape that reads
    to at least half a millimetre
  - nothing else moved: not the unit, not the lamp, not the clamp
  - the unit dark, in the mode the audit above found it in
The emitters run only while a capture runs. Between prompts the gates are zero,
and every capture puts them back to zero on the way out whatever it does."""


def bench01(bench):
    """BENCH-01: the lateral scale, at one distance the tape actually says.

    The order is the protocol's order. The prediction is printed before the
    reading is asked for, so the operator knows what a disagreement would look
    like before making one, and the scoring is done against the measured
    distance and the marked height rather than the nominal distance and the
    principal row - the two substitutions that make a span look consistent when
    it was never compared with the right number.
    """
    log = bench.log
    geometry = load_geometry(bench.args.geometry, log)
    if geometry is None:
        return 2
    if not bench.start('BENCH-01', 'lateral scale across the traced lines'):
        return 2
    bench.record['geometry'] = geometry_block(geometry, bench.args.geometry)
    bench.record['tolerances'] = {
        'max_spread_mm': bench.args.max_spread_mm,
        'max_height_rows': bench.args.max_height_rows,
        'min_lines': bench.args.min_lines,
        'lateral_tolerance_fraction': bench.args.lateral_tolerance_fraction,
    }
    bench.ask_operator()
    bench.ask_instruments()
    if not audit_unit(bench) and not bench.args.force:
        log('  not measuring with the unit in that state. --force carries on '
            'and writes the failure into the sheet.')
        bench.note('stopped: the unit audit did not pass')
        return 2

    answer = bench.ask_answer('setup_confirmed',
                              '%s\n\nType y when the rig is as above and the '
                              'card is clamped down:' % SETUP_CHECKLIST)
    if str(answer).lower() not in ('y', 'yes'):
        log('  nothing was captured: the rig was not confirmed.')
        return 1

    entry = bench.ask_number('distance_mm',
                             'Put the card at about %g mm, clamp it, then read '
                             'the tape. What does it say?'
                             % bench.args.nominal_mm,
                             minimum=20.0, maximum=2000.0)
    if entry is STOP or entry is SKIP:
        return 1
    distance_mm = entry['value']
    bench.record['measured_distance_mm'] = distance_mm

    prediction = span_at_height(geometry, distance_mm)
    if not prediction or prediction.get('error'):
        log('  the fit makes no prediction at %g mm: %s'
            % (distance_mm, (prediction or {}).get('error')
               or 'the lines it fitted land at one place on the target'))
        return 2
    read_axis = bench.record['geometry']['read_axis']
    principal = bench.record['geometry']['read_principal']
    log('')
    log('  the fit predicts %.3f mm between %s at %g mm, read at the principal '
        '%s (%g)' % (prediction['span_mm'], prediction['span_pair'],
                     distance_mm, read_axis, principal))
    log('  neighbour gaps there, in the fit\'s own line order:')
    for pair, gap in zip(gap_pairs(prediction), gaps_of(prediction)):
        log('    %-16s %8.3f mm' % (pair, gap))
    log('  Mark the card across that %s. A span read anywhere else is a span '
        'the fit predicts a different number for.' % read_axis)

    log('')
    log('  Capturing: the emitters run for a few seconds.')
    lit_dir, control_dir = capture_pair(bench, 'flat', distance_mm)
    if lit_dir is None:
        bench.note('stopped: the capture failed')
        return 1
    summary = measure_pair(bench, 'flat', distance_mm)
    if summary is None:
        bench.note('stopped: the measurement failed')
        return 1
    lines = line_positions(summary)
    bench.record['lines'] = lines
    bench.check('%d line(s) traced, %d needed for the prediction to apply'
                % (lines['count'], bench.args.min_lines),
                lines['count'] >= bench.args.min_lines,
                '%s positions %s; %ss traced from %s to %s'
                % (lines['separation_axis'], lines['positions'],
                   lines['read_axis'],
                   lines['read_range'][0] if lines['read_range'] else '?',
                   lines['read_range'][1] if lines['read_range'] else '?'))
    if lines['ids']:
        log('  traced ranks: %s' % ', '.join(lines['ids']))
    log('  traced gaps in pixels, along the %s: %s'
        % (lines['separation_axis'], lines['gaps']))

    frame = {
        'row': number(summary.get('height')) or 960.0,
        'column': number(summary.get('width')) or 1280.0,
    }[read_axis]
    traced_range = lines['read_range'] or [0.0, frame]
    entry = bench.ask_number(
        'mark_row',
        'What %s is the mark on the card at? Read it off the traced overlay '
        '(%s), or off the viewer. The principal %s is %g and the traced lines '
        'cover %s to %s.'
        % (read_axis, os.path.join(bench.args.session, 'flat-traced.png'),
           read_axis, principal, traced_range[0], traced_range[1]),
        minimum=0.0, maximum=frame)
    if entry is STOP or entry is SKIP:
        bench.note('stopped: the mark height was not given, so the span would '
                   'have been scored against a prediction made at a height '
                   'nobody measured at')
        return 1
    mark_row = entry['value']
    offset = abs(mark_row - principal)
    bench.check('the mark is within %g %ss of the principal %s'
                % (bench.args.max_height_rows, read_axis, read_axis),
                offset <= bench.args.max_height_rows,
                '%s %g is %g %ss from %g'
                % (read_axis, mark_row, offset, read_axis, principal))
    if not traced_range[0] <= mark_row <= traced_range[1]:
        bench.warn('the mark is off the traced lines',
                   'the lines were traced over %ss %s to %s and the mark is at '
                   '%s, so the rule was laid across a height the tool found no '
                   'line at' % (read_axis, traced_range[0], traced_range[1],
                                mark_row))
    at_mark = span_at_height(geometry, distance_mm, mark_row) or prediction
    bench.record['height'] = {
        'read_axis': read_axis,
        'mark': mark_row,
        'principal': principal,
        'offset': round(offset, 3),
        'traced_range': traced_range,
        'predicted_span_at_mark_mm': at_mark.get('span_mm'),
        'predicted_span_at_principal_mm': prediction.get('span_mm'),
    }
    bench.calculated('predicted_span_mm', at_mark.get('span_mm'),
                     ['distance_mm', 'mark_row'],
                     'pika_depth.lateral_prediction over the fitted planes, '
                     'each shape term read at the marked %s instead of at its '
                     'principal value' % read_axis)
    log('  at %s %g the fit predicts %.3f mm (against %.3f mm at the '
        'principal %s): the reading is scored at the height it was taken at'
        % (read_axis, mark_row, at_mark['span_mm'],
           prediction.get('span_mm') or 0.0, read_axis))

    readings = []
    for index in (1, 2, 3):
        entry = bench.ask_number(
            'span_%d' % index,
            'Reading %d of 3: the span across the outer traced lines, at the '
            'mark, rule end to end. Reposition the rule, not the card.'
            % index, minimum=1.0)
        if entry is STOP:
            return 1
        if entry is SKIP:
            break
        readings.append(entry['value'])
        off = abs(entry['value'] - at_mark['span_mm'])
        if off > bench.args.warn_fraction * at_mark['span_mm']:
            log('  that is %.2f mm from what the fit predicts (%.3f mm), '
                'which is what a wrong focal length looks like. Take the other '
                'two before deciding anything.'
                % (off, at_mark['span_mm']))
    if len(readings) < 2:
        bench.note('stopped: fewer than two span readings, so there is no '
                   'spread and no error bar on the number being scored')
        return 1
    median = statistics.median(readings)
    spread = max(readings) - min(readings)
    bench.record['span_readings_mm'] = readings
    bench.record['span_spread_mm'] = round(spread, 3)
    bench.calculated('span_median_mm', median,
                     ['span_%d' % index for index in range(1, len(readings) + 1)],
                     'median of the readings taken without moving the card')
    log('  readings %s mm: median %.3f, spread %.3f'
        % (readings, median, spread))

    for prompt_id, text in (
            ('span_edge',
             'Optional: the same span read rule end to end (empty to skip). '
             'This is the reading that carries the rule\'s own end error.'),
            ('span_above',
             'Optional: the span about 50 mm above the mark, without moving '
             'the card. This is the squareness check, not the result.'),
            ('span_below',
             'Optional: the span about 50 mm below the mark.')):
        entry = bench.ask_number(prompt_id, text, minimum=1.0)
        if entry is STOP:
            return 1
        if isinstance(entry, dict):
            bench.record.setdefault('squareness', {})[prompt_id] = entry['value']

    answer = bench.ask_answer(
        'gaps_mm',
        'The gaps between neighbouring traced lines at the mark, in '
        'millimetres, space separated, in the order printed below - that is '
        'the fit\'s own line order, which is rank across the frame and not '
        'necessarily left to right on the card:\n%s\nEmpty to skip.'
        % '\n'.join('    %-16s fit says %7.2f mm' % (pair, gap)
                    for pair, gap in zip(gap_pairs(at_mark),
                                         gaps_of(at_mark))))
    measured_gaps = []
    if isinstance(answer, str):
        measured_gaps = [value for value in
                         (number(part) for part in
                          answer.replace(',', ' ').split())
                         if value is not None]
    verdict = gap_verdict(gaps_of(at_mark), measured_gaps, gap_pairs(at_mark))
    if verdict:
        bench.record['gap_pattern'] = verdict
        if verdict['matched']:
            log('  pattern matches: the widest gap read at position %d, the '
                'narrowest at %d, worst gap off by %.2f mm'
                % (verdict['widest_gap_position'],
                   verdict['narrowest_gap_position'],
                   verdict['max_difference_mm']))
        else:
            bench.warn('the gap pattern read is not the shape the fit predicts',
                       '%s. The lines on the card may not be the lines the fit '
                       'traced - a line dropped, or two merged - so check which '
                       'line is which before trusting the span. The span itself '
                       'is still scored on its own arithmetic.'
                       % verdict['reason'])
    answer = bench.ask_answer(
        'line0_end',
        'Which physical line is line-0, now that the pattern has been matched? '
        'Say which end of the card it is on (empty to skip).')
    if isinstance(answer, str):
        bench.record['line0_end'] = answer

    code, score = score_span(bench, geometry, median, distance_mm)
    log('')
    log('  Putting the unit back and auditing it.')
    audit_unit(bench, closing=True)
    verdict = decide(bench)
    write_sheet(bench)
    return verdict


# ------------------------------------------------------------------ BENCH-02

def run_passthrough(bench, argv, role):
    """Run a tool with the terminal handed to it, and record that it ran.

    The sweep driver is interactive: it asks for a tape reading at every
    placement. Running it with its output captured would put those prompts
    behind a pipe and the operator in front of a silent screen, which is how an
    interactive tool ends up driven blind.
    """
    argv = [str(part) for part in argv]
    if bench.args.dry_run:
        bench.log('$ [dry run] %s' % ' '.join(argv))
        bench.record['commands'].append({'argv': argv, 'role': role,
                                         'exit_code': None, 'seconds': 0.0,
                                         'dry_run': True,
                                         'output': 'stdio handed to the tool'})
        bench.save()
        return 0
    bench.log('$ %s' % ' '.join(argv))
    started = time.time()
    try:
        code = subprocess.run(argv).returncode
    except (OSError, subprocess.SubprocessError) as exc:
        bench.log('  %s' % exc)
        code = 1
    bench.record['commands'].append({
        'argv': argv, 'role': role, 'exit_code': code,
        'seconds': round(time.time() - started, 2),
        'output': 'stdio handed to the tool; its own record holds the detail',
    })
    bench.save()
    return code


def sweep_command(bench):
    """The sweep, with this session's settings handed to the tool that walks it."""
    argv = [sys.executable, COLLECT_TOOL, '--session', bench.args.session,
            '--distances'] + ['%g' % distance
                              for distance in bench.args.distances]
    argv += ['--holdout-mm', '%g' % bench.args.holdout_mm,
             '--max-error-mm', '%g' % bench.args.max_error_mm,
             '--repeats', bench.args.repeats,
             '--preset', bench.args.preset, '--exposure', bench.args.exposure,
             '--frames', bench.args.frames, '--skip', bench.args.skip,
             '--fps', bench.args.fps]
    if bench.args.node:
        argv += ['--node', bench.args.node]
    return argv


def bench02(bench):
    """BENCH-02: the distance sweep, taken by the tool that already walks it.

    `pika_collect_distance.py` asks for the tape reading at every placement,
    checks each capture against its control, and refuses a sweep the fit would
    refuse at the end. Standing between it and the bench with a second set of
    prompts would only create a second record for the two of them to disagree
    with, so this runs the audit, hands the terminal over, and records what came
    back.
    """
    log = bench.log
    if not bench.start('BENCH-02', 'distance sweep for the scene fit'):
        return 2
    bench.record['tolerances'] = {
        'holdout_mm': bench.args.holdout_mm,
        'max_error_mm': bench.args.max_error_mm,
        'distances_mm': list(bench.args.distances),
    }
    bench.ask_operator()
    bench.ask_instruments()
    if not audit_unit(bench) and not bench.args.force:
        log('  not sweeping with the unit in that state.')
        bench.note('stopped: the unit audit did not pass')
        return 2
    code = run_passthrough(bench, sweep_command(bench),
                           'distance sweep (pika_collect_distance.py)')
    collect_path = os.path.join(bench.args.session, 'collect.json')
    collect = read_json(collect_path) or {}
    bench.artifact(collect_path, 'sweep record written by the sweep tool')
    fit = collect.get('fit') or {}
    bench.record['sweep'] = {
        'exit_code': code,
        'fit_status': fit.get('status'),
        'holdout_max_error_mm': fit.get('holdout_max_error_mm'),
        'max_error_mm': fit.get('max_error_mm'),
        'placements': [{'label': entry.get('label'),
                        'requested_mm': entry.get('requested_mm'),
                        'measured_mm': entry.get('measured_mm'),
                        'status': entry.get('status'),
                        'problems': entry.get('problems') or []}
                       for entry in collect.get('placements') or []],
    }
    bench.save()
    audit_unit(bench, closing=True)
    if fit.get('status') == 'validated':
        bench.record['decision'] = {'status': 'pass', 'reasons': [],
                                    'decided_utc': utc_now()}
        log('')
        log('DECISION: pass - the sweep fitted and the holdout came back to '
            '%g mm inside %g mm' % (fit.get('holdout_max_error_mm') or 0.0,
                                    bench.args.max_error_mm))
    else:
        reasons = []
        if code:
            reasons.append('the sweep tool exited %d' % code)
        reasons.append('the sweep did not come back validated: %s'
                       % (fit.get('status') or 'no fit was attempted'))
        bench.record['decision'] = {'status': 'fail', 'reasons': reasons,
                                    'decided_utc': utc_now()}
        log('')
        log('DECISION: fail')
        for reason in reasons:
            log('  - %s' % reason)
    bench.save()
    write_sheet(bench)
    return 0 if bench.record['decision']['status'] == 'pass' else 3


# ------------------------------------------------------------------ BENCH-03

DROPOUT_CELLS = (
    ('A', 'nothing - repeat the baseline at the same distance',
     'exposure, preset, card, lamp, distance'),
    ('B', 'exposure only', 'distance, preset, card, lamp'),
    ('C', 'card height by a few millimetres, same tape reading',
     'exposure, preset, distance'),
    ('D', 'card angle, deliberately tilted a little',
     'exposure, preset, distance'),
    ('E', 'the room lamp blocked or not', 'everything else'),
    ('F', 'the settle time before streaming', 'everything else'),
)


def dropout_verdict(bench):
    """Whether the dropout has an explanation, by the protocol's own rule.

    The rule is written down before the matrix is run: the dropout is explained
    when the baseline repeat loses a line, a cell that changes one named thing
    does not, and putting that one change back brings the dropout back. Two of
    those three are things only the person at the bench can say, so they are
    asked for rather than inferred.
    """
    log = bench.log
    cells = bench.record.get('cells') or []
    baseline = next((cell for cell in cells if cell['cell'] == 'A'), None)
    answer = bench.ask_answer(
        'explained_by',
        'Does any cell name a change that keeps all %d lines? Name the cell '
        '(A-F), or empty for none:' % bench.args.min_lines)
    named = str(answer).strip().upper() if isinstance(answer, str) else ''
    cell = next((item for item in cells if item['cell'] == named), None)
    reasons = []
    if baseline is None:
        reasons.append('cell A was not run, so there is no baseline to say '
                       'whether the dropout reproduced at all')
    elif (baseline.get('lines') or {}).get('count', 0) >= bench.args.min_lines:
        reasons.append('the baseline repeat traced %d line(s), so the dropout '
                       'did not reproduce in this session: that is a finding, '
                       'not an explanation'
                       % (baseline.get('lines') or {}).get('count', 0))
    if not cell:
        reasons.append('no cell was named as the one that keeps every line')
    elif (cell.get('lines') or {}).get('count', 0) < bench.args.min_lines:
        reasons.append('cell %s traced %d line(s), so it does not keep every '
                       'line and cannot be the explanation'
                       % (cell['cell'],
                          (cell.get('lines') or {}).get('count', 0)))
    else:
        reverted = bench.ask_answer(
            'change_reverted',
            'Put the change in cell %s back and capture again if you have not: '
            'did the dropout come back? y or n:' % cell['cell'])
        if str(reverted).lower() not in ('y', 'yes'):
            reasons.append('cell %s keeps every line, but putting the change '
                           'back did not bring the dropout back, so that change '
                           'is not what was doing it' % cell['cell'])
    status = 'pass' if not reasons else 'finding'
    bench.record['decision'] = {
        'status': status,
        'reasons': reasons,
        'explained_by': named or None,
        'decided_utc': utc_now(),
    }
    bench.save()
    log('')
    log('DECISION: %s' % status.upper())
    for reason in reasons:
        log('  - %s' % reason)
    return 0 if status == 'pass' else 1


def bench03(bench):
    """BENCH-03: which lines are present when one thing at a time changes.

    Every cell is its own lit capture plus control in its own directory, and
    every cell is recorded whether or not it helps. A cell that was skipped is
    recorded as skipped: a matrix with holes in it that does not say where they
    are is how a bench ends up believing the change that happened to be run
    last.
    """
    log = bench.log
    if not bench.start('BENCH-03', 'line presence, one change at a time'):
        return 2
    bench.record['tolerances'] = {'min_lines': bench.args.min_lines,
                                  'distance_mm': bench.args.nominal_mm}
    bench.ask_operator()
    bench.ask_instruments()
    if not audit_unit(bench) and not bench.args.force:
        log('  not running the matrix with the unit in that state.')
        bench.note('stopped: the unit audit did not pass')
        return 2
    cells = bench.record.setdefault('cells', [])
    wanted = [str(cell).upper() for cell in bench.args.cells]
    for name, changes, fixed in DROPOUT_CELLS:
        if name not in wanted:
            continue
        log('')
        log('Cell %s changes %s. It holds %s fixed.' % (name, changes, fixed))
        answer = bench.ask_answer('cell_%s_confirmed' % name,
                                  'Make that change, check nothing else moved, '
                                  'then type y (anything else stops the '
                                  'matrix):')
        if str(answer).lower() not in ('y', 'yes'):
            log('  the matrix stops here; the cells already captured stay in '
                'the record.')
            break
        entry = bench.ask_number('cell_%s_distance_mm' % name,
                                 'The tape reading for this cell:',
                                 minimum=20.0, maximum=2000.0)
        if entry is STOP:
            break
        distance_mm = entry['value'] if isinstance(entry, dict) else None
        exposure = settle = None
        if name == 'B':
            entry = bench.ask_number('cell_B_exposure',
                                     'What exposure does this cell use?',
                                     minimum=1)
            if entry is STOP:
                break
            if isinstance(entry, dict):
                exposure = int(entry['value'])
        if name == 'F':
            entry = bench.ask_number('cell_F_settle',
                                     'What settle time, in seconds, before '
                                     'streaming?', minimum=0.0)
            if entry is STOP:
                break
            if isinstance(entry, dict):
                settle = entry['value']
        label = 'cell%s' % name
        lit_dir, control_dir = capture_pair(bench, label, distance_mm,
                                            exposure, settle)
        if lit_dir is None:
            cells.append({'cell': name, 'status': 'capture failed',
                          'distance_mm': distance_mm, 'lines': {'count': 0}})
            bench.save()
            break
        summary = measure_pair(bench, label, distance_mm)
        lines = line_positions(summary) if summary else {
            'count': 0, 'positions': [], 'gaps': [], 'axis': None}
        observed = bench.ask_answer(
            'cell_%s_observed' % name,
            'On the card, how many lines do you see, and is any missing line '
            'absent from the frame or present and too faint? (empty to skip)')
        cells.append({
            'cell': name,
            'status': 'done',
            'changes': changes,
            'distance_mm': distance_mm,
            'exposure': exposure if exposure is not None
            else bench.args.exposure,
            'settle': settle,
            'lines': lines,
            'observed': observed if isinstance(observed, str) else '',
            'traced': lines['count'] >= bench.args.min_lines,
        })
        bench.save()
        log('  cell %s: %d line(s) traced at %s mm%s'
            % (name, lines['count'], distance_mm,
               '' if lines['count'] >= bench.args.min_lines
               else ' - fewer than %d, which is the dropout'
               % bench.args.min_lines))
    audit_unit(bench, closing=True)
    verdict = dropout_verdict(bench)
    write_sheet(bench)
    return verdict


# ------------------------------------------------------------- results sheet

def render_sheet(record):
    """The results sheet, in the section order of the protocol's template.

    Rendered out of the record rather than typed up at the bench: a sheet
    written by hand is a second place for the numbers to live, and the two of
    them drift apart. Re-running `pika_bench.py sheet --session DIR` after
    editing the record re-renders it, which is also how a session interrupted
    part-way still gets a sheet saying what it got to.
    """
    out = []
    _render_header(record, out.append)
    _render_readings(record, out.append)
    _render_analysis(record, out.append)
    _render_provenance(record, out.append)
    return '\n'.join(out) + '\n'


def _render_header(record, add):
    add('# %s - %s' % (record.get('protocol'), record.get('title') or ''))
    add('')
    add('Written by `tools/pika_bench.py` from `%s`. Raw readings and calculated '
        'values are kept apart because a calculated value inherits every error '
        'in the readings it names.' % RECORD_NAME)
    add('')
    add('| | |')
    add('| --- | --- |')
    add('| Session | `%s` |' % record.get('session'))
    add('| Operator | %s |' % (record.get('operator') or 'not recorded'))
    add('| Started | %s |' % record.get('started_utc'))
    add('| Updated | %s |' % record.get('updated_utc'))
    add('| Dry run | %s |'
        % ('yes - nothing was sent to the unit'
           if record.get('dry_run') else 'no'))
    add('')
    add('## Instruments')
    add('')
    if not record.get('instruments'):
        add('None recorded. Every millimetre below is therefore unattributed: '
            'a span of 88.5 mm means different things off a steel rule and off '
            'a caliper.')
    else:
        add('| Instrument | Reads to / calibration |')
        add('| --- | --- |')
        for instrument in record['instruments']:
            add('| %s | %s |' % (instrument.get('name'),
                                 instrument.get('resolution') or 'not stated'))
    add('')
    add('## Unit state')
    add('')
    add('| | opening audit | closing audit |')
    add('| --- | --- | --- |')
    opening = record.get('unit_audit') or {}
    closing = record.get('closing_audit') or {}
    add('| Clean | %s | %s |'
        % (opening.get('clean', 'not run'), closing.get('clean', 'not run')))
    add('| Lit gates | %s | %s |'
        % (opening.get('lit_gates', '-'), closing.get('lit_gates', '-')))
    add('| Exposure | %s | %s |'
        % (opening.get('exposure', '-'), closing.get('exposure', '-')))
    add('| Mode | %s | %s |'
        % (opening.get('mode', '-'), closing.get('mode', '-')))
    add('')
    geometry = record.get('geometry') or {}
    if geometry:
        add('## The fit being scored')
        add('')
        add('| | |')
        add('| --- | --- |')
        add('| Artifact | `%s` |' % geometry.get('path'))
        add('| SHA-256 | `%s` |' % geometry.get('sha256'))
        add('| Depth status | %s |' % geometry.get('status'))
        add('| Fitted range | %s mm |' % geometry.get('fitted_range_mm'))
        add('| Lines fitted | %s |' % geometry.get('lines'))
        add('| Lines run | %s, separated along the %s |'
            % (geometry.get('axis'), geometry.get('separation_axis')))
        add('| Principal %s | %s |'
            % (geometry.get('read_axis'), geometry.get('read_principal')))
        add('| Focal (%s) | %s |' % (geometry.get('focal_key'),
                                     geometry.get('focal')))
        add('')
        add('The artifact above is not written to by this session. The scored '
            'calibration this session wrote is in the artifacts list at the '
            'end.')


def _render_readings(record, add):
    """What was read off an instrument, and what was computed from it."""
    add('')
    add('## Raw readings')
    add('')
    add('As typed. `answer` is what was said at the prompt; `value` is what was '
        'parsed out of it.')
    add('')
    if not record.get('raw'):
        add('None taken.')
    else:
        add('| Prompt | Answer | Value | Unit | Instrument | When |')
        add('| --- | --- | --- | --- | --- | --- |')
        for entry in record['raw']:
            add('| `%s` | %s | %s | %s | %s | %s |'
                % (entry.get('id'), entry.get('answer'), entry.get('value'),
                   entry.get('unit'), entry.get('instrument') or '-',
                   entry.get('taken_utc')))
    add('')
    add('## Calculated values')
    add('')
    if not record.get('calculated'):
        add('None computed.')
    else:
        add('| Name | Value | From | How |')
        add('| --- | --- | --- | --- |')
        for entry in record['calculated']:
            add('| `%s` | %s | %s | %s |'
                % (entry.get('name'), entry.get('value'),
                   ', '.join('`%s`' % name for name in entry.get('from') or []),
                   entry.get('formula')))


def _render_analysis(record, add):
    """The comparison the experiment was for, and what it does not settle."""
    add('')
    add('## Analysis')
    add('')
    height = record.get('height') or {}
    if height:
        add('| | |')
        add('| --- | --- |')
        add('| Measured distance | %s mm |'
            % record.get('measured_distance_mm'))
        add('| Marked height | %s %s |'
            % (height.get('read_axis'), height.get('mark')))
        add('| Offset from the principal %s | %s |'
            % (height.get('read_axis'), height.get('offset')))
        add('| Traced over %ss | %s |'
            % (height.get('read_axis'), height.get('traced_range')))
        add('| Predicted span at the mark | %s mm |'
            % height.get('predicted_span_at_mark_mm'))
        add('| Predicted span at the principal %s | %s mm |'
            % (height.get('read_axis'),
               height.get('predicted_span_at_principal_mm')))
    readings = record.get('span_readings_mm')
    if readings:
        median = next((entry['value'] for entry in record.get('calculated')
                       or [] if entry.get('name') == 'span_median_mm'), None)
        add('')
        add('Span readings %s mm; median %s mm; spread %s mm.'
            % (readings, median, record.get('span_spread_mm')))
    squareness = record.get('squareness') or {}
    if squareness:
        add('')
        add('Squareness check, not the result: about 50 mm above the mark '
            '%s mm, about 50 mm below %s mm, rule end to end %s mm.'
            % (squareness.get('span_above'), squareness.get('span_below'),
               squareness.get('span_edge')))
    lines = record.get('lines')
    if lines:
        add('')
        add('Traced lines: %s, at %s px along the %s, neighbour gaps %s px, '
            'traced over %ss %s.'
            % (lines.get('count'), lines.get('positions'),
               lines.get('separation_axis'), lines.get('gaps'),
               lines.get('read_axis'), lines.get('read_range')))
        if lines.get('ids'):
            add('')
            add('Ranks traced: %s.' % ', '.join(lines['ids']))
    pattern = record.get('gap_pattern')
    if pattern:
        add('')
        add('Gap pattern, in the fit\'s own line order %s: predicted %s mm, '
            'read %s mm, worst difference %s mm. Shape %s. %s'
            % (pattern.get('pairs'), pattern.get('predicted_mm'),
               pattern.get('measured_mm'), pattern.get('max_difference_mm'),
               'matched' if pattern.get('matched') else 'NOT matched',
               pattern.get('reason') or ''))
        if not pattern.get('matched'):
            add('')
            add('The shape mismatch is a warning and not a failed measurement: '
                'these gaps differ from one another by a few per cent, which a '
                'rule at a bench cannot reliably rank. What it says is that '
                'which line is which may be wrong, and the span is measured '
                'between two named lines.')
        if record.get('line0_end'):
            add('')
            add('`line-0` on the card: %s' % record.get('line0_end'))
    scoring = record.get('scoring') or {}
    score = scoring.get('lateral_scale')
    if score:
        add('')
        add('### Lateral scale')
        add('')
        add('| | |')
        add('| --- | --- |')
        add('| Scored at | %s mm |' % score.get('distance_mm'))
        add('| Predicted span | %s mm |' % score.get('predicted_span_mm'))
        add('| Measured span | %s mm |' % score.get('measured_span_mm'))
        add('| Error | %s mm (%s%%) |'
            % (score.get('error_mm'),
               round(100.0 * (score.get('error_fraction') or 0.0), 3)))
        add('| Tolerance | %s%% |'
            % round(100.0 * (score.get('tolerance_fraction') or 0.0), 3))
        add('| Status | %s |' % score.get('status'))
        add('| Focal in the artifact (%s) | %s |'
            % (score.get('focal_key'), score.get('intrinsics_focal')))
        add('| Focal the span implies | %s |' % score.get('implied_focal'))
        add('| Scoring exit code | %s |' % scoring.get('exit_code'))
        add('| Depth fit status | %s |' % scoring.get('depth_status'))
    elif scoring:
        add('')
        add('The span was not scored (exit %s). Problems reported: %s'
            % (scoring.get('exit_code'),
               scoring.get('problems') or 'none reported'))
    sweep = record.get('sweep')
    if sweep:
        add('')
        add('### Sweep')
        add('')
        add('| Placement | Requested | Measured | Status |')
        add('| --- | --- | --- | --- |')
        for entry in sweep.get('placements') or []:
            add('| %s | %s mm | %s mm | %s |'
                % (entry.get('label'), entry.get('requested_mm'),
                   entry.get('measured_mm'), entry.get('status')))
        add('')
        add('Fit status `%s`; holdout error %s mm against %s mm.'
            % (sweep.get('fit_status'), sweep.get('holdout_max_error_mm'),
               sweep.get('max_error_mm')))
    cells = record.get('cells')
    if cells:
        add('')
        add('### Dropout matrix')
        add('')
        add('| Cell | Changes | Distance mm | Exposure | Lines traced | On the '
            'card |')
        add('| --- | --- | --- | --- | --- | --- |')
        for cell in cells:
            add('| %s | %s | %s | %s | %s | %s |'
                % (cell.get('cell'), cell.get('changes'),
                   cell.get('distance_mm'), cell.get('exposure'),
                   (cell.get('lines') or {}).get('count'),
                   cell.get('observed') or '-'))
    decision = record.get('decision') or {}
    add('')
    add('## Decision: %s' % str(decision.get('status', 'incomplete')).upper())
    add('')
    if decision.get('reasons'):
        for reason in decision['reasons']:
            add('- %s' % reason)
    else:
        add('- no tolerance was missed')
    tolerances = decision.get('tolerances') or record.get('tolerances') or {}
    if tolerances:
        add('')
        add('Tolerances fixed before the readings were taken: %s'
            % ', '.join('%s = %s' % (key, tolerances[key])
                        for key in sorted(tolerances)))
    if record.get('protocol') == 'BENCH-01':
        add('')
        add('### What this does not settle')
        add('')
        add('The other image axis, the skew between the axes, and the behaviour '
            'off the one depth the span was measured at. A `consistent` score '
            'settles the lateral scale along the axis the span was measured '
            'across, at that depth, and nothing wider.')


def _render_provenance(record, add):
    """What was checked, what was run, and what was written."""
    add('')
    add('## Preconditions')
    add('')
    if not record.get('checks'):
        add('None recorded.')
    else:
        for check in record['checks']:
            add('- [%s] %s%s' % ('ok' if check.get('ok') else 'NO',
                                 check.get('name'),
                                 ' (%s)' % check['detail']
                                 if check.get('detail') else ''))
    add('')
    add('## Warnings')
    add('')
    add('Things that were surprising but did not stop the measurement. A '
        'failed precondition above says the run did not mean what it claims; '
        'these say to look again at one part of it.')
    add('')
    if not record.get('warnings'):
        add('None.')
    else:
        for warning in record['warnings']:
            add('- %s%s' % (warning.get('name'),
                            ': %s' % warning['detail']
                            if warning.get('detail') else ''))
    add('')
    add('## Commands run')
    add('')
    add('Every tool this session drove, with what it returned. The point of '
        'printing them is that the next person reads what ran, not what was '
        'meant to run.')
    add('')
    add('| Role | Exit | Seconds | Command |')
    add('| --- | --- | --- | --- |')
    for entry in record.get('commands') or []:
        add('| %s | %s | %s | `%s` |'
            % (entry.get('role'),
               'not run' if entry.get('dry_run') else entry.get('exit_code'),
               entry.get('seconds'), ' '.join(entry.get('argv') or [])))
    add('')
    add('## Artifacts')
    add('')
    add('| Role | Path | SHA-256 |')
    add('| --- | --- | --- |')
    for entry in record.get('artifacts') or []:
        add('| %s | `%s` | `%s` |' % (entry.get('role'), entry.get('path'),
                                      entry.get('sha256') or '-'))
    add('')
    add('## Notes')
    add('')
    if not record.get('notes'):
        add('None.')
    else:
        for entry in record['notes']:
            add('- %s (%s)' % (entry.get('text'), entry.get('utc')))


def write_sheet(bench):
    """Render the sheet into the session directory, beside the record."""
    path = os.path.join(bench.args.session, SHEET_NAME)
    temporary = path + '.tmp'
    with open(temporary, 'w') as handle:
        handle.write(render_sheet(bench.record))
    os.replace(temporary, path)
    bench.artifact(path, 'results sheet')
    bench.log('')
    bench.log('sheet: %s' % path)
    return path


# ------------------------------------------------------------- the subcommands

def audit(bench):
    """Open a session, audit the unit, and stop. Nothing is driven."""
    if not bench.start('AUDIT', 'unit state at the bench'):
        return 2
    bench.ask_operator()
    bench.ask_instruments()
    clean = audit_unit(bench)
    bench.record['decision'] = {
        'status': 'pass' if clean else 'fail',
        'reasons': [] if clean else ['the unit was not dark, or a gate could '
                                     'not be read'],
        'decided_utc': utc_now(),
    }
    bench.save()
    write_sheet(bench)
    return 0 if clean else 3


def render_only(bench):
    """Re-render a sheet from a record already on disk."""
    record = read_json(os.path.join(bench.args.session, RECORD_NAME))
    if record is None:
        bench.log('ERROR: no %s in %s to render.'
                  % (RECORD_NAME, bench.args.session))
        return 2
    path = os.path.join(bench.args.session, SHEET_NAME)
    with open(path, 'w') as handle:
        handle.write(render_sheet(record))
    bench.log('%s' % path)
    return 0


def parse_args(argv=None):
    """The command line. Every tolerance is here, not inside the run."""
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument('--session', required=True, metavar='DIR',
                        help='new directory for this experiment; created by '
                             'this tool, and refused if it already holds a '
                             'record (see --resume)')
    common.add_argument('--resume', action='store_true',
                        help='carry on with the record already in --session '
                             'instead of refusing to touch it')
    common.add_argument('--answers', metavar='FILE',
                        help='JSON object of {prompt name: answer} for the '
                             'manual readings; anything it does not supply is '
                             'asked for at the keyboard')
    common.add_argument('--dry-run', action='store_true',
                        help='rehearse the whole procedure, prompts included, '
                             'and send nothing to the unit')
    common.add_argument('--node', default=None,
                        help='XU-bearing capture node, for every tool driven')
    common.add_argument('--expect-mode', default=None,
                        help='also fail the audit unless the unit is found in '
                             'this work mode')
    common.add_argument('--force', action='store_true',
                        help='carry on after a failed precondition, and write '
                             'the failure into the sheet')
    common.add_argument('--units', default='mm',
                        help='the unit every reading is asked for in '
                             '(default %(default)s)')
    common.add_argument('--preset', default=DEFAULT_PRESET,
                        help='the lit pattern the unit was measured with '
                             '(default %(default)s)')
    common.add_argument('--exposure', type=int, default=DEFAULT_EXPOSURE)
    common.add_argument('--frames', type=int, default=DEFAULT_FRAMES)
    common.add_argument('--skip', type=int, default=DEFAULT_SKIP)
    common.add_argument('--fps', type=int, default=DEFAULT_FPS)

    parser = argparse.ArgumentParser(
        prog='pika_bench.py',
        description=__doc__.splitlines()[0],
        epilog='The procedure itself is docs/PIKA_BENCH_PROTOCOL.md; this '
               'drives the tools around it and keeps the record. Exit 0 only '
               'when the experiment ran and its decision passed.',
        formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest='command', metavar='EXPERIMENT')

    sub.add_parser('audit', parents=[common],
                   help='audit the unit and open a record; drives nothing')

    one = sub.add_parser('bench01', parents=[common],
                         help='BENCH-01: the lateral scale at one distance')
    one.add_argument('--geometry', default=DEFAULT_GEOMETRY,
                     help='the geometry artifact the span is scored against '
                          '(default %(default)s)')
    one.add_argument('--nominal-mm', type=float, default=250.0,
                     help='where to aim the card; the tape reading is still '
                          'what gets scored (default %(default)s)')
    one.add_argument('--max-spread-mm', type=float, default=MAX_SPREAD_MM,
                     help='how far the repeated span readings may disagree and '
                          'still be a result (default %(default)s)')
    one.add_argument('--max-height-rows', type=float, default=MAX_HEIGHT_ROWS,
                     help='how far the mark may sit from the principal height '
                          '(default %(default)s)')
    one.add_argument('--min-lines', type=int, default=MIN_LINES,
                     help='lines that have to be traced for the prediction to '
                          'apply (default %(default)s)')
    one.add_argument('--lateral-tolerance-fraction', type=float, default=None,
                     help='recorded for the sheet; the scoring itself uses '
                          'pika_depth.py\'s own tolerance')
    one.add_argument('--warn-fraction', type=float, default=0.05,
                     help='how far a span reading may sit from the prediction '
                          'before the tool says so out loud')

    two = sub.add_parser('bench02', parents=[common],
                         help='BENCH-02: the distance sweep, taken by '
                              'pika_collect_distance.py')
    two.add_argument('--distances', type=float, nargs='+',
                     default=[150.0, 175.0, 200.0, 250.0, 300.0])
    two.add_argument('--holdout-mm', type=float, default=250.0)
    two.add_argument('--max-error-mm', type=float, default=10.0)
    two.add_argument('--repeats', type=int, default=1)

    three = sub.add_parser('bench03', parents=[common],
                           help='BENCH-03: line presence, one change at a time')
    three.add_argument('--cells', nargs='+', default=list('ABCDEF'),
                       metavar='CELL', help='which cells of the matrix to run')
    three.add_argument('--nominal-mm', type=float, default=150.0,
                       help='the distance the matrix starts from')
    three.add_argument('--min-lines', type=int, default=MIN_LINES,
                       help='lines that have to be traced for a cell to count '
                            'as keeping them all (default %(default)s)')

    sub.add_parser('sheet', parents=[common],
                   help='re-render bench_results.md from a record on disk')

    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        parser.exit(2)
    if getattr(args, 'lateral_tolerance_fraction', None) is None:
        try:
            import pika_depth  # noqa: PLC0415
            args.lateral_tolerance_fraction = (
                pika_depth.LATERAL_TOLERANCE_FRACTION)
        except ImportError:
            args.lateral_tolerance_fraction = 0.02
    return args


HANDLERS = {'audit': audit, 'bench01': bench01, 'bench02': bench02,
            'bench03': bench03, 'sheet': render_only}


def main(argv=None, ask=input, log=print, run_fn=None):
    """One bench session, from the audit to the sheet.

    `ask` and `run_fn` are parameters rather than globals for the same reason
    `pika_collect_distance.py` takes them: the judgement in here - what is
    asked for, what is refused, what is recorded - is testable at the prompt
    and command boundaries without a unit on a bench.
    """
    args = parse_args(argv)
    bench = Bench(args, log=log, ask=ask, run_fn=run_fn)
    code = HANDLERS[args.command](bench)
    unused = sorted(set(bench.answers) - bench.used)
    if unused:
        log('note: --answers supplied %s, which this run never asked for. '
            'Either the run stopped early or those names are wrong.' % unused)
    return code


if __name__ == '__main__':
    sys.exit(main())
