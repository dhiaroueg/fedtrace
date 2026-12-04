# Notes de conception de l'équipe

> Traduction en français de nos notes de travail du début du projet (écrites à l'origine en dialecte tunisien, dans un fichier texte).
> Elles expliquent **pourquoi** le code est organisé comme il l'est ; la version rédigée et à jour est dans le `README.md`.

## 1. Les données restent dans chaque clinique

Première décision : chaque clinique garde ses propres données (`data/clinic_N/train.csv`). Dans le réseau Fabric, chaque clinique est une
**organisation** distincte ; aucune clinique ne voit les patients d'une autre, et rien de ce fichier n'est envoyé au serveur ni au registre.

## 2. Pourquoi il faut un scaler fédéré

Dans `common/dataset.py`, on s'assure d'abord que les colonnes sont bien formées (sinon on refuse le fichier). Ensuite vient la **normalisation** :
les variables n'ont pas la même échelle (un âge de 90 ans et un âge de 2 ans, un CRP de 30 et un sexe codé 0/1), donc on ne peut pas
entraîner directement. Normaliser demande une **moyenne** et un **écart-type** valables pour *toutes* les cliniques.

Chaque clinique ne peut pas envoyer ses données pour que le serveur calcule ces deux valeurs. Elle envoie donc seulement des **agrégats**
(nombre d'observations, somme, somme des carrés, par variable), avec leur **empreinte** (hash). Le serveur (`server/federated_scaler.py`)
en déduit `scaler.json` : moyenne et écart-type globaux, sans qu'aucun patient ne soit sorti. `common/preprocess.py` applique ensuite la
normalisation avec ce scaler.

## 3. Le modèle et le round 0

On construit une **régression logistique multinomiale** : 3 classes × 6 variables = 18 poids, plus 3 biais = **21 paramètres**.

Le **round 0** ne contient que : l'empreinte du scaler (qui ne change plus ensuite), les 21 poids mis à 0, la liste des colonnes
(âge, sexe, …) et les 3 classes (sain, séropositif, séronégatif). C'est l'**agrégateur** qui le produit (`server/init_round0.py`).

## 4. Les rounds suivants

Une fois le round 0 prêt, chaque clinique lance `clinic/local_train.py` : elle calcule de nouveaux poids sur **ses** patients, fabrique une
**contribution** et l'envoie au serveur. Ce n'est pas la clinique qui moyenne : c'est le serveur.

## 5. L'agrégation n'est pas une simple moyenne

Dans `server/aggregate.py`, on ne se contente pas de faire la moyenne des poids : on **vérifie d'abord qu'aucune clinique n'est malveillante**
(stratégie `robust`) et on écarte celle dont la mise à jour s'éloigne trop des autres. Le rejet est écrit, avec son motif, dans le registre.
