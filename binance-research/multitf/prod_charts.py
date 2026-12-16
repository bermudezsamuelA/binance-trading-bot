"""Generador de gráficos de calidad editorial para doc/resumen-ilustrado.md (2d+3e+11b Producción).

Reutiliza las predicciones en caché (`output/cache_prod/`) y las velas reales de `1m` (`2020-08` a `2026-12-13`)
junto con `output/prod_eval_resumen.json` para producir 7 ilustraciones de alta resolución en `doc/img/prod-*.png`.

Uso:
    python prod_charts.py
"""
import json
import os
import sys

import matplotlib
matplotlib.use("Agg")
import matplotlib.patches as patches
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd
from matplotlib.colors import LinearSegmentedColormap
from matplotlib.ticker import FuncFormatter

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
)
from prod_portfolio import (
    ENTRY_COST_MAKER_FIRST,
    EXIT_COST_MARKET,
    EXIT_COST_TP_LIMIT,
    StrategyConfig,
    legacy_7e_config,
    legacy_2d3e11b_config,
    simulate_hourly_portfolio,
)

IMG_DIR = os.path.join(os.path.dirname(os.path.dirname(HERE)), "doc", "img")

# Paleta editorial moderna (alto contraste, limpia, legible en modo claro y oscuro)
BG = "#ffffff"
PANEL = "#f8fafc"
BORDER = "#e2e8f0"
INK = "#0f172a"
INK2 = "#334155"
MUTED = "#64748b"
GRID = "#e2e8f0"

NAVY = "#1e3a8a"
BLUE = "#2563eb"
CYAN = "#0891b2"
TEAL = "#0d9488"
GREEN = "#16a34a"
AMBER = "#d97706"
ORANGE = "#ea580c"
ROSE = "#e11d48"
VIOLET = "#7c3aed"
SLATE = "#94a3b8"

MESES = ["Ene", "Feb", "Mar", "Abr", "May", "Jun", "Jul", "Ago", "Sep", "Oct", "Nov", "Dic"]

plt.rcParams.update({
    "font.family": "DejaVu Sans",
    "font.size": 10,
    "axes.edgecolor": BORDER,
    "axes.linewidth": 0.9,
    "axes.labelcolor": INK2,
    "xtick.color": MUTED,
    "ytick.color": MUTED,
    "text.color": INK,
    "figure.facecolor": BG,
    "axes.facecolor": BG,
    "savefig.facecolor": BG,
    "axes.spines.top": False,
    "axes.spines.right": False,
    "axes.titleweight": "bold",
    "axes.titlesize": 12,
    "axes.titlelocation": "left",
})


def fmt_pct(v, dec=1):
    return f"{v:+.{dec}f}%".replace("-", "−")


def _box(ax, x, y, w, h, title, body, fc, ec, title_color=None, fontsize_t=9.5, fontsize_b=8.0):
    rect = patches.FancyBboxPatch(
        (x, y), w, h,
        boxstyle="round,pad=0.012,rounding_size=0.018",
        linewidth=1.5, edgecolor=ec, facecolor=fc, zorder=3,
    )
    ax.add_patch(rect)
    ax.text(
        x + w / 2, y + h * 0.72, title,
        ha="center", va="center", fontweight="bold",
        fontsize=fontsize_t, color=title_color or ec, zorder=4,
    )
    ax.text(
        x + w / 2, y + h * 0.30, body,
        ha="center", va="center", fontsize=fontsize_b, color=INK2, zorder=4, linespacing=1.25,
    )


def _arrow(ax, x1, y1, x2, y2, color=INK2, label=None, lx=None, ly=None, rad=0.0):
    ax.annotate(
        "", xy=(x2, y2), xytext=(x1, y1),
        arrowprops=dict(arrowstyle="-|>,head_length=0.55,head_width=0.32", color=color, lw=1.6,
                        connectionstyle=f"arc3,rad={rad}"),
        zorder=5,
    )
    if label:
        ax.text(lx if lx is not None else (x1 + x2) / 2,
                ly if ly is not None else (y1 + y2) / 2,
                label, ha="center", va="center", fontsize=7.8,
                color=color, fontweight="bold",
                bbox=dict(boxstyle="round,pad=0.18", fc=BG, ec="none", alpha=0.9), zorder=6)


def chart_1_arquitectura():
    """Diagrama vectorial de arquitectura sincronizada 1m -> 1h -> 1D (Python Brain + Node Hands)."""
    fig, ax = plt.subplots(figsize=(13.5, 6.8))
    ax.set_xlim(0, 1)
    ax.set_ylim(0, 1)
    ax.axis("off")

    # Cabecera
    ax.text(0.01, 0.96, "Arquitectura productiva MULTITF_LIVE (2d+3e+11b)", fontsize=15, fontweight="bold", color=INK)
    ax.text(0.01, 0.915, "Paridad 1:1 entre simulador horario y ejecución real · 6 monedas sincronizadas (BTC, ETH, BNB, XRP, SOL, DOGE)",
            fontsize=9.8, color=MUTED)

    # Fondos de capas
    layers = [
        (0.01, 0.50, 0.98, 0.38, "#eff6ff", "#bfdbfe", "CEREBRO PYTHON  (server.py · live_engine.py · prod_portfolio.py · prod_model.py)"),
        (0.01, 0.04, 0.98, 0.39, "#f0fdf4", "#bbf7d0", "MANOS NODE / TYPESCRIPT  (ws-client.ts · rest-client.ts · bnb-fees.ts)"),
    ]
    for lx, ly, lw, lh, fc, ec, label in layers:
        p = patches.FancyBboxPatch((lx, ly), lw, lh, boxstyle="round,pad=0.008,rounding_size=0.015",
                                   lw=1.3, ec=ec, fc=fc, zorder=1)
        ax.add_patch(p)
        ax.text(lx + 0.015, ly + lh - 0.032, label, fontsize=9.0, fontweight="bold", color=INK2, zorder=2)

    # Bloques capa Python (y ~ 0.56 .. 0.78)
    _box(ax, 0.03, 0.56, 0.19, 0.23, "1. Agregador 1m → 1h",
         "MinuteBarAggregator\n• Cierre exacto :59 UTC\n• rv1h (log-ret 1m)\n• c44 → r15m exacto",
         BG, BLUE)
    _box(ax, 0.26, 0.56, 0.21, 0.23, "2. Barrera 6 Monedas",
         "Sincronización atómica\n• Espera las 6 velas 1h\n• 23 variables + rank7d\n• disp7 y BTC SMA200/EMA50",
         BG, CYAN)
    _box(ax, 0.51, 0.56, 0.21, 0.23, "3. Ensamble LightGBM",
         "Paquete mensual SHA-256\n• 5 semillas y72 + 3 y24\n• Cuantiles q90 / q95 / q98\n• Reentreno día 1 (80/20)",
         BG, VIOLET)
    _box(ax, 0.76, 0.56, 0.21, 0.23, "4. Reglas 2d+3e+11b",
         "Decisión de cartera\n• Régimen BTC + 2d/3e/11b\n• FOMC/NFP + Freno -3%\n• Shadow CSV + CUSUM",
         BG, NAVY)

    _arrow(ax, 0.22, 0.675, 0.26, 0.675, BLUE)
    _arrow(ax, 0.47, 0.675, 0.51, 0.675, CYAN)
    _arrow(ax, 0.72, 0.675, 0.76, 0.675, VIOLET)

    # Bloques capa Node (y ~ 0.10 .. 0.32)
    _box(ax, 0.03, 0.10, 0.21, 0.23, "Binance WebSocket 1m",
         "Combined Stream 6 pares\n• Solo velas cerradas (k.x)\n• Reconexión automática\n• Reconciliación al arrancar",
         BG, TEAL)
    _box(ax, 0.28, 0.10, 0.22, 0.23, "Compra Maker-First",
         "placeMakerFirstBuy()\n• LIMIT_MAKER al best bid\n• Ventana 25 s / escape 0,05 %\n• Fusión parcial + fallback",
         BG, GREEN)
    _box(ax, 0.54, 0.10, 0.21, 0.23, "TP LIMIT & Rollover 72h",
         "Orden viva en libro\n• TP +12 ATR (0 % slip)\n• ROLLOVER sin vender\n• Cancel + sell si 7e/72h",
         BG, AMBER)
    _box(ax, 0.79, 0.10, 0.18, 0.23, "Control & Ledger",
         "Auditoría en tiempo real\n• orders/trades.csv\n• BnbFeeMonitor (-25%)\n• Alertas Telegram",
         BG, ORANGE)

    # Flechas inter-capas (ZMQ, sin cruces)
    _arrow(ax, 0.125, 0.33, 0.125, 0.56, TEAL, label="ZMQ: multitf_kline_1m", lx=0.125, ly=0.455)
    _arrow(ax, 0.79, 0.56, 0.41, 0.33, NAVY, label="ZMQ: BUY / ROLLOVER / PROTECTIVE_EXIT / TIME_EXIT", lx=0.52, ly=0.455)
    _arrow(ax, 0.50, 0.215, 0.54, 0.215, GREEN)
    _arrow(ax, 0.75, 0.215, 0.79, 0.215, AMBER)
    _arrow(ax, 0.69, 0.33, 0.90, 0.56, AMBER, label="ZMQ: multitf_tp_filled", lx=0.86, ly=0.455)

    fig.tight_layout()
    fig.savefig(os.path.join(IMG_DIR, "prod-arquitectura.png"), dpi=180, bbox_inches="tight")
    plt.close(fig)


def chart_2_ensamble_umbrales(P_main, p72_bag, l72_bag, p72_leg, l72_leg):
    """Distribución de cola y estabilización multi-semilla del umbral 1.05 * q90."""
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13.2, 4.9), gridspec_kw={"width_ratios": [1.15, 1.0]})

    # Panel izquierdo: Retorno real medio de 72 h por decil de predicción (2023-2026 OOS)
    rows = []
    for s in COINS_MAIN:
        df = pd.DataFrame({"p": p72_bag[s], "y": P_main[s]["y72"], "q90": l72_bag[0.9]}).dropna()
        df = df[df.index >= "2023-01-01"]
        rows.append(df)
    all_df = pd.concat(rows)
    all_df["decil"] = pd.qcut(all_df["p"], 10, labels=[f"D{i}" for i in range(1, 11)])
    dec_mean = 100.0 * all_df.groupby("decil", observed=True)["y"].mean()
    tail_105 = 100.0 * all_df.loc[all_df["p"] > 1.05 * all_df["q90"], "y"].mean()
    n_tail = int((all_df["p"] > 1.05 * all_df["q90"]).sum())

    labels = list(dec_mean.index) + ["Cola\n>1.05·q90"]
    vals = list(dec_mean.values) + [tail_105]
    colors = [SLATE] * 9 + [CYAN, BLUE]
    x = np.arange(len(labels))
    bars = ax1.bar(x, vals, width=0.68, color=colors, edgecolor="none", zorder=3)
    ax1.axhline(0.155, color=ROSE, lw=1.4, ls="--", zorder=4, label="Costo ida y vuelta Maker-First (0,155 %)")
    ax1.axhline(0, color=MUTED, lw=0.8)
    for xi, vi in zip(x, vals):
        ax1.text(xi, vi + (0.04 if vi >= 0 else -0.05), f"{vi:+.2f}%",
                 ha="center", va="bottom" if vi >= 0 else "top",
                 fontsize=8.2, fontweight="bold" if xi >= 9 else "normal",
                 color=BLUE if xi == 10 else INK2)
    ax1.set_xticks(x, labels, fontsize=8.5)
    ax1.set_ylabel("Retorno real medio a 72 h (%)")
    ax1.set_title("A. Por qué el margen vive en la cola superior (OOS 2023–2026)")
    ax1.yaxis.grid(True, color=GRID, lw=0.8)
    ax1.set_axisbelow(True)
    ax1.set_ylim(min(vals) - 0.35, max(vals) + 0.45)
    ax1.legend(frameon=False, loc="upper left", fontsize=8.8)
    ax1.text(0.98, 0.92, f"n = {n_tail:,} horas en cola >1.05·q90", transform=ax1.transAxes,
             ha="right", fontsize=8.3, color=MUTED)

    # Panel derecho: Estabilización mensual del umbral 1.05 * q90 (1 semilla vs 5 semillas)
    m_bag = (100.0 * 1.05 * l72_bag[0.9].loc["2023-01-01":].resample("MS").first()).dropna()
    m_leg = (100.0 * 1.05 * l72_leg[0.9].loc["2023-01-01":].resample("MS").first()).dropna()
    ax2.plot(m_leg.index, m_leg.values, color=ORANGE, lw=1.6, alpha=0.75, ls="--",
             label=f"1 semilla (legado) · σ mensual = {m_leg.diff().abs().mean():.3f}%")
    ax2.plot(m_bag.index, m_bag.values, color=BLUE, lw=2.3,
             label=f"5 semillas (bagged_8020) · σ mensual = {m_bag.diff().abs().mean():.3f}%")
    ax2.fill_between(m_bag.index, m_bag.values, m_leg.values, color=BLUE, alpha=0.10)
    ax2.set_ylabel("Umbral de entrada fuerte 1,05 × q90 (%)")
    ax2.set_title("B. Estabilización del corte 2d mediante bagging multi-semilla")
    ax2.yaxis.grid(True, color=GRID, lw=0.8)
    ax2.set_xticks(pd.to_datetime(["2023-01-01", "2024-01-01", "2025-01-01", "2026-01-01", "2026-12-01"]),
                   ["2023", "2024", "2025", "2026", "Dic 26"])
    ax2.legend(frameon=False, loc="upper right", fontsize=8.6)

    fig.tight_layout(w_pad=2.4)
    fig.savefig(os.path.join(IMG_DIR, "prod-ensamble-umbrales.png"), dpi=180, bbox_inches="tight")
    plt.close(fig)


def chart_3_regimen_filtros(P_main):
    """Anatomía real del régimen de BTC (SMA200/EMA50) y filtro de dispersión 11b (2023–2026)."""
    btc = P_main["BTC"].loc["2023-01-01":].copy()
    d = btc.resample("1D").last().dropna(subset=["c", "dsma200", "dema50"])
    strong = d["btc_reg"] > 0
    weak = (~strong) & (d["dc"] > d["dema50"]) & (d["dema50"] > d["dema50_5"])

    r7_all = pd.DataFrame({s: P_main[s]["r7d"] for s in COINS_MAIN}).loc["2023-01-01":]
    disp7 = 100.0 * r7_all.std(axis=1, ddof=1).resample("1D").mean()
    btc_ext = (100.0 * btc["btc_reg"]).resample("1D").last()
    blocked_11b = (disp7 < 2.5) & (btc_ext > 10.0)

    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(13.2, 6.4), sharex=True, gridspec_kw={"height_ratios": [2.2, 1.0]})

    # Sombreado de regímenes
    dates = d.index
    y_min, y_max = d["c"].min() * 0.85, d["c"].max() * 1.15
    ax1.fill_between(dates, y_min, y_max, where=strong.values, color="#dcfce7", alpha=0.55, label="Régimen Fuerte (BTC > SMA200)")
    ax1.fill_between(dates, y_min, y_max, where=weak.values, color="#fef3c7", alpha=0.65, label="Régimen Débil (tope 3 pos.)")
    ax1.fill_between(dates, y_min, y_max, where=(~strong & ~weak).values, color="#fee2e2", alpha=0.45, label="Fuera de Régimen (solo >q98)")

    ax1.plot(dates, d["c"], color=INK, lw=1.7, label="BTC cierre diario", zorder=4)
    ax1.plot(dates, d["dsma200"], color=NAVY, lw=1.8, ls="--", label="SMA 200 diaria", zorder=5)
    ax1.plot(dates, d["dema50"], color=AMBER, lw=1.3, alpha=0.9, label="EMA 50 diaria", zorder=5)
    ax1.set_yscale("log")
    ax1.set_ylim(y_min, y_max)
    ax1.set_yticks([20000, 30000, 50000, 80000, 120000])
    ax1.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"${v:,.0f}"))
    ax1.minorticks_off()
    ax1.set_ylabel("Precio BTC (USDT, log)")
    ax1.set_title("A. Régimen diario de BTC: cuándo opera agresivo, cuándo reduce a 3 slots y cuándo se resguarda en USDT")
    ax1.legend(frameon=True, facecolor=BG, edgecolor=BORDER, loc="upper left", ncol=3, fontsize=8.3)
    ax1.yaxis.grid(True, color=GRID, lw=0.7)

    # Panel inferior: Dispersión transversal 7d (regla 11b)
    ax2.plot(disp7.index, disp7.values, color=BLUE, lw=1.2, label="Dispersión transversal σ₇d de las 6 monedas (%)")
    ax2.axhline(2.5, color=ROSE, lw=1.3, ls="--", label="Umbral 11b (σ₇d < 2,5 % con BTC > +10 % sobre SMA200)")
    ax2.fill_between(disp7.index, 0, disp7.values, where=blocked_11b.reindex(disp7.index).fillna(False).values,
                     color=ROSE, alpha=0.35, label="Zona bloqueada por 11b (subida extendida sin liderazgo)")
    ax2.set_ylim(0, min(22, disp7.quantile(0.99) * 1.15))
    ax2.set_ylabel("σ₇d (%)")
    ax2.set_title("B. Filtro 11b: bloqueo en mercados extendidos donde las 6 monedas se mueven igual")
    ax2.yaxis.grid(True, color=GRID, lw=0.7)
    ax2.legend(frameon=True, facecolor=BG, edgecolor=BORDER, loc="upper right", ncol=2, fontsize=8.2)
    ax2.set_xticks(pd.to_datetime(["2023-01-01", "2024-01-01", "2025-01-01", "2026-01-01", "2026-12-13"]),
                   ["Ene 2023", "Ene 2024", "Ene 2025", "Ene 2026", "13 Dic 2026"])

    fig.tight_layout()
    fig.savefig(os.path.join(IMG_DIR, "prod-regimen-filtros.png"), dpi=180, bbox_inches="tight")
    plt.close(fig)


def chart_4_ejecucion_costos(sim_win):
    """Comparativa de fricción Maker-First / Rollover + distribución real de retornos por tipo de salida."""
    trades = sim_win["trades"]
    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13.2, 4.9), gridspec_kw={"width_ratios": [1.0, 1.2]})

    # Panel A: Costo de ida y vuelta por modalidad de ejecución
    modes = ["Market sin BNB\n(estándar)", "Market con BNB\n(legado meses9)", "Maker-First +\nMarket exit (72h)",
             "Maker-First +\nTP LIMIT nativo", "Rollover 72h\n(in-place)"]
    costs = [0.240, 0.190, 0.175, 0.155, 0.000]
    cols = [SLATE, ORANGE, CYAN, BLUE, GREEN]
    y = np.arange(len(modes))[::-1]
    ax1.barh(y, costs, height=0.58, color=cols, zorder=3)
    for yi, ci in zip(y, costs):
        tag = f"{ci:.3f}%" if ci > 0 else "0,000%  (99 rollovers)"
        ax1.text(ci + 0.006, yi, tag, va="center", ha="left", fontsize=9.0,
                 fontweight="bold" if ci in (0.155, 0.0) else "normal", color=INK)
    ax1.set_yticks(y, modes, fontsize=8.8)
    ax1.set_xlim(0, 0.31)
    ax1.set_xlabel("Fricción ida y vuelta por operación (% del nocional)")
    ax1.set_title("A. Compresión de costos: BNB + Maker-First + Rollover")
    ax1.xaxis.grid(True, color=GRID, lw=0.8)
    ax1.set_axisbelow(True)

    # Panel B: Distribución de retornos netos por tipo de salida (368 trades reales)
    by_r = {"TP_LIMIT": [], "TIME_EXIT": [], "PROTECTIVE_EXIT": []}
    for t in trades:
        if t.reason in by_r:
            by_r[t.reason].append(100.0 * t.net_return)

    bins = np.linspace(-12, 26, 39)
    ax2.hist(by_r["TIME_EXIT"], bins=bins, color=BLUE, alpha=0.55,
             label=f"TIME_EXIT 72h (n={len(by_r['TIME_EXIT'])}, μ={np.mean(by_r['TIME_EXIT']):+.2f}%)")
    ax2.hist(by_r["TP_LIMIT"], bins=bins, color=GREEN, alpha=0.78,
             label=f"TP_LIMIT +12 ATR (n={len(by_r['TP_LIMIT'])}, μ={np.mean(by_r['TP_LIMIT']):+.2f}%)")
    ax2.hist(by_r["PROTECTIVE_EXIT"], bins=bins, color=ROSE, alpha=0.78,
             label=f"PROTECTIVE_EXIT 7e (n={len(by_r['PROTECTIVE_EXIT'])}, μ={np.mean(by_r['PROTECTIVE_EXIT']):+.2f}%)")
    ax2.axvline(0, color=INK, lw=1.0, ls=":")
    avg_all = float(np.mean([100.0 * t.net_return for t in trades]))
    ax2.axvline(avg_all, color=NAVY, lw=1.8, ls="--", label=f"Media global neta = {avg_all:+.2f}% (WR {sim_win['win_rate_pct']:.1f}%)")
    ax2.set_xlabel("Retorno neto por operación (%)")
    ax2.set_ylabel("Número de operaciones")
    ax2.set_title("B. Asimetría positiva de salidas (368 ops reales, 2023–2026)")
    ax2.yaxis.grid(True, color=GRID, lw=0.8)
    ax2.set_axisbelow(True)
    ax2.legend(frameon=True, facecolor=BG, edgecolor=BORDER, loc="upper right", fontsize=8.3)

    fig.tight_layout(w_pad=2.2)
    fig.savefig(os.path.join(IMG_DIR, "prod-ejecucion-costos.png"), dpi=180, bbox_inches="tight")
    plt.close(fig)


def chart_5_capital_drawdown(sim_win, sim_leg, sim_7e, sim_res, btc_hourly):
    """Curva horaria real Mark-to-Market ($1,000 -> $4,911) y drawdown horario real vs BTC."""
    # Reescalar a diaria para suavidad visual manteniendo los mínimos horarios exactos
    s_win = sim_win["equity_hourly"]
    s_leg = sim_leg["equity_hourly"]
    s_7e = sim_7e["equity_hourly"]
    s_res = sim_res["equity_hourly"].reindex(s_win.index, method="ffill")
    s_btc = 1000.0 * (btc_hourly.reindex(s_win.index, method="ffill") / btc_hourly.loc[s_win.index[0]])

    fig, (ax1, ax2) = plt.subplots(2, 1, figsize=(13.2, 7.2), sharex=True, gridspec_kw={"height_ratios": [1.85, 1.0]})

    series = [
        ("win", s_win, BLUE, 2.4, f"2d+3e+11b Producción (main6)  →  ${s_win.iloc[-1]:,.0f} ({fmt_pct(100*(s_win.iloc[-1]/1000-1))})"),
        ("leg", s_leg, ORANGE, 1.6, f"2d+3e+11b Legado (main6)       →  ${s_leg.iloc[-1]:,.0f} ({fmt_pct(100*(s_leg.iloc[-1]/1000-1))})"),
        ("e7",  s_7e,  SLATE, 1.3,  f"7e Legado base (main6)         →  ${s_7e.iloc[-1]:,.0f} ({fmt_pct(100*(s_7e.iloc[-1]/1000-1))})"),
        ("res", s_res, VIOLET, 2.0, f"2d+3e+11b Producción (reserve6) →  ${s_res.iloc[-1]:,.0f} ({fmt_pct(100*(s_res.iloc[-1]/1000-1))})"),
        ("btc", s_btc, TEAL, 1.6,   f"Comprar y mantener BTC         →  ${s_btc.iloc[-1]:,.0f} ({fmt_pct(100*(s_btc.iloc[-1]/1000-1))})"),
    ]
    for k, s, col, lw, lbl in series:
        d = s.resample("1D").last()
        ax1.plot(d.index, d.values, color=col, lw=lw, label=lbl, zorder=5 if k == "win" else 3)
        ax1.scatter([d.index[-1]], [d.iloc[-1]], color=col, s=26, zorder=6)

    ax1.set_yscale("log")
    ax1.set_yticks([1000, 1500, 2000, 3000, 4000, 5000, 7000])
    ax1.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f"${v:,.0f}"))
    ax1.minorticks_off()
    ax1.set_ylabel("Capital Mark-to-Market (USDT, log)")
    ax1.set_title("A. Evolución de $1,000 USDT reales (2023-01-01 al 2026-12-13, después de costos)")
    ax1.yaxis.grid(True, color=GRID, lw=0.8)
    ax1.legend(frameon=True, facecolor=BG, edgecolor=BORDER, loc="upper left", fontsize=8.8)

    # Panel B: Drawdown horario REAL (peak-to-trough)
    for k, s, col, lw, name in [
        ("btc", s_btc, TEAL, 1.5, "BTC Buy & Hold"),
        ("res", s_res, VIOLET, 1.5, "2d+3e+11b Prod (reserve6)"),
        ("win", s_win, BLUE, 2.1, "2d+3e+11b Prod (main6)"),
    ]:
        dd_h = 100.0 * (s / s.cummax() - 1.0)
        dd_d = dd_h.resample("1D").min()
        ax2.plot(dd_d.index, dd_d.values, color=col, lw=lw,
                 label=f"{name} · peor DD horario = {fmt_pct(dd_h.min())}")
        if k == "win":
            ax2.fill_between(dd_d.index, dd_d.values, 0, color=BLUE, alpha=0.14)

    ax2.axhline(0, color=MUTED, lw=0.8)
    ax2.set_ylabel("Drawdown horario MTM (%)")
    ax2.set_title("B. Caída real intradiaria desde máximos (Mark-to-Market hora a hora)")
    ax2.yaxis.grid(True, color=GRID, lw=0.8)
    ax2.legend(frameon=True, facecolor=BG, edgecolor=BORDER, loc="lower left", fontsize=8.7)
    ax2.set_xticks(pd.to_datetime(["2023-01-01", "2024-01-01", "2025-01-01", "2026-01-01", "2026-12-13"]),
                   ["Ene 2023", "Ene 2024", "Ene 2025", "Ene 2026", "13 Dic 2026"])

    fig.tight_layout()
    fig.savefig(os.path.join(IMG_DIR, "prod-capital-drawdown.png"), dpi=180, bbox_inches="tight")
    plt.close(fig)


def chart_6_mapa_mensual(resumen, btc_hourly):
    """Mapa de calor 48 meses (2023-01 a 2026-12-13) + barras comparativas anuales."""
    win = resumen["main6"]["variants"]["2d3e11b_bag5_mf"]
    leg = resumen["main6"]["variants"]["2d3e11b_legacy"]
    res6 = resumen["reserve6"]["variants"]["2d3e11b_bag5_mf"]

    # Matriz 4 x 12 + columna Año
    years = ["2023", "2024", "2025", "2026"]
    mat = np.full((4, 12), np.nan)
    for yi, yr in enumerate(years):
        for m in range(1, 13):
            key = f"{yr}-{m:02d}"
            if key in win["by_month"]:
                mat[yi, m - 1] = win["by_month"][key]["return_pct"]
    yr_totals = [win["by_year"][y]["return_pct"] for y in years]

    fig = plt.figure(figsize=(13.4, 7.0))
    gs = fig.add_gridspec(2, 2, height_ratios=[1.15, 1.0], width_ratios=[12, 1.5], wspace=0.05, hspace=0.38)
    ax_hm = fig.add_subplot(gs[0, 0])
    ax_yr = fig.add_subplot(gs[0, 1])
    ax_bar = fig.add_subplot(gs[1, :])

    cmap = LinearSegmentedColormap.from_list("div_prod", ["#dc2626", "#f8fafc", "#16a34a"])
    ax_hm.imshow(mat, cmap=cmap, vmin=-15, vmax=15, aspect="auto")
    for i in range(4):
        for j in range(12):
            v = mat[i, j]
            if not np.isnan(v):
                txt = "0,0" if abs(v) < 0.005 else f"{v:+.1f}".replace("-", "−")
                ax_hm.text(j, i, txt, ha="center", va="center", fontsize=9.0,
                           fontweight="bold" if abs(v) >= 5 else "normal",
                           color="#ffffff" if abs(v) > 9.5 else INK)
    ax_hm.set_xticks(range(12), MESES, color=INK2)
    ax_hm.set_yticks(range(4), years, color=INK, fontweight="bold")
    ax_hm.set_xticks(np.arange(-0.5, 12), minor=True)
    ax_hm.set_yticks(np.arange(-0.5, 4), minor=True)
    ax_hm.grid(which="minor", color=BG, lw=2.2)
    ax_hm.tick_params(which="both", length=0)
    for sp in ax_hm.spines.values():
        sp.set_visible(False)
    ax_hm.set_title("A. Mapa mensual de 2d+3e+11b Producción (main6, % MTM · 2023-01 a 2026-12-13)")

    # Columna lateral de totales anuales
    ax_yr.imshow(np.array(yr_totals)[:, None], cmap=LinearSegmentedColormap.from_list("yr", ["#dbeafe", "#1d4ed8"]),
                 vmin=0, vmax=120, aspect="auto")
    for i, tv in enumerate(yr_totals):
        ax_yr.text(0, i, fmt_pct(tv), ha="center", va="center", fontsize=9.5, fontweight="bold",
                   color="#ffffff" if tv > 50 else NAVY)
    ax_yr.set_xticks([0], ["Año"], color=INK, fontweight="bold")
    ax_yr.set_yticks([])
    ax_yr.set_yticks(np.arange(-0.5, 4), minor=True)
    ax_yr.grid(which="minor", color=BG, lw=2.2)
    ax_yr.tick_params(which="both", length=0)
    for sp in ax_yr.spines.values():
        sp.set_visible(False)

    # Panel B: Comparativa anual agrupada (Prod main6, Legado main6, Prod reserve6, BTC)
    btc_y = {}
    for y in years:
        sub = btc_hourly[btc_hourly.index.year == int(y)]
        prev = btc_hourly[btc_hourly.index.year < int(y)]
        p0 = prev.iloc[-1] if len(prev) else sub.iloc[0]
        btc_y[y] = 100.0 * (sub.iloc[-1] / p0 - 1.0)

    x = np.arange(len(years))
    w = 0.20
    bars_cfg = [
        (-1.5 * w, [win["by_year"][y]["return_pct"] for y in years], BLUE, "2d+3e+11b Prod (main6)"),
        (-0.5 * w, [leg["by_year"][y]["return_pct"] for y in years], ORANGE, "2d+3e+11b Legado (main6)"),
        (0.5 * w,  [res6["by_year"][y]["return_pct"] for y in years], VIOLET, "2d+3e+11b Prod (reserve6)"),
        (1.5 * w,  [btc_y[y] for y in years], TEAL, "Comprar y mantener BTC"),
    ]
    for dx, vals, col, lbl in bars_cfg:
        ax_bar.bar(x + dx, vals, width=w * 0.92, color=col, label=lbl, zorder=3)
        for xi, vi in zip(x, vals):
            ax_bar.text(xi + dx, vi + (2.5 if vi >= 0 else -3.5), f"{vi:+.0f}%".replace("-", "−"),
                        ha="center", va="bottom" if vi >= 0 else "top", fontsize=7.8,
                        fontweight="bold" if col == BLUE else "normal", color=INK2)
    ax_bar.axhline(0, color=MUTED, lw=0.9)
    ax_bar.set_xticks(x, ["2023", "2024", "2025", "2026 (hasta 13 dic)"], fontsize=9.5, fontweight="bold")
    ax_bar.set_ylabel("Retorno anual (%)")
    ax_bar.set_ylim(min(min(btc_y.values()) - 22, -62), max(172, max(leg["by_year"][y]["return_pct"] for y in years) + 25))
    ax_bar.yaxis.grid(True, color=GRID, lw=0.8)
    ax_bar.set_axisbelow(True)
    ax_bar.legend(frameon=False, loc="upper right", ncol=2, fontsize=8.8)
    ax_bar.set_title("B. Consistencia anual: 4 de 4 años positivos tanto en main6 como en las 6 monedas vírgenes (reserve6)")

    fig.savefig(os.path.join(IMG_DIR, "prod-mapa-mensual.png"), dpi=180, bbox_inches="tight")
    plt.close(fig)


def chart_7_ablacion_robustez(resumen):
    """Ablación completa de las 8 variantes en main6 y reserve6 + frontera riesgo-retorno."""
    order = [
        ("2d3e11b_bag5_mf",   "2d+3e+11b + Bag5 + MakerFirst ★"),
        ("2d3e11b_legacy",    "2d+3e+11b Legado (1 sem, 0,19%)"),
        ("7e_legacy",         "7e Base Legado (Etapa 8)"),
        ("2d3e11b_bag5_mtm",  "2d+3e+11b + Bag5 + MF + MTM -3%"),
        ("2d3e11b_prod",      "2d+3e+11b + Bag5 + MF + MTM + VolSz"),
        ("2d3e11b_prod_19",   "Control sin ventaja Maker (0,19%)"),
        ("7e_prod",           "7e + Bag5 + MF + MTM + VolSz"),
        ("2d3e11b_oof_refit", "Ablación: OOF-Refit + decaimiento"),
    ]

    fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(13.5, 5.4), gridspec_kw={"width_ratios": [1.35, 1.0]})

    y = np.arange(len(order))[::-1]
    h = 0.36
    m_vals = [resumen["main6"]["variants"][k]["total_return_pct"] for k, _ in order]
    r_vals = [resumen["reserve6"]["variants"][k]["total_return_pct"] for k, _ in order]
    m_ts = [resumen["main6"]["variants"][k]["t_day"] for k, _ in order]
    r_ts = [resumen["reserve6"]["variants"][k]["t_day"] for k, _ in order]

    ax1.barh(y + h / 2, m_vals, height=h, color=[BLUE if i == 0 else "#60a5fa" for i in range(len(order))],
             label="main6 (BTC, ETH, BNB, XRP, SOL, DOGE)", zorder=3)
    ax1.barh(y - h / 2, r_vals, height=h, color=[VIOLET if i == 0 else "#c4b5fd" for i in range(len(order))],
             label="reserve6 (6 monedas vírgenes: ADA..DOT)", zorder=3)

    for yi, mv, rv, mt, rt in zip(y, m_vals, r_vals, m_ts, r_ts):
        ax1.text(mv + 5, yi + h / 2, f"+{mv:.1f}% (t={mt:.2f})", va="center", ha="left",
                 fontsize=8.0, fontweight="bold" if yi == len(order) - 1 else "normal", color=INK)
        ax1.text(rv + 5, yi - h / 2, f"+{rv:.1f}% (t={rt:.2f})", va="center", ha="left",
                 fontsize=7.8, fontweight="bold" if yi == len(order) - 1 else "normal", color=VIOLET)

    ax1.set_yticks(y, [lbl for _, lbl in order], fontsize=8.6)
    ax1.set_xlim(0, 515)
    ax1.set_xlabel("Retorno compuesto total 2023–2026 (%)")
    ax1.set_title("A. Ablación en main6 y validación fuera de universo (reserve6)")
    ax1.xaxis.grid(True, color=GRID, lw=0.8)
    ax1.set_axisbelow(True)
    ax1.legend(frameon=False, loc="lower right", fontsize=8.4)

    # Panel B: Frontera Riesgo-Retorno (DD mensual vs Retorno Total en main6)
    for i, (k, lbl) in enumerate(order):
        v = resumen["main6"]["variants"][k]
        dd_abs = abs(v["dd_monthly_pct"])
        ret = v["total_return_pct"]
        td = v["t_day"]
        col = BLUE if i == 0 else (ROSE if k == "2d3e11b_oof_refit" else (AMBER if k == "2d3e11b_prod" else SLATE))
        ax2.scatter(dd_abs, ret, s=max(70, td * 55), color=col, alpha=0.88, edgecolors=INK, lw=0.8, zorder=4)
        short = {
            "2d3e11b_bag5_mf": "Bag5+MF ★",
            "2d3e11b_legacy": "Legado",
            "7e_legacy": "7e Base",
            "2d3e11b_bag5_mtm": "Bag5+MTM",
            "2d3e11b_prod": "Prod+VolSz",
            "2d3e11b_prod_19": "Control 0,19%",
            "7e_prod": "7e Prod",
            "2d3e11b_oof_refit": "OOF-Refit",
        }[k]
        off = {
            "2d3e11b_bag5_mf": (8, 5),
            "2d3e11b_legacy": (-42, -16),
            "7e_legacy": (-38, 8),
            "2d3e11b_bag5_mtm": (8, -4),
            "2d3e11b_prod": (8, 8),
            "2d3e11b_prod_19": (8, -14),
            "7e_prod": (8, -8),
            "2d3e11b_oof_refit": (-48, 10),
        }[k]
        ax2.annotate(short, (dd_abs, ret), xytext=off, textcoords="offset points",
                     fontsize=8.3, fontweight="bold" if i == 0 else "normal", color=col if i == 0 else INK2)

    ax2.set_xlabel("Drawdown máximo mensual |DD_m| (%) — menor es mejor → izquierda")
    ax2.set_ylabel("Retorno total 2023–2026 en main6 (%)")
    ax2.set_title("B. Eficiencia riesgo-retorno y PBO (CSCV)")
    ax2.set_xlim(4.4, 10.8)
    ax2.set_ylim(170, 425)
    ax2.grid(True, color=GRID, lw=0.8)
    ax2.set_axisbelow(True)
    pbo_m = resumen["main6"]["pbo"]["pbo"]
    ax2.text(0.03, 0.05,
             f"Auditoría CSCV (70 splits):\n• PBO main6 = {pbo_m:.3f}\n• Tamaño burbuja ∝ t/día\n• Ganador #1 en main6 y reserve6",
             transform=ax2.transAxes, fontsize=8.3, color=INK2,
             bbox=dict(boxstyle="round,pad=0.4", fc=PANEL, ec=BORDER))

    fig.tight_layout(w_pad=2.2)
    fig.savefig(os.path.join(IMG_DIR, "prod-ablacion-robustez.png"), dpi=180, bbox_inches="tight")
    plt.close(fig)


def main():
    os.makedirs(IMG_DIR, exist_ok=True)
    resumen = json.load(open(os.path.join(OUT, "prod_eval_resumen.json"), encoding="utf-8"))

    # Cargar universos reales 1m y predicciones cacheadas
    P_main, src_m = load_universe(COINS_MAIN)
    P_res, src_r = load_universe(COINS_RESERVE)
    idx_m = P_main["BTC"].index
    idx_r = P_res["BTC"].index
    per_m = [(a, b) for a, b in months(2023, idx_m[-1].year) if a < idx_m[-1]]
    per_r = [(a, b) for a, b in months(2023, idx_r[-1].year) if a < idx_r[-1]]
    c_m = f"main6_{src_m}_{idx_m[0]:%Y%m}_{idx_m[-1]:%Y%m%d}"
    c_r = f"reserve6_{src_r}_{idx_r[0]:%Y%m}_{idx_r[-1]:%Y%m%d}"

    p72_bag, l72_bag, _ = predict_bagged_8020(P_main, per_m, coins=COINS_MAIN, target="y72", gap=74,
                                              seeds=DEFAULT_SEEDS, min_rows=20000, cache_tag=f"{c_m}_bag72_s5")
    p24_bag, _, _ = predict_bagged_8020(P_main, per_m, coins=COINS_MAIN, target="y24", gap=26,
                                        seeds=DEFAULT_SEEDS[:3], min_rows=20000, cache_tag=f"{c_m}_bag24_s3")
    p72_leg, l72_leg = predict_legacy_compatible(P_main, per_m, coins=COINS_MAIN, target="y72", gap=74,
                                                 min_rows=20000, cache_tag=f"{c_m}_leg72")
    p24_leg, _ = predict_legacy_compatible(P_main, per_m, coins=COINS_MAIN, target="y24", gap=26,
                                           min_rows=20000, cache_tag=f"{c_m}_leg24")

    p72_rbag, l72_rbag, _ = predict_bagged_8020(P_res, per_r, coins=COINS_RESERVE, target="y72", gap=74,
                                                seeds=DEFAULT_SEEDS, min_rows=20000, cache_tag=f"{c_r}_bag72_s5")
    p24_rbag, _, _ = predict_bagged_8020(P_res, per_r, coins=COINS_RESERVE, target="y24", gap=26,
                                         seeds=DEFAULT_SEEDS[:3], min_rows=20000, cache_tag=f"{c_r}_bag24_s3")

    events = load_macro_events()
    nmask_m = news_ok_series(idx_m, events=events)
    nmask_r = news_ok_series(idx_r, events=events)

    cfg_win = StrategyConfig(
        name="2d3e11b_bag5_mf",
        entry_cost=ENTRY_COST_MAKER_FIRST,
        tp_exit_cost=EXIT_COST_TP_LIMIT,
        market_exit_cost=EXIT_COST_MARKET,
        use_mtm_monthly_brake=False,
        use_vol_conviction_sizing=False,
    )
    sim_win = simulate_hourly_portfolio(P_main, p72_bag, l72_bag, p24_bag, COINS_MAIN, cfg_win,
                                        start_date="2023-01-01", news_mask=nmask_m)
    sim_leg = simulate_hourly_portfolio(P_main, p72_leg, l72_leg, p24_leg, COINS_MAIN, legacy_2d3e11b_config(),
                                        start_date="2023-01-01", news_mask=nmask_m)
    sim_7e = simulate_hourly_portfolio(P_main, p72_leg, l72_leg, p24_leg, COINS_MAIN, legacy_7e_config(),
                                       start_date="2023-01-01", news_mask=nmask_m)
    sim_res = simulate_hourly_portfolio(P_res, p72_rbag, l72_rbag, p24_rbag, COINS_RESERVE, cfg_win,
                                        start_date="2023-01-01", news_mask=nmask_r)

    btc_hourly = P_main["BTC"]["c"].loc["2022-12-31":]

    chart_1_arquitectura()
    chart_2_ensamble_umbrales(P_main, p72_bag, l72_bag, p72_leg, l72_leg)
    chart_3_regimen_filtros(P_main)
    chart_4_ejecucion_costos(sim_win)
    chart_5_capital_drawdown(sim_win, sim_leg, sim_7e, sim_res, btc_hourly)
    chart_6_mapa_mensual(resumen, btc_hourly)
    chart_7_ablacion_robustez(resumen)
    print(f"Generados 7 gráficos en {IMG_DIR}")


if __name__ == "__main__":
    main()
