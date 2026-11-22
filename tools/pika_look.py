#!/usr/bin/env python3
"""
Write the buffers of a recording out as pictures, because a number cannot be
looked at.

Every measurement in `pika_scene.py` reduces the frames to scalars - means,
counts, spans - and scalars can be wrong in a way the reader cannot see. The
line count of the bench cardboard read 121 and stable, which looked like a
measurement; the picture of the same difference shows what it was. This tool
writes the pictures that settle what a scene is:

  ambient.png        the scene with the projector dark
  lit.png            the same scene in the same period with it lit
  difference.png     lit - ambient, the pattern with the scene removed
  difference-mean.png  the mean over observations: what is reproducible
  difference-zoom.png  a crop of that mean, magnified, at pixel size
  control-mean.png   the same subtraction on a run with the gates closed
  projector.png      this run's difference with that control taken out
  lines-traced.png   each line followed along the frame, marked and numbered

One rule governs the writing, and it is the reason this is a tool rather than a
few lines in a scratch script: **a difference image has to be shown at its real
contrast.** Stretching whatever range a difference happens to occupy out to full
black-white turns a flat field of sensor noise into a picture with structure in
it, and a picture persuades in a way that a printed range does not. So the
stretch window is reported every time, and a difference whose real range is
smaller than one level is written flat and said to be flat.

Usage:

  python3 tools/pika_look.py captures/m3-target/gatecheck-line-mode-6
  python3 tools/pika_look.py CAPTURE --zoom 300:420:4 --period 3
  python3 tools/pika_look.py CAPTURE --control CONTROL --trace \\
      --window 0:60 --upscale 2
"""

import argparse
import os
import struct
import sys
import zlib

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from pika_replay import buffer_of, load_recording, observations  # noqa: E402
from pika_scene import DEFAULT_MIN_SIGNAL, line_axis, line_centers  # noqa: E402

# Below this many levels of real range the difference is flat, and stretching it
# to full contrast would be drawing the sensor's noise, not the scene. One level
# is the quantisation step of the 8-bit buffer itself.
FLAT_RANGE_LEVELS = 1.0


def png_gray(width, height, samples):
    """An 8-bit grayscale PNG, written with nothing but the standard library.

    `samples` is row-major, one byte per pixel, no filter bytes: the filter byte
    is added here, per row, as the format requires.
    """
    raw = bytearray()
    for row in range(height):
        raw.append(0)  # filter type 0 (None): the row is stored as it is
        raw.extend(samples[row * width:(row + 1) * width])

    def chunk(kind, body):
        return (struct.pack('>I', len(body)) + kind + body
                + struct.pack('>I', zlib.crc32(kind + body) & 0xffffffff))

    header = struct.pack('>IIBBBBB', width, height, 8, 0, 0, 0, 0)
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', header)
            + chunk(b'IDAT', zlib.compress(bytes(raw), 6)) + chunk(b'IEND', b''))


def png_rgb(width, height, samples):
    """A 24-bit RGB PNG, same standard-library-only writer, one filter byte a row.

    Colour exists here for one reason: a traced line drawn over a grayscale
    picture in white disappears into the bright pixels it is meant to be sitting
    on, and drawn in black it disappears into the dark ones. A third channel is
    the smallest thing that makes the mark unambiguous.
    """
    raw = bytearray()
    for row in range(height):
        raw.append(0)
        raw.extend(samples[row * width * 3:(row + 1) * width * 3])

    def chunk(kind, body):
        return (struct.pack('>I', len(body)) + kind + body
                + struct.pack('>I', zlib.crc32(kind + body) & 0xffffffff))

    header = struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0)
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', header)
            + chunk(b'IDAT', zlib.compress(bytes(raw), 6)) + chunk(b'IEND', b''))


def stretch_array(values, lo=None, hi=None):
    """Map `values` to 0..255 as an array: (array, lo_used, hi_used, flat).

    The same rule as `stretch`, which is built on this: the window is part of
    the return, and a range under FLAT_RANGE_LEVELS is written flat and called
    flat instead of being normalised to full contrast.
    """
    values = np.asarray(values, dtype=float)
    low = float(values.min()) if lo is None else float(lo)
    high = float(values.max()) if hi is None else float(hi)
    # Checked before any division: a field with no range at all is the flat case
    # too, and giving it a range of one level to divide by would report it as
    # having something to show.
    if (high - low) < FLAT_RANGE_LEVELS:
        # Show the mean level rather than a stretched lie: the picture is then
        # uniform, which is the truth about the difference.
        level = int(round(np.clip(np.mean(values), 0, 255)))
        return (np.full(values.shape, level, dtype=np.uint8), low, high, True)
    scaled = (values - low) * 255.0 / (high - low)
    return np.clip(scaled, 0, 255).astype(np.uint8), low, high, False


def stretch(values, lo=None, hi=None):
    """Map `values` to 0..255, returning (bytes, lo_used, hi_used, flat).

    A caller has to be told what window it looked through, so the window is part
    of the return, not a side effect.
    """
    array, low, high, flat = stretch_array(values, lo, hi)
    return array.tobytes(), low, high, flat


def zoom(values, row0, row1, col0, col1, factor):
    """A nearest-neighbour crop of `values`, magnified `factor` times.

    Nearest neighbour on purpose: interpolation invents pixel values, and the
    thing being looked at is whether a piece of pattern is one pixel wide or
    five.
    """
    crop = np.asarray(values, dtype=float)[row0:row1, col0:col1]
    return np.repeat(np.repeat(crop, factor, axis=0), factor, axis=1)


def reproducibility(differences):
    """Mean Pearson r between the difference of one period and the next.

    This says whether the picture is stable. It does **not** say whether the
    picture is the projector, and the bench proved that: a run with every gate
    closed repeats at r = 0.86, because the two tagged buffers of a period are
    not identical instruments - bright features of the scene differ between the
    slots, consistently, period after period. That is a real, repeating
    difference and it is not light on the scene.

    So r near 1 rules out noise and rules out nothing else. The control for
    "is this the projector" is a run of the same scene with the gates closed,
    subtracted - which is what `--control` does. Measured here: r = 0.86 with
    the gates closed, 0.92 with gate 3 alone, 0.99 with 192=6 open.
    """
    if len(differences) < 2:
        return None
    scores = []
    for first, second in zip(differences, differences[1:]):
        a = first - first.mean()
        b = second - second.mean()
        denominator = float(np.sqrt((a * a).sum() * (b * b).sum()))
        if denominator > 0:
            scores.append(float((a * b).sum()) / denominator)
    return float(np.mean(scores)) if scores else None


# A line that drifts across the frame is one line, but a whole-frame profile sees
# several: measured on the bench at 192=0, seven frame-height lines came back as
# 16 centers, because each line moves about 15 columns over the height of the
# frame and in the transposed frame that puts one line across several rows. The
# tracer looks at the frame in bands along the direction the lines run instead,
# and joins what it finds in one band to the nearest position in the next.
TRACE_BAND = 32
TRACE_MAX_JUMP = 12
TRACE_MIN_SPAN = 0.5
TRACE_MIN_SEPARATION = 4

# A 3x5 pixel font, so the picture can say which number belongs to which line
# without a font library: five rows of three bits, read left to right, top down.
DIGITS = {
    '0': '111101101101111', '1': '010110010010111', '2': '111001111100111',
    '3': '111001111001111', '4': '101101111001001', '5': '111100111001111',
    '6': '111100111101111', '7': '111001001001001', '8': '111101111101111',
    '9': '111101111001111', ' ': '000000000000000',
}


def _thickness(row, across, min_signal):
    """How many positions around `across` the line stays above half its height.

    Measured on one row of the frame, not on the band's maximum: the maximum
    smears a drifting line over every column it passes through while crossing the
    band, and calling that smear the width would report the drift as thickness.
    The line's own centre at this row is searched for within three positions of
    where the track says it is, because it has moved a little since the band's
    middle.
    """
    low = max(0, across - 3)
    window = row[low:across + 4]
    if not len(window):
        return 0
    offset = low + int(np.argmax(window))
    half = max(min_signal + 1.0, float(row[offset]) / 2.0)
    reach = 1
    for direction in (-1, 1):
        index = offset + direction
        while 0 <= index < len(row) and row[index] >= half:
            reach += 1
            index += direction
    return reach


def trace_lines(values, min_signal=DEFAULT_MIN_SIGNAL, band=TRACE_BAND,
                max_jump=TRACE_MAX_JUMP, min_span=TRACE_MIN_SPAN, axis=None):
    """Follow each line along the frame, band by band.

    Returns (tracks, axis). A track is {'points': [(along, across), ...],
    'span': fraction of the frame it covers, 'width': median pixel width,
    'mid': its across-position at the middle band, 'drift': how far it moves}.

    The point of banding, rather than one profile over the whole frame, is that
    a drifting line stays one thing. Within a band the line positions are found
    the way the profiler finds them; between bands a position is joined to the
    open track nearest to where that track last was, if it is within max_jump.
    Two lines that cross therefore stay two lines, and one line that wanders
    stays one.
    """
    values = np.asarray(values, dtype=float)
    if axis is None:
        axis = line_axis(values, min_signal=min_signal)
    # The bands run **along** the lines, so a line that fades out over part of
    # its length simply misses those bands instead of being lost, and a line
    # that drifts is still one peak per band. For lines running top to bottom
    # that means bands of rows, which is the frame as it stands; for lines
    # running left to right it means bands of columns, which is the transpose.
    # In `work` the lines therefore always run left to right, `along` is a row
    # of work, and `across` is a position within that row.
    work = values if axis == 'vertical' else values.T
    rows, _columns = work.shape

    bands = []
    start = 0
    while start < rows:
        stop = min(rows, start + band)
        # The strongest level each position reaches anywhere inside the band, in
        # light levels rather than as a count of columns: a line that drifts
        # inside the band then still shows at its own height instead of being
        # counted away. Counting columns is what hid the bench lines here - they
        # are two or three columns wide, so a count threshold taken from the
        # frame size threw the bands between them out.
        profile = work[start:stop, :].max(axis=0)
        found = line_centers(profile, min_score=min_signal,
                             min_prominence=min_signal,
                             min_separation=TRACE_MIN_SEPARATION)
        bands.append({'start': start, 'stop': stop, 'profile': profile,
                      'middle': (start + stop - 1) // 2,
                      # The peak indices are positions along the profile, which
                      # runs across the band, not along it: no band offset here.
                      'positions': [int(position) for position in found]})
        start = stop

    tracks = []
    for record in bands:
        open_tracks = [track for track in tracks if track['missed'] <= 2]
        pairs = []
        for t_index, track in enumerate(open_tracks):
            for s_index, position in enumerate(record['positions']):
                distance = abs(position - track['points'][-1][1])
                if distance <= max_jump:
                    pairs.append((distance, t_index, s_index))
        pairs.sort()
        taken_tracks, taken_slots = set(), set()
        for _distance, t_index, s_index in pairs:
            # Nearest first, and one claim each: joining in track order lets a
            # track take a position a closer track was about to take.
            if t_index in taken_tracks or s_index in taken_slots:
                continue
            taken_tracks.add(t_index)
            taken_slots.add(s_index)
            open_tracks[t_index]['points'].append(
                (record['middle'], record['positions'][s_index]))
            open_tracks[t_index]['missed'] = 0
        for s_index, position in enumerate(record['positions']):
            if s_index not in taken_slots:
                tracks.append({'points': [(record['middle'], position)],
                               'missed': 0})
        for t_index, track in enumerate(open_tracks):
            if t_index not in taken_tracks:
                track['missed'] += 1

    needed = max(2, int(round(min_span * len(bands))))
    kept = []
    for track in tracks:
        if len(track['points']) < needed:
            continue
        # The line's width at each of its points, measured on the frame row the
        # point sits on rather than on the band's maximum.
        widths = [_thickness(work[along], across, min_signal)
                  for along, across in track['points']]
        along = [point[0] for point in track['points']]
        across = [point[1] for point in track['points']]
        kept.append({
            'points': track['points'],
            'span': (max(along) - min(along) + band) / float(rows),
            'width': float(np.median(widths)),
            'mid': float(across[len(across) // 2]),
            'drift': float(max(across) - min(across)),
        })
    kept.sort(key=lambda track: track['mid'])
    return kept, axis


def paint_tracks(base, tracks, axis, factor=1, colour=(255, 60, 60),
                 label_colour=(255, 235, 0)):
    """An RGB copy of `base` with each traced line drawn over it, numbered.

    `base` is the already-stretched grayscale picture. The marks go on a copy,
    never on the data, so the picture that goes with the numbers is the same
    picture that goes without them - if the two differ, the numbers are the
    thing being doubted, not the pixels.
    """
    base = np.asarray(base)
    height, width = base.shape
    gray = np.clip(base, 0, 255).astype(np.uint8)
    rgb = np.dstack([gray, gray, gray]).copy()

    def block(row, column, colour):
        row, column = int(row), int(column)
        for dr in range(factor):
            for dc in range(factor):
                r, c = row + dr, column + dc
                if 0 <= r < height and 0 <= c < width:
                    rgb[r, c] = colour

    def glyph(row, column, text, colour):
        for offset, character in enumerate(text):
            bits = DIGITS.get(character)
            if bits is None:
                continue
            for index, bit in enumerate(bits):
                if bit == '1':
                    block(row + (index // 3) * factor,
                          column + (offset * 4 + index % 3) * factor, colour)

    for number, track in enumerate(tracks, 1):
        points = track['points']
        for first, second in zip(points, points[1:]):
            # A track's points are (along, across) in the direction the lines
            # run; the picture is rows and columns, so map back to draw.
            if axis == 'vertical':
                start = (first[0] * factor, first[1] * factor)
                stop = (second[0] * factor, second[1] * factor)
            else:
                start = (first[1] * factor, first[0] * factor)
                stop = (second[1] * factor, second[0] * factor)
            steps = max(abs(stop[0] - start[0]), abs(stop[1] - start[1]), 1)
            for step in range(steps + 1):
                block(start[0] + (stop[0] - start[0]) * step // steps,
                      start[1] + (stop[1] - start[1]) * step // steps, colour)
        if axis == 'vertical':
            glyph(points[0][0] * factor + factor,
                  points[0][1] * factor + 2 * factor, str(number), label_colour)
        else:
            glyph(points[0][1] * factor + factor,
                  points[0][0] * factor + 2 * factor, str(number), label_colour)
    return rgb


def buffers(recording):
    """The labelled ambient/lit pairs of a recording, as float arrays."""
    negotiated = recording['negotiated']
    width, height = negotiated.get('width'), negotiated.get('height')
    if not width or not height:
        raise ValueError('the recording does not say what size its frames are')
    if recording['compressed']:
        raise ValueError(
            '%s is a compressed format: the difference has to be taken on whole '
            'uncompressed frames, or the subtraction is a subtraction of entropy'
            % recording['fourcc'])
    found, _rejects, _summary = observations(recording)
    pairs = []
    for observation in found:
        if 'lit' not in observation:
            continue
        pairs.append((
            np.frombuffer(buffer_of(recording, observation['ambient']),
                          dtype=np.uint8).reshape(height, width).astype(float),
            np.frombuffer(buffer_of(recording, observation['lit']),
                          dtype=np.uint8).reshape(height, width).astype(float),
        ))
    return pairs, width, height


def write(directory, out=None, zoom_box=None, period=0, control=None,
          quiet=False, trace=False, upscale=1, min_signal=None, window=None):
    """Write the pictures for one recording; returns the paths written."""
    recording = load_recording(directory)
    pairs, width, height = buffers(recording)
    if not pairs:
        raise ValueError('%s has no observation carrying a lit and an ambient '
                         'buffer, so there is no difference to look at. Either '
                         'the run had no light, or its buffers did not form '
                         'lit/ambient pairs' % directory)
    if not 0 <= period < len(pairs):
        raise ValueError('--period %d is outside the %d observations here'
                         % (period, len(pairs)))
    out = out or directory
    os.makedirs(out, exist_ok=True)

    differences = [lit - ambient for ambient, lit in pairs]
    mean = np.mean(differences, axis=0)
    # One window for both difference pictures, taken from the mean: a per-image
    # auto window would make the single period and the mean differ only by their
    # own extremes, which is the mistake this file exists to avoid.
    window_lo, window_hi = float(mean.min()), float(mean.max())
    if window is not None:
        # A named window is the honest way to look at a sparse pattern: the
        # auto window is set by the few brightest pixels in the frame, and on
        # the bench those are a handful of specular highlights, not the lines.
        # Everything else in the picture then sits in the bottom few percent of
        # the stretch and the lines vanish.
        window_lo, window_hi = float(window[0]), float(window[1])
    written = []

    def emit(name, values, lo=None, hi=None):
        data, low, high, flat = stretch(values, lo, hi)
        path = os.path.join(out, name)
        with open(path, 'wb') as handle:
            handle.write(png_gray(values.shape[1], values.shape[0], data))
        written.append(path)
        if not quiet:
            print('  %-20s window %8.2f .. %8.2f%s'
                  % (name, low, high,
                     '   (FLAT: no real range to show)' if flat else ''))

    ambient, lit = pairs[period]
    emit('ambient.png', ambient)
    emit('lit.png', lit)
    emit('difference.png', differences[period], window_lo, window_hi)
    emit('difference-mean.png', mean, window_lo, window_hi)
    projector = mean
    if control:
        # The control answers the one question a difference image cannot answer
        # about itself: how much of it is the projector and how much is the two
        # tagged buffers of a period simply not being the same instrument. A run
        # with every gate closed still subtracts to a repeating image (r = 0.86
        # measured), so the lit run has to be shown against that, not alone.
        control_pairs, control_width, control_height = buffers(
            load_recording(control))
        if (control_width, control_height) != (width, height):
            raise ValueError('the control is %dx%d and this run is %dx%d: the '
                             'two have to be the same frame size to subtract'
                             % (control_width, control_height, width, height))
        if len(control_pairs) != len(pairs):
            print('  note: the control has %d observations against this run\'s '
                  '%d, so its mean is the less settled of the two'
                  % (len(control_pairs), len(pairs)))
        control_mean = np.mean([lit - ambient
                                for ambient, lit in control_pairs], axis=0)
        emit('control-mean.png', control_mean)
        projector = mean - control_mean
        emit('projector.png', projector)
        a = mean - mean.mean()
        b = control_mean - control_mean.mean()
        shared = float((a * b).sum() / np.sqrt((a * a).sum() * (b * b).sum()))
        if not quiet:
            print('  control %s: its difference correlates with this run\'s at '
                  'r = %.3f, so projector.png is what is left after that much '
                  'is taken out' % (control, shared))
    if trace:
        # Traced on the projector image when a control was given: the question
        # the picture has to answer is "how many lines does the projector
        # throw", and a track found in the uncontrolled difference may be a
        # standing difference between the two tagged buffers.
        threshold = (max(DEFAULT_MIN_SIGNAL,
                         0.25 * float(np.percentile(projector, 99.9)))
                     if min_signal is None else float(min_signal))
        tracks, axis = trace_lines(projector, min_signal=threshold)
        base = (projector if upscale == 1 else
                zoom(projector, 0, height, 0, width, upscale))
        image, _low, _high, flat = stretch_array(base, window_lo, window_hi)
        rgb = paint_tracks(image, tracks, axis, factor=upscale)
        path = os.path.join(out, 'lines-traced.png')
        with open(path, 'wb') as handle:
            handle.write(png_rgb(rgb.shape[1], rgb.shape[0], rgb.tobytes()))
        written.append(path)
        if not quiet:
            print('  %-20s %s lines, threshold %.1f levels, %d tracks'
                  % ('lines-traced.png', axis, threshold, len(tracks)))
            for number, track in enumerate(tracks, 1):
                print('    line %d: %s %d, drifts %.0f px along its run, '
                      'covers %.2f of the frame, %.0f px wide'
                      % (number, 'column' if axis == 'vertical' else 'row',
                         int(round(track['mid'])), track['drift'],
                         track['span'], track['width']))
            if flat:
                print('    (FLAT: the traced picture has no real range to show)')
    if zoom_box:
        row0, row1, factor = zoom_box
        crop = zoom(mean, row0, min(row1, height), width // 3,
                    2 * width // 3, factor)
        data, _low, _high, flat = stretch(crop, window_lo, window_hi)
        path = os.path.join(out, 'difference-zoom.png')
        with open(path, 'wb') as handle:
            handle.write(png_gray(crop.shape[1], crop.shape[0], data))
        written.append(path)
        if not quiet:
            print('  %-20s rows %d..%d, middle third of the columns, %dx, '
                  'same window as the full frame%s'
                  % ('difference-zoom.png', row0, row1, factor,
                     ' (FLAT)' if flat else ''))
    if not quiet:
        repeated = reproducibility(differences)
        print('  %d observations; the mean difference spans %.2f .. %.2f levels'
              % (len(pairs), window_lo, window_hi))
        if repeated is None:
            print('  repetition: only one observation, so nothing repeats')
        else:
            print('  repetition between periods: r = %.3f - %s'
                  % (repeated,
                     'the structure repeats, so it is in the scene'
                     if repeated > 0.5 else
                     'the structure does not repeat, so this picture is noise '
                     'wearing a lit/ambient label'))
    return written


def main():
    parser = argparse.ArgumentParser(
        description='Write a recording\'s buffers out as pictures.')
    parser.add_argument('directory',
                        help='a directory written by pika_capture.py')
    parser.add_argument('--out', default=None,
                        help='where to write (default: inside the recording)')
    parser.add_argument('--zoom', default=None, metavar='ROW0:ROW1:FACTOR',
                        help='magnify a strip of the mean difference')
    parser.add_argument('--period', type=int, default=0,
                        help='which observation to write singly (default 0)')
    parser.add_argument('--control', default=None,
                        help='a run of the same scene with the gates closed, '
                             'subtracted out to leave what the projector adds')
    parser.add_argument('--trace', action='store_true',
                        help='follow each line along the frame, band by band, '
                             'and write lines-traced.png with the lines marked '
                             'and numbered')
    parser.add_argument('--upscale', type=int, default=1, metavar='FACTOR',
                        help='nearest-neighbour magnification of the traced '
                             'picture, so a two-pixel line can be seen')
    parser.add_argument('--min-signal', type=float, default=None, metavar='LEVEL',
                        help='what a pixel has to clear to count as pattern; '
                             'default is a quarter of the level that 99.9 per '
                             'cent of the frame sits under')
    parser.add_argument('--window', default=None, metavar='LO:HI',
                        help='the stretch window, instead of the two extremes '
                             'of the frame, which a sparse pattern loses to')
    args = parser.parse_args()

    zoom_box = None
    if args.zoom:
        parts = [int(p) for p in args.zoom.split(':')]
        if len(parts) != 3 or parts[1] <= parts[0] or parts[2] < 1:
            parser.error('--zoom wants ROW0:ROW1:FACTOR with ROW1 > ROW0')
        zoom_box = tuple(parts)
    window = None
    if args.window:
        parts = [float(p) for p in args.window.split(':')]
        if len(parts) != 2 or parts[1] <= parts[0]:
            parser.error('--window wants LO:HI with HI greater than LO')
        window = tuple(parts)
    if args.upscale < 1:
        parser.error('--upscale has to be at least 1')
    try:
        write(args.directory, out=args.out, zoom_box=zoom_box,
              period=args.period, control=args.control, trace=args.trace,
              upscale=args.upscale, min_signal=args.min_signal, window=window)
    except (ValueError, OSError) as error:
        print('Error: %s' % error, file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    sys.exit(main())

