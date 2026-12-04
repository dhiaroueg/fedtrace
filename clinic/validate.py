"""Côté CLINIQUE — statut de validation d'une décision (le médecin confirme ou infirme).

La décision est ancrée au statut « pending ». Le clinicien la VALIDE ou la REJETTE ; ce changement est ancré
à son tour (historique complet conservé : pending -> validated). Seule la clinique émettrice peut le faire,
et le statut est définitif (une décision validée ne peut plus être rejetée).

Usage :
    python -m clinic.validate --clinic clinic_1 --decision DEC-0123456789abcdef --status validated --note "confirme"
"""
import argparse
import sys

from anchoring.facade import Anchoring
from anchoring.factory_args import add_anchoring_args, anchoring_from_args
from common.console import setup_console
from common.workspace import Workspace


def run(ws: Workspace, decision_id: str, status: str, note: str, anchoring: Anchoring):
    return anchoring.update_decision_status(decision_id, status, note)


def main() -> None:
    setup_console()
    parser = argparse.ArgumentParser(description="Valider ou rejeter une decision (statut ancre)")
    parser.add_argument("--clinic", required=True)
    parser.add_argument("--decision", required=True)
    parser.add_argument("--status", required=True, choices=["validated", "rejected"])
    parser.add_argument("--note", default="")
    add_anchoring_args(parser)
    args = parser.parse_args()
    ws = Workspace.default()
    job = run(ws, args.decision, args.status, args.note, anchoring_from_args(args, ws, args.clinic))
    if job is None:
        print("Aucun registre dans cette configuration : le statut n'est pas ancre.")
        sys.exit(1)
    print(f"Statut {args.status} : {job.status}" + (f"  (bloc {job.block_number})" if job.block_number is not None else "")
          + (f"  [{job.last_error}]" if job.last_error else ""))
    sys.exit(0 if job.status == "done" else 1)


if __name__ == "__main__":
    main()
