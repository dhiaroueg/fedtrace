"""Affichage console sûr : un caractère que le terminal ne sait pas afficher ne doit jamais faire planter un script.

Sous Windows, la console peut être configurée en cp1252 : un « → » ou un « ≥ » provoquerait une
UnicodeEncodeError. On demande donc à Python de REMPLACER les caractères non affichables par « ? ».
"""
import sys


def setup_console() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
