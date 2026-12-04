"""SIMULATION d'une clinique MALVEILLANTE (scénario de démonstration).

La clinique fait d'abord un entraînement honnête (comme local_train.py), puis elle EMPOISONNE sa
contribution avant de l'envoyer. Attaque utilisée :

    « sign flip + boost » :  poids_envoyés = global - FACTEUR x (poids_honnêtes - global)

    -> elle envoie le changement INVERSE de ce qu'elle a appris, amplifié FACTEUR fois.
       Avec une moyenne simple (fedavg), cela tire le modèle dans la mauvaise direction.

Le paquet respecte le protocole (bon round, bon modèle de départ, bon scaler) : il passe les contrôles de
« niveau 1 ». Seule la détection statistique (stratégie robust) peut l'écarter.

La contribution empoisonnée est ANCRÉE comme les autres (la clinique ne sait pas à l'avance qu'elle sera
détectée, ou ne cherche pas à se cacher) : c'est ce qui la rend NON RÉPUDIABLE.

Usage :
    python -m clinic.malicious_train --clinic clinic_3 --round 3
    python -m clinic.malicious_train --clinic clinic_3 --round 3 --factor 10
"""
import argparse

from anchoring.facade import Anchoring
from anchoring.factory_args import add_anchoring_args, anchoring_from_args
from clinic.local_train import build_update, publish_update, train_local
from common.console import setup_console
from common.model import load_model, params_to_vector, vector_to_params
from common.preprocess import load_dataset
from common.workspace import Workspace

DEFAULT_FACTOR = 10.0


def run(ws: Workspace, clinic_id: str, round_no: int, factor: float = DEFAULT_FACTOR,
        anchoring: Anchoring | None = None) -> dict:
    params, _, base_hash = load_model(ws.model_path(round_no - 1))
    X, y, scaler_hash = load_dataset(ws.train_csv(clinic_id), ws.scaler_path)

    # 1. entraînement honnête
    honest = train_local(params, X, y)

    # 2. empoisonnement : changement inverse, amplifié
    g = params_to_vector(params)
    h = params_to_vector(honest)
    poisoned = vector_to_params(g - factor * (h - g))

    # 3. paquet NORMAL en apparence (mêmes champs, même protocole), ancré puis envoyé
    update = build_update(round_no, clinic_id, base_hash, scaler_hash, len(y), poisoned)
    published = publish_update(ws, clinic_id, update, anchoring)
    return {"clinic_id": clinic_id, "round": round_no, "factor": factor, "update": update, **published}


def main() -> None:
    setup_console()
    parser = argparse.ArgumentParser(description="Clinique malveillante : contribution empoisonnee")
    parser.add_argument("--clinic", required=True)
    parser.add_argument("--round", type=int, required=True)
    parser.add_argument("--factor", type=float, default=DEFAULT_FACTOR)
    add_anchoring_args(parser)
    args = parser.parse_args()

    ws = Workspace.default()
    anchoring = anchoring_from_args(args, ws, args.clinic)
    r = run(ws, args.clinic, args.round, args.factor, anchoring)
    print(f"[ATTAQUE] {args.clinic} round {args.round} : sign flip x{args.factor}")
    print(f"Empreinte de la contribution empoisonnee : {r['hash']}")
    if r["job"] is not None:
        print(f"Ancrage : {r['job'].status}")


if __name__ == "__main__":
    main()
