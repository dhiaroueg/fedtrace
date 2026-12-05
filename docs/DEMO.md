# Script de démonstration (≈ 12 minutes)

Toutes les commandes ci-dessous ont été **exécutées** pour écrire ce script ; les sorties citées sont des extraits réels.
Les empreintes de **modèles** sont reproductibles **sur une même plateforme** (mêmes données ⇒ mêmes empreintes ; celles de ce dépôt sont celles de Linux, sous Windows elles diffèrent avec les mêmes métriques) ; les pseudonymes `CASE-…`, les identifiants `DEC-…` et les `tx` changent d'une
installation à l'autre, car les clés des cliniques sont tirées au hasard à la première utilisation : **copiez l'identifiant affiché**, ne tapez pas celui de ce document.

> Les données sont **synthétiques**. Dites-le dès le début : c'est ce que le sujet exige, et c'est ce qui rend la démonstration publiable.

## Avant la séance (5 minutes)

```powershell
cd fedtrace-blockchain
.venv\Scripts\Activate.ps1                      # Linux / macOS / WSL :  source .venv/bin/activate
python -m pytest -q                             # 203 tests, environ 40 s : à lancer UNE fois avant, pas pendant
python -m ui.server --no-browser                # laisser tourner dans un 2e terminal ; ouvrir http://127.0.0.1:8000
```

Plan B si l'ordinateur plante : les captures de la console sont dans `docs/img/`, les résultats chiffrés dans `results/measures.md`.

## Le fil de la démonstration

| min | étape | on montre | message à faire passer |
|---:|---|---|---|
| 1 | Le problème | un schéma du déroulement (onglet **Le processus**) | le modèle fédéré est opaque : qui a contribué ? ce modèle est-il le bon ? |
| 2 | La fédération | commande 1 | 3 cliniques apprennent ensemble ; chaque étape laisse une empreinte dans un registre chaîné |
| 2 | Un diagnostic certifié | commande 2 | la **porte** : sans modèle certifié, pas de diagnostic ; le patient n'apparaît que sous un pseudonyme |
| 1 | L'audit | commande 3 | on remonte de la décision jusqu'au round 0 **sans réentraîner** |
| 1 | Une falsification | commandes 4 et 5 | modifier un fichier d'un seul chiffre est détecté, et l'on sait **lequel** |
| 1 | Une panne du registre | commande 6 | l'apprentissage continue, le diagnostic est **refusé** (échoue fermé), puis tout est rejoué sans perte |
| 2 | Une clinique malveillante | commande 7 | `fedavg` s'effondre (précision 0,000), `robust` écarte la clinique et **prouve** l'exclusion |
| 1 | Les 5 scénarios du sujet | commande 8 | tout ce qui précède, vérifié automatiquement |
| 1 | Les mesures | `results/measures.md` | 274 falsifications sur 274 détectées, 0 faux accord, 1 826 octets ancrés par round |

### 1. La fédération (≈ 3 s)

```powershell
python run_federation.py --rounds 3
```

On voit un tableau par round (précision, perte, F1, empreinte du modèle) et, à la fin :
`Registre (local) : 4 rounds, 12 contributions, 4 modeles ancres, 19 blocs, chaine integre`.

*À dire :* « 12 contributions : 3 cliniques × 4 rounds (le round 0 calcule la normalisation commune). Chacune est **signée** puis **ancrée avant** d'être envoyée au serveur. »

### 2. Un diagnostic

```powershell
python -m clinic.diagnose --clinic clinic_1 --row 5
```

Sortie : `PORTE DE CERTIFICATION (ledger) : OK - modèle certifié par la fédération au round 3 (stratégie robust)`, le diagnostic avec ses probabilités, l'**explication** (contribution de
chaque variable), le pseudonyme `CASE-…`, et `Decision : DEC-…  (statut : pending)` avec `Ancrage : done`. **Copier le `DEC-…`.**

*À dire :* « Le registre reçoit le pseudonyme, l'empreinte du modèle et l'empreinte de l'explication. Ni l'âge, ni les analyses, ni le texte de l'explication. »

### 3. L'audit

```powershell
python -m common.verify --decision DEC-xxxxxxxxxxxxxxxx
```

Fin de la sortie : `provenance complète jusqu'au round 0 - 4 round(s) remontés` puis `RESULTAT : DECISION VERIFIEE   (8 ms)`. Chaque round liste ses contributions (retenues ou écartées), avec l'effectif et la transaction.

### 4. Falsifier l'explication (ouvrir le fichier à la main, c'est plus parlant)

Ouvrir `outbox/clinic_1/decisions/DEC-xxxxxxxxxxxxxxxx/explanation.json` dans l'éditeur et changer **un** nombre de `"contribution"` (par exemple mettre `0.0` à la place de `0.640027`).
Sans éditeur :

```powershell
python -c "import json,sys; p=sys.argv[1]; d=json.load(open(p,encoding='utf-8')); d['contributions'][0]['contribution']=0.0; json.dump(d,open(p,'w',encoding='utf-8'),indent=2,sort_keys=True)" outbox/clinic_1/decisions/DEC-xxxxxxxxxxxxxxxx/explanation.json
```

### 5. Auditer de nouveau

```powershell
python -m common.verify --decision DEC-xxxxxxxxxxxxxxxx
```

Sortie : `[ANOMALIE] explication non modifiée depuis sa remise  - FALSIFIÉE : recalculée … <> ancrée …` et `RESULTAT : ANOMALIE DETECTEE`. Le code de sortie est 1 (utilisable dans un script).

*À dire :* « Le falsificateur peut aussi corriger `decision.json` : ça ne change rien, la référence est l'empreinte **ancrée**, qu'il ne peut pas modifier. C'est la différence entre un journal et une porte. »

### 6. Une panne du registre

```powershell
python -m anchoring.ctl status                  # registre en service, chaîne intègre, files vides
python -m anchoring.ctl down                    # simule la panne
python -m clinic.diagnose --clinic clinic_1 --row 6
```

Sortie : `PORTE DE CERTIFICATION (ledger) : REFUS - registre injoignable … Aucun diagnostic n'est produit.`

```powershell
python -m anchoring.ctl up
python -m anchoring.ctl flush                   # rejoue les ancrages restés en file
python -m anchoring.ctl verify                  # CHAINE INTEGRE ; RECOUPEMENT : toutes les confirmations des acteurs sont dans le registre
```

*À dire :* « Pendant la panne, **l'apprentissage continue** (les ancrages attendent dans une file durable) mais **on ne diagnostique pas** : sans preuve de provenance, mieux vaut retarder que se tromper. C'est mesuré : 18 refus sur 18 pendant une panne. »

### 7. Une clinique malveillante (≈ 10 s)

```powershell
python run_attack.py --rounds 6
```

Tableau comparant `robust` et `fedavg` : à partir du round 3, `clinic_3` envoie l'**inverse** de ce qu'elle a appris, ×10. `fedavg` : précision 0,868 → 0,028 → 0,004 → **0,000**. `robust` : 0,926, et la ligne
`Preuve d'exclusion : clinic_3 : distance 1.6149 > 3.0 x mediane 0.0537`. Plus bas, le registre montre que la contribution empoisonnée avait été **signée et ancrée avant l'agrégation**.

*À dire :* « La clinique ne peut pas nier : sa signature et l'empreinte sont dans le registre. Et le serveur ne peut pas la faire disparaître : le contrat refuse un round qui omet une contribution ancrée. »

### 8. Les cinq scénarios du sujet (≈ 2 s)

```powershell
python run_scenarios.py
```

Fin : `5/5 scenarios reussis`. Ils couvrent : nominal ; explication falsifiée ; modèle non certifié (y compris modèle **révoqué**) ; clinique malveillante ; indisponibilité du registre et audit complet.

### 9. La console web (si le temps le permet)

`http://127.0.0.1:8000` — parcours conseillé :

1. **Fédération** → lancer 3 rounds ;
2. **Registre** → regarder les blocs, puis « falsifier » un bloc : l'intégrité passe au rouge ; « restaurer » ;
3. **Diagnostic** → choisir un patient, lire le refus ou l'autorisation, valider par le médecin ;
4. **Provenance & audit** → l'arbre complet ;
5. **Mesures** → les résultats chiffrés de `results/measures.json`.

La console travaille dans un dossier **temporaire** : on peut tout casser sans toucher à `outbox/`.

### 10. Les mesures (`results/measures.md`, ou `python -m measures.run_measures`, ≈ 12 s)

À citer : surcoût de l'ancrage 22 ms → 55 ms par round (registre local) ; 1 826 octets ancrés par round quel que soit le modèle ; 274 falsifications détectées sur 274, 0 fausse alerte sur 31 contrôles ;
0 faux refus et 0 faux accord de la porte ; registre : 6,8 Ko par round, croissance linéaire.

### 11. Fabric (facultatif, si le réseau est prêt)

```bash
cd fabric/native && ./fabric_native.sh start     # 25 s si le réseau a déjà été déployé
cd ../.. && python run_scenarios.py --ledger fabric   # 5 scénarios sur le vrai réseau : ≈ 6 minutes
```

En séance, préférer montrer `results/fabric_e2e.json` (12 vérifications sur 12 : pair arrêté, deux pairs arrêtés, rejeu, rattrapage) ou `python fabric/native/e2e.py` lancé **avant**.

## Questions probables, et ce qu'on peut répondre honnêtement

| question | réponse |
|---|---|
| **Les données sont-elles réelles ?** | Non, **synthétiques** : le sujet interdit les données de patients réels. « Réalistes » seulement dans le sens où les variables ressemblent à un bilan de polyarthrite. |
| **Pourquoi 92 % de précision ?** | C'est flatteur : les classes sont très séparables et `Anti_CCP` ne manque que chez la classe 1 (voir `data/DATA.md`). La classe majoritaire fait 74 % à elle seule. Le projet démontre la **traçabilité**, pas le diagnostic. |
| **Alors pourquoi fédérer ?** | Avec des patients répartis de façon équilibrée, un modèle local suffit presque (0,916–0,923 contre 0,919). Quand chaque clinique voit surtout une classe, le F1 macro local tombe à 0,58–0,68 contre 0,78 pour le fédéré (`measures.md` §7). Dans tous les cas, la fédération évite de partager les patients. |
| **Pourquoi ne pas mettre les poids sur la chaîne ?** | Ce serait lourd (millions de paramètres) et exposerait le modèle. On ancre des empreintes : 1 826 octets par round, que le modèle fasse 21 ou 10 millions de paramètres. |
| **Et si l'agrégateur ment ?** | Il ne peut ni omettre une contribution ancrée (`E_CONTRIB_OMITTED`), ni écraser un round (`E_ALREADY_ANCHORED`), ni signer à la place d'une clinique. Il peut écarter une clinique, mais le dit et le prouve. |
| **Et si deux cliniques sur trois sont malveillantes ?** | Le filtre `robust` suppose une **majorité honnête** : il ne protège pas. Les contributions restent signées et ancrées, donc l'attaque est **traçable**, pas empêchée. |
| **Le registre local peut-il être réécrit ?** | Oui, c'est un seul nœud. Le recoupement des accusés de réception détecte une réécriture ou une troncature (20/20), et sur Fabric il faudrait corrompre une majorité d'organisations. |
| **Pourquoi Fabric et pas Ethereum ?** | Réseau **autorisé** (membres connus), identités réelles, aucun frais, finalité immédiate, politique « 3 organisations sur 4 ». Nous n'avons pas mesuré Ethereum : c'est un argument, pas un résultat (`docs/CHOIX_TECHNOLOGIQUES.md`). |
| **Les scripts Docker marchent-ils ?** | Ils sont adaptés au contrat v2 mais **n'ont pas été exécutés** par moi (pas de Docker dans mon environnement). Le réseau **natif** a, lui, été testé de bout en bout. |
| **Quel est le surcoût ?** | Registre local : +146 % de temps de calcul par round (22 → 55 ms), négligeable en absolu. Fabric : ≈ 2 s par transaction ; le mode différé ramène un round à 0,06 s. |
| **Y a-t-il de la confidentialité différentielle ?** | Non (`privacy: none`, déclaré à chaque contribution). C'est une extension prévue, pas une fonctionnalité de cette version. |
