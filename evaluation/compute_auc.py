#!/usr/bin/env python3
"""
Standalone AUC computation from existing BCough log directories.

Run from: the ai8x-training folder

Usage:
    python compute_auc.py                             # scan all of logs/bcough
    python compute_auc.py --root logs/bcough/weights  # scan specific subdir
    python compute_auc.py --tag q8                    # only q8 predictions
    python compute_auc.py --tag float                 # only float predictions
"""

import argparse
import re
from pathlib import Path

import pandas as pd
import numpy as np
from sklearn.metrics import roc_auc_score


# ---------------------------------------------------------------
# Config — adjust if needed
# ---------------------------------------------------------------
LOGS_ROOT = Path("logs/bcough")
TAGS      = ["q8", "float"]


# ---------------------------------------------------------------
# AUC from a single preds CSV
# ---------------------------------------------------------------
def compute_auc(csv_path: Path):
    try:
        df = pd.read_csv(csv_path)
    except Exception as e:
        print(f"  ⚠️  Could not read {csv_path}: {e}")
        return None

    df.columns = [c.strip() for c in df.columns]

    if "y_true" not in df.columns or "p_cough" not in df.columns:
        print(f"  ⚠️  Missing columns in {csv_path} — found: {df.columns.tolist()}")
        return None

    # y_true: 0 = cough (positive class), 1 = non_cough
    # flip so cough = 1 for roc_auc_score
    y_bin   = 1 - df["y_true"].values
    y_score = df["p_cough"].values

    if len(set(y_bin)) < 2:
        print(f"  ⚠️  Only one class in {csv_path}, skipping.")
        return None

    try:
        return float(roc_auc_score(y_bin, y_score))
    except Exception as e:
        print(f"  ⚠️  roc_auc_score failed for {csv_path}: {e}")
        return None


# ---------------------------------------------------------------
# Find all preds CSVs
# ---------------------------------------------------------------
def find_pred_csvs(root: Path, tags: list) -> list:
    records = []
    seen    = set()

    for tag in tags:
        for p in root.rglob(f"preds_{tag}.csv"):
            if p in seen:
                continue
            seen.add(p)

            parts = p.parts
            fold  = next((x for x in parts if re.match(r"fold_P\d+_OUT", x)), "unknown")
            seed  = next((x for x in parts if re.match(r"seed\d+",       x)), "unknown")

            # variant = directory one level above the fold directory
            try:
                fold_idx = list(parts).index(fold)
                variant  = parts[fold_idx - 1] if fold_idx > 0 else "unknown"
            except ValueError:
                variant = "unknown"

            records.append({
                "path":    p,
                "tag":     tag,
                "variant": variant,
                "fold":    fold,
                "seed":    seed,
            })

    return records


# ---------------------------------------------------------------
# Compute AUC for every record
# ---------------------------------------------------------------
def build_results(records: list) -> pd.DataFrame:
    rows = []
    for rec in records:
        auc = compute_auc(rec["path"])
        if auc is None:
            continue
        rows.append({
            "variant": rec["variant"],
            "tag":     rec["tag"],
            "fold":    rec["fold"],
            "seed":    rec["seed"],
            "AUC":     round(auc, 6),
            "csv":     str(rec["path"]),
        })
    return pd.DataFrame(rows)


# ---------------------------------------------------------------
# Summarize: mean ± std grouped by variant + tag
# ---------------------------------------------------------------
def summarize(df: pd.DataFrame) -> pd.DataFrame:
    if df.empty:
        return df
    grp = df.groupby(["variant", "tag"])["AUC"]
    out = grp.agg(
        AUC_mean="mean",
        AUC_std="std",
        n="count"
    ).reset_index()
    out["AUC_report"] = out.apply(
        lambda r: f"{r.AUC_mean:.4f} ± {r.AUC_std:.4f}  (n={int(r.n)})", axis=1
    )
    return out


# ---------------------------------------------------------------
# Main
# ---------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=str(LOGS_ROOT),
                    help="Root log directory to scan (default: logs/bcough)")
    ap.add_argument("--tag",  default=None,
                    help="Filter by tag: 'q8' or 'float' (default: both)")
    ap.add_argument("--out",  default="auc_per_seed.csv",
                    help="Output CSV for per-seed AUC (default: auc_per_seed.csv)")
    args = ap.parse_args()

    root = Path(args.root)
    tags = [args.tag] if args.tag else TAGS

    print(f"\n🔍 Scanning : {root.resolve()}")
    print(f"   Tags     : {tags}\n")

    records = find_pred_csvs(root, tags)
    print(f"   Found {len(records)} preds CSV file(s)\n")

    if not records:
        print("❌  No preds_<tag>.csv files found.")
        print("    Make sure --dump-preds was used during evaluation.")
        return

    df = build_results(records)

    if df.empty:
        print("❌  No valid AUC values computed.")
        return

    # Save full per-seed table
    df.to_csv(args.out, index=False)
    print(f"📄 Per-seed results saved  → {args.out}\n")

    # Save summary table
    summary      = summarize(df)
    summary_path = Path(args.out).with_stem(Path(args.out).stem + "_summary")
    summary.to_csv(summary_path, index=False)
    print(f"📄 Summary saved           → {summary_path}\n")

    # Print to terminal
    print("=" * 65)
    print("  AUC SUMMARY  (mean ± std across all folds × seeds)")
    print("=" * 65)
    for _, row in summary.iterrows():
        print(f"  {row.variant:<22}  [{row.tag:>5}]  {row.AUC_report}")
    print("=" * 65)


if __name__ == "__main__":
    main()