"""Outil en ligne de commande pour piloter et inspecter le registre d'une exécution.

    python -m anchoring.ctl status            état du registre (hauteur, contenu, intégrité) et des files d'ancrage
    python -m anchoring.ctl verify            vérifie la chaîne de blocs (code de sortie 0 = intègre, 1 = altérée)
    python -m anchoring.ctl down              SIMULE une panne du registre (registre local)
    python -m anchoring.ctl up                simule le redémarrage
    python -m anchoring.ctl flush             rejoue les ancrages restés en file d'attente
    python -m anchoring.ctl blocks --last 5   derniers blocs (fonction, signataire, transaction)

Le registre local est un fichier : `down` pose un drapeau que tous les processus respectent (ils reçoivent alors
« registre indisponible » et mettent leurs ancrages en file d'attente), comme si le réseau Fabric était arrêté.
"""
from __future__ import annotations

import argparse
import sys

from anchoring.crosscheck import crosscheck
from anchoring.facade import Anchoring, make_backend
from anchoring.ledger import Ledger
from anchoring.local_ledger import LedgerCorrupted
from common.console import setup_console
from common.workspace import AGGREGATOR, DEFAULT_CLINICS, Workspace


def _queues(ws: Workspace, clinics: list) -> list:
    rows = []
    for actor in [*clinics, AGGREGATOR]:
        if not ws.queue_path(actor).exists():
            continue
        status = Anchoring(ws, actor, "C", backend=_NullBackend()).status()
        rows.append(status)
    return rows


class _NullBackend:
    """Sert seulement à lire une file d'attente sans toucher au registre."""

    def submit(self, msp, fn, args):  # pragma: no cover - jamais appelé
        raise RuntimeError("lecture seule")

    def evaluate(self, msp, fn, args):  # pragma: no cover - jamais appelé
        raise RuntimeError("lecture seule")


def cmd_status(ws: Workspace, kind: str, clinics: list) -> int:
    backend = make_backend(kind, ws)
    print(f"Registre : {kind}   federation : {ws.federation}")
    if kind == "local":
        print(f"  fichier   : {ws.ledger_path}")
        try:
            print(f"  etat      : {'ARRETE (panne simulee)' if backend.is_down() else 'en service'}")
            report = backend.verify_chain()
            print(f"  hauteur   : {report.height} blocs   chaine : {'integre' if report.ok else 'ALTEREE - ' + '; '.join(report.errors)}")
        except LedgerCorrupted as exc:
            print(f"  chaine    : ALTEREE - {exc}")
            return 1
    try:
        s = Ledger(backend, ws.federation, "AuditorMSP").summary()
        print(f"  contenu   : {s['rounds']} rounds, {s['contributions']} contributions, {s['models']} modeles "
              f"({s['revokedModels']} revoque(s)), {s['decisions']} decisions")
    except Exception as exc:  # registre arrêté ou altéré : on le dit, sans planter
        print(f"  contenu   : illisible ({exc})")
    rows = _queues(ws, clinics)
    if rows:
        print("Files d'ancrage :")
        for r in rows:
            print(f"  {r['actor']:<11} en attente {r['pending']:>3}   ancres {r['done']:>3}   refuses {r['rejected']:>3}   bloques {r['stuck']:>3}")
    return 0


def cmd_verify(ws: Workspace, kind: str, clinics: list) -> int:
    clinics_and_aggregator = [*clinics, AGGREGATOR]
    backend = make_backend(kind, ws)
    if kind != "local":
        print("La verification bloc par bloc est propre au registre local ; avec Fabric, le reseau (endossement + orderer) l'assure.")
        return 0
    try:
        report = backend.verify_chain()
    except LedgerCorrupted as exc:
        print(f"CHAINE ALTEREE : {exc}")
        return 1
    print(f"{'CHAINE INTEGRE' if report.ok else 'CHAINE ALTEREE : ' + '; '.join(report.errors)}  ({report.height} blocs)")
    if not report.ok:
        return 1
    cross = crosscheck(ws, backend, clinics_and_aggregator)
    if cross["checked"]:
        print(f"RECOUPEMENT : {cross['checked']} confirmation(s) des acteurs " +
              ("toutes retrouvees dans le registre" if not cross["problems"] else "- ANOMALIE :"))
        for p in cross["problems"]:
            print(f"  {p}")
    return 0 if not cross["problems"] else 1


def cmd_blocks(ws: Workspace, last: int) -> int:
    backend = make_backend("local", ws)
    for b in backend.blocks()[-last:]:
        print(f"#{b['number']:>4}  {b['hash'][:12]}...  {b['caller']:<14} {b['function']:<20} tx {b['txId'][:12]}...")
    return 0


def cmd_flush(ws: Workspace, kind: str, clinics: list) -> int:
    backend = make_backend(kind, ws)
    done = rejected = 0
    for _ in range(10):
        progress = 0
        for actor in [*clinics, AGGREGATOR]:
            if not ws.queue_path(actor).exists():
                continue
            report = Anchoring(ws, actor, "C", backend).flush()
            progress += report.done + report.rejected
            done += report.done
            rejected += report.rejected
        if progress == 0:
            break
    pending = sum(r["pending"] for r in _queues(ws, clinics))
    print(f"Rejeu : {done} ancrage(s) transmis, {rejected} refuse(s), {pending} encore en attente")
    return 0 if pending == 0 and rejected == 0 else 1


def main() -> None:
    setup_console()
    parser = argparse.ArgumentParser(description="Pilotage du registre d'une execution FedTrace")
    parser.add_argument("command", choices=["status", "verify", "down", "up", "flush", "blocks"])
    parser.add_argument("--ledger", choices=("local", "fabric"), default=None)
    parser.add_argument("--clinics", nargs="+", default=DEFAULT_CLINICS)
    parser.add_argument("--last", type=int, default=10)
    args = parser.parse_args()
    import os
    ws = Workspace.default()
    kind = args.ledger or os.environ.get("FEDTRACE_LEDGER", "local")
    if args.command == "status":
        sys.exit(cmd_status(ws, kind, args.clinics))
    if args.command == "verify":
        sys.exit(cmd_verify(ws, kind, args.clinics))
    if args.command == "blocks":
        sys.exit(cmd_blocks(ws, args.last))
    if args.command == "flush":
        sys.exit(cmd_flush(ws, kind, args.clinics))
    if kind != "local":
        print("Seul le registre local peut etre arrete par cet outil (avec Fabric : arreter les conteneurs ou processus).")
        sys.exit(1)
    backend = make_backend("local", ws)
    backend.set_down(args.command == "down")
    print("Registre ARRETE (panne simulee) : les ancrages vont etre mis en file d'attente."
          if args.command == "down" else "Registre REDEMARRE : lancer  python -m anchoring.ctl flush  pour rejouer la file.")


if __name__ == "__main__":
    main()
