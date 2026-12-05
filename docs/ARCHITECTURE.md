# Architecture de FedTrace

Ce document explique **comment le projet est construit** et **pourquoi chaque pièce existe**. Pour lancer le projet, voir le `README.md` ; pour Fabric, `docs/FABRIC.md`.

## 1. L'idée en une page

Un apprentissage fédéré protège les patients mais rend le modèle opaque. FedTrace ajoute **un registre qui ne contient que des empreintes** et qui
sert de **porte** : un modèle n'est utilisable que si son empreinte y est inscrite, par les bonnes personnes, dans le bon ordre.

```
 ┌───────────── HORS CHAÎNE (fichiers, privé) ─────────────┐        ┌──── SUR CHAÎNE (registre, partagé) ────┐
 │ patients (CSV)   modèles   mises à jour   explications  │        │ empreintes SHA-256 seulement           │
 │ clés privées     scaler    comptes rendus décisions     │ ─────► │ + identité de l'acteur (certificat)    │
 └─────────────────────────────────────────────────────────┘        │ + signature de la clinique             │
        ▲ l'audit recalcule les empreintes et les compare           │ + effectifs, stratégie, métriques      │
        └─────────────────────────────────────────────────────────  └────────────────────────────────────────┘
```

**Principe** : « la blockchain comme **porte**, non comme journal ». Un journal enregistre ; une porte **refuse**. Trois couches de défense, mesurées
dans `results/measures.md` :

1. **le contrat** refuse une écriture illégitime (mauvaise identité, mauvaise signature, écrasement, round déjà fermé, parent inconnu…) ;
2. **la chaîne** rend toute réécriture visible (chaque bloc contient l'empreinte du précédent) ;
3. **l'audit** recalcule l'empreinte de chaque fichier hors chaîne et la compare à celle qui est ancrée.

## 2. Les acteurs

| acteur | identité dans le registre | détient (privé) | peut écrire | ne peut pas |
|---|---|---|---|---|
| **Clinique 1, 2, 3** | `Clinic1MSP`… `Clinic3MSP` | ses patients, sa clé de signature Ed25519, sa clé de pseudonymisation | sa clé publique, **ses** contributions, **ses** décisions et leur statut | ancrer un round, révoquer un modèle, signer pour une autre clinique |
| **Agrégateur** (serveur) | `AggregatorMSP` | modèles globaux, scaler, comptes rendus de rounds | les rounds, la révocation d'un modèle | ancrer une contribution à la place d'une clinique ; omettre une contribution ancrée |
| **Auditeur** | lecture seule (passe par l'identité de l'agrégateur pour lire) | rien | rien | écrire quoi que ce soit |

L'identité n'est **jamais** un champ fourni par l'appelant : le contrat lit l'identité de l'organisation dans le certificat qui a signé la transaction
(Fabric) ou dans l'acteur configuré (registre local). Aucune clinique ne peut donc « se faire passer pour » une autre.

## 3. Le déroulement d'une fédération

### Round 0 — préparer un point de départ commun

```
clinique i : lit SES patients ──► 4 agrégats par variable (n_obs, n_total, somme, somme des carrés)
clinique i : enregistre sa clé publique, SIGNE puis ANCRE l'empreinte de ses agrégats (contribution du round 0)
clinique i ──► serveur : ses agrégats (jamais ses patients)
serveur    : vérifie que chaque fichier reçu a l'empreinte ancrée, puis additionne ──► scaler fédéré (moyenne et écart-type globaux)
             + modèle initial (21 poids à zéro)
serveur    : ANCRE le round 0 (empreintes du scaler et du modèle initial, contributions citées)
```

Aucune ligne de patient ne quitte la clinique. Les valeurs manquantes seront remplacées par la **moyenne fédérée**.
Le round 0 est la racine de toute la provenance : une décision remonte jusqu'à lui.

### Round n ≥ 1

```
 1. serveur ─► cliniques : modèle global du round n-1 (dont l'empreinte est déjà ancrée)
 2. clinique i : entraîne chez elle (descente de gradient, 5 époques) ─► update.json, empreinte h_i
 3. clinique i : SIGNE (Ed25519) puis ANCRE h_i   ◄── AVANT d'envoyer le fichier : elle ne pourra plus changer d'avis
 4. clinique i ─► serveur : update.json
 5. serveur    : vérifie que l'empreinte du fichier reçu = celle que la clinique a ancrée (sinon : fichier substitué en route, écarté)
 6. serveur    : agrège (fedavg ou robust), mesure sur la validation, calcule le compte rendu du round
 7. serveur    : ANCRE le round (modèle, stratégie, contributions retenues ET écartées avec la raison, métriques, parent)
 8. serveur ─► cliniques : nouveau modèle global — publié seulement après l'ancrage (ou mis en file si le registre est arrêté)
```

Le contrat vérifie à l'étape 7 que **toutes** les contributions ancrées pour ce round figurent dans le compte rendu (`E_CONTRIB_OMITTED` sinon) :
l'agrégateur ne peut pas faire disparaître la contribution d'une clinique, il peut seulement l'**écarter en le disant** (rejet ancré, donc prouvé).

### Diagnostic

```
clinique : charge un modèle ─► PORTE : « cette empreinte est-elle certifiée, non révoquée, et le registre est-il intègre ? »
              ├─ oui ─► prédiction + explication (poids × valeur de chaque variable) ─► pseudonyme CASE-… (HMAC) 
              │         ─► ANCRE la décision (pseudonyme, empreinte du modèle, empreinte de l'explication, classe, probabilité)
              └─ non ─► REFUS (aucune décision n'est produite)
```

### Audit (sans réentraîner quoi que ce soit)

```
décision DEC-… ─► modèle ─► round n ─► contributions (retenues / écartées) ─► round n-1 ─► … ─► round 0 (scaler, modèle initial)
```

À chaque nœud, l'auditeur recalcule l'empreinte du fichier conservé hors chaîne et la compare à celle du registre ; il revérifie aussi la signature de chaque
clinique et chaque bloc de la chaîne. Verdict : `VERIFIED` ou `ANOMALY` (avec le nœud fautif). Voir `services/provenance.py`.

## 4. Ce qui est ancré, et ce qui ne l'est jamais

| ancré (publié aux membres du consortium) | jamais ancré |
|---|---|
| empreinte SHA-256 de chaque contribution, signée par sa clinique | lignes de patients, identifiants réels, âge, résultats d'analyse |
| empreinte du modèle global de chaque round, stratégie, métriques (précision, perte…) | **poids** des modèles (21 nombres ici, mais le principe vaut pour des millions) |
| cliniques retenues et écartées (avec la raison de l'écart) | explications en clair (seule leur empreinte est ancrée) |
| pseudonyme `CASE-…` du patient, classe prédite, probabilité, empreinte de l'explication | clé secrète de pseudonymisation, clés privées de signature |
| statut de validation du médecin (pending → validated / rejected) | notes libres non ASCII ; tout champ qui n'est pas dans le schéma |

Le contrat **refuse** tout champ hors schéma : il n'existe aucun moyen de glisser une donnée patient dans une transaction. Mesuré : ce qui est ancré par
round pèse **1 826 octets**, que le modèle fasse 21 ou 10 millions de paramètres (`results/measures.md`, §2).

Pourquoi des pseudonymes ? Une blockchain est immuable : y écrire une donnée identifiante rendrait le droit à l'effacement impossible.

## 5. Le contrat d'ancrage v2

Écrit **deux fois, avec le même comportement** : en Python (`anchoring/contract.py`, moteur du registre local) et en JavaScript
(`fabric/chaincode/lib/fedtrace.js`, chaincode Fabric). **149 appels de conformité** (`tests/vectors/contract_vectors.json`) sont rejoués par pytest **et** par
`node --test` : mêmes réponses, même état final, sinon le test échoue. On valide la logique sur le registre local (rapide, sans infrastructure), puis on la porte sur Fabric.

**État du registre (clés)**

| clé | contenu |
|---|---|
| `CLINICKEY:<clinique>` | clé publique Ed25519 de la clinique (enregistrée une fois, jamais modifiable) |
| `CONTRIB:<fédération>:<round sur 6 chiffres>:<clinique>` | empreinte de la contribution, effectif, confidentialité déclarée, modèle de départ, signature |
| `ROUND:<fédération>:<round>` | empreinte du compte rendu, modèle global, parent, stratégie, retenues, écartées, métriques |
| `MODEL:<fédération>:<empreinte>` | index : quel round a produit ce modèle ; `certified` ou `revoked` (avec motif) |
| `DECISION:<identifiant>` | pseudonyme, modèle, empreinte de l'explication, classe, probabilité, statut et historique |

**Fonctions (18)** : `WhoAmI` · `RegisterClinicKey` · `GetClinicKey` · `AnchorContribution` · `GetContribution` · `AnchorRound` · `GetRound` · `ListRounds` ·
`VerifyModel` · `RevokeModel` · `AnchorDecision` · `UpdateDecisionStatus` · `GetDecision` · `VerifyDecision` · `ListDecisions` · `GetModelProvenance` · `GetHistory` · `GetSummary`.

**Règles appliquées dans cet ordre** (extrait pour `AnchorContribution`) : identité de clinique → arguments valides → **déjà ancré ?** (même contenu = idempotent, contenu différent = refus)
→ **round déjà fermé ?** → **chaînage** (le round parent existe et le modèle de départ est bien le sien) → **clé enregistrée** → **signature valide** → écriture.
`AnchorRound` vérifie en plus que chaque contribution citée est ancrée avec la même empreinte et le même effectif, et qu'**aucune** contribution ancrée n'est omise.

**Codes d'erreur** (stables, mêmes dans les deux moteurs) :

| code | situation |
|---|---|
| `E_UNAUTHORIZED` | mauvaise identité pour cette fonction (clinique qui ancre un round, auditeur qui écrit, autre clinique que l'émettrice…) |
| `E_ALREADY_ANCHORED` | tentative d'**écraser** une valeur déjà ancrée par une autre (la répétition à l'identique est acceptée, sans nouveau bloc) |
| `E_KEY_CONFLICT` / `E_KEY_MISSING` | clé de signature différente de celle enregistrée / pas de clé enregistrée |
| `E_SIGNATURE_REQUIRED` / `E_SIGNATURE_INVALID` | contribution non signée / signature qui ne correspond pas à la clé |
| `E_ROUND_CLOSED` | contribution tardive : le round est déjà agrégé |
| `E_PARENT_MISSING` / `E_PARENT_MISMATCH` | le round précédent n'est pas ancré / le modèle de départ n'est pas celui qui y est certifié |
| `E_CONTRIB_MISSING` / `E_CONTRIB_MISMATCH` / `E_CONTRIB_OMITTED` | contribution citée mais pas ancrée / empreinte ou effectif différent / ancrée mais absente du round |
| `E_MODEL_UNKNOWN` / `E_MODEL_REVOKED` | décision sur un modèle qui n'est certifié par aucun round / qui a été révoqué |
| `E_BAD_ARGUMENT` / `E_BAD_STATUS` / `E_NOT_FOUND` | argument invalide / statut interdit / objet absent |

Les erreurs sont de deux familles qu'il ne faut pas confondre (`anchoring/errors.py`) : **registre injoignable** (rien n'est décidé : la demande reste en file et sera rejouée)
et **refus du contrat** (le registre a répondu non : « pas encore » → réessayable, ou « jamais » → définitif).

## 6. Deux moteurs de registre, un seul contrat

| | **registre local** (`anchoring/local_ledger.py`) | **Hyperledger Fabric** (`fabric/`) |
|---|---|---|
| nature | fichier JSON Lines : un bloc par ligne, chaîné par SHA-256 | réseau de 4 pairs et d'un orderer Raft, consensus par endossement 3/4 |
| installation | aucune (Python seul) | outils Fabric 2.5.16 + Node.js ; sans Docker (natif) ou avec Docker |
| latence d'une transaction | ≈ 1 ms | ≈ 2 s (un bloc au plus toutes les 2 s) |
| tolérance | un seul nœud : celui qui possède le fichier peut le réécrire | tolère l'arrêt d'**un** pair ; aucune organisation ne peut écrire seule |
| rôle dans le projet | développement, tests, mesures, démonstration sans infrastructure | version « réelle » distribuée, testée de bout en bout |

Le **registre local** est une vraie chaîne : bloc = `{numéro, previousHash, horodatage, txId, appelant, fonction, arguments, écritures, hash}` ; l'état se reconstruit en
rejouant les `écritures` ; l'identifiant de transaction se **recalcule** à partir du contenu du bloc. `verify_chain()` détecte la modification d'un octet, la suppression d'un bloc
au milieu, un identifiant incohérent. Un registre **corrompu** fait échouer la porte (« échoue fermée »).

*Limite assumée du registre local* : c'est **un seul nœud**, donc quelqu'un qui contrôle le fichier peut le réécrire entièrement ou en couper la fin. Deux parades :
le **recoupement des accusés de réception** (`anchoring/crosscheck.py` : chaque acteur a gardé, dans sa propre file, le numéro de bloc et l'identifiant de transaction que le registre lui a confirmés ;
si l'un d'eux n'est plus dans la chaîne, c'est une anomalie — mesuré : réécriture complète et troncature détectées 20/20) et, surtout, le passage sur **Fabric**, où cette attaque exige de corrompre une majorité d'organisations.

## 7. L'agent d'ancrage : ne jamais bloquer l'apprentissage, ne jamais rien perdre

Le registre peut être arrêté ; l'apprentissage ne doit pas s'effondrer pour autant. Chaque acteur passe par un **agent** (`anchoring/agent.py`) qui applique le motif **outbox** :

```
acteur ──► [1] écrit la demande dans une file SQLite (sur disque, durable)
           [2] tente de l'envoyer au registre                       ┌─ confirmé    → « done » (numéro de bloc et transaction gardés)
           [3] marque « faite » seulement après confirmation ──────►├─ injoignable → reste « pending » (rejouée plus tard)
                                                                    ├─ « pas encore » (parent absent, contribution encore en file) → « pending »
                                                                    └─ refus définitif → « rejected » (visible, jamais silencieux)
```

- **Rejeu** : `python -m anchoring.ctl flush` (ou `Federation.flush_all`) rejoue la file jusqu'à un point fixe : les dépendances (contribution → round → décision) se résolvent dans l'ordre.
- **Pas de doublon** : chaque demande a une clé de déduplication ; le contrat accepte la répétition à l'identique sans ajouter de bloc.
- **Panne mesurée sur Fabric** : mode bloquant 8,2 s par round ; mode différé 0,06 s par round, puis 23 ancrages rejoués en 41 s, aucun perdu (`results/measures.md`, §9).
- **La porte, elle, reste fermée** pendant la panne : on peut apprendre sans registre, pas **diagnostiquer** sans preuve.

## 8. La porte de certification

| état du modèle | décision |
|---|---|
| certifié (son empreinte est celle d'un round ancré, non révoqué) | **autorisé** |
| inconnu (aucun round ne correspond : modèle entraîné hors fédération, ou fichier modifié) | **refusé** |
| révoqué par l'agrégateur | **refusé** (les autres modèles restent certifiés) |
| registre injoignable ou chaîne corrompue | **refusé** (échoue fermée) |

Deux portes selon la configuration (`services/gate.py`) : **`LedgerGate`** (configuration C) interroge le registre ; **`LocalFileGate`** (configurations A et B) regarde les fichiers de rounds locaux,
comme la première version du projet — facile à contourner : quelqu'un qui modifie aussi le fichier de round passe inaperçu. C'est exactement ce que le registre empêche.
Mesuré sur 435 essais : **0 faux refus** (0/105 modèles certifiés refusés), **0 faux accord** (0/330 modèles non certifiés autorisés), modèle révoqué refusé 3/3.

## 9. Trois configurations pour mesurer le surcoût

| | rien d'ancré | ancré | porte |
|---|---|---|---|
| **A** | tout | — | fichiers locaux (comme avant) |
| **B** | — | modèles et comptes rendus de rounds (le registre est un **journal**) | fichiers locaux : rien n'empêche d'utiliser un modèle non certifié |
| **C** | — | contributions **signées**, rounds, décisions | **registre** (fail-closed) |

Surcoût mesuré par round (registre local) : A 22 ms · B 31 ms (+39 %) · C 55 ms (+146 %). Sur Fabric : ≈ 2 s par transaction bloquante, que le mode différé masque. Détails : `results/measures.md`.

## 10. Modèle de menace : attaque → qui l'arrête → preuve

| attaque | arrêtée par | preuve |
|---|---|---|
| explication modifiée après remise au médecin | audit : empreinte recalculée ≠ empreinte ancrée | 20/20 |
| fichier de décision, de modèle, de round, de contribution, de scaler modifié (même d'un chiffre, +1e-9) | audit | 20/20 pour chacun |
| bloc du registre modifié, bloc supprimé, chaîne tronquée, réécriture complète recalculée | chaîne + recoupement des accusés | 20/20 pour chacun |
| clinique qui signe avec la clé d'une autre, sans signature, ou change l'empreinte après signature | contrat (`E_SIGNATURE_*`, `E_UNAUTHORIZED`) | 12/12 |
| écrasement d'une contribution déjà ancrée ; contribution tardive | contrat (`E_ALREADY_ANCHORED`, `E_ROUND_CLOSED`) | 9/9 |
| clinique qui ancre un round ou révoque un modèle ; auditeur qui écrit ; identité inconnue | contrat (`E_UNAUTHORIZED`) et passerelle (403) | 9/9 |
| clinique malveillante qui envoie l'inverse de son apprentissage ×10 | agrégation `robust` (écartée, rejet ancré) ; `fedavg` s'effondre (précision 0,000) | `measures.md` §7 |
| fichier substitué entre l'ancrage et l'envoi au serveur | le serveur compare à l'empreinte ancrée | scénario 4 |
| modèle entraîné hors fédération présenté comme officiel | porte : modèle inconnu | scénario 3, 330 essais |
| clinique qui nie avoir contribué | signature Ed25519 + ancrage **avant** l'agrégation | non-répudiation |
| agrégateur qui fait disparaître la contribution d'une clinique | `E_CONTRIB_OMITTED` | tests de conformité |

**Ce qui n'est pas couvert** (voir le README, « Limites ») : une clinique qui signe honnêtement des mises à jour de mauvaise qualité ; un agrégateur et **toutes** les cliniques d'accord
pour mentir ; l'inférence à partir des mises à jour (pas de confidentialité différentielle : `privacy: none` est déclaré à chaque contribution) ; la qualité médicale des prédictions.

## 11. Déterminisme

Toute la vérification repose sur des empreintes reproductibles :

- `fingerprint(obj)` : JSON canonique (clés triées, sans espace, UTF-8, `NaN`/infini **refusés**, zéro négatif ramené à zéro) puis SHA-256 ;
- `tensor_fingerprint` : tenseurs en `float32` petit-boutiste (utilisée pour mesurer le hachage de gros tenseurs ; l'empreinte d'un modèle est celle de son JSON canonique, poids en `float64`) ;
- aucun horodatage dans les objets dont on calcule l'empreinte ;
- **deux fédérations avec les mêmes données et la même procédure produisent exactement les mêmes empreintes de modèles sur une même plateforme** (testé) ; d'une plateforme à l'autre, le dernier bit des décimaux peut changer l'empreinte (poids égaux à 1e-15 près, métriques identiques), d'où la tolérance de `tests/golden_check.py` ;
- l'identifiant de décision est `DEC-` + 16 premiers caractères de l'empreinte du contenu ; le pseudonyme est `CASE-` + 16 caractères de HMAC-SHA256.

## 12. La console web (`python -m ui.server`)

Serveur de la bibliothèque standard, **uniquement sur `127.0.0.1`**, qui refuse les requêtes d'écriture venant d'une autre origine. Elle travaille dans un **dossier temporaire** :
on peut tout casser sans toucher à `outbox/` ni à `data/`. Chaque bouton appelle le code des services (aucune logique simulée côté interface).

| onglet | fait |
|---|---|
| Tableau de bord | état d'ensemble : registre, hauteur, intégrité, derniers événements |
| Fédération | lance des rounds (`fedavg` / `robust`, cliniques honnêtes ou une clinique malveillante) |
| Registre | blocs, contenu, intégrité de la chaîne ; panne simulée ; bouton « falsifier » puis « restaurer » |
| Provenance & audit | audit complet d'une décision (arbre et contrôles un par un) |
| Diagnostic | porte de certification, puis décision ancrée avec son explication, puis validation par le médecin |
| Scénarios | les 5 scénarios du sujet |
| Mesures | `results/measures.json` : surcoût, octets, provenance, falsifications, porte, croissance, utilité, signatures, Fabric |
| Le processus | explication pas à pas du déroulement, avec schémas |

Routes : `GET /api/state|block|audit|bench` · `POST /api/run|round|diagnose|validate|tamper|restore|outage|flush|revoke|scenario`.

## 13. Organisation du code

| dossier | contenu | s'exécute chez |
|---|---|---|
| `clinic/` | agrégats locaux, entraînement local, clinique malveillante, diagnostic, validation | la clinique |
| `server/` | scaler fédéré, round 0, agrégation `fedavg` / `robust` | l'agrégateur |
| `common/` | jeu de données et validation, prétraitement, modèle, empreintes, pseudonymes, signatures, vérification d'une décision | tous |
| `anchoring/` | contrat v2 (Python), registre local chaîné, agent à file d'attente, client Fabric, recoupement, outil `ctl` | tous |
| `services/` | orchestration d'une fédération, porte, provenance et audit, scénarios, environnements de registre | tests, console, mesures |
| `measures/` | les 9 mesures du sujet (surcoût, octets, provenance, falsifications, porte, croissance, utilité, signatures, Fabric) | l'auditeur |
| `ui/` | console web | l'utilisateur |
| `fabric/chaincode/` | chaincode JavaScript (même contrat) + tests de conformité | pairs Fabric |
| `fabric/gateway/` | passerelle HTTP → SDK Fabric Gateway, bascule de pair | machine locale |
| `fabric/native/`, `fabric/network/` | réseau sans Docker (testé) / avec Docker (adapté) | machine locale |
| `tests/` | 203 tests Python (dont les vecteurs de conformité, les falsifications, les pannes, la console) | développeur |

Les cliniques et le serveur ne communiquent que par des **fichiers** dans `outbox/` (ils jouent le rôle du réseau) et par le **registre**. `run_federation.py` lance chaque étape comme un **processus
séparé** (comme si chaque acteur était une machine) ; `services/federation.py` appelle les mêmes fonctions dans **un seul processus** (tests, console, mesures) : résultats identiques, mêmes empreintes.
