"""FedTrace - verifications de bout en bout sur le reseau Hyperledger Fabric REEL (rien n'est simule).

Prerequis : reseau demarre :  fabric_native.sh up ; fabric_native.sh deploy ; fabric_native.sh gateway   (voir docs/FABRIC.md)

    export FABRIC_HOME=/chemin/vers/fabric-samples-ou-binaires      (bin/, config/, builders/ccaas)
    python fabric/native/e2e.py                           (depuis la racine du projet)
    python fabric/native/e2e.py --json results/fabric_e2e.json

Ce que l'on verifie, directement contre les pairs :
  1. identites     le contrat lit l'identite dans le certificat X.509 (MSP) de l'appelant
  2. droits        l'auditeur ne peut pas ecrire ; une clinique ne peut pas revoquer un modele
  3. ecrasement    une contribution deja ancree ne peut pas etre remplacee ; la meme ecriture rejouee est idempotente
  4. 1 pair arrete 3 organisations sur 4 suffisent : la federation continue et tout est ancre
  5. 2 pairs arretes la majorite n'est plus atteinte : rien n'est ecrit, les ancrages attendent en file ;
                     apres redemarrage des pairs, la file est rejouee sans perte
  6. rattrapage    les pairs redemarres retrouvent la meme hauteur de registre que les autres

Le pair de l'agregateur n'est jamais arrete : la passerelle y est rattachee.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from anchoring.errors import E_ALREADY_ANCHORED, E_UNAUTHORIZED, ContractError, LedgerUnavailable  # noqa: E402
from anchoring.ledger import Ledger  # noqa: E402
from common import signing  # noqa: E402
from common.console import setup_console  # noqa: E402
from common.workspace import Workspace  # noqa: E402
from services.ledger_env import FabricEnv  # noqa: E402
from services.scenarios import new_run  # noqa: E402

NATIVE = Path(__file__).resolve().parent
SCRIPT = NATIVE / "fabric_native.sh"
RESULTS: list = []


def native(*args: str, timeout: int = 180) -> str:
    env = dict(os.environ)
    out = subprocess.run(["bash", str(SCRIPT), *args], capture_output=True, text=True, env=env, timeout=timeout)
    return out.stdout + out.stderr


def heights() -> dict:
    """Hauteur du registre (en blocs) vue par chaque pair."""
    found = re.findall(r"peer0\.(\w+)\.fedtrace\.com\s+hauteur du registre = (\d+)", native("status"))
    return {org: int(h) for org, h in found}


def check(check_id: str, label: str, ok: bool, detail: str = "", started: float | None = None) -> bool:
    seconds = round(time.perf_counter() - started, 1) if started else None
    RESULTS.append({"id": check_id, "label": label, "ok": bool(ok), "detail": detail, "seconds": seconds})
    print(f"  {'[OK]' if ok else '[KO]'} {label}" + (f"\n         {detail}" if detail else ""), flush=True)
    return bool(ok)


def expect_refusal(code: str, fn) -> tuple:
    """Execute fn() et attend un ContractError du code donne. Retourne (ok, detail)."""
    try:
        fn()
    except ContractError as exc:
        return exc.code == code, f"{exc.code} : {exc.message}"
    except LedgerUnavailable as exc:
        return False, f"registre injoignable (attendu : {code}) : {exc}"
    return False, "l'ecriture a ete ACCEPTEE (attendu : refus)"


def wait_same_height(timeout: float = 120.0) -> dict:
    deadline = time.time() + timeout
    h = {}
    while time.time() < deadline:
        h = heights()
        if len(h) == 4 and len(set(h.values())) == 1:
            return h
        time.sleep(3)
    return h


def main() -> int:
    setup_console()
    parser = argparse.ArgumentParser(description="Verifications de bout en bout sur Fabric")
    parser.add_argument("--json", help="ecrire le compte rendu dans ce fichier")
    args = parser.parse_args()

    gateway = os.environ.get("FEDTRACE_GATEWAY", "http://127.0.0.1:8088")
    env = FabricEnv(gateway, Workspace.default().data_dir, SCRIPT, os.environ.get("FABRIC_HOME"))
    if not env._backend.health():
        print(f"Passerelle injoignable ({gateway}) : lancer fabric_native.sh up, deploy, gateway (docs/FABRIC.md)")
        return 2
    base = Path(tempfile.mkdtemp(prefix="fedtrace_e2e_"))
    t_all = time.perf_counter()

    # ------------------------------------------------------------------------------ 1-3. regles du contrat
    print("\n[A] Regles du contrat sur le reseau reel")
    t = time.perf_counter()
    ws, fed = new_run(env, base / "rules", "rules")
    fed.run(1)
    fed.flush_all()
    backend = fed.backend
    fid = ws.federation
    check("setup", "federation de test ancree (rounds 0 et 1)", fed.pending_count() == 0,
          f"federation {fid}, 2 rounds, {fed.pending_count()} ancrage(s) en attente", t)

    t = time.perf_counter()
    expected = {"AggregatorMSP": "aggregator", "Clinic1MSP": "clinic_1", "Clinic2MSP": "clinic_2", "Clinic3MSP": "clinic_3"}
    seen = {msp: Ledger(backend, fid, msp).who_am_i() for msp in expected}
    ok = all(seen[m].get("msp") == m for m in expected)
    check("identities", "le contrat reconnait chaque organisation d'apres son certificat",
          ok, "; ".join(f"{m} -> {seen[m].get('role')}/{seen[m].get('clinicId')}" for m in expected), t)

    model = fed.records[1]["model_hash"]
    t = time.perf_counter()
    ok, detail = expect_refusal(E_UNAUTHORIZED, lambda: Ledger(backend, fid, "AuditorMSP").revoke_model(model, "essai"))
    check("auditor_readonly", "l'auditeur (lecture seule) ne peut pas ecrire", ok, detail, t)
    t = time.perf_counter()
    ok, detail = expect_refusal(E_UNAUTHORIZED, lambda: Ledger(backend, fid, "Clinic1MSP").revoke_model(model, "essai"))
    check("clinic_cannot_revoke", "une clinique ne peut pas revoquer un modele (reserve a l'agregateur)", ok, detail, t)

    # une contribution pour le round 2 (ouvert : le round 1 est ancre) : la premiere passe, une AUTRE est refusee
    t = time.perf_counter()
    signer = signing.ClinicSigner("clinic_1", ws.signing_key_path("clinic_1"))
    led1 = Ledger(backend, fid, "Clinic1MSP")
    base_model = fed.records[1]["model_hash"]

    def contribution(digest: str):
        message = signing.contribution_message(round_no=2, clinic_id="clinic_1", contribution_hash=digest, n_samples=100,
                                               privacy="none", base_model_hash=base_model, federation=fid)
        return led1.anchor_contribution(2, digest, 100, "none", base_model, signer.sign(message))

    first = contribution("a" * 64)
    check("anchor_once", "une contribution signee est ancree (bloc valide par la majorite)", first.block_number is not None,
          f"tx {first.tx_id[:16]}..., bloc {first.block_number}", t)
    t = time.perf_counter()
    ok, detail = expect_refusal(E_ALREADY_ANCHORED, lambda: contribution("b" * 64))
    check("no_overwrite", "une valeur DIFFERENTE sous la meme cle est refusee (pas d'ecrasement)", ok, detail, t)
    t = time.perf_counter()
    again = contribution("a" * 64)
    check("idempotent", "la MEME ecriture rejouee est acceptee sans creer de bloc (idempotence)",
          again.block_number is None, "aucun nouveau bloc", t)

    # ------------------------------------------------------------------------------ 4-6. pannes de pairs
    print("\n[B] Pannes de pairs (majorite : 3 organisations sur 4)")
    t = time.perf_counter()
    ws2, fed2 = new_run(env, base / "resilience", "resil")
    fed2.run(1)
    fed2.flush_all()
    check("setup2", "federation de resilience ancree (rounds 0 et 1)", fed2.pending_count() == 0,
          f"hauteurs des pairs : {heights()}", t)

    t = time.perf_counter()
    print(native("peer-stop", "clinic3").strip())
    fed2.run_round(2)
    deferred = fed2.pending_count()
    # La passerelle bascule sur un autre pair d'entree quand celui de la clinique est arrete (fabric/gateway/lib.js :
    # entryOrder / tryEntries), et le reseau met un instant a ecarter le pair arrete de son plan d'endossement : si un
    # ancrage est tout de meme differe (file d'attente durable), l'agent le rejoue. Rien n'est perdu ; on mesure le
    # delai de reprise.
    deadline = time.time() + 120
    while fed2.pending_count() and time.time() < deadline:
        fed2.flush_all()
        if fed2.pending_count():
            time.sleep(4)
    s = Ledger(fed2.backend, ws2.federation, "AuditorMSP").summary()
    recovery = round(time.perf_counter() - t, 1)
    check("one_peer_down", "1 pair arrete : 3 organisations sur 4 suffisent, le round 2 est entierement ancre",
          fed2.pending_count() == 0 and s["rounds"] == 3 and s["contributions"] == 9,
          f"{s['rounds']} rounds, {s['contributions']} contributions ; {deferred} ancrage(s) differe(s) au premier passage, "
          f"tout ancre {recovery}s apres l'arret du pair", t)

    t = time.perf_counter()
    print(native("peer-stop", "clinic2").strip())
    fed2.run_round(3)
    pending = fed2.pending_count()
    check("two_peers_down", "2 pairs arretes : majorite impossible, RIEN n'est ecrit, les ancrages attendent en file",
          pending > 0, f"{pending} ancrage(s) en attente (la federation, elle, a continue d'apprendre)", t)

    t = time.perf_counter()
    print(native("peer-start", "clinic2").strip())
    print(native("peer-start", "clinic3").strip())
    time.sleep(8)                                     # le temps que les pairs se reconnectent au reseau
    flushed = {"pending": 1}
    for _ in range(6):
        flushed = fed2.flush_all()
        if flushed["pending"] == 0:
            break
        time.sleep(10)
    s = Ledger(fed2.backend, ws2.federation, "AuditorMSP").summary()
    check("replay", "pairs redemarres : la file est rejouee, sans perte ni doublon",
          flushed["pending"] == 0 and flushed["rejected"] == 0 and s["rounds"] == 4 and s["contributions"] == 12,
          f"{s['rounds']} rounds, {s['contributions']} contributions, {flushed['pending']} en attente", t)

    t = time.perf_counter()
    h = wait_same_height()
    check("catch_up", "les pairs redemarres ont rattrape les blocs manques (meme hauteur partout)",
          len(h) == 4 and len(set(h.values())) == 1, f"hauteurs : {h}", t)

    ok_all = all(r["ok"] for r in RESULTS)
    total = round(time.perf_counter() - t_all, 1)
    print(f"\n{'=' * 60}\n{sum(r['ok'] for r in RESULTS)}/{len(RESULTS)} verifications reussies en {total}s")
    if args.json:
        out = Path(args.json)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps({"checks": RESULTS, "seconds": total, "heights": h}, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"Compte rendu : {out}")
    return 0 if ok_all else 1


if __name__ == "__main__":
    sys.exit(main())
