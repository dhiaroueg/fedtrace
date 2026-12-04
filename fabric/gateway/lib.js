'use strict';

/*
 * Briques pures de la passerelle (testables sans reseau) :
 *   - table des organisations (identite MSP -> dossier de certificats, port du peer) ;
 *   - ordre des pairs d'ENTREE d'une identite (son pair, puis celui de l'agregateur, puis les autres) ;
 *   - traduction d'une erreur Fabric en reponse HTTP structuree ;
 *   - essai pair par pair en cas d'indisponibilite ;
 *   - validation d'une requete.
 */

const path = require('node:path');

// MSP -> dossier de l'organisation dans crypto-config + port du peer (memes valeurs que fabric/network/*.sh)
const DEFAULT_ORGS = {
    AggregatorMSP: { dir: 'aggregator', peerPort: 7051 },
    Clinic1MSP: { dir: 'clinic1', peerPort: 8051 },
    Clinic2MSP: { dir: 'clinic2', peerPort: 9051 },
    Clinic3MSP: { dir: 'clinic3', peerPort: 10051 },
};

// Un auditeur n'est pas une organisation du consortium : ses LECTURES passent par l'identite de l'agregateur.
const READ_ALIASES = { AuditorMSP: 'AggregatorMSP' };

function orgFor(msp, orgs = DEFAULT_ORGS, op = 'submit') {
    const wanted = op === 'evaluate' && READ_ALIASES[msp] ? READ_ALIASES[msp] : msp;
    const org = orgs[wanted];
    if (!org) {
        const e = new Error(`identite inconnue : ${msp}`);
        e.code = 'E_UNAUTHORIZED';
        throw e;
    }
    return { msp: wanted, ...org };
}

/**
 * Pairs par lesquels une identite peut joindre le reseau, dans l'ordre d'essai.
 *
 * Une identite signe ELLE-MEME ses propositions (certificat de son organisation) : le pair d'entree ne fait que relayer
 * vers l'endossement et l'orderer. Si le pair d'une clinique tombe, la clinique reste donc joignable par un autre pair
 * du consortium, sans rien changer a ce qui est signe ni a l'identite lue par le contrat.
 * Ordre : son propre pair, puis celui de l'agregateur, puis les autres cliniques.
 */
function entryOrder(msp, orgs = DEFAULT_ORGS) {
    const all = Object.entries(orgs).map(([m, o]) => ({ msp: m, ...o }));
    const own = all.filter((o) => o.msp === msp);
    const aggregator = all.filter((o) => o.msp === 'AggregatorMSP' && o.msp !== msp);
    const others = all.filter((o) => o.msp !== msp && o.msp !== 'AggregatorMSP');
    return [...own, ...aggregator, ...others];
}

function identityPaths(orgDir, org, user = 'User1') {
    const domain = `${org.dir}.fedtrace.com`;
    const base = path.join(orgDir, 'peerOrganizations', domain);
    return {
        certDir: path.join(base, 'users', `${user}@${domain}`, 'msp', 'signcerts'),
        keyDir: path.join(base, 'users', `${user}@${domain}`, 'msp', 'keystore'),
        tlsCa: path.join(base, 'peers', `peer0.${domain}`, 'tls', 'ca.crt'),
        hostname: `peer0.${domain}`,
    };
}

const CODE_RE = /(E_[A-Z_]+):\s*([^\n]*)/;

/**
 * Erreur Fabric -> { status, code, message }.
 *   - erreur du CONTRAT (E_...)           -> 409, code du contrat (definitif ou reessayable, voir anchoring/errors.py)
 *   - pair injoignable / delai depasse    -> 503 UNAVAILABLE (le client garde la demande et la rejouera)
 *   - transaction invalidee a la validation (conflit de lecture MVCC...) -> 503 TX_INVALID (transitoire : on rejoue)
 *   - autre                               -> 500 INTERNAL
 */
function classifyError(err) {
    const texts = [];
    if (err && err.message) texts.push(String(err.message));
    if (err && Array.isArray(err.details)) {
        for (const d of err.details) {
            if (d && d.message) texts.push(String(d.message));
        }
    }
    if (err && err.cause && err.cause.message) texts.push(String(err.cause.message));
    for (const t of texts) {
        const m = CODE_RE.exec(t);
        if (m) {
            return { status: 409, code: m[1], message: m[2].trim() };
        }
    }
    if (err && err.code === 'TX_INVALID') {
        return { status: 503, code: 'TX_INVALID', message: err.message };
    }
    if (err && err.code === 'E_UNAUTHORIZED') {
        return { status: 403, code: 'E_UNAUTHORIZED', message: err.message };
    }
    const grpcCode = err && (err.code ?? (err.cause && err.cause.code));
    const joined = texts.join(' | ');
    // grpc : 14 = UNAVAILABLE, 4 = DEADLINE_EXCEEDED
    if (grpcCode === 14 || grpcCode === 4 || /UNAVAILABLE|DEADLINE_EXCEEDED|ECONNREFUSED|connect ECONN|No connection established/i.test(joined)) {
        return { status: 503, code: 'UNAVAILABLE', message: joined.slice(0, 300) };
    }
    return { status: 500, code: 'INTERNAL', message: joined.slice(0, 300) || 'erreur inconnue' };
}

/**
 * Execute `attempt(entree, indice)` sur les pairs d'entree, a partir de `start`, et passe au suivant SEULEMENT si l'echec
 * est une indisponibilite du reseau (pair arrete, delai depasse). Une erreur du contrat, un refus ou une erreur
 * inconnue sont remontes tels quels : changer de pair n'y changerait rien.
 * Retourne { value, index } (index = pair qui a repondu) ; leve la derniere erreur si aucun pair ne repond.
 */
async function tryEntries(entries, start, attempt) {
    let last;
    for (let k = 0; k < entries.length; k++) {
        const index = (start + k) % entries.length;
        try {
            return { value: await attempt(entries[index], index), index };
        } catch (err) {
            if (classifyError(err).code !== 'UNAVAILABLE') throw err;
            last = err;
        }
    }
    throw last;
}

function validateRequest(body) {
    if (!body || typeof body !== 'object') throw Object.assign(new Error('corps JSON attendu'), { status: 400 });
    const { msp, fn, args } = body;
    if (typeof msp !== 'string' || !/^[A-Za-z0-9]{1,40}$/.test(msp)) throw Object.assign(new Error('msp invalide'), { status: 400 });
    if (typeof fn !== 'string' || !/^[A-Za-z]{1,40}$/.test(fn)) throw Object.assign(new Error('fn invalide'), { status: 400 });
    if (!Array.isArray(args) || args.length > 20 || args.some((a) => typeof a !== 'string' || a.length > 100000)) {
        throw Object.assign(new Error('args : liste de textes attendue'), { status: 400 });
    }
    return { msp, fn, args };
}

module.exports = { DEFAULT_ORGS, READ_ALIASES, orgFor, entryOrder, identityPaths, classifyError, tryEntries, validateRequest };
