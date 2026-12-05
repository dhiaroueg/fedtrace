# Note de choix technologiques

Pour chaque brique : **ce qui a été choisi, pourquoi, ce qui a été écarté, et ce que cela coûte**. Les chiffres viennent de `results/measures.md` (reproductibles avec `python -m measures.run_measures`).
Quand une comparaison n'a **pas** été mesurée dans ce projet, le texte le dit.

## 1. En un coup d'œil

| besoin | choix | alternatives écartées | raison principale | prix à payer |
|---|---|---|---|---|
| Registre partagé | **Hyperledger Fabric 2.5** (réseau autorisé) | Ethereum public / Hardhat, Besu, Quorum | membres connus (hôpitaux), identités réelles, pas de frais, finalité immédiate, politique « 3 organisations sur 4 » | 4 pairs + orderer à gérer ; ≈ 2 s par transaction |
| Développement et mesures | **registre local chaîné** (fichier JSON Lines) | tout faire directement sur Fabric | tests en secondes, aucune installation, même contrat | un seul nœud : réécriture possible par qui contrôle le fichier |
| Logique d'ancrage | **un contrat, écrit deux fois** (Python + JavaScript), 149 appels de conformité communs | un seul langage + traduction à la main | on valide vite en Python, on porte sur Fabric sans dérive | maintenir deux copies (le test de conformité l'impose) |
| Apprentissage | **Python + NumPy**, régression logistique à 21 paramètres | PyTorch, TensorFlow, Flower, NVIDIA FLARE | résultats **reproductibles au bit près sur une même plateforme** (empreintes), code lisible, installation minimale | pas de modèle profond ; pas de GPU |
| Agrégation | **FedAvg** + filtre **robust** (médiane des mises à jour) | Krum / Multi-Krum, moyenne tronquée, écrêtage de normes | rejet **explicite et ancré** (qui, pourquoi, distance) | suppose une majorité honnête |
| Signature des cliniques | **Ed25519** (bibliothèque `cryptography`) | RSA, ECDSA | signer 37 µs, vérifier 122 µs ; clés courtes ; signatures déterministes | — |
| Empreintes | **SHA-256 sur JSON canonique**  (poids en `float64`) ; `float32` petit-boutiste seulement pour mesurer le hachage de gros tenseurs | hachage du fichier brut | deux exécutions sur la même plateforme ⇒ mêmes empreintes ; d'une plateforme à l'autre, le dernier bit des décimaux peut changer l'empreinte du modèle (poids égaux à 1e-15 près) | règles de canonisation à respecter strictement |
| Pseudonymes | **HMAC-SHA256** avec une clé par clinique | hachage simple, chiffrement | impossible à inverser ou à deviner sans la clé ; détruire la clé coupe le lien | clé à protéger et sauvegarder |
| File d'ancrage | **SQLite** (motif « outbox ») | Kafka, RabbitMQ, fichiers texte | durable, transactionnelle, sans serveur | un seul processus écrit à la fois |
| Console | **`http.server` + HTML/JS** (bibliothèque standard) | Flask, FastAPI, React | zéro dépendance, zéro étape de compilation, `127.0.0.1` seulement | interface faite pour un poste, pas pour Internet |
| Pont vers Fabric | **passerelle Node.js** + SDK officiel `@hyperledger/fabric-gateway` | SDK Python communautaire | le SDK Gateway officiel existe pour Go, Node.js et Java, pas pour Python | un processus de plus à lancer |
| Réseau Fabric | **natif sans Docker** (`cryptogen`, `osnadmin`, chaincode « as a service »), scripts Docker en plus | Docker seul | testé de bout en bout là où Docker n'existe pas | les scripts Docker n'ont pas été exécutés (voir `docs/FABRIC.md`) |
| Tests | **pytest** (203) + **`node --test`** (14) | — | mêmes vecteurs de conformité des deux côtés | — |

## 2. Le registre : pourquoi Fabric, et pourquoi pas Ethereum

Ce qu'il faut pour FedTrace : un registre où **des organisations connues** (cliniques, agrégateur) écrivent des **empreintes**, où l'on prouve **qui** a écrit, où personne ne peut écrire seul, où une écriture
est **définitive tout de suite** (la porte de certification doit répondre « oui » ou « non », pas « peut-être »).

| critère | Hyperledger Fabric (choisi) | Ethereum public (Hardhat en local, réseau de test, réseau principal) |
|---|---|---|
| accès | réseau **autorisé** : seuls les membres du consortium lisent et écrivent | public : n'importe qui lit ; les métadonnées (qui ancre quoi, quand) sont visibles de tous |
| identité | certificat X.509 d'une organisation (MSP) : `getMspID()` ne peut pas être falsifié par l'appelant | adresse (clé) : aucune identité juridique attachée |
| écrire | politique d'endossement `MAJORITY` : 3 organisations sur 4 doivent exécuter et signer | un compte signe seul ; le contrôle d'accès est à écrire dans le contrat |
| coût | aucun frais ; coût = exploitation du réseau | frais de gaz à chaque écriture |
| finalité | **immédiate** : un bloc validé est définitif (pas de fourche) | plus lente, et dépend de la chaîne |
| langage du contrat | JavaScript (aussi Go, Java) : on a pu écrire le contrat **une fois en Python, une fois en JS** | Solidity |
| vie privée | canaux et collections privées disponibles ; ici on n'y met que des empreintes | rien de privé par défaut |

Un registre **EVM autorisé** (Hyperledger Besu, Quorum) serait une alternative sérieuse : il garderait Solidity et l'écosystème d'outils (Hardhat) tout en étant privé.
On a préféré Fabric pour sa **gouvernance par organisation** (politique d'endossement, identités MSP), qui correspond à un consortium d'hôpitaux.
**Limite honnête :** nous n'avons **ni implémenté ni mesuré** une version Ethereum ou Besu ; la comparaison ci-dessus est un argument, pas un résultat. La table d'équivalences
(`docs/FABRIC.md`, §9) aide à transposer l'idée.

**Pourquoi un registre local en plus ?** Le sujet recommande de commencer par un registre local chaîné, puis de passer à une blockchain. Il permet de valider le contrat en quelques secondes,
de lancer 203 tests et plus de 270 falsifications sans infrastructure, et de faire la démonstration sur n'importe quel poste. Son défaut est connu et mesuré : **un seul nœud**
(voir `docs/ARCHITECTURE.md`, §6, et le recoupement des accusés de réception qui le compense en partie).

## 3. Le contrat écrit deux fois

Même comportement dans `anchoring/contract.py` (Python, moteur du registre local) et `fabric/chaincode/lib/fedtrace.js` (JavaScript, Fabric) : mêmes fonctions, mêmes clés, mêmes erreurs, mêmes règles dans
le même ordre. Le fichier `tests/vectors/contract_vectors.json` décrit **149 appels** avec la réponse et l'état attendus ; `pytest` et `node --test` les rejouent et doivent trouver **exactement** la même chose.
Un contrat écrit une seule fois puis « porté à la main » dériverait ; ici la dérive casse un test.

Choix de conception important : **le contrat refuse tout ce qui n'est pas dans son schéma** (champs inconnus, texte non ASCII, nombres hors bornes). C'est ce qui garantit qu'aucune donnée de patient
ne peut passer, même par erreur ou par malveillance.

## 4. L'apprentissage : pourquoi NumPy et une régression logistique

Le sujet est la **traçabilité**, pas la performance diagnostique. Un modèle à 21 paramètres a trois avantages décisifs :

1. **reproductibilité** : mêmes données et même procédure ⇒ mêmes 21 nombres ⇒ même empreinte (testé : deux fédérations indépendantes sur une même plateforme donnent les mêmes empreintes ; d'une plateforme à l'autre l'empreinte peut différer à cause de l'arrondi flottant, voir §17 du README). Les grandes bibliothèques d'apprentissage
   n'offrent pas cette garantie d'une version ou d'un matériel à l'autre ;
2. **lisibilité** : l'explication d'une décision est exacte (poids × valeur nettoyée de chaque variable), pas une approximation ;
3. **installation minimale** : `numpy` et `cryptography` seulement (voir `requirements.txt`).

Ce que cela n'apporte pas : un modèle capable de tâches complexes. L'ancrage, lui, est **indépendant de la taille du modèle** : on n'ancre que des empreintes de 32 octets, et ce qui est ancré par round reste à
**1 826 octets** que le modèle ait 21 ou 10 millions de paramètres (mesuré). En production, on brancherait Flower ou NVIDIA FLARE ; seule la fonction « empreinte d'un tenseur » devrait être reprise.

**Valeurs manquantes.** Remplacées par la moyenne **fédérée** : chaque clinique n'envoie que quatre agrégats par variable (effectif observé, effectif total, somme, somme des carrés) ; le serveur en tire une
moyenne et un écart-type globaux sans voir aucun patient.

## 5. L'agrégation robuste

`fedavg` (moyenne pondérée) est simple mais **une seule clinique malveillante suffit à la détruire** : mesuré, une clinique qui envoie l'inverse de son apprentissage ×10 fait tomber la précision à **0,000**
(perte ≈ 25). Le filtre `robust` : médiane des mises à jour, distance de chaque clinique à cette médiane, rejet si la distance dépasse **3 fois la distance médiane**, puis moyenne pondérée des cliniques retenues.
Précision conservée : **0,919**, et le rejet est **ancré** (qui, pourquoi, quelle distance) — preuve d'exclusion que la clinique ne pourra pas contester.

Pourquoi pas Krum ou une moyenne tronquée ? Avec **trois** cliniques, ces méthodes ont peu de marge (Krum demande de choisir parmi plusieurs voisins). Le filtre par la médiane a l'avantage de donner une
**raison lisible**. Limites assumées : il suppose une **majorité honnête** ; il peut écarter une clinique **honnête mais atypique** (cas déséquilibrés) ; un attaquant qui reste proche de la médiane passe.

## 6. Signatures, empreintes et pseudonymes

- **Ed25519** : signature de chaque contribution par la **clinique elle-même**, vérifiée par le contrat avec la clé publique enregistrée une fois (`RegisterClinicKey`). Fabric authentifie déjà celui qui soumet la transaction ;
  la signature de la clinique ajoute une preuve **vérifiable hors du registre** par un auditeur, **liée au contenu** : le message signé contient fédération, round, clinique, empreinte, effectif, confidentialité déclarée et modèle de départ.
- **Empreinte SHA-256 de JSON canonique** (clés triées, sans espace, UTF-8, `NaN` refusé) : indépendante de la mise en forme, de l'ordre des clés et de la machine.
- **HMAC-SHA256 pour les pseudonymes** : un hachage simple d'un identifiant de patient se retrouve en essayant tous les identifiants possibles ; avec une clé propre à la clinique, ce n'est plus possible. Détruire la clé
  de la clinique coupe définitivement le lien entre le pseudonyme et le patient, ce qui est la seule forme réaliste de « droit à l'effacement » compatible avec un registre immuable.

## 7. La file d'ancrage et la panne

Le registre peut être arrêté ; l'apprentissage ne doit pas dépendre de lui. Chaque acteur écrit sa demande dans **SQLite** (durable, transactionnelle, dans la bibliothèque standard), puis l'envoie, et ne la marque « faite »
qu'après confirmation (`docs/ARCHITECTURE.md`, §7). Mesuré sur Fabric : mode bloquant **8,2 s** par round, mode différé **0,06 s** ; les 23 ancrages en file sont rejoués ensuite en 41 s, sans perte.
Un système de messagerie (Kafka, RabbitMQ) serait disproportionné pour trois cliniques et un agrégateur.

La porte de certification, elle, **échoue fermée** : 18 essais pendant une panne, 18 refus. C'est un choix de sécurité assumé (la disponibilité est sacrifiée à la preuve) ; il est mesuré, pas caché.

## 8. Fabric sans Docker, et la passerelle

- **Sans Docker** : le réseau est lancé avec les binaires officiels (`cryptogen`, `configtxgen`, `osnadmin`, `peer`, `orderer`) et le chaincode est servi par un processus Node par pair (« chaincode as a service »).
  C'est ce qui a permis de **tester réellement** le réseau (12 vérifications de bout en bout, 5 scénarios) dans un environnement sans Docker. Les scripts Docker (`fabric/network/`) décrivent la même topologie
  mais **n'ont pas été exécutés** dans cet environnement.
- **Passerelle Node** : le SDK `@hyperledger/fabric-gateway` fait l'**endossement par découverte de service** (3 organisations sur 4) et suit la validation du bloc. Les acteurs Python parlent à la passerelle en HTTP/JSON ;
  **chaque acteur signe avec le certificat de sa propre organisation**. La passerelle a une **bascule de pair d'entrée** : si le pair d'une clinique est arrêté, la requête passe au pair suivant (testé : un pair arrêté, tout continue).

## 9. Ce qu'on changerait pour une vraie mise en production

| aujourd'hui | en production |
|---|---|
| 1 orderer Raft, une seule machine | 3 orderers ou plus, pairs sur les sites des cliniques |
| certificats `cryptogen` | Fabric CA, rotation et révocation des certificats |
| passerelle en HTTP clair sur `127.0.0.1`, chaincode sans TLS | TLS mutuel partout |
| `privacy: none` (aucune protection des mises à jour) | confidentialité différentielle et/ou agrégation sécurisée, à déclarer dans `privacy` |
| régression logistique à 21 paramètres, données synthétiques | modèle réel, données réelles, avec accord éthique, sur Flower ou FLARE |
| filtre robuste à 3 cliniques | plus de cliniques, méthodes robustes (Multi-Krum, médiane coordonnée par coordonnée), suivi de la dérive |
| registre local mono-nœud pour la démonstration | Fabric uniquement |
| aucune validation clinique | évaluation par des médecins, certification dispositif médical |
