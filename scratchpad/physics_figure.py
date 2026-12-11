"""Illustrative physics figure for the POP4 reconstruction process.

Panels:
  A. Stereo triangulation (two IR cameras + DOE projector).
  B. Fringe projection: reference vs. object-deformed pattern -> phase -> height.
  C. Sensitivity law: depth/height resolution scales with Z^2.

Illustrative of textbook structured-light physics with the POP4's
vendor-documented layout (2 IR cams, 1 DOE projector). Not a device
measurement.
"""
import numpy as np
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import FancyArrowPatch, Rectangle

C_CAM = "#1f77b4"   # cameras
C_PRJ = "#d62728"   # projector / laser
C_OBJ = "#444444"
C_ACC = "#2ca02c"

fig = plt.figure(figsize=(13, 8.5))
gs = fig.add_gridspec(2, 2, height_ratios=[1, 1], hspace=0.38, wspace=0.25)

# ---------------------------------------------------------------- Panel A
ax = fig.add_subplot(gs[0, :])
ax.set_title("A.  Triangulation: two views locate one 3D point", fontsize=12)
ax.set_xlim(-1.4, 1.4); ax.set_ylim(-0.35, 1.35)
ax.set_aspect("equal"); ax.axis("off")

B2 = 1.0  # half baseline
C1, C2 = np.array([-B2, 0.0]), np.array([B2, 0.0])
P = np.array([0.35, 0.85])  # surface point

# object surface
xs = np.linspace(-1.35, 1.35, 400)
surf = 0.75 + 0.10 * np.exp(-((xs - 0.35) ** 2) / 0.12) + 0.04 * np.sin(4 * xs)
ax.plot(xs, surf, color=C_OBJ, lw=2.5)
ax.annotate("object surface", (-1.3, 0.78), fontsize=10, color=C_OBJ)

# cameras
for C, name in ((C1, "IR camera L"), (C2, "IR camera R")):
    ax.add_patch(Rectangle((C[0]-0.07, C[1]-0.09), 0.14, 0.18,
                           facecolor=C_CAM, edgecolor="k"))
    ax.annotate(name, (C[0], -0.16), ha="center", fontsize=9, color=C_CAM)

# projector (DOE) below, between cameras
PRJ = np.array([0.0, -0.02])
ax.plot(*PRJ, marker="v", ms=11, color=C_PRJ)
ax.annotate("DOE projector", (0.0, -0.28), ha="center", fontsize=9, color=C_PRJ)

# rays: camera -> P (dashed extensions beyond P)
for C in (C1, C2):
    d = P - C
    ax.plot([C[0], P[0]], [C[1], P[1]], color=C_CAM, lw=1.6)
    ax.plot([P[0], P[0] + 0.35*d[0]], [P[1], P[1] + 0.35*d[1]],
            color=C_CAM, lw=1.0, ls="--", alpha=0.5)
# projected fringe ray
d = P - PRJ
ax.plot([PRJ[0], P[0]], [PRJ[1], P[1]], color=C_PRJ, lw=1.6)
ax.plot(*P, marker="o", ms=7, color=C_ACC, zorder=5)
ax.annotate("surface point P", (P[0]+0.03, P[1]+0.03), fontsize=10)

# baseline
ax.annotate("", xy=(C2[0], -0.09), xytext=(C1[0], -0.09),
            arrowprops=dict(arrowstyle="<->", color="k"))
ax.text(0, -0.055, "baseline  B", ha="center", fontsize=10)

# depth
ax.plot([P[0], P[0]], [0, P[1]], color=C_ACC, lw=1.2, ls=":")
ax.annotate("", xy=(P[0]+0.06, P[1]), xytext=(P[0]+0.06, 0),
            arrowprops=dict(arrowstyle="<->", color=C_ACC))
ax.text(P[0]+0.09, P[1]/2, "depth  Z", color=C_ACC, fontsize=10, rotation=90,
        va="center")

# disparity annotation
ax.text(-1.38, 1.28,
        "cameras see P at different pixels (disparity d)\n"
        "Z = f·B / d      (f: focal length)",
        fontsize=11, va="top",
        bbox=dict(boxstyle="round", fc="#f4f4f4", ec="#999"))

# ---------------------------------------------------------------- Panel B
axb = fig.add_subplot(gs[1, 0])
axb.set_title("B.  Fringe pattern is deformed by height", fontsize=12)
x = np.linspace(0, 4*np.pi, 800)
hump = 1.4 * np.exp(-((x - 2.2) ** 2) / 1.1)

axb.plot(x, np.sin(x) - 0.25, color="#888", lw=1.6, label="reference (flat, phase φ₀)")
axb.plot(x, np.sin(x + 0.9 * hump) - 0.25, color=C_PRJ, lw=1.8,
         label="deformed (phase φ = φ₀ + Δφ)")
axb.fill_between(x, -0.25 + np.sin(x + 0.9*hump), -0.25 + np.sin(x),
                 color=C_PRJ, alpha=0.12)
axb.set_yticks([]); axb.set_xticks([]); axb.set_ylim(-1.6, 1.6)
axb.set_xlabel("camera column →")
axb.legend(loc="lower left", fontsize=9, framealpha=0.9)
axb.annotate("Δφ(x)", (2.2, 1.25), ha="center", fontsize=12, color=C_PRJ)

# object silhouette under the pattern
axb2 = axb.twinx()
axb2.plot(x, -1.15 + 0.5*hump, color=C_OBJ, lw=2)
axb2.set_yticks([]); axb2.set_ylim(-1.6, 1.6)
for s in ("top",): axb2.spines[s].set_visible(False)

# ---------------------------------------------------------------- Panel C
axc = fig.add_subplot(gs[1, 1])
axc.set_title("C.  Why close scans are sharp: Z² law", fontsize=12)
Z = np.linspace(0.08, 0.6, 200)  # metres
for B_, c, lab in ((0.045, C_CAM, "POP4-ish baseline"),
                   (0.020, "#ff9896", "small baseline")):
    f, dpx = 0.003, 0.1  # px, focal / matching precision
    dZ = Z**2 * dpx / (f * B_)  # depth resolution
    axc.loglog(Z*100, dZ*1000, color=c, lw=2, label=lab)
axc.set_xlabel("depth Z  [cm]")
axc.set_ylabel("depth resolution ΔZ  [mm]")
axc.legend(fontsize=9)
axc.grid(True, which="both", alpha=0.3)
axc.text(0.09, 25, "ΔZ ∝ Z²\n10× farther → 100× worse\n(slope shown on log axes)",
         fontsize=10, va="top",
         bbox=dict(boxstyle="round", fc="#f4f4f4", ec="#999"))
axc.set_ylim(0.5, 400)

fig.suptitle("Physics of structured-light 3D reconstruction (POP4: 2 IR cameras + DOE projector)",
             fontsize=13, y=0.98)
fig.text(0.99, 0.01, "Illustrative physics diagram — not a device measurement.",
         ha="right", fontsize=8, color="#888")

out = "/home/john/creality_scanner_native/scratchpad/reconstruction_physics.png"
fig.savefig(out, dpi=140, bbox_inches="tight")
print("saved", out)