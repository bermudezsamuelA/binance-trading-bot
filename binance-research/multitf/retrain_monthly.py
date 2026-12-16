"""CLI de reentreno mensual automático (día 1 de cada mes) para 2d+3e+11b en producción.

Entrena los ensambles multi-semilla de 72 h y 24 h con calibración OOF purgada y Full-History Refit
hasta `as_of - gap`, verifica los umbrales y guarda el paquete atómicamente en `multitf/models/YYYY-MM/`.

Uso:
    python retrain_monthly.py                      # mes actual UTC
    python retrain_monthly.py --month 2026-12      # mes específico
"""
import argparse
import datetime as dt
import os
import sys

import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import estrategias as E
import prod_model as PM


def retrain_for_month(
    month_tag: str,
    data_dir: str = None,
    models_dir: str = PM.MODELS_DIR,
    seeds=PM.DEFAULT_SEEDS,
    halflife_months: float = None,
    mode: str = "bagged_8020",
) -> str:
    t0 = pd.Timestamp(f"{month_tag}-01 00:00:00")
    P, source = PM.load_universe(PM.COINS_MAIN, data_dir=data_dir)
    print(f"[RETRAIN] Fuente: {source} | modo: {mode} | corte: {t0} UTC", flush=True)

    X72 = pd.concat([P[s].loc[P[s]["r30d"].notna(), E.FEATS + ["y72"]] for s in PM.COINS_MAIN]).dropna(subset=["y72"]).sort_index()
    X24 = pd.concat([P[s].loc[P[s]["r30d"].notna(), E.FEATS + ["y24"]] for s in PM.COINS_MAIN]).dropna(subset=["y24"]).sort_index()

    b72 = PM.fit_month_bundle(X72, t0=t0, target="y72", gap=74, seeds=seeds, halflife_months=halflife_months, mode=mode)
    b24 = PM.fit_month_bundle(X24, t0=t0, target="y24", gap=26, seeds=seeds[: min(3, len(seeds))], halflife_months=halflife_months, mode=mode)
    if b72 is None or b24 is None:
        raise RuntimeError(f"Datos insuficientes para reentrenar {month_tag}")

    out_dir = PM.save_monthly_bundle(b72, b24, month_tag=month_tag, base_dir=models_dir)
    print(
        f"[RETRAIN] Guardado {out_dir} | 72h: n={b72['n_train']} IC_OOF={b72['ic_oof']:+.4f} "
        f"p90={b72['quantiles'][0.9]:.5f} p95={b72['quantiles'][0.95]:.5f} p98={b72['quantiles'][0.98]:.5f}",
        flush=True,
    )
    return out_dir


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--month", default=dt.datetime.now(dt.timezone.utc).strftime("%Y-%m"))
    ap.add_argument("--data-dir", default=None)
    ap.add_argument("--models-dir", default=PM.MODELS_DIR)
    ap.add_argument("--halflife", type=float, default=None)
    ap.add_argument("--mode", choices=("bagged_8020", "oof_refit"), default="bagged_8020")
    a = ap.parse_args(argv)
    retrain_for_month(a.month, data_dir=a.data_dir, models_dir=a.models_dir, halflife_months=a.halflife, mode=a.mode)


if __name__ == "__main__":
    main()
