# Guide d'installation — Windows (PowerShell) et WSL

> **Ce qui a été vérifié.** Le projet a été développé et testé sous **Linux** (Python 3.13, Node 22). Le code évite les pièges Windows connus
> (chemins avec `pathlib`, fins de ligne imposées par `.gitattributes`, affichage de la console qui ne plante jamais sur un accent, verrou de fichier portable, sous-processus lancés avec `sys.executable`),
> mais **je n'ai pas exécuté ces commandes sur un Windows**. Si l'une d'elles échoue chez vous, copiez le message d'erreur complet : c'est presque toujours un problème de configuration (voir §5).
> Seule la partie **Fabric** exige Linux : sous Windows, elle passe par **WSL 2** (§4).

## 1. Ce qu'il faut installer

| outil | pour quoi | obligatoire ? | version |
|---|---|---|---|
| **Python** | tout le projet (fédération, registre local, console, mesures) | oui | **3.10 ou plus** (testé en 3.13) |
| **Git** | récupérer et publier le dépôt | oui | récent |
| **Node.js** | tests du chaincode et de la passerelle ; réseau Fabric | seulement pour Fabric | 18 ou plus (testé en 22) |
| **WSL 2 + Ubuntu** | lancer le réseau Fabric depuis Windows | seulement pour Fabric | Windows 10/11 |

Le projet n'a que deux dépendances Python : `numpy` et `cryptography` (`requirements.txt`) ; `pytest` en plus pour les tests (`requirements-dev.txt`).

Vérifier ce qui est déjà installé :

```powershell
python --version        # doit afficher 3.10 ou plus ; sinon essayer :  py -3 --version
git --version
node --version          # facultatif
```

## 2. Installation (PowerShell)

```powershell
# 1. Récupérer le projet (hors d'un dossier OneDrive, voir §5)
cd C:\Users\VOTRE_NOM\projets
git clone https://github.com/VOTRE_COMPTE/fedtrace-blockchain.git
cd fedtrace-blockchain

# 2. Environnement virtuel (un par projet ; ne jamais le publier)
python -m venv .venv
.venv\Scripts\Activate.ps1                       # l'invite affiche (.venv)

# 3. Dépendances
python -m pip install --upgrade pip
python -m pip install -r requirements-dev.txt

# 4. Vérification : 203 tests, environ une minute
python -m pytest -q
```

Si PowerShell répond « l'exécution de scripts est désactivée sur ce système » :

```powershell
Set-ExecutionPolicy -Scope CurrentUser -ExecutionPolicy RemoteSigned
```

(ou utiliser l'invite de commandes classique : `.venv\Scripts\activate.bat`).

## 3. Utilisation

```powershell
python run_federation.py --rounds 5               # une fédération complète (3 cliniques), résultats dans outbox\
python -m clinic.diagnose --clinic clinic_1 --row 5
python -m common.verify --decision DEC-xxxxxxxxxxxxxxxx     # copier l'identifiant affiché par la commande précédente
python run_attack.py --rounds 6                   # une clinique malveillante : robust contre fedavg
python run_scenarios.py                           # les 5 scénarios du sujet
python -m ui.server                               # la console : http://127.0.0.1:8000
python -m measures.run_measures                   # les mesures du sujet (≈ 12 s) -> results\measures.md
```

Le déroulement complet, commande par commande, est dans `docs/DEMO.md`.

**Variables d'environnement** (facultatives) — PowerShell : `$env:NOM = "valeur"` (valable pour la fenêtre courante) ; `cmd` : `set NOM=valeur`.

| variable | rôle | défaut |
|---|---|---|
| `FEDTRACE_DATA` | dossier des données **et des clés des cliniques** | `data\` |
| `FEDTRACE_OUTBOX` | dossier des résultats d'une exécution | `outbox\` |
| `FEDTRACE_FEDERATION` | identifiant de la fédération | `fedtrace-ra` |
| `FEDTRACE_LEDGER` | `local` ou `fabric` pour les outils qui n'ont pas l'option `--ledger` | `local` |
| `FEDTRACE_GATEWAY` | adresse de la passerelle Fabric | `http://127.0.0.1:8088` |

Pour travailler **sans toucher** aux dossiers du projet (essais, démonstrations) :

```powershell
Copy-Item -Recurse data $env:TEMP\fedtrace_data
$env:FEDTRACE_DATA = "$env:TEMP\fedtrace_data"
$env:FEDTRACE_OUTBOX = "$env:TEMP\fedtrace_outbox"
```

## 4. Le réseau Hyperledger Fabric (WSL 2)

Le projet fonctionne **entièrement sans Fabric** (registre local chaîné). Fabric ajoute le vrai registre distribué ; il se lance dans Ubuntu sous WSL 2.

```powershell
wsl --install -d Ubuntu          # une fois, depuis PowerShell administrateur ; redémarrer, créer l'utilisateur Ubuntu
wsl                               # ouvre Ubuntu
```

Dans Ubuntu :

```bash
sudo apt-get update && sudo apt-get install -y git curl jq python3 python3-venv
# Node.js 18 ou plus (par exemple via nvm : https://github.com/nvm-sh/nvm)
mkdir -p ~/fabric && curl -sSL https://github.com/hyperledger/fabric/releases/download/v2.5.16/hyperledger-fabric-linux-amd64-2.5.16.tar.gz | tar xz -C ~/fabric
export FABRIC_HOME=~/fabric

# le projet DOIT être dans le système de fichiers Linux (pas /mnt/c/...) : plus rapide, et les droits des clés y sont corrects
cd ~ && git clone https://github.com/VOTRE_COMPTE/fedtrace-blockchain.git && cd fedtrace-blockchain
python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements-dev.txt
(cd fabric/chaincode && npm install)
(cd fabric/gateway && npm install)

cd fabric/native
./fabric_native.sh up && ./fabric_native.sh deploy && ./fabric_native.sh gateway
cd ../.. && python run_scenarios.py --ledger fabric
```

La console lancée dans WSL (`python -m ui.server --ledger fabric`) est joignable depuis le navigateur **Windows** à l'adresse `http://127.0.0.1:8000`.
Détail des commandes, des ports, des pannes simulées et du dépannage : `docs/FABRIC.md`.

## 5. Les problèmes classiques

| symptôme | cause | remède |
|---|---|---|
| `python` n'est pas reconnu | Python absent du `PATH`, ou l'alias du Microsoft Store | réinstaller depuis python.org en cochant « Add Python to PATH », ou utiliser `py -3` |
| `Activate.ps1 ... l'exécution de scripts est désactivée` | stratégie d'exécution PowerShell | `Set-ExecutionPolicy -Scope CurrentUser RemoteSigned` |
| `ModuleNotFoundError: numpy` ou `cryptography` | environnement virtuel non activé, ou dépendances non installées | `.venv\Scripts\Activate.ps1` puis `python -m pip install -r requirements-dev.txt` |
| des `?` à la place des accents | console en page de codes 1252 | rien de grave (le code remplace les caractères non affichables) ; pour les voir : `chcp 65001` |
| `Address already in use` pour la console | le port 8000 est pris | `python -m ui.server --port 8080` |
| `PermissionError` ou fichier verrouillé dans `outbox\` | un antivirus, l'indexation ou **OneDrive** scanne le dossier | exclure le dossier du projet de l'antivirus / ne pas le placer dans OneDrive, Dropbox ou Google Drive |
| `Passerelle injoignable` | le réseau Fabric ou la passerelle ne tourne pas (après un redémarrage de la machine par exemple) | dans WSL : `./fabric_native.sh start` |
| `$'\r': command not found` | un script `.sh` a des fins de ligne Windows | `sed -i 's/\r$//' fabric/native/fabric_native.sh` (le `.gitattributes` du dépôt évite le problème) |
| `ModuleNotFoundError: No module named 'yaml'` pendant `./fabric_native.sh up` | `fabric_native.sh` utilise PyYAML pour préparer `core.yaml` | `pip install pyyaml` (inclus dans `requirements-dev.txt`), dans l'environnement virtuel activé |
| `peer0.aggregator ne repond pas sur le port 7051` ; journal : `mkdir /var/hyperledger: permission denied` | le pair écrivait ses « snapshots » dans `/var/hyperledger` (dossier système) quand on n'est pas administrateur | corrigé dans `fabric_native.sh` (`CORE_LEDGER_SNAPSHOTS_ROOTDIR`) ; faire `./fabric_native.sh down` puis `up` |
| `npm warn EBADENGINE ... fabric-gateway requires node >=22.12.0` | Node 20 actif dans WSL | `nvm install 22 && nvm alias default 22`, puis `rm -rf fabric/*/node_modules` et `npm install` dans `fabric/chaincode` et `fabric/gateway` |
| `diagnose` répond « modèle non certifié » après une fédération `--ledger fabric` | la porte interroge le registre **local** par défaut | ajouter `--ledger fabric` (ou `export FEDTRACE_LEDGER=fabric`) à `diagnose`, `verify` et `validate` |
| `E_KEY_CONFLICT` | une clé de signature a été recréée alors que l'ancienne est enregistrée dans le registre Fabric | restaurer `data/<clinique>/signing_key.pem` d'origine, ou `./fabric_native.sh down` puis `up` |

> **Ne placez jamais le projet dans un dossier synchronisé** (OneDrive, Dropbox, Drive) : les **clés privées** des cliniques (`data/<clinique>/signing_key.pem`, `secret.key`) seraient copiées dans le nuage.

## 6. Avant de pousser sur GitHub

```powershell
git status                                         # relire la liste : aucun .pem, .key, .env, .venv, outbox
git check-ignore -v data/clinic_1/signing_key.pem  # doit afficher la règle de .gitignore qui l'exclut
git add .
git commit -m "FedTrace : projet complet"
git push
```

À ne **jamais** publier : `.venv/`, `.env`, `data/*/secret.key`, `data/*/signing_key.pem`, tout fichier `.pem` ou `.key`, `outbox/`, `fabric/network/organizations/`, `fabric/native/run/`, `node_modules/`, et tout document personnel
(lettres, cahier des charges signé…). Si une clé a été publiée par erreur : **la considérer comme compromise** (la supprimer du dépôt ne suffit pas, elle reste dans l'historique) et la remplacer.
