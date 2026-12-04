"""Côté AUDITEUR — vérification d'une décision et RECONSTITUTION de sa provenance.

Pour une décision DEC-xxxx, on vérifie, avec le registre comme référence :
  1. l'EXPLICATION n'a pas été modifiée (empreinte recalculée = empreinte ancrée avec la décision) ;
  2. le fichier de décision est conforme à ce qui est ancré ;
  3. le MODÈLE est certifié (et non révoqué), et son fichier est intact ;
  4. chaque round, du modèle utilisé jusqu'au round 0 : compte rendu, modèle, scaler ;
  5. chaque CONTRIBUTION : fichier intact, signature de la clinique valide ;
  6. la chaîne du registre elle-même (registre local : contrôle bloc par bloc).
puis on AFFICHE l'arbre : décision -> modèle -> round n -> ... -> round 0, avec retenues/écartées et identifiants de transaction.

Aucun réentraînement : on compare des empreintes. Code de sortie 0 = vérifiée, 1 = anomalie.

Usage :
    python -m common.verify --decision DEC-8217deeb086bf524
"""
import argparse
import re
import sys

from anchoring.facade import make_backend
from anchoring.ledger import Ledger
from common.console import setup_console
from common.model import CLASS_NAMES
from common.workspace import Workspace
from services.provenance import audit_decision


def print_report(report, full: bool = False) -> None:
    tree = report.tree
    d = tree.get("decision")
    if d:
        print(f"Decision {d['id']}  ({d['clinicId']}, patient {d['casePseudonym']})")
        print(f"  diagnostic : {CLASS_NAMES.get(d['predictedClass'], d['predictedClass'])}, probabilite {d['probability']:.1%}, "
              f"statut {d['status']}   tx {d['txId'][:16]}...\n")
    top, per_round = [], {}
    for c in report.checks:
        m = re.match(r"(?:round|contribution):(\d+)", c.node or "")
        (per_round.setdefault(int(m.group(1)), []) if m else top).append(c)

    def show(c) -> None:
        tag = "[OK]      " if c.ok else "[ANOMALIE]"
        print(f"{tag} {c.label}" + (f"  - {c.detail}" if c.detail else ""))

    for c in top:
        show(c)
    for r in sorted(per_round, reverse=True):          # du modele utilise vers le round 0
        checks = per_round[r]
        if full or not all(c.ok for c in checks):
            for c in checks:
                show(c)
        else:
            sigs = sum(1 for c in checks if c.id == "signature")
            print(f"[OK]       round {r} : {len(checks)} controles (compte rendu, modele, "
                  f"{sigs} contribution(s) et signature(s)" + (", scaler" if r == 0 else "") + ")")
    rounds = tree.get("rounds")
    if rounds:
        print("\nProvenance (du modele utilise jusqu'au round 0) :")
        for rnd in rounds:
            m = rnd["metrics"]
            print(f"  round {rnd['round']:>2}  modele {rnd['modelHash'][:12]}...  strategie={rnd['strategy']:<9} "
                  f"precision={m.get('accuracy', 0):.3f}  tx {rnd['txId'][:12]}...")
            rejected = ", ".join(x["clinicId"] for x in rnd["rejected"]) or "aucune"
            print(f"            retenues : {', '.join(rnd['accepted'])}   ecartees : {rejected}")
            for c in rnd["contributions"]:
                if c.get("hash") is None:
                    print(f"              - {c['clinicId']} : (contribution non ancree dans cette configuration)")
                    continue
                flag = "" if (c["fileOk"] and c["signatureOk"]) else "   <-- ANOMALIE"
                why = f"   ECARTEE : {c['reason']}" if c["status"] == "rejected" else ""
                print(f"              - {c['clinicId']} : {c['hash'][:16]}...  n={c['nSamples']}  tx {c['txId'][:12]}...{why}{flag}")
            if rnd["round"] == 0:
                print(f"            scaler : {rnd['scalerHash'][:16]}...  (point de depart)")
    print(f"\nRESULTAT : {'DECISION VERIFIEE' if report.verdict == 'VERIFIED' else 'ANOMALIE DETECTEE'}"
          f"   ({report.elapsed_ms:.1f} ms)")


def main() -> None:
    setup_console()
    parser = argparse.ArgumentParser(description="Verifie une decision et reconstitue sa provenance")
    parser.add_argument("--decision", required=True, help="ex. DEC-8217deeb086bf524")
    parser.add_argument("--ledger", choices=("local", "fabric"), default=None)
    parser.add_argument("--full", action="store_true", help="afficher chaque controle (un par ligne)")
    args = parser.parse_args()
    import os
    ws = Workspace.default()
    kind = args.ledger or os.environ.get("FEDTRACE_LEDGER", "local")
    backend = make_backend(kind, ws)
    report = audit_decision(ws, Ledger(backend, ws.federation, "AuditorMSP"), args.decision, backend)
    print_report(report, args.full)
    sys.exit(0 if report.verdict == "VERIFIED" else 1)


if __name__ == "__main__":
    main()
