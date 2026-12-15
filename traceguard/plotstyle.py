"""Shared matplotlib style: validated categorical palette, fixed order, recessive axes."""

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

# Categorical slots in fixed order (validated: CVD + normal-vision separation pass).
SERIES = ["#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"]
CRITICAL = "#dc3c3d"   # status: SLO breach
TEXT, TEXT2 = "#191919", "#666666"

FAULT_COLORS = {"net-delay": SERIES[0], "cpu-stress": SERIES[1], "pod-failure": SERIES[2],
                "net-loss": SERIES[3], "mem-stress": SERIES[4]}


def setup() -> None:
    plt.rcParams.update({
        "figure.dpi": 110, "savefig.dpi": 140, "savefig.bbox": "tight",
        "axes.spines.top": False, "axes.spines.right": False,
        "axes.edgecolor": "#bbbbbb", "axes.labelcolor": TEXT2, "axes.titlecolor": TEXT,
        "axes.titlesize": 11, "axes.labelsize": 9, "xtick.color": TEXT2, "ytick.color": TEXT2,
        "xtick.labelsize": 8, "ytick.labelsize": 8, "axes.grid": True, "grid.color": "#eeeeee",
        "grid.linewidth": 0.8, "legend.frameon": False, "legend.fontsize": 8,
        "lines.linewidth": 2, "font.size": 9,
    })
