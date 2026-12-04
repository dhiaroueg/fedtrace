"""Console web FedTrace : pilote le VRAI pipeline (bibliothèque standard uniquement, aucune dépendance en plus).

    python -m ui.server                       registre local (défaut)        ->  http://127.0.0.1:8000
    python -m ui.server --port 8080 --no-browser
    python -m ui.server --ledger fabric       sur le réseau Hyperledger Fabric (passerelle lancée : voir docs/FABRIC.md)

La console travaille dans un dossier TEMPORAIRE : jamais dans outbox/ ni dans data/. On peut tout casser sans risque.
Rien n'est simulé côté logique : chaque bouton appelle le code des services (fédération, porte de certification,
audit de provenance, scénarios) - exactement celui que lancent les scripts en ligne de commande.

Le serveur n'écoute que sur 127.0.0.1 et refuse les requêtes d'écriture venant d'une autre origine.
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from anchoring.crosscheck import crosscheck  # noqa: E402
from anchoring.errors import ContractError, LedgerUnavailable  # noqa: E402
from anchoring.facade import CONFIG_LABELS, CONFIGS  # noqa: E402
from anchoring.ledger import Ledger  # noqa: E402
from clinic import diagnose as diagnose_mod  # noqa: E402
from clinic import validate as validate_mod  # noqa: E402
from common.console import setup_console  # noqa: E402
from common.dataset import load_records  # noqa: E402
from common.model import CLASS_NAMES, save_model  # noqa: E402
from common.preprocess import load_scaler  # noqa: E402
from common.workspace import AGGREGATOR, DEFAULT_CLINICS, Workspace  # noqa: E402
from services.ledger_env import FabricEnv, LocalEnv  # noqa: E402
from services.provenance import audit_decision, audit_model  # noqa: E402
from services.scenarios import ALL_SCENARIOS, new_run  # noqa: E402

STATIC = Path(__file__).resolve().parent / "static"
CLASSES = [CLASS_NAMES[i] for i in sorted(CLASS_NAMES)]
MAX_ROUNDS = 12


class UserError(Exception):
    """Une demande impossible dans l'état actuel (message destiné à l'utilisateur de la console)."""


def _json_default(o):
    if isinstance(o, Path):
        return str(o)
    if isinstance(o, (np.floating, np.integer)):
        return o.item()
    if isinstance(o, np.ndarray):
        return o.tolist()
    if dataclasses.is_dataclass(o):
        return dataclasses.asdict(o)
    raise TypeError(f"non serialisable : {type(o).__name__}")


class Session:
    """Un espace de travail jetable + une fédération en cours."""

    def __init__(self, kind: str = "local"):
        self.kind = kind
        self.base = Path(tempfile.mkdtemp(prefix="fedtrace_console_"))
        if kind == "fabric":
            native = ROOT / "fabric" / "native"
            self.env = FabricEnv(os.environ.get("FEDTRACE_GATEWAY", "http://127.0.0.1:8088"), Workspace.default().data_dir,
                                 native / "fabric_native.sh", os.environ.get("FABRIC_HOME"))
        else:
            self.env = LocalEnv()
        self.runs = 0
        self.ws = self.fed = None
        self.cfg: dict = {}
        self.attack = {"on": False, "factor": 10.0}
        self.decisions: list = []
        self.backups: dict = {}
        self.ledger_backup: bytes | None = None
        self.events: list = []

    # ------------------------------------------------------------------ utilitaires
    def log(self, message: str, kind: str = "info") -> None:
        self.events.append({"t": time.strftime("%H:%M:%S"), "kind": kind, "msg": message})
        del self.events[:-80]

    def _need_run(self) -> None:
        if self.fed is None:
            raise UserError("Aucune fédération en cours : lancez-en une depuis l'onglet « Fédération ».")

    def _need_ledger(self) -> None:
        self._need_run()
        if self.fed.backend is None:
            raise UserError("Configuration A (fédération seule) : il n'y a pas de registre. Choisissez B ou C.")

    def _ledger(self) -> Ledger:
        self._need_ledger()
        return Ledger(self.fed.backend, self.ws.federation, "AuditorMSP")

    # ------------------------------------------------------------------ fédération
    def run(self, rounds=5, strategy="robust", config="C", attacker=False, factor=10.0, attack_from=3) -> None:
        rounds = max(0, min(int(rounds), MAX_ROUNDS if self.kind == "local" else 4))
        if strategy not in ("robust", "fedavg"):
            raise UserError("stratégie inconnue")
        if config not in CONFIGS:
            raise UserError("configuration inconnue")
        factor = max(1.0, min(float(factor), 1000.0))
        self.runs += 1
        t0 = time.perf_counter()
        self.ws, self.fed = new_run(self.env, self.base / f"run{self.runs}", "console", config, strategy)
        self.cfg = {"config": config, "strategy": strategy, "configLabel": CONFIG_LABELS[config], "ledger": self.kind}
        self.attack = {"on": bool(attacker), "factor": factor}
        self.decisions, self.backups, self.ledger_backup = [], {}, None
        self.fed.start()
        for r in range(1, rounds + 1):
            self.fed.run_round(r, {DEFAULT_CLINICS[-1]: factor} if attacker and r >= int(attack_from) else None)
        if config != "A":
            self.fed.flush_all()
        self.log(f"Fédération lancée : configuration {config}, stratégie {strategy}, {rounds} round(s)"
                 + (f", {DEFAULT_CLINICS[-1]} empoisonne à partir du round {int(attack_from)} (x{factor:g})" if attacker else "")
                 + f" - {time.perf_counter() - t0:.1f} s", "ok")

    def next_round(self, attacker=None, factor=None) -> None:
        self._need_run()
        r = max(self.fed.records) + 1
        if r > (MAX_ROUNDS if self.kind == "local" else 8):
            raise UserError("Nombre de rounds maximum atteint pour la console.")
        on = self.attack["on"] if attacker is None else bool(attacker)
        fac = self.attack["factor"] if factor is None else max(1.0, min(float(factor), 1000.0))
        self.attack = {"on": on, "factor": fac}
        t = self.fed.run_round(r, {DEFAULT_CLINICS[-1]: fac} if on else None)
        pending = self.fed.pending_count() if self.fed.backend else 0
        self.log(f"Round {r} terminé en {t.total_ms:.0f} ms" + (f" ({pending} ancrage(s) en file d'attente)" if pending else ""),
                 "warn" if pending else "ok")

    # ------------------------------------------------------------------ état
    def state(self) -> dict:
        if self.fed is None:
            return {"ready": False, "kind": self.kind, "configs": CONFIG_LABELS}
        fed, ws = self.fed, self.ws
        records = [fed.records[r] for r in sorted(fed.records)]
        out = {
            "ready": True, "kind": self.kind, "cfg": self.cfg, "attack": self.attack, "clinics": fed.clinics,
            "nTest": len(load_records(ws.test_csv)), "classes": CLASSES, "events": self.events[-40:],
            "rounds": [{"round": r["round"], "accepted": r["accepted"], "rejected": r["rejected"], "metrics": r["metrics"],
                        "modelHash": r["model_hash"], "strategy": r.get("strategy")} for r in records],
            "timings": [{"round": t.round, "totalMs": round(t.total_ms, 1), "anchoringMs": round(t.anchoring_ms, 1),
                         "wireBytes": t.wire_bytes, "txs": t.txs} for t in fed.timings],
            "decisions": self.decisions, "ledger": self._ledger_state(),
        }
        out["queue"] = self._queue_state()
        return out

    def _queue_state(self):
        if self.fed.backend is None:
            return None
        rows = []
        for actor in [*self.fed.clinics, AGGREGATOR]:
            try:
                rows.append(self.fed.anchoring(actor).status())
            except Exception:  # noqa: BLE001 - la file d'un acteur ne doit jamais empêcher d'afficher l'état
                pass
        return {"rows": rows, "pending": sum(r["pending"] for r in rows), "stuck": sum(r["stuck"] for r in rows),
                "rejected": sum(r["rejected"] for r in rows), "done": sum(r["done"] for r in rows)}

    def _ledger_state(self):
        b = self.fed.backend
        if b is None:
            return None
        info = {"kind": self.kind, "available": True, "down": False, "chainOk": True, "errors": [], "firstBad": None,
                "height": None, "head": None, "bytes": None, "blocks": [], "summary": None, "summaryError": None, "receipts": None}
        if self.kind == "local":
            info["down"] = b.is_down()
            info["available"] = not info["down"]
            rep = b.verify_chain()
            info.update(chainOk=rep.ok, errors=rep.errors, firstBad=rep.first_bad_block, height=rep.height, head=rep.head,
                        bytes=b.size_bytes())
            info["blocks"] = [{"number": x["number"], "hash": x["hash"], "previousHash": x["previousHash"], "caller": x["caller"],
                               "function": x["function"], "txId": x["txId"], "timestamp": x["timestamp"],
                               "keys": [k for k, _ in x["writes"]]} for x in b.blocks()]
            if rep.ok:
                cross = crosscheck(self.ws, b)
                info["receipts"] = {"checked": cross["checked"], "problems": cross["problems"]}
        else:
            info["available"] = b.health()
            info["down"] = not info["available"]
        try:
            info["summary"] = Ledger(b, self.ws.federation, "AuditorMSP").summary()
        except (LedgerUnavailable, ContractError) as exc:
            info["summaryError"] = str(exc)
        return info

    def block(self, i: int) -> dict:
        if self.kind != "local":
            raise UserError("Avec Fabric, les blocs sont conservés par les pairs (voir docs/FABRIC.md).")
        self._need_ledger()
        blocks = self.fed.backend.blocks()
        if not 0 <= i < len(blocks):
            raise UserError("bloc inexistant")
        return blocks[i]

    # ------------------------------------------------------------------ diagnostic
    def diagnose(self, clinic: str, row: int, model: str = "certified") -> dict:
        self._need_run()
        if clinic not in self.fed.clinics:
            raise UserError("clinique inconnue")
        n_test = len(load_records(self.ws.test_csv))
        if not 1 <= row <= n_test:
            raise UserError(f"le numéro de patient doit être compris entre 1 et {n_test}")
        model_path = None
        if model == "rogue":    # modèle entraîné hors fédération : mêmes dimensions, mêmes variables, autres poids
            model_path = self.base / f"rogue_{self.runs}.json"
            if not model_path.exists():
                _, scaler_hash = load_scaler(self.ws.scaler_path)
                rng = np.random.default_rng(7)
                save_model({"W": rng.normal(0, 1, (3, 6)), "b": rng.normal(0, 1, 3)}, scaler_hash, model_path)
        out = diagnose_mod.run(self.ws, clinic, row, model_path, anchoring=self.fed.anchoring(clinic))
        result = {"refused": bool(out["refused"]), "gate": out["gate"].as_dict(), "modelHash": out["model_hash"],
                  "usedModel": "rogue" if model == "rogue" else "federation"}
        if out["refused"]:
            self.log(f"Diagnostic REFUSÉ par la porte ({out['gate'].status}) : {out['gate'].reason}", "bad")
            return result
        d = out["decision"]
        job = out["job"]
        result.update(decision=d, explanation=out["explanation"], truth=CLASS_NAMES[out["truth"]], row=row,
                      classes=CLASSES, proba=[float(p) for p in out["proba"]], job=job.as_dict() if job else None)
        did = d["decision_id"]
        self.backups[did] = {n: (out["dir"] / n).read_text(encoding="utf-8") for n in ("explanation.json", "decision.json")}
        self.decisions = [x for x in self.decisions if x["id"] != did] + [{
            "id": did, "clinic": clinic, "row": row, "modelRound": d["model_round"], "label": out["explanation"]["predicted_label"],
            "probability": d["probability"], "validation": "pending", "tampered": [], "anchored": bool(job and job.status == "done"),
            "queued": bool(job and job.status == "pending")}]
        self.log(f"Diagnostic {did} : {out['explanation']['predicted_label']} ({d['probability']:.0%}), modèle du round {d['model_round']}", "ok")
        return result

    def _decision_dir(self, did: str) -> Path:
        self._need_run()
        d = next((x for x in self.decisions if x["id"] == did), None)
        if d is None:
            raise UserError("décision inconnue de cette session")
        return self.ws.decisions_dir(d["clinic"]) / did

    def validate(self, did: str, status: str, by: str | None = None) -> dict:
        self._need_ledger()
        d = next((x for x in self.decisions if x["id"] == did), None)
        if d is None:
            raise UserError("décision inconnue de cette session")
        if status not in ("validated", "rejected"):
            raise UserError("statut inconnu")
        clinic = by or d["clinic"]
        if clinic not in self.fed.clinics:
            raise UserError("clinique inconnue")
        job = validate_mod.run(self.ws, did, status, f"depuis la console ({clinic})", self.fed.anchoring(clinic))
        if job is not None and job.status == "done":
            d["validation"] = status
        self.log(f"{clinic} -> décision {did} : {status} : {job.status if job else 'non ancré'}"
                 + (f" ({job.last_error})" if job and job.last_error else ""), "ok" if job and job.status == "done" else "bad")
        return {"job": job.as_dict() if job else None, "by": clinic}

    def tamper(self, target: str, did: str | None = None) -> dict:
        if target in ("explanation", "decision"):
            path = self._decision_dir(did) / f"{target}.json"
            data = json.loads(path.read_text(encoding="utf-8"))
            if target == "explanation":
                removed = data["contributions"].pop(0)
                msg = f"facteur « {removed['feature']} » retiré de l'explication"
            else:
                data["probability"] = round(min(0.999999, float(data["probability"]) + 0.05), 6)
                msg = "probabilité du fichier de décision modifiée"
            path.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
            d = next(x for x in self.decisions if x["id"] == did)
            if target not in d["tampered"]:
                d["tampered"].append(target)
            self.log(f"{did} : {msg} (le registre n'a pas bougé)", "warn")
            return {"message": msg}
        if target == "ledger":
            if self.kind != "local":
                raise UserError("Le registre Fabric ne peut pas être modifié par un client : c'est précisément sa raison d'être.")
            self._need_ledger()
            path = self.ws.ledger_path
            raw = path.read_bytes()
            if self.ledger_backup is None:
                self.ledger_backup = raw
            rows = raw.splitlines()
            blocks = [json.loads(x) for x in rows]
            idx = next((i for i, b in enumerate(blocks) if b["function"] == "AnchorContribution" and i >= len(blocks) // 3), len(blocks) - 1)
            block = blocks[idx]
            if block["function"] == "AnchorContribution":
                block["args"][3] = str(int(block["args"][3]) + 1)          # le nombre d'échantillons déclaré est gonflé
                msg = f"bloc {idx} : nombre d'échantillons d'une contribution modifié (+1)"
            else:
                block["args"][-1] += " "
                msg = f"bloc {idx} modifié"
            rows[idx] = json.dumps(block, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
            path.write_bytes(b"\n".join(rows) + b"\n")
            self.fed.backend._reset()          # comme un NOUVEAU processus : il relit et revérifie toute la chaîne
            self.log(f"Registre falsifié : {msg}", "bad")
            return {"message": msg, "block": idx}
        raise UserError("cible inconnue")

    def restore(self, target: str, did: str | None = None) -> dict:
        if target in ("explanation", "decision"):
            path = self._decision_dir(did) / f"{target}.json"
            path.write_text(self.backups[did][f"{target}.json"], encoding="utf-8")
            d = next(x for x in self.decisions if x["id"] == did)
            d["tampered"] = [t for t in d["tampered"] if t != target]
            self.log(f"{did} : {target} restauré", "ok")
            return {}
        if target == "ledger":
            if self.ledger_backup is None:
                raise UserError("le registre n'a pas été modifié")
            self.ws.ledger_path.write_bytes(self.ledger_backup)
            self.ledger_backup = None
            self.fed.backend._reset()
            self.log("Registre restauré (copie d'origine)", "ok")
            return {}
        raise UserError("cible inconnue")

    # ------------------------------------------------------------------ registre
    def outage(self, down: bool) -> None:
        self._need_ledger()
        self.env.set_down(self.fed, bool(down))
        self.log("Registre ARRÊTÉ (panne simulée) : les ancrages vont en file d'attente" if down
                 else "Registre REDÉMARRÉ : lancer le rejeu de la file", "bad" if down else "ok")

    def flush(self) -> dict:
        self._need_ledger()
        rep = self.fed.flush_all()
        self.log(f"Rejeu de la file : {rep['done']} ancrage(s) transmis, {rep['pending']} en attente, {rep['rejected']} refusé(s)",
                 "ok" if rep["pending"] == 0 and rep["rejected"] == 0 else "warn")
        return rep

    def revoke(self) -> dict:
        self._need_ledger()
        h = self.fed.final_record()["model_hash"]
        job = self.fed.anchoring(AGGREGATOR).revoke_model(h, "revocation manuelle depuis la console")
        self.log(f"Modèle {h[:12]}… RÉVOQUÉ par l'agrégateur : {job.status if job else '-'}", "bad")
        return {"modelHash": h, "job": job.as_dict() if job else None}

    # ------------------------------------------------------------------ audit
    def audit(self, decision: str | None = None, model: str | None = None) -> dict:
        self._need_ledger()
        led = self._ledger()
        try:
            if decision:
                if self.cfg["config"] != "C":
                    raise UserError("Les décisions ne sont ancrées qu'en configuration C : l'audit d'une décision n'est pas possible ici.")
                report = audit_decision(self.ws, led, decision, self.fed.backend)
            else:
                report = audit_model(self.ws, led, model or self.fed.final_record()["model_hash"])
        except (LedgerUnavailable, ContractError) as exc:
            raise UserError(f"Audit impossible : le registre ne répond pas correctement ({exc})")
        return report.as_dict()

    # ------------------------------------------------------------------ scénarios
    def scenario(self, sid: str) -> dict:
        if sid not in ALL_SCENARIOS:
            raise UserError("scénario inconnu")
        t0 = time.perf_counter()
        res = ALL_SCENARIOS[sid](env=self.env)
        out = {"id": res.id, "title": res.title, "passed": res.passed, "steps": res.steps, "seconds": round(time.perf_counter() - t0, 1)}
        if "curve" in res.data:
            out["curve"] = res.data["curve"]
        if "report" in res.data:
            r = res.data["report"]
            out["report"] = {"verdict": r["verdict"], "checks": len(r["checks"]), "elapsedMs": r["elapsedMs"]}
        self.log(f"Scénario « {res.title} » : {'réussi' if res.passed else 'ÉCHEC'} ({out['seconds']} s)", "ok" if res.passed else "bad")
        return out


def load_measures() -> dict:
    path = ROOT / "results" / "measures.json"
    if not path.exists():
        return {"available": False}
    return {"available": True, **json.loads(path.read_text(encoding="utf-8"))}


SESSION: Session | None = None
LOCK = threading.RLock()


class Handler(BaseHTTPRequestHandler):
    server_version = "FedTraceConsole"

    def log_message(self, *args):  # silence
        pass

    def _send(self, code: int, payload, ctype: str = "application/json") -> None:
        raw = payload if isinstance(payload, bytes) else json.dumps(payload, default=_json_default).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", f"{ctype}; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(raw)

    def _fail(self, exc: Exception) -> None:
        if isinstance(exc, UserError):
            return self._send(400, {"error": str(exc)})
        if isinstance(exc, LedgerUnavailable):
            return self._send(503, {"error": f"registre indisponible : {exc}"})
        if isinstance(exc, ContractError):
            return self._send(400, {"error": f"{exc.code} : {exc.message}"})
        return self._send(500, {"error": f"{type(exc).__name__} : {exc}"})

    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        try:
            with LOCK:
                if u.path in ("/", "/index.html"):
                    return self._send(200, (STATIC / "index.html").read_bytes(), "text/html")
                if u.path == "/favicon.ico":
                    return self._send(204, b"", "image/x-icon")
                if u.path == "/api/state":
                    return self._send(200, SESSION.state())
                if u.path == "/api/block":
                    return self._send(200, SESSION.block(int(q.get("i", "0"))))
                if u.path == "/api/audit":
                    return self._send(200, SESSION.audit(q.get("decision"), q.get("model")))
                if u.path == "/api/bench":
                    return self._send(200, load_measures())
            self._send(404, {"error": "introuvable"})
        except Exception as exc:  # noqa: BLE001
            self._fail(exc)

    def do_POST(self):
        origin = self.headers.get("Origin")
        host = (self.headers.get("Host") or "").split(":")[0]
        if origin and urlparse(origin).hostname not in ("127.0.0.1", "localhost", host):
            return self._send(403, {"error": "origine refusée"})
        u = urlparse(self.path)
        try:
            n = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(n) or b"{}")
            S = SESSION
            with LOCK:
                p = u.path
                if p == "/api/run":
                    S.run(body.get("rounds", 5), body.get("strategy", "robust"), body.get("config", "C"),
                          body.get("attacker", False), body.get("factor", 10.0), body.get("attackFrom", 3))
                elif p == "/api/round":
                    S.next_round(body.get("attacker"), body.get("factor"))
                elif p == "/api/diagnose":
                    return self._send(200, {**S.diagnose(body.get("clinic", DEFAULT_CLINICS[0]), int(body.get("row", 5)),
                                                         body.get("model", "certified")), "state": S.state()})
                elif p == "/api/validate":
                    out = S.validate(body["id"], body["status"], body.get("by"))
                    return self._send(200, {**out, "state": S.state()})
                elif p == "/api/tamper":
                    out = S.tamper(body["target"], body.get("id"))
                    return self._send(200, {**out, "state": S.state()})
                elif p == "/api/restore":
                    out = S.restore(body["target"], body.get("id"))
                    return self._send(200, {**out, "state": S.state()})
                elif p == "/api/outage":
                    S.outage(bool(body.get("down")))
                elif p == "/api/flush":
                    S.flush()
                elif p == "/api/revoke":
                    S.revoke()
                elif p == "/api/scenario":
                    out = S.scenario(body["id"])
                    return self._send(200, {**out, "state": S.state()})
                else:
                    return self._send(404, {"error": "introuvable"})
                self._send(200, S.state())
        except KeyError as exc:
            self._send(400, {"error": f"paramètre manquant : {exc}"})
        except Exception as exc:  # noqa: BLE001
            self._fail(exc)


def serve(port: int = 8000, kind: str = "local", open_browser: bool = True, initial_rounds: int = 3) -> ThreadingHTTPServer:
    global SESSION
    SESSION = Session(kind)
    SESSION.run(initial_rounds if kind == "local" else 2, "robust", "C", False)
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    if open_browser:
        threading.Timer(0.8, lambda: webbrowser.open(f"http://127.0.0.1:{port}")).start()
    return server


def main() -> None:
    setup_console()
    parser = argparse.ArgumentParser(description="Console web FedTrace")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--ledger", choices=("local", "fabric"), default="local")
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    server = serve(args.port, args.ledger, not args.no_browser)
    print(f"Console FedTrace : http://127.0.0.1:{args.port}   (registre : {args.ledger} ; Ctrl+C pour arreter)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        if SESSION is not None:
            shutil.rmtree(SESSION.base, ignore_errors=True)


if __name__ == "__main__":
    main()
