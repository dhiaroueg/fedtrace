"""Lecture et VALIDATION des fichiers de patients (première étape avant tout calcul).

Rôle : lire les CSV des cliniques et du serveur et vérifier qu'ils respectent les règles du projet,
AVANT de calculer le moindre agrégat ou d'entraîner quoi que ce soit.

Vérifications :
- colonnes exactes : Age, Gender, RF, Anti_CCP, CRP, ESR, label ;
- valeurs numériques réellement numériques (pas de NaN ni d'infini) ;
- Gender vaut uniquement Male ou Female ;
- label vaut uniquement 0, 1 ou 2 ;
- Age présent et compris entre 0 et 120 ;
- marqueurs biologiques (RF, Anti_CCP, CRP, ESR) non négatifs ; une valeur vide = valeur manquante.

ATTENTION : les données du dépôt sont SYNTHÉTIQUES (générées pour ressembler à une cohorte de
polyarthrite rhumatoïde). Le sujet interdit d'utiliser des données de patients réels : voir data/DATA.md."""


import csv
import math
from pathlib import Path

EXPECTED_COLUMNS = ["Age", "Gender", "RF", "Anti_CCP", "CRP", "ESR", "label"]

# Ordre des variables d'entree du modele (ne jamais le changer en cours de projet)
FEATURE_ORDER = ["Age", "Gender", "RF", "Anti_CCP", "CRP", "ESR"]

# Variables numeriques continues : celles qui recoivent un scaler
NUMERIC_FEATURES = ["Age", "RF", "Anti_CCP", "CRP", "ESR"]

GENDER_ENCODING = {"Male": 1.0, "Female": 0.0}
VALID_LABELS = {"0": 0, "1": 1, "2": 2}

# Bornes plausibles (min, max). None = pas de borne.
PLAUSIBLE_RANGES = {
    "Age": (0.0, 120.0),
    "RF": (0.0, None),
    "Anti_CCP": (0.0, None),
    "CRP": (0.0, None),
    "ESR": (0.0, None),
}


class DataValidationError(ValueError):
    """Le fichier ne respecte pas le format attendu."""


def _parse_number(raw: str, column: str, line_no: int):
    raw = raw.strip()
    if raw == "":
        return None  # valeur manquante
    try:
        value = float(raw)
    except ValueError:
        raise DataValidationError(f"Ligne {line_no}, {column} : valeur non numerique '{raw}'")
    if not math.isfinite(value):
        raise DataValidationError(f"Ligne {line_no}, {column} : valeur infinie ou NaN")
    low, high = PLAUSIBLE_RANGES[column]
    if (low is not None and value < low) or (high is not None and value > high):
        raise DataValidationError(f"Ligne {line_no}, {column} : {value} hors des bornes plausibles {low}..{high}")
    return value


def load_records(csv_path) -> list:
    """Lit et valide un CSV de patients. Retourne une liste de dictionnaires."""
    csv_path = Path(csv_path)
    if not csv_path.exists():
        raise FileNotFoundError(f"Fichier introuvable : {csv_path}")

    with open(csv_path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames != EXPECTED_COLUMNS:
            raise DataValidationError(f"Colonnes inattendues : {reader.fieldnames} (attendu : {EXPECTED_COLUMNS})")

        records = []
        for line_no, row in enumerate(reader, start=2):  # ligne 1 = en-tete
            if not any((v or "").strip() for v in row.values()):
                continue  # ligne vide (ex. fin de fichier)

            gender = row["Gender"].strip()
            if gender not in GENDER_ENCODING:
                raise DataValidationError(f"Ligne {line_no} : Gender inconnu '{gender}'")
            label = row["label"].strip()
            if label not in VALID_LABELS:
                raise DataValidationError(f"Ligne {line_no} : label inconnu '{label}'")
            if row["Age"].strip() == "":
                raise DataValidationError(f"Ligne {line_no} : Age manquant (obligatoire)")

            record = {col: _parse_number(row[col], col, line_no) for col in NUMERIC_FEATURES}
            record["Gender"] = GENDER_ENCODING[gender]
            record["label"] = VALID_LABELS[label]
            records.append(record)

    if not records:
        raise DataValidationError("Le fichier ne contient aucun patient")
    return records


def summarize(records: list) -> dict:
    """Petit resume d'un fichier deja valide (pour verification)."""
    missing = {col: sum(1 for r in records if r[col] is None) for col in NUMERIC_FEATURES}
    labels = {k: sum(1 for r in records if r["label"] == k) for k in (0, 1, 2)}
    males = sum(1 for r in records if r["Gender"] == 1.0)
    return {"patients": len(records), "missing": missing, "labels": labels, "males": males}


if __name__ == "__main__":
    # Verification de tous les fichiers du projet :
    #     python -m common.dataset
    root = Path(__file__).resolve().parent.parent
    files = [
        root / "data" / "clinic_1" / "train.csv",
        root / "data" / "clinic_2" / "train.csv",
        root / "data" / "clinic_3" / "train.csv",
        root / "data" / "server" / "val.csv",
        root / "data" / "server" / "test.csv",
    ]
    for path in files:
        name = path.relative_to(root)
        try:
            s = summarize(load_records(path))
        except (FileNotFoundError, DataValidationError) as e:
            print(f"[REFUSE] {name} -> {e}")
            continue
        manquants = "  ".join(f"{k}={v}" for k, v in s["missing"].items())
        print(f"[OK] {name}")
        print(f"     patients={s['patients']}  hommes={s['males']}  "
              f"sains={s['labels'][0]}  seropositifs={s['labels'][1]}  seronegatifs={s['labels'][2]}")
        print(f"     manquants : {manquants}")