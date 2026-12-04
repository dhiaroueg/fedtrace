# Mesures FedTrace (sujet §10)

Générées le 2026-11-29 23:46 sur Linux x86_64, Python 3.13.18, 2 CPU, numpy 2.5.3 ; registre local ; Fabric 2.5 (4 organisations, Raft) ; 6 rounds, 5 répétitions, 20 essais par falsification.

> Données : jeu de données SYNTHÉTIQUE réaliste (aucun patient réel). Voir `data/DATA.md`.

## 1. Surcoût de l'ancrage par round

| configuration | durée médiane | dont registre | tx / round | octets / round | surcoût vs A |
|---|---:|---:|---:|---:|---:|
| A : fédération seule (aucun registre) | 22.2 ms | 0.0 ms | 0.0 | 0 | — |
| B : modèles et rounds ancrés (porte = fichiers locaux) | 30.9 ms | 2.4 ms | 1.0 | 572 | +39.2 % |
| C : contributions signées + rounds + décisions (porte = registre) | 54.5 ms | 11.1 ms | 4.0 | 1826 | +146.0 % |

Registre local à un seul nœud (fichier chaîné, fsync à chaque bloc) : 0.95 ms par transaction (médiane), 4 transactions et 1826 octets par round. Sur Fabric, chaque transaction attend la validation par la majorité des organisations (≈ 2 s) : voir la section Fabric ; la file d'attente permet de ne pas faire attendre l'apprentissage.

## 2. Octets envoyés au registre selon la taille du modèle

| paramètres | poids (float32) | octets ancrés / round | calcul de l'empreinte |
|---:|---:|---:|---:|
| 21 | 84 octets | 1826 octets | 0.1 ms |
| 1 000 | 3.9 Ko | 1826 octets | 0.1 ms |
| 100 000 | 390.6 Ko | 1826 octets | 0.5 ms |
| 1 000 000 | 3.8 Mo | 1826 octets | 7.5 ms |
| 10 000 000 | 38.1 Mo | 1826 octets | 67.2 ms |

Le volume ancré ne dépend pas de la taille du modèle : on ancre des empreintes de 32 octets, jamais les poids. Seul le calcul de l'empreinte, local à la clinique, croît avec le modèle.

## 3. Reconstruction de la provenance selon la profondeur

| rounds remontés | audit à froid | audit à chaud | contrôles | verdict |
|---:|---:|---:|---:|---|
| 2 | 4.1 ms | 2.1 ms | 20 | VERIFIED |
| 3 | 4.9 ms | 2.8 ms | 28 | VERIFIED |
| 4 | 5.6 ms | 3.5 ms | 36 | VERIFIED |
| 5 | 6.4 ms | 4.6 ms | 44 | VERIFIED |
| 7 | 8.2 ms | 6.1 ms | 60 | VERIFIED |
| 9 | 10.2 ms | 8.0 ms | 76 | VERIFIED |
| 11 | 12.4 ms | 9.8 ms | 92 | VERIFIED |
| 13 | 13.5 ms | 11.2 ms | 108 | VERIFIED |

« À froid » : nouveau processus d'audit, qui relit et revérifie toute la chaîne. Aucun réentraînement : on relit et on recalcule des empreintes.

## 4. Détection des falsifications

| couche | falsification | détectées / essais |
|---|---|---:|
| hors chaîne | Explication modifiée après sa remise (fichier hors chaîne) | 20/20 |
| hors chaîne | Fichier de décision modifié (probabilité, classe, clinique, modèle, pseudonyme) | 20/20 |
| hors chaîne | Poids d'un modèle modifiés d'un seul chiffre (+1e-9) | 20/20 |
| hors chaîne | Compte rendu d'un round modifié (métriques, retenues, écartées) | 20/20 |
| hors chaîne | Mise à jour d'une clinique modifiée après son ancrage | 20/20 |
| hors chaîne | Agrégats statistiques du round 0 modifiés | 20/20 |
| hors chaîne | Normalisation fédérée (scaler) modifiée | 20/20 |
| registre | Bloc du registre modifié (empreinte non recalculée) | 20/20 |
| registre | Bloc réécrit, empreintes de la chaîne recalculées (identifiants conservés) | 20/20 |
| registre | Réécriture COMPLÈTE : contenu, empreintes et identifiants recalculés | 20/20 |
| registre | Derniers blocs supprimés (chaîne tronquée sans casser le chaînage) | 20/20 |
| registre | Bloc supprimé au milieu de la chaîne | 20/20 |
| écriture | Contribution signée avec la clé d'une AUTRE clinique | 6/6 |
| écriture | Contribution sans signature | 3/3 |
| écriture | Empreinte changée après la signature | 3/3 |
| écriture | Contribution à un round déjà agrégé (trop tard) | 6/6 |
| écriture | Écrasement d'une contribution déjà ancrée par une autre valeur | 3/3 |
| écriture | Une clinique tente d'ancrer un round (réservé à l'agrégateur) | 3/3 |
| écriture | Une clinique tente de révoquer un modèle (réservé à l'agrégateur) | 3/3 |
| écriture | L'auditeur (lecture seule) tente d'écrire | 2/2 |
| écriture | Identité inconnue du consortium | 1/1 |
| écriture | Aucune tentative refusée n'a laissé de trace (hauteur du registre inchangée) | 1/1 |
| écriture | Rejeu à l'identique d'une écriture valide : accepté sans nouveau bloc | 3/3 |

**Taux de détection : 100.0 % (274/274)** ; fausses alertes : 0 sur 31 audits de contrôle (système intact ou restauré).

## 5. Porte de certification

| mesure | résultat |
|---|---:|
| modèles certifiés refusés à tort (faux refus) | 0 / 105 |
| modèles non certifiés autorisés (faux accords) | 0 / 330 |
| modèle révoqué refusé | 3 / 3 |
| refus pendant une panne du registre (porte fermée, par conception) | 18 / 18 |
| reprise normale après la panne | oui |
| diagnostic complet : certifié autorisé / hors fédération refusé | 6/6 et 6/6 |

Un refus pendant une panne est le coût assumé du mode « fermé » : disponibilité contre preuve de provenance.

## 6. Croissance du registre

| round | blocs | taille |
|---:|---:|---:|
| 0 | 7 | 8.7 Ko |
| 1 | 11 | 15.5 Ko |
| 2 | 15 | 22.3 Ko |
| 3 | 19 | 29.2 Ko |
| 4 | 23 | 36.0 Ko |
| 5 | 27 | 42.9 Ko |
| 6 | 31 | 49.7 Ko |

Croissance linéaire : ≈ 6.8 Ko par round (4 blocs : 3 contributions signées + 1 round).

## 7. Utilité du modèle (jeu de test, 570 patients)

**Répartition équilibrée des patients (données fournies)**

| modèle | précision | F1 macro | log-loss |
|---|---:|---:|---:|
| Fédéré (robust, 6 rounds) | 0.919 | 0.792 | 0.223 |
| Local seul : clinic_1 (886 patients) | 0.916 | 0.781 | 0.218 |
| Local seul : clinic_2 (886 patients) | 0.919 | 0.792 | 0.227 |
| Local seul : clinic_3 (886 patients) | 0.923 | 0.803 | 0.225 |
| Centralisé, même budget (non confidentiel) | 0.919 | 0.792 | 0.223 |
| Centralisé, convergé (non confidentiel) | 0.930 | 0.823 | 0.153 |

**Une clinique malveillante**

| modèle | précision | F1 macro | log-loss |
|---|---:|---:|---:|
| Sous attaque (clinic_3 inverse ses poids ×10 dès le round 3) : fedavg | 0.000 | 0.000 | 25.253 |
| Sous attaque (clinic_3 inverse ses poids ×10 dès le round 3) : robust | 0.919 | 0.791 | 0.222 |

Round par round (précision sur le jeu de validation de l'agrégateur), l'attaque commençant au round 3 :

| round | 0 | 1 | 2 | 3 | 4 | 5 | 6 |
|---|---:|---:|---:|---:|---:|---:|---:|
| `fedavg` | 0.132 | 0.916 | 0.926 | 0.868 | 0.028 | 0.004 | 0.000 |
| `robust` | 0.132 | 0.916 | 0.926 | 0.928 | 0.926 | 0.928 | 0.926 |

**Répartition déséquilibrée : chaque clinique voit surtout une classe (80 % / 10 % / 10 %)**

| modèle | précision | F1 macro | log-loss |
|---|---:|---:|---:|
| Fédéré (robust, 6 rounds) | 0.914 | 0.779 | 0.228 |
| Local seul : clinic_1 (511 patients) | 0.874 | 0.594 | 0.369 |
| Local seul : clinic_2 (1636 patients) | 0.886 | 0.681 | 0.258 |
| Local seul : clinic_3 (511 patients) | 0.872 | 0.583 | 0.369 |
| Centralisé, même budget (non confidentiel) | 0.919 | 0.792 | 0.223 |
| Centralisé, convergé (non confidentiel) | 0.930 | 0.823 | 0.153 |
| Fédéré (fedavg, 6 rounds) | 0.914 | 0.779 | 0.228 |

Lecture : avec des patients répartis de façon équilibrée, un modèle local suffit presque (précision 0.916 à 0.923 contre 0.919 pour le fédéré) : la fédération apporte surtout la confidentialité, à précision équivalente au centralisé. Quand chaque clinique voit surtout une classe, le F1 macro des modèles locaux tombe à 0.58–0.68 contre 0.78 pour le fédéré. Sous attaque, `fedavg` s'effondre ; `robust` écarte la clinique malveillante et le rejet est ancré.

## 8. Signatures Ed25519

Signer : 37 µs ; vérifier : 122 µs (médiane de 300).

## 9. Réseau Fabric réel

| mode | durée d'un round | autre |
|---|---:|---|
| bloquant (chaque transaction attend sa validation) | 8.23 s | 2039 ms par transaction (médiane), p95 2070 ms, 23 transactions |
| différé (file d'attente) | 0.06 s | 23 ancrages en file à la fin de l'apprentissage, rejoués en 41.2 s, 0 restant |

Mode bloquant : chaque transaction attend sa validation par la majorité (≈ 2 s : BatchTimeout de l'orderer). Mode différé : l'apprentissage ne dépend plus du registre ; les ancrages sont rejoués ensuite depuis la file, sans perte.
