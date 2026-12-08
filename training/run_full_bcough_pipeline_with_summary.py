#!/usr/bin/env python3
"""
LOSO pipeline for ai8x-training (2-class, AC/BC only)

Supports:
  - sensor_mode = "ac" | "bc"
  - feature_channels = 1 | 2 | 3
      1 -> Mel
      2 -> Mel + Delta
      3 -> Mel + Delta + Delta-Delta

No fuse / no gate export.

Works with dataset names like:
  cough_2class_ac_1ch
  cough_2class_ac_2ch
  cough_2class_ac_3ch
  cough_2class_bc_1ch
  cough_2class_bc_2ch
  cough_2class_bc_3ch

And model names:
  ai85coughnet_2c_1ch
  ai85coughnet_2c_2ch
  ai85coughnet_2c_3ch
"""

import os
import glob
import shutil
import subprocess
from pathlib import Path
from typing import Dict, List, Optional, Tuple
import multiprocessing

import pandas as pd

# ============================================================
# CONFIG
# ============================================================
RUN_TAG = "ac_ch_1"
DEVICE = "MAX78000"

DATA_ROOT = Path(os.environ.get("BCOUGH_DATA_ROOT", "data/BCough/LOSO_2CLASS_Bcough_v1"))
FOLDS = ["fold_P1_OUT", "fold_P2_OUT", "fold_P3_OUT", "fold_P4_OUT", "fold_P5_OUT"]
# FOLDS = ["fold_P1_OUT"]
# Run only BC 1-channel baseline
RUNS = [
    ("ac", 1),
]

# Selected good seeds only
SEEDS = [4, 1, 3, 6]

# ------------------------------------------------------------
# Workers
# ------------------------------------------------------------
NUM_CORES = multiprocessing.cpu_count()
NUM_WORKERS = max(1, NUM_CORES - 2)

# ------------------------------------------------------------
# Training
# ------------------------------------------------------------
EPOCHS = 75
BATCH = 64
LR = 0.0005
WEIGHT_DECAY = 1e-4
VAL_SPLIT = 0.15

# ------------------------------------------------------------
# Quantization
# ------------------------------------------------------------
SCALE = 0.85

# ------------------------------------------------------------
# Output
# ------------------------------------------------------------
OUT_ROOT = Path("logs/bcough/ac") / RUN_TAG
OUT_ROOT.mkdir(parents=True, exist_ok=True)


# ============================================================
# Maps
# ============================================================
DATASET_MAP = {
    ("ac", 1): "cough_2class_ac_1ch",
    ("ac", 2): "cough_2class_ac_2ch",
    ("ac", 3): "cough_2class_ac_3ch",
    ("bc", 1): "cough_2class_bc_1ch",
    ("bc", 2): "cough_2class_bc_2ch",
    ("bc", 3): "cough_2class_bc_3ch",
}

ARCH_MAP = {
    1: "ai85coughnet_2c_1ch",
    2: "ai85coughnet_2c_2ch",
    3: "ai85coughnet_2c_3ch",
}


# ============================================================
# Helpers
# ============================================================
def safe_move(src: Path, dst: Path):
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        dst.unlink()
    if src.exists():
        shutil.move(str(src), str(dst))


def run_cmd(cmd: str, cwd: Optional[Path] = None, env: Optional[Dict[str, str]] = None) -> int:
    print("\n🔧 CMD:", cmd)
    p = subprocess.run(cmd, shell=True, cwd=str(cwd) if cwd else None, env=env)
    return p.returncode


def find_trainpy_log_under(out_dir: Path) -> Optional[Path]:
    logs = sorted(out_dir.glob("**/*.log"), key=lambda p: p.stat().st_mtime)
    return logs[-1] if logs else None


def copy_run_log(out_dir: Path, dest_log: Path):
    src = find_trainpy_log_under(out_dir)
    dest_log.parent.mkdir(parents=True, exist_ok=True)
    if src and src.exists():
        shutil.copy2(str(src), str(dest_log))
        print(f"📦 Copied log → {dest_log}")
    else:
        print(f"⚠️ No .log found under {out_dir} to copy.")


def _try_candidates(cands: List[Path]) -> Optional[Path]:
    for c in cands:
        if c.exists():
            return c
    return None


def resolve_coarse_metrics_file(dump_dir: Path, tag: str) -> Optional[Path]:
    cands = [
        dump_dir / f"coarse_metrics_{tag}.csv",
        dump_dir / f"coarse_metrics{('_' + tag) if tag else ''}.csv",
        dump_dir / f"coarse_metrics{tag}.csv",
        dump_dir / "coarse_metrics.csv",
    ]
    return _try_candidates(cands)


def resolve_fine_to_coarse_file(dump_dir: Path, tag: str) -> Optional[Path]:
    cands = [
        dump_dir / f"fine_to_coarse_{tag}.csv",
        dump_dir / f"fine_to_coarse{('_' + tag) if tag else ''}.csv",
        dump_dir / f"fine_to_coarse{tag}.csv",
        dump_dir / "fine_to_coarse.csv",
    ]
    return _try_candidates(cands)


def read_trainpy_coarse_metrics(dump_dir: Path, tag: str) -> Dict[str, float]:
    f = resolve_coarse_metrics_file(dump_dir, tag)
    if f is None:
        print(f"⚠️ Missing coarse metrics file under: {dump_dir} (tag={tag})")
        return {}
    df = pd.read_csv(f)
    if df.empty:
        return {}
    row = df.iloc[0].to_dict()
    out: Dict[str, float] = {}
    for k, v in row.items():
        try:
            out[k] = float(v)
        except Exception:
            pass
    return out


def read_trainpy_fine_to_coarse(dump_dir: Path, tag: str) -> Optional[pd.DataFrame]:
    f = resolve_fine_to_coarse_file(dump_dir, tag)
    if f is None:
        print(f"⚠️ Missing fine_to_coarse file under: {dump_dir} (tag={tag})")
        return None
    df = pd.read_csv(f)
    df = df.rename(columns={c: c.strip() for c in df.columns})
    needed = {"fine_true", "coarse_pred", "count"}
    if not needed.issubset(set(df.columns)):
        print(f"⚠️ fine_to_coarse columns unexpected: {df.columns.tolist()} ({f})")
        return None
    df["fine_true"] = df["fine_true"].astype(str)
    df["coarse_pred"] = df["coarse_pred"].astype(str)
    df["count"] = pd.to_numeric(df["count"], errors="coerce").fillna(0.0)
    return df


def mean_std_string(mean: float, std: float, decimals: int = 1) -> str:
    return f"{mean:.{decimals}f} ± {std:.{decimals}f}"


# ============================================================
# Train + quantize + eval per fold/seed
# ============================================================
def run_train_quant(sensor_mode: str, feature_channels: int, fold: str, seed: int) -> Dict[str, str]:
    dataset_name = DATASET_MAP[(sensor_mode, feature_channels)]
    arch_name = ARCH_MAP[feature_channels]

    fold_dir = DATA_ROOT / fold
    variant_tag = f"{sensor_mode}_{feature_channels}ch"
    seed_dir = OUT_ROOT / variant_tag / fold / f"seed{seed}"
    seed_dir.mkdir(parents=True, exist_ok=True)

    float_log = seed_dir / f"{RUN_TAG}_{variant_tag}_{fold}_seed{seed}_float.log"
    float_eval_log = seed_dir / f"{RUN_TAG}_{variant_tag}_{fold}_seed{seed}_float_eval.log"
    q8_eval_log = seed_dir / f"{RUN_TAG}_{variant_tag}_{fold}_seed{seed}_q8_eval.log"

    best_ckpt = seed_dir / f"{RUN_TAG}_{variant_tag}_{fold}_seed{seed}_best.pth.tar"
    q8_ckpt = seed_dir / f"{RUN_TAG}_{variant_tag}_{fold}_seed{seed}_q8.pth.tar"

    dump_dir_float = seed_dir / "eval_dump_trainpy_float"
    dump_dir_q8 = seed_dir / "eval_dump_trainpy_q8"
    dump_dir_float.mkdir(parents=True, exist_ok=True)
    dump_dir_q8.mkdir(parents=True, exist_ok=True)

    run_name_float = f"{RUN_TAG}_{variant_tag}_{fold}_seed{seed}_float"
    run_name_floateval = f"{RUN_TAG}_{variant_tag}_{fold}_seed{seed}_floateval"
    run_name_q8eval = f"{RUN_TAG}_{variant_tag}_{fold}_seed{seed}_q8eval"

    print(f"\n===== 🧠 TRAIN FLOAT | mode={sensor_mode} | ch={feature_channels} | {fold} | seed={seed} =====")
    cmd_train = (
        f"python train.py "
        f"--arch {arch_name} "
        f"--dataset {dataset_name} "
        f"--data {fold_dir} "
        f"--epochs {EPOCHS} --batch-size {BATCH} "
        f"--optimizer Adam --lr {LR} --weight-decay {WEIGHT_DECAY} "
        f"--qat-policy None "
        f"--compress policies/schedule.yaml "
        f"--validation-split {VAL_SPLIT} "
        f"--deterministic --confusion "
        f"--seed {seed} "
        f"--device {DEVICE} "
        f"--out-dir {seed_dir} "
        f"--name {run_name_float} "
        f"--workers {NUM_WORKERS} "
    )
    run_cmd(cmd_train)
    copy_run_log(seed_dir, float_log)

    found_best = sorted(
        glob.glob(str(seed_dir / "**/*_best.pth.tar"), recursive=True),
        key=os.path.getmtime
    )
    if not found_best:
        print(f"❌ *_best.pth.tar not found for {variant_tag} | {fold} | seed={seed}")
        return {}

    safe_move(Path(found_best[-1]), best_ckpt)

    print(f"\n===== ✅ EVAL FLOAT + DUMP PREDS | mode={sensor_mode} | ch={feature_channels} | {fold} | seed={seed} =====")
    cmd_eval_float = (
        f"python train.py "
        f"--arch {arch_name} "
        f"--dataset {dataset_name} "
        f"--data {fold_dir} "
        f"--device {DEVICE} "
        f"--exp-load-weights-from {best_ckpt} "
        f"--evaluate "
        f"--deterministic "
        f"--dump-preds --dump-dir {dump_dir_float} --dump-tag float "
        f"--name {run_name_floateval} "
    )
    run_cmd(cmd_eval_float)
    copy_run_log(seed_dir, float_eval_log)

    print(f"\n→ 🔧 QUANTIZE | mode={sensor_mode} | ch={feature_channels} | {fold} | seed={seed}")
    cmd_q = (
        f"python ../ai8x-synthesis/quantize.py "
        f"{best_ckpt} {q8_ckpt} --device {DEVICE} --scale {SCALE}"
    )
    run_cmd(cmd_q)

    if not q8_ckpt.exists():
        print(f"❌ Quantization failed for {variant_tag} | {fold} | seed={seed}")
        return {}

    print(f"\n===== ✅ EVAL Q8 + DUMP PREDS | mode={sensor_mode} | ch={feature_channels} | {fold} | seed={seed} =====")
    cmd_eval_q8 = (
        f"python train.py "
        f"--arch {arch_name} "
        f"--dataset {dataset_name} "
        f"--data {fold_dir} "
        f"--device {DEVICE} "
        f"--exp-load-weights-from {q8_ckpt} "
        f"--evaluate "
        f"--8-bit-mode --deterministic "
        f"--dump-preds --dump-dir {dump_dir_q8} --dump-tag q8 "
        f"--name {run_name_q8eval} "
    )
    run_cmd(cmd_eval_q8)
    copy_run_log(seed_dir, q8_eval_log)

    return {
        "variant": variant_tag,
        "sensor_mode": sensor_mode,
        "feature_channels": str(feature_channels),
        "fold": fold,
        "seed": str(seed),
        "seed_dir": str(seed_dir),
        "fold_dir": str(fold_dir),
        "best_ckpt": str(best_ckpt),
        "q8_ckpt": str(q8_ckpt),
        "float_log": str(float_log),
        "float_eval_log": str(float_eval_log),
        "q8_eval_log": str(q8_eval_log),
        "dump_dir_float": str(dump_dir_float),
        "dump_dir_q8": str(dump_dir_q8),
    }


# ============================================================
# Fine->Coarse aggregation utilities (2-class)
# ============================================================
COARSE_COLS = ["cough", "non_cough"]


def pivot_fine_to_coarse_counts(df_ftc: pd.DataFrame) -> pd.DataFrame:
    pv = df_ftc.pivot_table(
        index="fine_true",
        columns="coarse_pred",
        values="count",
        aggfunc="sum",
        fill_value=0.0
    )
    for c in COARSE_COLS:
        if c not in pv.columns:
            pv[c] = 0.0
    pv = pv[COARSE_COLS].sort_index()
    return pv


def row_normalize(pv_counts: pd.DataFrame) -> pd.DataFrame:
    denom = pv_counts.sum(axis=1).replace(0, 1e-12)
    return pv_counts.div(denom, axis=0) * 100.0


def mean_std_matrix(mats: List[pd.DataFrame]) -> Tuple[pd.DataFrame, pd.DataFrame]:
    if not mats:
        return pd.DataFrame(), pd.DataFrame()

    all_index = sorted(set().union(*[set(m.index) for m in mats]))
    all_cols = COARSE_COLS[:]

    aligned = []
    for m in mats:
        aligned.append(m.reindex(index=all_index, columns=all_cols, fill_value=0.0))

    stack = pd.concat(aligned, keys=range(len(aligned)), names=["run", "fine_true"])
    mean = stack.groupby(level="fine_true").mean()
    std = stack.groupby(level="fine_true").std(ddof=0)
    return mean[all_cols], std[all_cols]


def format_mean_std_table(mean_df: pd.DataFrame, std_df: pd.DataFrame, decimals: int = 1) -> pd.DataFrame:
    out = mean_df.copy()
    for c in out.columns:
        out[c] = [mean_std_string(float(m), float(s), decimals=decimals)
                  for m, s in zip(mean_df[c].values, std_df[c].values)]
    out.index.name = "fine_true"
    return out


# ============================================================
# Aggregation per variant
# ============================================================
def aggregate_variant(variant_tag: str):
    variant_root = OUT_ROOT / variant_tag

    rec_float: List[Dict] = []
    rec_q8: List[Dict] = []

    ftc_counts_float_runs: List[pd.DataFrame] = []
    ftc_counts_q8_runs: List[pd.DataFrame] = []
    ftc_pct_float_runs: List[pd.DataFrame] = []
    ftc_pct_q8_runs: List[pd.DataFrame] = []

    for fold in FOLDS:
        for seed in SEEDS:
            seed_dir = variant_root / fold / f"seed{seed}"
            dump_float = seed_dir / "eval_dump_trainpy_float"
            dump_q8 = seed_dir / "eval_dump_trainpy_q8"

            met_f = read_trainpy_coarse_metrics(dump_float, tag="float")
            row_f = {"Variant": variant_tag, "Fold": fold, "Seed": seed, "Eval": "float"}
            row_f.update(met_f)
            row_f["TrainpyDumpDir"] = str(dump_float)
            rec_float.append(row_f)

            met_q = read_trainpy_coarse_metrics(dump_q8, tag="q8")
            row_q = {"Variant": variant_tag, "Fold": fold, "Seed": seed, "Eval": "q8"}
            row_q.update(met_q)
            row_q["TrainpyDumpDir"] = str(dump_q8)
            rec_q8.append(row_q)

            df_ftc_f = read_trainpy_fine_to_coarse(dump_float, tag="float")
            if df_ftc_f is not None:
                pv_f = pivot_fine_to_coarse_counts(df_ftc_f)
                ftc_counts_float_runs.append(pv_f)
                ftc_pct_float_runs.append(row_normalize(pv_f))

            df_ftc_q = read_trainpy_fine_to_coarse(dump_q8, tag="q8")
            if df_ftc_q is not None:
                pv_q = pivot_fine_to_coarse_counts(df_ftc_q)
                ftc_counts_q8_runs.append(pv_q)
                ftc_pct_q8_runs.append(row_normalize(pv_q))

    df_float = pd.DataFrame(rec_float)
    df_q8 = pd.DataFrame(rec_q8)

    id_cols = ["Variant", "Fold", "Seed", "Eval", "TrainpyDumpDir"]
    metric_cols = sorted(set([c for c in df_float.columns if c not in id_cols] +
                             [c for c in df_q8.columns if c not in id_cols]))

    for c in metric_cols:
        if c not in df_float.columns:
            df_float[c] = pd.NA
        if c not in df_q8.columns:
            df_q8[c] = pd.NA

    csv_float_seed = variant_root / f"{variant_tag}_FLOAT_per_seed_results.csv"
    csv_q8_seed = variant_root / f"{variant_tag}_Q8_per_seed_results.csv"
    df_float.to_csv(csv_float_seed, index=False)
    df_q8.to_csv(csv_q8_seed, index=False)

    def fold_mean_std(df: pd.DataFrame) -> Tuple[pd.DataFrame, pd.DataFrame]:
        m = df.groupby("Fold")[metric_cols].mean(numeric_only=True)
        s = df.groupby("Fold")[metric_cols].std(numeric_only=True)
        return m, s

    f_mean, f_std = fold_mean_std(df_float)
    q_mean, q_std = fold_mean_std(df_q8)

    f_loso = pd.DataFrame({"LOSO_Mean": f_mean.mean(axis=0), "LOSO_Std": f_mean.std(axis=0)})
    q_loso = pd.DataFrame({"LOSO_Mean": q_mean.mean(axis=0), "LOSO_Std": q_mean.std(axis=0)})

    (variant_root / f"{variant_tag}_FLOAT_per_fold_mean.csv").write_text(f_mean.to_csv())
    (variant_root / f"{variant_tag}_FLOAT_per_fold_std.csv").write_text(f_std.to_csv())
    (variant_root / f"{variant_tag}_FLOAT_loso_mean_std_across_folds.csv").write_text(f_loso.to_csv())

    (variant_root / f"{variant_tag}_Q8_per_fold_mean.csv").write_text(q_mean.to_csv())
    (variant_root / f"{variant_tag}_Q8_per_fold_std.csv").write_text(q_std.to_csv())
    (variant_root / f"{variant_tag}_Q8_loso_mean_std_across_folds.csv").write_text(q_loso.to_csv())

    df_f = df_float[["Fold", "Seed"] + metric_cols].copy()
    df_q = df_q8[["Fold", "Seed"] + metric_cols].copy()
    df_join = df_f.merge(df_q, on=["Fold", "Seed"], suffixes=("_float", "_q8"))

    delta = df_join[["Fold", "Seed"]].copy()
    for c in metric_cols:
        cf = f"{c}_float"
        cq = f"{c}_q8"
        if cf in df_join.columns and cq in df_join.columns:
            delta[c + "_delta(q8-float)"] = pd.to_numeric(df_join[cq], errors="coerce") - pd.to_numeric(df_join[cf], errors="coerce")

    (variant_root / f"{variant_tag}_DELTA_q8_minus_float_per_seed.csv").write_text(delta.to_csv(index=False))

    delta_fold_mean = (q_mean - f_mean)
    (variant_root / f"{variant_tag}_DELTA_q8_minus_float_per_fold_mean.csv").write_text(delta_fold_mean.to_csv())

    delta_loso = pd.DataFrame({
        "DELTA_LOSO_Mean(q8-float)": q_loso["LOSO_Mean"] - f_loso["LOSO_Mean"],
        "FLOAT_LOSO_Mean": f_loso["LOSO_Mean"],
        "Q8_LOSO_Mean": q_loso["LOSO_Mean"],
    })
    (variant_root / f"{variant_tag}_DELTA_q8_minus_float_LOSO.csv").write_text(delta_loso.to_csv())

    f_pct_mean, f_pct_std = mean_std_matrix(ftc_pct_float_runs)
    q_pct_mean, q_pct_std = mean_std_matrix(ftc_pct_q8_runs)
    f_pct_ms = format_mean_std_table(f_pct_mean, f_pct_std, decimals=1)
    q_pct_ms = format_mean_std_table(q_pct_mean, q_pct_std, decimals=1)

    f_pct_ms.to_csv(variant_root / f"{variant_tag}_FINE2COARSE_FLOAT_pct_mean_std.csv")
    q_pct_ms.to_csv(variant_root / f"{variant_tag}_FINE2COARSE_Q8_pct_mean_std.csv")

    print(f"\n=== {variant_tag} | FLOAT MAIN METRICS ===")
    for k in ["MacroF1", "BalancedAcc", "F1_cough", "F1_non_cough"]:
        if k in f_loso.index:
            m = float(f_loso.loc[k, "LOSO_Mean"])
            s = float(f_loso.loc[k, "LOSO_Std"])
            print(f"{k:<15}: {m:.4f} ± {s:.4f}")

    print(f"\n=== {variant_tag} | Q8 MAIN METRICS ===")
    for k in ["MacroF1", "BalancedAcc", "F1_cough", "F1_non_cough"]:
        if k in q_loso.index:
            m = float(q_loso.loc[k, "LOSO_Mean"])
            s = float(q_loso.loc[k, "LOSO_Std"])
            print(f"{k:<15}: {m:.4f} ± {s:.4f}")


# ============================================================
# Main
# ============================================================
def main(skip_train: bool = False):
    print(f"\n📁 OUT_ROOT = {OUT_ROOT}")
    print(f"📁 DATA_ROOT = {DATA_ROOT}")
    print(f"📌 RUNS = {RUNS}")
    print(f"📌 FOLDS = {FOLDS} | SEEDS = {SEEDS}\n")

    for sensor_mode, feature_channels in RUNS:
        variant_tag = f"{sensor_mode}_{feature_channels}ch"
        dataset_name = DATASET_MAP[(sensor_mode, feature_channels)]
        arch_name = ARCH_MAP[feature_channels]

        print(f"\n===================================================")
        print(f"▶ Variant: {variant_tag}")
        print(f"   Dataset: {dataset_name}")
        print(f"   Arch   : {arch_name}")
        print(f"===================================================\n")

        if not skip_train:
            for fold in FOLDS:
                for seed in SEEDS:
                    run_train_quant(sensor_mode, feature_channels, fold, seed)

        aggregate_variant(variant_tag)

    print("\n✅ Done.")


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-train", action="store_true",
                    help="Skip train/quantize/eval and only aggregate existing dumps.")
    args = ap.parse_args()
    main(skip_train=args.skip_train)