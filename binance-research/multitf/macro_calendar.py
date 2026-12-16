"""Calendario macro (FOMC y empleo NFP de EE. UU.) con extensión automática para producción.

Carga las fechas históricas oficiales de `binance-research/pullback/noticias.csv` y añade
automáticamente las fechas futuras de NFP (primer viernes de cada mes, 08:30 America/New_York)
y las reuniones FOMC publicadas por la Reserva Federal (2027), para que el filtro de noticias
de la estrategia 2d+3e+11b nunca quede ciego al cambiar de año.
"""
import datetime as dt
import os
from typing import Iterable, List, Optional

import pandas as pd

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_NEWS_CSV = os.path.join(os.path.dirname(HERE), "pullback", "noticias.csv")

# Fechas programadas de decisiones FOMC (14:00 hora de Nueva York -> 18:00 EDT / 19:00 EST)
FOMC_SCHEDULE_UTC = [
    # 2027 (calendario oficial publicado por la Reserva Federal)
    "2027-01-27 19:00",
    "2027-03-17 18:00",
    "2027-04-28 18:00",
    "2027-06-09 18:00",
    "2027-07-28 18:00",
    "2027-09-15 18:00",
    "2027-10-27 18:00",
    "2027-12-08 19:00",
]


def _is_us_dst(day: dt.date) -> bool:
    """Horario de verano en EE. UU.: segundo domingo de marzo al primer domingo de noviembre."""
    if day.month < 3 or day.month > 11:
        return False
    if 3 < day.month < 11:
        return True
    if day.month == 3:
        first_wd = dt.date(day.year, 3, 1).weekday()  # lunes=0 .. domingo=6
        first_sun = 1 + (6 - first_wd) % 7
        second_sun = first_sun + 7
        return day.day >= second_sun
    # noviembre: antes del primer domingo
    first_wd = dt.date(day.year, 11, 1).weekday()
    first_sun = 1 + (6 - first_wd) % 7
    return day.day < first_sun


def first_friday_nfp_utc(year: int, month: int) -> pd.Timestamp:
    """Primer viernes del mes a las 08:30 America/New_York expresado en UTC naive."""
    first = dt.date(year, month, 1)
    offset = (4 - first.weekday()) % 7  # viernes = 4
    nfp_day = first + dt.timedelta(days=offset)
    hour_utc = 12 if _is_us_dst(nfp_day) else 13
    return pd.Timestamp(nfp_day.year, nfp_day.month, nfp_day.day, hour_utc, 30)


def load_macro_events(
    news_csv: Optional[str] = None,
    extend_until_year: int = 2028,
) -> pd.DatetimeIndex:
    """Devuelve todas las marcas UTC (naive) de eventos FOMC/NFP históricas y futuras."""
    path = news_csv or DEFAULT_NEWS_CSV
    events: List[pd.Timestamp] = []
    max_csv_year = 2022
    if os.path.exists(path):
        df = pd.read_csv(path)
        ts = pd.to_datetime(df["fecha_utc"])
        events.extend(ts.tolist())
        if len(ts):
            max_csv_year = int(ts.max().year)

    # Completar NFP faltantes (por ejemplo dic 2026 en adelante) y FOMC programadas
    for y in range(max(max_csv_year, 2026), extend_until_year + 1):
        for m in range(1, 13):
            t_nfp = first_friday_nfp_utc(y, m)
            # Evitar duplicados exactos (margen 12 h para el mismo mes)
            if not any(abs((t_nfp - e).total_seconds()) < 12 * 3600 for e in events):
                events.append(t_nfp)

    for s in FOMC_SCHEDULE_UTC:
        t_fomc = pd.Timestamp(s)
        if not any(abs((t_fomc - e).total_seconds()) < 12 * 3600 for e in events):
            events.append(t_fomc)

    return pd.DatetimeIndex(sorted(set(events)))


def news_ok_series(
    decision_index: pd.DatetimeIndex,
    events: Optional[Iterable[pd.Timestamp]] = None,
    before_hours: int = 24,
    after_hours: int = 2,
) -> pd.Series:
    """Máscara booleana alineada con la hora de decisión (t_in = idx + 1h), idéntica a meses7.py."""
    ev = load_macro_events() if events is None else pd.DatetimeIndex(events)
    idx = decision_index.tz_localize(None) if decision_index.tz is not None else decision_index
    t_in = idx + pd.Timedelta(hours=1)
    ok = pd.Series(True, index=decision_index)
    bh, ah = pd.Timedelta(hours=before_hours), pd.Timedelta(hours=after_hours)
    for t in ev:
        mask = (t_in >= t - bh) & (t_in <= t + ah)
        ok.iloc[mask] = False
    return ok


def is_news_blocked(
    entry_time_utc: pd.Timestamp,
    events: Optional[pd.DatetimeIndex] = None,
    before_hours: int = 24,
    after_hours: int = 2,
) -> bool:
    """True si `entry_time_utc` cae dentro de [evento - 24h, evento + 2h]."""
    ev = load_macro_events() if events is None else events
    t = pd.Timestamp(entry_time_utc)
    if t.tzinfo is not None:
        t = t.tz_convert("UTC").tz_localize(None)
    bh, ah = pd.Timedelta(hours=before_hours), pd.Timedelta(hours=after_hours)
    return bool(((t >= ev - bh) & (t <= ev + ah)).any())
