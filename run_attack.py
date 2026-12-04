"""
FedTrace - SCENARIO "clinique malveillante" (section 9 du cahier des charges).

Rejoue la MEME federation deux fois, avec la MEME attaque :
    1. strategie robust  -> la contribution empoisonnee est ECARTEE, et ce rejet est ANCRE (preuve d'exclusion)
    2. strategie fedavg  -> la contribution est INTEGREE et le modele se degrade (visible aussi dans le registre)

A partir du round --start, la clinique --attacker envoie une contribution empoisonnee (clinic/malicious_train.py).
Les autres restent honnetes. Chaque etape est un processus separe ; la contribution empoisonnee est SIGNEE et ANCREE
avant l'agregation : la clinique ne peut pas nier l'avoir envoyee.

Les resultats de chaque experience sont dans results/attack_robust/ et results/attack_fedavg/
(modeles, contributions, comptes rendus de rounds, registre). outbox/ n'est pas touche.

Usage :
    python run_attack.py
    python run_attack.py --attacker clinic_3 --start 3 --rounds 10 --factor 10
    python run_attack.py --config B        (sans ancrage des contributions : l'exclusion existe mais n'est plus opposable)
"""
import argparse
import time
from pathlib import Path

from anchoring.facade import CONFIGS, make_backend
from anchoring.ledger import Ledger
from common.console import setup_console
from common.workspace import ROOT, Workspace, display_path
from run_federation import CLINICS, close_federation, federation_in_subprocesses


def experiment(strategy: str, attacker: str, start: int, rounds: int, factor: float, config: str, ledger: str,
               data: Path | None = None, results: Path | None = None) -> tuple:
    base = Workspace.default()
    ws = Workspace(data or base.data_dir, (results or ROOT / "results") / f"attack_{strategy}", base.federation)
    ws.reset()
    records = federation_in_subprocesses(ws, rounds, strategy, config, ledger, attacker=attacker, attack_from=start,
                                         factor=factor, verbose=False)
    closing = close_federation(ws, config, ledger, strategy)
    return ws, records, closing


def main() -> None:
    setup_console()
    parser = argparse.ArgumentParser(description="Scenario clinique malveillante : robust vs fedavg")
    parser.add_argument("--attacker", default="clinic_3", choices=CLINICS)
    parser.add_argument("--start", type=int, default=3, help="premier round empoisonne")
    parser.add_argument("--rounds", type=int, default=10)
    parser.add_argument("--factor", type=float, default=10.0)
    parser.add_argument("--config", choices=CONFIGS, default="C")
    parser.add_argument("--ledger", choices=("local", "fabric"), default="local")
    parser.add_argument("--data", help="dossier des donnees (defaut : data/)")
    parser.add_argument("--results", help="dossier des resultats (defaut : results/)")
    args = parser.parse_args()
    data = Path(args.data) if args.data else None
    results = Path(args.results) if args.results else None

    print(f"=== Attaque : {args.attacker} empoisonne a partir du round {args.start} (sign flip x{args.factor}) ===\n")
    t = time.perf_counter()
    ws_r, robust, close_r = experiment("robust", args.attacker, args.start, args.rounds, args.factor, args.config, args.ledger, data, results)
    ws_f, fedavg, _ = experiment("fedavg", args.attacker, args.start, args.rounds, args.factor, args.config, args.ledger, data, results)

    print(f"{'round':>5} | {'ROBUST : ecartees':<18} | {'precision':>9} | {'log-loss':>8} || "
          f"{'FEDAVG : precision':>18} | {'log-loss':>8}")
    print("-" * 86)
    for rr, rf in zip(robust, fedavg):
        r = rr["round"]
        flag = " <- attaque" if r >= args.start else ""
        rejected = ",".join(x["clinic_id"] for x in rr["rejected"]) or "-"
        print(f"{r:>5} | {rejected:<18} | {rr['metrics']['accuracy']:>9.3f} | {rr['metrics']['log_loss']:>8.4f} || "
              f"{rf['metrics']['accuracy']:>18.3f} | {rf['metrics']['log_loss']:>8.4f}{flag}")

    print(f"\nModele final ROBUST : precision {robust[-1]['metrics']['accuracy']:.3f}  ({robust[-1]['model_hash'][:16]}...)")
    print(f"Modele final FEDAVG : precision {fedavg[-1]['metrics']['accuracy']:.3f}  ({fedavg[-1]['model_hash'][:16]}...)")
    print("\nPreuve d'exclusion (robust, dernier round) :")
    for x in robust[-1]["rejected"]:
        print(f"  {x['clinic_id']} : {x['reason']}")

    if args.config != "A" and close_r:
        backend = make_backend(args.ledger, ws_r)
        led = Ledger(backend, ws_r.federation, "AuditorMSP")
        anchored = led.get_round(args.rounds)
        contrib = led.get_contribution(args.start, args.attacker)
        print("\nCe que le registre a retenu (experience robust) :")
        print(f"  round {args.rounds} : retenues {', '.join(anchored['accepted'])}  ecartees "
              f"{', '.join(x['clinicId'] for x in anchored['rejected']) or '-'}   (tx {anchored['txId'][:12]}...)")
        if contrib:
            print(f"  contribution de {args.attacker} au round {args.start} : empreinte {contrib['contributionHash'][:16]}..., "
                  f"signee, ancree AVANT l'agregation (tx {contrib['txId'][:12]}...)")
        print(f"  l'audit complet d'une decision de ce dossier :  FEDTRACE_OUTBOX={display_path(ws_r.outbox)} python -m common.verify --decision <id>")
    print(f"\nResultats complets : {display_path(ws_r.outbox)}/  et  {display_path(ws_f.outbox)}/")
    print(f"Duree totale : {time.perf_counter() - t:.1f}s")


if __name__ == "__main__":
    main()
