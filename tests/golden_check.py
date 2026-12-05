
import json
import warnings
from pathlib import Path

import numpy as np

GOLDEN = json.loads((Path(__file__).parent / "golden.json").read_text(encoding="utf-8"))
TOLERANCE = 1e-9


def assert_matches_reference(round_no: int, model_hash: str, model_file: Path) -> bool:
    """Retourne True si l'empreinte est identique à la référence, False si seul l'arrondi flottant diffère."""
    want = GOLDEN["rounds"][str(round_no)]["model_hash"]
    if model_hash == want:
        return True
    model = json.loads(Path(model_file).read_text(encoding="utf-8"))
    ref = GOLDEN["weights"][str(round_no)]
    err = max(float(np.max(np.abs(np.asarray(model["W"]) - np.asarray(ref["W"])))),
              float(np.max(np.abs(np.asarray(model["b"]) - np.asarray(ref["b"])))))
    assert err <= TOLERANCE, (f"round {round_no} : poids différents de la référence (écart max {err:.3e} > {TOLERANCE:g}) : "
                              "ce n'est pas un simple arrondi flottant")
    warnings.warn(f"round {round_no} : empreinte différente de la référence Linux (écart max des poids {err:.1e}) : "
                  "arrondi flottant propre à cette plateforme, calcul identique à 1e-9 près", stacklevel=2)
    return False