# Fiche du jeu de données

> **Ces données sont SYNTHÉTIQUES.** Aucun de ces « patients » n'existe. Le sujet du projet interdit l'usage de données
> de patients réels ; le README du dépôt d'origine de l'équipe le dit aussi (« les données utilisées sont synthétiques »).
> Partout dans ce projet (code, console, rapport, présentation), on parle de **« jeu de données synthétique réaliste »** :
> réaliste parce que ses variables ressemblent à celles d'un bilan de polyarthrite rhumatoïde (facteur rhumatoïde,
> anticorps anti-CCP, CRP, vitesse de sédimentation), synthétique parce qu'il a été généré, pas collecté.

## Fichiers

| fichier | rôle | lignes |
|---|---|---:|
| `clinic_1/train.csv` | patients de la clinique 1 (**privés à la clinique**, ne quittent jamais son dossier) | 886 |
| `clinic_2/train.csv` | patients de la clinique 2 (privés) | 886 |
| `clinic_3/train.csv` | patients de la clinique 3 (privés) | 886 |
| `server/val.csv` | jeu de **validation** : l'agrégateur mesure le modèle à chaque round | 570 |
| `server/test.csv` | jeu de **test** simulé : sert aux diagnostics de démonstration et aux mesures finales | 570 |

Total : **3 798 lignes** (2 658 pour l'entraînement, 1 140 pour la validation et le test).
Le serveur n'a **jamais** accès aux `train.csv` : il ne voit que des agrégats (round 0) puis des poids (rounds suivants).

## Colonnes

| colonne | sens | valeurs |
|---|---|---|
| `Age` | âge en années | 20 à 80 |
| `Gender` | sexe | `Male`, `Female` |
| `RF` | facteur rhumatoïde | décimal ≥ 0 (peut manquer) |
| `Anti_CCP` | anticorps anti-peptides citrullinés | décimal ≥ 0 (peut manquer) |
| `CRP` | protéine C réactive | décimal ≥ 0 (peut manquer) |
| `ESR` | vitesse de sédimentation | décimal ≥ 0 (peut manquer) |
| `label` | classe | `0` = sain, `1` = polyarthrite **séropositive**, `2` = polyarthrite **séronégative** |

Une valeur manquante est une **case vide**. Le fichier est **refusé** (jamais corrigé en silence) si une colonne manque,
si une valeur n'est pas numérique, si `Gender` ou `label` sont inconnus ou si une valeur sort des bornes plausibles :
`python -m common.dataset` le vérifie.

## Répartition des classes

| ensemble | sain (0) | séropositive (1) | séronégative (2) |
|---|---:|---:|---:|
| clinique 1 | 117 | 653 | 116 |
| clinique 2 | 116 | 653 | 117 |
| clinique 3 | 117 | 652 | 117 |
| validation | 75 | 420 | 75 |
| test | 75 | 420 | 75 |
| **ensemble** | **500** | **2 798** | **500** |

Les trois cliniques ont la même répartition : le découpage est **IID** (déclaré comme tel). La classe 1 représente 74 % des lignes :
la **précision seule est trompeuse** (prédire « séropositive » pour tout le monde donnerait déjà 74 %). C'est pourquoi les mesures
rapportent aussi le **F1 macro** (moyenne des trois classes).

## Valeurs manquantes

Environ 9 à 23 % des valeurs de `RF`, `Anti_CCP`, `CRP` et `ESR` manquent selon la clinique (`Age` et `Gender` ne manquent jamais).
Au prétraitement (`common/preprocess.py`), une valeur manquante est remplacée par la **moyenne fédérée** de la variable, puis la variable est
standardisée. Cette moyenne n'est connue d'aucune clinique seule : chaque clinique envoie au serveur, pour chaque variable, quatre agrégats
(`n_obs`, `n_total`, `somme`, `somme des carrés`) calculés sur les valeurs **observées**, et le serveur en tire le scaler fédéré (`outbox/server/scaler.json`).

## Biais connus du jeu de données (à savoir avant de lire les résultats)

1. **Le manque dépend de la classe.** `Anti_CCP` ne manque **que** chez les patients de la classe 1 (séropositive) : aucune valeur manquante
   dans les classes 0 et 2. Le prétraitement impute la moyenne (le modèle ne reçoit pas d'indicateur de manque), mais ce schéma de manque
   n'existe pas tel quel en clinique : la génération a laissé des indices du diagnostic.
2. **Les classes sont très séparables.** Par exemple `CRP` va de 0 à 13,7 chez les sains et de 11 à 30 chez les séropositifs ; `RF` et `ESR`
   se recouvrent peu.
3. **Conséquence :** la précision d'environ 92 % obtenue sur ce jeu est **flatteuse** : elle ne dit rien de la performance clinique réelle.
   Ce projet démontre la **traçabilité** d'un apprentissage fédéré, pas la qualité d'un diagnostic.
4. **Cohorte unique découpée artificiellement.** Les trois « cliniques » reçoivent des morceaux d'un même ensemble : c'est une fédération
   **simulée**. La mesure « répartition déséquilibrée » (`results/measures.md`, §7) réaffecte ensuite les mêmes patients pour que chaque
   clinique voie surtout une classe, afin d'étudier un cas moins favorable.

## Confidentialité dans le projet

- **Aucun patient, aucune ligne, aucun poids** n'est écrit dans le registre : seulement des **empreintes SHA-256**, des identités de cliniques,
  des effectifs, la stratégie et les métriques.
- Au moment d'un diagnostic, le patient est désigné par un **pseudonyme** `CASE-…` : HMAC-SHA256 de son identifiant avec une clé secrète
  propre à la clinique (`data/<clinique>/secret.key`, créée à la demande, **jamais publiée**). Le registre ne reçoit que ce pseudonyme.
- `privacy: none` est déclaré à chaque contribution : **pas de confidentialité différentielle** dans cette version (voir « Limites » du README).

## Régénérer ou remplacer les données

Pour essayer d'autres données (synthétiques !), remplacer les cinq CSV en gardant **les mêmes colonnes** et lancer :

```
python -m common.dataset      # valide les fichiers
python run_federation.py --rounds 6
```

Ne jamais déposer ici des données de patients réels : elles seraient poussées sur GitHub avec le reste du dépôt.
