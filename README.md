# FedTrace — Ancrage et vérification de la provenance d'un apprentissage fédéré

> Mini-projet — ENIS, Génie Informatique, année universitaire 2026-2027 (projet 5)
> Diagnostic de la polyarthrite rhumatoïde (maladie auto-immune) par apprentissage fédéré, avec un registre
> **à preuves** (chaîne de blocs locale **ou** réseau **Hyperledger Fabric**) qui rend tout le processus
> **auditable et non répudiable**.
>
> Réalisé par **Dhia Rouag, Mariem Hachicha, Salma Bouarada et Yessmine Benhlima**.

⚠️ **Prototype pédagogique, pas une infrastructure hospitalière.** Les données sont **synthétiques** (aucun patient réel :
le sujet l'interdit) : on parle d'un **« jeu de données synthétique réaliste »**. Ce projet démontre la **traçabilité**, pas la qualité d'un diagnostic.
Ne l'utilisez jamais sur des patients réels.

---

## Sommaire

1. [En bref](#1-en-bref)
2. [Le problème](#2-le-problème)
3. [L'idée : la blockchain comme porte, pas comme journal](#3-lidée--la-blockchain-comme-porte-pas-comme-journal)
4. [Architecture](#4-architecture)
5. [Ce qui est ancré, et ce qui ne l'est jamais](#5-ce-qui-est-ancré-et-ce-qui-ne-lest-jamais)
6. [Structure du dépôt](#6-structure-du-dépôt)
7. [Installation](#7-installation)
8. [Utilisation](#8-utilisation)
9. [Le jeu de données](#9-le-jeu-de-données)
10. [L'apprentissage fédéré](#10-lapprentissage-fédéré)
11. [Le contrat d'ancrage v2](#11-le-contrat-dancrage-v2)
12. [Les deux registres : local et Hyperledger Fabric](#12-les-deux-registres--local-et-hyperledger-fabric)
13. [Résultats mesurés](#13-résultats-mesurés)
14. [Les 5 scénarios du sujet](#14-les-5-scénarios-du-sujet)
15. [Tests](#15-tests)
16. [Sécurité : ce qu'il ne faut jamais publier](#16-sécurité--ce-quil-ne-faut-jamais-publier)
17. [Limites connues](#17-limites-connues)
18. [Origine du projet : la fusion](#18-origine-du-projet--la-fusion)
19. [Documentation](#19-documentation)
20. [Équipe](#20-équipe)

---

## 1. En bref

```powershell
git clone https://github.com/VOTRE_COMPTE/NOM_DU_DEPOT.git ; cd NOM_DU_DEPOT      # à adapter à votre dépôt
python -m venv .venv
.venv\Scripts\Activate.ps1                        # Linux / macOS / WSL :  source .venv/bin/activate
python -m pip install -r requirements-dev.txt     # numpy, cryptography, pytest
python -m pytest -q                               # 203 tests (≈ 40 s)
python run_federation.py --rounds 5               # 3 cliniques, 5 rounds, tout ancré dans un registre chaîné
python -m ui.server                               # la console : http://127.0.0.1:8000
```

| ce que fait FedTrace | comment | preuve |
|---|---|---|
| **Fédérer** 3 cliniques sans partager un seul patient | scaler fédéré, régression logistique (21 paramètres), `fedavg` ou `robust` | `run_federation.py` |
| **Ancrer** chaque contribution, chaque round, chaque décision | empreintes SHA-256 + signatures Ed25519, contrat v2 (18 fonctions) | 149 appels de conformité Python = JavaScript |
| **Refuser** un modèle non certifié (la blockchain comme **porte**) | la porte interroge le registre ; elle « échoue fermée » | 0 faux accord sur 330, 0 faux refus sur 105 |
| **Détecter** toute falsification | audit : on recalcule les empreintes et on les compare à celles du registre | **274 falsifications détectées sur 274**, 0 fausse alerte sur 31 contrôles |
| **Survivre** à une panne du registre | file d'attente durable (SQLite) + rejeu sans perte | 8 ancrages mis en file puis rejoués, 0 perdu |
| **Résister** à une clinique malveillante | agrégation `robust`, rejet **ancré** (preuve d'exclusion) | `fedavg` : précision 0,000 ; `robust` : 0,919 |
| Tourner sur un **vrai réseau** Hyperledger Fabric 2.5 | 4 organisations, endossement 3 sur 4, passerelle Node | 12 vérifications de bout en bout, 5 scénarios sur 5, y compris pairs arrêtés |

![Console FedTrace — tableau de bord](docs/img/console_dashboard.png)

## 2. Le problème

Dans un **apprentissage fédéré**, plusieurs cliniques entraînent **ensemble** un même modèle d'intelligence artificielle, **sans jamais partager leurs patients** : chaque clinique entraîne le modèle chez elle et n'envoie
au serveur que les **paramètres** (les « poids »). Le serveur fait la moyenne et renvoie un modèle amélioré. On recommence plusieurs fois (des « rounds »).

Les données sont protégées, mais le modèle devient **opaque** : une fois déployé, rien ne permet de prouver

- quelles cliniques ont participé, à quel round, avec combien de patients ;
- quelle méthode de fusion a produit le modèle, et quelle était sa précision à sa publication ;
- que le modèle utilisé pour un diagnostic est bien celui sorti de la fédération ;
- qu'une clinique ne niera pas, plus tard, avoir envoyé une mise à jour empoisonnée ;
- que l'explication remise au médecin n'a pas été modifiée après coup.

## 3. L'idée : la blockchain comme porte, pas comme journal

La blockchain **n'entraîne pas** et **n'agrège pas**. Elle intervient **après chaque étape** pour **figer une empreinte** (SHA-256) de ce qui a été produit, par qui, et dans quelles conditions :

```
entraînement local ──► empreinte de la contribution, SIGNÉE par la clinique, ANCRÉE avant l'agrégation
        │
agrégation ──────────► modèle global + stratégie + retenues/écartées (avec la raison) + métriques ANCRÉS
        │
porte de certification ► le modèle n'est utilisable que si son empreinte est dans le registre (sinon : REFUS)
        │
diagnostic ──────────► empreintes du modèle ET de l'explication ANCRÉES, patient sous pseudonyme
        │
audit ───────────────► depuis un diagnostic, on remonte toute l'histoire jusqu'au round 0, sans réentraîner
```

Une **empreinte** est une suite de 64 caractères calculée à partir d'un fichier : le même fichier donne toujours la même empreinte, et la moindre modification (une seule virgule) en donne une
complètement différente. Comparer l'empreinte d'un fichier à celle qui est ancrée suffit donc à prouver qu'il n'a pas été modifié.

Un **journal** enregistre ; une **porte** refuse. Trois couches de défense, toutes mesurées : **le contrat** refuse une écriture illégitime (mauvaise identité, signature, écrasement, round fermé…) ·
**la chaîne** rend toute réécriture visible · **l'audit** compare chaque fichier hors chaîne à son empreinte ancrée.

## 4. Architecture

| acteur | rôle | identité dans le registre |
|---|---|---|
| **Clinique 1, 2, 3** | entraînent sur **leurs** patients (886 chacune), signent et ancrent leurs contributions, diagnostiquent | `Clinic1MSP`, `Clinic2MSP`, `Clinic3MSP` |
| **Agrégateur** (serveur) | calcule le scaler fédéré, agrège, évalue sur la validation, ancre les rounds, peut révoquer un modèle | `AggregatorMSP` |
| **Auditeur** | lit le registre et vérifie : ne peut **rien écrire** | lecture seule |

```
 clinique i ── agrégats / mise à jour (fichiers) ──►  agrégateur
     │                                                    │
     │  AnchorContribution (signée)       AnchorRound     │
     └──────────────►  REGISTRE (contrat v2)  ◄───────────┘
                       ▲ local chaîné   ou   Hyperledger Fabric ▲
 clinique i ── VerifyModel (porte) ──┘          └── audit : GetRound / GetContribution / VerifyDecision
```

Toute écriture passe par un **agent** à file d'attente durable : si le registre est arrêté, l'apprentissage continue et les ancrages sont rejoués ensuite. Détails, règles du contrat, modèle de menace : [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md).

## 5. Ce qui est ancré, et ce qui ne l'est jamais

| enregistrement | moment | contenu ancré |
|---|---|---|
| **Clé publique** d'une clinique | une fois | clé Ed25519 (la clé privée ne quitte jamais la clinique) |
| **Contribution** d'une clinique | après son entraînement, **avant** l'agrégation | empreinte de la mise à jour, **signature**, effectif, confidentialité déclarée, empreinte du modèle de départ |
| **Round** (modèle global) | après l'agrégation | empreinte du modèle, stratégie, contributions retenues et écartées (avec le motif), métriques, round parent |
| **Décision** diagnostique | à chaque diagnostic | pseudonyme du patient, empreintes du modèle et de l'explication, classe, probabilité, statut de validation (historique complet) |

**Jamais sur la chaîne** : les **données des patients** · les **poids** des modèles (seulement leurs empreintes) · toute **information identifiante** (le patient est un pseudonyme `CASE-…`) · les clés privées.
Le contrat **refuse** tout champ hors schéma : on ne peut pas y glisser une donnée patient. Ce qui est ancré pèse **1 826 octets par round**, que le modèle ait 21 ou 10 millions de paramètres.

## 6. Structure du dépôt

```
fedtrace-blockchain/
├── data/                       jeu de données SYNTHÉTIQUE (voir data/DATA.md)
│   ├── clinic_1|2|3/train.csv  886 patients par clinique : privés, ne quittent jamais leur dossier
│   └── server/{val,test}.csv   570 + 570 patients (validation, test)
├── common/                     code partagé : données, prétraitement, modèle, empreintes, pseudonymes, signatures, audit d'une décision
├── clinic/                     CHEZ une clinique : agrégats, entraînement local, clinique malveillante, diagnostic, validation
├── server/                     CHEZ l'agrégateur : scaler fédéré, round 0, agrégation fedavg / robust
├── anchoring/                  contrat v2 (Python), registre local chaîné, agent à file d'attente, client Fabric, recoupement, outil ctl
├── services/                   orchestration d'une fédération, porte de certification, provenance et audit, scénarios
├── measures/                   les mesures du sujet (§10) : surcoût, octets, provenance, falsifications, porte, croissance, utilité, signatures, Fabric
├── ui/                         console web (bibliothèque standard, 127.0.0.1)
├── fabric/
│   ├── chaincode/              le MÊME contrat en JavaScript + tests de conformité
│   ├── gateway/                passerelle HTTP → SDK Fabric Gateway (bascule de pair d'entrée)
│   ├── native/                 réseau SANS Docker (testé) : fabric_native.sh + e2e.py (12 vérifications)
│   └── network/                réseau AVEC Docker (adapté, non exécuté ici) : network.sh, deploy.sh, cc.sh
├── tests/                      203 tests Python (+ vecteurs de conformité partagés avec le chaincode)
├── results/                    preuves chiffrées : measures.{md,json,csv}, fabric_e2e.json, fabric_scenarios.json
├── docs/                       ARCHITECTURE, FABRIC, CHOIX_TECHNOLOGIQUES, GUIDE_WINDOWS, DEMO, rapport final (.docx/.pdf), présentation (.pptx/.pdf), img/ (captures), notes/, rapport/ (figures)
├── run_federation.py           une fédération complète (processus séparés)
├── run_attack.py               clinique malveillante : robust contre fedavg
├── run_scenarios.py            les 5 scénarios du sujet (--ledger local | fabric)
└── requirements.txt            numpy, cryptography    (requirements-dev.txt : + pytest)
```

Dossiers **générés** (jamais versionnés, sauf les preuves de `results/`) : `outbox/` (fichiers échangés pendant une fédération, registre local, files d'ancrage), `fabric/native/run/` et
`fabric/network/organizations/` (certificats et **clés privées** du réseau), `node_modules/`.

## 7. Installation

| outil | usage | obligatoire |
|---|---|---|
| Python **3.10 ou plus** (testé en 3.13) | tout le projet | oui |
| Git | récupérer et publier le dépôt | oui |
| Node.js 18 ou plus (testé en 22) | tests du chaincode et de la passerelle, réseau Fabric | seulement pour Fabric |
| Linux ou **WSL 2** + binaires Fabric 2.5.16 | réseau Fabric | seulement pour Fabric |

**Windows (PowerShell)** — voir le guide pas à pas [`docs/GUIDE_WINDOWS.md`](docs/GUIDE_WINDOWS.md) (stratégie d'exécution, WSL, problèmes classiques) :

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -r requirements-dev.txt
```

**Linux / macOS / WSL** :

```bash
python3 -m venv .venv && source .venv/bin/activate
python -m pip install -r requirements-dev.txt
```

**Tests JavaScript** (facultatif) : `cd fabric/chaincode && npm install && npm test` puis `cd ../gateway && npm install && npm test`.

> Le projet a été développé et vérifié sous **Linux**. Les commandes Windows suivent les usages standard mais n'ont pas été exécutées sous Windows par l'auteur du code ; en cas de souci, voir le §5 du guide Windows.

## 8. Utilisation

Toutes les commandes se lancent depuis la racine du projet, environnement `.venv` activé. Un script complet de démonstration, commande par commande, est dans [`docs/DEMO.md`](docs/DEMO.md).

| je veux… | commande |
|---|---|
| valider les fichiers de patients | `python -m common.dataset` |
| lancer une fédération complète (3 cliniques) | `python run_federation.py --rounds 5` (`--strategy fedavg`, `--config A\|B\|C`, `--ledger local\|fabric`) |
| diagnostiquer un patient | `python -m clinic.diagnose --clinic clinic_1 --row 5` |
| valider ou rejeter une décision (le médecin) | `python -m clinic.validate --clinic clinic_1 --decision DEC-… --status validated --note "confirme"` |
| auditer une décision et remonter sa provenance | `python -m common.verify --decision DEC-…` (`--full` : un contrôle par ligne ; code de sortie 1 si anomalie) |
| voir ou tester le registre | `python -m anchoring.ctl status\|verify\|blocks --last 5` ; panne simulée : `ctl down`, puis `ctl up` et `ctl flush` |
| rejouer l'attaque d'une clinique malveillante | `python run_attack.py --rounds 6` |
| exécuter les 5 scénarios du sujet | `python run_scenarios.py` (`--only nominal outage`, `--ledger fabric` ; noms : `nominal`, `falsified_explanation`, `uncertified_model`, `malicious_clinic`, `outage`) |
| ouvrir la console web | `python -m ui.server` (`--port 8080`, `--no-browser`, `--ledger fabric`) |
| refaire toutes les mesures | `python -m measures.run_measures` (`--quick` ≈ 6 s, complet ≈ 12 s, `--fabric` pour le réseau réel) → `results/measures.{md,json,csv}` |

Les trois **configurations** comparées par le sujet : **A** fédération seule · **B** modèles et rounds ancrés (le registre est un journal ; la porte lit des fichiers locaux) ·
**C** contributions signées + rounds + décisions, **porte = registre** (par défaut).

Chaque étape existe aussi isolément (comme si chaque acteur était une machine) :

```powershell
python -m clinic.clinic_stats --clinic clinic_1          # puis clinic_2, clinic_3 : agrégats signés et ancrés
python -m server.federated_scaler                        # scaler fédéré
python -m server.init_round0                             # modèle initial, round 0 ancré
python -m clinic.local_train --clinic clinic_1 --round 1 # puis clinic_2, clinic_3
python -m server.aggregate --round 1                     # agrégation, round 1 ancré
```

**La console** (8 onglets : tableau de bord, fédération, registre, provenance & audit, diagnostic, scénarios, mesures, le processus) pilote le **vrai** code, dans un dossier temporaire : on peut tout casser sans risque.

| | |
|---|---|
| ![Registre falsifié : l'intégrité passe au rouge](docs/img/console_ledger_tampered.png) | ![Clinique malveillante : robust contre fedavg](docs/img/console_attack.png) |

## 9. Le jeu de données

**Synthétique** : 3 798 lignes (2 658 d'entraînement réparties en 3 × 886, 570 de validation, 570 de test), six variables (`Age`, `Gender`, `RF`, `Anti_CCP`, `CRP`, `ESR`), trois classes
(`0` sain, `1` polyarthrite séropositive, `2` séronégative) ; 9 à 23 % de valeurs manquantes selon la variable et la clinique. Découpage **IID** (déclaré), classe 1 majoritaire à 74 %.
Fiche complète, biais connus et consignes : [`data/DATA.md`](data/DATA.md).

**Comment on sait que les données sont artificielles** (mesuré sur les 2 658 lignes d'entraînement) : la valeur de `RF` est écrite avec **14 à 16 décimales** chez les classes 0 et 2 (`7.510890367170926`,
résultat d'un calcul de générateur) mais avec **une seule décimale** chez la classe 1 (`31.4`) ; `Anti_CCP` manque dans **28 %** des lignes de la classe 1 et **jamais** dans les classes 0 et 2. Dans une vraie base,
ni l'écriture des valeurs ni les valeurs manquantes ne trahiraient la classe. Le sujet (§ limites) demande d'ailleurs de **déclarer** que les cliniques viennent d'une même cohorte découpée artificiellement.
 **Les biais du jeu rendent la précision d'environ 92 % flatteuse** (voir §17).

## 10. L'apprentissage fédéré

1. **Round 0 — scaler fédéré.** Chaque clinique envoie, pour chaque variable, 4 nombres (`n_total`, `n_obs`, `sum`, `sum_sq`), signés et ancrés. Le serveur en déduit moyenne et écart-type **globaux**, sans voir un patient ; les valeurs
   manquantes sont remplacées par la moyenne fédérée. Le modèle initial (21 poids à zéro) a la même empreinte sur toutes les machines.
2. **Modèle.** Régression logistique multinomiale : `W` (3 × 6) et 3 biais, **21 paramètres**. L'empreinte du modèle inclut celle du scaler.
3. **Round n.** Entraînement local (descente de gradient *full-batch*, pas de hasard, `lr = 0.5`, 5 passes) → empreinte → **signature puis ancrage** → envoi → agrégation → **ancrage du round** → publication du modèle.
4. **Agrégation.** `fedavg` : moyenne pondérée par l'effectif. `robust` (défaut) : médiane des mises à jour, distance de chaque clinique à cette médiane, **rejet si distance > 3 × distance médiane**, moyenne des retenues ; le rejet (qui, pourquoi, distance) est **ancré**.
5. **Déterminisme.** Deux fédérations avec les mêmes données et la même procédure produisent **exactement les mêmes empreintes de modèles sur une même plateforme** (testé). D'une plateforme à l'autre (Linux, Windows, autre processeur), le dernier bit des nombres décimaux peut changer : les poids sont égaux à 1e-15 près et les métriques sont identiques, mais l'empreinte du modèle (SHA-256 de ses poids en JSON) n'est plus la même. Les tests le tolèrent (`tests/golden_check.py` : empreinte identique, ou poids égaux à 1e-9 près avec un avertissement). Un modèle **échangé sous forme de fichier** garde la même empreinte partout, car les nombres sont relus exactement.

| | `fedavg` | `robust` (défaut) |
|---|---|---|
| cliniques honnêtes | 0,919 | 0,919 (même modèle) |
| une clinique malveillante (sens inversé ×10 dès le round 3) | **0,000** (modèle détruit) | **0,919** (clinique écartée, rejet ancré) |
| limite | une seule clinique suffit à tout fausser | suppose une **majorité honnête** |

**Diagnostic** : porte de certification → pseudonyme `CASE-…` (HMAC-SHA256, clé propre à la clinique) → probabilités des 3 classes → explication exacte (poids × valeur de chaque variable) → décision ancrée en statut `pending` → validation par le médecin (`validated` ou `rejected`, définitif).

## 11. Le contrat d'ancrage v2

Écrit **deux fois** (`anchoring/contract.py` en Python, `fabric/chaincode/lib/fedtrace.js` en JavaScript), avec **149 appels de conformité communs** : mêmes réponses, même état final, sinon un test échoue.

- **18 fonctions** : `WhoAmI`, `RegisterClinicKey`, `GetClinicKey`, `AnchorContribution`, `GetContribution`, `AnchorRound`, `GetRound`, `ListRounds`, `VerifyModel`, `RevokeModel`, `AnchorDecision`, `UpdateDecisionStatus`,
  `GetDecision`, `VerifyDecision`, `ListDecisions`, `GetModelProvenance`, `GetHistory`, `GetSummary`.
- **L'identité vient du certificat**, jamais d'un champ envoyé par l'appelant. Une clinique ne peut ancrer que **ses** contributions et **ses** décisions ; seul l'agrégateur ancre un round ou révoque un modèle.
- **Règles clés** : aucun écrasement (`E_ALREADY_ANCHORED`, la répétition à l'identique est acceptée sans nouveau bloc) · contribution **avant** l'agrégation (`E_ROUND_CLOSED`) · chaînage des rounds (`E_PARENT_*`) ·
  signature valide (`E_SIGNATURE_*`) · **aucune omission** : un round qui oublie une contribution ancrée est refusé (`E_CONTRIB_OMITTED`) · décision seulement sur un modèle certifié et non révoqué.

Tableau complet des clés, règles et codes d'erreur : [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md), §5.

## 12. Les deux registres : local et Hyperledger Fabric

| | registre **local** (défaut) | **Hyperledger Fabric 2.5** |
|---|---|---|
| nature | fichier JSON Lines, un bloc par ligne, chaîné par SHA-256 | 4 organisations (agrégateur + 3 cliniques), 1 orderer Raft, canal `fedtrace`, endossement **3 sur 4** |
| installation | aucune | binaires Fabric + Node (natif, **sans Docker**) ; scripts Docker en plus |
| latence | ≈ 1 ms par transaction | ≈ 2 s par transaction (un bloc au plus toutes les 2 s) |
| à retenir | un seul nœud : celui qui contrôle le fichier peut le réécrire (le recoupement des accusés le détecte : 20/20) | aucune organisation n'écrit seule ; un pair arrêté n'arrête rien |

```bash
cd fabric/native && ./fabric_native.sh up && ./fabric_native.sh deploy && ./fabric_native.sh gateway
cd ../.. && python run_scenarios.py --ledger fabric        # ≈ 6 minutes
```

**Statut honnête** : le réseau **natif** (sans Docker) a été **testé de bout en bout** (12 vérifications, 5 scénarios, pannes). Les scripts **Docker** (`fabric/network/`) sont adaptés au contrat v2 et décrivent la même topologie,
mais **n'ont pas été exécutés** dans l'environnement où le projet a été finalisé. Tout est détaillé dans [`docs/FABRIC.md`](docs/FABRIC.md).

## 13. Résultats mesurés

Mesurés avec `python -m measures.run_measures` (2 CPU, Python 3.13, Linux) ; détail et méthode dans [`results/measures.md`](results/measures.md). Les durées dépendent de la machine ; les **propriétés** (100 %, 0, constantes) non.

| mesure | résultat |
|---|---|
| **Surcoût de l'ancrage par round** (registre local) | A 22 ms · B 31 ms (+39 %) · C 55 ms (+146 %) ; 0 / 1 / 4 transactions par round |
| **Octets ancrés par round** | **1 826** quel que soit le modèle (21 → 10 000 000 paramètres ; l'empreinte seule passe de 0,1 à 67 ms) |
| **Provenance** | 2 → 13 rounds remontés : 4,1 → 13,5 ms à froid, 20 → 108 contrôles, toujours `VERIFIED` |
| **Falsifications** (23 cas, appliqués puis audités) | **274 / 274 détectées**, 0 fausse alerte sur 31 audits intacts |
| **Porte de certification** | 0 faux refus (0/105), 0 faux accord (0/330), modèle révoqué refusé 3/3, panne du registre : refus 18/18 |
| **Croissance du registre** | linéaire : ≈ 6,8 Ko et 4 blocs par round |
| **Signatures Ed25519** | signer 37 µs, vérifier 122 µs |
| **Utilité** (570 patients de test) | fédéré 0,919 · local seul 0,916–0,923 · centralisé 0,919 (0,930 convergé) |
| **Répartition déséquilibrée** (80/10/10 %) | F1 macro : locaux 0,58–0,68, **fédéré 0,78** |
| **Fabric réel** | transaction ≈ 2,0 s ; round bloquant 8,2 s ; **différé 0,06 s** (23 ancrages rejoués en 41 s) |

> **Lecture honnête.** Sur ce jeu **équilibré**, un modèle local suffit presque (0,916–0,923 contre 0,919) : la fédération apporte surtout la **confidentialité** à précision équivalente au centralisé.
> Elle devient utile quand chaque clinique voit surtout une classe. Et la précision de 92 % reste **flatteuse** à cause des biais du jeu synthétique.

## 14. Les 5 scénarios du sujet

| # | scénario | ce qui est démontré | local | Fabric |
|---|---|---|:-:|:-:|
| 1 | **Nominal** | fédération → diagnostic certifié → empreintes ancrées → audit « vérifié » | ✅ | ✅ |
| 2 | **Explication falsifiée** | texte retouché hors chaîne (même en corrigeant aussi `decision.json`) : détecté, la référence est le registre | ✅ | ✅ |
| 3 | **Modèle non certifié** | modèle entraîné hors fédération, ou **révoqué** : la porte refuse ; contraste avec la porte « fichiers » qu'on peut tromper | ✅ | ✅ |
| 4 | **Clinique malveillante** | contribution empoisonnée signée et ancrée **avant** l'agrégation ; `robust` l'écarte (rejet ancré), `fedavg` l'intègre ; fichier substitué en transit écarté | ✅ | ✅ |
| 5 | **Indisponibilité du registre** | rounds poursuivis, ancrages en file puis rejoués sans perte, porte « fermée » pendant la panne, audit jusqu'au round 0 | ✅ | ✅ |

`python run_scenarios.py` : **5/5 en ≈ 2 s** sur le registre local ; **5/5 en ≈ 6 minutes** sur Fabric (`results/fabric_scenarios.json`). Contraste fichiers / registre : les références « fichiers »
(`rounds/*.json`, `decision.json`) sont modifiables ; un falsificateur qui les retouche toutes passe inaperçu. Le registre supprime cette faiblesse : la référence devient une écriture signée, validée et immuable.

## 15. Tests

| suite | commande | contenu |
|---|---|---|
| **Python** | `python -m pytest -q` | 203 tests : contrat (149 appels de conformité), registre local, agent et pannes, falsifications, signatures, pseudonymes, empreintes, porte et provenance, scénarios, console, mesures, outils en ligne de commande |
| **Chaincode** | `cd fabric/chaincode && npm test` | 6 tests : les 149 mêmes appels rejoués sur le contrat JavaScript |
| **Passerelle** | `cd fabric/gateway && npm test` | 8 tests : identités, traduction des erreurs, bascule de pair d'entrée |
| **Bout en bout Fabric** | `python fabric/native/e2e.py` (réseau lancé) | 12 vérifications : écriture, refus, idempotence, 1 pair arrêté, 2 pairs arrêtés, rejeu, rattrapage |

## 16. Sécurité : ce qu'il ne faut jamais publier

| élément | pourquoi | protection |
|---|---|---|
| `data/*/signing_key.pem` | clé **privée** de signature d'une clinique : qui la détient signe en son nom | `.gitignore` ; créée à la demande |
| `data/*/secret.key` | clé de pseudonymisation d'une clinique | `.gitignore` |
| `fabric/native/run/`, `fabric/network/organizations/` | clés privées et certificats du réseau Fabric | `.gitignore` ; régénérés par `up` |
| `.venv/`, `.env`, `node_modules/`, `outbox/` | environnement, secrets, fichiers générés | `.gitignore` |
| documents personnels (lettres, cahier des charges signé…) | hors sujet du dépôt | ne pas les placer dans le dépôt |

Avant chaque `git commit`, relire `git status`. Contrôles : `git ls-files | findstr /i ".pem .key secret organizations"` (PowerShell) ou `git ls-files | grep -Ei '\.pem|\.key|secret|organizations'` — la commande ne doit **rien** afficher.
Une clé publiée par erreur est **compromise** (elle reste dans l'historique) : la remplacer.
Le `.gitattributes` force des fins de ligne **LF** pour les scripts (sinon `$'\r': command not found`).

## 17. Limites connues

**Données et modèle**
- Les données sont **synthétiques**, avec des indices du diagnostic : `Anti_CCP` ne manque que chez la classe 1, les classes sont très séparables. La précision d'environ **92 % est flatteuse** ; elle ne dit rien de la performance clinique.
- **Fédération simulée** : les cliniques sont des processus distincts sur une même machine, et leurs données viennent d'une même cohorte découpée artificiellement (IID).
- **Les empreintes de modèles affichées dans ce dépôt sont celles de Linux** (par exemple `f3a45c87eed5` au round 2). Sous Windows ou sur un autre processeur, vous verrez d'autres empreintes avec les mêmes métriques : refaire le calcul ailleurs ne redonne pas forcément la même empreinte, il faut comparer les poids à une tolérance.
- Modèle minuscule (21 paramètres) : l'ancrage est indépendant de la taille du modèle (mesuré pour l'empreinte), mais **l'entraînement de gros modèles n'a pas été testé**.
- **Pas de confidentialité différentielle** (`privacy: none`, déclaré à chaque contribution) : ancrer le paramètre le rend vérifiable, pas protecteur. Les agrégats du scaler révèlent des statistiques de groupe par clinique (une agrégation sécurisée serait une extension).

**Garanties**
- **La blockchain prouve la cohérence du processus, jamais la qualité médicale.** Un modèle empoisonné produit par une fédération « honnête » serait certifié ; sa qualité reste visible grâce aux métriques ancrées.
- `robust` suppose une **majorité honnête** ; il peut écarter une clinique **honnête mais atypique** (surtout en répartition déséquilibrée) ou laisser passer une attaque discrète sous le seuil. La signature et l'ancrage rendent l'attaque **traçable**, pas impossible.
- La porte **échoue fermée** : pendant une panne du registre, aucun diagnostic (disponibilité sacrifiée à la preuve, mesuré).
- Un agrégateur **et** toutes les cliniques d'accord pour mentir échappent à toute vérification.

**Registre et réseau**
- Le registre **local** est à un seul nœud (recoupement des accusés de réception en compensation partielle).
- Le réseau Fabric tourne sur **une seule machine**, avec **un seul orderer** Raft, des certificats `cryptogen`, une passerelle en **HTTP clair sur `127.0.0.1`** et des serveurs de chaincode sans TLS : c'est une plateforme de démonstration.
- Les scripts **Docker n'ont pas été exécutés** ; le contrat n'a pas de fonction de **rotation de clé** : perdre `signing_key.pem` après enregistrement bloque la clinique (`E_KEY_CONFLICT`).
- La latence Fabric (≈ 2 s) vient surtout du réglage `BatchTimeout` ; les mesures sont faites sur une machine à 2 CPU, sans latence réseau réelle.
- Commandes Windows non exécutées sous Windows par l'auteur du code.

## 18. Origine du projet : la fusion

Ce dépôt **fusionne deux travaux**, en gardant le plus solide de chacun :

- le dépôt `fedtrace-blockchain` de **Mariem Hachicha et Salma Bouarada** : jeu de données, pipeline fédéré, réseau Fabric Docker, chaincode v1 (historique Git : Salma pour les données, le scaler, le modèle, l'entraînement, l'agrégation ; Mariem pour le réseau Fabric, le chaincode v1, la vérification des décisions et la provenance) ;
- la version « v2 » de **Dhia Rouag** : registre local, contrat v2, agent d'ancrage, porte, audit, mesures, console, tests, rapport et présentation.

| vient du **dépôt de Mariem et Salma** (réutilisé, étendu) | **ajouté** dans la version complète (Dhia) |
|---|---|
| jeu de données synthétique (5 CSV, 886 patients par clinique) et sa validation stricte | **contrat v2** (18 fonctions, signatures Ed25519, identités, règles d'omission, révocation) écrit en Python **et** JavaScript, avec 149 vecteurs de conformité |
| scaler fédéré (4 agrégats par variable), modèle à 21 paramètres, entraînement local reproductible | **registre local chaîné** (blocs vérifiables, recoupement des accusés, panne simulée) |
| agrégation `fedavg` et `robust` (médiane des mises à jour, seuil 3 × médiane), clinique malveillante | **agent d'ancrage** à file SQLite : mise en file, rejeu, déduplication |
| diagnostic, explication par variable, pseudonymes HMAC, vérification d'une décision (version « fichiers ») | **porte de certification** qui lit le registre et « échoue fermée », **audit de provenance** complet (arbre et contrôles) |
| réseau Fabric Docker (4 organisations, orderer Raft), chaincode v1 (3 fonctions : `WhoAmI`, `AnchorContribution`, `GetContribution`) | **chaincode v2** (3 → 18 fonctions), **passerelle Node** avec bascule de pair, réseau **natif sans Docker** testé, 12 vérifications de bout en bout |
| README et notes de travail de l'équipe | **5 scénarios**, **mesures du sujet (§10)**, **console web**, 203 tests, documentation, rapport, présentation |

**Tout ce que le README de Mariem marquait « à faire » (⏳) est livré** : chaincode v2, passerelle Node.js, agent d'ancrage avec file d'attente, branchement de `run_federation`, `diagnose` et `verify` sur le registre,
mesures des trois configurations, interface d'audit, rapport et démonstration.

**En chiffres** (comparaison fichier par fichier) : de 36 à 136 fichiers ; Python hors tests de 1 524 à 7 334 lignes, plus 2 441 lignes de tests (aucun test auparavant) ; 15 fichiers de l'équipe repris à l'identique
(dont les 5 CSV, `model.py` et la configuration du réseau Docker), 20 modifiés pour brancher le registre. La fédération redonne exactement les chiffres du dépôt d'origine (round 5 : précision 0,928, perte 0,2163, F1 0,817),
ce qui montre que le travail de départ n'a pas été altéré.

Les données du dépôt d'origine sont **synthétiques** (son propre README le précise) : elles ne contiennent aucun patient réel, et le sujet interdit d'en utiliser.

## 19. Documentation

| document | contenu |
|---|---|
| [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) | acteurs, déroulement, contrat v2, deux moteurs, agent d'ancrage, porte, modèle de menace, console |
| [`docs/FABRIC.md`](docs/FABRIC.md) | réseau Fabric natif et Docker, passerelle, pannes, résultats, dépannage, équivalences Ethereum |
| [`docs/CHOIX_TECHNOLOGIQUES.md`](docs/CHOIX_TECHNOLOGIQUES.md) | pourquoi chaque technologie, ce qui a été écarté, ce qu'on changerait en production |
| [`docs/GUIDE_WINDOWS.md`](docs/GUIDE_WINDOWS.md) | installation PowerShell et WSL, variables d'environnement, problèmes classiques, publication GitHub |
| [`docs/DEMO.md`](docs/DEMO.md) | script de démonstration de 12 minutes et réponses aux questions probables |
| [`data/DATA.md`](data/DATA.md) | fiche du jeu de données : colonnes, classes, valeurs manquantes, biais connus |
| [`results/measures.md`](results/measures.md) | toutes les mesures, avec la méthode |
| [`docs/FedTrace_Rapport_Final.docx`](docs/FedTrace_Rapport_Final.docx) ([PDF](docs/FedTrace_Rapport_Final.pdf)) | rapport final de 46 pages : contexte, conception, réalisation, mesures, limites, annexes |
| [`docs/FedTrace_Presentation.pptx`](docs/FedTrace_Presentation.pptx) ([PDF](docs/FedTrace_Presentation.pdf)) | présentation de soutenance : 25 diapositives, notes de l'orateur, graphiques natifs alimentés par `results/` |
| `docs/rapport/make_figures.py` | régénère les figures `docs/img/fig_*.png` à partir de `results/measures.json` (matplotlib, facultatif) |
| `docs/notes/notes_equipe.md` | notes de travail de l'équipe |
| `docs/img/` | captures de la console |

## 20. Équipe

| membre | compte GitHub | contribution |
|---|---|---|
| Dhia Rouag | à compléter | version complète : contrat v2, agent d'ancrage, registre local, porte de certification, audit de provenance, passerelle, mesures, console, tests, rapport, présentation |
| Mariem Hachicha | `mariem-hachicha` | réseau Fabric (4 organisations, orderer), chaincode v1, vérification des décisions et reconstitution de la provenance, README initial |
| Salma Bouarada | `salma1804` | jeu de données, scaler fédéré, modèle, entraînement local, agrégation `fedavg` / `robust`, fédération complète |
| Yessmine Benhlima | à compléter | à compléter |

ENIS — École Nationale d'Ingénieurs de Sfax, Génie Informatique, 2026-2027.
