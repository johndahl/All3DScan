"""Stage-by-stage walk of the line-stereo pipeline for one live record.

Parses an engine debug dump (cargo test --test scratch_live_rotation
-- --nocapture, which prints TRK/PT sample lists and MATCH triples per
record) and renders the stages. Usage: pipeline_stages.py [rec] [dump];
rec defaults to 09, dump defaults to /tmp/dump<rec>.txt:

  1. raw data          the two slot means, stretched like the other figures
  2. traced curves     the tracks the tracer kept (left: as traced;
                       right: after gap-bridging, i.e. what the pair DP sees)
  3. pairing           matched left<->right sample pairs joined by lines,
                       coloured per track
  4. reconstructed     the triangulated points in 3D and a depth-vs-row
                       side view of the same lines
"""
import os
import sys

import numpy as np
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.gridspec import GridSpec

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
W, H = 1280, 960


def parse_dump(path):
    """{rec: {"L": {i: [(c,r)..]}, "R": {...}, "matches": [tuple]}}"""
    # Per-record order in the dump: TRK/PT lines (emitted during the run),
    # then the "== rec" header, then per_track and MATCH lines.
    recs, pending, cur = {}, {}, None
    side, idx = None, None
    for line in open(path):
        s = line.strip()
        if s.startswith("TRK "):
            _, tok, _length = s.split()
            side, idx = tok[0], int(tok[1:])
            pending.setdefault(side, {})[idx] = []
            continue
        if s.startswith("DBG assign"):
            inner = s[s.index("[") + 1:s.index("]")]
            vals = []
            for tok in inner.split(","):
                tok = tok.strip()
                vals.append(None if tok == "None" else int(tok[len("Some("):-1]))
            pending["assign"] = vals
            continue
        if s.startswith("PT ") and side is not None:
            c, r = map(float, s.split()[1:3])
            if idx in pending.get(side, {}):
                pending[side][idx].append((c, r))
            continue
        if s.startswith("== rec "):
            rec = s.split()[2].rstrip(":")
            cur = recs.setdefault(rec, {"matches": []})
            if pending:
                cur["L"] = pending.get("L", {})
                cur["R"] = pending.get("R", {})
                cur["assign"] = pending.get("assign")
                pending = {}
            continue
        if s.startswith("MATCH ") and cur is not None:
            f = s.split()
            cur["matches"].append(
                (int(f[1]), *map(float, f[2:8]), float(f[8]))
            )
    return recs


def enhance(a, lo=2.0, hi=98.0):
    a = np.asarray(a, np.float64)
    p_lo, p_hi = np.percentile(a, [lo, hi])
    return np.clip((a - p_lo) / max(p_hi - p_lo, 1e-6), 0.0, 1.0)


def untracked_top_clusters(A, tracks, thr=10.0, rows=500):
    """Bright top-of-frame column clusters that no traced track covers."""
    top = np.asarray(A)[:rows, :]
    bg = np.median(top)
    colmax = top.max(axis=0)
    out = []
    cols = np.where(colmax >= bg + thr)[0]
    clusters = []
    for c in cols:
        if clusters and c - clusters[-1][-1] <= 4:
            clusters[-1].append(c)
        else:
            clusters.append([c])
    for cl in clusters:
        c0, c1 = cl[0], cl[-1]
        covered = False
        for px in tracks.values():
            p = np.asarray(px)
            sel = p[(p[:, 1] < rows) & (p[:, 0] >= c0 - 4)
                    & (p[:, 0] <= c1 + 4)]
            # a stub (a few samples in two columns) does not cover a
            # fragment; require a real stretch of the track through the
            # window. 40 samples is enough to distinguish a traced line
            # from detector noise; the old 80/150 rule wrongly flagged
            # sparse (tr1) and tilted-entry (tr10) tracks that ARE matched.
            if len(sel) >= 40 and (sel[:, 1].max() - sel[:, 1].min()) >= 60:
                covered = True
                break
        if not covered:
            out.append(((c0 + c1) / 2.0, c0, c1))
    return out


def main():
    rec = sys.argv[1] if len(sys.argv) > 1 else "09"
    dump = sys.argv[2] if len(sys.argv) > 2 else f"/tmp/dump{rec}.txt"
    recs = parse_dump(dump)
    d = recs[rec]
    Araw = np.fromfile(f"{REPO}/scratchpad/live_avgs/rec{rec}_0.bin", np.uint8).reshape(H, W)
    A = enhance(Araw)
    B = enhance(np.fromfile(f"{REPO}/scratchpad/live_avgs/rec{rec}_1.bin", np.uint8).reshape(H, W))

    fig = plt.figure(figsize=(24, 31))
    gs = GridSpec(5, 2, figure=fig, wspace=0.05, hspace=0.14,
                  left=0.03, right=0.98, top=0.975, bottom=0.02,
                  height_ratios=[1, 1, 0.62, 1.15, 0.95])
    # no grey in the track palette: grey means "no partner" in 2b only
    PALETTE = ["#1f77b4", "#ff7f0e", "#2ca02c", "#d62728", "#9467bd",
               "#8c564b", "#e377c2", "#bcbd22", "#17becf", "#e7298a"]

    def col_of(i):
        return PALETTE[i % len(PALETTE)]

    def lighten(col, t=0.55):
        """Mix toward white so projected B curves read as a lighter sibling
        of the solid A track they sit on."""
        r, g, b = [int(col[i:i + 2], 16) / 255 for i in (1, 3, 5)]
        return tuple(c + (1 - c) * t for c in (r, g, b))

    def draw_tracks(ax, tracks, off=0.0, lw=2.2, colors=None, label=None,
                    dashed=frozenset()):
        for i, px in sorted(tracks.items()):
            p = np.asarray(px)
            if len(p) < 2:
                continue
            p = p[np.argsort(p[:, 1])]
            col = colors.get(i, col_of(i)) if colors else col_of(i)
            ls = "--" if i in dashed else "-"
            ax.plot(p[:, 0] + off, p[:, 1], color=col, lw=lw, alpha=0.95,
                    linestyle=ls)
            if label:
                top = p[p[:, 1].argmin()]
                ax.text(top[0] + off, top[1] + 16, f"{label}{i}", color=col,
                        fontsize=9, ha="center", fontweight="bold")

    # --- stage 1: raw -------------------------------------------------
    ax = fig.add_subplot(gs[0, 0])
    ax.imshow(A, cmap="gray", vmin=0, vmax=1)
    ax.set_title("1a. raw cam A mean (stretched)", fontsize=10)
    ax = fig.add_subplot(gs[0, 1])
    ax.imshow(B, cmap="gray", vmin=0, vmax=1)
    ax.set_title("1b. raw cam B mean (stretched)", fontsize=10)
    for a in fig.axes[-2:]:
        a.set_xticks([]); a.set_yticks([])

    # --- stage 2: traced curves --------------------------------------
    ax = fig.add_subplot(gs[1, 0])
    ax.imshow(A, cmap="gray", vmin=0, vmax=1)
    draw_tracks(ax, d["L"], label="L")
    # the dim top fragments the tracer never seeds, marked so the gap is
    # visible instead of implied by their absence
    # cluster detection runs on the raw counts: the threshold is in counts
    untracked = untracked_top_clusters(Araw, d["L"])
    for cx, _c0, _c1 in untracked:
        ax.plot([cx, cx], [0, 500], ls="--", color="#ffd24a", lw=3.0,
                alpha=1.0)
    if untracked:
        ax.text(untracked[0][0], 540,
                f"{len(untracked)} UNTRACKED dim\ntop fragments",
                color="#ffd24a", fontsize=9, ha="center", fontweight="bold")
    ax.set_title("2a. traced curves, cam A (one colour per track; dashed "
                 "yellow = bright top fragment no track covers)", fontsize=10)
    ax = fig.add_subplot(gs[1, 1])
    ax.imshow(B, cmap="gray", vmin=0, vmax=1)
    # colour a right track by the LEFT track it is paired with, so the same
    # physical line keeps one colour across both views; an unpaired right
    # track keeps its own palette colour, dashed, so short lines like the
    # shadow-band stubs stay visible instead of vanishing into grey.
    assign = d.get("assign") or []
    right_colors = {j: col_of(j) for j in d["R"]}
    paired_right = set()
    for i, rr in enumerate(assign):
        if rr is not None and rr in right_colors:
            # B side = lighter tint of the A colour it pairs with
            right_colors[rr] = lighten(col_of(i), 0.45)
            paired_right.add(rr)
    unpaired_right = [j for j in d["R"] if j not in paired_right]
    draw_tracks(ax, d["R"], colors=right_colors, label="R",
                dashed=set(unpaired_right))
    if unpaired_right:
        ax.text(W * 0.5, 540,
                f"{len(unpaired_right)} right tracks with NO partner "
                f"(dashed own colour)",
                color="#ffd24a", fontsize=9, ha="center", fontweight="bold")
    ax.set_title("2b. traced curves, cam B, lighter tint of the left track "
                 "they pair with (dashed own colour: no partner)",
                 fontsize=10)
    for a in fig.axes[-2:]:
        a.set_xticks([]); a.set_yticks([])

    # --- stage 3: pairing --------------------------------------------
    ax = fig.add_subplot(gs[2, :])
    ax.imshow(np.hstack([A, B]), cmap="gray", vmin=0, vmax=1)
    ax.axvline(W - 0.5, color="w", lw=0.6)
    by_track = {}
    for m in d["matches"]:
        by_track.setdefault(m[0], []).append(m)
    for t, ms in sorted(by_track.items()):
        ms.sort(key=lambda m: m[2])
        step = max(1, len(ms) // 24)
        for m in ms[::step]:
            _, lc, lr, rc, rr = m[:5]
            ax.plot([lc, W + rc], [lr, rr], color=col_of(t), lw=0.9, alpha=0.4)
        p = np.asarray([(m[1], m[2]) for m in ms])
        q = np.asarray([(m[3], m[4]) for m in ms])
        ax.scatter(p[:, 0], p[:, 1], s=1.0, color=col_of(t), linewidths=0)
        ax.scatter(q[:, 0] + W, q[:, 1], s=1.0, color=col_of(t), linewidths=0)
    ax.set_title(
        f"3. pairing: {len(d['matches'])} matched samples, lines join "
        "left<->right partners per track", fontsize=10)
    ax.set_xticks([]); ax.set_yticks([])

    # --- stage 4: reconstructed lines ---------------------------------
    ax = fig.add_subplot(gs[3, 0], projection="3d")
    pts = np.asarray([(m[5], m[6], m[7]) for m in d["matches"]])
    cols = [col_of(t) for t in (m[0] for m in d["matches"])]
    ax.scatter(pts[:, 0], pts[:, 1], pts[:, 2], s=1.0, c=cols, linewidths=0)
    # label every matched line where its points end, so each one is
    # findable here exactly as it is in stage 5
    for t, ms in sorted(by_track.items()):
        p = max(ms, key=lambda m: m[7])
        ax.text(p[5], p[6], p[7] + 2, f"tr{t}", color=col_of(t),
                fontsize=8, fontweight="bold")
    ax.set_title("4a. reconstructed points in 3D (mm)", fontsize=10)
    ax.set_xlabel("x"); ax.set_ylabel("y"); ax.set_zlabel("z (depth)")

    ax = fig.add_subplot(gs[3, 1])
    for t, ms in sorted(by_track.items()):
        ms = sorted(ms, key=lambda m: m[2])
        r = np.asarray([m[2] for m in ms])
        z = np.asarray([m[7] for m in ms])
        ax.plot(r, z, color=col_of(t), lw=1.2, label=f"tr{t}")
        ax.text(r[-1] + 6, z[-1], f"tr{t}", color=col_of(t), fontsize=7,
                va="center", fontweight="bold")
    unpaired = [i for i, rr in enumerate(assign) if rr is None]
    tail = (f" (no matched samples on tr{', tr'.join(map(str, unpaired))})"
            if unpaired else " (all tracks paired)")
    ax.set_title("4b. depth vs row: the reconstructed lines" + tail,
                 fontsize=10)
    ax.set_xlabel("row (left frame)")
    ax.set_ylabel("depth (mm)")
    ax.legend(fontsize=7, loc="upper right")
    ax.grid(alpha=0.3)

    # --- stage 5: B projected onto A ---------------------------------
    ax = fig.add_subplot(gs[4, :])
    ax.imshow(A, cmap="gray", vmin=0, vmax=1)
    draw_tracks(ax, d["L"], label="L")
    assign = d.get("assign") or []
    projected = 0
    for t, ms in sorted(by_track.items()):
        j = assign[t] if t < len(assign) else None
        if j is None or j not in d["R"]:
            continue
        ms = sorted(ms, key=lambda m: m[4])
        rr_arr = np.asarray([m[4] for m in ms])
        lr_arr = np.asarray([m[2] for m in ms])
        dc_arr = np.asarray([m[1] - m[3] for m in ms])
        p = np.asarray(d["R"][j])
        if len(p) < 2:
            continue
        p = p[np.argsort(p[:, 1])]
        # warp each B sample onto A: row via the matched rows, column via
        # the matched (lc - rc) offset at the same row
        lr_hat = np.interp(p[:, 1], rr_arr, lr_arr)
        lc_hat = p[:, 0] + np.interp(p[:, 1], rr_arr, dc_arr)
        ax.plot(lc_hat, lr_hat, ls="--", lw=1.8, color=lighten(col_of(t)),
                alpha=1.0)
        k = lr_hat.argmin()
        ax.text(lc_hat[k], lr_hat[k] + 16, f"R{j}w",
                color=lighten(col_of(t)), fontsize=8, ha="center",
                fontweight="bold")
        projected += 1
    ax.set_title(
        f"5. B projected onto A: {projected} right tracks warped through "
        "the matched pairs (dashed) on top of A's own tracks (solid); "
        "unpaired B tracks have no correspondence and cannot be projected",
        fontsize=10)
    ax.set_xticks([]); ax.set_yticks([])

    fig.savefig(f"{REPO}/scratchpad/pipeline_stages.png", dpi=100)
    print("wrote scratchpad/pipeline_stages.png;",
          len(d["matches"]), "matches over", len(by_track), "tracks")


if __name__ == "__main__":
    main()