"""Evaluación integral de producción (Sugerencias 1 a 5) para 2d+3e+11b.

Compara sobre datos reales de Binance Spot (velas 1m `.npy` si existen en disco, o CSV locales 15m):
1. `7e_legacy`         : Etapa 8 base con predictor legado (1 semilla 80/20, 0,19 %, 1/6 plano).
2. `2d3e11b_legacy`    : Etapa 9 vigente con predictor legado (1 semilla 80/20, 0,19 %, 1/6 plano).
3. `2d3e11b_oof_refit` : Control de ablación con `oof_refit` + decaimiento (36 m) + Maker-First + MTM + Vol/Conv.
4. `2d3e11b_bag5_mf`   : Etapa 9 + Bagging 5 semillas (`bagged_8020`) + Maker-First (freno legado + 1/6 plano).
5. `2d3e11b_bag5_mtm`  : Etapa 9 + Bagging 5 semillas + Maker-First + freno mensual MTM -3 % (1/6 plano).
6. `2d3e11b_prod_19`   : Mismo `2d3e11b_prod` fijando el costo completo 0,19 % (control sin ventaja Maker).
7. `7e_prod`           : Etapa 8 + Bagging 5 semillas + Maker-First + MTM -3 % + Vol/Convicción (Champion vs Challenger).
8. `2d3e11b_prod`      : TODAS las sugerencias (Bagging 5 semillas, Maker-First, riesgo MTM -3 % y Vol/Convicción).

Además ejecuta:
- Auditoría anti-sobreajuste: PBO (CSCV) entre variantes y drawdown horario real *Mark-to-Market*.
- Validación en el universo reserva de 6 monedas nunca usadas para diseñar las reglas (`ADA, LINK, AVAX, LTC, TRX, DOT`).
- Genera `output/prod_eval_resumen.json`, `output/prod_eval_mensual.csv` y `output/prod_eval_reserve_mensual.csv`.

Uso:
    python prod_eval.py
"""
import json
import os
import sys
import time

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

from macro_calendar import load_macro_events, news_ok_series
from mejoras import OUT, months
from prod_model import (
    COINS_MAIN,
    COINS_RESERVE,
    DEFAULT_SEEDS,
    load_universe,
    predict_bagged_8020,
    predict_legacy_compatible,
    predict_oof_refit,
)
from prod_portfolio import (
    ENTRY_COST_LEGACY,
    ENTRY_COST_MAKER_FIRST,
    EXIT_COST_LEGACY,
    EXIT_COST_MARKET,
    EXIT_COST_TP_LIMIT,
    StrategyConfig,
    compute_cscv_pbo,
    legacy_7e_config,
    legacy_2d3e11b_config,
    simulate_hourly_portfolio,
)


def _eval_start_date(P: dict, source: str) -> str:
    """Primer mes completo con SMA 200 diaria disponible y >= 1 año de entrenamiento previo."""
    idx = P["BTC"].index
    first_year = idx[0].year
    if source == "1m_npy" and first_year <= 2021:
        return "2023-01-01"
    # Con datos locales desde 2023-01, primer mes evaluable con >=1 año de train es 2024-01-01
    return f"{first_year + 1}-01-01"


def run_suite(
    coins,
    tag: str,
    data_dir=None,
    seeds=DEFAULT_SEEDS,
    halflife_months: float = 36.0,
) -> dict:
    t0 = time.time()
    P, source = load_universe(coins, data_dir=data_dir)
    idx = P["BTC"].index
    start_date = _eval_start_date(P, source)
    y0 = pd.Timestamp(start_date).year
    y1 = idx[-1].year
    per = months(y0, y1)
    # Limitar periodos a donde existen datos
    per = [(a, b) for a, b in per if a < idx[-1]]
    events = load_macro_events()
    nmask = news_ok_series(idx, events=events)

    print(
        f"\n=== [{tag}] Fuente: {source} | {len(coins)} monedas | datos {idx[0]:%Y-%m-%d}..{idx[-1]:%Y-%m-%d %H:%M} | eval desde {start_date} ===",
        flush=True,
    )

    min_rows = 20000 if source == "1m_npy" else 12000
    c_prefix = f"{tag}_{source}_{idx[0]:%Y%m}_{idx[-1]:%Y%m%d}"

    # 1) Predictor legado (1 semilla, corte 80/20)
    p72_leg, l72_leg = predict_legacy_compatible(
        P, per, coins=coins, target="y72", gap=74, min_rows=min_rows, cache_tag=f"{c_prefix}_leg72"
    )
    p24_leg, _ = predict_legacy_compatible(
        P, per, coins=coins, target="y24", gap=26, min_rows=min_rows, cache_tag=f"{c_prefix}_leg24"
    )

    # 2) Predictor producción ganador (Sugerencia 1: Ensamble multi-semilla purgado 80/20)
    p72_bag, l72_bag, diag72_bag = predict_bagged_8020(
        P,
        per,
        coins=coins,
        target="y72",
        gap=74,
        seeds=seeds,
        min_rows=min_rows,
        cache_tag=f"{c_prefix}_bag72_s{len(seeds)}",
    )
    p24_bag, _, diag24_bag = predict_bagged_8020(
        P,
        per,
        coins=coins,
        target="y24",
        gap=26,
        seeds=seeds[: min(3, len(seeds))],
        min_rows=min_rows,
        cache_tag=f"{c_prefix}_bag24_s{min(3, len(seeds))}",
    )

    # 3) Predictor alternativo OOF-Refit con decaimiento (ablación comparativa)
    p72_oof, l72_oof, diag72_oof = predict_oof_refit(
        P,
        per,
        coins=coins,
        target="y72",
        gap=74,
        cal_months=9,
        oof_folds=2,
        seeds=seeds,
        halflife_months=halflife_months,
        min_rows=min_rows,
        cache_tag=f"{c_prefix}_oof72_s{len(seeds)}",
    )
    p24_oof, _, diag24_oof = predict_oof_refit(
        P,
        per,
        coins=coins,
        target="y24",
        gap=26,
        cal_months=9,
        oof_folds=2,
        seeds=seeds[: min(3, len(seeds))],
        halflife_months=halflife_months,
        min_rows=min_rows,
        cache_tag=f"{c_prefix}_oof24_s{min(3, len(seeds))}",
    )

    variants = [
        ("7e_legacy", legacy_7e_config("7e_legacy"), p72_leg, l72_leg, p24_leg),
        ("2d3e11b_legacy", legacy_2d3e11b_config("2d3e11b_legacy"), p72_leg, l72_leg, p24_leg),
        (
            "2d3e11b_oof_refit",
            StrategyConfig(
                name="2d3e11b_oof_refit",
                entry_cost=ENTRY_COST_MAKER_FIRST,
                tp_exit_cost=EXIT_COST_TP_LIMIT,
                market_exit_cost=EXIT_COST_MARKET,
                use_mtm_monthly_brake=True,
                use_vol_conviction_sizing=True,
            ),
            p72_oof,
            l72_oof,
            p24_oof,
        ),
        (
            "2d3e11b_bag5_mf",
            StrategyConfig(
                name="2d3e11b_bag5_mf",
                entry_cost=ENTRY_COST_MAKER_FIRST,
                tp_exit_cost=EXIT_COST_TP_LIMIT,
                market_exit_cost=EXIT_COST_MARKET,
                use_mtm_monthly_brake=False,
                use_vol_conviction_sizing=False,
            ),
            p72_bag,
            l72_bag,
            p24_bag,
        ),
        (
            "2d3e11b_bag5_mtm",
            StrategyConfig(
                name="2d3e11b_bag5_mtm",
                entry_cost=ENTRY_COST_MAKER_FIRST,
                tp_exit_cost=EXIT_COST_TP_LIMIT,
                market_exit_cost=EXIT_COST_MARKET,
                use_mtm_monthly_brake=True,
                use_vol_conviction_sizing=False,
            ),
            p72_bag,
            l72_bag,
            p24_bag,
        ),
        (
            "2d3e11b_prod_19",
            StrategyConfig(
                name="2d3e11b_prod_19",
                entry_cost=ENTRY_COST_LEGACY,
                tp_exit_cost=EXIT_COST_LEGACY,
                market_exit_cost=EXIT_COST_LEGACY,
                use_mtm_monthly_brake=True,
                use_vol_conviction_sizing=True,
            ),
            p72_bag,
            l72_bag,
            p24_bag,
        ),
        (
            "7e_prod",
            StrategyConfig(
                name="7e_prod",
                use_2d_strong_margin=False,
                strong_margin=1.0,
                use_3e_btc_brake=False,
                use_11b_disp_filter=False,
                entry_cost=ENTRY_COST_MAKER_FIRST,
                tp_exit_cost=EXIT_COST_TP_LIMIT,
                market_exit_cost=EXIT_COST_MARKET,
                use_mtm_monthly_brake=True,
                use_vol_conviction_sizing=True,
            ),
            p72_bag,
            l72_bag,
            p24_bag,
        ),
        (
            "2d3e11b_prod",
            StrategyConfig(
                name="2d3e11b_prod",
                entry_cost=ENTRY_COST_MAKER_FIRST,
                tp_exit_cost=EXIT_COST_TP_LIMIT,
                market_exit_cost=EXIT_COST_MARKET,
                use_mtm_monthly_brake=True,
                use_vol_conviction_sizing=True,
            ),
            p72_bag,
            l72_bag,
            p24_bag,
        ),
    ]

    results = {}
    monthly_cols = {}
    for name, cfg, p72, l72, p24 in variants:
        r = simulate_hourly_portfolio(
            P, p72, l72, p24, coins=coins, cfg=cfg, start_date=start_date, news_mask=nmask
        )
        monthly_cols[name] = r.pop("monthly_series")
        r.pop("equity_hourly")
        r.pop("trades")
        results[name] = r
        print(
            f"  {name:16s} | Total {r['total_return_pct']:+7.2f}% ({r['total_pnl_usdt']:+7.2f} USDT) | "
            f"ops={r['trades_count']:4d} WR={r['win_rate_pct']:5.1f}% avg={r['avg_net_pct']:+.3f}% | "
            f"meses+={r['months_pos']}/{r['months_total']} | DD_m={r['dd_monthly_pct']:+.2f}% DD_h={r['dd_hourly_mtm_pct']:+.2f}% | "
            f"t/día={r['t_day']:+.2f}",
            flush=True,
        )

    mdf = pd.DataFrame(monthly_cols)
    pbo = compute_cscv_pbo(mdf, n_blocks=8 if len(mdf) >= 24 else 4)
    print(f"  [PBO CSCV {tag}] {pbo} | elapsed {time.time() - t0:.1f}s", flush=True)

    return {
        "tag": tag,
        "source": source,
        "coins": list(coins),
        "data_start": str(idx[0]),
        "data_end": str(idx[-1]),
        "eval_start": start_date,
        "pbo": pbo,
        "bag_ic_mean_72h": round(float(np.mean([d["ic_oof"] for d in diag72_bag])), 4) if diag72_bag else None,
        "bag_ic_mean_24h": round(float(np.mean([d["ic_oof"] for d in diag24_bag])), 4) if diag24_bag else None,
        "oof_ic_mean_72h": round(float(np.mean([d["ic_oof"] for d in diag72_oof])), 4) if diag72_oof else None,
        "oof_ic_mean_24h": round(float(np.mean([d["ic_oof"] for d in diag24_oof])), 4) if diag24_oof else None,
        "variants": results,
        "monthly_df": mdf,
    }


def main():
    os.makedirs(OUT, exist_ok=True)
    main_res = run_suite(COINS_MAIN, tag="main6")
    reserve_res = run_suite(COINS_RESERVE, tag="reserve6")

    main_mdf = main_res.pop("monthly_df")
    res_mdf = reserve_res.pop("monthly_df")
    main_mdf.to_csv(os.path.join(OUT, "prod_eval_mensual.csv"), float_format="%.5f")
    res_mdf.to_csv(os.path.join(OUT, "prod_eval_reserve_mensual.csv"), float_format="%.5f")

    payload = {
        "main6": main_res,
        "reserve6": reserve_res,
    }
    out_json = os.path.join(OUT, "prod_eval_resumen.json")
    with open(out_json, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, indent=2, ensure_ascii=False)
    print(f"\nGuardado en {out_json}", flush=True)


if __name__ == "__main__":
    main()
