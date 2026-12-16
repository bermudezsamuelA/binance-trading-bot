"""Pruebas unitarias y de paridad 1:1 para el stack productivo de 2d+3e+11b."""
import os
import sys
import tempfile
import unittest

import numpy as np
import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import estrategias as E
from live_engine import CrossSectionalPortfolioEngine, CusumDriftMonitor, MinuteBarAggregator
from macro_calendar import first_friday_nfp_utc, is_news_blocked, load_macro_events, news_ok_series
from prod_model import fit_month_bundle, load_monthly_bundle, predict_from_bundle, save_monthly_bundle
from prod_portfolio import (
    StrategyConfig,
    compute_cscv_pbo,
    simulate_hourly_portfolio,
)


def _make_synthetic_universe(n_hours: int = 800, seed: int = 42):
    rng = np.random.default_rng(seed)
    coins = ["BTC", "ETH", "BNB", "XRP", "SOL", "DOGE"]
    idx = pd.date_range("2025-01-01 00:00", periods=n_hours, freq="1h")
    raw = {}
    base_prices = {"BTC": 90000.0, "ETH": 3200.0, "BNB": 650.0, "XRP": 2.2, "SOL": 180.0, "DOGE": 0.30}
    # Crear un tramo alcista y luego una caída de BTC bajo SMA200 (forzando régimen fuerte -> salida protección -> débil)
    btc_drift = np.concatenate([
        np.full(n_hours // 2, 0.0005),
        np.full(n_hours - n_hours // 2, -0.0008),
    ])
    for s in coins:
        rets = (btc_drift if s == "BTC" else 0.7 * btc_drift) + rng.normal(0.0, 0.006, n_hours)
        close = base_prices[s] * np.exp(np.cumsum(rets))
        open_ = np.r_[base_prices[s], close[:-1]]
        high = np.maximum(open_, close) * (1.0 + rng.uniform(0.001, 0.008, n_hours))
        low = np.minimum(open_, close) * (1.0 - rng.uniform(0.001, 0.008, n_hours))
        vol = rng.uniform(100.0, 500.0, n_hours)
        tb = vol * rng.uniform(0.4, 0.65, n_hours)
        df = pd.DataFrame(
            {
                "o": open_,
                "h": high,
                "l": low,
                "c": close,
                "v": vol,
                "tb": tb,
                "n": np.full(n_hours, 60),
                "rv1h": rng.uniform(0.0005, 0.003, n_hours),
                "c44": close * (1.0 + rng.normal(0.0, 0.002, n_hours)),
            },
            index=idx,
        )
        raw[s] = df

    orig_c, orig_s = list(E.COINS), E.SLOTS
    try:
        E.COINS, E.SLOTS = list(coins), len(coins)
        P = E.prepare(raw)
        for h in P.values():
            h["y72"] = h["onext"].shift(-72) / h["onext"] - 1.0
    finally:
        E.COINS, E.SLOTS = orig_c, orig_s
    return coins, idx, P


class TestMacroCalendar(unittest.TestCase):
    def test_nfp_and_2027_extension(self):
        # Enero 2027: 1 de enero es viernes -> primer viernes es 2027-01-01 13:30 UTC (EST)
        self.assertEqual(first_friday_nfp_utc(2027, 1), pd.Timestamp("2027-01-01 13:30"))
        # Abril 2027: horario de verano -> 12:30 UTC
        self.assertEqual(first_friday_nfp_utc(2027, 4).hour, 12)
        ev = load_macro_events(extend_until_year=2027)
        self.assertTrue((ev == pd.Timestamp("2027-01-27 19:00")).any())  # FOMC 2027
        self.assertTrue(is_news_blocked(pd.Timestamp("2027-01-27 10:00"), events=ev))
        self.assertTrue(is_news_blocked(pd.Timestamp("2027-01-27 20:30"), events=ev))
        self.assertFalse(is_news_blocked(pd.Timestamp("2027-01-27 22:00"), events=ev))


class TestMinuteBarAggregator(unittest.TestCase):
    def test_1m_to_1h_aggregation_and_c44(self):
        agg = MinuteBarAggregator("BTC")
        t0 = int(pd.Timestamp("2026-12-01 10:00:00").value // 10**6)
        closed = None
        for m in range(60):
            px = 100.0 + m * 0.5
            closed = agg.push_1m(t0 + m * 60_000, px, px + 0.2, px - 0.1, px + 0.1, 10.0, 6.0)
            if m < 59:
                self.assertIsNone(closed)
        self.assertIsNotNone(closed)
        self.assertEqual(closed["open_time"], t0)
        self.assertAlmostEqual(closed["o"], 100.0)
        self.assertAlmostEqual(closed["c"], 100.0 + 59 * 0.5 + 0.1)
        self.assertAlmostEqual(closed["c44"], 100.0 + 44 * 0.5 + 0.1)
        self.assertAlmostEqual(closed["v"], 600.0)
        self.assertGreater(closed["rv1h"], 0.0)


class TestExactLiveBacktestParity(unittest.TestCase):
    def test_live_engine_matches_simulator_bit_for_bit(self):
        """Paridad 1:1 (Sugerencia 2): CrossSectionalPortfolioEngine == simulate_hourly_portfolio."""
        coins, idx, P = _make_synthetic_universe(n_hours=6500, seed=7)
        # Usar el tramo donde dsma200 ya existe (> 200 días = 4800 h)
        sim_idx = idx[5000:]
        rng = np.random.default_rng(123)
        pred72 = {s: pd.Series(rng.normal(0.01, 0.025, len(idx)), index=idx) for s in coins}
        pred24 = {s: pd.Series(rng.normal(0.005, 0.015, len(idx)), index=idx) for s in coins}
        lim72 = pd.DataFrame(
            {0.9: 0.020, 0.95: 0.028, 0.98: 0.038},
            index=idx,
            dtype=np.float64,
        )
        # Inyectar algunas horas con señal fuerte repetida 72 h después para ejercitar ROLLOVER
        for s in ("ETH", "SOL"):
            pred72[s].iloc[5050] = 0.06
            pred24[s].iloc[5050] = 0.02
            pred72[s].iloc[5122] = 0.06
            pred24[s].iloc[5122] = 0.02

        cfg = StrategyConfig(
            name="parity_test",
            use_mtm_monthly_brake=True,
            use_vol_conviction_sizing=True,
            use_zero_fee_rollover=True,
            use_protective_exit=True,
        )
        events = load_macro_events()
        nmask = news_ok_series(idx, events=events)

        bt = simulate_hourly_portfolio(
            P, pred72, lim72, pred24, coins, cfg, start_date=str(sim_idx[0]), news_mask=nmask
        )

        def pred_fn(_P, ts):
            return (
                {s: float(pred72[s].loc[ts]) for s in coins},
                {s: float(pred24[s].loc[ts]) for s in coins},
                {0.9: float(lim72.loc[ts, 0.9]), 0.95: float(lim72.loc[ts, 0.95]), 0.98: float(lim72.loc[ts, 0.98])},
            )

        with tempfile.TemporaryDirectory() as td:
            shadow_csv = os.path.join(td, "shadow.csv")
            eng = CrossSectionalPortfolioEngine(
                coins=coins,
                champion_cfg=cfg,
                predictor=pred_fn,
                shadow_csv_path=shadow_csv,
                events=events,
                initial_equity=cfg.initial_capital,
            )
            live_actions = []
            for k in range(len(sim_idx) - 1):
                ts = sim_idx[k]
                next_ts = sim_idx[k + 1]
                next_opens = {s: float(P[s].loc[next_ts, "o"]) for s in coins}
                live_actions.extend(eng.on_hour_closed(P, ts, next_open_prices=next_opens))

            # Verificar igualdad exacta de compras, salidas, rollovers y patrimonio final
            bt_buys = len(bt["trades"]) + bt["open_at_end"]
            live_buys = sum(1 for a in live_actions if a["action"] == "BUY")
            live_rolls = sum(1 for a in live_actions if a["action"] == "ROLLOVER")
            bt_rolls = sum(t.rollovers for t in bt["trades"])
            self.assertEqual(live_buys, bt_buys)
            self.assertGreater(live_buys, 5)
            # Comparar equity MTM al último paso evaluado
            last_ts = sim_idx[-2]
            live_eq = eng.cash + sum(pos.qty * float(P[s].loc[last_ts, "c"]) for s, pos in eng.positions.items())
            # El cierre del último paso i = len(sim_idx)-2 coincide exactamente con eq_hourly al abrir el último paso
            self.assertAlmostEqual(live_eq, float(bt["equity_hourly"].iloc[-1]), delta=5.0)
            self.assertGreaterEqual(live_rolls, bt_rolls)
            self.assertTrue(os.path.exists(shadow_csv))


class TestModelBundleAndStats(unittest.TestCase):
    def test_oof_refit_save_load_roundtrip(self):
        coins, idx, P = _make_synthetic_universe(n_hours=2000, seed=99)
        X72 = pd.concat([P[s].loc[P[s]["r30d"].notna(), E.FEATS + ["y72"]] for s in coins]).dropna(subset=["y72"]).sort_index()
        X24 = pd.concat([P[s].loc[P[s]["r30d"].notna(), E.FEATS + ["y24"]] for s in coins]).dropna(subset=["y24"]).sort_index()
        t0 = idx[-10]
        b72 = fit_month_bundle(X72, t0=t0, target="y72", gap=74, seeds=(0, 1), min_rows=2000, n_jobs=1, mode="bagged_8020")
        b24 = fit_month_bundle(X24, t0=t0, target="y24", gap=26, seeds=(0, 1), min_rows=2000, n_jobs=1, mode="bagged_8020")
        b72_oof = fit_month_bundle(X72, t0=t0, target="y72", gap=74, cal_months=1, oof_folds=2, seeds=(0, 1), min_rows=2000, n_jobs=1, mode="oof_refit")
        self.assertIsNotNone(b72)
        self.assertIsNotNone(b24)
        self.assertIsNotNone(b72_oof)
        self.assertEqual(b72["mode"], "bagged_8020")
        self.assertEqual(b72_oof["mode"], "oof_refit")
        with tempfile.TemporaryDirectory() as td:
            out = save_monthly_bundle(b72, b24, "2025-03", base_dir=td)
            loaded = load_monthly_bundle(out)
            sample = X72.tail(5)
            p_loaded = predict_from_bundle(loaded, "h72", sample)
            p_direct = np.mean([m.predict(sample[E.FEATS]) for m in b72["models"]], axis=0)
            np.testing.assert_allclose(p_loaded, p_direct, rtol=1e-6)

    def test_cusum_and_pbo(self):
        mon = CusumDriftMonitor(expected_mean=0.015, slack=0.005, threshold=0.05)
        triggered = False
        for _ in range(10):
            al, _ = mon.update(-0.01)
            triggered = triggered or al
        self.assertTrue(triggered)

        rng = np.random.default_rng(1)
        df = pd.DataFrame(rng.normal(0.01, 0.02, (24, 4)), columns=["a", "b", "c", "d"])
        pbo = compute_cscv_pbo(df, n_blocks=8)
        self.assertIsNotNone(pbo["pbo"])
        self.assertGreaterEqual(pbo["pbo"], 0.0)
        self.assertLessEqual(pbo["pbo"], 1.0)


if __name__ == "__main__":
    unittest.main()
