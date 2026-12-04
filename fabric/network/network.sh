#!/usr/bin/env bash
#
# FedTrace - demarrage / arret du reseau Fabric et creation du canal "fedtrace".
#
# Usage (dans Ubuntu, depuis fabric/network) :
#   ./network.sh up        genere certificats + bloc 0 (si absents), demarre les 5 noeuds,
#                          cree le canal et y fait entrer l'orderer et les 4 peers
#   ./network.sh status    etat des conteneurs et du canal sur chaque peer
#   ./network.sh down      arrete tout et efface registres, certificats et bloc 0
#
# Outils requis dans le PATH : cryptogen, configtxgen, osnadmin, peer (Fabric 2.5).

set -euo pipefail

NETWORK_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$NETWORK_DIR"

CHANNEL=fedtrace
ORG_DIR="$NETWORK_DIR/organizations"
ARTIFACTS="$NETWORK_DIR/channel-artifacts"
BLOCK="$ARTIFACTS/$CHANNEL.block"

# certificats de l'orderer (pour parler a son API d'administration, port 7053)
ORDERER_CA="$ORG_DIR/ordererOrganizations/fedtrace.com/tlsca/tlsca.fedtrace.com-cert.pem"
ORDERER_ADMIN_CERT="$ORG_DIR/ordererOrganizations/fedtrace.com/orderers/orderer.fedtrace.com/tls/server.crt"
ORDERER_ADMIN_KEY="$ORG_DIR/ordererOrganizations/fedtrace.com/orderers/orderer.fedtrace.com/tls/server.key"

# organisation -> port de son peer
declare -A PEER_PORT=( [aggregator]=7051 [clinic1]=8051 [clinic2]=9051 [clinic3]=10051 )
declare -A MSP_ID=( [aggregator]=AggregatorMSP [clinic1]=Clinic1MSP [clinic2]=Clinic2MSP [clinic3]=Clinic3MSP )
ORGS=(aggregator clinic1 clinic2 clinic3)

info()  { echo -e "\033[1;34m==>\033[0m $*"; }
ok()    { echo -e "\033[1;32m OK\033[0m $*"; }
fail()  { echo -e "\033[1;31mERREUR\033[0m $*" >&2; exit 1; }

check_tools() {
  for t in cryptogen configtxgen osnadmin peer docker; do
    command -v "$t" >/dev/null || fail "outil introuvable : $t (ajouter les binaires Fabric au PATH)"
  done
}

# Le CLI 'peer' a besoin d'un core.yaml : on copie celui livre avec les binaires Fabric
# (configuration par defaut de l'outil, aucun lien avec un autre projet).
prepare_peer_cli_config() {
  if [ ! -f "$NETWORK_DIR/config/core.yaml" ]; then
    local src
    src="$(dirname "$(command -v peer)")/../config/core.yaml"
    [ -f "$src" ] || fail "core.yaml introuvable a cote des binaires ($src)"
    mkdir -p "$NETWORK_DIR/config"
    cp "$src" "$NETWORK_DIR/config/core.yaml"
  fi
}

# Positionne les variables pour agir en tant qu'ADMIN d'une organisation, via son peer.
use_org() {
  local org=$1
  export FABRIC_CFG_PATH="$NETWORK_DIR/config"
  export CORE_PEER_TLS_ENABLED=true
  export CORE_PEER_LOCALMSPID="${MSP_ID[$org]}"
  export CORE_PEER_TLS_ROOTCERT_FILE="$ORG_DIR/peerOrganizations/$org.fedtrace.com/tlsca/tlsca.$org.fedtrace.com-cert.pem"
  export CORE_PEER_MSPCONFIGPATH="$ORG_DIR/peerOrganizations/$org.fedtrace.com/users/Admin@$org.fedtrace.com/msp"
  export CORE_PEER_ADDRESS="localhost:${PEER_PORT[$org]}"
}

generate_artifacts() {
  if [ ! -d "$ORG_DIR" ]; then
    info "Generation des certificats (cryptogen)"
    cryptogen generate --config=crypto-config.yaml --output=organizations >/dev/null
  fi
  if [ ! -f "$BLOCK" ]; then
    info "Generation du bloc 0 du canal (configtxgen)"
    mkdir -p "$ARTIFACTS"
    FABRIC_CFG_PATH="$NETWORK_DIR" configtxgen -profile FedTraceChannel \
      -outputBlock "$BLOCK" -channelID "$CHANNEL" 2>/dev/null
  fi
  ok "certificats et bloc 0 prets"
}

start_nodes() {
  info "Demarrage des 5 noeuds (docker compose)"
  docker compose up -d
  sleep 3
}

orderer_join() {
  info "L'orderer rejoint le canal $CHANNEL"
  if osnadmin channel list -o localhost:7053 --ca-file "$ORDERER_CA" \
       --client-cert "$ORDERER_ADMIN_CERT" --client-key "$ORDERER_ADMIN_KEY" 2>/dev/null | grep -q "\"$CHANNEL\""; then
    ok "orderer deja dans le canal"
    return
  fi
  osnadmin channel join --channelID "$CHANNEL" --config-block "$BLOCK" -o localhost:7053 \
    --ca-file "$ORDERER_CA" --client-cert "$ORDERER_ADMIN_CERT" --client-key "$ORDERER_ADMIN_KEY" >/dev/null
  ok "orderer dans le canal"
}

peer_join() {
  local org=$1
  use_org "$org"
  if peer channel list 2>/dev/null | grep -qx "$CHANNEL"; then
    ok "peer0.$org deja dans le canal"
    return
  fi
  # quelques essais : le peer peut mettre un instant a etre pret
  for attempt in 1 2 3 4 5; do
    if peer channel join -b "$BLOCK" >/dev/null 2>&1; then
      ok "peer0.$org.fedtrace.com dans le canal"
      return
    fi
    sleep 2
  done
  fail "peer0.$org n'a pas pu rejoindre le canal (voir : docker logs peer0.$org.fedtrace.com)"
}

status() {
  info "Conteneurs"
  docker ps --filter "network=fedtrace_net" --format "table {{.Names}}\t{{.Status}}"
  info "Canal $CHANNEL vu par chaque peer"
  for org in "${ORGS[@]}"; do
    use_org "$org"
    local height
    height=$(peer channel getinfo -c "$CHANNEL" 2>/dev/null | sed -n 's/.*"height":\([0-9]*\).*/\1/p')
    if [ -n "$height" ]; then
      printf "  %-32s hauteur du registre = %s bloc(s)\n" "peer0.$org.fedtrace.com" "$height"
    else
      printf "  %-32s pas dans le canal\n" "peer0.$org.fedtrace.com"
    fi
  done
}

up() {
  check_tools
  prepare_peer_cli_config
  generate_artifacts
  start_nodes
  orderer_join
  sleep 2
  for org in "${ORGS[@]}"; do peer_join "$org"; done
  echo
  status
}

down() {
  info "Arret des noeuds et suppression des registres"
  docker compose down -v --remove-orphans || true
  # conteneurs et images des chaincodes de CE reseau uniquement
  docker ps -aq --filter "name=dev-peer0\..*\.fedtrace\.com" | xargs -r docker rm -f >/dev/null
  docker images -q --filter "reference=dev-peer0.*fedtrace.com*" | xargs -r docker rmi -f >/dev/null
  rm -rf "$ORG_DIR" "$ARTIFACTS"
  ok "reseau FedTrace arrete et nettoye"
}

case "${1:-}" in
  up)     up ;;
  down)   down ;;
  status) check_tools; prepare_peer_cli_config; status ;;
  *)      echo "Usage : ./network.sh up | status | down"; exit 1 ;;
esac    