"""Traduction des fichiers hors chaîne (JSON du projet) en arguments du contrat.

Les fichiers de l'outbox gardent leur forme d'origine (champs en snake_case : `model_hash`, `clinic_id`…) ;
le contrat parle camelCase. Ce module est la seule frontière entre les deux, et il n'envoie QUE ce que le
schéma du contrat autorise : empreintes, identités de cliniques, effectifs, stratégie, métriques.
Jamais de poids, jamais de donnée patient.
"""
from __future__ import annotations

from common.fingerprint import fingerprint


def privacy_label(privacy) -> str:
    """Paramètres de confidentialité déclarés par la clinique -> texte court ancré (ex. « none », « dp:eps=1.0 »)."""
    if not privacy:
        return "none"
    mechanism = str(privacy.get("mechanism", "none"))
    extras = ",".join(f"{k}={privacy[k]}" for k in sorted(privacy) if k != "mechanism")
    label = mechanism if not extras else f"{mechanism}:{extras}"
    return "".join(ch if (ch.isalnum() or ch in " _.:=,+/-") else "_" for ch in label)[:120] or "none"


def stats_n_samples(stats: dict) -> int:
    """Nombre de patients d'une clinique, d'après ses agrégats (identique pour toutes les variables)."""
    return int(next(iter(stats["features"].values()))["n_total"])


def metrics_payload(metrics: dict) -> dict:
    return {
        "accuracy": metrics["accuracy"],
        "logLoss": metrics["log_loss"],
        "f1Macro": metrics["f1_macro"],
        "evalSize": metrics["eval_size"],
        "evalSet": metrics["eval_set"],
    }


def round_payload(record: dict, with_contributions: bool) -> dict:
    """Enregistrement de round (fichier du serveur) -> argument d'AnchorRound.

    `with_contributions=False` : configuration B (modèles seulement) — le round est ancré avec ses
    retenues/écartées mais sans la liste des empreintes de contributions, qui n'ont pas été ancrées."""
    contributions = []
    if with_contributions:
        for c in record["contributions"]:
            entry = {"clinicId": c["clinic_id"], "contributionHash": c.get("update_hash") or c.get("stats_hash")}
            if c.get("n_samples") is not None:
                entry["nSamples"] = int(c["n_samples"])
            contributions.append(entry)
    return {
        "round": record["round"],
        "recordHash": fingerprint(record),
        "modelHash": record["model_hash"],
        "parentRound": record["parent_round"],
        "parentModelHash": record["parent_model_hash"],
        "scalerHash": record["scaler_hash"],
        "strategy": record["strategy"],
        "accepted": list(record["accepted"]),
        "rejected": [{"clinicId": x["clinic_id"], "reason": x["reason"]} for x in record["rejected"]],
        "contributions": contributions,
        "metrics": metrics_payload(record["metrics"]),
    }
