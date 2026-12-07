"""Feature flags avaluats per a l'usuari de la petició.

El frontend en rep només el resultat (`{nom: bool}`), mai les regles: qui és
desenvolupador o quin percentatge té cada flag es queda al servidor.
"""
from fastapi import APIRouter

from app.api.deps import FlagConfigDep, OptionalCurrentUser, require_flag
from app.core.feature_flags import evaluate_all

router = APIRouter(prefix="/api/feature-flags", tags=["feature flags"])


@router.get("", response_model=dict[str, bool])
def read_feature_flags(user: OptionalCurrentUser, config: FlagConfigDep) -> dict[str, bool]:
    return evaluate_all(user.id if user else None, config)


# Ruta de demostració de l'spike: existeix al codi desplegat però respon 404
# fins que `demo_banner` s'activa per a qui la crida.
@router.get("/demo", dependencies=[require_flag("demo_banner")])
def read_demo() -> dict[str, str]:
    return {"message": "Feature flag demo_banner actiu"}
