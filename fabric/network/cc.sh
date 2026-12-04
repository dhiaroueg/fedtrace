#!/usr/bin/env bash
#
# FedTrace - appeler le chaincode "fedtrace" en tant qu'une organisation.
#
# Usage (dans Ubuntu, depuis fabric/network) :
#   ./cc.sh <org> query  <Fonction> [arg1 arg2 ...]     lecture  (1 peer, rien n'est ecrit)
#   ./cc.sh <org> invoke <Fonction> [arg1 arg2 ...]     ecriture (validee par les peers, puis ecrite dans un bloc)
#
#   <org> = aggregator | clinic1 | clinic2 | clinic3   (on agit avec le badge de User1 de cette organisation)
#
# Exemples (contrat v2 ; la federation de demonstration s'appelle "fedtrace-ra") :
#   ./cc.sh clinic1 query  WhoAmI                                     qui suis-je pour le registre ? (identite lue dans le certificat)
#   ./cc.sh aggregator query GetSummary fedtrace-ra                   rounds, contributions, modeles, decisions
#   ./cc.sh clinic2 query  GetClinicKey clinic_1                      cle publique de signature enregistree pour clinic_1
#   ./cc.sh clinic2 query  GetRound fedtrace-ra 3                     bilan ancre du round 3
#   ./cc.sh clinic2 query  GetContribution fedtrace-ra 3 clinic_1     contribution signee de clinic_1 au round 3
#   ./cc.sh clinic1 query  GetModelProvenance fedtrace-ra <empreinte> chaine de provenance d'un modele
#   ./cc.sh aggregator invoke RevokeModel fedtrace-ra <empreinte> "motif"     seul l'agregateur peut revoquer
#
# AnchorContribution / AnchorRound / AnchorDecision exigent une signature Ed25519 et des JSON canoniques :
# on ne les ecrit pas a la main, c'est le code Python qui les envoie (python run_federation.py --ledger fabric).
# Tenter de les appeler d'une mauvaise identite est en revanche un bon test (ex. : une clinique qui appelle
# RevokeModel recoit E_UNAUTHORIZED).

set -euo pipefail

NETWORK_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
CHANNEL=fedtrace
CC_NAME=fedtrace
ORG_DIR="$NETWORK_DIR/organizations"
ORDERER_CA="$ORG_DIR/ordererOrganizations/fedtrace.com/tlsca/tlsca.fedtrace.com-cert.pem"

declare -A PEER_PORT=( [aggregator]=7051 [clinic1]=8051 [clinic2]=9051 [clinic3]=10051 )
declare -A MSP_ID=( [aggregator]=AggregatorMSP [clinic1]=Clinic1MSP [clinic2]=Clinic2MSP [clinic3]=Clinic3MSP )

if [ $# -lt 3 ] || [ -z "${PEER_PORT[$1]:-}" ] || { [ "$2" != query ] && [ "$2" != invoke ]; }; then
  sed -n '4,23p' "$0"; exit 1
fi
ORG=$1; MODE=$2; FCN=$3; shift 3

# arguments -> JSON {"function":"...","Args":["...","..."]}
ARGS_JSON=$(jq -cn --arg f "$FCN" '{function:$f, Args:$ARGS.positional}' --args "$@")

export FABRIC_CFG_PATH="$NETWORK_DIR/config"
export CORE_PEER_TLS_ENABLED=true
export CORE_PEER_LOCALMSPID="${MSP_ID[$ORG]}"
export CORE_PEER_TLS_ROOTCERT_FILE="$ORG_DIR/peerOrganizations/$ORG.fedtrace.com/tlsca/tlsca.$ORG.fedtrace.com-cert.pem"
export CORE_PEER_MSPCONFIGPATH="$ORG_DIR/peerOrganizations/$ORG.fedtrace.com/users/User1@$ORG.fedtrace.com/msp"
export CORE_PEER_ADDRESS="localhost:${PEER_PORT[$ORG]}"

if [ "$MODE" = query ]; then
  peer chaincode query -C "$CHANNEL" -n "$CC_NAME" -c "$ARGS_JSON"
else
  # on demande la validation aux 4 peers (la regle exige 3 sur 4)
  PEERS=()
  for o in aggregator clinic1 clinic2 clinic3; do
    PEERS+=(--peerAddresses "localhost:${PEER_PORT[$o]}"
            --tlsRootCertFiles "$ORG_DIR/peerOrganizations/$o.fedtrace.com/tlsca/tlsca.$o.fedtrace.com-cert.pem")
  done
  peer chaincode invoke -o localhost:7050 --ordererTLSHostnameOverride orderer.fedtrace.com \
    --tls --cafile "$ORDERER_CA" -C "$CHANNEL" -n "$CC_NAME" "${PEERS[@]}" \
    --waitForEvent -c "$ARGS_JSON"
fi
