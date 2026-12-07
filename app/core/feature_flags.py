"""Feature flags: desacoblen el desplegament del codi de l'alliberament de la funcionalitat.

Cada flag es declara a `FLAGS` amb la referència de la feina que amaga (`US06`,
`TR07`, `#62`) i una data de caducitat. L'estat de cada entorn arriba per dues variables d'entorn:

- `FEATURE_FLAGS=nom=valor,nom=valor`, amb valor `on`, `off`, `developers` o un
  percentatge `0`-`100` (desenvolupadors més aquest percentatge d'usuaris).
- `FEATURE_DEVELOPERS=3,7`: identificadors d'usuari que veuen els flags en canary.

Un flag absent de `FEATURE_FLAGS` pren el seu `default`. Un desplegament no canvia
cap valor: un flag nou arriba apagat fins que algú el canvia a l'entorn.

Les variables es llegeixen en arrencar el procés; canviar-les vol dir recrear el
contenidor del backend amb la mateixa imatge (vegeu `scripts/deploy.py flag`).
"""
import hashlib
import logging
import os
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from functools import lru_cache

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class FeatureFlag:
    name: str
    description: str
    reference: str  # història d'usuari, requisit tècnic o issue: `US06`, `TR07`, `#62`
    expires: date
    default: str = "off"


@dataclass(frozen=True)
class Rollout:
    """A qui arriba un flag: un percentatge d'usuaris i, opcionalment, els desenvolupadors."""

    percent: int
    developers: bool


@dataclass(frozen=True)
class FlagConfig:
    rollouts: Mapping[str, Rollout]
    developers: frozenset[int]


# Registre únic. Un flag que ja és `on` a tots els entorns s'elimina del codi i d'aquí.
FLAGS: dict[str, FeatureFlag] = {
    flag.name: flag
    for flag in (
        FeatureFlag(
            name="demo_banner",
            description="Bàner de demostració a l'inici (spike de feature flags).",
            reference="spk/2-feature-flags",
            expires=date(2027, 1, 31),
        ),
    )
}

OFF = Rollout(percent=0, developers=False)


def parse_value(value: str) -> Rollout:
    """Converteix `on`, `off`, `developers` o `0`-`100` en un `Rollout`; altrament `ValueError`."""
    normalized = value.strip().lower()
    if normalized == "on":
        return Rollout(percent=100, developers=True)
    if normalized == "off":
        return OFF
    if normalized == "developers":
        return Rollout(percent=0, developers=True)
    if normalized.isdecimal() and 0 <= int(normalized) <= 100:
        return Rollout(percent=int(normalized), developers=True)
    raise ValueError(f"Invalid feature flag value: {value!r}")


def parse_config(
    environ: Mapping[str, str], flags: Mapping[str, FeatureFlag] = FLAGS
) -> FlagConfig:
    """Llegeix `FEATURE_FLAGS` i `FEATURE_DEVELOPERS`; un valor mal format atura l'arrencada."""
    rollouts = {name: parse_value(flag.default) for name, flag in flags.items()}
    for entry in filter(None, (part.strip() for part in environ.get("FEATURE_FLAGS", "").split(","))):
        name, separator, value = entry.partition("=")
        name = name.strip()
        if not separator or not name:
            raise ValueError(f"Invalid FEATURE_FLAGS entry: {entry!r}")
        if name not in flags:
            # Un flag retirat del codi pot quedar uns dies a l'entorn: no ha d'impedir arrencar.
            logger.warning("Ignoring unknown feature flag %r", name)
            continue
        rollouts[name] = parse_value(value)

    developers = set()
    for part in filter(None, (part.strip() for part in environ.get("FEATURE_DEVELOPERS", "").split(","))):
        if not part.isdecimal():
            raise ValueError(f"Invalid FEATURE_DEVELOPERS id: {part!r}")
        developers.add(int(part))
    return FlagConfig(rollouts=rollouts, developers=frozenset(developers))


@lru_cache(maxsize=1)
def current_config() -> FlagConfig:
    """Configuració del procés, llegida un sol cop de l'entorn."""
    return parse_config(os.environ)


def bucket(name: str, user_id: int) -> int:
    """Posició estable de 0 a 99 d'un usuari per a un flag: el mateix usuari, la mateixa resposta."""
    digest = hashlib.sha256(f"{name}:{user_id}".encode()).digest()
    return int.from_bytes(digest[:8], "big") % 100


def is_enabled(name: str, user_id: int | None, config: FlagConfig) -> bool:
    """Decideix si `name` està actiu per a l'usuari (o per a un visitant si `user_id` és `None`)."""
    if name not in config.rollouts:
        raise KeyError(f"Unknown feature flag: {name}")
    rollout = config.rollouts[name]
    if rollout.percent >= 100:
        return True
    if user_id is None:
        return False
    if rollout.developers and user_id in config.developers:
        return True
    return bucket(name, user_id) < rollout.percent


def evaluate_all(user_id: int | None, config: FlagConfig) -> dict[str, bool]:
    """Resultat de tots els flags per a un usuari: el que rep el frontend, sense les regles."""
    return {name: is_enabled(name, user_id, config) for name in config.rollouts}
