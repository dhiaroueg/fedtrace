"""
FedTrace - les CINQ scenarios de demonstration du sujet (section 9), executes et verifies de bout en bout.

    1. nominal                 federation -> diagnostic certifie -> empreintes ancrees -> audit "verifie"
    2. falsified_explanation   explication modifiee apres sa remise -> la verification le signale
    3. uncertified_model       modele remplace par un modele entraine hors federation -> la porte refuse
    4. malicious_clinic        contribution empoisonnee : robust l'ecarte (rejet ancre), fedavg l'integre
    5. outage                  registre arrete pendant des rounds : mise en file, rejeu, audit complet

Chaque scenario travaille dans un espace ISOLE (dossier temporaire) : rien ne touche outbox/ ni data/.
Code de sortie : 0 si tous les scenarios passent, 1 sinon.

Usage :
    python run_scenarios.py                       (les cinq)
    python run_scenarios.py --only outage nominal
    python run_scenarios.py --json results/scenarios.json
    python run_scenarios.py --ledger fabric       (les memes scenarios sur le reseau Fabric reel : voir docs/FABRIC.md)
"""
import argparse
import json
import sys
import time
from pathlib import Path

from common.console import setup_console
from services.scenarios import ALL_SCENARIOS


def main() -> None:
    setup_console()
    parser = argparse.ArgumentParser(description="Scenarios de demonstration FedTrace")
    parser.add_argument("--only", nargs="+", choices=list(ALL_SCENARIOS), help="ne lancer que ceux-la")
    parser.add_argument("--json", help="ecrire le compte rendu dans ce fichier JSON")
    parser.add_argument("--ledger", choices=("local", "fabric"), default="local", help="registre : local (defaut) ou reseau Fabric")
    args = parser.parse_args()

    env = None
    if args.ledger == "fabric":
        import os
        from common.workspace import ROOT, Workspace
        from services.ledger_env import FabricEnv
        native = ROOT / "fabric" / "native"
        # Sur Fabric la cle d'une clinique est enregistree UNE FOIS dans le registre permanent : toutes les executions
        # (run_federation, scenarios, console) doivent donc partager les memes cles, c'est-a-dire le meme dossier data/.
        shared = Workspace.default().data_dir
        if not (shared / "server" / "test.csv").exists():
            sys.exit(f"Donnees introuvables dans {shared} (attendu : server/test.csv et clinic_N/train.csv)")
        env = FabricEnv(os.environ.get("FEDTRACE_GATEWAY", "http://127.0.0.1:8088"), shared, native / "fabric_native.sh",
                        os.environ.get("FABRIC_HOME"))
        if not env._backend.health():
            sys.exit("Passerelle Fabric injoignable : lancer fabric/native/fabric_native.sh up, deploy, gateway (voir docs/FABRIC.md)")
        print(f"Registre : reseau Hyperledger Fabric ({env.gateway_url}) - chaque scenario prend une federation neuve\n")

    results, t0 = [], time.perf_counter()
    for i, name in enumerate(args.only or ALL_SCENARIOS, start=1):
        t = time.perf_counter()
        res = ALL_SCENARIOS[name](env=env) if env else ALL_SCENARIOS[name]()
        results.append(res)
        print(f"\n[{i}] {res.title}")
        for s in res.steps:
            print(f"    {'[OK]' if s['ok'] else '[KO]'} {s['label']}")
            if s["detail"]:
                print(f"         {s['detail']}")
        print(f"    => {'REUSSI' if res.passed else 'ECHEC'}  ({time.perf_counter() - t:.1f}s)")

    ok = sum(r.passed for r in results)
    print(f"\n{'=' * 60}\n{ok}/{len(results)} scenarios reussis en {time.perf_counter() - t0:.1f}s")
    if args.json:
        out = Path(args.json)
        out.parent.mkdir(parents=True, exist_ok=True)
        report = [{k: v for k, v in r.as_dict().items() if k != "data"} for r in results]      # "data" : objets internes, chemins locaux
        out.write_text(json.dumps(report, indent=2, ensure_ascii=False, default=str), encoding="utf-8")
        print(f"Compte rendu : {out}")
    sys.exit(0 if ok == len(results) else 1)


if __name__ == "__main__":
    main()
