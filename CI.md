# CI del backend

GitHub Actions pasa el análisis estático (Ruff), construye el backend y ejecuta todos los tests en cada push a cualquier rama y en cada PR hacia `main`. Los resultados se ven en la pestaña Actions.

## Qué se ejecuta en cada fase

| Cuándo | Qué se ejecuta | ¿Impide fusionar? |
|---|---|---|
| Push a cualquier rama | Ruff y todos los tests (`ci.yml`) | No: solo informa |
| Push a `release/*` o `hotfix/*` | Además, publica la imagen; desde `release/*` la despliega en staging (ver «Release y staging») | — |
| PR hacia `dev` o `release/*` | E2E de Playwright (`e2e-playwright.yml`) | No: la PR sale en rojo, pero `dev` y `release/*` no tienen checks obligatorios |
| PR hacia `main` | Ruff, tests, origen de la PR y E2E | Sí, «Backend required checks» (Ruff, tests y origen). Los E2E salen en rojo si fallan, pero no son obligatorios |

- Els E2E proven la branca homònima del frontend, si existeix, en les PR de `feat/*` cap a `dev` i de `release/*` o `hotfix/*` cap a `main`. Així es valida la combinació que s'integrarà. En la resta de casos, o sense feature homònima, proven la branca de destí (`dev`, `release/x.y` o `main`). Si aquesta tampoc existeix, fallen explícitament. En un push sense PR es manté la branca homònima i, si no existeix, es prova `dev` amb un avís; `paired_ref` registra la branca utilitzada. Després dels merges, `dev` es prova contra `dev`. Els push no cancel·len execucions d'altres commits.
- A `main` solo se llega desde `release/*` o `hotfix/*`. Una PR de `dev` directamente a `main` falla: hay que crear `release/x.y` desde `dev`.
- Un hotfix sale de `main` y, después de fusionarlo, se lleva también a `dev` con una PR desde `hotfix/*`. Si no, la siguiente release lo desharía.
- Proteger `dev` y `release/*` con checks obligatorios requiere permisos de administrador del repositorio, que el equipo no tiene.

## Análisis estático (Ruff)

El job `lint` de `ci.yml` pasa Ruff en cada push y PR, y forma parte de «Backend required checks»: un error de Ruff impide fusionar en `main`. Las reglas están en `ruff.toml` (E4, E7, E9 y F, sin las migraciones de `alembic/versions/`).

Para ejecutarlo en local con la misma versión que la CI, sin instalar nada, desde `backend`:

```bash
docker run --rm -v "$PWD":/io:z -w /io ghcr.io/astral-sh/ruff:0.17.4 check
```

En PowerShell, cambia `"$PWD":/io:z` por `"${PWD}:/io"`. Para corregir automáticamente lo que se pueda, añade `--fix` al final; revisa el diff antes de hacer commit.

Si se actualiza la versión de Ruff, cámbiala a la vez en `ci.yml` y aquí.

## Comprovacions de seguretat

Els jobs `dependency-audit` i `secret-scan` formen part de `Backend required
checks`. El job existent `lint` executa també `ruff check --select S app`:
no es repeteixen els tests ni s'afegeix un segon linter. Les regles `S`
analitzen l'aplicació, no els exemples ni els tests. L'única excepció és
`S606` a `app/start.py`, que executa l'ordre de confiança del contenidor
sense shell; queda documentada a `ruff.toml`.

- `pip-audit==2.10.1` resol i audita `requirements.txt` amb Python 3.13 en un
  contenidor temporal. Qualsevol vulnerabilitat coneguda o error de resolució
  fa fallar el job. L'informe JSON es conserva com a artefacte, també si falla.
- Gitleaks `8.30.1`, amb imatge fixada per digest, revisa tot l'historial
  disponible (`fetch-depth: 0`, `--log-opts=--all`) i censura els valors.
  `.gitleaksignore` només conté empremtes històriques revisades: UUID d'exemple,
  respostes simulades, una clau publicable i un fals positiu de `curl`.
  No s'exclouen directoris ni es toleren secrets nous.
- Els escàners no modifiquen dependències, no reben secrets de GitHub i no
  s'instal·len a la imatge de l'aplicació. No hi ha `continue-on-error`.

Reproducció des de `backend/` (Bash, Docker en marxa):

```bash
docker run --rm -v "$PWD:/src:ro" -w /src ghcr.io/astral-sh/ruff:0.17.4 check --no-cache --select S app
docker run --rm -v "$PWD:/src:ro" -w /src python:3.13-slim-bookworm sh -ec 'pip install --quiet pip-audit==2.10.1 && pip-audit -r requirements.txt --progress-spinner off'
docker run --rm -v "$PWD:/src:ro" -w /src zricethezav/gitleaks:v8.30.1@sha256:c00b6bd0aeb3071cbcb79009cb16a60dd9e0a7c60e2be9ab65d25e6bc8abbb7f git /src --redact --log-opts=--all --no-banner --verbose
```

En un worktree, cal muntar també el directori Git comú i definir `GIT_DIR` i
`GIT_WORK_TREE` dins del contenidor; la CI fa servir un checkout normal.
En PowerShell, el muntatge és `"${PWD}:/src:ro"`.
Qualsevol excepció nova s'ha de justificar i revisar; una credencial real
exposada requereix revocació, no una excepció. No es canvien les proteccions
de branca: on `required-checks` és obligatori, aquests controls també ho són.

El panell `qa-reports` recull els estats dels jobs de seguretat i l'artefacte
`backend-dependency-audit`. El darrer pas de `required-checks` avisa el seu
workflow `collect.yml`, també si les comprovacions fallen, amb el secret
existent `QA_REPORTS_TOKEN`. Sense aquest secret l'avís s'omet; es pot llançar
la recollida manualment. Aquest avís no altera el resultat dels controls.

## Tests

Para probarlo en local, abre Docker Desktop y ejecuta desde `backend`:

```bash
docker compose -f compose.ci.yaml up --build --wait --wait-timeout 180
docker compose -f compose.ci.yaml exec -T backend python -m unittest discover -s tests -v
```

Si falla, consulta los logs:

```bash
docker compose -f compose.ci.yaml logs --no-color
```

Al terminar, elimina el entorno de prueba:

```bash
docker compose -f compose.ci.yaml down --volumes --remove-orphans
```

La base de datos de prueba es temporal. Mantén `-f compose.ci.yaml` en los comandos para no tocar el entorno de desarrollo.

## Tests E2E

Mètriques: l'artefacte `test-metrics-e2e` (`metrics-e2e.json`) porta un cas per test de Playwright. El `duration_seconds` d'un cas és el de l'últim intent (el mateix que els `steps`), no la suma dels reintents; als dos repositoris es calcula igual.

El workflow `E2E Playwright Tests` ejecuta el seed y los tests de Playwright del frontend en cada PR a `dev`. Para reproducirlo en local hay dos opciones.

### Entorno aislado (recomendado)

`compose.e2e.yaml` levanta una base de datos vacía, el backend, el frontend, el seed y Playwright, sin publicar puertos ni tocar el entorno de desarrollo. No necesita `.env` ni tener Node o Playwright instalados. Desde `backend`:

```bash
sh scripts/run-e2e.sh
```

- El script para el entorno antes y después de cada ejecución, así que la base de datos empieza siempre vacía, aunque una ejecución anterior se interrumpiera.
- Devuelve el código de salida de Playwright.
- El informe queda en `e2e-report/playwright-report/index.html`, también si los tests fallan.
- Usa el frontend de `../frontend`. Para probar otra carpeta o rama: `FRONTEND_PATH=/ruta/al/frontend sh scripts/run-e2e.sh`.
- En PowerShell, el equivalente está en el [README](README.md#11-tests-e2e-amb-playwright).
- El backend de este entorno (y el de los workflows `e2e-playwright.yml`) arranca con `STRIPE_WEBHOOK_SECRET=whsec_e2e_only_not_a_real_secret`, un valor desechable que no es un secreto real: el seed y los tests ingresan saldo enviando al webhook de Stripe un pago firmado con él. No debe usarse en staging ni en producción.

### Sobre el entorno de desarrollo

Para probar los E2E contra el entorno levantado con `compose.yaml`, sigue [agents/backend.md](agents/backend.md#validació). El seed escribe en la base de datos de desarrollo de forma permanente y solo puede ejecutarse una vez, necesita que el backend tenga `STRIPE_WEBHOOK_SECRET` en el `.env` para ingresar saldo, y hace falta Python con dependencias, Node y Chromium en el host.

## Release y staging

Flujo: se crea `release/x.y` desde `dev` y, con cada push a esa rama, `ci.yml` pasa los tests, publica la imagen y la despliega en staging (job `deploy-staging`, solo si la variable `STAGING_DEPLOY_ENABLED` es `true`). Las correcciones de la release se hacen con PR hacia `release/x.y` y se vuelven a llevar a `dev`. Al fusionar `release/x.y` en `main`, la CI no vuelve a construir la imagen: despliega en producción la misma que se probó en staging (job `promote`). Los hotfix siguen el mismo camino desde `hotfix/*`, sin pasar por staging. Las PR hacia `main` se fusionan con «Create a merge commit»: con squash o rebase no se despliega nada.

Staging es el proyecto Compose `fintech-staging` en `/app/fintech-staging` del servidor: `compose.production.yaml` con el override `compose.staging.yaml` y su propio `.env.staging`. No comparte contenedores, volúmenes, base de datos ni credenciales con producción. Los detalles del despliegue y los pasos manuales en el servidor están en [agents/devops.md](agents/devops.md).

Para abrirlo desde tu ordenador, con un túnel SSH (la web y la API quedan en http://localhost:8082):

```bash
ssh -N -L 8082:127.0.0.1:8082 <usuario>@<servidor>
```

Panell de proves: l'últim pas de `ci.yml` (job de comprovacions requerides) i d'`e2e-playwright.yml` avisa el repo `qa-reports` perquè reculli les mètriques de l'execució. Necessita el secret `QA_REPORTS_TOKEN` (token personal amb permís «Actions: escriptura» només sobre `qa-reports`); sense el secret el pas no fa res, i mai fa fallar el job.
