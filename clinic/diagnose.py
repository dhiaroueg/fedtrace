"""Côté CLINIQUE — diagnostic d'un patient.

Étapes :
  1. PORTE DE CERTIFICATION : l'empreinte du modèle chargé est soumise au registre.
     Aucun round certifié ne correspond (modèle inconnu, révoqué, registre injoignable) -> diagnostic REFUSÉ.
  2. PSEUDONYME : HMAC-SHA256(clé secrète de la clinique, identifiant du patient)
     -> même patient = même pseudonyme dans SA clinique ; impossible à inverser sans la clé.
  3. PRÉDICTION : probabilités des 3 classes.
  4. EXPLICATION : contribution de chaque variable au score de la classe prédite (poids x valeur nettoyée).
     Stockée hors chaîne ; son EMPREINTE est ancrée.
  5. DÉCISION : enregistrement (modèle, explication, clinique, pseudonyme, probabilité, statut de validation)
     écrit dans outbox/<clinique>/decisions/<id>/ puis ANCRÉ (configuration C).

Simulation : le « nouveau patient » est une ligne de data/server/test.csv (jamais vue à l'entraînement).
Son identifiant simulé est « test.csv:<ligne> ».

Usage :
    python -m clinic.diagnose --clinic clinic_1 --row 5
    python -m clinic.diagnose --clinic clinic_1 --row 5 --model outbox/rogue_model.json
"""
import argparse
import json
import sys
from pathlib import Path

import numpy as np

from anchoring.facade import Anchoring
from anchoring.factory_args import add_anchoring_args, anchoring_from_args
from common.console import setup_console
from common.dataset import FEATURE_ORDER, load_records
from common.fingerprint import fingerprint
from common.model import CLASS_NAMES, load_model, predict_proba
from common.preprocess import load_scaler, transform
from common.pseudonym import pseudonymize
from common.workspace import Workspace, display_path

EXPLANATION_SCHEMA = "fedtrace.explanation.v1"
DECISION_SCHEMA = "fedtrace.decision.v1"


def latest_model_path(ws: Workspace) -> Path:
    """Le modèle global le plus récent (round le plus élevé)."""
    models = list(ws.models_dir.glob("round_*.json"))
    if not models:
        raise SystemExit("Aucun modele : lancer d'abord run_federation.py")
    return max(models, key=lambda p: int(p.stem.split("_")[1]))


def explain(params: dict, x: np.ndarray, predicted: int) -> list:
    """Contribution de chaque variable au score de la classe prédite : poids x valeur."""
    contributions = [
        {"feature": name, "value": round(float(x[j]), 6),
         "contribution": round(float(params["W"][predicted, j] * x[j]), 6)}
        for j, name in enumerate(FEATURE_ORDER)
    ]
    return sorted(contributions, key=lambda c: abs(c["contribution"]), reverse=True)


def run(ws: Workspace, clinic_id: str, row: int, model_path: Path | None = None,
        anchoring: Anchoring | None = None) -> dict:
    """Retourne toujours un dictionnaire ; `refused` vaut True si la porte de certification a dit non."""
    model_path = Path(model_path) if model_path else latest_model_path(ws)
    params, model_scaler_hash, model_hash = load_model(model_path)

    # 1. porte de certification
    gate = (anchoring.gate() if anchoring is not None else None)
    if gate is None:
        from services.gate import LocalFileGate
        gate = LocalFileGate(ws)
    verdict = gate.check(model_hash)
    base = {"model_path": model_path, "model_hash": model_hash, "gate": verdict}
    if not verdict.allowed:
        return {**base, "refused": True}

    scaler, scaler_hash = load_scaler(ws.scaler_path)
    if model_scaler_hash != scaler_hash:
        return {**base, "refused": True, "scaler_mismatch": True}

    # le patient
    records = load_records(ws.test_csv)
    if not 1 <= row <= len(records):
        raise SystemExit(f"--row doit etre entre 1 et {len(records)}")
    record = records[row - 1]
    X, y = transform([record], scaler)
    x = X[0]

    # 2. pseudonyme
    case_id = pseudonymize(ws, clinic_id, f"test.csv:{row}")

    # 3. prédiction
    proba = predict_proba(params, X)[0]
    predicted = int(proba.argmax())

    # 4. explication (stockée hors chaîne)
    explanation = {
        "schema": EXPLANATION_SCHEMA,
        "case_pseudonym": case_id,
        "model_hash": model_hash,
        "predicted_class": predicted,
        "predicted_label": CLASS_NAMES[predicted],
        "probabilities": {CLASS_NAMES[k]: round(float(p), 6) for k, p in enumerate(proba)},
        "intercept": round(float(params["b"][predicted]), 6),
        "contributions": explain(params, x, predicted),
        "method": "contribution lineaire : poids de la classe predite x valeur standardisee",
    }
    explanation_hash = fingerprint(explanation)

    # 5. décision
    decision = {
        "schema": DECISION_SCHEMA,
        "clinic_id": clinic_id,
        "case_pseudonym": case_id,
        "model_hash": model_hash,
        "model_round": verdict.round,
        "explanation_hash": explanation_hash,
        "predicted_class": predicted,
        "probability": round(float(proba[predicted]), 6),
        "validation_status": "pending",
    }
    decision_id = "DEC-" + fingerprint(decision)[:16]
    decision["decision_id"] = decision_id

    out_dir = ws.decisions_dir(clinic_id) / decision_id
    out_dir.mkdir(parents=True, exist_ok=True)
    with open(out_dir / "explanation.json", "w", encoding="utf-8") as f:
        json.dump(explanation, f, indent=2, sort_keys=True)
    with open(out_dir / "decision.json", "w", encoding="utf-8") as f:
        json.dump(decision, f, indent=2, sort_keys=True)

    # ancrage de la décision (empreinte du modèle + empreinte de l'explication)
    job = anchoring.anchor_decision(decision) if anchoring is not None else None
    return {**base, "refused": False, "decision": decision, "explanation": explanation, "dir": out_dir, "job": job,
            "proba": proba, "truth": int(y[0]), "case_id": case_id, "row": row}


def main() -> None:
    setup_console()
    parser = argparse.ArgumentParser(description="Diagnostic d'un patient par une clinique")
    parser.add_argument("--clinic", required=True)
    parser.add_argument("--row", type=int, required=True, help="numero du patient dans test.csv (1 = premier)")
    parser.add_argument("--model", help="modele a utiliser (defaut : le plus recent)")
    add_anchoring_args(parser)
    args = parser.parse_args()

    ws = Workspace.default()
    anchoring = anchoring_from_args(args, ws, args.clinic)
    out = run(ws, args.clinic, args.row, args.model, anchoring)

    print(f"Modele charge : {out['model_path'].name}  ({out['model_hash'][:16]}...)")
    gate = out["gate"]
    if out["refused"]:
        print(f"PORTE DE CERTIFICATION ({gate.mode}) : REFUS - {gate.reason}")
        if out.get("scaler_mismatch"):
            print("REFUS : le modele n'utilise pas le meme pretraitement que la clinique.")
        print("Aucun diagnostic n'est produit.")
        sys.exit(1)
    print(f"PORTE DE CERTIFICATION ({gate.mode}) : OK - {gate.reason}")

    d, e, proba = out["decision"], out["explanation"], out["proba"]
    print(f"\nPatient : test.csv ligne {out['row']}  ->  pseudonyme {out['case_id']}")
    print(f"Diagnostic : {CLASS_NAMES[d['predicted_class']].upper()}  (probabilite {proba[d['predicted_class']]:.1%})")
    print("  probabilites : " + "  ".join(f"{CLASS_NAMES[k]}={p:.1%}" for k, p in enumerate(proba)))
    print("Explication (contributions au score de la classe predite) :")
    for c in e["contributions"]:
        print(f"  {c['feature']:<9} valeur={c['value']:>7.3f}   contribution={c['contribution']:>+7.3f}")
    print(f"  biais de la classe       {e['intercept']:>+7.3f}")
    print(f"\n(verite terrain, pour la demonstration : {CLASS_NAMES[out['truth']]})")
    print(f"\nDecision      : {d['decision_id']}  (statut : pending)")
    print(f"Explication   : empreinte {d['explanation_hash']}")
    print(f"Fichiers      : {display_path(out['dir'])}")
    if out["job"] is not None:
        j = out["job"]
        print(f"Ancrage       : {j.status}" + (f"  (bloc {j.block_number}, tx {j.tx_id[:12]}...)" if j.tx_id else ""))


if __name__ == "__main__":
    main()
