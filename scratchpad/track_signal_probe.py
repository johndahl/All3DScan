"""Dump every track's quality fields for a set of captures, to find what
separates the faint 250mm edge traces from genuine fan lines.

Usage: .venv/bin/python scratchpad/track_signal_probe.py [capture dirs...]
"""
import sys
sys.path.insert(0, 'tools')
import pika_depth as depth

dirs = sys.argv[1:] or ['captures/bench10-walk/flat-250mm']
cams, notes = depth.summaries_by_camera(dirs)
for note in notes:
    print('NOTE:', note)
for cam in sorted(cams):
    for summary in cams[cam]:
        directory = summary.get('directory') or summary.get('meta', {}).get('directory')
        print('\n=== %s  %s  threshold=%s ===' % (
            cam, directory, summary.get('min_signal')))
        for track in summary.get('tracks') or []:
            repeat = track.get('repeat') or {}
            print('  id=%-3s mid=%-8s mid_along=%-6s obs=%s/%s spread=%-6s '
                  'std=%-6s rows=%-4s weak=%s amb=%s clip=%s peak=%s' % (
                      track.get('id'), track.get('mid'), track.get('mid_along'),
                      repeat.get('observations'), summary.get('observations'),
                      round(repeat.get('spread', 0.0), 3),
                      round(repeat.get('std', 0.0), 3),
                      len(track.get('rows') or []),
                      track.get('weak'), track.get('ambiguous'),
                      track.get('clipped'), track.get('peak')))