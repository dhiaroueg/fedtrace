"""Recoupement des accusés de réception : une défense que la chaîne seule ne peut pas offrir.

Un registre LOCAL est un fichier : quelqu'un qui y a accès peut en retirer les derniers blocs sans casser
aucun chaînage (rien ne les suit). Mais chaque acteur (clinique, agrégateur) a gardé, dans sa propre file
d'ancrage, le numéro de bloc et l'identifiant de transaction que le registre lui a CONFIRMÉS.
Le recoupement vérifie que chacune de ces confirmations est toujours dans la chaîne :

    * bloc absent (chaîne tronquée)                 -> anomalie
    * bloc présent mais autre transaction (réécrit) -> anomalie

Avec Fabric, ce recoupement n'est pas nécessaire : le registre est répliqué chez les 4 organisations.
"""
from __future__ import annotations

import sqlite3

from common.workspace import AGGREGATOR, DEFAULT_CLINICS, Workspace


def receipts(ws: Workspace, actors: list) -> list:
    """(acteur, clé de déduplication, tx_id, numéro de bloc) de tout ce qui a été confirmé."""
    out = []
    for actor in actors:
        path = ws.queue_path(actor)
        if not path.exists():
            continue
        con = sqlite3.connect(path, timeout=30)
        try:
            rows = con.execute("SELECT dedup_key, tx_id, block_number FROM jobs "
                               "WHERE status = 'done' AND block_number IS NOT NULL ORDER BY id").fetchall()
        finally:
            con.close()
        out.extend((actor, key, tx_id, number) for key, tx_id, number in rows)
    return out


def crosscheck(ws: Workspace, backend, actors: list | None = None) -> dict:
    """Retourne {"checked": n, "problems": [...]}. Sans objet (ni blocs lisibles) : 0 contrôle, aucun problème."""
    if not hasattr(backend, "blocks"):
        return {"checked": 0, "problems": []}
    actors = actors or [*DEFAULT_CLINICS, AGGREGATOR]
    chain = backend.blocks()
    problems, checked = [], 0
    for actor, key, tx_id, number in receipts(ws, actors):
        checked += 1
        if number >= len(chain):
            problems.append(f"{actor} : « {key} » confirmé au bloc {number}, mais le registre ne compte que {len(chain)} blocs (chaîne tronquée ?)")
        elif chain[number]["txId"] != tx_id:
            problems.append(f"{actor} : « {key} » confirmé au bloc {number} par la transaction {tx_id[:12]}..., "
                            f"mais ce bloc contient maintenant {chain[number]['txId'][:12]}... (chaîne réécrite ?)")
    return {"checked": checked, "problems": problems}
