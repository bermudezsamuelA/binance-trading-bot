# Resumen ilustrado: arquitectura productiva y matemática de `2d+3e+11b`

> **Documento de referencia vigente (actualizado el 13 de diciembre de 2026). Léelo primero en cada sesión nueva.**
> Explica qué se ha implementado para llevar la estrategia **`2d+3e+11b`** a producción en Python + Node/TypeScript, cómo funciona cada componente paso a paso, cuál es el fundamento matemático de su margen de ganancia y qué resultados ofrece en **48 meses reales de velas de 1 minuto (`2023-01-01` al `2026-12-13 16:00 UTC`)**, solo compras spot y después de costos.
>
> El historial evolutivo de las etapas 0 a 9 (edición anterior del 14 nov 2026) se archivó de forma compacta en [`referencia-compacta.md` §9](referencia-compacta.md#9-resumen-histórico-de-etapas-0-a-9-diseño-de-2d3e11b-al-14-nov-2026); el detalle por rondas de investigación sigue en [`estrategias-multimarco.md`](estrategias-multimarco.md).

---

## Estado actual del sistema (13 de diciembre de 2026)

| Punto | Estado |
|---|---|
| **Estrategia vigente** | **`2d+3e+11b` Producción (`2d3e11b_bag5_mf`)**: etapa 9 + ensamble multi-semilla `bagged_8020` (5 semillas `y72`, 3 `y24`) + ejecución **Maker-First** + **TP LIMIT** nativo + **Zero-Fee Rollover 72 h** |
| **Motor en vivo (Python + Node/TS)** | **Implementado y verificado** bajo `MULTITF_LIVE=1` con paridad 1:1 probada bit a bit frente al simulador horario (`test_prod_multitf.py` 5/5, `test/multitf-prod.test.ts` 8/8, suite total 143/143 Node + 58/58 Python) |
| **Datos evaluados** | Velas exactas `1m` de Binance Spot: `2020-08-11` al `2026-12-13 16:00 UTC` (`main6`) y `2020-09-22` al `2026-12-13 16:00 UTC` (`reserve6`) |
| **Resultado 48 meses (`main6`)** | **`+391,13 %`** (`$1 000 → $4 911,27 USDT`), **4/4 años positivos**, `368` ops, `WR 55,4 %`, `avg +2,753 %`, `99` rollovers, `DD mensual −6,70 %`, `DD horario MTM −17,21 %`, **`t/día = +3,66`** |
| **Validación fuera de universo (`reserve6`)** | **`+143,11 %`** (`$1 000 → $2 431,13 USDT`), **4/4 años positivos**, `DD mensual −12,56 %`, **`t/día = +2,13`** en 6 monedas nunca usadas en el diseño (`ADA, LINK, AVAX, LTC, TRX, DOT`) |
| **Paquete mensual listo** | `binance-research/multitf/models/2026-12/` generado y verificado por SHA-256 (`npm run multitf:retrain`) |
| **Siguiente paso** | Validación en **Binance Testnet** (`MULTITF_LIVE=1`) durante 3–4 días técnicos (y 2–4 semanas para estadística de fills) antes de capital real pequeño |

---

## 1. Arquitectura sincronizada `1m → 1h → 1D` y paridad 1:1

La mayor fuente de pérdidas al pasar una estrategia cuantitativa del papel a producción es la **desincronización**: calcular indicadores con velas incompletas, evaluar monedas en distintos segundos o aplicar reglas distintas en backtest y en vivo. Para eliminar esa brecha, el sistema separa un **Cerebro Python** (`live_engine.py`, `prod_portfolio.py`, `prod_model.py`) de las **Manos Node/TypeScript** (`ws-client.ts`, `rest-client.ts`, `bnb-fees.ts`) unidos por ZeroMQ. Node recibe las velas cerradas de **1 minuto** de las 6 monedas, Python las agrega en barras exactas de **1 hora UTC** y dispara la evaluación **únicamente cuando una barrera atómica confirma que las 6 monedas cerraron la misma hora**, reutilizando exactamente las mismas funciones de señal y cartera que el simulador horario.

![Arquitectura productiva MULTITF_LIVE](img/prod-arquitectura.png)

### Desglose matemático de la agregación sin fuga

Sea $\{ (o_{t,m}, h_{t,m}, l_{t,m}, c_{t,m}, v_{t,m}, tb_{t,m}) \}_{m=0}^{59}$ el bloque de 60 velas cerradas de 1 minuto dentro de la hora UTC $t$ para la moneda $s \in \{\text{BTC}, \text{ETH}, \text{BNB}, \text{XRP}, \text{SOL}, \text{DOGE}\}$. Al llegar el minuto cerrado $m = 59$, `MinuteBarAggregator` construye la barra horaria exacta:

$$
O_{s,t} = o_{t,0}, \qquad H_{s,t} = \max_{0 \le m \le 59} h_{t,m}, \qquad L_{s,t} = \min_{0 \le m \le 59} l_{t,m}, \qquad C_{s,t} = c_{t,59}
$$

Además preserva dos micro-variables intra-hora imposibles de reconstruir solo con velas de 1 h:

1. **Volatilidad realizada intra-hora** (`rv1h`), desviación estándar muestral de los 59 log-retornos de 1 minuto:
   $$
   \text{rv1h}_{s,t} = \sqrt{\frac{1}{58}\sum_{m=1}^{59}\left(\ln\frac{c_{t,m}}{c_{t,m-1}} - \bar{\ell}_{s,t}\right)^2}
   $$
2. **Retorno de los últimos 15 minutos** (`r15m`), usando el cierre exacto del minuto 44 ($c_{44} = c_{t,44}$):
   $$
   r_{15\text{m}}(s,t) = \frac{C_{s,t}}{c_{t,44}} - 1
   $$

La **volatilidad normalizada horaria** (`atr`) emplea el suavizado exponencial de Wilder ($N = 14$, $\alpha = 1/14$):

$$
\text{TR}_{s,t} = \max\!\Big(H_{s,t} - L_{s,t},\; |H_{s,t} - C_{s,t-1}|,\; |L_{s,t} - C_{s,t-1}|\Big), \qquad
\text{ATR}^{\text{abs}}_{s,t} = \frac{13}{14}\text{ATR}^{\text{abs}}_{s,t-1} + \frac{1}{14}\text{TR}_{s,t}, \qquad
\text{atr}_{s,t} = \frac{\text{ATR}^{\text{abs}}_{s,t}}{C_{s,t}}
$$

La **barrera de sincronización** garantiza causalidad estricta: la decisión $\mathcal{D}_t$ solo se evalúa cuando $\min_{s \in \mathcal{U}} \text{last\_closed\_hour}(s) \ge t$, y toda orden generada entra al precio de apertura de la hora siguiente $O_{s,t+1}$. Las medias diarias ($\text{SMA}_{200}$, $\text{EMA}_{50}$) se indexan al cierre de las `23:00 UTC` de cada día completo ($n = 24$ horas), impidiendo cualquier filtración intradía del futuro.

---

## 2. Motor predictivo: ensamble LightGBM `bagged_8020` y ventaja en la cola superior

¿Por qué gana dinero el modelo si el mercado cripto es ruidoso la mayor parte del tiempo? Porque **no intenta predecir todas las horas**, sino aislar únicamente el **extremo superior de la distribución** (cola $> 1{,}05 \cdot q_{90}$ a un horizonte de **72 horas**, validado por un modelo de corto plazo de **24 horas**). En horizontes cortos (5–15 min) las comisiones devoran cualquier ventaja; a 72 horas el movimiento medio en la cola supera en más de **15 veces** el costo de ida y vuelta. Además, entrenar un único árbol/semilla provoca saltos aleatorios alrededor del umbral `1,05 × q90`; al promediar un **ensamble de 5 semillas** con corte cronológico purgado `80/20` (`bagged_8020`), se reduce la varianza de estimación sin sobreajustar ruido reciente.

![Distribución de cola y estabilización multi-semilla](img/prod-ensamble-umbrales.png)

### Desglose matemático del entrenamiento y reducción de varianza

Cada día 1 de mes ($t_0$), el entrenador `prod_model.py` construye la matriz conjunta $\mathcal{X}_{t_0}$ de las 6 monedas con 23 variables (`r15m`, `tb1h`, `rv1h`, `vrel`, retornos `1h..30d`, `atr`, distancias a `EMA20`/`EMA50`/`dEMA50`, `tb24h`, contexto `btc_r24h`/`btc_r7d`/`btc_reg`, `rank7d` transversal y calendario `hora`/`dia_sem`/`dia_mes`) y dos objetivos futuros:

$$
y_{72}(s, t) = \frac{O_{s,t+73}}{O_{s,t+1}} - 1, \qquad y_{24}(s, t) = \frac{O_{s,t+25}}{O_{s,t+1}} - 1
$$

1. **Embargo estricto contra fuga de etiquetas:** como $y_{72}$ observa hasta 72 horas adelante, el conjunto entrenable se trunca con un margen de seguridad $g = 74$ horas ($g = 26$ h para $y_{24}$):
   $$
   \mathcal{T}_{t_0} = \{ (s, \tau) : \tau < t_0 - g\text{ h} \}
   $$
2. **Corte cronológico purgado `80/20`:** sea $\tau_{\text{cut}}$ el percentil temporal 80 % de $\mathcal{T}_{t_0}$. Los árboles se ajustan en $\mathcal{T}_{\text{fit}} = \{ \tau < \tau_{\text{cut}} - g\text{ h} \}$ y los cuantiles de disparo se calibran estrictamente fuera de muestra en $\mathcal{T}_{\text{val}} = \{ \tau \ge \tau_{\text{cut}} \}$.
3. **Ensamble multi-semilla regularizado:** se entrenan $M = 5$ modelos LightGBM ($M = 3$ para $y_{24}$) con `num_leaves = 15`, `learning_rate = 0.03`, `n_estimators = 300`, `subsample = 0.7`, `colsample_bytree = 0.7`, `reg_lambda = 5.0` y semillas distintas $k \in \{0,\dots,M-1\}$:
   $$
   \hat{y}_{72}(s,t) = \frac{1}{M}\sum_{k=1}^{M} f_k(\mathbf{x}_{s,t})
   $$
   Si cada modelo individual tiene varianza de error $\sigma^2$ y correlación media $\rho < 1$ inducida por el submuestreo de filas y columnas, la varianza del predictor en la frontera de decisión cae a:
   $$
   \operatorname{Var}\!\big(\hat{y}_{72}\big) = \frac{1 + \rho(M - 1)}{M}\,\sigma^2 < \sigma^2
   $$
4. **Calibración de cuantiles en validación purgada:** los umbrales fijos del mes $[t_0, t_1)$ se obtienen sobre las predicciones del propio ensamble en $\mathcal{T}_{\text{val}}$:
   $$
   q_\alpha(t_0) = \operatorname{Quantile}_\alpha\!\Big(\{\hat{y}_{72}(s,\tau) : (s,\tau) \in \mathcal{T}_{\text{val}}\}\Big), \qquad \alpha \in \{0{,}90,\; 0{,}95,\; 0{,}98\}
   $$

**Por qué `bagged_8020` venció a `oof_refit` con decaimiento:** en la ablación completa de 48 meses (`1m`), `oof_refit` con vida media de 36 meses y `num_leaves` hasta 23 sobreajustó regímenes recientes de baja señal (`+195,70 %` en `main6`), mientras que `bagged_8020` conservó una regularización uniforme de todo el ciclo alcista/bajista `2020–2026` y elevó el retorno de `+373,66 %` (1 semilla) a **`+391,13 %`** (`main6`) y de `+132,12 %` a **`+143,11 %`** (`reserve6`).

---

## 3. Geometría del riesgo: régimen de BTC, filtros `2d+3e+11b`, noticias y salidas asimétricas

Incluso un buen predictor falla si compra indiscriminadamente durante desplomes de Bitcoin o en rallies agotados donde todas las monedas se mueven en bloque. El margen compuesto de `2d+3e+11b` proviene de **acoplar la predicción a la geometría del mercado**: exige muy poco freno cuando BTC lidera en tendencia alcista sana, restringe el cupo a 3 posiciones cuando BTC solo rebota bajo su media de 200 días, permanece en USDT durante mercados bajistas (salvo señales extremas $> q_{98}$ con rebote diario) y aplica tres filtros quirúrgicos (`2d`, `3e`, `11b`) más una **salida de protección** (`7e`) cuando BTC rompe hacia abajo su soporte estructural.

![Anatomía del régimen de BTC y filtro de dispersión 11b](img/prod-regimen-filtros.png)

### Desglose matemático de las reglas de entrada y salida

Denotemos la distancia relativa del cierre diario de BTC a su media de 200 días como:

$$
\text{btc\_reg}_t = \frac{C^{\text{dia}}_{\text{BTC},t}}{\text{SMA}_{200}(C^{\text{dia}}_{\text{BTC}})_t} - 1
$$

#### A. Clasificación del régimen de BTC
- **Régimen fuerte ($R_t = 0$):** $\text{btc\_reg}_t > 0$.
- **Régimen débil ($R_t = 1$):** $\text{btc\_reg}_t \le 0 \;\land\; C^{\text{dia}}_{\text{BTC},t} > \text{EMA}_{50,t} \;\land\; \text{EMA}_{50,t} > \text{EMA}_{50,t-5\text{d}}$.
- **Fuera de régimen ($R_t = 2$):** en cualquier otro caso.

#### B. Condiciones de disparo en la hora $t$
Para considerar compra en la moneda $s$ siempre se exige:
1. **Acuerdo de corto plazo:** $\hat{y}_{24}(s,t) > 0$.
2. **Ventana macro libre (FOMC y NFP de EE. UU.):** para cada evento programado $t_e$ del calendario extendido (`macro_calendar.py`, 2020–2028), la hora de entrada $t_{\text{in}} = t + 1\text{ h}$ debe cumplir $t_{\text{in}} \notin [t_e - 24\text{ h},\; t_e + 2\text{ h}]$.
3. **Freno mensual de pérdidas:** el retorno acumulado realizado de slots del mes en curso debe ser $> -3\,\%$.
4. **Umbral y filtros por régimen** (con piso de costo $c_{\text{piso}} = 0{,}0024$):

$$
\text{Señal}(s,t) =
\begin{cases}
\hat{y}_{72}(s,t) > \max\!\big(\mathbf{1{,}05}\,q_{90},\, c_{\text{piso}}\big) \;\land\; \neg\text{F}_{3e}(t) \;\land\; \neg\text{F}_{11b}(t), & R_t = 0 \text{ (fuerte)} \\[6pt]
\hat{y}_{72}(s,t) > \max(q_{95},\, c_{\text{piso}}) \;\land\; |\mathcal{P}_t| < 3, & R_t = 1 \text{ (débil)} \\[6pt]
\hat{y}_{72}(s,t) > \max(q_{98},\, c_{\text{piso}}) \;\land\; r_{24\text{h}}^{\text{BTC}}(t) > 0, & R_t = 2 \text{ (fuera)}
\end{cases}
$$

donde los bloqueos de la etapa 9 en régimen fuerte son:

$$
\text{F}_{3e}(t) \iff \big(\text{btc\_reg}_t < 0{,}03\big) \land \big(r_{24\text{h}}^{\text{BTC}}(t) < -0{,}02\big)
$$

$$
\text{F}_{11b}(t) \iff \big(\sigma_7(t) < 0{,}025\big) \land \big(\text{btc\_reg}_t > 0{,}10\big),
\qquad
\sigma_7(t) = \sqrt{\frac{1}{5}\sum_{s \in \mathcal{U}}\!\big(r_{7\text{d}}(s,t) - \bar{r}_{7\text{d}}(t)\big)^2}
$$

Cuando varias monedas disparan a la vez bajo el tope de 3 slots en régimen débil, se ordenan de mayor a menor por su **exceso sobre el umbral** $e_{s,t} = \hat{y}_{72}(s,t) - \theta_t$.

#### C. Las tres salidas asimétricas
Cada posición abierta al precio $P_{\text{ent}} = O_{s,t+1}$ con tamaño de slot $N_s = \min(E_t / 6,\; \text{Cash}_t)$ se gestiona mediante:

1. **Take-Profit nativo (`TP_LIMIT`):** orden límite descansando en el libro de Binance al nivel dinámico:
   $$
   P_{\text{TP}} = P_{\text{ent}}\big(1 + 12\cdot \text{atr}_{s,t}\big)
   $$
   Permite capturar aceleraciones violentas con **0 % de deslizamiento** y tarifa Maker.
2. **Salida de protección (`PROTECTIVE_EXIT`, regla `7e`):** si la compra nació en régimen fuerte ($R_{\text{ent}} = 0$), BTC cerró la hora actual bajo su $\text{SMA}_{200}$ ($R_t \neq 0$) y la posición va en pérdidas ($C_{s,t} < P_{\text{ent}}$), se liquida inmediatamente en $O_{s,t+1}$ sin esperar las 72 h.
3. **Barrera temporal o renovación (`TIME_EXIT` / `ROLLOVER` a las 72 h):** al cumplirse $\text{edad} = 72$ horas, si la señal $\text{Señal}(s,t)$ sigue activa y no rige bloqueo mensual ni exceso de cupo en débil, la posición ejecuta un **`ROLLOVER` in-place** (mantiene las monedas sin vender ni recomprar, reinicia el contador a 0 h y recalcula $P_{\text{TP}}$ al nuevo $+12\,\text{ATR}$). De lo contrario, cierra en $O_{s,t+1}$.

---

## 4. Ingeniería de ejecución: Maker-First, TP LIMIT nativo y Zero-Fee Rollover

En trading real, una diferencia de 4 a 8 puntos básicos por operación compuesta a lo largo de cientos de ciclos se traduce en decenas de puntos porcentuales de rendimiento neto. El módulo de ejecución de Node (`rest-client.ts`, `ws-client.ts`, `bnb-fees.ts`) comprime sistemáticamente la fricción en tres frentes: **entradas híbridas `LIMIT_MAKER` Post-Only** al mejor *bid* (evitando cruzar el *spread* cuando el libro acompaña), **salidas de ganancia como órdenes `LIMIT GTC` nativas** en Binance (cero *slippage* y sin depender de la latencia de red) y **renovaciones sin comisión a las 72 h** (ahorrando el 100 % de las tarifas en `99` renovaciones del backtest).

![Compresión de costos y distribución asimétrica de salidas](img/prod-ejecucion-costos.png)

### Desglose matemático del ahorro de fricción y la esperanza neta

Sea $c_{\text{ent}}$ el costo unilateral de entrada y $c_{\text{sal}}$ el de salida. Con descuento de BNB (`0,075 %` por lado) vigilado automáticamente por `BnbFeeMonitor`:

- **Protocolo `placeMakerFirstBuy`:** coloca `LIMIT_MAKER` al mejor *bid* $B_0$ durante un máximo de $25\text{ s}$. Si el *ask* escapa por encima de $B_0(1 + 0{,}0005)$ o expira la ventana, cancela el remanente y completa con `marketBuy`, fusionando los fills parciales. Modelando una tasa conservadora de llenado Maker $\pi_m \approx 0{,}75$ (sin deslizamiento) y fallback Taker $1 - \pi_m = 0{,}25$ (con $0{,}02\,\%$ de deslizamiento):
  $$
  c_{\text{ent}}^{\text{MF}} = 0{,}75 \cdot 0{,}00075 + 0{,}25 \cdot (0{,}00075 + 0{,}00020) = 0{,}00080 \; (0{,}080\,\%)
  $$
- **Costo de ida y vuelta según la salida:**
  $$
  c_{\text{RT}}^{\text{TP}} = c_{\text{ent}}^{\text{MF}} + c_{\text{TP}} = 0{,}080\,\% + 0{,}075\,\% = \mathbf{0{,}155\,\%},
  \qquad
  c_{\text{RT}}^{\text{MKT}} = 0{,}080\,\% + 0{,}095\,\% = \mathbf{0{,}175\,\%},
  \qquad
  c_{\text{rollover}} = \mathbf{0{,}000\,\%}
  $$
- **Esperanza matemática real medida sobre las 368 operaciones (`main6`, 2023–2026):**
  Con tasa de acierto $p = 55{,}4\,\%$, y salida asimétrica impulsada por `TP_LIMIT` ($n = 56$) y `TIME_EXIT` ($n = 295$) frente a cortes tempranos `PROTECTIVE_EXIT` ($n = 17$), la ganancia media neta alcanza:
  $$
  \hat{E}[r_{\text{neto}}] = \frac{1}{N}\sum_{i=1}^{368} \left(\frac{Q_i P_{\text{sal},i}(1 - c_{\text{sal},i})}{N_{\text{ent},i}} - 1\right) = \mathbf{+2{,}753\,\% \text{ neto por operación}}
  $$
  Frente a un costo medio de `~0,17 %`, el cociente **señal / fricción supera `16 : 1`**, lo que explica que el margen sobreviva intacto al realismo de ejecución y escale con el interés compuesto de los 6 slots.

---

## 5. Resultados en 48 meses exactos de `1m` (`2023-01-01` al `2026-12-13 16:00 UTC`)

A diferencia del simulador anterior (`meses9.py`, que sumaba retornos teóricos de `1/6` a cierre mensual), el nuevo motor horario (`prod_portfolio.py`) lleva **contabilidad real de efectivo libre + posiciones abiertas hora a hora**, mide el **drawdown real Mark-to-Market intradiario** y llega hasta hoy **13 de diciembre de 2026**. En estos 4 años completos —que incluyen el rally de 2023–2024, el mercado lateral-volátil de 2025 y el entorno bajista/difícil de 2026— **`2d+3e+11b` Producción (`2d3e11b_bag5_mf`) multiplica el capital casi por 5× (`+391,13 %`)**, supera al legado y a comprar BTC con menos de la mitad de caída máxima, y repite **4 de 4 años en positivo** tanto en `main6` como en las 6 monedas vírgenes de `reserve6`.

![Curva de capital Mark-to-Market y drawdown horario real](img/prod-capital-drawdown.png)

### Definición matemática de las métricas reportadas

En cada hora $t$, el patrimonio *Mark-to-Market* es $E_t = \text{Cash}_t + \sum_{s \in \mathcal{P}_t} Q_{s,t}\,C_{s,t}$. A partir de $\{E_t\}$ se calculan:

$$
\text{DD}_{\text{horario}} = \min_{t} \left(\frac{E_t}{\max_{\tau \le t} E_\tau} - 1\right),
\qquad
\text{DD}_{\text{mensual}} = \min_{m} \left(\frac{E^{\text{fin}}_m}{\max_{k \le m} E^{\text{fin}}_k} - 1\right),
\qquad
t_{\text{día}} = \frac{\bar{r}_d}{s_{r_d} / \sqrt{D_{\text{act}}}}
$$

donde $r_d = E^{\text{fin}}_d / E^{\text{fin}}_{d-1} - 1$ son los retornos diarios *Mark-to-Market* en los $D_{\text{act}}$ días activos. Un valor $t_{\text{día}} = +3{,}66$ corresponde a una significancia estadística muy por encima del umbral clásico $t = 2{,}0$ ($p < 0{,}0003$).

![Mapa mensual de los 48 meses y comparativa anual](img/prod-mapa-mensual.png)

### Tabla 1 · Resumen por año (`2023` – `2026` hasta `2026-12-13`, capital inicial `$1 000 USDT`)

| Año | Prod `2d+3e+11b` (`main6`) | PnL (USDT) | Ops | WR % | Avg Neto % | Rollovers | Meses (+ / − / 0) | DD Horario MTM | Legado `2d+3e+11b` (`main6`) | Prod `reserve6` (6 nuevas) |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| **2023** | **+64,57 %** | **+669,05** | 143 | 52,4 % | +2,224 % | 26 | 9 / 2 / 1 | −9,80 % | +61,25 % (+654,71) | +24,86 % (+322,76) |
| **2024** | **+115,97 %** | **+1 868,25** | 96 | 61,5 % | +5,011 % | 63 | 7 / 4 / 1 | −17,21 % | +145,57 % (+2 303,03) | +59,80 % (+684,21) |
| **2025** | **+20,82 %** | **+756,99** | 86 | 54,7 % | +1,476 % | 6 | 6 / 4 / 2 | −15,42 % | +9,65 % (+383,96) | +7,16 % (+131,25) |
| **2026\*** | **+14,37 %** | **+616,98** | 43 | 53,5 % | +2,026 % | 4 | 4 / 4 / 4 | −7,62 % | +9,10 % (+394,91) | +13,70 % (+292,91) |
| **TOTAL** | **+391,13 %** | **+3 911,27** | **368** | **55,4 %** | **+2,753 %** | **99** | **26 / 14 / 8** | **−17,21 %** | **+373,66 % (+3 736,62)** | **+143,11 % (+1 431,13)** |

*\*2026 cubre del `2026-01-01` al `2026-12-13 16:00 UTC` (incluyendo noviembre completo y diciembre hasta hoy).*

### Tabla 2 · Resumen mes a mes (`2023-01` a `2026-12`, retorno MTM % en `main6`)

| Mes | 2023 | 2024 | 2025 | 2026 |
| :--- | :---: | :---: | :---: | :---: |
| **Enero** | +15,30 % | −2,88 % | +4,57 % | 0,00 % |
| **Febrero** | −1,92 % | +11,78 % | −0,31 % | +0,42 % |
| **Marzo** | +10,02 % | +29,44 % | +7,46 % | 0,00 % |
| **Abril** | +0,07 % | −6,48 % | +1,47 % | +1,50 % |
| **Mayo** | −2,50 % | −0,23 % | −1,66 % | −0,71 % |
| **Junio** | +0,45 % | +0,17 % | +0,08 % | 0,00 % |
| **Julio** | +5,68 % | +0,74 % | +8,86 % | +0,44 % |
| **Agosto** | +1,66 % | 0,00 % | −1,43 % | +15,67 % |
| **Septiembre** | 0,00 % | −0,23 % | −0,40 % | −1,17 % |
| **Octubre** | +8,62 % | +4,42 % | +1,06 % | −0,42 % |
| **Noviembre** | +1,39 % | +42,59 % | 0,00 % | **−1,16 %** *(vs −4,10 % legado)* |
| **Diciembre** | +14,05 % | +9,90 % | 0,00 % | **0,00 %** *(hasta 13 dic; `+2,00 %` en `reserve6`)* |
| **Total Año** | **+64,57 %** | **+115,97 %** | **+20,82 %** | **+14,37 %** |

---

## 6. Auditoría científica anti-sobreajuste: ablación, 6 monedas vírgenes, PBO y CUSUM

Una regla solo merece ir a producción si resiste pruebas diseñadas para **romperla**. En `prod_eval.py` sometimos todas las piezas implementadas a tres filtros independientes: (1) una **ablación controlada de 8 variantes** para verificar qué suma valor real y qué sobreajusta, (2) replicación ciega en **6 monedas reserva (`ADA, LINK, AVAX, LTC, TRX, DOT`)** que jamás participaron en el diseño de las reglas, y (3) auditoría de **Probabilidad de Sobreajuste de Backtest (PBO mediante CSCV)** acompañada en vivo de un **monitor secuencial CUSUM** y registro paralelo Champion vs Challengers en `orders/multitf_shadow.csv`.

![Ablación de componentes y frontera riesgo-retorno](img/prod-ablacion-robustez.png)

### Desglose matemático de CSCV (PBO) y detección de deriva CUSUM

1. **CSCV / PBO (Bailey et al.):** la matriz de retornos mensuales $M \in \mathbb{R}^{T \times N}$ de las $N = 8$ variantes se particiona en $S = 8$ bloques temporales simétricos. Para cada una de las $\binom{8}{4} = 70$ particiones en conjunto *in-sample* ($IS$) y *out-of-sample* ($OOS$), se identifica la variante ganadora en $IS$, $n^* = \arg\max_n \text{SR}_{IS}(n)$, y se mide su rango relativo fuera de muestra $\bar{\omega}_c \in (0, 1)$ y su *logit*:
   $$
   \lambda_c = \ln\!\left(\frac{\bar{\omega}_c}{1 - \bar{\omega}_c}\right), \qquad \text{PBO} = \frac{1}{70}\sum_{c=1}^{70}\mathbf{1}(\lambda_c \le 0)
   $$
   En `main6` se obtuvo $\text{PBO} = 0{,}457$ (mediana de *logit* $+0{,}693 > 0$), confirmando ventaja positiva fuera de bloque; crucialmente, **`2d3e11b_bag5_mf` terminó #1 tanto en `main6` como en `reserve6`**.
2. **Monitor secuencial CUSUM en vivo (`live_engine.py`):** tras cada cierre real con retorno neto $r_k$, el motor acumula desviaciones negativas respecto a la media esperada $\mu_0$ por encima de una holgura $k_s$:
   $$
   S_k = \max\!\Big(0,\; S_{k-1} + (\mu_0 - r_k) - k_s\Big), \qquad \text{Alerta} \iff S_k \ge h_{\text{CUSUM}}
   $$
   Si el deterioro real excede el umbral $h_{\text{CUSUM}}$, el bot envía una alerta inmediata por Telegram para auditar deriva frente al backtest.

### Tabla comparativa de ablación (`1m_npy`, 48 meses `2023-01` a `2026-12-13`)

| Variante | `main6` Total | `main6` DD_m / DD_h | `main6` `t/día` | `reserve6` Total | `reserve6` DD_m / DD_h | `reserve6` `t/día` | Lectura empírica |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: | :--- |
| **`2d3e11b_bag5_mf` ★** | **+391,13 %** | −6,70 % / −17,21 % | **+3,66** | **+143,11 %** | −12,56 % / −24,51 % | **+2,13** | **Ganador #1 en ambos universos (default vivo)** |
| `2d3e11b_legacy` | +373,66 % | −6,30 % / −16,73 % | +3,69 | +132,12 % | −15,73 % / −21,69 % | +1,93 | Base etapa 9 (1 semilla, 0,19 %) |
| `7e_legacy` | +358,42 % | −9,58 % / −16,73 % | +3,56 | +139,85 % | −18,65 % / −26,61 % | +1,95 | Base etapa 8 (mayor drawdown mensual) |
| `2d3e11b_bag5_mtm` | +299,00 % | −8,21 % / −17,21 % | +3,30 | +130,73 % | −12,56 % / −23,82 % | +1,98 | MTM −3 % corta rebotes intra-mes (`2025-02/03`) |
| `2d3e11b_prod` | +245,87 % | **−5,30 %** / −17,01 % | +3,25 | +105,89 % | −12,08 % / **−20,90 %** | +1,89 | Menor DD mensual (`VolSz` frena `SOL`/`DOGE`) |
| `2d3e11b_prod_19` | +242,16 % | −5,31 % / −17,02 % | +3,22 | +104,11 % | −12,11 % / −20,97 % | +1,87 | Control a 0,19 % (confirma +3,7 pp del Maker-First) |
| `7e_prod` | +241,62 % | −7,05 % / −17,07 % | +3,06 | +95,67 % | −13,56 % / −21,71 % | +1,72 | Retador etapa 8 (superado por `2d+3e+11b`) |
| `2d3e11b_oof_refit` | +195,70 % | −9,66 % / −17,07 % | +2,81 | +117,93 % | **−9,81 %** / −22,65 % | +2,06 | Decaimiento 36 m + 23 hojas sobreajusta en `main6` |

---

## 7. Límites honestos antes de dinero real

- **Sigue siendo un backtest hasta completar Testnet:** aunque el simulador horario iguala bit a bit al motor vivo, la tasa real de llenado Maker (`LIMIT_MAKER`) y el deslizamiento exacto en volatilidad extrema solo se confirman operando en Testnet y luego con capital pequeño en Mainnet.
- **Concentración de ganancias en meses de tendencia:** al ser una estrategia spot solo largos, pasa ~8 meses de 48 en `0,00 %` (efectivo) y genera la mayor parte del retorno en los grandes impulsos (`2023-01`, `2024-03`, `2024-11`, `2026-08`).
- **Drawdown horario real vs mensual:** a cierre de mes el peor retroceso es `−6,70 %`, pero intradía *Mark-to-Market* la cuenta llegó a retroceder **`−17,21 %`** desde máximo antes de recuperarse; el tamaño de capital real debe tolerar ese rango sin intervención manual emocional.
- **Muestra limitada en reglas finas (`3e`, `11b`):** aunque las reglas generalizaron positivamente en `reserve6` (`+143,11 %`, `t = +2,13`), el PBO (`0,457` en `main6`) recuerda no añadir más filtros ad-hoc mirando el pasado.

---

## 8. Diez sugerencias avanzadas para seguir mejorando el margen (100 % trading puro)

Todas las mejoras propuestas actúan estrictamente sobre la calidad de la señal, la microestructura de ejecución o la gestión del riesgo comercial (sin intereses ni productos pasivos):

1. **Variables exógenas de derivados y libro L2 (flujo real de mercado):** incorporar *funding rate* perpetuo de 8 h, cambio porcentual del *Open Interest* (`24h`/`72h`) y desequilibrio del libro de órdenes (*order book imbalance* en los 5 mejores niveles) para distinguir rupturas spot genuinas de apretones sobreapalancados.
2. **Objetivo normalizado por volatilidad y exceso sobre BTC (`alpha target`):** entrenar el modelo de 72 h sobre el retorno ajustado por riesgo $y^*_{72} = \big(r_{72}(s) - \beta_s r_{72}(\text{BTC})\big) / \text{atr}_{s,t}$, reduciendo la dominancia de episodios extremos de `DOGE`/`SOL` durante el ajuste de los árboles.
3. **Ensamble heterogéneo por familias de modelos:** combinar LightGBM (`bagged_8020`) con **CatBoost** (árboles simétricos) y una regresión **Ridge/Huber** sobre variables estandarizadas por rango transversal; al bajar la correlación $\rho$ entre modelos de distintas familias, cae mucho más la varianza en `1,05 × q90`.
4. **Regresión multi-cuantil (*Quantile Loss* $\tau \in \{0{,}25, 0{,}50, 0{,}75\}$):** predecir no solo la media esperada $\hat{y}_{72}$ sino el cociente de asimetría $\hat{q}_{0.75} / |\hat{q}_{0.25}|$, filtrando compras donde la cola bajista esperada invalida el recorrido alcista.
5. **Calibración conformal (*Split Conformal Prediction*) para umbrales dinámicos:** sustituir el multiplicador estático `1,05` de `2d` por el límite inferior de un intervalo de predicción conformal libre de distribución, que se ensancha automáticamente cuando crece el error reciente de validación.
6. **Freno mensual MTM adaptativo por régimen de volatilidad:** en vez de un `-3 %` MTM rígido (que cortó rebotes de `2025-02`/`2025-03`), escalar el freno MTM a la volatilidad realizada de BTC (p. ej. $-\max(4{,}5\,\%,\; 2{,}5\cdot\sigma_{30\text{d}}^{\text{BTC}})$) para frenar desplomes sistémicos sin estrangular oscilaciones normales.
7. **Dimensionamiento acotado con techo de correlación transversal (*Risk Parity* suave):** acotar el peso de cada slot en una banda estrecha `[0,85× .. 1,15×]` y penalizar ligeramente entradas simultáneas cuando la correlación promedio de 7 días entre monedas abiertas supere `0,85`, evitando infraponderar a los líderes alcistas mientras se contiene el riesgo concentrado.
8. **Enrutamiento Maker adaptativo con re-cotización controlada:** mejorar `placeMakerFirstBuy` para leer el ancho del *spread* y la profundidad en el primer nivel del libro; si el *spread* supera 3 bps, re-cotizar hasta 2 veces al nuevo *best bid* dentro de la ventana de 25 s antes del fallback Taker, empujando la tasa Maker real por encima del 85 %.
9. **Universo líquido rotativo sin sesgo de supervivencia (Top-12 mensual por volumen 30 d):** evaluar mensualmente la selección automática de las 6 monedas con mayor volumen spot de 30 días y menor *spread* efectivo dentro de una cesta auditable (excluyendo *stablecoins*), permitiendo que el bot acompañe la liquidez del ciclo sin quedar anclado a monedas envejecidas.
10. **Control secuencial SPRT y *Kill-Switch* de ejecución real:** añadir junto al monitor CUSUM una prueba secuencial de razón de verosimilitud (*SPRT*) sobre la brecha $(\text{fill}_{\text{real}} - \text{ref}_{\text{señal}})$ que pause automáticamente entradas nuevas si el deslizamiento real promedio excede `10 bps` durante más de 5 operaciones consecutivas.

---

## Reproducción y comandos principales

```powershell
# 1. Descargar velas exactas 1m desde 2020-01 (sin VPN si data.binance.vision bloquea)
cd E:\GitHub\binance-trading-bot\binance-research
.\.venv\Scripts\python pullback\descargar.py --monedas BTCUSDT ETHUSDT BNBUSDT XRPUSDT SOLUSDT DOGEUSDT ADAUSDT LINKUSDT AVAXUSDT LTCUSDT TRXUSDT DOTUSDT --desde 2020-01 --salida v3_research\tmp\k1m_2020 --hilos 16

# 2. Evaluar los 48 meses en main6 + reserve6, regenerar gráficos y reentrenar el mes vigente
cd E:\GitHub\binance-trading-bot
npm run multitf:eval
.\binance-research\.venv\Scripts\python binance-research\multitf\prod_charts.py
npm run multitf:retrain

# 3. Suite completa de pruebas (TypeScript + Node + Python + paridad 1:1)
npx tsc --noEmit
npm test
npm run test:python
npm run test:multitf
```
