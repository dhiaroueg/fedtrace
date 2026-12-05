#!/usr/bin/env bash
#
# FedTrace - reseau Hyperledger Fabric 2.5 NATIF (sans Docker) : 4 organisations (agregateur + 3 cliniques),
# 1 orderer Raft, canal "fedtrace", chaincode v2 servi en "chaincode-as-a-service", passerelle Node.
#
# C'est le meme reseau que fabric/network/ (memes organisations, memes ports, memes regles : endossement par la
# MAJORITE = 3 organisations sur 4), mais lance comme de simples processus : utile quand Docker n'est pas
# disponible (Linux, ou Ubuntu sous WSL2 sans Docker Desktop). Avec Docker, utiliser fabric/network/network.sh.
#
# Prerequis (Linux x86_64 / WSL2) :
#   - binaires Fabric 2.5 (cryptogen configtxgen osnadmin peer orderer) + dossiers config/ et builders/ :
#       curl -sSL https://github.com/hyperledger/fabric/releases/download/v2.5.16/hyperledger-fabric-linux-amd64-2.5.16.tar.gz | tar xz -C ~/fabric
#     puis :  export FABRIC_HOME=~/fabric
#   - Node.js >= 18, jq
#
# Usage :
#   ./fabric_native.sh up         certificats, bloc 0, orderer, 4 peers, canal                       (~20 s)
#   ./fabric_native.sh deploy     installe, approuve (4 orgs) et valide le chaincode v2                (~40 s)
#   ./fabric_native.sh gateway    lance la passerelle HTTP (port 8088)                                 (en arriere-plan)
#   ./fabric_native.sh status     processus, canal, chaincode
#   ./fabric_native.sh stop       arrete tous les processus (conserve les donnees)
#   ./fabric_native.sh start      REDEMARRE un reseau arrete (stop, redemarrage de la machine) : orderer, peers, serveurs
#                                 de chaincode, passerelle ; les registres sont conserves, rien n'est redeploye (~25 s)
#   ./fabric_native.sh peer-stop clinic3 | peer-start clinic3 | gateway-stop     simulent des pannes
#   ./fabric_native.sh down       arrete et EFFACE tout (certificats, registres)
#
# Ensuite :  python run_federation.py --ledger fabric --rounds 3        (ou  python run_scenarios.py --ledger fabric)
#
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
NET="$HERE/../network"
CC_DIR="$HERE/../chaincode"
GW_DIR="$HERE/../gateway"
RUN="${FEDTRACE_FABRIC_RUN:-$HERE/run}"
FABRIC_HOME="${FABRIC_HOME:-$HOME/fabric}"
export PATH="$FABRIC_HOME/bin:$PATH"

ORGS_DIR="$RUN/organizations"
ART="$RUN/artifacts"
DATA="$RUN/data"
LOGS="$RUN/logs"
PIDS="$RUN/pids"
CFG="$RUN/config"                 # core.yaml (peers + CLI)
TXCFG="$RUN/configtx"             # configtx.yaml adapte a "localhost"
CHANNEL=fedtrace
CC_NAME=fedtrace
BLOCK="$ART/$CHANNEL.block"
ORDERER_CA="$ORGS_DIR/ordererOrganizations/fedtrace.com/tlsca/tlsca.fedtrace.com-cert.pem"
ORDERER_TLS="$ORGS_DIR/ordererOrganizations/fedtrace.com/orderers/orderer.fedtrace.com/tls"

declare -A PEER_PORT=( [aggregator]=7051 [clinic1]=8051 [clinic2]=9051 [clinic3]=10051 )
declare -A OPS_PORT=( [aggregator]=9444 [clinic1]=9445 [clinic2]=9446 [clinic3]=9447 )
declare -A CC_PORT=( [aggregator]=9991 [clinic1]=9992 [clinic2]=9993 [clinic3]=9994 )
declare -A MSP_ID=( [aggregator]=AggregatorMSP [clinic1]=Clinic1MSP [clinic2]=Clinic2MSP [clinic3]=Clinic3MSP )
ORGS=(aggregator clinic1 clinic2 clinic3)

info() { echo "==> $*"; }
ok()   { echo "  OK $*"; }
fail() { echo "ERREUR $*" >&2; exit 1; }

check_tools() {
  for t in cryptogen configtxgen osnadmin peer orderer node jq; do
    command -v "$t" >/dev/null || fail "outil introuvable : $t (voir l'en-tete de ce script ; FABRIC_HOME=$FABRIC_HOME)"
  done
  [ -d "$FABRIC_HOME/builders/ccaas" ] || fail "builder ccaas introuvable : $FABRIC_HOME/builders/ccaas"
  [ -f "$FABRIC_HOME/config/core.yaml" ] || fail "core.yaml introuvable : $FABRIC_HOME/config/core.yaml"
}

start_bg() {   # start_bg <nom> <repertoire> <commande...>   (a appeler dans un sous-shell : l'environnement exporte est herite)
  local name=$1 dir=$2; shift 2
  mkdir -p "$LOGS" "$PIDS"
  cd "$dir"
  nohup "$@" >"$LOGS/$name.log" 2>&1 </dev/null &
  echo $! >"$PIDS/$name.pid"
}

wait_port() {  # wait_port <port> <nom> [secondes]
  local port=$1 name=$2 tries=${3:-60}
  for _ in $(seq 1 "$tries"); do
    (exec 3<>"/dev/tcp/127.0.0.1/$port") 2>/dev/null && return 0
    sleep 1
  done
  fail "$name ne repond pas sur le port $port (voir $LOGS/)"
}

use_org() {   # agir comme ADMIN d'une organisation
  local org=$1
  export FABRIC_CFG_PATH="$CFG"
  export CORE_PEER_TLS_ENABLED=true
  export CORE_PEER_LOCALMSPID="${MSP_ID[$org]}"
  export CORE_PEER_TLS_ROOTCERT_FILE="$ORGS_DIR/peerOrganizations/$org.fedtrace.com/tlsca/tlsca.$org.fedtrace.com-cert.pem"
  export CORE_PEER_MSPCONFIGPATH="$ORGS_DIR/peerOrganizations/$org.fedtrace.com/users/Admin@$org.fedtrace.com/msp"
  export CORE_PEER_ADDRESS="localhost:${PEER_PORT[$org]}"
}

# ------------------------------------------------------------------------------------------------ preparation
prepare() {
  check_tools
  mkdir -p "$RUN" "$ART" "$DATA" "$LOGS" "$PIDS" "$CFG" "$TXCFG"
  if [ ! -d "$ORGS_DIR" ]; then
    info "Certificats (cryptogen) : orderer + 4 organisations"
    cryptogen generate --config="$NET/crypto-config.yaml" --output="$ORGS_DIR" >/dev/null
  fi
  # configtx : memes organisations et regles que fabric/network, mais les noeuds sont joints sur "localhost"
  # (les certificats TLS sont valables pour localhost) -> aucun /etc/hosts a modifier
  if [ ! -f "$TXCFG/configtx.yaml" ]; then
    sed -e 's#^\(\s*- \)orderer\.fedtrace\.com:7050#\1localhost:7050#' \
        -e 's#^\(\s*- Host: \)orderer\.fedtrace\.com#\1localhost#' \
        -e 's#^\(\s*- Host: \)peer0\.[a-z0-9]*\.fedtrace\.com#\1localhost#' \
        "$NET/configtx.yaml" >"$TXCFG/configtx.yaml"
    ln -sfn "$ORGS_DIR" "$TXCFG/organizations"
  fi
  if [ ! -f "$BLOCK" ]; then
    info "Bloc 0 du canal $CHANNEL (configtxgen)"
    FABRIC_CFG_PATH="$TXCFG" configtxgen -profile FedTraceChannel -outputBlock "$BLOCK" -channelID "$CHANNEL" >/dev/null 2>&1
  fi
  # core.yaml : celui des binaires, avec le builder "chaincode-as-a-service" pointe vers notre installation
  if [ ! -f "$CFG/core.yaml" ]; then
    python3 - "$FABRIC_HOME/config/core.yaml" "$CFG/core.yaml" "$FABRIC_HOME/builders/ccaas" <<'PY'
import sys, yaml
src, dst, builder = sys.argv[1:4]
with open(src, encoding="utf-8") as f:
    cfg = yaml.safe_load(f)
cfg["chaincode"]["externalBuilders"] = [{"name": "ccaas_builder", "path": builder,
                                         "propagateEnvironment": ["CHAINCODE_AS_A_SERVICE_BUILDER_CONFIG"]}]
with open(dst, "w", encoding="utf-8") as f:
    yaml.safe_dump(cfg, f, sort_keys=False)
PY
  fi
  ok "certificats, bloc 0 et configuration prets ($RUN)"
}

# ------------------------------------------------------------------------------------------------ orderer
start_orderer() {
  if [ -f "$PIDS/orderer.pid" ] && kill -0 "$(cat "$PIDS/orderer.pid")" 2>/dev/null; then ok "orderer deja demarre"; return; fi
  info "Orderer (Raft, 1 noeud)"
  mkdir -p "$DATA/orderer"
  (
    export FABRIC_CFG_PATH="$FABRIC_HOME/config" FABRIC_LOGGING_SPEC=INFO
    export ORDERER_GENERAL_LISTENADDRESS=127.0.0.1 ORDERER_GENERAL_LISTENPORT=7050 ORDERER_GENERAL_LOCALMSPID=OrdererMSP
    export ORDERER_GENERAL_LOCALMSPDIR="$ORGS_DIR/ordererOrganizations/fedtrace.com/orderers/orderer.fedtrace.com/msp"
    export ORDERER_GENERAL_TLS_ENABLED=true ORDERER_GENERAL_TLS_PRIVATEKEY="$ORDERER_TLS/server.key"
    export ORDERER_GENERAL_TLS_CERTIFICATE="$ORDERER_TLS/server.crt" ORDERER_GENERAL_TLS_ROOTCAS="[$ORDERER_TLS/ca.crt]"
    export ORDERER_GENERAL_CLUSTER_CLIENTCERTIFICATE="$ORDERER_TLS/server.crt" ORDERER_GENERAL_CLUSTER_CLIENTPRIVATEKEY="$ORDERER_TLS/server.key"
    export ORDERER_GENERAL_CLUSTER_ROOTCAS="[$ORDERER_TLS/ca.crt]"
    export ORDERER_GENERAL_BOOTSTRAPMETHOD=none ORDERER_CHANNELPARTICIPATION_ENABLED=true
    export ORDERER_ADMIN_TLS_ENABLED=true ORDERER_ADMIN_TLS_CERTIFICATE="$ORDERER_TLS/server.crt" ORDERER_ADMIN_TLS_PRIVATEKEY="$ORDERER_TLS/server.key"
    export ORDERER_ADMIN_TLS_ROOTCAS="[$ORDERER_TLS/ca.crt]" ORDERER_ADMIN_TLS_CLIENTROOTCAS="[$ORDERER_TLS/ca.crt]"
    export ORDERER_ADMIN_LISTENADDRESS=127.0.0.1:7053 ORDERER_OPERATIONS_LISTENADDRESS=127.0.0.1:9443
    export ORDERER_FILELEDGER_LOCATION="$DATA/orderer/ledger" ORDERER_CONSENSUS_WALDIR="$DATA/orderer/etcdraft/wal"
    export ORDERER_CONSENSUS_SNAPDIR="$DATA/orderer/etcdraft/snapshot"
    start_bg orderer "$RUN" orderer
  )
  wait_port 7053 "orderer (administration)" 40
  ok "orderer demarre"
}

orderer_join() {
  local out
  out=$(osnadmin channel list -o localhost:7053 --ca-file "$ORDERER_CA" --client-cert "$ORDERER_TLS/server.crt" \
        --client-key "$ORDERER_TLS/server.key" 2>/dev/null || true)
  if echo "$out" | grep -q "\"$CHANNEL\""; then ok "orderer deja dans le canal"; return; fi
  osnadmin channel join --channelID "$CHANNEL" --config-block "$BLOCK" -o localhost:7053 --ca-file "$ORDERER_CA" \
    --client-cert "$ORDERER_TLS/server.crt" --client-key "$ORDERER_TLS/server.key" >/dev/null
  ok "orderer dans le canal $CHANNEL"
}

# ------------------------------------------------------------------------------------------------ peers
start_peer() {
  local org=$1 port=${PEER_PORT[$1]} base="$ORGS_DIR/peerOrganizations/$1.fedtrace.com/peers/peer0.$1.fedtrace.com"
  if [ -f "$PIDS/peer-$org.pid" ] && kill -0 "$(cat "$PIDS/peer-$org.pid")" 2>/dev/null; then ok "peer0.$org deja demarre"; return; fi
  mkdir -p "$DATA/peer0.$org"
  (
    export FABRIC_CFG_PATH="$CFG" FABRIC_LOGGING_SPEC=INFO
    export CORE_PEER_ID="peer0.$org.fedtrace.com" CORE_PEER_LOCALMSPID="${MSP_ID[$org]}" CORE_PEER_MSPCONFIGPATH="$base/msp"
    export CORE_PEER_ADDRESS="localhost:$port" CORE_PEER_LISTENADDRESS="127.0.0.1:$port"
    export CORE_PEER_CHAINCODELISTENADDRESS="127.0.0.1:$((port + 1))"
    export CORE_PEER_GOSSIP_BOOTSTRAP="localhost:$port" CORE_PEER_GOSSIP_EXTERNALENDPOINT="localhost:$port"
    export CORE_PEER_TLS_ENABLED=true CORE_PEER_TLS_CERT_FILE="$base/tls/server.crt" CORE_PEER_TLS_KEY_FILE="$base/tls/server.key"
    export CORE_PEER_TLS_ROOTCERT_FILE="$base/tls/ca.crt" CORE_PEER_FILESYSTEMPATH="$DATA/peer0.$org" CORE_LEDGER_SNAPSHOTS_ROOTDIR="$DATA/peer0.$org/snapshots"
    export CORE_OPERATIONS_LISTENADDRESS="127.0.0.1:${OPS_PORT[$org]}" CORE_METRICS_PROVIDER=disabled
    start_bg "peer-$org" "$RUN" peer node start
  )
  wait_port "$port" "peer0.$org" 40
}

peer_join() {
  local org=$1
  use_org "$org"
  if peer channel list 2>/dev/null | grep -qx "$CHANNEL"; then ok "peer0.$org deja dans le canal"; return; fi
  for _ in 1 2 3 4 5 6 7 8; do
    if peer channel join -b "$BLOCK" >/dev/null 2>&1; then ok "peer0.$org dans le canal $CHANNEL"; return; fi
    sleep 2
  done
  fail "peer0.$org n'a pas pu rejoindre le canal (voir $LOGS/peer-$org.log)"
}

up() {
  prepare
  start_orderer
  orderer_join
  for org in "${ORGS[@]}"; do start_peer "$org"; done
  sleep 2
  for org in "${ORGS[@]}"; do peer_join "$org"; done
  sleep 3
  status
}

# ------------------------------------------------------------------------------------------------ chaincode
package_ccaas() {   # package_ccaas <org> <label> -> chemin de l'archive
  local org=$1 label=$2 dir="$RUN/pkg/$1"
  rm -rf "$dir"; mkdir -p "$dir/code"
  printf '{"address":"127.0.0.1:%s","dial_timeout":"10s","tls_required":false}\n' "${CC_PORT[$org]}" >"$dir/code/connection.json"
  tar -C "$dir/code" -czf "$dir/code.tar.gz" connection.json
  printf '{"type":"ccaas","label":"%s"}\n' "$label" >"$dir/metadata.json"
  tar -C "$dir" -czf "$RUN/pkg/${label}_$org.tgz" metadata.json code.tar.gz
  echo "$RUN/pkg/${label}_$org.tgz"
}

deploy() {
  check_tools
  [ -f "$BLOCK" ] || fail "reseau non demarre : lancer ./fabric_native.sh up"
  [ -d "$CC_DIR/node_modules/fabric-shim" ] || { info "npm install du chaincode"; (cd "$CC_DIR" && npm install --omit=dev --no-audit --no-fund >/dev/null); }
  use_org aggregator
  local current seq label
  current=$(peer lifecycle chaincode querycommitted -C "$CHANNEL" -n "$CC_NAME" 2>/dev/null | sed -n 's/.*Sequence: \([0-9]*\).*/\1/p' || true)
  seq=$(( ${current:-0} + 1 )); label="${CC_NAME}_$seq"
  info "Chaincode $CC_NAME : sequence $seq (chaincode-as-a-service)"

  declare -A PKG_ID
  for org in "${ORGS[@]}"; do
    use_org "$org"
    local pkg; pkg=$(package_ccaas "$org" "$label")
    PKG_ID[$org]=$(peer lifecycle chaincode calculatepackageid "$pkg")
    peer lifecycle chaincode install "$pkg" >/dev/null 2>&1 || true
    peer lifecycle chaincode queryinstalled 2>/dev/null | grep -q "${PKG_ID[$org]}" || fail "installation sur peer0.$org (voir $LOGS/peer-$org.log)"
    ok "installe sur peer0.$org : ${PKG_ID[$org]}"
  done

  info "Demarrage des 4 serveurs de chaincode (un par peer)"
  for org in "${ORGS[@]}"; do
    [ -f "$PIDS/cc-$org.pid" ] && kill "$(cat "$PIDS/cc-$org.pid")" 2>/dev/null || true
    ( export CORE_CHAINCODE_ID_NAME="${PKG_ID[$org]}"
      start_bg "cc-$org" "$CC_DIR" node node_modules/.bin/fabric-chaincode-node server \
        --chaincode-address="127.0.0.1:${CC_PORT[$org]}" --chaincode-id="${PKG_ID[$org]}" )
    wait_port "${CC_PORT[$org]}" "chaincode $org" 30
  done

  info "Approbation par chaque organisation"
  for org in "${ORGS[@]}"; do
    use_org "$org"
    peer lifecycle chaincode approveformyorg -o localhost:7050 --ordererTLSHostnameOverride orderer.fedtrace.com --tls --cafile "$ORDERER_CA" \
      --channelID "$CHANNEL" --name "$CC_NAME" --version "$seq" --package-id "${PKG_ID[$org]}" --sequence "$seq" >/dev/null 2>&1 \
      || fail "approbation par ${MSP_ID[$org]}"
    ok "approuve par ${MSP_ID[$org]}"
  done
  use_org aggregator
  peer lifecycle chaincode checkcommitreadiness --channelID "$CHANNEL" --name "$CC_NAME" --version "$seq" --sequence "$seq" --output json \
    | jq -r '.approvals | to_entries[] | "   \(.key) : \(.value)"'

  info "Validation (commit) sur le canal : la majorite (3 sur 4) doit avoir approuve"
  local args=()
  for org in "${ORGS[@]}"; do
    args+=(--peerAddresses "localhost:${PEER_PORT[$org]}" --tlsRootCertFiles "$ORGS_DIR/peerOrganizations/$org.fedtrace.com/tlsca/tlsca.$org.fedtrace.com-cert.pem")
  done
  peer lifecycle chaincode commit -o localhost:7050 --ordererTLSHostnameOverride orderer.fedtrace.com --tls --cafile "$ORDERER_CA" \
    --channelID "$CHANNEL" --name "$CC_NAME" --version "$seq" --sequence "$seq" "${args[@]}" >/dev/null 2>&1 || fail "validation du chaincode"
  sleep 2
  peer lifecycle chaincode querycommitted -C "$CHANNEL" -n "$CC_NAME"
  info "Test : WhoAmI en tant que clinic1 (lecture)"
  export CORE_PEER_MSPCONFIGPATH="$ORGS_DIR/peerOrganizations/clinic1.fedtrace.com/users/User1@clinic1.fedtrace.com/msp"
  export CORE_PEER_LOCALMSPID=Clinic1MSP CORE_PEER_ADDRESS="localhost:${PEER_PORT[clinic1]}"
  export CORE_PEER_TLS_ROOTCERT_FILE="$ORGS_DIR/peerOrganizations/clinic1.fedtrace.com/tlsca/tlsca.clinic1.fedtrace.com-cert.pem"
  peer chaincode query -C "$CHANNEL" -n "$CC_NAME" -c '{"function":"WhoAmI","Args":[]}'
  echo
}

cc_start() {   # redemarre les serveurs de chaincode d'un reseau DEJA deploye (sans nouvelle sequence)
  check_tools
  use_org aggregator
  local current label
  current=$(peer lifecycle chaincode querycommitted -C "$CHANNEL" -n "$CC_NAME" 2>/dev/null | sed -n 's/.*Sequence: \([0-9]*\).*/\1/p' || true)
  [ -n "$current" ] || fail "chaincode non deploye : lancer ./fabric_native.sh deploy"
  label="${CC_NAME}_$current"
  info "Serveurs de chaincode ($label) : redemarrage"
  for org in "${ORGS[@]}"; do
    if [ -f "$PIDS/cc-$org.pid" ] && kill -0 "$(cat "$PIDS/cc-$org.pid")" 2>/dev/null; then ok "chaincode $org deja demarre"; continue; fi
    use_org "$org"
    local id
    id=$(peer lifecycle chaincode queryinstalled 2>/dev/null | sed -n "s/^Package ID: \(${label}:[0-9a-f]*\), Label: ${label}\$/\1/p" | head -1)
    [ -n "$id" ] || fail "paquet $label introuvable sur peer0.$org : lancer ./fabric_native.sh deploy"
    ( export CORE_CHAINCODE_ID_NAME="$id"
      start_bg "cc-$org" "$CC_DIR" node node_modules/.bin/fabric-chaincode-node server \
        --chaincode-address="127.0.0.1:${CC_PORT[$org]}" --chaincode-id="$id" )
    wait_port "${CC_PORT[$org]}" "chaincode $org" 30
    ok "chaincode $org demarre"
  done
}

gateway() {
  check_tools
  [ -d "$GW_DIR/node_modules/@hyperledger" ] || { info "npm install de la passerelle"; (cd "$GW_DIR" && npm install --omit=dev --no-audit --no-fund >/dev/null); }
  if [ -f "$PIDS/gateway.pid" ] && kill -0 "$(cat "$PIDS/gateway.pid")" 2>/dev/null; then ok "passerelle deja demarree"; return; fi
  ( export FEDTRACE_ORGS="$ORGS_DIR" FEDTRACE_CHANNEL="$CHANNEL" FEDTRACE_CHAINCODE="$CC_NAME"
    start_bg gateway "$GW_DIR" node server.js )
  wait_port "${FEDTRACE_GATEWAY_PORT:-8088}" "passerelle" 20
  ok "passerelle : http://127.0.0.1:${FEDTRACE_GATEWAY_PORT:-8088}  (journal : $LOGS/gateway.log)"
}

status() {
  info "Processus"
  for f in "$PIDS"/*.pid; do
    [ -e "$f" ] || { echo "  (aucun)"; break; }
    local n; n=$(basename "$f" .pid)
    if kill -0 "$(cat "$f")" 2>/dev/null; then printf "  %-18s en service (pid %s)\n" "$n" "$(cat "$f")"; else printf "  %-18s ARRETE\n" "$n"; fi
  done
  info "Canal $CHANNEL vu par chaque peer"
  for org in "${ORGS[@]}"; do
    use_org "$org"
    local h; h=$(peer channel getinfo -c "$CHANNEL" 2>/dev/null | sed -n 's/.*"height":\([0-9]*\).*/\1/p')
    if [ -n "$h" ]; then printf "  %-32s hauteur du registre = %s bloc(s)\n" "peer0.$org.fedtrace.com" "$h"; else printf "  %-32s pas dans le canal\n" "peer0.$org.fedtrace.com"; fi
  done
}

stop_one() {   # stop_one <nom du pid>
  local f="$PIDS/$1.pid"
  if [ -f "$f" ]; then kill "$(cat "$f")" 2>/dev/null || true; rm -f "$f"; fi
}

peer_stop()  { stop_one "peer-$1"; sleep 1; ok "peer0.$1 arrete (les 3 autres continuent : l'endossement exige 3 organisations sur 4)"; }
peer_start() { start_peer "$1"; ok "peer0.$1 redemarre (il rattrape les blocs manquants)"; }

stop_all() {
  info "Arret des processus"
  for f in "$PIDS"/*.pid; do
    [ -e "$f" ] || continue
    kill "$(cat "$f")" 2>/dev/null || true
    rm -f "$f"
  done
  sleep 1
  ok "tout est arrete"
}

case "${1:-}" in
  up)      up ;;
  deploy)  deploy ;;
  gateway) gateway ;;
  cc-start) cc_start ;;
  start)   up; cc_start; gateway ;;
  status)  check_tools; status ;;
  stop)    stop_all ;;
  gateway-stop) stop_one gateway; sleep 1; ok "passerelle arretee" ;;
  peer-stop)  peer_stop "${2:?organisation : aggregator | clinic1 | clinic2 | clinic3}" ;;
  peer-start) peer_start "${2:?organisation : aggregator | clinic1 | clinic2 | clinic3}" ;;
  down)    stop_all; rm -rf "$RUN"; ok "reseau efface" ;;
  *)       sed -n '2,26p' "$0"; exit 1 ;;
esac
