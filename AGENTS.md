# Instrucciones del proyecto

## Objetivo del proyecto

- Esto es un proyecto de **trading**: la ganancia debe venir de comprar y vender, no de intereses.
- No propongas ni cuentes como mejora productos de interés o rendimiento pasivo (Binance Earn flexible o a plazo, staking, préstamos, ahorro). Tampoco los uses para volver positivo un mes en un backtest.
- Las estrategias se juzgan solo por el resultado de sus operaciones después de costos.

## Git

- El comando de git de este usuario es `git2`, no `git`. Usa `git2` en todos los comandos de git que sugieras o ejecutes.
- `git2` solo existe en WSL (`/home/popo/.local/bin/git2`). Ejecútalo así: `wsl -e bash -lic "cd /mnt/e/GitHub/binance-trading-bot && git2 ..."`.
- El autor de los commits es `tlou520 <212600710+tlou520@users.noreply.github.com>`. No debe salir otro autor. Verifica con `git2 var GIT_AUTHOR_IDENT` antes y con `git2 log -1 --format='%an <%ae>'` después del commit; si no es `tlou520`, avisa al usuario.
- Los mensajes de commit se escriben en **inglés**, sin trailer `Co-Authored-By`.
- Cuando el usuario diga "Haz commit": desde WSL con `git2`, agrega los últimos cambios, haz commit y **push** a la rama actual, y al final verifica que el autor sea `tlou520`.
- Fuera de eso, no hagas commit ni push sin que el usuario lo pida expresamente.
- La rama de trabajo actual es `Improvement-experiment-on-v3`. No cambies a `main` ni crees ramas sin confirmar.
- **GitHub CLI (`gh`) y repositorio de Samuel (`upstream`):** `gh` está instalado en WSL (`/usr/bin/gh`, también accesible desde Windows vía `gh`) para gestionar a futuro PRs o envíos hacia el repositorio de Samuel (`upstream`: `bermudezsamuelA/binance-trading-bot`). **Nunca** hagas push, PRs ni operaciones contra `upstream` salvo que el usuario lo pida expresamente.

## Ejecución del bot y VPN

- El usuario usa VPN. Mientras la VPN está activa, las llamadas a Binance (testnet incluida) pueden fallar, y el asistente no puede correr el bot ni probar conexiones con Binance.
- Para ejecutar el bot contra la testnet, el usuario debe desactivar la VPN y lanzarlo manualmente (`npm run dev` o `npm run start:python` y `npm run start:node`).
- Mientras el usuario lo corre así, el asistente no podrá usarse para esa parte: no pidas ni supongas que el asistente ejecutará el bot con Binance.
- Antes de sugerir comandos que llamen a Binance, recuerda al usuario que debe tener la VPN desactivada.
- Si un comando es necesario y el asistente no puede ejecutarlo (por ejemplo, porque requiere Binance o la VPN), no lo ejecutes: escríbelo como último paso de la respuesta, en un bloque de código, para que el usuario lo corra manualmente.

## Disco de instalación

- El disco C tiene poco espacio. Siempre que sugieras una descarga o instalación pesada, usa el disco E.
- Caché y temporales en E: pip (`PIP_CACHE_DIR=E:\pip-cache`), npm (`npm config set cache "E:\npm-cache" --global`), y `TMP`/`TEMP` apuntando a `E:\tmp`.
- Herramientas instaladas en E: Node.js en `E:\Programas\nodejs` (instalar con `winget install OpenJS.NodeJS.LTS --location "E:\Programas\nodejs"` o con el zip de nodejs.org si winget ignora la ruta).
- Las dependencias del proyecto (`node_modules`, `.venv`) están dentro de la carpeta del proyecto, que ya está en E.
- En WSL, las rutas del disco E son `/mnt/e/...`, nunca `/e/...`.

## Documentación

- Los documentos del proyecto están en `doc/` y están versionados en esta rama.
- **Lee primero `doc/resumen-ilustrado.md` en cada sesión nueva.** Es el documento de referencia: describe la estrategia vigente, la que se está trabajando para implementarla en el bot y probarla en trading real, y lo que falta para producción. Si cambia la estrategia vigente, actualiza ese documento.
- El detalle técnico de cada ronda de pruebas está en `doc/estrategias-multimarco.md`.
