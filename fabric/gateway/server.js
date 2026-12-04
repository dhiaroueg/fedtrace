'use strict';

/*
 * FedTrace - passerelle HTTP vers Hyperledger Fabric.
 *
 *   Python (anchoring/fabric_backend.py)  --HTTP/JSON-->  cette passerelle  --gRPC/TLS-->  peer  --> endossement, orderer
 *
 * Pourquoi une passerelle ? Les acteurs du projet sont en Python ; le SDK officiel et maintenu de Fabric 2.4+
 * (`@hyperledger/fabric-gateway`) est en Node.js. La passerelle est un TRADUCTEUR sans logique metier :
 * les regles sont dans le chaincode. Elle agit avec l'identite (certificat X.509) de l'acteur demande :
 * chaque transaction est signee par le certificat de SON organisation, jamais par celui de la passerelle.
 *
 *   POST /submit    {msp, fn, args:[texte]}   transaction : endossement par la majorite, ordre, validation, bloc
 *   POST /evaluate  {msp, fn, args:[texte]}   lecture (un seul peer, rien n'est ecrit)
 *   GET  /health                              etat et identites disponibles
 *
 * Reponses :
 *   200 {ok:true, value:"<json du contrat>", txId, blockNumber, ms}
 *   409 {ok:false, error:{code:"E_...", message}}       refus du contrat (definitif ou reessayable)
 *   503 {ok:false, error:{code:"UNAVAILABLE"|"TX_INVALID", message}}   reseau injoignable ou conflit transitoire
 *
 * Variables : FEDTRACE_ORGS (dossier organizations), FEDTRACE_CHANNEL, FEDTRACE_CHAINCODE,
 *             FEDTRACE_GATEWAY_PORT (8088), FEDTRACE_GATEWAY_HOST (127.0.0.1), FEDTRACE_PEER_HOST (localhost)
 */

const http = require('node:http');
const fs = require('node:fs');
const path = require('node:path');
const crypto = require('node:crypto');
const grpc = require('@grpc/grpc-js');
const { connect, signers } = require('@hyperledger/fabric-gateway');
const { DEFAULT_ORGS, orgFor, entryOrder, identityPaths, classifyError, tryEntries, validateRequest } = require('./lib');

const CONFIG = {
    orgDir: process.env.FEDTRACE_ORGS || path.join(__dirname, '..', 'network', 'organizations'),
    channel: process.env.FEDTRACE_CHANNEL || 'fedtrace',
    chaincode: process.env.FEDTRACE_CHAINCODE || 'fedtrace',
    port: Number(process.env.FEDTRACE_GATEWAY_PORT || 8088),
    host: process.env.FEDTRACE_GATEWAY_HOST || '127.0.0.1',
    peerHost: process.env.FEDTRACE_PEER_HOST || 'localhost',
    orgs: process.env.FEDTRACE_ORGS_JSON ? JSON.parse(process.env.FEDTRACE_ORGS_JSON) : DEFAULT_ORGS,
    // apres un repli sur un autre pair, retour vers le pair d'origine au bout de ce delai (ms)
    returnToOwnMs: Number(process.env.FEDTRACE_RETURN_TO_OWN_MS || 30000),
};

const sessions = new Map();           // msp -> {gateway, client, contract, org, entry}
const entryState = new Map();         // msp -> {index, since} : pair d'entree courant (0 = son propre pair)

function firstFile(dir) {
    const files = fs.readdirSync(dir).filter((f) => !f.startsWith('.'));
    if (files.length === 0) throw new Error(`aucun fichier dans ${dir}`);
    return path.join(dir, files[0]);
}

/** Ouvre une session pour l'identite `org`, relayee par le pair `entry` (le sien ou, en repli, celui d'une autre organisation). */
function openSession(org, entry) {
    const who = identityPaths(CONFIG.orgDir, org);          // certificat et cle de l'identite qui SIGNE
    const peer = identityPaths(CONFIG.orgDir, entry);       // certificat TLS et adresse du pair qui RELAIE
    const tlsRoot = fs.readFileSync(peer.tlsCa);
    const client = new grpc.Client(`${CONFIG.peerHost}:${entry.peerPort}`, grpc.credentials.createSsl(tlsRoot), {
        'grpc.ssl_target_name_override': peer.hostname,
        'grpc.keepalive_time_ms': 30000,
    });
    const identity = { mspId: org.msp, credentials: fs.readFileSync(firstFile(who.certDir)) };
    const signer = signers.newPrivateKeySigner(crypto.createPrivateKey(fs.readFileSync(firstFile(who.keyDir))));
    const gateway = connect({
        client, identity, signer,
        evaluateOptions: () => ({ deadline: Date.now() + 10000 }),
        endorseOptions: () => ({ deadline: Date.now() + 20000 }),
        submitOptions: () => ({ deadline: Date.now() + 20000 }),
        commitStatusOptions: () => ({ deadline: Date.now() + 60000 }),
    });
    const contract = gateway.getNetwork(CONFIG.channel).getContract(CONFIG.chaincode);
    return { gateway, client, contract, org, entry };
}

function dropSession(msp, only) {
    const s = sessions.get(msp);
    if (s && (!only || s === only)) {                       // `only` : ne ferme pas la session neuve d'une autre requete
        try { s.gateway.close(); s.client.close(); } catch (e) { /* deja ferme */ }
        sessions.delete(msp);
    }
}

function sessionAt(org, entry) {
    const s = sessions.get(org.msp);
    if (s && s.entry.msp === entry.msp) return s;
    dropSession(org.msp);
    const opened = openSession(org, entry);
    sessions.set(org.msp, opened);
    return opened;
}

/**
 * Execute `run(session)` pour l'identite `msp`. Si le pair d'entree est injoignable, la requete est rejouee sur le pair
 * suivant (le sien, puis l'agregateur, puis les autres cliniques) : la panne d'UN pair ne coupe donc pas une clinique du
 * reseau. Un refus du contrat ou de l'endossement est remonte tel quel. Au bout de `returnToOwnMs`, on retente son pair.
 */
async function viaEntries(msp, op, run) {
    const org = orgFor(msp, CONFIG.orgs, op);
    const entries = entryOrder(org.msp, CONFIG.orgs);
    let state = entryState.get(org.msp) || { index: 0, since: Date.now() };
    if (state.index !== 0 && Date.now() - state.since > CONFIG.returnToOwnMs) {
        state = { index: 0, since: Date.now() };
        entryState.delete(org.msp);
    }
    const { value, index } = await tryEntries(entries, state.index, async (entry) => {
        const s = sessionAt(org, entry);
        try {
            return await run(s);
        } catch (err) {
            if (classifyError(err).code === 'UNAVAILABLE') dropSession(org.msp, s);
            throw err;
        }
    });
    if (index !== state.index) state = { index, since: Date.now() };
    if (state.index === 0) entryState.delete(org.msp); else entryState.set(org.msp, state);
    return value;
}

const decoder = new TextDecoder();

async function submit({ msp, fn, args }) {
    const started = Date.now();
    // 1. endossement : seule etape rejouable sur un autre pair (rien n'est encore parti vers l'orderer)
    const { transaction, session: s } = await viaEntries(msp, 'submit', async (session) => ({
        transaction: await session.contract.newProposal(fn, { arguments: args }).endorse(),   // majorite, decouverte de service
        session,
    }));
    const text = decoder.decode(transaction.getResult());
    let parsed = null;
    try { parsed = JSON.parse(text); } catch (e) { /* reponse non JSON */ }
    if (parsed && parsed.idempotent === true) {
        // deja ancre a l'identique : l'ensemble d'ecritures est vide, inutile d'ajouter un bloc
        return { value: text, txId: transaction.getTransactionId(), blockNumber: null, ms: Date.now() - started };
    }
    // 2. envoi a l'orderer et attente de la validation. Un echec ici n'est PAS rejoue sur un autre pair : la transaction a
    //    peut-etre ete ordonnee. On renvoie 503 ; l'agent Python rejouera et le contrat (idempotent) absorbe un doublon.
    try {
        const commit = await transaction.submit();
        const status = await commit.getStatus();
        if (!status.successful) {
            throw Object.assign(new Error(`transaction invalidee a la validation (code ${status.code})`), { code: 'TX_INVALID' });
        }
        return { value: text, txId: status.transactionId, blockNumber: Number(status.blockNumber), ms: Date.now() - started };
    } catch (err) {
        if (classifyError(err).code === 'UNAVAILABLE') dropSession(s.org.msp, s);
        throw err;
    }
}

async function evaluate({ msp, fn, args }) {
    const started = Date.now();
    const bytes = await viaEntries(msp, 'evaluate', (session) => session.contract.evaluateTransaction(fn, ...args));
    return { value: decoder.decode(bytes), txId: null, blockNumber: null, ms: Date.now() - started };
}

function readBody(req) {
    return new Promise((resolve, reject) => {
        const chunks = [];
        let size = 0;
        req.on('data', (c) => {
            size += c.length;
            if (size > 2_000_000) { reject(Object.assign(new Error('corps trop grand'), { status: 413 })); req.destroy(); return; }
            chunks.push(c);
        });
        req.on('end', () => {
            try { resolve(JSON.parse(Buffer.concat(chunks).toString('utf8') || '{}')); }
            catch (e) { reject(Object.assign(new Error('JSON invalide'), { status: 400 })); }
        });
        req.on('error', reject);
    });
}

function send(res, status, body) {
    const text = JSON.stringify(body);
    res.writeHead(status, { 'Content-Type': 'application/json; charset=utf-8', 'Content-Length': Buffer.byteLength(text) });
    res.end(text);
}

const server = http.createServer(async (req, res) => {
    try {
        if (req.method === 'GET' && req.url === '/health') {
            // entries : pair par lequel chaque identite est joignable en ce moment (son propre pair, sauf en cas de repli)
            const entries = {};
            for (const [m, s] of sessions) entries[m] = s.entry.dir;
            return send(res, 200, { ok: true, channel: CONFIG.channel, chaincode: CONFIG.chaincode,
                identities: Object.keys(CONFIG.orgs), open: [...sessions.keys()], entries });
        }
        if (req.method === 'POST' && (req.url === '/submit' || req.url === '/evaluate')) {
            const request = validateRequest(await readBody(req));
            const result = req.url === '/submit' ? await submit(request) : await evaluate(request);
            return send(res, 200, { ok: true, ...result });
        }
        return send(res, 404, { ok: false, error: { code: 'NOT_FOUND', message: 'POST /submit, POST /evaluate ou GET /health' } });
    } catch (err) {
        if (err && err.status && err.status < 500 && !err.code) {
            return send(res, err.status, { ok: false, error: { code: 'BAD_REQUEST', message: err.message } });
        }
        const c = classifyError(err);
        return send(res, c.status, { ok: false, error: { code: c.code, message: c.message } });
    }
});

if (require.main === module) {
    server.listen(CONFIG.port, CONFIG.host, () => {
        console.log(`FedTrace gateway : http://${CONFIG.host}:${CONFIG.port}  (canal ${CONFIG.channel}, chaincode ${CONFIG.chaincode})`);
    });
    for (const sig of ['SIGINT', 'SIGTERM']) {
        process.on(sig, () => { for (const m of [...sessions.keys()]) dropSession(m); server.close(() => process.exit(0)); });
    }
}

module.exports = { server, CONFIG };
