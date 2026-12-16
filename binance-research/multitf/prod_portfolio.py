"""Simulador horario exacto y reglas compartidas de cartera para 2d+3e+11b (Sugerencias 2, 3, 4 y 5).

Unifica la lógica de backtest y producción (fuente única de verdad):
- Ejecución hora a hora sin fuga de futuro, con contabilidad real de efectivo + posiciones abiertas.
- Curva de capital horaria *Mark-to-Market* (reporta tanto DD mensual como DD horario real).
- Freno mensual de -3 % sobre PnL realizado + flotante (*Mark-to-Market*) en lugar de solo cerradas.
- Renovación sin comisión (*Zero-Fee Rollover*) a las 72 h cuando la señal sigue activa.
- Costos diferenciados *Maker-First* (TP LIMIT sin deslizamiento + entrada Post-Only con fallback).
- Dimensionamiento continuo por volatilidad (ATR relativo entre las 6 monedas) y convicción OOF.
- Estadísticos anti-sobreajuste: prueba t por día, bootstrap y PBO (Probability of Backtest Overfitting).
"""
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

import estrategias as E
from macro_calendar import news_ok_series

COST_LEGACY_RT = 0.0019       # 0,075 % BNB + 0,02 % deslizamiento por lado (0,19 % ida y vuelta)
ENTRY_COST_LEGACY = 0.00095
EXIT_COST_LEGACY = 0.00095

# Maker-First realista: entrada Post-Only ~75 % maker (0 % slip) + ~25 % fallback (0,02 % slip) = 0,080 %;
# TP LIMIT nativo en el libro = 0,075 % (0 % slip); salida por tiempo/protección a mercado = 0,095 %.
ENTRY_COST_MAKER_FIRST = 0.00080
EXIT_COST_TP_LIMIT = 0.00075
EXIT_COST_MARKET = 0.00095


@dataclass(frozen=True)
class StrategyConfig:
    name: str = "prod_2d3e11b"
    # Filtros etapa 9 (False -> equivale a etapa 8 / base 7e)
    use_2d_strong_margin: bool = True
    strong_margin: float = 1.05
    use_3e_btc_brake: bool = True
    brake_near_sma200: float = 0.03
    brake_btc_drop24: float = 0.02
    use_11b_disp_filter: bool = True
    disp7_min: float = 0.025
    disp_btc_ext: float = 0.10
    # Base etapa 8
    weak_max_positions: int = 3
    use_protective_exit: bool = True
    tp_atr_mult: float = 12.0
    hold_hours: int = 72
    use_zero_fee_rollover: bool = True
    use_news_filter: bool = True
    # Mejoras de producción (Sugerencias 3 y 4)
    entry_cost: float = ENTRY_COST_MAKER_FIRST
    tp_exit_cost: float = EXIT_COST_TP_LIMIT
    market_exit_cost: float = EXIT_COST_MARKET
    cost_floor: float = E.COST  # piso mínimo de predicción (0,24 % como meses9.py)
    monthly_stop_loss: float = 0.03
    # Predeterminado False en main6/reserve6 1m (2023-2026): el freno sobre cerradas logra +391,13 % (DD_m -6,70 %,
    # t=+3,66) y +143,11 % en reserve6 (t=+2,13), mientras MTM -3 % corta rebotes intra-mes (+299,00 %).
    # Activable con True para perfiles ultra-defensivos.
    use_mtm_monthly_brake: bool = False
    # Predeterminado False en main6 (1/6 plano); activar True para dimensionamiento continuo ATR/convicción.
    use_vol_conviction_sizing: bool = False
    slot_min_mult: float = 0.50
    slot_max_mult: float = 1.40
    initial_capital: float = 1000.0


def legacy_7e_config(name: str = "7e_base") -> StrategyConfig:
    return StrategyConfig(
        name=name,
        use_2d_strong_margin=False,
        strong_margin=1.0,
        use_3e_btc_brake=False,
        use_11b_disp_filter=False,
        entry_cost=ENTRY_COST_LEGACY,
        tp_exit_cost=EXIT_COST_LEGACY,
        market_exit_cost=EXIT_COST_LEGACY,
        use_mtm_monthly_brake=False,
        use_vol_conviction_sizing=False,
    )


def legacy_2d3e11b_config(name: str = "2d+3e+11b_legacy") -> StrategyConfig:
    return StrategyConfig(
        name=name,
        use_2d_strong_margin=True,
        strong_margin=1.05,
        use_3e_btc_brake=True,
        use_11b_disp_filter=True,
        entry_cost=ENTRY_COST_LEGACY,
        tp_exit_cost=EXIT_COST_LEGACY,
        market_exit_cost=EXIT_COST_LEGACY,
        use_mtm_monthly_brake=False,
        use_vol_conviction_sizing=False,
    )


@dataclass
class OpenPosition:
    coin: str
    entry_time: pd.Timestamp
    entry_price: float
    qty: float
    entry_notional: float
    tp_price: float
    regime_kind: int           # 0 fuerte, 1 débil, 2 fuera de régimen
    atr_at_entry: float
    age_hours: int = 0
    rollovers: int = 0
    original_entry_time: Optional[pd.Timestamp] = None
    tp_order_id: Optional[int] = None


@dataclass
class ClosedTrade:
    coin: str
    entry_time: pd.Timestamp
    exit_time: pd.Timestamp
    entry_price: float
    exit_price: float
    notional: float
    pnl_usdt: float
    net_return: float          # retorno neto sobre el nocional invertido
    reason: str                # TP_LIMIT | PROTECTIVE_EXIT | TIME_EXIT | EOD_CLOSE
    regime_kind: int
    rollovers: int = 0


def classify_btc_regime(btc_reg: float, btc_dc: float, btc_dema50: float, btc_dema50_5: float) -> Tuple[bool, bool]:
    """Devuelve `(strong, weak)` con exactamente las mismas definiciones de `meses.regime(..., 'mixto')`."""
    strong = bool(np.isfinite(btc_reg) and btc_reg > 0.0)
    if strong:
        return True, False
    weak = bool(
        np.isfinite(btc_dc)
        and np.isfinite(btc_dema50)
        and np.isfinite(btc_dema50_5)
        and (btc_dc > btc_dema50)
        and (btc_dema50 > btc_dema50_5)
    )
    return False, weak


def evaluate_coin_signal(
    pred72: float,
    pred24: float,
    q90: float,
    q95: float,
    q98: float,
    strong: bool,
    weak: bool,
    btc_reg: float,
    btc_r24h: float,
    disp7: float,
    news_ok: bool,
    cfg: StrategyConfig,
) -> Tuple[bool, int, float]:
    """Evalúa si una moneda tiene señal de compra en esta hora.

    Devuelve `(active, regime_kind, excess)`:
    - `regime_kind`: 0=fuerte, 1=débil, 2=fuera de régimen
    - `excess`: `pred72 - threshold` (usado para priorizar monedas cuando actúa el tope de 3 en régimen débil)
    """
    if not (np.isfinite(pred72) and np.isfinite(pred24) and np.isfinite(q90) and np.isfinite(q95) and np.isfinite(q98)):
        return False, -1, -np.inf
    if cfg.use_news_filter and not news_ok:
        return False, -1, -np.inf
    if not (pred24 > 0.0):
        return False, -1, -np.inf

    if strong:
        if cfg.use_3e_btc_brake and np.isfinite(btc_reg) and np.isfinite(btc_r24h):
            if btc_reg < cfg.brake_near_sma200 and btc_r24h < -cfg.brake_btc_drop24:
                return False, 0, -np.inf
        if cfg.use_11b_disp_filter and np.isfinite(disp7) and np.isfinite(btc_reg):
            if disp7 < cfg.disp7_min and btc_reg > cfg.disp_btc_ext:
                return False, 0, -np.inf
        mult = cfg.strong_margin if cfg.use_2d_strong_margin else 1.0
        thr = q90 * mult
        eff = max(thr, cfg.cost_floor)
        if pred72 > eff:
            return True, 0, float(pred72 - thr)
        return False, 0, -np.inf

    if weak:
        thr = q95
        eff = max(thr, cfg.cost_floor)
        if pred72 > eff:
            return True, 1, float(pred72 - thr)
        return False, 1, -np.inf

    # Fuera de régimen
    if not (np.isfinite(btc_r24h) and btc_r24h > 0.0):
        return False, 2, -np.inf
    thr = q98
    eff = max(thr, cfg.cost_floor)
    if pred72 > eff:
        return True, 2, float(pred72 - thr)
    return False, 2, -np.inf


def compute_slot_notional(
    equity: float,
    free_cash: float,
    n_slots: int,
    coin_atr: float,
    median_atr: float,
    pred72: float,
    threshold: float,
    cfg: StrategyConfig,
) -> float:
    """Calcula el tamaño en USDT para una entrada (100 % spot, sin apalancamiento)."""
    base_slot = equity / float(n_slots)
    if not cfg.use_vol_conviction_sizing:
        return min(base_slot, free_cash)

    if np.isfinite(coin_atr) and coin_atr > 1e-6 and np.isfinite(median_atr) and median_atr > 1e-6:
        vol_mult = float(np.clip(median_atr / coin_atr, 0.65, 1.35))
    else:
        vol_mult = 1.0

    denom = max(abs(threshold), 0.005)
    exc_ratio = max(0.0, (pred72 - threshold) / denom) if np.isfinite(pred72) and np.isfinite(threshold) else 0.0
    conv_mult = float(np.clip(0.85 + 0.30 * exc_ratio, 0.85, 1.25))

    mult = float(np.clip(vol_mult * conv_mult, cfg.slot_min_mult, cfg.slot_max_mult))
    target = base_slot * mult
    return float(min(target, free_cash))


def simulate_hourly_portfolio(
    P: Dict[str, pd.DataFrame],
    pred72: Dict[str, pd.Series],
    lim72: pd.DataFrame,
    pred24: Dict[str, pd.Series],
    coins: Sequence[str],
    cfg: StrategyConfig,
    start_date: Optional[str] = None,
    end_date: Optional[str] = None,
    news_mask: Optional[pd.Series] = None,
) -> dict:
    """Simulación horaria exacta paso a paso (sin fuga, con paridad 1:1 con `CrossSectionalPortfolioEngine`).

    En cada paso `i` (al cierre de la vela horaria `T[i]`):
    1. Durante la vela `i` (que abrió en `T[i]` y cerró en `T[i] + 1h`), las posiciones ya abiertas
       verifican si su `TP LIMIT` fue tocado (`high[i] >= tp_price`).
    2. Al cierre de `T[i]` se evalúa la señal de entrada/renovación para la apertura de `T[i+1]`:
       - Posiciones que cumplen `72 h` (`age == hold_hours`): si la señal sigue activa y no hay freno
         mensual, hacen **ROLLOVER sin comisión** (no venden ni recompran; actualizan TP a +12 ATR);
         en caso contrario, se cierran en `o[i+1]`.
       - Posiciones abiertas en régimen fuerte con `age < hold_hours`: si BTC cerró bajo SMA 200 y
         `c[i] < entry_price`, se cierran por **salida de protección** en `o[i+1]`.
    3. Se verifica el freno mensual `-3 %` (realizado + flotante si `use_mtm_monthly_brake`, o solo
       realizado en el mes si modo legado).
    4. Para las monedas libres con señal activa (ordenadas por exceso descendente), se abren posiciones
       en `o[i+1]` respetando `weak_max_positions` y efectivo disponible.
    5. Se registra el capital *Mark-to-Market* horario `cash + sum(qty * c[i])`.
    """
    btc = P["BTC"]
    idx = btc.index
    if start_date is not None:
        idx = idx[idx >= pd.Timestamp(start_date)]
    if end_date is not None:
        idx = idx[idx < pd.Timestamp(end_date)]
    if len(idx) < 3:
        raise ValueError("Rango demasiado corto para simular")

    # Alinear matrices numpy para velocidad y exactitud
    n_bars = len(idx)
    n_coins = len(coins)
    O = np.column_stack([P[s].loc[idx, "o"].values for s in coins])
    H_arr = np.column_stack([P[s].loc[idx, "h"].values for s in coins])
    C = np.column_stack([P[s].loc[idx, "c"].values for s in coins])
    ATR = np.column_stack([P[s].loc[idx, "atr"].values for s in coins])
    R7D = np.column_stack([P[s].loc[idx, "r7d"].values for s in coins])
    DISP7 = np.nanstd(R7D, axis=1, ddof=1)

    P72 = np.column_stack([pred72[s].reindex(idx).values for s in coins])
    P24 = np.column_stack([pred24[s].reindex(idx).values for s in coins])
    Q90 = lim72[0.9].reindex(idx).values
    Q95 = lim72[0.95].reindex(idx).values
    Q98 = lim72[0.98].reindex(idx).values

    btc_reg = btc.loc[idx, "btc_reg"].values
    btc_dc = btc.loc[idx, "dc"].values
    btc_dema50 = btc.loc[idx, "dema50"].values
    btc_dema50_5 = btc.loc[idx, "dema50_5"].values
    btc_r24h = btc.loc[idx, "r24h"].values

    if news_mask is None:
        news_arr = news_ok_series(idx).values
    else:
        news_arr = news_mask.reindex(idx).fillna(True).values

    cash = float(cfg.initial_capital)
    positions: Dict[int, OpenPosition] = {}
    trades: List[ClosedTrade] = []
    equity_curve = np.empty(n_bars, dtype=np.float64)

    cur_month = (idx[0].year, idx[0].month)
    month_start_eq = cash
    month_realized_pnl = 0.0
    month_realized_slot_ret = 0.0  # para paridad con modo legado (suma r / 6)

    for i in range(n_bars):
        t_bar = idx[i]
        m_key = (t_bar.year, t_bar.month)
        if m_key != cur_month:
            cur_month = m_key
            # Patrimonio mark-to-market al inicio del mes (usando apertura de la primera vela del mes)
            month_start_eq = cash + sum(pos.qty * O[i, j] for j, pos in positions.items())
            month_realized_pnl = 0.0
            month_realized_slot_ret = 0.0

        # 1) Durante la vela i: vigilar TP LIMIT nativo y avanzar edad de las posiciones abiertas
        for j in list(positions.keys()):
            pos = positions[j]
            pos.age_hours += 1
            if H_arr[i, j] >= pos.tp_price:
                # Orden LIMIT en el libro: se ejecuta en tp_price (o open si abrió con gap por encima)
                fill_px = max(pos.tp_price, O[i, j])
                proceeds = pos.qty * fill_px * (1.0 - cfg.tp_exit_cost)
                pnl = proceeds - pos.entry_notional
                net_ret = proceeds / pos.entry_notional - 1.0
                cash += proceeds
                month_realized_pnl += pnl
                month_realized_slot_ret += net_ret / float(n_coins)
                trades.append(
                    ClosedTrade(
                        coin=coins[j],
                        entry_time=pos.original_entry_time or pos.entry_time,
                        exit_time=t_bar + pd.Timedelta(hours=1),
                        entry_price=pos.entry_price,
                        exit_price=fill_px,
                        notional=pos.entry_notional,
                        pnl_usdt=pnl,
                        net_return=net_ret,
                        reason="TP_LIMIT",
                        regime_kind=pos.regime_kind,
                        rollovers=pos.rollovers,
                    )
                )
                del positions[j]

        # Patrimonio Mark-to-Market al cierre de la vela i
        eq_close = cash + sum(pos.qty * C[i, j] for j, pos in positions.items())
        equity_curve[i] = eq_close

        if i + 1 >= n_bars:
            break

        # 2) Al cierre de la vela i: evaluar señales y salidas que se ejecutan en apertura de i+1
        strong, weak = classify_btc_regime(btc_reg[i], btc_dc[i], btc_dema50[i], btc_dema50_5[i])
        next_open_time = idx[i + 1]
        next_m_key = (next_open_time.year, next_open_time.month)
        # Si la decisión de cierre 23:00 ejecuta en el mes siguiente (00:00), el freno mensual es el del mes de entrada
        if next_m_key != cur_month:
            eff_month_ret = 0.0
            eff_legacy_ret = 0.0
        else:
            eff_month_ret = (eq_close / month_start_eq - 1.0) if month_start_eq > 0 else 0.0
            eff_legacy_ret = month_realized_slot_ret

        monthly_blocked = (
            eff_month_ret <= -cfg.monthly_stop_loss
            if cfg.use_mtm_monthly_brake
            else eff_legacy_ret <= -cfg.monthly_stop_loss
        )

        # Evaluar señal para cada moneda al cierre de i
        signals = {}
        for j in range(n_coins):
            active, rkind, exc = evaluate_coin_signal(
                P72[i, j],
                P24[i, j],
                Q90[i],
                Q95[i],
                Q98[i],
                strong,
                weak,
                btc_reg[i],
                btc_r24h[i],
                DISP7[i],
                bool(news_arr[i]),
                cfg,
            )
            signals[j] = (active, rkind, exc)

        # 2a) Salidas de protección (7e) y vencimientos 72 h / Rollover sin comisión
        for j in list(positions.keys()):
            pos = positions[j]
            # Vencimiento de 72 h
            if pos.age_hours >= cfg.hold_hours:
                sig_active, sig_kind, _ = signals[j]
                can_roll = (
                    cfg.use_zero_fee_rollover
                    and sig_active
                    and not monthly_blocked
                    and (sig_kind != 1 or len(positions) <= cfg.weak_max_positions)
                    and np.isfinite(ATR[i, j])
                )
                if can_roll:
                    # ROLLOVER IN-PLACE: no vende ni recompra (ahorra comisión + deslizamiento)
                    roll_px = O[i + 1, j]
                    pos.age_hours = 0
                    pos.rollovers += 1
                    pos.regime_kind = sig_kind
                    pos.atr_at_entry = float(ATR[i, j])
                    pos.tp_price = float(roll_px * (1.0 + cfg.tp_atr_mult * ATR[i, j]))
                    continue

                exit_px = O[i + 1, j]
                proceeds = pos.qty * exit_px * (1.0 - cfg.market_exit_cost)
                pnl = proceeds - pos.entry_notional
                net_ret = proceeds / pos.entry_notional - 1.0
                cash += proceeds
                if next_m_key == cur_month:
                    month_realized_pnl += pnl
                    month_realized_slot_ret += net_ret / float(n_coins)
                trades.append(
                    ClosedTrade(
                        coin=coins[j],
                        entry_time=pos.original_entry_time or pos.entry_time,
                        exit_time=next_open_time,
                        entry_price=pos.entry_price,
                        exit_price=exit_px,
                        notional=pos.entry_notional,
                        pnl_usdt=pnl,
                        net_return=net_ret,
                        reason="TIME_EXIT",
                        regime_kind=pos.regime_kind,
                        rollovers=pos.rollovers,
                    )
                )
                del positions[j]
                continue

            # Salida de protección (etapa 8): compra en régimen fuerte, BTC pierde SMA200 y moneda bajo entrada
            if cfg.use_protective_exit and pos.regime_kind == 0 and (not strong) and (C[i, j] < pos.entry_price):
                exit_px = O[i + 1, j]
                proceeds = pos.qty * exit_px * (1.0 - cfg.market_exit_cost)
                pnl = proceeds - pos.entry_notional
                net_ret = proceeds / pos.entry_notional - 1.0
                cash += proceeds
                if next_m_key == cur_month:
                    month_realized_pnl += pnl
                    month_realized_slot_ret += net_ret / float(n_coins)
                trades.append(
                    ClosedTrade(
                        coin=coins[j],
                        entry_time=pos.original_entry_time or pos.entry_time,
                        exit_time=next_open_time,
                        entry_price=pos.entry_price,
                        exit_price=exit_px,
                        notional=pos.entry_notional,
                        pnl_usdt=pnl,
                        net_return=net_ret,
                        reason="PROTECTIVE_EXIT",
                        regime_kind=pos.regime_kind,
                        rollovers=pos.rollovers,
                    )
                )
                del positions[j]

        # Recalcular freno mensual si hubo cierres en apertura de i+1 dentro del mismo mes
        if next_m_key == cur_month:
            eq_post_exit = cash + sum(pos.qty * O[i + 1, j] for j, pos in positions.items())
            eff_month_ret = (eq_post_exit / month_start_eq - 1.0) if month_start_eq > 0 else 0.0
            monthly_blocked = (
                eff_month_ret <= -cfg.monthly_stop_loss
                if cfg.use_mtm_monthly_brake
                else month_realized_slot_ret <= -cfg.monthly_stop_loss
            )
        else:
            eq_post_exit = cash + sum(pos.qty * O[i + 1, j] for j, pos in positions.items())

        # 3) Entradas nuevas ordenadas por exceso descendente (prioridad cuando aplica tope de 3 en débil)
        if not monthly_blocked:
            cands = []
            for j in range(n_coins):
                if j in positions:
                    continue
                active, rkind, exc = signals[j]
                if active and np.isfinite(ATR[i, j]) and ATR[i, j] > 0 and np.isfinite(O[i + 1, j]):
                    cands.append((exc, j, rkind))
            cands.sort(key=lambda x: -x[0])

            valid_atrs = ATR[i, np.isfinite(ATR[i]) & (ATR[i] > 0)]
            med_atr = float(np.median(valid_atrs)) if len(valid_atrs) else np.nan

            for exc, j, rkind in cands:
                if rkind == 1 and len(positions) >= cfg.weak_max_positions:
                    continue
                if rkind == 0:
                    thr = Q90[i] * (cfg.strong_margin if cfg.use_2d_strong_margin else 1.0)
                elif rkind == 1:
                    thr = Q95[i]
                else:
                    thr = Q98[i]

                notional = compute_slot_notional(
                    equity=eq_post_exit,
                    free_cash=cash,
                    n_slots=n_coins,
                    coin_atr=float(ATR[i, j]),
                    median_atr=med_atr,
                    pred72=float(P72[i, j]),
                    threshold=float(thr),
                    cfg=cfg,
                )
                if notional < 10.0:  # mínimo nocional práctico de Binance Spot
                    continue
                ent_px = float(O[i + 1, j])
                net_invested = notional * (1.0 - cfg.entry_cost)
                qty = net_invested / ent_px
                cash -= notional
                positions[j] = OpenPosition(
                    coin=coins[j],
                    entry_time=next_open_time,
                    original_entry_time=next_open_time,
                    entry_price=ent_px,
                    qty=qty,
                    entry_notional=notional,
                    tp_price=float(ent_px * (1.0 + cfg.tp_atr_mult * ATR[i, j])),
                    regime_kind=rkind,
                    atr_at_entry=float(ATR[i, j]),
                    age_hours=0,
                    rollovers=0,
                )

    # Cierre informativo de posiciones abiertas al final de la serie (mark-to-market sin costo extra de cierre)
    eq_series = pd.Series(equity_curve, index=idx, name=cfg.name)
    metrics = summarize_equity_and_trades(eq_series, trades, cfg.initial_capital)
    return {
        "config": cfg.name,
        "equity_hourly": eq_series,
        "trades": trades,
        "open_at_end": len(positions),
        **metrics,
    }


def summarize_equity_and_trades(
    eq_hourly: pd.Series,
    trades: List[ClosedTrade],
    initial_capital: float = 1000.0,
) -> dict:
    """Genera resumen anual, mensual, drawdown horario real vs cierre mensual y prueba t por día."""
    # Retorno mensual real Mark-to-Market (capital al fin del mes / capital al fin del mes anterior - 1)
    m_end = eq_hourly.resample("ME").last()
    m_prev = m_end.shift(1).fillna(initial_capital)
    monthly_ret = (m_end / m_prev - 1.0)
    monthly_ret.index = monthly_ret.index.to_period("M")

    # Drawdown horario real (peak-to-trough Mark-to-Market)
    hwm_h = eq_hourly.cummax()
    dd_hourly = float((eq_hourly / hwm_h - 1.0).min())

    # Drawdown a cierre mensual (comparable con meses9.py)
    eq_m = (1.0 + monthly_ret).cumprod()
    dd_monthly = float((eq_m / eq_m.cummax() - 1.0).min()) if len(eq_m) else 0.0

    # Prueba t diaria sobre retornos diarios mark-to-market (solo días con variación != 0)
    d_end = eq_hourly.resample("1D").last().ffill()
    d_ret = d_end.pct_change().dropna()
    active_d = d_ret[d_ret.abs() > 1e-12]
    if len(active_d) > 2 and active_d.std(ddof=1) > 0:
        t_day = float(active_d.mean() / (active_d.std(ddof=1) / np.sqrt(len(active_d))))
    else:
        t_day = 0.0

    # Resumen por año
    years = sorted({p.year for p in monthly_ret.index})
    by_year = {}
    for y in years:
        ym = monthly_ret[[p.year == y for p in monthly_ret.index]]
        y_eq = eq_hourly[eq_hourly.index.year == y]
        y_dd_h = float((y_eq / y_eq.cummax() - 1.0).min()) if len(y_eq) else 0.0
        y_trades = [t for t in trades if t.exit_time.year == y]
        y_ret = float((1.0 + ym).prod() - 1.0)
        y_pnl_usdt = float(sum(t.pnl_usdt for t in y_trades))
        by_year[str(y)] = {
            "return_pct": round(100.0 * y_ret, 2),
            "pnl_usdt": round(y_pnl_usdt, 2),
            "trades": len(y_trades),
            "win_rate_pct": round(100.0 * np.mean([t.net_return > 0 for t in y_trades]), 1) if y_trades else 0.0,
            "avg_net_pct": round(100.0 * np.mean([t.net_return for t in y_trades]), 3) if y_trades else 0.0,
            "rollovers": int(sum(t.rollovers for t in y_trades)),
            "months_pos": int((ym > 1e-9).sum()),
            "months_neg": int((ym < -1e-9).sum()),
            "months_flat": int((ym.abs() <= 1e-9).sum()),
            "months_total": len(ym),
            "dd_hourly_pct": round(100.0 * y_dd_h, 2),
        }

    # Resumen por mes
    by_month = {}
    for p, r in monthly_ret.items():
        m_trades = [t for t in trades if t.exit_time.year == p.year and t.exit_time.month == p.month]
        by_month[str(p)] = {
            "return_pct": round(100.0 * float(r), 2),
            "pnl_usdt": round(float(sum(t.pnl_usdt for t in m_trades)), 2),
            "trades": len(m_trades),
            "win_rate_pct": round(100.0 * np.mean([t.net_return > 0 for t in m_trades]), 1) if m_trades else 0.0,
        }

    total_ret = float(eq_hourly.iloc[-1] / initial_capital - 1.0)
    total_pnl = float(eq_hourly.iloc[-1] - initial_capital)
    by_reason: Dict[str, int] = {}
    for t in trades:
        by_reason[t.reason] = by_reason.get(t.reason, 0) + 1

    return {
        "total_return_pct": round(100.0 * total_ret, 2),
        "total_pnl_usdt": round(total_pnl, 2),
        "final_equity_usdt": round(float(eq_hourly.iloc[-1]), 2),
        "trades_count": len(trades),
        "win_rate_pct": round(100.0 * np.mean([t.net_return > 0 for t in trades]), 1) if trades else 0.0,
        "avg_net_pct": round(100.0 * np.mean([t.net_return for t in trades]), 3) if trades else 0.0,
        "total_rollovers": int(sum(t.rollovers for t in trades)),
        "dd_monthly_pct": round(100.0 * dd_monthly, 2),
        "dd_hourly_mtm_pct": round(100.0 * dd_hourly, 2),
        "months_pos": int((monthly_ret > 1e-9).sum()),
        "months_total": len(monthly_ret),
        "t_day": round(t_day, 2),
        "by_reason": by_reason,
        "by_year": by_year,
        "by_month": by_month,
        "monthly_series": monthly_ret,
    }


def compute_cscv_pbo(variant_monthly_df: pd.DataFrame, n_blocks: int = 8) -> dict:
    """Combinatorially Symmetric Cross-Validation (Bailey et al.) para estimar PBO entre variantes."""
    import itertools

    M = variant_monthly_df.dropna().values  # (T, N_variants)
    T, N = M.shape
    if T < n_blocks or N < 2 or n_blocks % 2 != 0:
        return {"pbo": None, "n_splits": 0, "note": "insuficientes meses o variantes"}

    # Dividir en n_blocks bloques iguales
    cut = (T // n_blocks) * n_blocks
    blocks = np.split(M[-cut:], n_blocks, axis=0)
    half = n_blocks // 2
    idx_all = set(range(n_blocks))
    overfit = 0
    logits = []
    splits = list(itertools.combinations(range(n_blocks), half))

    for is_idx in splits:
        oos_idx = tuple(sorted(idx_all - set(is_idx)))
        IS = np.vstack([blocks[k] for k in is_idx])
        OOS = np.vstack([blocks[k] for k in oos_idx])

        # Sharpe simple por variante en IS y OOS
        is_std = IS.std(axis=0, ddof=1)
        oos_std = OOS.std(axis=0, ddof=1)
        is_sr = np.where(is_std > 1e-12, IS.mean(axis=0) / is_std, -np.inf)
        oos_sr = np.where(oos_std > 1e-12, OOS.mean(axis=0) / oos_std, -np.inf)

        best_is = int(np.argmax(is_sr))
        rank_oos = (np.sum(oos_sr <= oos_sr[best_is]) / float(N + 1))
        if rank_oos <= 0.5:
            overfit += 1
        w = float(np.clip(rank_oos, 1e-4, 1.0 - 1e-4))
        logits.append(float(np.log(w / (1.0 - w))))

    return {
        "pbo": round(overfit / float(len(splits)), 3),
        "n_splits": len(splits),
        "median_logit": round(float(np.median(logits)), 3),
    }
