"""Erreurs du registre : deux familles, qu'il ne faut jamais confondre.

* `LedgerUnavailable` : le registre est INJOIGNABLE (arrêté, réseau coupé, chaîne corrompue).
  Rien n'a été décidé. L'agent d'ancrage garde la demande en file d'attente et la rejoue plus tard.
* `ContractError` : le registre a répondu et a REFUSÉ l'écriture en vertu d'une règle du contrat
  (code `E_...`). Deux sous-cas :
    - erreur « réessayable » : une condition peut devenir vraie plus tard
      (le round parent n'est pas encore ancré, la contribution d'une clinique est encore en file…) ;
    - erreur définitive : la règle est violée pour de bon (écrasement, mauvaise identité, signature fausse…).
"""
from __future__ import annotations

# Codes d'erreur du contrat (identiques dans le contrat Python et dans le chaincode JavaScript).
E_UNAUTHORIZED = "E_UNAUTHORIZED"          # l'identité de l'appelant n'a pas le droit de faire cela
E_BAD_ARGUMENT = "E_BAD_ARGUMENT"          # argument mal formé
E_BAD_STATUS = "E_BAD_STATUS"              # transition de statut interdite
E_ROUND_CLOSED = "E_ROUND_CLOSED"          # le round est déjà agrégé : trop tard pour contribuer
E_PARENT_MISSING = "E_PARENT_MISSING"      # le round parent n'est pas (encore) ancré
E_PARENT_MISMATCH = "E_PARENT_MISMATCH"    # la référence au parent ne correspond pas au registre
E_ALREADY_ANCHORED = "E_ALREADY_ANCHORED"  # une valeur DIFFÉRENTE est déjà ancrée sous cette clé
E_CONTRIB_MISSING = "E_CONTRIB_MISSING"    # une contribution citée n'est pas (encore) ancrée
E_CONTRIB_MISMATCH = "E_CONTRIB_MISMATCH"  # l'empreinte citée diffère de celle qui a été ancrée
E_CONTRIB_OMITTED = "E_CONTRIB_OMITTED"    # une contribution ancrée est passée sous silence
E_MODEL_UNKNOWN = "E_MODEL_UNKNOWN"        # aucun round certifié ne correspond à cette empreinte
E_MODEL_REVOKED = "E_MODEL_REVOKED"        # modèle révoqué
E_NOT_FOUND = "E_NOT_FOUND"                # clé absente du registre
E_KEY_MISSING = "E_KEY_MISSING"            # la clinique n'a pas (encore) enregistré sa clé publique
E_KEY_CONFLICT = "E_KEY_CONFLICT"          # une AUTRE clé publique est déjà enregistrée
E_SIGNATURE_REQUIRED = "E_SIGNATURE_REQUIRED"
E_SIGNATURE_INVALID = "E_SIGNATURE_INVALID"

ALL_CODES = [
    E_UNAUTHORIZED, E_BAD_ARGUMENT, E_BAD_STATUS, E_ROUND_CLOSED, E_PARENT_MISSING, E_PARENT_MISMATCH,
    E_ALREADY_ANCHORED, E_CONTRIB_MISSING, E_CONTRIB_MISMATCH, E_CONTRIB_OMITTED, E_MODEL_UNKNOWN,
    E_MODEL_REVOKED, E_NOT_FOUND, E_KEY_MISSING, E_KEY_CONFLICT, E_SIGNATURE_REQUIRED, E_SIGNATURE_INVALID,
]

# Ce qui peut s'arranger avec le temps : l'agent réessaie au lieu d'abandonner.
RETRYABLE = frozenset({E_PARENT_MISSING, E_CONTRIB_MISSING, E_MODEL_UNKNOWN, E_KEY_MISSING})


class LedgerError(Exception):
    """Base de toutes les erreurs du registre."""


class LedgerUnavailable(LedgerError):
    """Registre injoignable : la demande doit être conservée et rejouée."""


class ContractError(LedgerError):
    """Écriture refusée par une règle du contrat."""

    def __init__(self, code: str, message: str):
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message

    @property
    def retryable(self) -> bool:
        return self.code in RETRYABLE
