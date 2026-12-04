'use strict';

/*
 * FedTrace - chaincode (contrat intelligent) - VERSION 2
 *
 * Miroir EXACT du contrat Python (anchoring/contract.py) : memes fonctions, memes cles, memes
 * regles, memes codes d'erreur, dans le meme ordre de verification. Des "vecteurs de conformite"
 * (tests/vectors/contract_vectors.json) sont rejoues par pytest ET par `node --test` : si les deux
 * moteurs donnent les memes reponses et le meme etat final, ils ont le meme comportement.
 *
 * Cles du registre :
 *   CLINICKEY:<clinique>                cle publique de signature d'une clinique
 *   CONTRIB:<fed>:<round>:<clinique>    contribution (empreinte + signature) ; round sur 6 chiffres
 *   ROUND:<fed>:<round>                 enregistrement d'un round
 *   MODEL:<fed>:<empreinte>             index : quel round a produit ce modele, certifie ou revoque
 *   DECISION:<identifiant>              decision diagnostique
 *
 * On n'ecrit JAMAIS de donnee patient ni de poids : seulement des empreintes et des metadonnees.
 * Tout champ hors schema est REFUSE : impossible de glisser une donnee dans une transaction.
 *
 * Fabric : GetState ne voit PAS les ecritures de la transaction en cours ; le contrat n'en depend jamais.
 */

const crypto = require('crypto');
const { Contract } = require('fabric-contract-api');

// ------------------------------------------------------------------ constantes
const AGGREGATOR_MSP = 'AggregatorMSP';
const CLINIC_MSP_RE = /^Clinic([0-9]{1,3})MSP$/;
const HASH_RE = /^[0-9a-f]{64}$/;
const PUBKEY_RE = /^[0-9a-f]{88}$/;
const SPKI_PREFIX_HEX = '302a300506032b6570032100';
const SIG_RE = /^[0-9a-f]{128}$/;
const FED_RE = /^[A-Za-z0-9_.-]{1,40}$/;
const CLINIC_RE = /^clinic_[0-9]{1,3}$/;
const DECISION_RE = /^DEC-[0-9a-f]{16}$/;
const PSEUDONYM_RE = /^CASE-[0-9a-f]{16}$/;
const STRATEGY_RE = /^[a-z0-9_.-]{1,40}$/;
const PRIVACY_RE = /^[A-Za-z0-9 _.:=,+/-]{1,120}$/;
const TEXT_RE = /^[\x20-\x7e]{1,300}$/;
const METRIC_KEY_RE = /^[A-Za-z][A-Za-z0-9_]{0,30}$/;
const METRIC_STR_RE = /^[A-Za-z0-9 _.:=,+/-]{1,40}$/;
const INT_RE = /^(0|[1-9][0-9]{0,9})$/;
const PROB_RE = /^(0|1|0\.[0-9]{1,9}|1\.0{1,9})$/;

const MAX_ROUND = 999999;
const MAX_CLINICS = 200;
const HISTORY_PREFIXES = ['CLINICKEY:', 'CONTRIB:', 'ROUND:', 'MODEL:', 'DECISION:'];
const ROUND_FIELDS = ['round', 'recordHash', 'modelHash', 'parentRound', 'parentModelHash', 'scalerHash',
    'strategy', 'accepted', 'rejected', 'contributions', 'metrics'];

const CONTRIB_FIELDS = ['federationId', 'round', 'clinicId', 'contributionHash', 'nSamples', 'privacy',
    'baseModelHash', 'signature'];
const ROUND_CONTENT_FIELDS = ['federationId', 'round', 'recordHash', 'modelHash', 'parentRound',
    'parentModelHash', 'scalerHash', 'strategy', 'accepted', 'rejected', 'contributions', 'metrics'];
const DECISION_CONTENT_FIELDS = ['federationId', 'decisionId', 'clinicId', 'casePseudonym', 'modelHash',
    'explanationHash', 'predictedClass', 'probability'];

// ------------------------------------------------------------------ erreurs
// Message d'erreur = "<CODE>: texte". Le client (passerelle) en tire le code.
function fail(code, message) {
    return new Error(`${code}: ${message}`);
}
const bad = (message) => fail('E_BAD_ARGUMENT', message);

// ------------------------------------------------------------------ JSON canonique (cles triees, sans espace)
function stable(value) {
    return JSON.stringify(sortKeys(value));
}
function sortKeys(value) {
    if (Array.isArray(value)) {
        return value.map(sortKeys);
    }
    if (value !== null && typeof value === 'object') {
        const out = {};
        for (const k of Object.keys(value).sort()) {
            out[k] = sortKeys(value[k]);
        }
        return out;
    }
    return value;
}
function parseJson(text, name) {
    try {
        return JSON.parse(text);
    } catch (e) {
        throw bad(`${name} : JSON invalide`);
    }
}
function sameContent(a, b, fields) {
    const pick = (o) => {
        const out = {};
        for (const f of fields) {
            out[f] = o[f] === undefined ? null : o[f];
        }
        return stable(out);
    };
    return pick(a) === pick(b);
}

// ------------------------------------------------------------------ cles
const pad = (n) => String(n).padStart(6, '0');
const kClinicKey = (clinic) => `CLINICKEY:${clinic}`;
const kContrib = (fed, r, clinic) => `CONTRIB:${fed}:${pad(r)}:${clinic}`;
const kContribPrefix = (fed, r) => `CONTRIB:${fed}:${pad(r)}:`;
const kRound = (fed, r) => `ROUND:${fed}:${pad(r)}`;
const kRoundPrefix = (fed) => `ROUND:${fed}:`;
const kModel = (fed, h) => `MODEL:${fed}:${h}`;
const kDecision = (id) => `DECISION:${id}`;
const rangeEnd = (prefix) => `${prefix}~`;

// ------------------------------------------------------------------ validations
function checkHash(value, name) {
    const h = String(value === undefined || value === null ? '' : value).trim().toLowerCase();
    if (!HASH_RE.test(h)) {
        throw bad(`${name} : empreinte SHA-256 (64 caracteres hexadecimaux) attendue`);
    }
    return h;
}
function checkInt(value, name, minimum, maximum = MAX_ROUND) {
    const s = typeof value === 'string' ? value : String(value);
    if (!INT_RE.test(s)) {
        throw bad(`${name} : entier attendu`);
    }
    const n = Number(s);
    if (n < minimum || n > maximum) {
        throw bad(`${name} : entier entre ${minimum} et ${maximum} attendu`);
    }
    return n;
}
function checkFederation(value) {
    const s = String(value === undefined || value === null ? '' : value);
    if (!FED_RE.test(s)) {
        throw bad('federationId : 1 a 40 caracteres A-Z a-z 0-9 _ . -');
    }
    return s;
}
function checkClinicId(value, name) {
    const s = String(value === undefined || value === null ? '' : value);
    if (!CLINIC_RE.test(s)) {
        throw bad(`${name} : identifiant de clinique attendu (clinic_N)`);
    }
    return s;
}
const isInt = (v) => typeof v === 'number' && Number.isInteger(v);
const isNumber = (v) => typeof v === 'number' && Number.isFinite(v);
const isPlainObject = (v) => v !== null && typeof v === 'object' && !Array.isArray(v);

// ------------------------------------------------------------------ acces au registre
async function readJSON(ctx, key) {
    const data = await ctx.stub.getState(key);
    if (!data || data.length === 0) {
        return null;
    }
    return JSON.parse(Buffer.from(data).toString('utf8'));
}
async function writeJSON(ctx, key, obj) {
    await ctx.stub.putState(key, Buffer.from(stable(obj)));
}
async function readRange(ctx, start, end) {
    const out = [];
    const iterator = await ctx.stub.getStateByRange(start, end);
    try {
        for (;;) {
            const res = await iterator.next();
            if (res.value && res.value.value && res.value.value.length > 0) {
                out.push([res.value.key, Buffer.from(res.value.value).toString('utf8')]);
            }
            if (res.done) {
                break;
            }
        }
    } finally {
        await iterator.close();
    }
    return out;
}

// Horodatage de la TRANSACTION (identique sur tous les peers). Jamais Date.now().
function tsToIso(ts) {
    const seconds = typeof ts.seconds === 'number' ? ts.seconds
        : (typeof ts.seconds.toNumber === 'function' ? ts.seconds.toNumber() : Number(ts.seconds.low));
    return new Date(seconds * 1000 + Math.floor((ts.nanos || 0) / 1e6)).toISOString();
}
const txMeta = (ctx) => ({ txId: ctx.stub.getTxID(), timestamp: tsToIso(ctx.stub.getTxTimestamp()) });

// ------------------------------------------------------------------ identites
// Le badge (MSP) vient du certificat X.509 de l'appelant, pas d'un argument :
// une clinique ne peut pas se faire passer pour une autre.
function callerOf(ctx) {
    const msp = ctx.clientIdentity.getMSPID();
    if (msp === AGGREGATOR_MSP) {
        return { msp, role: 'aggregator', clinicId: null };
    }
    const m = CLINIC_MSP_RE.exec(msp);
    if (m) {
        return { msp, role: 'clinic', clinicId: `clinic_${parseInt(m[1], 10)}` };
    }
    return { msp, role: 'unknown', clinicId: null };
}
function requireClinic(ctx) {
    const who = callerOf(ctx);
    if (who.role !== 'clinic') {
        throw fail('E_UNAUTHORIZED', `seule une clinique peut faire cela (identite de l'appelant : ${who.msp})`);
    }
    return who;
}
function requireAggregator(ctx) {
    const who = callerOf(ctx);
    if (who.role !== 'aggregator') {
        throw fail('E_UNAUTHORIZED', `seul l'agregateur peut faire cela (identite de l'appelant : ${who.msp})`);
    }
    return who;
}

// ------------------------------------------------------------------ signature (Ed25519, comme common/signing.py)
function contributionMessage(c) {
    return Buffer.from(stable({
        type: 'contribution',
        federationId: c.federationId,
        round: c.round,
        clinicId: c.clinicId,
        contributionHash: c.contributionHash,
        nSamples: c.nSamples,
        privacy: c.privacy,
        baseModelHash: c.baseModelHash,
    }), 'utf8');
}
function verifySignature(publicKeyHex, message, signatureHex) {
    try {
        const key = crypto.createPublicKey({ key: Buffer.from(publicKeyHex, 'hex'), format: 'der', type: 'spki' });
        return crypto.verify(null, message, key, Buffer.from(signatureHex, 'hex'));
    } catch (e) {
        return false;
    }
}

// ------------------------------------------------------------------ validation du dossier d'un round
function validateRoundPayload(raw) {
    const p = parseJson(raw, 'round');
    if (!isPlainObject(p)) {
        throw bad('round : objet JSON attendu');
    }
    const unknown = Object.keys(p).filter((k) => !ROUND_FIELDS.includes(k)).sort();
    if (unknown.length > 0) {
        throw bad(`round : champ(s) non prevu(s) au schema : ${unknown.join(', ')}`);
    }
    for (const f of ['round', 'recordHash', 'modelHash', 'scalerHash', 'strategy', 'accepted', 'rejected', 'contributions', 'metrics']) {
        if (!(f in p)) {
            throw bad(`round : champ manquant : ${f}`);
        }
    }
    if (!isInt(p.round) || p.round < 0 || p.round > MAX_ROUND) {
        throw bad('round.round : entier attendu');
    }
    const out = {
        round: p.round,
        recordHash: checkHash(p.recordHash, 'round.recordHash'),
        modelHash: checkHash(p.modelHash, 'round.modelHash'),
        scalerHash: checkHash(p.scalerHash, 'round.scalerHash'),
    };
    const parentRound = p.parentRound === undefined ? null : p.parentRound;
    const parentHash = p.parentModelHash === undefined ? null : p.parentModelHash;
    if (out.round === 0) {
        if (parentRound !== null || parentHash !== null) {
            throw bad("le round 0 n'a pas de parent");
        }
        out.parentRound = null;
        out.parentModelHash = null;
    } else {
        if (!isInt(parentRound) || parentRound !== out.round - 1) {
            throw bad('round.parentRound doit valoir round - 1');
        }
        out.parentRound = parentRound;
        out.parentModelHash = checkHash(parentHash, 'round.parentModelHash');
    }
    if (typeof p.strategy !== 'string' || !STRATEGY_RE.test(p.strategy)) {
        throw bad('round.strategy : identifiant de strategie attendu');
    }
    out.strategy = p.strategy;

    if (!Array.isArray(p.accepted) || p.accepted.length > MAX_CLINICS) {
        throw bad('round.accepted : liste de cliniques attendue');
    }
    out.accepted = p.accepted.map((c) => checkClinicId(c, 'round.accepted'));
    if (new Set(out.accepted).size !== out.accepted.length) {
        throw bad('round.accepted : doublon');
    }

    if (!Array.isArray(p.rejected) || p.rejected.length > MAX_CLINICS) {
        throw bad('round.rejected : liste attendue');
    }
    const rejected = [];
    for (const item of p.rejected) {
        const keys = isPlainObject(item) ? Object.keys(item).sort().join(',') : '';
        if (keys !== 'clinicId,reason') {
            throw bad('round.rejected : elements {clinicId, reason} attendus');
        }
        if (typeof item.reason !== 'string' || !TEXT_RE.test(item.reason)) {
            throw bad('round.rejected.reason : texte ASCII de 1 a 300 caracteres attendu');
        }
        rejected.push({ clinicId: checkClinicId(item.clinicId, 'round.rejected'), reason: item.reason });
    }
    out.rejected = rejected;
    const rejectedIds = rejected.map((x) => x.clinicId);
    if (new Set(rejectedIds).size !== rejectedIds.length) {
        throw bad('round.rejected : doublon');
    }
    if (rejectedIds.some((c) => out.accepted.includes(c))) {
        throw bad('une clinique ne peut pas etre a la fois retenue et ecartee');
    }

    if (!Array.isArray(p.contributions) || p.contributions.length > MAX_CLINICS) {
        throw bad('round.contributions : liste attendue');
    }
    const contributions = [];
    for (const item of p.contributions) {
        const keys = isPlainObject(item) ? Object.keys(item) : [];
        const allowed = ['clinicId', 'contributionHash', 'nSamples'];
        if (!isPlainObject(item) || !keys.includes('clinicId') || !keys.includes('contributionHash')
            || keys.some((k) => !allowed.includes(k))) {
            throw bad('round.contributions : elements {clinicId, contributionHash[, nSamples]} attendus');
        }
        const entry = {
            clinicId: checkClinicId(item.clinicId, 'round.contributions'),
            contributionHash: checkHash(item.contributionHash, 'round.contributions.contributionHash'),
        };
        if ('nSamples' in item) {
            if (!isInt(item.nSamples) || item.nSamples < 1 || item.nSamples > 2000000000) {
                throw bad('round.contributions.nSamples : entier >= 1 attendu');
            }
            entry.nSamples = item.nSamples;
        }
        contributions.push(entry);
    }
    out.contributions = contributions;
    const listed = contributions.map((c) => c.clinicId);
    if (new Set(listed).size !== listed.length) {
        throw bad('round.contributions : doublon');
    }
    if (listed.length > 0) {
        const covered = new Set([...out.accepted, ...rejectedIds]);
        if (covered.size !== listed.length || listed.some((c) => !covered.has(c))) {
            throw bad('round : retenues + ecartees doivent couvrir exactement les contributions listees');
        }
    }

    const metrics = p.metrics;
    if (!isPlainObject(metrics) || Object.keys(metrics).length > 12) {
        throw bad('round.metrics : objet de 12 entrees au plus attendu');
    }
    const cleanMetrics = {};
    for (const k of Object.keys(metrics)) {
        const v = metrics[k];
        if (!METRIC_KEY_RE.test(k)) {
            throw bad(`round.metrics : nom de metrique invalide : ${k}`);
        }
        if (typeof v === 'string') {
            if (!METRIC_STR_RE.test(v)) {
                throw bad(`round.metrics.${k} : texte invalide`);
            }
        } else if (!isNumber(v)) {
            throw bad(`round.metrics.${k} : nombre ou texte court attendu`);
        }
        cleanMetrics[k] = v;
    }
    out.metrics = cleanMetrics;
    return out;
}

// ------------------------------------------------------------------ le contrat

class FedTrace extends Contract {

    constructor() {
        super('FedTrace');
    }

    // ------------------------------------------------------------ identites
    async WhoAmI(ctx) {
        return stable(callerOf(ctx));
    }

    // ------------------------------------------------------------ cles publiques des cliniques
    async RegisterClinicKey(ctx, publicKey) {
        const who = requireClinic(ctx);
        const keyHex = String(publicKey).trim().toLowerCase();
        if (!PUBKEY_RE.test(keyHex) || !keyHex.startsWith(SPKI_PREFIX_HEX)) {
            throw bad('publicKey : cle publique Ed25519 (DER SPKI, 88 caracteres hexadecimaux) attendue');
        }
        const key = kClinicKey(who.clinicId);
        const existing = await readJSON(ctx, key);
        if (existing) {
            if (existing.publicKey === keyHex) {
                return stable({ ...existing, idempotent: true });
            }
            throw fail('E_KEY_CONFLICT', `${who.clinicId} a deja une autre cle publique enregistree`);
        }
        const record = { docType: 'clinicKey', clinicId: who.clinicId, publicKey: keyHex, submitterMSP: who.msp, ...txMeta(ctx) };
        await writeJSON(ctx, key, record);
        return stable(record);
    }

    async GetClinicKey(ctx, clinicId) {
        const record = await readJSON(ctx, kClinicKey(checkClinicId(clinicId, 'clinicId')));
        if (!record) {
            throw fail('E_NOT_FOUND', `aucune cle publique enregistree pour ${clinicId}`);
        }
        return stable(record);
    }

    // ------------------------------------------------------------ contributions
    async AnchorContribution(ctx, federation, round, contributionHash, nSamples, privacy, baseModelHash, signature) {
        const who = requireClinic(ctx);                                                    // 1. identite
        const fed = checkFederation(federation);                                           // 2. arguments
        const r = checkInt(round, 'round', 0);
        const h = checkHash(contributionHash, 'contributionHash');
        const n = checkInt(nSamples, 'nSamples', 1, 2000000000);
        if (!PRIVACY_RE.test(privacy || '')) {
            throw bad('privacy : texte de 1 a 120 caracteres (lettres, chiffres, espace, _ . : = , + / -)');
        }
        const base = (baseModelHash || '') === '' ? '' : checkHash(baseModelHash, 'baseModelHash');
        if (r === 0 && base !== '') {
            throw bad('baseModelHash doit etre vide au round 0 (pas de modele de depart)');
        }
        if (r > 0 && base === '') {
            throw bad('baseModelHash obligatoire a partir du round 1');
        }
        const sig = String(signature || '').trim().toLowerCase();
        if (sig === '') {
            throw fail('E_SIGNATURE_REQUIRED', 'la contribution doit etre signee par la clinique');
        }
        if (!SIG_RE.test(sig)) {
            throw bad('signature : 128 caracteres hexadecimaux attendus');
        }

        const key = kContrib(fed, r, who.clinicId);
        const candidate = {
            federationId: fed, round: r, clinicId: who.clinicId, contributionHash: h, nSamples: n,
            privacy, baseModelHash: base, signature: sig,
        };
        const existing = await readJSON(ctx, key);                                         // 3. deja ancre ?
        if (existing) {
            if (sameContent(existing, candidate, CONTRIB_FIELDS)) {
                return stable({ ...existing, idempotent: true });
            }
            throw fail('E_ALREADY_ANCHORED',
                `contribution de ${who.clinicId} au round ${r} deja ancree avec un autre contenu : aucun ecrasement possible`);
        }
        if (await readJSON(ctx, kRound(fed, r))) {                                         // 4. round ferme ?
            throw fail('E_ROUND_CLOSED', `round ${r} deja agrege : une contribution doit etre ancree AVANT l'agregation`);
        }
        if (r > 0) {                                                                       // 5. chainage
            const parent = await readJSON(ctx, kRound(fed, r - 1));
            if (!parent) {
                throw fail('E_PARENT_MISSING', `round ${r - 1} absent du registre : impossible de contribuer au round ${r}`);
            }
            if (parent.modelHash !== base) {
                throw fail('E_PARENT_MISMATCH', `la contribution part d'un modele qui n'est pas celui certifie au round ${r - 1}`);
            }
        }
        const keyRecord = await readJSON(ctx, kClinicKey(who.clinicId));                   // 6. signature
        if (!keyRecord) {
            throw fail('E_KEY_MISSING', `${who.clinicId} n'a pas enregistre sa cle publique`);
        }
        if (!verifySignature(keyRecord.publicKey, contributionMessage(candidate), sig)) {
            throw fail('E_SIGNATURE_INVALID', 'la signature ne correspond pas a la cle publique de la clinique');
        }

        const record = { docType: 'contribution', ...candidate, submitterMSP: who.msp, ...txMeta(ctx) };
        await writeJSON(ctx, key, record);
        return stable(record);
    }

    async GetContribution(ctx, federation, round, clinicId) {
        const fed = checkFederation(federation);
        const r = checkInt(round, 'round', 0);
        const record = await readJSON(ctx, kContrib(fed, r, checkClinicId(clinicId, 'clinicId')));
        if (!record) {
            throw fail('E_NOT_FOUND', `aucune contribution de ${clinicId} au round ${r}`);
        }
        return stable(record);
    }

    // ------------------------------------------------------------ rounds
    async AnchorRound(ctx, federation, payloadJson) {
        const who = requireAggregator(ctx);                                                // 1. identite
        const fed = checkFederation(federation);                                           // 2. arguments
        const p = validateRoundPayload(payloadJson);
        const r = p.round;
        const candidate = { federationId: fed, ...p };

        const key = kRound(fed, r);
        const existing = await readJSON(ctx, key);                                         // 3. deja ancre ?
        if (existing) {
            if (sameContent(existing, candidate, ROUND_CONTENT_FIELDS)) {
                return stable({ ...existing, idempotent: true });
            }
            throw fail('E_ALREADY_ANCHORED', `round ${r} deja ancre avec un autre contenu : aucun ecrasement possible`);
        }

        if (r > 0) {                                                                       // 4. chainage
            const parent = await readJSON(ctx, kRound(fed, r - 1));
            if (!parent) {
                throw fail('E_PARENT_MISSING', `round ${r - 1} absent du registre : impossible d'ancrer le round ${r}`);
            }
            if (parent.modelHash !== p.parentModelHash) {
                throw fail('E_PARENT_MISMATCH', `le modele parent cite n'est pas celui certifie au round ${r - 1}`);
            }
        }

        for (const c of p.contributions) {                                                 // 5. contributions citees
            const anchored = await readJSON(ctx, kContrib(fed, r, c.clinicId));
            if (!anchored) {
                throw fail('E_CONTRIB_MISSING', `contribution de ${c.clinicId} au round ${r} pas (encore) ancree`);
            }
            if (anchored.contributionHash !== c.contributionHash) {
                throw fail('E_CONTRIB_MISMATCH', `l'empreinte citee pour ${c.clinicId} differe de celle qu'elle a ancree`);
            }
            if ('nSamples' in c && anchored.nSamples !== c.nSamples) {
                throw fail('E_CONTRIB_MISMATCH', `l'effectif cite pour ${c.clinicId} differe de celui qu'elle a declare`);
            }
        }

        const listed = new Set(p.contributions.map((c) => c.clinicId));                    // 6. omission
        const prefix = kContribPrefix(fed, r);
        for (const [k] of await readRange(ctx, prefix, rangeEnd(prefix))) {
            const clinic = k.slice(prefix.length);
            if (!listed.has(clinic)) {
                throw fail('E_CONTRIB_OMITTED',
                    `la contribution de ${clinic} au round ${r} est ancree mais absente du round : omission interdite`);
            }
        }

        const record = { docType: 'round', ...candidate, submitterMSP: who.msp, ...txMeta(ctx) };   // 7. ecriture
        await writeJSON(ctx, key, record);
        const modelKey = kModel(fed, p.modelHash);
        if (!(await readJSON(ctx, modelKey))) {
            await writeJSON(ctx, modelKey, {
                docType: 'model', federationId: fed, modelHash: p.modelHash, round: r, status: 'certified',
                revokedReason: null, revokedAt: null, revokedTx: null, ...txMeta(ctx),
            });
        }
        return stable(record);
    }

    async GetRound(ctx, federation, round) {
        const fed = checkFederation(federation);
        const record = await readJSON(ctx, kRound(fed, checkInt(round, 'round', 0)));
        if (!record) {
            throw fail('E_NOT_FOUND', `round ${round} absent du registre`);
        }
        return stable(record);
    }

    async ListRounds(ctx, federation) {
        const fed = checkFederation(federation);
        const prefix = kRoundPrefix(fed);
        return stable((await readRange(ctx, prefix, rangeEnd(prefix))).map(([, v]) => JSON.parse(v)));
    }

    // ------------------------------------------------------------ modeles : verification et revocation
    async VerifyModel(ctx, federation, modelHash) {
        const fed = checkFederation(federation);
        const h = checkHash(modelHash, 'modelHash');
        const model = await readJSON(ctx, kModel(fed, h));
        if (!model) {
            return stable({
                federationId: fed, modelHash: h, certified: false, status: 'unknown',
                round: null, recordHash: null, revokedReason: null,
            });
        }
        const record = await readJSON(ctx, kRound(fed, model.round));
        return stable({
            federationId: fed, modelHash: h, certified: model.status === 'certified', status: model.status,
            round: model.round, recordHash: record ? record.recordHash : null,
            strategy: record ? record.strategy : null, revokedReason: model.revokedReason,
        });
    }

    async RevokeModel(ctx, federation, modelHash, reason) {
        requireAggregator(ctx);
        const fed = checkFederation(federation);
        const h = checkHash(modelHash, 'modelHash');
        if (!TEXT_RE.test(reason || '')) {
            throw bad('reason : texte ASCII de 1 a 300 caracteres attendu');
        }
        const key = kModel(fed, h);
        const model = await readJSON(ctx, key);
        if (!model) {
            throw fail('E_MODEL_UNKNOWN', 'aucun round certifie ne correspond a cette empreinte');
        }
        if (model.status === 'revoked') {
            return stable({ ...model, idempotent: true });
        }
        const meta = txMeta(ctx);
        const updated = { ...model, status: 'revoked', revokedReason: reason, revokedAt: meta.timestamp, revokedTx: meta.txId };
        await writeJSON(ctx, key, updated);
        return stable(updated);
    }

    // ------------------------------------------------------------ decisions
    async AnchorDecision(ctx, federation, decisionId, casePseudonym, modelHash, explanationHash, predictedClass, probability, status) {
        const who = requireClinic(ctx);
        const fed = checkFederation(federation);
        if (!DECISION_RE.test(decisionId || '')) {
            throw bad('decisionId : forme DEC-<16 hexadecimaux> attendue');
        }
        if (!PSEUDONYM_RE.test(casePseudonym || '')) {
            throw bad("casePseudonym : forme CASE-<16 hexadecimaux> attendue (jamais d'identifiant reel)");
        }
        const mh = checkHash(modelHash, 'modelHash');
        const eh = checkHash(explanationHash, 'explanationHash');
        const cls = checkInt(predictedClass, 'predictedClass', 0, 99);
        if (!PROB_RE.test(probability || '')) {
            throw bad('probability : nombre entre 0 et 1 attendu');
        }
        if (status !== 'pending') {
            throw fail('E_BAD_STATUS', 'une decision est ancree au statut « pending »');
        }
        const candidate = {
            federationId: fed, decisionId, clinicId: who.clinicId, casePseudonym, modelHash: mh,
            explanationHash: eh, predictedClass: cls, probability: parseFloat(probability),
        };
        const key = kDecision(decisionId);
        const existing = await readJSON(ctx, key);
        if (existing) {
            if (sameContent(existing, candidate, DECISION_CONTENT_FIELDS)) {
                return stable({ ...existing, idempotent: true });
            }
            throw fail('E_ALREADY_ANCHORED', `decision ${decisionId} deja ancree avec un autre contenu`);
        }
        const model = await readJSON(ctx, kModel(fed, mh));
        if (!model) {
            throw fail('E_MODEL_UNKNOWN', "le modele de cette decision n'est certifie par aucun round");
        }
        if (model.status !== 'certified') {
            throw fail('E_MODEL_REVOKED', 'le modele de cette decision a ete revoque');
        }
        const meta = txMeta(ctx);
        const record = {
            docType: 'decision', ...candidate, modelRound: model.round, status: 'pending',
            statusHistory: [{ status: 'pending', note: '', ...meta }], submitterMSP: who.msp, ...meta,
        };
        await writeJSON(ctx, key, record);
        return stable(record);
    }

    async UpdateDecisionStatus(ctx, decisionId, newStatus, note) {
        const who = requireClinic(ctx);
        if (!DECISION_RE.test(decisionId || '')) {
            throw bad('decisionId : forme DEC-<16 hexadecimaux> attendue');
        }
        if (newStatus !== 'validated' && newStatus !== 'rejected') {
            throw fail('E_BAD_STATUS', 'nouveau statut : « validated » ou « rejected »');
        }
        if (note !== '' && !TEXT_RE.test(note || '')) {
            throw bad('note : texte ASCII de 300 caracteres au plus');
        }
        const key = kDecision(decisionId);
        const record = await readJSON(ctx, key);
        if (!record) {
            throw fail('E_NOT_FOUND', `decision ${decisionId} absente du registre`);
        }
        if (record.clinicId !== who.clinicId) {
            throw fail('E_UNAUTHORIZED', 'seule la clinique emettrice peut changer le statut de sa decision');
        }
        if (record.status === newStatus) {
            return stable({ ...record, idempotent: true });
        }
        if (record.status !== 'pending') {
            throw fail('E_BAD_STATUS', `la decision est deja « ${record.status} » : statut definitif`);
        }
        const meta = txMeta(ctx);
        const updated = {
            ...record, status: newStatus,
            statusHistory: [...record.statusHistory, { status: newStatus, note, ...meta }],
        };
        await writeJSON(ctx, key, updated);
        return stable(updated);
    }

    async GetDecision(ctx, decisionId) {
        if (!DECISION_RE.test(decisionId || '')) {
            throw bad('decisionId : forme DEC-<16 hexadecimaux> attendue');
        }
        const record = await readJSON(ctx, kDecision(decisionId));
        if (!record) {
            throw fail('E_NOT_FOUND', `decision ${decisionId} absente du registre`);
        }
        return stable(record);
    }

    async VerifyDecision(ctx, decisionId, explanationHash) {
        if (!DECISION_RE.test(decisionId || '')) {
            throw bad('decisionId : forme DEC-<16 hexadecimaux> attendue');
        }
        const eh = checkHash(explanationHash, 'explanationHash');
        const record = await readJSON(ctx, kDecision(decisionId));
        if (!record) {
            return stable({ found: false, decisionId, explanationMatches: false, decision: null, model: null });
        }
        const model = await readJSON(ctx, kModel(record.federationId, record.modelHash));
        return stable({
            found: true, decisionId, explanationMatches: record.explanationHash === eh, decision: record,
            model: model ? { status: model.status, round: model.round, revokedReason: model.revokedReason } : null,
        });
    }

    async ListDecisions(ctx, federation) {
        const fed = checkFederation(federation);
        const items = (await readRange(ctx, 'DECISION:', rangeEnd('DECISION:'))).map(([, v]) => JSON.parse(v));
        return stable(items.filter((d) => d.federationId === fed));
    }

    // ------------------------------------------------------------ provenance et historique
    async GetModelProvenance(ctx, federation, modelHash) {
        const fed = checkFederation(federation);
        const h = checkHash(modelHash, 'modelHash');
        const model = await readJSON(ctx, kModel(fed, h));
        if (!model) {
            throw fail('E_MODEL_UNKNOWN', 'aucun round certifie ne correspond a cette empreinte');
        }
        const chain = [];
        const problems = [];
        const keys = {};
        let r = model.round;
        let reachedRoot = false;
        for (;;) {
            const rnd = await readJSON(ctx, kRound(fed, r));
            if (!rnd) {
                problems.push(`round ${r} absent du registre`);
                break;
            }
            const prefix = kContribPrefix(fed, r);
            const contribs = (await readRange(ctx, prefix, rangeEnd(prefix))).map(([, v]) => JSON.parse(v));
            const anchored = {};
            for (const c of contribs) {
                anchored[c.clinicId] = c;
            }
            for (const cited of rnd.contributions) {
                const a = anchored[cited.clinicId];
                if (!a) {
                    problems.push(`round ${r} : contribution de ${cited.clinicId} absente`);
                } else if (a.contributionHash !== cited.contributionHash) {
                    problems.push(`round ${r} : empreinte de ${cited.clinicId} incoherente`);
                }
            }
            for (const c of contribs) {
                if (!(c.clinicId in keys)) {
                    const k = await readJSON(ctx, kClinicKey(c.clinicId));
                    if (k) {
                        keys[c.clinicId] = { publicKey: k.publicKey, txId: k.txId };
                    }
                }
            }
            chain.push({ round: rnd, contributions: contribs });
            if (rnd.parentRound === null) {
                reachedRoot = true;
                break;
            }
            if (rnd.parentRound >= r) {
                problems.push(`round ${r} : reference au parent incoherente`);
                break;
            }
            r = rnd.parentRound;
        }
        return stable({
            federationId: fed, model, chain, clinicKeys: keys,
            complete: reachedRoot && problems.length === 0, problems,
        });
    }

    async GetHistory(ctx, key) {
        if (!HISTORY_PREFIXES.some((p) => String(key).startsWith(p)) || String(key).length > 200) {
            throw bad('key : cle du registre attendue (CONTRIB:, ROUND:, MODEL:, DECISION:, CLINICKEY:)');
        }
        const entries = [];
        const iterator = await ctx.stub.getHistoryForKey(key);
        try {
            for (;;) {
                const res = await iterator.next();
                if (res.value) {
                    const isDelete = Boolean(res.value.isDelete);
                    const raw = res.value.value ? Buffer.from(res.value.value).toString('utf8') : '';
                    entries.push({
                        txId: res.value.txId,
                        timestamp: tsToIso(res.value.timestamp),
                        isDelete,
                        value: isDelete || raw === '' ? null : JSON.parse(raw),
                    });
                }
                if (res.done) {
                    break;
                }
            }
        } finally {
            await iterator.close();
        }
        return stable(entries);
    }

    async GetSummary(ctx, federation) {
        const fed = checkFederation(federation);
        const rounds = (await readRange(ctx, kRoundPrefix(fed), rangeEnd(kRoundPrefix(fed)))).map(([, v]) => JSON.parse(v));
        const contribs = await readRange(ctx, `CONTRIB:${fed}:`, rangeEnd(`CONTRIB:${fed}:`));
        const models = (await readRange(ctx, `MODEL:${fed}:`, rangeEnd(`MODEL:${fed}:`))).map(([, v]) => JSON.parse(v));
        const decisions = (await readRange(ctx, 'DECISION:', rangeEnd('DECISION:'))).map(([, v]) => JSON.parse(v))
            .filter((d) => d.federationId === fed);
        return stable({
            federationId: fed,
            rounds: rounds.length,
            latestRound: rounds.length ? Math.max(...rounds.map((x) => x.round)) : null,
            contributions: contribs.length,
            models: models.length,
            revokedModels: models.filter((m) => m.status === 'revoked').length,
            decisions: decisions.length,
        });
    }
}

module.exports = FedTrace;
module.exports.helpers = { stable, contributionMessage, verifySignature };
