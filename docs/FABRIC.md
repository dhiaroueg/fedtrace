# Le registre Hyperledger Fabric de FedTrace

Ce guide explique **comment faire tourner le réseau Fabric**, **ce qui a été réellement testé** et **ce qui ne l'a pas été**.
Tout le projet fonctionne aussi **sans Fabric** (registre local chaîné) : Fabric est la version « distribuée » du même contrat.

## 1. Ce qui a été vérifié, et ce qui ne l'a pas été

| élément | statut |
|---|---|
| Réseau Fabric 2.5.16 **natif (sans Docker)** : 4 organisations, 1 orderer Raft, canal `fedtrace` | **Testé en réel** (`fabric_native.sh`) |
| Chaincode v2 (JavaScript) déployé sur le réseau, même comportement que le contrat Python | **Testé en réel** : 149 vecteurs communs + les 5 scénarios + 12 vérifications de bout en bout |
| Passerelle HTTP (`@hyperledger/fabric-gateway`), identité de chaque acteur lue dans son certificat X.509 | **Testé en réel** |
| Pannes : 1 pair arrêté (tout continue), 2 pairs arrêtés (rien n'est écrit, rejeu sans perte), redémarrage et rattrapage | **Testé en réel** (`fabric/native/e2e.py`, 12/12) |
| Redémarrage complet du réseau arrêté, registres conservés (`fabric_native.sh start`) | **Testé en réel** |
| Scripts **Docker** (`fabric/network/network.sh`, `deploy.sh`, `docker-compose.yaml`) | **Adaptés au contrat v2 mais NON exécutés** dans l'environnement où le projet a été finalisé (Docker n'y est pas disponible). Mêmes organisations, mêmes ports, mêmes règles que le réseau natif. À essayer et à signaler en cas de souci. |
| Plusieurs machines, plusieurs orderers, autorités de certification (Fabric CA) | **Non fait** : tout tourne sur une seule machine, avec des certificats générés par `cryptogen` |

## 2. Topologie

```
                        ┌───────────────┐
 clinic_1 ─┐            │ passerelle    │        ┌─ peer0.aggregator  (AggregatorMSP) :7051
 clinic_2 ─┼─ HTTP ───► │ HTTP/JSON     │ gRPC ─►├─ peer0.clinic1     (Clinic1MSP)    :8051
 clinic_3 ─┤  (Python)  │ :8088 (Node)  │  TLS   ├─ peer0.clinic2     (Clinic2MSP)    :9051
 serveur  ─┤            └───────────────┘        └─ peer0.clinic3     (Clinic3MSP)    :10051
 auditeur ─┘                                              │
                                                          ▼
                                              orderer (Raft, 1 nœud) :7050
```

- **4 organisations**, chacune avec **un pair** : l'agrégateur et les trois cliniques.
- **Canal `fedtrace`**, **chaincode `fedtrace`** (JavaScript, dossier `fabric/chaincode/`).
- **Politique d'endossement : `MAJORITY`** = 3 organisations sur 4 doivent exécuter et signer la transaction. Aucune organisation seule ne peut
  donc écrire dans le registre, ni en empêcher l'écriture.
- **Un bloc est produit au plus toutes les 2 secondes** (`BatchTimeout: 2s`) : chaque transaction coûte donc ≈ 2 s de latence (voir §7).
- **Identités** : chaque acteur signe ses transactions avec le certificat X.509 de **son** organisation. Le contrat lit l'identité (`getMspID()`),
  jamais un champ envoyé par l'appelant. L'**auditeur** est en lecture seule : ses lectures passent par l'identité de l'agrégateur, il ne peut rien écrire.

## 3. Lancer le réseau **sans Docker** (testé)

### Prérequis (Linux x86_64, ou Ubuntu sous WSL 2)

```bash
sudo apt-get install -y jq curl            # jq et curl
node --version                             # Node.js 18 ou plus
mkdir -p ~/fabric && curl -sSL https://github.com/hyperledger/fabric/releases/download/v2.5.16/hyperledger-fabric-linux-amd64-2.5.16.tar.gz | tar xz -C ~/fabric
export FABRIC_HOME=~/fabric                # contient bin/ config/ et builders/
```

Le projet doit être dans le système de fichiers **Linux** (par exemple `~/fedtrace-blockchain`), pas sous `/mnt/c/...` (lent, et les droits des
clés y sont faux). Voir `docs/GUIDE_WINDOWS.md`.

### Commandes (depuis `fabric/native/`)

```bash
cd fabric/native
./fabric_native.sh up          # certificats, bloc 0, orderer, 4 pairs, canal            (~20 s)
./fabric_native.sh deploy      # installe, approuve (4 organisations) et valide le chaincode  (~40 s)
./fabric_native.sh gateway     # passerelle HTTP sur http://127.0.0.1:8088
./fabric_native.sh status      # processus, hauteur du registre vue par chaque pair
```

| commande | effet |
|---|---|
| `up` | prépare tout et démarre orderer + pairs (idempotent : relançable sans risque) |
| `deploy` | cycle de vie du chaincode : paquet, installation, approbation par chacune des 4 organisations, validation (une nouvelle **séquence** à chaque appel = une mise à jour) |
| `gateway` | démarre la passerelle HTTP |
| `start` | **redémarre un réseau arrêté** (`stop`, redémarrage de la machine) : orderer, pairs, serveurs de chaincode, passerelle ; les registres sont conservés, rien n'est redéployé (~25 s) |
| `stop` | arrête tous les processus, **conserve** les registres |
| `down` | arrête et **efface tout** (certificats, registres) |
| `peer-stop clinic3`, `peer-start clinic3`, `gateway-stop` | simulent des pannes |

Les journaux sont dans `fabric/native/run/logs/`. Le dossier `run/` contient les certificats et clés du réseau : **il n'est jamais versionné**.

## 4. Lancer le réseau **avec Docker** (non exécuté ici)

```bash
cd fabric/network
./network.sh up         # certificats, bloc 0, 5 conteneurs (orderer + 4 pairs), canal
./deploy.sh             # paquet, installation, approbation par les 4 organisations, validation
./cc.sh clinic1 query WhoAmI
```

`network.sh down` arrête et efface tout. Si les scripts se plaignent de `$'\r'`, ils ont des fins de ligne Windows : `sed -i 's/\r$//' *.sh`
(le fichier `.gitattributes` du dépôt force LF pour éviter ce piège). Dans ce mode, le chaincode est exécuté par Fabric dans son propre conteneur
(l'image de build Node de Fabric 2.5) ; le mode natif, lui, le sert via « chaincode-as-a-service » (un processus Node par pair, ports 9991 à 9994).

## 5. Utiliser Fabric depuis Python

Une fois `up`, `deploy` et `gateway` faits :

```bash
python run_federation.py --ledger fabric --rounds 3        # une fédération dont tous les ancrages sont écrits sur Fabric
python run_scenarios.py --ledger fabric                    # les 5 scénarios du sujet sur le réseau réel (≈ 6 minutes)
python -m ui.server --ledger fabric                        # la console web branchée sur Fabric
python fabric/native/e2e.py                                # 12 vérifications de bout en bout (≈ 1 minute)
python -m measures.run_measures --fabric                   # ajoute au rapport de mesures le coût réel de l'ancrage sur Fabric
```

Variables d'environnement utiles : `FEDTRACE_GATEWAY` (défaut `http://127.0.0.1:8088`), `FABRIC_HOME`, `FEDTRACE_DATA` (dossier des données **et des clés**).

### Les clés de signature des cliniques

La **première** fois qu'une clinique ancre quelque chose, sa clé publique Ed25519 est enregistrée dans le registre (`RegisterClinicKey`) ; ensuite
chaque contribution doit être signée avec la clé correspondante. Conséquence : si vous **supprimez** `data/<clinique>/signing_key.pem` alors que le registre
a déjà enregistré la clé publique, le contrat refuse la nouvelle clé : `E_KEY_CONFLICT`. Deux solutions : restaurer la clé, ou `down` puis `up` pour repartir
d'un réseau neuf. Ces fichiers sont **privés** et ne sont jamais versionnés (`.gitignore`).

## 6. La passerelle (`fabric/gateway/`)

Les acteurs du projet sont en Python ; le SDK officiel de Fabric 2.4+ (`@hyperledger/fabric-gateway`) est en Node.js. La passerelle est un **traducteur sans
logique métier** (les règles sont dans le chaincode).

| requête | rôle |
|---|---|
| `POST /submit {msp, fn, args}` | transaction : endossement, envoi à l'orderer, attente de la validation dans un bloc |
| `POST /evaluate {msp, fn, args}` | lecture (un seul pair, rien n'est écrit) |
| `GET /health` | état, identités disponibles, pair d'entrée de chaque identité |

- **Chaque acteur agit avec le certificat de SON organisation** : la passerelle ne signe jamais « à la place » de quelqu'un.
- **Traduction des erreurs** : refus du contrat (`E_…`) → HTTP 409 ; identité inconnue → 403 ; argument invalide → 400 ; réseau injoignable ou délai dépassé → 503
  (la demande reste dans la file d'attente du client et sera rejouée) ; transaction invalidée à la validation → 503 `TX_INVALID` (transitoire).
- **Bascule de pair d'entrée.** Une identité est reliée à un pair d'entrée : le sien d'abord, puis celui de l'agrégateur, puis les autres. Si ce pair est
  injoignable, la requête est rejouée sur le suivant : l'arrêt du pair d'**une** clinique ne coupe donc pas cette clinique du réseau, et ce qui est signé et lu par
  le contrat ne change pas. Seule l'étape d'**endossement** est rejouée ; après l'envoi à l'orderer, un échec est renvoyé en 503 et l'agent Python rejoue (le
  contrat est idempotent : une écriture identique n'ajoute pas de bloc). Au bout de 30 s, la passerelle retente le pair d'origine.
- La passerelle écoute en **HTTP clair sur `127.0.0.1` uniquement** : ne pas l'exposer sur un réseau (voir « Limites »).
- Tests sans réseau : `cd fabric/gateway && npm install && npm test`.

## 7. Résultats mesurés sur le réseau réel

| mesure | valeur |
|---|---|
| Latence d'une transaction (endossement par 3 organisations + bloc) | **≈ 2,0 s** (médiane 2 039 ms, p95 2 070 ms) |
| Un round complet, ancrages **bloquants** (3 contributions + 1 round) | **8,2 s** |
| Un round, ancrages **différés** (file d'attente durable) | **0,06 s** ; les 23 ancrages en file sont ensuite rejoués en 41 s |
| Les 5 scénarios du sujet sur Fabric | **5/5 réussis** (`results/fabric_scenarios.json`) |
| Audit complet d'une décision sur Fabric | ≈ 57 ms pour 58 contrôles |

Pannes (`results/fabric_e2e.json`, 12 vérifications sur 12) :

| situation | comportement observé |
|---|---|
| un pair arrêté (3 organisations sur 4 restent) | la fédération continue, **tout est ancré en ≈ 9 s**, aucun ancrage différé |
| deux pairs arrêtés (la majorité n'est plus possible) | **rien n'est écrit** ; la fédération continue d'apprendre ; les ancrages attendent dans la file |
| redémarrage des pairs | la file est **rejouée sans perte ni doublon** (4 rounds, 12 contributions) |
| rattrapage | les pairs redémarrés retrouvent **la même hauteur** de registre que les autres |
| une valeur différente sous la même clé | refusée (`E_ALREADY_ANCHORED`) ; la même écriture rejouée est acceptée **sans nouveau bloc** |
| une clinique tente de révoquer un modèle ; l'auditeur tente d'écrire | refusés (`E_UNAUTHORIZED`) |

L'attente de ≈ 2 s par transaction vient du paramètre `BatchTimeout` du canal (un bloc au plus toutes les 2 s) : le baisser accélère les écritures, au prix de blocs plus petits.

## 8. Limites de la partie Fabric

- **Une seule machine** et **un seul orderer Raft** : le réseau n'est pas tolérant à la panne de l'orderer. En production : 3 orderers ou plus, répartis.
- **Certificats `cryptogen`** (outil de développement), pas de Fabric CA, pas de rotation ni de révocation de certificats.
- **Passerelle en HTTP clair sur localhost** : en réseau réel, il faudrait TLS mutuel entre les acteurs et la passerelle.
- **Serveurs de chaincode sans TLS** en mode natif (`tls_required: false`), acceptable sur une seule machine.
- **Les scripts Docker n'ont pas été exécutés** dans l'environnement de finalisation (voir §1).
- Fabric garantit l'**intégrité et la non-répudiation** de ce qui est écrit, **pas** la qualité médicale d'un modèle ni la véracité d'une clinique qui signerait des fichiers mensongers.

## 9. Équivalences avec Ethereum / Hardhat (pour les connaissances déjà acquises)

| Ethereum / Hardhat | Fabric |
|---|---|
| contrat Solidity | chaincode (ici JavaScript) |
| `npx hardhat node` | `fabric_native.sh up` |
| `npx hardhat run deploy.js` | `fabric_native.sh deploy` |
| compte / adresse | identité X.509 d'une organisation (MSP) |
| frais de gaz | aucun : réseau **autorisé** (membres connus) |
| minage | consensus Raft de l'orderer + endossement par les organisations |
| `msg.sender` | `ctx.clientIdentity.getMSPID()` |

## 10. Dépannage

| symptôme | cause probable | remède |
|---|---|---|
| `Passerelle injoignable` | passerelle ou réseau arrêtés (par exemple après un redémarrage de la machine) | `./fabric_native.sh start` |
| `ECONNREFUSED 127.0.0.1:10051` dans les journaux | le pair de cette organisation est arrêté | `peer-start clinic3` (la passerelle bascule déjà sur un autre pair) |
| `E_KEY_CONFLICT` | une clé de signature a été recréée alors que l'ancienne est enregistrée | restaurer la clé, ou `down` puis `up` |
| `outil introuvable : cryptogen` | `FABRIC_HOME` non défini | `export FABRIC_HOME=~/fabric` |
| `port already in use` | un ancien réseau tourne encore | `./fabric_native.sh stop` |
| `$'\r': command not found` | fins de ligne Windows dans un script | `sed -i 's/\r$//' fabric_native.sh` |
