# server.py
import inspect
import sys
import zmq
import json
import pandas as pd
import os
import time
import requests

sys.path.append(os.path.dirname(os.path.abspath(__file__)))

import ledger
# Tamano por operacion del backtest: unica fuente. Node lo recibe en el handshake 'market' y lo usa.
from optimize import FEE_PER_SIDE, NOTIONAL_USDT
from strategy_engine import StrategyEngine
from meta_filter import BUFFER_CANDLES as META_BUFFER_CANDLES
from download_data import sync_historical_data
from config import (ACTIVE_ROSTER, BINANCE_MARKET, BNB_AUTO_TOPUP_USDT, KLINE_INTERVAL, KLINE_INTERVAL_MS,
                    MARKET_DATA_REST_URL, MULTITF_LIVE, MULTITF_MODELS_DIR, MULTITF_ROSTER, PAY_FEES_WITH_BNB,
                    PRESEED_MARGIN, PRESEED_MIN, V3_TESTNET)

sys.stdout.reconfigure(encoding='utf-8')

# Se declara vacía. Así los subprocesos de Windows no cargan la IA en RAM.
engine = None
v3 = None          # V3Trader del modo V3_TESTNET (v3_research/shadow/v3_trader.py); None = apagado
multitf = None     # CrossSectionalPortfolioEngine del modo MULTITF_LIVE (2d+3e+11b); None = apagado


def init_ledger():
    # Crea orders/trades.csv o, si le faltan las columnas de ejecucion real, las anade al final
    # (con copia de seguridad previa y sin tocar las filas existentes). Ver ledger.py.
    ledger.ensure_ledger()


def fetch_closed_klines(symbol: str, limit: int = None, start_time: int = None, end_time: int = None) -> list:
    """Velas CERRADAS de KLINE_INTERVAL del mismo mercado que el WebSocket (MARKET_DATA_REST_URL).
    Binance devuelve tambien la vela en formacion: se descarta toda vela cuyo close_time no haya pasado.
    Si limit > 1000 (ej. precarga multitemporal en 5m/15m), pagina hacia atras en bloques de 1000."""
    now_ms = server_time_ms()

    if limit is None or int(limit) <= 1000:
        params = {"symbol": symbol, "interval": KLINE_INTERVAL}
        if limit is not None:
            params["limit"] = min(int(limit), 1000)
        if start_time is not None:
            params["startTime"] = int(start_time)
        if end_time is not None:
            params["endTime"] = int(end_time)
        response = requests.get(f"{MARKET_DATA_REST_URL}/api/v3/klines", params=params, timeout=10)
        response.raise_for_status()
        return [k for k in response.json() if int(k[6]) < now_ms]

    # Paginacion hacia atras cuando se requieren mas de 1000 velas cerradas
    remaining = int(limit)
    current_end = int(end_time) if end_time is not None else now_ms
    collected = []

    while remaining > 0:
        batch_size = min(remaining + 1, 1000)
        params = {"symbol": symbol, "interval": KLINE_INTERVAL, "limit": batch_size, "endTime": current_end}
        if start_time is not None:
            params["startTime"] = int(start_time)
        response = requests.get(f"{MARKET_DATA_REST_URL}/api/v3/klines", params=params, timeout=10)
        response.raise_for_status()
        batch = [k for k in response.json() if int(k[6]) < now_ms]
        if not batch:
            break
        collected = batch + collected
        if len(batch) < batch_size - 1:
            break
        oldest_open_time = int(batch[0][0])
        current_end = oldest_open_time - 1
        remaining = int(limit) - len(collected)

    return collected[-int(limit):]


def server_time_ms() -> int:
    """Hora del servidor de Binance: con el reloj local adelantado, la vela en formacion pasaria por cerrada."""
    try:
        response = requests.get(f"{MARKET_DATA_REST_URL}/api/v3/time", timeout=10)
        response.raise_for_status()
        return int(response.json()["serverTime"])
    except Exception:
        return int(time.time() * 1000)


def kline_to_market_data(kline: list) -> dict:
    return {
        "open_time": int(kline[0]),
        "open": float(kline[1]),
        "high": float(kline[2]),
        "low": float(kline[3]),
        "close": float(kline[4]),
        "volume": float(kline[5]),
        # volumen comprador agresivo (columna 9 de Binance): lo usa el meta-etiquetado en sombra
        "taker_buy": float(kline[9]) if len(kline) > 9 else None
    }


def preseed_count(symbol: str) -> int:
    """Velas de precarga de una moneda: max(SU ventana + PRESEED_MARGIN, PRESEED_MIN). Es lo que simula el
    backtest (walk_forward.preseed_candles(n) y fast_backtest con first = inicio - precarga): con la ventana
    mas grande de todas las monedas, una VolatilitySqueeze de ventana corta veria velas de mas y su trampa
    podria quedar armada (o disparada) distinto que en el backtest."""
    strategy = engine.strategies.get(symbol)
    window = int(getattr(strategy, "window", 0) or 0)
    return max(window + PRESEED_MARGIN, PRESEED_MIN)


def reset_strategy(symbol: str):
    """Instancia NUEVA de la estrategia de la moneda, con los mismos parametros, y sin historial de velas. Igual
    que al arrancar: ventana vacia y la trampa de VolatilitySqueeze desarmada (fast_backtest con `first`)."""
    old = engine.strategies[symbol]
    params = {name: getattr(old, name) for name in inspect.signature(type(old).__init__).parameters
              if name != "self" and hasattr(old, name)}
    engine.strategies[symbol] = type(old)(**params)
    engine.last_open_time.pop(symbol, None)


def _sync_custom_position_manager_on_open(symbol: str, trade: dict):
    """Si la moneda usa una estrategia con PositionManager interno (ej. CustomFractalStrategy), sincroniza
    el precio real de entrada ejecutado en Binance y la cantidad neta."""
    if not engine or symbol not in engine.strategies:
        return
    strat = engine.strategies[symbol]
    pm = getattr(strat, "position_manager", None)
    if pm is None:
        return
    try:
        entry_px = float(trade.get("entry_price") or 0.0)
        sl_px = float(trade.get("stop_loss") or 0.0)
        tp_px = float(trade.get("take_profit") or 0.0)
        qty = float(trade.get("net_quantity") or trade.get("quantity") or 1.0)
        ts = int(trade.get("timestamp") or int(time.time() * 1000))
        if entry_px > 0 and sl_px > 0:
            pm.register_position(
                symbol=symbol,
                is_long=(trade.get("action", "BUY").upper() == "BUY"),
                entry_price=entry_px,
                stop_loss=sl_px,
                tp1_price=tp_px if tp_px > 0 else None,
                opened_at_ms=ts,
                quantity=qty,
                mode=getattr(strat, "exit_mode", "SWING_PARCIALES")
            )
    except Exception as e:
        print(f"[ENGINE] No se pudo sincronizar PositionManager al abrir {symbol}: {e}")


def _sync_custom_position_manager_on_close(symbol: str):
    """Limpia la posicion del PositionManager interno cuando Node.js confirma el cierre total."""
    if not engine or not symbol or symbol.upper() not in engine.strategies:
        return
    strat = engine.strategies[symbol.upper()]
    pm = getattr(strat, "position_manager", None)
    if pm is not None:
        pm.remove_position(symbol.upper())


def pre_seed_engine(roster: list, required_candles: int = None):
    """Calienta cada estrategia con sus velas cerradas mas recientes (sus senales se ignoran), como el backtest
    antes del primer dia en que puede abrir. required_candles fuerza la misma cantidad para todas (pruebas).
    Co-senal: la regla de X en sombra sobre la moneda Y recibe las ultimas preseed_count(X) velas de Y, para empezar a
    la vez que la de X (strategy_filters.FilteredFS hace lo mismo en el backtest)."""
    global engine
    print(f"[PRE-SEED] Precarga de velas cerradas de {KLINE_INTERVAL} vía REST ({MARKET_DATA_REST_URL}), "
          f"max(ventana + {PRESEED_MARGIN}, {PRESEED_MIN}) por moneda...")
    for symbol in roster:
        own = symbol in engine.strategies
        shadow_counts = {x: required_candles or preseed_count(x) for x in engine.watchers(symbol)}
        # El meta-etiquetado en sombra necesita sus propias velas de TODAS las monedas (BTC incluida); las de mas solo
        # van a su bufer, para que las estrategias vean las mismas velas de precarga que en el backtest
        meta_count = META_BUFFER_CANDLES if engine.meta is not None and engine.meta.enabled else 0
        if not own and not shadow_counts and not meta_count:
            continue  # sin estrategia cargada, regla en sombra ni meta-etiquetado no hay nada que calentar
        own_count = (required_candles or preseed_count(symbol)) if own else 0
        count = max([own_count] + list(shadow_counts.values()))
        fetch_count = max(count, meta_count)
        try:
            # limit + 1 porque la ultima suele ser la vela en formacion, que se descarta
            klines = fetch_closed_klines(symbol, limit=fetch_count + 1)[-fetch_count:]

            for k, kline in enumerate(klines):
                left = len(klines) - k  # velas que quedan, incluida esta
                if left > count:
                    engine.meta.add_candle(symbol, kline_to_market_data(kline))
                    continue
                engine.get_signal(symbol, kline_to_market_data(kline), own=left <= own_count,
                                  shadow_for={x for x, c in shadow_counts.items() if left <= c})

            # Si durante la precarga una CustomFractalStrategy abrio una posicion simulada interna, la limpiamos
            # y cargamos solo si realmente está OPEN en el ledger.
            _sync_custom_position_manager_on_close(symbol)

            print(f"[PRE-SEED] Buffer de memoria lleno para {symbol} ({len(klines)} velas"
                  + (f"; co-senal de {', '.join(shadow_counts)}" if shadow_counts else "") + ").")
        except Exception as e:
            print(f"[PRE-SEED] Error cargando contexto para {symbol}: {e}")


def fill_gap(symbol: str, open_time: int):
    """Si entre la ultima vela procesada y la que llega faltan velas (reconexion, arranque entre la
    precarga y el WebSocket), se piden al REST para que la ventana no tenga huecos."""
    own = symbol in engine.strategies
    watchers = engine.watchers(symbol)
    if not own and not watchers:
        return
    expected = engine.expected_next_open_time(symbol)
    if expected is not None and open_time <= expected:
        return
    needed = max([preseed_count(symbol) if own else 0] + [preseed_count(x) for x in watchers])
    missing = needed if expected is None else (open_time - expected) // KLINE_INTERVAL_MS
    if missing > needed and own:
        # Hueco mayor que la precarga (bot o red caidos mucho tiempo): se empieza como al arrancar, con una
        # instancia nueva precargada con sus `needed` velas; continuar la vieja dejaria su estado (la trampa de
        # VolatilitySqueeze) distinto del que tendria el backtest.
        print(f"[DATA] {symbol}: faltan {missing} velas (> {needed}); la estrategia se reinicia y se precarga de nuevo.")
        reset_strategy(symbol)
    try:
        for kline in fetch_closed_klines(symbol, limit=min(missing, needed), end_time=open_time - 1):
            engine.get_signal(symbol, kline_to_market_data(kline))
    except Exception as e:
        print(f"[DATA] No se pudieron recuperar velas faltantes de {symbol}: {e}")


def handle_request(message: dict):
    global engine
    req_type = message.get("type")

    if req_type == "roster":
        try:
            if multitf is not None:
                return list(set(MULTITF_ROSTER + ledger.open_symbols()))
            return list(set((v3.symbols if v3 is not None else ACTIVE_ROSTER) + ledger.open_symbols()))
        except Exception as e:
            print(f"[LEDGER] No se pudo leer el ledger para el roster: {e}")
        return MULTITF_ROSTER if multitf is not None else ACTIVE_ROSTER

    elif req_type == "market":
        # Node compara el mercado con el suyo antes de conectarse al WebSocket, compra notional_usdt por operacion
        # (el mismo NOTIONAL_USDT que simula el backtest en optimize.py) y se suscribe a las velas de kline_interval
        # y, si las comisiones se pagan con BNB (config.PAY_FEES_WITH_BNB, la comision del backtest), vigila ese saldo
        resp = {"market": BINANCE_MARKET, "notional_usdt": float(NOTIONAL_USDT),
                "kline_interval": "1m" if multitf is not None else KLINE_INTERVAL,
                "pay_fees_with_bnb": bool(PAY_FEES_WITH_BNB), "fee_per_side": float(FEE_PER_SIDE),
                "v3_testnet": v3 is not None}
        if multitf is not None:
            resp["multitf_live"] = True
        if BNB_AUTO_TOPUP_USDT > 0:
            resp["bnb_auto_topup_usdt"] = float(BNB_AUTO_TOPUP_USDT)
        return resp

    elif req_type == "multitf_kline_1m":
        # Vela cerrada de 1 min para el motor cross-sectional sincronizado (2d+3e+11b)
        if multitf is None:
            return {"actions": []}
        try:
            payload = message.get("payload") or {}
            actions = multitf.ingest_1m(
                coin=str(payload.get("symbol", "")),
                open_time_ms=int(payload["open_time"]),
                o=float(payload["open"]),
                h=float(payload["high"]),
                l=float(payload["low"]),
                c=float(payload["close"]),
                v=float(payload.get("volume", 0.0)),
                tb=float(payload.get("taker_buy", 0.0)),
            )
            return {"actions": actions}
        except Exception as e:
            print(f"[MULTITF] Error procesando vela 1m: {e}")
            return {"actions": [], "error": str(e)}

    elif req_type == "multitf_tp_filled":
        # Notifica a Python que un TP LIMIT nativo se ejecuto en Binance (sincroniza MTM y CUSUM)
        if multitf is None:
            return {"status": "ignored"}
        try:
            payload = message.get("payload") or {}
            alert, cusum = multitf.notify_tp_filled(
                coin=str(payload.get("symbol", "")),
                fill_price=float(payload["fill_price"]),
                exit_time=pd.Timestamp.utcnow().tz_localize(None),
            )
            return {"status": "ok", "cusum_alert": alert, "cusum": cusum}
        except Exception as e:
            print(f"[MULTITF] Error en multitf_tp_filled: {e}")
            return {"status": "error", "message": str(e)}

    elif req_type == "multitf_poll":
        if multitf is None:
            return {"actions": []}
        return {"actions": multitf.pop_actions()}

    elif req_type == "v3_poll":
        # Senales S1H nuevas de la v3 y monedas que cumplieron la barrera de tiempo (solo con V3_TESTNET)
        if v3 is None:
            return {"signals": [], "exits": []}
        try:
            return v3.poll(ledger.open_trades())
        except Exception as e:
            print(f"[V3] Error en v3_poll: {e}")
            return {"signals": [], "exits": []}

    elif req_type == "scan_market":
        # Escaneo bajo demanda del Top 50 (Modulos 3: CRYPTO_L y CRYPTO_S con semaforo de prioridad)
        try:
            from custom_strategies.market_scanner import MarketScanner
            payload = message.get("payload") or {}
            top_n = int(payload.get("top_n", 50))
            market_type = str(payload.get("market_type", "spot"))
            scanner = MarketScanner(top_n=top_n, market_type=market_type)
            return scanner.scan_market()
        except Exception as e:
            print(f"[SCANNER] Error ejecutando scan_market: {e}")
            return {"status": "error", "message": str(e)}

    elif req_type == "sync_positions":
        # Vacios como null (pandas devolvia NaN, que no es JSON valido para Node)
        try:
            open_rows = ledger.open_trades()
            for row in open_rows:
                sym = str(row.get("symbol", "")).upper()
                if sym:
                    _sync_custom_position_manager_on_open(sym, row)
            return open_rows
        except Exception as e:
            print(f"[LEDGER] No se pudo leer el ledger: {e}")
        return []

    elif req_type == "evaluate":
        payload = message.get("payload", {})
        symbol = payload.get("symbol")
        market_data = payload.get("market_data", {})
        if v3 is not None or multitf is not None:
            return {"symbol": str(symbol).upper(), "action": "HOLD"}      # en modo V3_TESTNET o MULTITF_LIVE deciden sus motores
        if market_data.get("open_time") is not None:
            fill_gap(symbol, int(market_data["open_time"]))

        signal = engine.get_signal(symbol, market_data)
        # Diario de senales: cada BUY de la estrategia en una vela del WebSocket, abierto o bloqueado por un filtro
        # (las de la precarga y del relleno de huecos no pasan por aqui)
        if engine.journal_entry:
            try:
                ledger.append_signal(engine.journal_entry)
            except Exception as e:
                print(f"[LEDGER] No se pudo escribir el diario de senales: {e}")
            if signal and signal.get("bloqueada"):
                print(f"[SIGNAL] {symbol}: BUY bloqueado por los filtros de entrada ({signal['bloqueada']}).")
        # Meta-etiquetado en sombra (no cambia la senal): los BUY ya juzgados van a orders/meta_signals.csv
        try:
            for record in engine.meta_records():
                ledger.append_meta_signal(record)
                print(f"[META] {record['symbol']}: el filtro {record['meta_decision']} este BUY "
                      f"(p = {record['meta_p']}, p* = {record['meta_p_min']}; solo se anota).")
        except Exception as e:
            print(f"[META] No se pudo juzgar o anotar el BUY en sombra: {e}")
        return signal

    elif req_type == "sync_pending":
        # Compras PENDING (registradas antes de enviarlas y sin confirmar): Node las consulta por client_order_id
        try:
            return ledger.pending_trades()
        except Exception as e:
            print(f"[LEDGER] No se pudo leer el ledger: {e}")
        return []

    elif req_type == "ledger_pending":
        # Antes de enviar la compra: si el proceso muere entre la ejecucion y el registro, esta fila permite
        # encontrarla en Binance por client_order_id al arrancar
        trade = message.get("payload", {})
        try:
            ledger.append_trade({
                "symbol": trade["symbol"].upper(),
                "action": "BUY",
                "take_profit": trade.get("take_profit"),
                "stop_loss": trade.get("stop_loss"),
                "status": ledger.PENDING,
                "timestamp": int(time.time() * 1000),
                "signal_price": trade.get("signal_price"),
                "client_order_id": trade["client_order_id"],
            })
        except Exception as e:
            print(f"[LEDGER] Error registrando la compra pendiente {trade.get('client_order_id')}: {e}")
            return {"status": "error", "message": str(e)}
        print(f"[LEDGER] Compra PENDIENTE para {trade['symbol']} ({trade['client_order_id']})")
        return {"status": "logged"}

    elif req_type == "ledger_open":
        # Datos REALES de la compra MARKET (precio medio, cantidad y comisiones de la respuesta FULL). Con
        # client_order_id, la fila PENDING de esa compra pasa a OPEN (la misma fila, no una nueva).
        trade = message.get("payload", {})
        values = {
            "order_id": trade["order_id"],
            "symbol": trade["symbol"].upper(),
            "action": trade.get("action", "BUY"),
            "entry_price": trade["entry_price"],
            "take_profit": trade["take_profit"],
            "stop_loss": trade["stop_loss"],
            "quantity": trade["quantity"],
            "status": ledger.OPEN,
            "signal_price": trade.get("signal_price"),
            "net_quantity": trade.get("net_quantity"),
            "entry_quote": trade.get("entry_quote"),
            "entry_fee_usdt": trade.get("entry_fee_usdt"),
            "entry_fees": trade.get("entry_fees"),
            "client_order_id": trade.get("client_order_id"),
        }
        try:
            updated = 0
            if trade.get("client_order_id"):
                updated = ledger.update_by_client_order_id(trade["client_order_id"], values, symbol=values["symbol"])
            if not updated:
                ledger.append_trade({**values, "timestamp": int(time.time() * 1000)})
        except Exception as e:
            print(f"[LEDGER] Error registrando la compra {trade.get('order_id')}: {e}")
            return {"status": "error", "message": str(e)}
        _sync_custom_position_manager_on_open(values["symbol"], values)
        print(f"[LEDGER] Trade ABIERTO para {trade['symbol']} (ID: {trade['order_id']})")
        return {"status": "logged"}

    elif req_type == "ledger_update_sl":
        # Actualizacion dinamica de Stop Loss (Break Even, Trailing EMA 50 o Fibonacci progresivo)
        trade = message.get("payload", {})
        order_id = trade.get("order_id")
        symbol = trade.get("symbol")
        new_sl = trade.get("stop_loss")
        try:
            updated = ledger.update_stop_loss(order_id, new_sl, symbol=symbol)
        except Exception as e:
            print(f"[LEDGER] Error actualizando SL de la orden {order_id}: {e}")
            return {"status": "error", "message": str(e)}
        if not updated:
            return {"status": "error", "message": f"order_id {order_id} ({symbol}) no encontrado entre las OPEN"}
        print(f"[LEDGER] Stop Loss actualizado para {symbol} (ID: {order_id}) -> {new_sl}")
        return {"status": "updated"}

    elif req_type == "ledger_partial":
        # Cierre parcial (TP1 50% o TP2 25%): actualiza stop_loss (Break Even), limpia take_profit (Infinity al recargar)
        # y anota lo vendido hasta ahora sin pisar net_quantity (para mantener paridad con /myTrades en reinicios).
        trade = message.get("payload", {})
        order_id = trade.get("order_id")
        symbol = trade.get("symbol")
        try:
            updated = ledger.record_partial_exit(
                order_id,
                stop_loss=trade.get("stop_loss"),
                take_profit=trade.get("take_profit"),
                sold_qty=trade.get("sold_quantity"),
                sold_quote=trade.get("sold_quote"),
                sold_fee_usdt=trade.get("sold_fee_usdt"),
                symbol=symbol,
            )
        except Exception as e:
            print(f"[LEDGER] Error registrando cierre parcial de la orden {order_id}: {e}")
            return {"status": "error", "message": str(e)}
        if not updated:
            return {"status": "error", "message": f"order_id {order_id} ({symbol}) no encontrado entre las OPEN"}
        print(f"[LEDGER] Cierre PARCIAL registrado para {symbol} (ID: {order_id})")
        return {"status": "updated"}

    elif req_type == "ledger_cancel":
        # La compra PENDING no existe en Binance (o fue rechazada): CANCELLED, fuera de las metricas
        trade = message.get("payload", {})
        try:
            updated = ledger.update_by_client_order_id(trade.get("client_order_id"), {
                "status": ledger.CANCELLED,
                "exit_reason": trade.get("reason"),
                "exit_timestamp": int(time.time() * 1000),
            }, symbol=trade.get("symbol"))
        except Exception as e:
            print(f"[LEDGER] Error cancelando la compra {trade.get('client_order_id')}: {e}")
            return {"status": "error", "message": str(e)}
        if not updated:
            return {"status": "error", "message": f"compra pendiente {trade.get('client_order_id')} no encontrada"}
        _sync_custom_position_manager_on_close(trade.get("symbol"))
        print(f"[LEDGER] Compra {trade.get('client_order_id')} CANCELADA: {trade.get('reason')}")
        return {"status": "updated"}

    elif req_type == "ledger_close":
        # pnl = PnL neto en USDT; null si se cerro sin venta (polvo o sin saldo, ver reason)
        trade = message.get("payload", {})
        order_id = trade.get("order_id")
        # Los orderId de Binance son por simbolo: solo se cierra la fila OPEN de esa moneda
        symbol = trade.get("symbol")
        if not symbol:
            print(f"[LEDGER] ledger_close sin symbol para la orden {order_id}: se busca solo entre las OPEN.")
        try:
            updated = ledger.update_trade(order_id, symbol=symbol, only_open=True, values={
                "status": "CLOSED",
                "exit_price": trade.get("exit_price"),
                "pnl": trade.get("pnl"),
                "exit_reason": trade.get("reason"),
                "exit_timestamp": int(time.time() * 1000),
                "exit_trigger_price": trade.get("exit_trigger_price"),
                "exit_quantity": trade.get("exit_quantity"),
                "exit_quote": trade.get("exit_quote"),
                "exit_fee_usdt": trade.get("exit_fee_usdt"),
                "exit_fees": trade.get("exit_fees"),
                "exit_order_id": trade.get("exit_order_id"),
                "residual_quantity": trade.get("residual_quantity"),
            })
        except Exception as e:
            print(f"[LEDGER] Error cerrando la orden {order_id}: {e}")
            return {"status": "error", "message": str(e)}
        if not updated:
            print(f"[LEDGER] Orden {order_id} ({symbol}) no encontrada entre las OPEN del ledger.")
            return {"status": "error", "message": f"order_id {order_id} ({symbol}) no encontrado entre las OPEN"}
        _sync_custom_position_manager_on_close(symbol)
        print(f"[LEDGER] Trade ID {order_id} marcado como CERRADO.")
        return {"status": "updated"}

    return {"error": "Tipo de solicitud desconocida"}


if __name__ == "__main__":
    print(f"[SISTEMA] Mercado: {BINANCE_MARKET} ({MARKET_DATA_REST_URL})")
    init_ledger()
    
    if V3_TESTNET:
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "v3_research", "shadow"))
        import v3_trader
        v3 = v3_trader.build(rest_url=MARKET_DATA_REST_URL)
        print(f"[V3] Modo V3_TESTNET: {len(v3.symbols)} monedas en la testnet: {', '.join(v3.symbols)}")
        v3.start()

    if MULTITF_LIVE:
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "multitf"))
        from live_engine import CrossSectionalPortfolioEngine
        shadow_csv = os.path.join(os.path.dirname(os.path.abspath(__file__)), "orders", "multitf_shadow.csv")
        multitf = CrossSectionalPortfolioEngine(shadow_csv_path=shadow_csv)
        if os.path.isdir(MULTITF_MODELS_DIR):
            months_avail = sorted(
                d for d in os.listdir(MULTITF_MODELS_DIR)
                if os.path.isfile(os.path.join(MULTITF_MODELS_DIR, d, "metadata.json"))
            )
            if months_avail:
                multitf.load_bundle_for_month(os.path.join(MULTITF_MODELS_DIR, months_avail[-1]))
                print(f"[MULTITF] Modo MULTITF_LIVE activo (paquete {months_avail[-1]}): {', '.join(MULTITF_ROSTER)}")
            else:
                print(f"[MULTITF] AVISO: no hay paquetes mensuales en {MULTITF_MODELS_DIR}. Ejecuta multitf/retrain_monthly.py.")
        multitf.preseed_history()

    if multitf is None:
        # 1. Sincronizar datos históricos (Solo el proceso maestro lo hace)
        sync_historical_data(ACTIVE_ROSTER)

        # 2. Instanciar el motor de estrategia pesada solo después de descargar
        engine = StrategyEngine()

        # 3. Precargar buffer con el historial inmediato
        pre_seed_engine(ACTIVE_ROSTER)
    else:
        engine = StrategyEngine()

    # 4. Iniciar ZMQ
    context = zmq.Context()
    socket = context.socket(zmq.REP)
    # BRAIN_ZMQ_BIND (opcional, .env): p. ej. tcp://0.0.0.0:5555 si Node corre en un contenedor Docker
    bind_address = os.environ.get("BRAIN_ZMQ_BIND", "tcp://127.0.0.1:5555")
    socket.bind(bind_address)

    print(f"[SISTEMA] Motor de Estrategia ZMQ activo en {bind_address}")

    # En Windows, recv bloqueante no deja que Ctrl+C interrumpa el proceso:
    # se espera con timeout para que KeyboardInterrupt llegue y se libere el puerto.
    poller = zmq.Poller()
    poller.register(socket, zmq.POLLIN)

    try:
        while True:
            if not poller.poll(500):
                continue
            raw_msg = socket.recv_string()
            try:
                message = json.loads(raw_msg)
                response = handle_request(message)
                socket.send_string(json.dumps(response))
            except Exception as e:
                print(f"[ERROR] Procesando mensaje: {e}")
                socket.send_string(json.dumps({"error": str(e)}))
    except KeyboardInterrupt:
        print("[SISTEMA] Deteniendo motor...")
    finally:
        socket.close(linger=0)
        context.term()

    try:
        import report
        report.main(MULTITF_ROSTER if multitf is not None else ACTIVE_ROSTER)
    except Exception as e:
        print(f"[SISTEMA] No se pudo generar el resumen: {e}")