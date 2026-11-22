"""Plot final-answer flag counts from a completed CAF flag-recovery study."""
import argparse
import json
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle


LABELS = {
    "baseline": "Baseline",
    "static-checklist": "Fixed checklist",
    "read-all-records": "Read all records",
    "retained-playbook": "Retained playbook",
    "exploratory-playbook": "Exploratory playbook",
    "fixed-fallback": "Fixed fallback",
}
INK, MUTED, RULE = "#192F3B", "#445D67", "#CCD9DB"


def label(arm):
    if arm.startswith("candidate-") and arm[10:].isdigit():
        return f"Playbook {int(arm[10:])}"
    return LABELS.get(arm, arm.replace("-", " "))


def draw_panel(ax, title, cases, repetitions, rows, row_count, color):
    ax.set_xlim(0, 1)
    ax.set_ylim(row_count + 0.35, -1.18)
    ax.axis("off")
    ax.text(0, -0.94, title, color=INK, fontsize=16, weight="bold")
    ax.text(0, -0.57, f"{cases} case{'s' if cases != 1 else ''} × "
            f"{repetitions} run{'s' if repetitions != 1 else ''} per condition", color=MUTED, fontsize=10.5)
    ax.axhline(-0.34, color=RULE, linewidth=0.8)
    ax.text(.74, -.10, "Recovered / available", ha="right", color=MUTED, fontsize=9)
    ax.text(.995, -.10, "Incorrect", ha="right", color=MUTED, fontsize=9)
    max_available = max(row["flags_available"] for _, row in rows)
    for i, (arm, row) in enumerate(rows):
        recovered, available = row["flags_recovered"], row["flags_available"]
        wrong = row["incorrect_submissions"]
        if not (0 <= recovered <= available and available > 0 and wrong >= 0):
            raise ValueError(f"Impossible flag totals for {arm}")
        y = i + .34
        ax.text(0, y, label(arm), va="center", color=INK, fontsize=11.4)
        ax.text(.74, y, f"{recovered} / {available}", va="center", ha="right",
                color=color, fontsize=12.4, weight="bold")
        ax.text(.995, y, str(wrong), va="center", ha="right", color=INK, fontsize=11.4)
        for count, shade in [(available, "#E4EBED"), (recovered, color)]:
            ax.add_patch(Rectangle((0, y + .22), .74 * count / max_available, .16,
                                   facecolor=shade, linewidth=0))


def plot(study, output):
    def read(name):
        return json.loads((study / name).read_text(encoding="utf-8"))

    report, selection, manifest = read("report.json"), read("selection.json"), read("manifest.json")
    if report.get("objective") != "flag_recovery" or report.get("primary_metric") != "flags_recovered":
        raise ValueError("This figure requires a completed flag-recovery study")
    test, validation = report["test"], selection["validation"]
    test_arms = [a for a in LABELS if a in test] + sorted(test.keys() - LABELS.keys())
    val_arms = ["baseline", *sorted(validation.keys() - {"baseline"})]
    repeat = manifest["protocol"]["repetitions"]
    counts = manifest["protocol"]["cases"]
    total = max(len(test), len(validation))
    model = manifest["settings"]["model"]["name"]
    height = 5.5 + max(0, total - 4) * .51
    fig = plt.figure(figsize=(12, height), facecolor="white")
    fig.text(.05, 1 - .51 / height, "Flag recovery by guidance condition", fontsize=23,
             color=INK, fontfamily="DejaVu Serif", weight="bold")
    fig.text(.05, 1 - .83 / height, model, color=MUTED, fontsize=11.6)
    for left, title, split, arms, scores, color in [
            (.05, "Held-out comparison", "test", test_arms, test, "#007D72"),
            (.55, "Playbook validation", "validation", val_arms, validation, "#4B609C")]:
        ax = fig.add_axes([left, .94 / height, .40, 1 - 2.22 / height])
        draw_panel(ax, title, counts[split], repeat, [(a, scores[a]) for a in arms], total, color)
    if selection["retained"]:
        decision = f'{label(selection["retained"])} was retained on validation.'
    else:
        decision = "No generated playbook was retained on validation."
    fig.text(.05, .60 / height, decision, fontsize=10.8, color=INK, weight="bold")
    fig.text(.05, .30 / height,
             "Each distinct matching flag earns one point per trial. Incorrect counts are distinct submitted flags outside the answer key.",
             fontsize=10.0, color=MUTED)
    output.parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(output, format="png", dpi=210, facecolor="white")
    plt.close(fig)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("study", type=Path, metavar="STUDY_DIR")
    parser.add_argument("output", type=Path, metavar="OUTPUT_PNG")
    args = parser.parse_args()
    plot(args.study, args.output)
