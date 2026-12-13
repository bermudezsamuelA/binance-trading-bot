"""Motor de entrenamiento y calibración de producción para 2d+3e+11b (Sugerencia 1).

Soporta dos modos de calibración walk-forward sin fuga de futuro:
1. `bagged_8020` (predeterminado, ganador empírico en `main6` y `reserve6`): ensamble multi-semilla
   (5 semillas para `y72`, 3 para `y24`, `num_leaves=15`, sin decaimiento agresivo) con corte purgado
   80/20 (`gap` horas de embargo). Estabiliza los cuantiles `p90/p95/p98` y reduce la varianza de cola
   en `1,05 * p90` sin sobreajustar ruido reciente.
2. `oof_refit` (opcional para historias largas >= 5 años): calibración Out-of-Fold (OOF) purgada en
   ventana reciente (`cal_months`) + Full-History Refit hasta `t0 - gap` con decaimiento exponencial.

También incluye cargador unificado que usa velas exactas de `1m` (`.npy`) cuando existen y cae
de forma transparente a los CSV locales de `15m` (`data/spot/`) cuando se ejecuta sin red.
"""
import datetime as dt
import glob
import hashlib
import json
import os
import pickle
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

import estrategias as E
from mejoras import DATA20, H, QS

HERE = os.path.dirname(os.path.abspath(__file__))
SPOT_DATA_DIR = os.path.join(os.path.dirname(HERE), "data", "spot")
MODELS_DIR = os.path.join(HERE, "models")
PROD_CACHE_DIR = os.path.join(HERE, "output", "cache_prod")

COINS_MAIN = ["BTC", "ETH", "BNB", "XRP", "SOL", "DOGE"]
COINS_RESERVE = ["ADA", "LINK", "AVAX", "LTC", "TRX", "DOT"]

# Ensamble multi-semilla regularizado (reduce ruido de una sola semilla en el umbral 1.05 * p90)
DEFAULT_SEEDS = (0, 1, 2, 3, 4)
DEFAULT_LEAVES = (15,)
OOF_LEAVES = (11, 15, 23)


def _has_1m_data(coins: Sequence[str], data_dir: str) -> bool:
    return all(os.path.exists(os.path.join(data_dir, f"{s}USDT_1m.npy")) for s in coins)


def load_15m_csv_as_hourly(sym: str, spot_dir: str = SPOT_DATA_DIR, end=None, start=None) -> pd.DataFrame:
    """Construye velas de 1 h compatibles con `estrategias.prepare()` desde los CSV locales de 15 m.

    Paridad de features micro:
    - `c44` es exactamente el cierre de la vela `:30-:44:59`, así `r15m = c / c44 - 1` es IDÉNTICO a 1m.
    - `rv1h` es la desviación de log-retornos 15m escalada por `1 / sqrt(15)` (proxy consistente de 1m).
    """
    pair = f"{sym}USDT"
    paths = sorted(glob.glob(os.path.join(spot_dir, "monthly", "klines", pair, "15m", "*.csv")))
    paths += sorted(glob.glob(os.path.join(spot_dir, "daily", "klines", pair, "15m", "*.csv")))
    if not paths:
        raise FileNotFoundError(f"No hay CSV de 15m para {pair} en {spot_dir}")

    frames = []
    for p in paths:
        # Las cabeceras pueden o no existir; detectar de forma robusta
        with open(p, "r", encoding="utf-8") as fh:
            first = fh.readline()
        skip = 0 if first[:1].isdigit() else 1
        df = pd.read_csv(
            p,
            header=None,
            skiprows=skip,
            usecols=[0, 1, 2, 3, 4, 5, 9],
            names=["t", "o", "h", "l", "c", "v", "tb"],
            dtype=np.float64,
        )
        frames.append(df)

    m = pd.concat(frames, ignore_index=True)
    us = m["t"] > 1e14
    if us.any():
        m.loc[us, "t"] = np.floor(m.loc[us, "t"] / 1000.0)
    m = m.sort_values("t", kind="stable").drop_duplicates("t", keep="last")
    if start is not None:
        m = m[m["t"] >= pd.Timestamp(start).value // 10**6]
    if end is not None:
        m = m[m["t"] < pd.Timestamp(end).value // 10**6]
    m.index = pd.to_datetime(m["t"].astype(np.int64), unit="ms")
    m = m[["o", "h", "l", "c", "v", "tb"]]

    g = m.resample("1h")
    h = pd.DataFrame(
        {
            "o": g.o.first(),
            "h": g.h.max(),
            "l": g.l.min(),
            "c": g.c.last(),
            "v": g.v.sum(),
            "tb": g.tb.sum(),
            "n": g.c.count(),
        }
    )
    # Escalar std de 15m a escala por minuto (~1/sqrt(15))
    h["rv1h"] = np.log(m["c"]).diff().resample("1h").std() / np.sqrt(15.0)
    c30 = m["c"][m.index.minute == 30]
    h["c44"] = pd.Series(c30.values, index=c30.index.floor("1h")).reindex(h.index)
    if len(h) and h["n"].iloc[-1] < 4:
        h = h.iloc[:-1]
    c = h["c"].ffill()
    for col in ("o", "h", "l"):
        h[col] = h[col].fillna(c)
    h["c"] = c
    h["rv1h"] = h["rv1h"].fillna(0.0)
    h["c44"] = h["c44"].fillna(h["o"])
    return h


def load_universe(
    coins: Sequence[str] = COINS_MAIN,
    data_dir: Optional[str] = None,
    spot_dir: str = SPOT_DATA_DIR,
    start=None,
    end=None,
) -> Tuple[Dict[str, pd.DataFrame], str]:
    """Carga y prepara el universo de monedas; devuelve `(P, fuente)`.

    `fuente` es `'1m_npy'` (velas exactas de 1 min) o `'15m_csv_local'` (respaldo local).
    """
    d1m = data_dir or DATA20
    load_syms = list(coins) if "BTC" in coins else ["BTC"] + list(coins)
    orig_coins, orig_slots = list(E.COINS), E.SLOTS
    try:
        E.COINS, E.SLOTS = list(coins), len(coins)
        if _has_1m_data(load_syms, d1m):
            raw = {s: E.load(s, end=end, start=start, data=d1m) for s in load_syms}
            source = "1m_npy"
        else:
            raw = {s: load_15m_csv_as_hourly(s, spot_dir=spot_dir, end=end, start=start) for s in load_syms}
            source = "15m_csv_local"
        P = E.prepare(raw)
        # Recomputar rank7d solo sobre las monedas operadas cuando BTC se añadió solo como referencia
        if "BTC" not in coins:
            r7 = pd.DataFrame({s: P[s]["r7d"] for s in coins}).rank(axis=1, ascending=False)
            for s in coins:
                P[s]["rank7d"] = r7[s]
        for h in P.values():
            for n in (6, 72, 168):
                h[f"y{n}"] = h["onext"].shift(-n) / h["onext"] - 1
    finally:
        E.COINS, E.SLOTS = orig_coins, orig_slots
    return P, source


def _fit_ensemble(
    X_fit: pd.DataFrame,
    y_fit: pd.Series,
    ref_time: pd.Timestamp,
    seeds: Sequence[int] = DEFAULT_SEEDS,
    leaves_cycle: Sequence[int] = DEFAULT_LEAVES,
    halflife_months: Optional[float] = 36.0,
    n_jobs: int = 4,
):
    import lightgbm as lgb

    w = None
    if halflife_months:
        age_months = ((ref_time - X_fit.index) / pd.Timedelta(days=30.44)).values
        w = np.power(0.5, np.maximum(age_months, 0.0) / float(halflife_months))

    # Ajustar min_child_samples si el conjunto es pequeño (ej. pruebas o historia corta)
    min_child = min(500, max(50, len(X_fit) // 60))
    models = []
    for k, sd in enumerate(seeds):
        nl = int(leaves_cycle[k % len(leaves_cycle)])
        mdl = lgb.LGBMRegressor(
            n_estimators=300,
            learning_rate=0.03,
            num_leaves=nl,
            min_child_samples=min_child,
            subsample=0.7,
            subsample_freq=1,
            colsample_bytree=0.7,
            reg_lambda=5.0,
            random_state=int(sd),
            force_col_wise=True,
            verbose=-1,
            n_jobs=n_jobs,
        )
        mdl.fit(X_fit[E.FEATS], y_fit, sample_weight=w)
        models.append(mdl)
    return models


def _predict_ensemble(models, X: pd.DataFrame) -> np.ndarray:
    if not len(X):
        return np.empty(0, dtype=np.float64)
    preds = [m.predict(X[E.FEATS]) for m in models]
    return np.mean(preds, axis=0)


def fit_month_bundle(
    X_all: pd.DataFrame,
    t0: pd.Timestamp,
    target: str = "y72",
    gap: int = 74,
    cal_months: int = 6,
    oof_folds: int = 3,
    seeds: Sequence[int] = DEFAULT_SEEDS,
    leaves_cycle: Optional[Sequence[int]] = None,
    halflife_months: Optional[float] = None,
    min_rows: int = 12000,
    n_jobs: int = 4,
    mode: str = "bagged_8020",
):
    """Entrena un paquete mensual sin fuga de futuro (`bagged_8020` o `oof_refit`).

    - `bagged_8020` (predeterminado): corte cronológico 80/20 purgado (`gap` horas de embargo) con
      ensamble multi-semilla (`num_leaves=15` por defecto, sin decaimiento). Validado como el modo
      con mayor Sharpe y menor sobreajuste en `main6` y `reserve6`.
    - `oof_refit`: calibración OOF purgada en los últimos `cal_months` meses + Full-History Refit
      hasta `t0 - gap` (útil como retador cuando hay >= 5 años de velas `1m`).
    """
    tr = X_all[X_all.index < t0 - gap * H]
    if len(tr) < min_rows:
        return None

    if mode == "bagged_8020":
        lcyc = tuple(leaves_cycle) if leaves_cycle is not None else DEFAULT_LEAVES
        u = tr.index.unique().sort_values()
        cut = u[int(len(u) * 0.8)]
        fit = tr[tr.index < cut - gap * H]
        val = tr[tr.index >= cut]
        if len(fit) < max(2000, min_rows // 4) or not len(val):
            return None
        models = _fit_ensemble(
            fit,
            fit[target],
            ref_time=cut,
            seeds=seeds,
            leaves_cycle=lcyc,
            halflife_months=halflife_months,
            n_jobs=n_jobs,
        )
        pv = _predict_ensemble(models, val)
        yt = val[target].values
        quantiles = {float(q): float(np.quantile(pv, q)) for q in QS}
        ic_oof = float(np.corrcoef(pv, yt)[0, 1]) if np.std(pv) > 0 and np.std(yt) > 0 else 0.0
        return {
            "models": models,
            "quantiles": quantiles,
            "ic_oof": ic_oof,
            "n_train": int(len(fit)),
            "n_oof": int(len(pv)),
            "train_end": str(fit.index.max()),
            "as_of": str(t0),
            "target": target,
            "gap": int(gap),
            "seeds": list(seeds),
            "leaves": list(lcyc),
            "halflife_months": halflife_months,
            "mode": "bagged_8020",
        }

    if mode != "oof_refit":
        raise ValueError(f"Modo desconocido: {mode}")

    lcyc = tuple(leaves_cycle) if leaves_cycle is not None else OOF_LEAVES
    hl = 36.0 if halflife_months is None else halflife_months

    u = tr.index.unique().sort_values()
    cal_start = max(u[int(len(u) * 0.55)], t0 - pd.DateOffset(months=cal_months))
    cal_times = u[u >= cal_start]
    if len(cal_times) < 24 * 14:
        cut = u[int(len(u) * 0.8)]
        cal_times = u[u >= cut]
        oof_folds = 1

    edges = np.linspace(0, len(cal_times), oof_folds + 1, dtype=int)
    oof_preds: List[np.ndarray] = []
    oof_targets: List[np.ndarray] = []
    oof_seeds = tuple(seeds[: min(2, len(seeds))])

    for f_idx in range(oof_folds):
        a_i, b_i = edges[f_idx], edges[f_idx + 1]
        if b_i <= a_i:
            continue
        ts_a = cal_times[a_i]
        ts_b = cal_times[b_i - 1]
        fit_f = tr[tr.index < ts_a - gap * H]
        val_f = tr[(tr.index >= ts_a) & (tr.index <= ts_b)]
        if len(fit_f) < max(4000, min_rows // 3) or not len(val_f):
            continue
        mdls_f = _fit_ensemble(
            fit_f,
            fit_f[target],
            ref_time=ts_a,
            seeds=oof_seeds,
            leaves_cycle=lcyc,
            halflife_months=hl,
            n_jobs=n_jobs,
        )
        pv = _predict_ensemble(mdls_f, val_f)
        oof_preds.append(pv)
        oof_targets.append(val_f[target].values)

    if not oof_preds:
        return None

    pv_all = np.concatenate(oof_preds)
    yt_all = np.concatenate(oof_targets)
    quantiles = {float(q): float(np.quantile(pv_all, q)) for q in QS}
    ic_oof = float(np.corrcoef(pv_all, yt_all)[0, 1]) if np.std(pv_all) > 0 and np.std(yt_all) > 0 else 0.0

    final_models = _fit_ensemble(
        tr,
        tr[target],
        ref_time=t0,
        seeds=seeds,
        leaves_cycle=lcyc,
        halflife_months=hl,
        n_jobs=n_jobs,
    )

    return {
        "models": final_models,
        "quantiles": quantiles,
        "ic_oof": ic_oof,
        "n_train": int(len(tr)),
        "n_oof": int(len(pv_all)),
        "train_end": str(tr.index.max()),
        "as_of": str(t0),
        "target": target,
        "gap": int(gap),
        "seeds": list(seeds),
        "leaves": list(lcyc),
        "halflife_months": hl,
        "mode": "oof_refit",
    }


def predict_bagged_8020(
    P: Dict[str, pd.DataFrame],
    periods: Sequence[Tuple[pd.Timestamp, pd.Timestamp]],
    coins: Sequence[str] = COINS_MAIN,
    target: str = "y72",
    gap: int = 74,
    seeds: Sequence[int] = DEFAULT_SEEDS,
    leaves_cycle: Sequence[int] = DEFAULT_LEAVES,
    halflife_months: Optional[float] = None,
    min_rows: int = 12000,
    cache_tag: Optional[str] = None,
    n_jobs: int = -1,
) -> Tuple[Dict[str, pd.Series], pd.DataFrame, List[dict]]:
    """Walk-forward mensual con ensamble multi-semilla purgado 80/20 (predeterminado de producción)."""
    if cache_tag:
        os.makedirs(PROD_CACHE_DIR, exist_ok=True)
        cpath = os.path.join(PROD_CACHE_DIR, f"{cache_tag}.pkl")
        if os.path.exists(cpath):
            return pickle.load(open(cpath, "rb"))

    X = pd.concat([P[s].loc[P[s]["r30d"].notna(), E.FEATS + [target]] for s in coins]).dropna(subset=[target])
    X = X.sort_index()
    ref_idx = P[coins[0]].index
    pred = {s: pd.Series(np.nan, index=P[s].index, dtype=np.float64) for s in coins}
    lim = pd.DataFrame(np.nan, index=ref_idx, columns=list(QS), dtype=np.float64)
    diagnostics: List[dict] = []

    for idx_p, (t0, t1) in enumerate(periods):
        bundle = fit_month_bundle(
            X,
            t0=t0,
            target=target,
            gap=gap,
            seeds=seeds,
            leaves_cycle=leaves_cycle,
            halflife_months=halflife_months,
            min_rows=min_rows,
            n_jobs=n_jobs,
            mode="bagged_8020",
        )
        if bundle is None:
            continue
        q = bundle["quantiles"]
        lim.loc[(lim.index >= t0) & (lim.index < t1)] = [q[k] for k in QS]
        diagnostics.append(
            {
                "month": t0.strftime("%Y-%m"),
                "ic_oof": round(bundle["ic_oof"], 4),
                "n_train": bundle["n_train"],
                "n_oof": bundle["n_oof"],
                "train_end": bundle["train_end"],
                "p90": round(q[0.9], 6),
                "p95": round(q[0.95], 6),
                "p98": round(q[0.98], 6),
            }
        )
        for s in coins:
            te = P[s][(P[s].index >= t0) & (P[s].index < t1) & P[s]["r30d"].notna()]
            if len(te):
                pred[s].loc[te.index] = _predict_ensemble(bundle["models"], te)
        if (idx_p + 1) % 12 == 0 or idx_p + 1 == len(periods):
            print(f"    [{target} bag5] {idx_p + 1}/{len(periods)} meses ({t0:%Y-%m}) | IC_val={bundle['ic_oof']:+.4f}", flush=True)

    res = (pred, lim, diagnostics)
    if cache_tag:
        with open(cpath, "wb") as f:
            pickle.dump(res, f)
    return res


def predict_oof_refit(
    P: Dict[str, pd.DataFrame],
    periods: Sequence[Tuple[pd.Timestamp, pd.Timestamp]],
    coins: Sequence[str] = COINS_MAIN,
    target: str = "y72",
    gap: int = 74,
    cal_months: int = 6,
    oof_folds: int = 2,
    seeds: Sequence[int] = DEFAULT_SEEDS,
    leaves_cycle: Sequence[int] = OOF_LEAVES,
    halflife_months: Optional[float] = 36.0,
    min_rows: int = 12000,
    cache_tag: Optional[str] = None,
    n_jobs: int = -1,
) -> Tuple[Dict[str, pd.Series], pd.DataFrame, List[dict]]:
    """Walk-forward mensual con OOF Purged Calibration + Full-History Multi-Seed Refit.

    Reutiliza las predicciones OOS genuinas acumuladas de meses anteriores (misma distribución del
    ensamble multi-semilla Full-Refit, sin fuga gracias al embargo de `gap` horas) para calibrar
    los cuantiles `p90/p95/p98` de forma exacta y rápida; solo corre folds OOF internos en arranque frío.
    """
    if cache_tag:
        os.makedirs(PROD_CACHE_DIR, exist_ok=True)
        cpath = os.path.join(PROD_CACHE_DIR, f"{cache_tag}.pkl")
        if os.path.exists(cpath):
            return pickle.load(open(cpath, "rb"))

    X = pd.concat([P[s].loc[P[s]["r30d"].notna(), E.FEATS + [target]] for s in coins]).dropna(subset=[target])
    X = X.sort_index()
    ref_idx = P[coins[0]].index
    pred = {s: pd.Series(np.nan, index=P[s].index, dtype=np.float64) for s in coins}
    lim = pd.DataFrame(np.nan, index=ref_idx, columns=list(QS), dtype=np.float64)
    diagnostics: List[dict] = []

    # Historial OOS genuino acumulado por mes: lista de tuplas (t_end_ts, preds_array, targets_array)
    oos_history: List[Tuple[pd.Timestamp, np.ndarray, np.ndarray]] = []
    min_cal_samples = len(coins) * 24 * 60  # al menos ~60 días OOS acumulados antes de prescindir de folds internos

    for idx_p, (t0, t1) in enumerate(periods):
        tr = X[X.index < t0 - gap * H]
        if len(tr) < min_rows:
            continue

        # Ventana móvil de calibración con predicciones OOS previas ya cerradas antes de t0 - gap
        cal_cutoff = t0 - pd.DateOffset(months=cal_months)
        hist_recent = [h for h in oos_history if h[0] >= cal_cutoff and h[0] <= t0 - gap * H]
        hist_n = sum(len(h[1]) for h in hist_recent)

        if hist_n >= min_cal_samples:
            pv_all = np.concatenate([h[1] for h in hist_recent])
            yt_all = np.concatenate([h[2] for h in hist_recent])
            quantiles = {float(q): float(np.quantile(pv_all, q)) for q in QS}
            ic_oof = float(np.corrcoef(pv_all, yt_all)[0, 1]) if np.std(pv_all) > 0 and np.std(yt_all) > 0 else 0.0
            models = _fit_ensemble(
                tr,
                tr[target],
                ref_time=t0,
                seeds=seeds,
                leaves_cycle=leaves_cycle,
                halflife_months=halflife_months,
                n_jobs=n_jobs,
            )
            n_oof = int(len(pv_all))
            n_train = int(len(tr))
            train_end = str(tr.index.max())
        else:
            bundle = fit_month_bundle(
                X,
                t0=t0,
                target=target,
                gap=gap,
                cal_months=cal_months,
                oof_folds=oof_folds,
                seeds=seeds,
                leaves_cycle=leaves_cycle,
                halflife_months=halflife_months,
                min_rows=min_rows,
                n_jobs=n_jobs,
                mode="oof_refit",
            )
            if bundle is None:
                continue
            models = bundle["models"]
            quantiles = bundle["quantiles"]
            ic_oof = bundle["ic_oof"]
            n_oof = bundle["n_oof"]
            n_train = bundle["n_train"]
            train_end = bundle["train_end"]

        qvals = [quantiles[q] for q in QS]
        lim.loc[(lim.index >= t0) & (lim.index < t1)] = qvals
        diagnostics.append(
            {
                "month": t0.strftime("%Y-%m"),
                "ic_oof": round(ic_oof, 4),
                "n_train": n_train,
                "n_oof": n_oof,
                "train_end": train_end,
                "p90": round(quantiles[0.9], 6),
                "p95": round(quantiles[0.95], 6),
                "p98": round(quantiles[0.98], 6),
            }
        )

        # Predecir mes [t0, t1) y guardar las predicciones OOS genuinas para la calibración de meses futuros
        month_preds, month_targets = [], []
        for s in coins:
            te = P[s][(P[s].index >= t0) & (P[s].index < t1) & P[s]["r30d"].notna()]
            if len(te):
                p_te = _predict_ensemble(models, te)
                pred[s].loc[te.index] = p_te
                valid_y = te[target].notna().values
                if valid_y.any():
                    month_preds.append(p_te[valid_y])
                    month_targets.append(te[target].values[valid_y])
        if month_preds:
            oos_history.append((t1, np.concatenate(month_preds), np.concatenate(month_targets)))
        if (idx_p + 1) % 6 == 0 or idx_p + 1 == len(periods):
            print(f"    [{target}] {idx_p + 1}/{len(periods)} meses ({t0:%Y-%m}) | IC_OOF={ic_oof:+.4f}", flush=True)

    res = (pred, lim, diagnostics)
    if cache_tag:
        with open(cpath, "wb") as f:
            pickle.dump(res, f)
    return res


def predict_legacy_compatible(
    P: Dict[str, pd.DataFrame],
    periods: Sequence[Tuple[pd.Timestamp, pd.Timestamp]],
    coins: Sequence[str] = COINS_MAIN,
    target: str = "y72",
    gap: int = 74,
    min_rows: int = 12000,
    cache_tag: Optional[str] = None,
    n_jobs: int = -1,
) -> Tuple[Dict[str, pd.Series], pd.DataFrame]:
    """Replica exacta de `mejoras.predict()` (1 semilla, corte 80/20) para comparación justa."""
    if cache_tag:
        os.makedirs(PROD_CACHE_DIR, exist_ok=True)
        cpath = os.path.join(PROD_CACHE_DIR, f"{cache_tag}.pkl")
        if os.path.exists(cpath):
            return pickle.load(open(cpath, "rb"))

    import lightgbm as lgb

    X = pd.concat([P[s].loc[P[s]["r30d"].notna(), E.FEATS + [target]] for s in coins]).dropna(subset=[target])
    X = X.sort_index()
    ref_idx = P[coins[0]].index
    pred = {s: pd.Series(np.nan, index=P[s].index, dtype=np.float64) for s in coins}
    lim = pd.DataFrame(np.nan, index=ref_idx, columns=list(QS), dtype=np.float64)

    for t0, t1 in periods:
        tr = X[X.index < t0 - gap * H]
        if len(tr) < min_rows:
            continue
        u = tr.index.unique().sort_values()
        cut = u[int(len(u) * 0.8)]
        fit = tr[tr.index < cut - gap * H]
        val = tr[tr.index >= cut]
        if len(fit) < 2000 or not len(val):
            continue
        min_child = min(500, max(50, len(fit) // 60))
        mdl = lgb.LGBMRegressor(
            n_estimators=300,
            learning_rate=0.03,
            num_leaves=15,
            min_child_samples=min_child,
            subsample=0.7,
            subsample_freq=1,
            colsample_bytree=0.7,
            reg_lambda=5.0,
            random_state=0,
            force_col_wise=True,
            verbose=-1,
            n_jobs=n_jobs,
        )
        mdl.fit(fit[E.FEATS], fit[target])
        lim.loc[(lim.index >= t0) & (lim.index < t1)] = np.quantile(mdl.predict(val[E.FEATS]), QS)
        for s in coins:
            te = P[s][(P[s].index >= t0) & (P[s].index < t1) & P[s]["r30d"].notna()]
            if len(te):
                pred[s].loc[te.index] = mdl.predict(te[E.FEATS])

    res = (pred, lim)
    if cache_tag:
        with open(cpath, "wb") as f:
            pickle.dump(res, f)
    return res


def save_monthly_bundle(bundle_72: dict, bundle_24: dict, month_tag: str, base_dir: str = MODELS_DIR) -> str:
    """Persiste atómicamente los modelos LightGBM (.txt) y metadatos del mes `YYYY-MM`."""
    out_dir = os.path.join(base_dir, month_tag)
    tmp_dir = out_dir + ".tmp"
    os.makedirs(tmp_dir, exist_ok=True)

    meta = {
        "month": month_tag,
        "saved_utc": dt.datetime.now(dt.timezone.utc).isoformat(),
        "features": list(E.FEATS),
        "coins": list(COINS_MAIN),
        "horizons": {},
    }
    for key, b in (("h72", bundle_72), ("h24", bundle_24)):
        files = []
        for i, m in enumerate(b["models"]):
            fname = f"{key}_seed{i}.txt"
            fpath = os.path.join(tmp_dir, fname)
            m.booster_.save_model(fpath)
            with open(fpath, "rb") as fh:
                sha = hashlib.sha256(fh.read()).hexdigest()
            files.append({"file": fname, "sha256": sha})
        meta["horizons"][key] = {
            "files": files,
            "quantiles": {str(k): v for k, v in b["quantiles"].items()},
            "ic_oof": b["ic_oof"],
            "n_train": b["n_train"],
            "n_oof": b["n_oof"],
            "train_end": b["train_end"],
            "as_of": b["as_of"],
            "seeds": b["seeds"],
            "leaves": b["leaves"],
            "halflife_months": b["halflife_months"],
            "mode": b.get("mode", "bagged_8020"),
        }

    with open(os.path.join(tmp_dir, "metadata.json"), "w", encoding="utf-8") as fh:
        json.dump(meta, fh, indent=2, ensure_ascii=False)

    if os.path.exists(out_dir):
        import shutil
        shutil.rmtree(out_dir)
    os.replace(tmp_dir, out_dir)
    return out_dir


def load_monthly_bundle(bundle_dir: str) -> dict:
    """Carga un paquete mensual guardado verificando SHA-256 y columnas de variables."""
    import lightgbm as lgb

    meta_path = os.path.join(bundle_dir, "metadata.json")
    with open(meta_path, encoding="utf-8") as fh:
        meta = json.load(fh)
    if meta.get("features") != list(E.FEATS):
        raise ValueError(f"Features del paquete no coinciden con E.FEATS: {meta.get('features')}")

    loaded = {"meta": meta}
    for key in ("h72", "h24"):
        hmeta = meta["horizons"][key]
        boosters = []
        for item in hmeta["files"]:
            fpath = os.path.join(bundle_dir, item["file"])
            with open(fpath, "rb") as fh:
                sha = hashlib.sha256(fh.read()).hexdigest()
            if sha != item["sha256"]:
                raise ValueError(f"Checksum inválido en {fpath}")
            boosters.append(lgb.Booster(model_file=fpath))
        loaded[key] = {
            "boosters": boosters,
            "quantiles": {float(k): float(v) for k, v in hmeta["quantiles"].items()},
        }
    return loaded


def predict_from_bundle(bundle: dict, horizon: str, X: pd.DataFrame) -> np.ndarray:
    """Predicción media del ensamble cargado desde disco para el horizonte `'h72'` o `'h24'`."""
    if not len(X):
        return np.empty(0, dtype=np.float64)
    arr = X[E.FEATS].values.astype(np.float64)
    return np.mean([b.predict(arr) for b in bundle[horizon]["boosters"]], axis=0)
