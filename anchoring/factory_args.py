"""Options communes à tous les scripts qui ancrent : --config (A/B/C) et --ledger (local/fabric)."""
from __future__ import annotations

import argparse

from anchoring.facade import CONFIGS, Anchoring
from common.workspace import Workspace


def add_anchoring_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--config", choices=CONFIGS, default=None,
                        help="A = federation seule, B = ancrage des modeles, C = contributions + porte (defaut : C, ou $FEDTRACE_CONFIG)")
    parser.add_argument("--ledger", choices=("local", "fabric"), default=None,
                        help="registre : local (hash-chaine, sans infrastructure) ou fabric (defaut : local, ou $FEDTRACE_LEDGER)")


def anchoring_from_args(args: argparse.Namespace, ws: Workspace, actor: str) -> Anchoring:
    return Anchoring.from_options(ws, actor, config=args.config, ledger=args.ledger)
