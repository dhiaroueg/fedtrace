"""
FedTrace - lance une federation complete, du scaler jusqu'au dernier round.

Chaque etape est lancee comme un PROCESSUS SEPARE (python -m ...), comme si chaque clinique et le serveur
tournaient sur des machines differentes. Les fichiers de l'outbox jouent le role du reseau entre eux ;
le registre (local ou Fabric) est la seule chose qu'ils partagent en plus.

Deroulement :
    round 0 : clinic_stats x3 -> federated_scaler -> init_round0
    round r : local_train x3  -> aggregate             (r = 1..N)
    fin     : rejeu des ancrages restes en file d'attente, controle de la chaine

Configurations comparees par le sujet (§10) :
    A  federation seule                      (aucun ancrage)
    B  ancrage des modeles (journal)         (un ancrage par round)
    C  contributions + decisions + porte     (defaut)

Usage :
    python run_federation.py                                  (10 rounds, robust, configuration C, registre local)
    python run_federation.py --rounds 5 --strategy fedavg
    python run_federation.py --config A                       (federation seule : aucun registre)
    python run_federation.py --ledger fabric                  (reseau Fabric : voir docs/FABRIC.md)
    python run_federation.py --in-process                     (meme resultat, sans processus separes : plus rapide)
"""
import argparse
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from anchoring.facade import CONFIG_LABELS, CONFIGS, make_backend
from anchoring.ledger import Ledger
from common.console import setup_console
from common.workspace import DEFAULT_CLINICS, ROOT, Workspace, display_path

CLINICS = list(DEFAULT_CLINICS)


def child_env(ws: Workspace, config: str, ledger: str) -> dict:
    """Environnement des processus lances : ils retrouvent ainsi le meme espace de travail et le meme registre."""
    env = dict(os.environ)
    env.update({"FEDTRACE_DATA": str(ws.data_dir), "FEDTRACE_OUTBOX": str(ws.outbox), "FEDTRACE_FEDERATION": ws.federation,
                "FEDTRACE_CONFIG": config, "FEDTRACE_LEDGER": ledger, "PYTHONIOENCODING": "utf-8", "PYTHONPATH": str(ROOT)})
    return env


def run_step(env: dict, *module_and_args: str) -> None:
    """Lance 'python -m <module> <args>' dans un processus separe ; s'arrete en cas d'erreur."""
    result = subprocess.run([sys.executable, "-m", *module_and_args], cwd=ROOT, env=env,
                            capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode != 0:
        print(f"\nECHEC : {' '.join(module_and_args)}")
        print(result.stdout)
        print(result.stderr)
        raise SystemExit(1)


def read_round(ws: Workspace, r: int) -> dict:
    with open(ws.round_path(r), encoding="utf-8") as f:
        return json.load(f)


def federation_in_subprocesses(ws: Workspace, rounds: int, strategy: str, config: str, ledger: str,
                               attacker: str | None = None, attack_from: int = 3, factor: float = 10.0,
                               verbose: bool = True) -> list:
    """La federation complete, une etape = un processus. Retourne les comptes rendus de rounds (0..rounds)."""
    env = child_env(ws, config, ledger)
    t0 = time.perf_counter()
    for c in CLINICS:
        run_step(env, "clinic.clinic_stats", "--clinic", c)
    run_step(env, "server.federated_scaler")
    run_step(env, "server.init_round0")
    records = [read_round(ws, 0)]
    if verbose:
        print(f"{'round':>5} | {'retenues':<28} | {'ecartees':<10} | {'precision':>9} | {'log-loss':>8} | {'F1':>6} | {'modele':<12} | {'duree':>6}")
        print("-" * 104)
        m = records[0]["metrics"]
        print(f"{0:>5} | {'(scaler + modele initial)':<28} | {'-':<10} | {m['accuracy']:>9.3f} | {m['log_loss']:>8.4f} | "
              f"{m['f1_macro']:>6.3f} | {records[0]['model_hash'][:12]} | {time.perf_counter() - t0:>5.2f}s")
    for r in range(1, rounds + 1):
        t = time.perf_counter()
        for c in CLINICS:
            if attacker == c and r >= attack_from:
                run_step(env, "clinic.malicious_train", "--clinic", c, "--round", str(r), "--factor", str(factor))
            else:
                run_step(env, "clinic.local_train", "--clinic", c, "--round", str(r))
        run_step(env, "server.aggregate", "--round", str(r), "--strategy", strategy)
        rec = read_round(ws, r)
        records.append(rec)
        if verbose:
            m = rec["metrics"]
            rejected = ",".join(x["clinic_id"] for x in rec["rejected"]) or "-"
            print(f"{r:>5} | {','.join(rec['accepted']):<28} | {rejected:<10} | {m['accuracy']:>9.3f} | {m['log_loss']:>8.4f} | "
                  f"{m['f1_macro']:>6.3f} | {rec['model_hash'][:12]} | {time.perf_counter() - t:>5.2f}s")
    return records


def close_federation(ws: Workspace, config: str, ledger: str, strategy: str) -> dict | None:
    """Rejeu des ancrages restes en file d'attente puis controle du registre. Retourne un resume (None en config A)."""
    if config == "A":
        return None
    from services.federation import Federation
    fed = Federation(ws, config=config, strategy=strategy, ledger=ledger)
    flushed = fed.flush_all()
    led = Ledger(fed.backend, ws.federation, "AuditorMSP")
    summary = led.summary()
    chain = fed.backend.verify_chain() if hasattr(fed.backend, "verify_chain") else None
    return {"flush": flushed, "summary": summary, "chain_ok": None if chain is None else chain.ok,
            "height": None if chain is None else chain.height}


def main() -> None:
    setup_console()
    parser = argparse.ArgumentParser(description="Federation complete FedTrace")
    parser.add_argument("--rounds", type=int, default=10)
    parser.add_argument("--strategy", choices=["fedavg", "robust"], default="robust")
    parser.add_argument("--config", choices=CONFIGS, default="C", help="A = federation seule, B = modeles ancres, C = contributions + porte")
    parser.add_argument("--ledger", choices=("local", "fabric"), default="local")
    parser.add_argument("--outbox", help="dossier des resultats (defaut : outbox/)")
    parser.add_argument("--data", help="dossier des donnees (defaut : data/)")
    parser.add_argument("--in-process", action="store_true", help="tout dans un seul processus (resultats identiques)")
    args = parser.parse_args()

    base = Workspace.default()
    ws = Workspace(Path(args.data) if args.data else base.data_dir, Path(args.outbox) if args.outbox else base.outbox,
                   base.federation)
    ws.reset()                                   # on repart de zero : on efface les anciens resultats (jamais les donnees)
    print(f"=== Federation : {len(CLINICS)} cliniques, {args.rounds} rounds, strategie {args.strategy} ===")
    print(f"=== Configuration {CONFIG_LABELS[args.config]}" + (f"   registre : {args.ledger}" if args.config != "A" else "") + " ===\n")

    t = time.perf_counter()
    if args.in_process:
        from services.federation import Federation
        fed = Federation(ws, config=args.config, strategy=args.strategy, ledger=args.ledger)
        fed.run(args.rounds)
        records = [fed.records[r] for r in range(args.rounds + 1)]
        print(f"{'round':>5} | {'retenues':<28} | {'ecartees':<10} | {'precision':>9} | {'log-loss':>8} | {'modele':<12}")
        print("-" * 90)
        for rec in records:
            m = rec["metrics"]
            rejected = ",".join(x["clinic_id"] for x in rec["rejected"]) or "-"
            print(f"{rec['round']:>5} | {','.join(rec['accepted']) or '(initial)':<28} | {rejected:<10} | {m['accuracy']:>9.3f} | "
                  f"{m['log_loss']:>8.4f} | {rec['model_hash'][:12]}")
    else:
        records = federation_in_subprocesses(ws, args.rounds, args.strategy, args.config, args.ledger)
    rec = records[-1]

    closing = close_federation(ws, args.config, args.ledger, args.strategy)
    print(f"\nModele final : {display_path(ws.model_path(args.rounds))}")
    print(f"Empreinte    : {rec['model_hash']}")
    print(f"Historique   : {display_path(ws.round_path(0))} ... round_{args.rounds}.json")
    if closing:
        s = closing["summary"]
        print(f"\nRegistre ({args.ledger}) : {s['rounds']} rounds, {s['contributions']} contributions, {s['models']} modeles ancres"
              + (f", {closing['height']} blocs, chaine {'integre' if closing['chain_ok'] else 'ALTEREE'}" if closing["height"] is not None else ""))
        f = closing["flush"]
        if f["done"] or f["pending"]:
            print(f"Rejeu        : {f['done']} ancrage(s) rejoue(s), {f['pending']} encore en attente")
        print("Etape suivante :  python -m clinic.diagnose --clinic clinic_1 --row 5")
    print(f"Duree totale : {time.perf_counter() - t:.1f}s")


if __name__ == "__main__":
    main()
