"""Illustrative physics figure for OUR reconstruction: line-section (light
section), not camera-to-camera stereo.

Panels:
  A. Light-section triangulation: DOE fan line meets surface; the line's
     apparent position in ONE camera encodes distance. Calibration:
     across = c1/d + shape(t)  (pika_reconstruct.rs).
  B. What the tracer sees: flat wall -> straight line, curved object ->
     bent line; Steger ridge + sub-pixel Newton step finds the center.
  C. Two cameras = two light-section views, fused; resolution still ~Z^2.

Illustrative of textbook light-section physics with the POP4 layout.
Not a device measurement.
"""
import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle, FancyArrowPatch

C_CAM = "#1f77b4"
C_PRJ = "#d62728"
C_OBJ = "#444444"
C_ACC = "#2ca02c"

fig = plt.figure(figsize=(13, 9))
gs = fig.add_gridspec(2, 2, height_ratios=[1.05, 1], hspace=0.42, wspace=0.25)

# ---------------------------------------------------------------- Panel A
ax = fig.add_subplot(gs[0, :])
ax.set_title("A.  Light section: ONE camera + the projected line locate a point", fontsize=12)
ax.set_xlim(-1.5, 1.5); ax.set_ylim(-0.42, 1.32)
ax.set_aspect("equal"); ax.axis("off")

C = np.array([-0.9, 0.0])            # IR camera
PRJ = np.array([0.95, 0.15])         # DOE projector
ax.add_patch(Rectangle((C[0]-0.08, C[1]-0.1), 0.16, 0.2, facecolor=C_CAM, edgecolor="k"))
ax.annotate("IR camera", (C[0], -0.18), ha="center", fontsize=9, color=C_CAM)
ax.plot(*PRJ, marker="v", ms=12, color=C_PRJ)
ax.annotate("DOE projector\n(fan of coded lines)", (PRJ[0]+0.05, PRJ[1]-0.02),
          fontsize=9, color=C_PRJ, va="top")

# surface: flat on the left, bump on the right
xs = np.linspace(-1.45, 1.45, 500)
surf = 0.72 + 0.22 * np.exp(-((xs - 0.45) ** 2) / 0.10)
ax.plot(xs, surf, color=C_OBJ, lw=2.5)
ax.annotate("object surface", (-1.42, 0.66), fontsize=10, color=C_OBJ)

# two fan planes: reference (through flat part) and over the bump
def draw_fan(x_target, y_target, style, color, lw=1.6, alpha=1.0):
    d = np.array([x_target, y_target]) - PRJ
    ax.plot([PRJ[0], x_target], [PRJ[1], y_target], color=color, lw=lw, ls=style, alpha=alpha)

# reference plane hits flat surface at x=-0.5 ; bump plane hits at x=0.45
xr, yr = -0.5, 0.72
xb, yb = 0.45, 0.94
draw_fan(xr, yr, "--", C_PRJ, 1.2, 0.55)
draw_fan(xb, yb, "-", C_PRJ, 1.8)

# camera rays to both intersection points
for (px, py, c) in ((xr, yr, "#999"), (xb, yb, C_ACC)):
    ax.plot([C[0], px], [C[1], py], color=C_CAM, lw=1.4)
ax.plot(xb, yb, marker="o", ms=8, color=C_ACC, zorder=5)
ax.annotate("same line, shifted:\nbump moves it in the image", (xb+0.06, yb+0.02),
          fontsize=10, color=C_ACC)

# camera image plane showing line displacement
img_x = -0.55
ax.plot([img_x, img_x], [-0.32, 0.35], color="k", lw=2)
ax.plot([img_x, img_x], [-0.25, -0.05], color="#999", lw=3)
ax.plot([img_x, img_x], [0.02, 0.22], color=C_ACC, lw=3)
ax.annotate("line position\nin image", (img_x-0.06, -0.30), fontsize=9, ha="right")
ax.annotate("", xy=(img_x-0.13, 0.12), xytext=(img_x-0.13, -0.15),
            arrowprops=dict(arrowstyle="<->", color=C_ACC))

ax.text(0.62, 1.24,
        "distance is read off the line's position:\n"
        "across = c\u2081/d + shape(t)   (per-camera fit,\n"
        "pika_reconstruct.rs; d = distance)",
        fontsize=10.5, va="top",
        bbox=dict(boxstyle="round", fc="#f4f4f4", ec="#999"))

# ---------------------------------------------------------------- Panel B
axb = fig.add_subplot(gs[1, 0])
axb.set_title("B.  What the tracer sees (pika_tracer.rs)", fontsize=12)
# synthetic "difference frame": bright ridge on dark
xg, yg = np.meshgrid(np.linspace(0, 1, 300), np.linspace(0, 1, 200))
def ridge(y0, curve=0.0):
    center = y0 + curve * np.sin(3 * (xg - 0.2))
    return np.exp(-((yg - center) ** 2) / (2 * 0.008**2))
img = 0.75 * ridge(0.3) + 0.75 * ridge(0.55) + 0.75 * ridge(0.8, curve=0.06)
axb.imshow(img, cmap="gray", extent=[0, 1, 0, 1])
axb.set_title("B.  Traced ridges: straight on a wall,\n"
              "bent over curvature — Steger ridge + sub-pixel step", fontsize=11)
# traced centers
xs2 = np.linspace(0.02, 0.98, 200)
for y0, curve in ((0.3, 0), (0.55, 0), (0.8, 0.06)):
    axb.plot(xs2, y0 + curve * np.sin(3 * (xs2 - 0.2)), color=C_ACC, lw=1.2)
axb.set_yticks([]); axb.set_xticks([])
axb.set_xlabel("camera frame →", fontsize=9)
axb.text(0.03, 0.93, "difference image (lit − ambient)", fontsize=9, color="w",
         bbox=dict(boxstyle="round", fc="#00000088", ec="none"))

# ---------------------------------------------------------------- Panel C
axc = fig.add_subplot(gs[1, 1])
axc.set_title("C.  The calibration curve: why far is soft (Δd ∝ d²)", fontsize=11)
d = np.linspace(0.08, 0.6, 300)          # metres
c1 = 0.02                                # parallax coefficient (illustrative)
across = c1 / d                          # line position across = c1/d
dpix = 0.3                              # tracer precision, px-ish
err = dpix * d**2 / c1                  # distance error per pixel of line shift
axc.plot(d * 100, across * 100, color=C_CAM, lw=2, label="across = c\u2081/d + shape")
axc2 = axc.twinx()
axc2.loglog(d * 100, err * 100, color=C_PRJ, lw=2, ls="--", label="Δd for 1 px line error")
axc.set_xlabel("distance  [cm]")
axc.set_ylabel("line position  [arb.]", color=C_CAM)
axc2.set_ylabel("Δd  [mm, log]", color=C_PRJ)
axc2.set_yscale("log")
axc.tick_params(axis="y", colors=C_CAM); axc2.tick_params(axis="y", colors=C_PRJ)
axc.grid(True, alpha=0.3)
h1, l1 = axc.get_legend_handles_labels(); h2, l2 = axc2.get_legend_handles_labels()
axc.legend(h1 + h2, l1 + l2, fontsize=9, loc="upper right")
axc.text(9, err[10] * 100 * 3, "flat slope on log axes\n= the d² law",
         fontsize=9.5, color=C_PRJ,
         bbox=dict(boxstyle="round", fc="#f4f4f4", ec="#999"))

fig.suptitle("Physics of our reconstruction: coded-line light section "
             "(POP4: 2 IR cameras + DOE fan)", fontsize=13, y=0.985)
fig.text(0.99, 0.005, "Illustrative physics diagram — not a device measurement.",
         ha="right", fontsize=8, color="#888")

out = "/home/john/creality_scanner_native/scratchpad/reconstruction_physics_v2.png"
fig.savefig(out, dpi=140, bbox_inches="tight")
print("saved", out)