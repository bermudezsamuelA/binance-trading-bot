# config.py
import os

ACTIVE_ROSTER = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "DOGEUSDT"]

# Mapa completo de milisegundos por temporalidad (soporta 1m para MULTITF_LIVE y 5m/1d para CustomFractalStrategy)
INTERVAL_TO_MS = {
    "1m": 60 * 1000,
    "5m": 5 * 60 * 1000,
    "15m": 15 * 60 * 1000,
    "1h": 60 * 60 * 1000,
    "4h": 4 * 60 * 60 * 1000,
    "1d": 24 * 60 * 60 * 1000,
}

# Mercado de Binance: lo decide BINANCE_MARKET ("testnet" o "mainnet") en el .env de la raiz, el mismo
# que lee Node (src/config/env.ts) para las ordenes y el WebSocket. Asi la precarga de velas (server.py)
# y el resumen (report.py) siempre son del mismo mercado en el que opera el bot.
ENV_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".env")


def load_env():
    """Carga el .env de la raiz en os.environ (sin pisar variables ya definidas)."""
    if not os.path.exists(ENV_FILE):
        return
    with open(ENV_FILE, encoding="utf-8") as env_file:
        for line in env_file:
            if "=" in line and not line.lstrip().startswith("#"):
                key, value = line.strip().split("=", 1)
                os.environ.setdefault(key, value.strip('"\''))


load_env()

# Temporalidad de las velas que ve la estrategia. Es la unica fuente: Node la recibe en el handshake 'market'
# (server.py) y se suscribe a esas velas. El backtest arma las velas de 1 h, 4 h y 1 d con las de 15 min o 5 min
# descargadas (download_data.py; fast_backtest.resample). ml_evaluator.py sin --interval evalua esta temporalidad
# y escribe ml_results.json, el que carga el bot; strategy_engine.py no lo carga si es de otra temporalidad.
KLINE_INTERVAL = os.environ.get("KLINE_INTERVAL", "1h").strip()
if KLINE_INTERVAL not in INTERVAL_TO_MS:
    raise ValueError(f'KLINE_INTERVAL="{KLINE_INTERVAL}" no es valido. Usa uno de: {list(INTERVAL_TO_MS.keys())}')
KLINE_INTERVAL_MS = INTERVAL_TO_MS[KLINE_INTERVAL]

_MARKET_REST_URLS = {
    "testnet": "https://testnet.binance.vision",
    "mainnet": "https://api.binance.com",
}
BINANCE_MARKET = os.environ.get("BINANCE_MARKET", "testnet").strip().lower()
if BINANCE_MARKET not in _MARKET_REST_URLS:
    raise ValueError(f'BINANCE_MARKET="{BINANCE_MARKET}" no es valido. Usa "testnet" o "mainnet" en el archivo .env')
MARKET_DATA_REST_URL = _MARKET_REST_URLS[BINANCE_MARKET]

# Comisiones pagadas con BNB (descuento del 25 %: 0.075 % por lado en vez de 0.10 %). Lo decide PAY_FEES_WITH_BNB en el
# .env (1 por defecto; 0 lo apaga). Es la unica fuente: el backtest y la seleccion (optimize.FEE_PER_SIDE) usan esa
# comision, y Node la recibe en el handshake 'market' para vigilar el saldo de BNB y avisar si Binance cobra en otra moneda.
# Hay que tener BNB en la cuenta spot y activar "Usar BNB para pagar comisiones" en Binance; si no, el backtest es optimista.
PAY_FEES_WITH_BNB = os.environ.get("PAY_FEES_WITH_BNB", "1").strip().lower() in ("1", "true", "yes", "si")

# Precarga: max(ventana de las estrategias cargadas) + margen, con un minimo.
PRESEED_MARGIN = 20
PRESEED_MIN = 100

# Filtros de entrada (doc/agente-rl-y-esperanza-positiva.md, sugerencias 3, 5 y 6). Los aplican igual el evaluador
# (walk_forward.py, al elegir los parametros y al probar) y el bot en vivo (strategy_engine.py), para que el bot opere
# lo mismo que se valido. None desactiva cada uno. Detalle en strategy_filters.py.
ENTRY_MIN_RISK_PCT = 0.015   # descarta el BUY si entrada - SL < 1.5 % del precio (con 0.5 % el costo es ~0.5 R)
COSIGNAL_CANDLES = 48        # el BUY necesita que la misma regla haya dado BUY en otra moneda del roster en las 48 velas
                             # anteriores (48 h con velas de 1 h; 12 h con 15 min), sin contar la actual
MOMENTUM_MONTHS = 12         # una moneda solo opera su estrategia si el PnL en sombra de sus ultimos 12 meses es > 0

# Meta-etiquetado EN SOMBRA (meta_filter.py): un LightGBM juzga cada BUY y anota en orders/meta_signals.csv si lo habria
# tomado. No bloquea nada; False lo apaga. El modelo se entrena con: python meta_filter.py --train
META_SHADOW = True

# Modo V3_TESTNET (solo testnet; con mainnet se ignora): el bot opera en la testnet las senales S1H de la v3
# (v3_research/shadow/v3_trader.py) con TP/SL en porcentaje y la barrera de 384 velas, y deja de usar las estrategias
# de Bollinger. Sirve para medir ejecucion real (fills, comisiones, deslizamiento), no la calidad de la senal.
V3_TESTNET = BINANCE_MARKET == "testnet" and os.environ.get("V3_TESTNET", "").strip().lower() in ("1", "true", "yes", "si")

# Modo MULTITF_LIVE (estrategia vigente 2d+3e+11b en produccion/testnet): motor cross-sectional sincronizado
# sobre las 6 monedas (1m -> 1h -> 1D), Maker-First, TP LIMIT nativo, Zero-Fee Rollover 72 h y riesgo MTM.
MULTITF_LIVE = os.environ.get("MULTITF_LIVE", "").strip().lower() in ("1", "true", "yes", "si")
MULTITF_ROSTER = ["BTCUSDT", "ETHUSDT", "BNBUSDT", "XRPUSDT", "SOLUSDT", "DOGEUSDT"]
MULTITF_MODELS_DIR = os.environ.get(
    "MULTITF_MODELS_DIR",
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "multitf", "models"),
)
BNB_AUTO_TOPUP_USDT = float(os.environ.get("BNB_AUTO_TOPUP_USDT", "0"))
# Parametros globales por defecto para custom_strategies/ (Modulos 1, 2 y 3)
CUSTOM_INITIAL_CAPITAL = float(os.environ.get("CUSTOM_INITIAL_CAPITAL", "5000.0"))
CUSTOM_RISK_PCT = float(os.environ.get("CUSTOM_RISK_PCT", "0.05"))
CUSTOM_LEVERAGE = int(os.environ.get("CUSTOM_LEVERAGE", "10"))
CUSTOM_MAX_CONCURRENT_TRADES = int(os.environ.get("CUSTOM_MAX_CONCURRENT_TRADES", "4"))
CUSTOM_TIME_STOP_HOURS = float(os.environ.get("CUSTOM_TIME_STOP_HOURS", "4.5"))