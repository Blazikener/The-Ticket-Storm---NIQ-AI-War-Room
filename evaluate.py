"""Calibration and accuracy harness.

Runs the labelled evaluation set through the *same* classifier the demo uses and
reports:

  - overall and per-category accuracy
  - a reliability table (predicted confidence vs observed accuracy per bin)
  - Expected Calibration Error
  - a coverage/risk curve across candidate autonomy thresholds

The point of this file is honesty. It reports whatever the classifier actually
does, including where it is poorly calibrated. Nothing here is tuned to make the
numbers look better.

    python evaluate.py            # offline classifier, no network
    python evaluate.py --live     # whatever LLM_API_KEY points at
"""
import asyncio
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from app import config, llm                      # noqa: E402
from app.data import generate_tickets            # noqa: E402

DATA = Path(__file__).parent / "app" / "data" / "eval_tickets.json"
OUT = Path(__file__).parent / "app" / "data" / "eval_results.json"

N_BINS = 10


def ensure_dataset():
    if not DATA.exists():
        generate_tickets.main()
    return json.loads(DATA.read_text(encoding="utf-8"))


async def run_all(rows, live):
    results = []
    for i, row in enumerate(rows, 1):
        if live:
            pred, _, _, backend = await llm.classify(row["text"])
        else:
            pred, backend = llm._offline_classify(row["text"]), "offline"
        results.append({
            "id": row["id"],
            "true": row["true_category"],
            "pred": pred["category"],
            "conf": round(float(pred["confidence"]), 4),
            "correct": pred["category"] == row["true_category"],
            "ambiguous": row["ambiguous"],
            "backend": backend,
        })
        if live and i % 25 == 0:
            print("  ...%d/%d" % (i, len(rows)))
    return results


def reliability(results):
    """Bin by predicted confidence; compare mean confidence to observed accuracy."""
    bins = []
    for b in range(N_BINS):
        lo, hi = b / N_BINS, (b + 1) / N_BINS
        members = [r for r in results
                   if (r["conf"] >= lo and (r["conf"] < hi or (b == N_BINS - 1 and r["conf"] <= hi)))]
        if not members:
            continue
        acc = sum(1 for r in members if r["correct"]) / len(members)
        mean_conf = sum(r["conf"] for r in members) / len(members)
        bins.append({
            "lo": round(lo, 2), "hi": round(hi, 2), "n": len(members),
            "confidence": round(mean_conf, 4), "accuracy": round(acc, 4),
            "gap": round(acc - mean_conf, 4),
        })
    return bins


def ece(bins, total):
    """Expected Calibration Error: bin-size-weighted mean |accuracy - confidence|."""
    if not total:
        return 0.0
    return round(sum(b["n"] / total * abs(b["accuracy"] - b["confidence"]) for b in bins), 4)


def coverage_risk(results):
    """At each candidate threshold: how much do we act on, and how wrong are we?"""
    rows = []
    total = len(results)
    t = 0.50
    while t <= 0.951:
        acted = [r for r in results if r["conf"] >= t]
        if acted:
            errors = sum(1 for r in acted if not r["correct"])
            rows.append({
                "threshold": round(t, 2),
                "coverage": round(len(acted) / total, 4),
                "risk": round(errors / len(acted), 4),
                "n": len(acted), "errors": errors,
            })
        t += 0.05
    return rows


def fit_calibration(train, n_bins=8):
    """Binned (isotonic-flavoured) calibration fitted on the training split only.

    For each raw-confidence bin, the calibrated probability is the observed
    accuracy of that bin. Simple, monotonic where the data is monotonic, and
    honest - it is fitted on train and only ever reported on test.
    """
    mapping = []
    for b in range(n_bins):
        lo, hi = b / n_bins, (b + 1) / n_bins
        members = [r for r in train
                   if r["conf"] >= lo and (r["conf"] < hi or (b == n_bins - 1 and r["conf"] <= hi))]
        if not members:
            continue
        mapping.append({
            "lo": round(lo, 3), "hi": round(hi, 3), "n": len(members),
            "calibrated": round(sum(1 for r in members if r["correct"]) / len(members), 4),
        })
    return mapping


def apply_calibration(conf, mapping):
    for m in mapping:
        if conf >= m["lo"] and (conf < m["hi"] or m["hi"] >= 1.0):
            return m["calibrated"]
    return conf


def calibration_report(results):
    """Fit on 60%, report on the held-out 40%. Never report on what we fitted."""
    ordered = sorted(results, key=lambda r: r["id"])       # deterministic split
    cut = int(len(ordered) * 0.6)
    train, test = ordered[:cut], ordered[cut:]
    if not train or not test:
        return None

    mapping = fit_calibration(train)
    raw_bins = reliability(test)
    raw_ece = ece(raw_bins, len(test))

    calibrated = [dict(r, conf=apply_calibration(r["conf"], mapping)) for r in test]
    cal_bins = reliability(calibrated)
    cal_ece = ece(cal_bins, len(test))

    return {
        "train_n": len(train), "test_n": len(test),
        "raw_ece": raw_ece, "calibrated_ece": cal_ece,
        "mapping": mapping,
        "raw_bins": raw_bins, "calibrated_bins": cal_bins,
    }


def per_category(results):
    cats = sorted({r["true"] for r in results})
    out = []
    for c in cats:
        actual = [r for r in results if r["true"] == c]
        predicted = [r for r in results if r["pred"] == c]
        tp = sum(1 for r in actual if r["correct"])
        out.append({
            "category": c,
            "n": len(actual),
            "recall": round(tp / len(actual), 4) if actual else 0.0,
            "precision": round(tp / len(predicted), 4) if predicted else None,
            "mean_conf": round(sum(r["conf"] for r in actual) / len(actual), 4) if actual else 0.0,
        })
    return out


def main():
    live = "--live" in sys.argv
    if live and not config.LIVE_LLM:
        print("--live given but LLM_API_KEY is empty; falling back to offline.")
        live = False

    rows = ensure_dataset()
    print("evaluating %d tickets (%s)\n" % (len(rows), "live" if live else "offline"))

    results = asyncio.run(run_all(rows, live))
    total = len(results)
    correct = sum(1 for r in results if r["correct"])
    bins = reliability(results)

    autonomous = [r for r in results if r["conf"] >= config.CONF_AUTONOMOUS]
    auto_correct = sum(1 for r in autonomous if r["correct"])
    ambiguous = [r for r in results if r["ambiguous"]]
    amb_autonomous = sum(1 for r in ambiguous if r["conf"] >= config.CONF_AUTONOMOUS)

    summary = {
        "backend": "live" if live else "offline",
        "model": config.LLM_MODEL if live else "deterministic weighted signals",
        "n": total,
        "accuracy": round(correct / total, 4),
        "ece": ece(bins, total),
        "autonomy_threshold": config.CONF_AUTONOMOUS,
        "autonomous_n": len(autonomous),
        "autonomous_coverage": round(len(autonomous) / total, 4),
        "autonomous_accuracy": round(auto_correct / len(autonomous), 4) if autonomous else None,
        "ambiguous_n": len(ambiguous),
        "ambiguous_reaching_autonomy": amb_autonomous,
    }

    calib = calibration_report(results)
    payload = {
        "summary": summary,
        "reliability": bins,
        "coverage_risk": coverage_risk(results),
        "per_category": per_category(results),
        "calibration": calib,
        "caveats": [
            "The evaluation set is synthetic. The offline classifier matches keywords "
            "and the templates contain those keywords, so overall accuracy is inflated "
            "by shared vocabulary. Treat it as a calibration harness, not an accuracy claim.",
            "Real accuracy has to come from shadow mode against genuine ticket history.",
        ],
    }
    OUT.write_text(json.dumps(payload, indent=1), encoding="utf-8")

    # ---- console report ----
    print("%-26s %s" % ("tickets", total))
    print("%-26s %.1f%%" % ("overall accuracy", 100 * summary["accuracy"]))
    print("%-26s %.4f   (0 = perfect; lower is better)" % ("expected calibration error", summary["ece"]))
    print()
    print("At the %.2f autonomy threshold:" % config.CONF_AUTONOMOUS)
    print("   acted on          %d of %d  (%.1f%% coverage)" % (
        len(autonomous), total, 100 * summary["autonomous_coverage"]))
    if autonomous:
        print("   accuracy there    %.1f%%" % (100 * summary["autonomous_accuracy"]))
    print("   ambiguous tickets reaching autonomy: %d of %d" % (amb_autonomous, len(ambiguous)))
    print()
    print("Reliability (predicted confidence vs observed accuracy)")
    print("   %-12s %5s  %10s  %9s  %7s" % ("bin", "n", "confidence", "accuracy", "gap"))
    for b in bins:
        print("   %.1f - %.1f    %5d  %10.3f  %9.3f  %+7.3f" % (
            b["lo"], b["hi"], b["n"], b["confidence"], b["accuracy"], b["gap"]))
    print()
    print("Coverage / risk")
    print("   %-10s %9s %8s" % ("threshold", "coverage", "risk"))
    for r in payload["coverage_risk"]:
        print("   %-10.2f %8.1f%% %7.1f%%" % (
            r["threshold"], 100 * r["coverage"], 100 * r["risk"]))
    print()
    print("Per category")
    print("   %-20s %4s %8s %10s %10s" % ("category", "n", "recall", "precision", "mean conf"))
    for c in payload["per_category"]:
        prec = "%.3f" % c["precision"] if c["precision"] is not None else "  n/a"
        print("   %-20s %4d %8.3f %10s %10.3f" % (
            c["category"], c["n"], c["recall"], prec, c["mean_conf"]))
    if calib:
        print()
        print("Calibration  (fitted on %d, reported on %d held out)" % (
            calib["train_n"], calib["test_n"]))
        print("   raw ECE          %.4f" % calib["raw_ece"])
        print("   calibrated ECE   %.4f   %s" % (
            calib["calibrated_ece"],
            "improved" if calib["calibrated_ece"] < calib["raw_ece"] else "no improvement"))
        print("   mapping learned from the training split:")
        for m in calib["mapping"]:
            print("      raw %.2f-%.2f  (n=%3d)  ->  %.3f" % (
                m["lo"], m["hi"], m["n"], m["calibrated"]))

    print()
    for c in payload["caveats"]:
        print("NOTE: " + c)
    print()
    print("wrote", OUT.relative_to(Path(__file__).parent))


if __name__ == "__main__":
    main()
