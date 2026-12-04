#!/usr/bin/env bash
#
# FedTrace - deploiement (ou mise a jour) du chaincode sur le canal "fedtrace".
#
# Les 4 etapes du cycle de vie d'un chaincode Fabric :
#   1. EMPAQUETER   le dossier fabric/chaincode en une archive .tar.gz
#   2. INSTALLER    l'archive sur le peer de CHAQUE organisation
#   3. APPROUVER    la definition du chaincode par CHAQUE organisation (avec son admin)
#   4. VALIDER      (commit) sur le canal, une fois la majorite (3 sur 4) atteinte
#
# Usage (dans Ubuntu, depuis fabric/network, reseau demarre) :
#   ./deploy.sh
# A chaque relance, la "sequence" est augmentee de 1 : c'est une MISE A JOUR.

set -euo pipefail

NETWORK_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$NETWORK_DIR"

CHANNEL=fedtrace
CC_NAME=fedtrace
CC_PATH="$NETWORK_DIR/../chaincode"
ORG_DIR="$NETWORK_DIR/organizations"
ORDERER_CA="$ORG_DIR/ordererOrganizations/fedtrace.com/tlsca/tlsca.fedtrace.com-cert.pem"

declare -A PEER_PORT=( [aggregator]=7051 [clinic1]=8051 [clinic2]=9051 [clinic3]=10051 )
declare -A MSP_ID=( [aggregator]=AggregatorMSP [clinic1]=Clinic1MSP [clinic2]=Clinic2MSP [clinic3]=Clinic3MSP )
ORGS=(aggregator clinic1 clinic2 clinic3)

info() { echo -e "\033[1;34m==>\033[0m $*"; }
ok()   { echo -e "\033[1;32m OK\033[0m $*"; }
fail() { echo -e "\033[1;31mERREUR\033[0m $*" >&2; exit 1; }

[ -f "$NETWORK_DIR/config/core.yaml" ] || fail "reseau non initialise : lancer d'abord ./network.sh up"
[ -f "$CC_PATH/package.json" ] || fail "chaincode introuvable : $CC_PATH/package.json"

# Agir en tant qu'ADMIN d'une organisation, via son peer
use_org() {
  local org=$1
  export FABRIC_CFG_PATH="$NETWORK_DIR/config"
  export CORE_PEER_TLS_ENABLED=true
  export CORE_PEER_LOCALMSPID="${MSP_ID[$org]}"
  export CORE_PEER_TLS_ROOTCERT_FILE="$ORG_DIR/peerOrganizations/$org.fedtrace.com/tlsca/tlsca.$org.fedtrace.com-cert.pem"
  export CORE_PEER_MSPCONFIGPATH="$ORG_DIR/peerOrganizations/$org.fedtrace.com/users/Admin@$org.fedtrace.com/msp"
  export CORE_PEER_ADDRESS="localhost:${PEER_PORT[$org]}"
}

# ---------------------------------------------------------------- sequence / version
use_org aggregator
CURRENT=$(peer lifecycle chaincode querycommitted -C "$CHANNEL" -n "$CC_NAME" 2>/dev/null \
          | sed -n 's/.*Sequence: \([0-9]*\).*/\1/p' || true)
SEQUENCE=$(( ${CURRENT:-0} + 1 ))
VERSION="$SEQUENCE"
LABEL="${CC_NAME}_${VERSION}"
if [ "$SEQUENCE" -eq 1 ]; then
  info "Premier deploiement du chaincode $CC_NAME (sequence 1)"
else
  info "Mise a jour du chaincode $CC_NAME : sequence $CURRENT -> $SEQUENCE"
fi

# ---------------------------------------------------------------- 1. empaqueter
info "1/4 Empaquetage de $CC_PATH"
PKG_FILE="$NETWORK_DIR/channel-artifacts/$LABEL.tar.gz"
rm -f "$PKG_FILE"
peer lifecycle chaincode package "$PKG_FILE" --path "$CC_PATH" --lang node --label "$LABEL"
ok "archive : channel-artifacts/$LABEL.tar.gz"

# ---------------------------------------------------------------- 2. installer
info "2/4 Installation sur les 4 peers (la 1re fois : construction de l'image, quelques minutes)"
for org in "${ORGS[@]}"; do
  use_org "$org"
  if peer lifecycle chaincode queryinstalled 2>/dev/null | grep -q "Label: $LABEL"; then
    ok "deja installe sur peer0.$org"
  else
    peer lifecycle chaincode install "$PKG_FILE" >/dev/null 2>&1 \
      || { peer lifecycle chaincode install "$PKG_FILE"; fail "installation sur peer0.$org"; }
    ok "installe sur peer0.$org"
  fi
done
use_org aggregator
PACKAGE_ID=$(peer lifecycle chaincode queryinstalled | sed -n "s/^Package ID: \(${LABEL}:[0-9a-f]*\), Label: ${LABEL}$/\1/p")
[ -n "$PACKAGE_ID" ] || fail "identifiant du paquet introuvable"
ok "package ID : $PACKAGE_ID"

# ---------------------------------------------------------------- 3. approuver
info "3/4 Approbation par chaque organisation (avec le badge de son admin)"
for org in "${ORGS[@]}"; do
  use_org "$org"
  peer lifecycle chaincode approveformyorg -o localhost:7050 --ordererTLSHostnameOverride orderer.fedtrace.com \
    --tls --cafile "$ORDERER_CA" --channelID "$CHANNEL" --name "$CC_NAME" \
    --version "$VERSION" --package-id "$PACKAGE_ID" --sequence "$SEQUENCE" >/dev/null 2>&1 \
    || fail "approbation par ${MSP_ID[$org]}"
  ok "approuve par ${MSP_ID[$org]}"
done

info "Etat des approbations :"
use_org aggregator
peer lifecycle chaincode checkcommitreadiness --channelID "$CHANNEL" --name "$CC_NAME" \
  --version "$VERSION" --sequence "$SEQUENCE" --output json | jq -r '.approvals | to_entries[] | "   \(.key) : \(.value)"'

# ---------------------------------------------------------------- 4. valider (commit)
info "4/4 Validation sur le canal $CHANNEL"
PEER_ARGS=()
for org in "${ORGS[@]}"; do
  PEER_ARGS+=(--peerAddresses "localhost:${PEER_PORT[$org]}"
              --tlsRootCertFiles "$ORG_DIR/peerOrganizations/$org.fedtrace.com/tlsca/tlsca.$org.fedtrace.com-cert.pem")
done
use_org aggregator
peer lifecycle chaincode commit -o localhost:7050 --ordererTLSHostnameOverride orderer.fedtrace.com \
  --tls --cafile "$ORDERER_CA" --channelID "$CHANNEL" --name "$CC_NAME" \
  --version "$VERSION" --sequence "$SEQUENCE" "${PEER_ARGS[@]}" >/dev/null 2>&1 \
  || fail "validation sur le canal"
ok "chaincode valide sur le canal"

echo
peer lifecycle chaincode querycommitted -C "$CHANNEL" -n "$CC_NAME"
