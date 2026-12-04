'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const { orgFor, entryOrder, identityPaths, classifyError, tryEntries, validateRequest, DEFAULT_ORGS } = require('../lib');

test('identites : MSP -> organisation ; un auditeur lit avec l\'identite de l\'agregateur, jamais n\'ecrit', () => {
    assert.equal(orgFor('Clinic2MSP').dir, 'clinic2');
    assert.equal(orgFor('AggregatorMSP').peerPort, 7051);
    assert.equal(orgFor('AuditorMSP', DEFAULT_ORGS, 'evaluate').msp, 'AggregatorMSP');
    assert.throws(() => orgFor('AuditorMSP', DEFAULT_ORGS, 'submit'), (e) => e.code === 'E_UNAUTHORIZED');
    assert.throws(() => orgFor('Clinic9MSP'), (e) => e.code === 'E_UNAUTHORIZED');
});

test('chemins des certificats (disposition cryptogen)', () => {
    const p = identityPaths('/x/organizations', DEFAULT_ORGS.Clinic1MSP);
    assert.match(p.certDir.replace(/\\/g, '/'), /peerOrganizations\/clinic1\.fedtrace\.com\/users\/User1@clinic1\.fedtrace\.com\/msp\/signcerts$/);
    assert.equal(p.hostname, 'peer0.clinic1.fedtrace.com');
});

test('erreur du contrat -> 409 avec son code', () => {
    const e = Object.assign(new Error('10 ABORTED: failed to endorse'), {
        details: [{ address: 'localhost:7051', mspId: 'AggregatorMSP', message: 'transaction returned with failure: Error: E_ALREADY_ANCHORED: round 3 deja ancre' }],
    });
    assert.deepEqual(classifyError(e), { status: 409, code: 'E_ALREADY_ANCHORED', message: 'round 3 deja ancre' });
    assert.equal(classifyError(new Error('E_PARENT_MISSING: round 2 absent')).code, 'E_PARENT_MISSING');
});

test('reseau injoignable -> 503 UNAVAILABLE (a rejouer), pas une erreur definitive', () => {
    assert.equal(classifyError(Object.assign(new Error('14 UNAVAILABLE: No connection established'), { code: 14 })).code, 'UNAVAILABLE');
    assert.equal(classifyError(new Error('connect ECONNREFUSED 127.0.0.1:7051')).status, 503);
    assert.equal(classifyError(Object.assign(new Error('x'), { code: 4 })).code, 'UNAVAILABLE');
});

test('conflit de validation -> 503 TX_INVALID (transitoire) ; inconnu -> 500', () => {
    assert.equal(classifyError(Object.assign(new Error('invalidee (code 11)'), { code: 'TX_INVALID' })).code, 'TX_INVALID');
    assert.equal(classifyError(new Error('bizarre')).status, 500);
});

test('validation des requetes', () => {
    assert.deepEqual(validateRequest({ msp: 'Clinic1MSP', fn: 'WhoAmI', args: [] }), { msp: 'Clinic1MSP', fn: 'WhoAmI', args: [] });
    for (const bad of [null, {}, { msp: 'a b', fn: 'X', args: [] }, { msp: 'A', fn: 'X;rm', args: [] }, { msp: 'A', fn: 'X', args: [1] },
        { msp: 'A', fn: 'X', args: 'zz' }]) {
        assert.throws(() => validateRequest(bad), (e) => e.status === 400);
    }
});

test('pairs d\'entree : son propre pair d\'abord, puis celui de l\'agregateur, puis les autres', () => {
    assert.deepEqual(entryOrder('Clinic2MSP').map((o) => o.dir), ['clinic2', 'aggregator', 'clinic1', 'clinic3']);
    assert.deepEqual(entryOrder('AggregatorMSP').map((o) => o.dir), ['aggregator', 'clinic1', 'clinic2', 'clinic3']);
    assert.equal(entryOrder('Clinic3MSP')[0].peerPort, 10051);
    assert.equal(entryOrder('Clinic1MSP').length, 4);
});

test('panne d\'un pair : la requete passe au pair suivant, et SEULEMENT pour une indisponibilite', async () => {
    const entries = entryOrder('Clinic3MSP');
    const down = Object.assign(new Error('14 UNAVAILABLE: No connection established'), { code: 14 });
    const tried = [];
    const ok = await tryEntries(entries, 0, async (entry) => {
        tried.push(entry.dir);
        if (entry.dir === 'clinic3') throw down;
        return 'ancre';
    });
    assert.deepEqual(tried, ['clinic3', 'aggregator']);
    assert.deepEqual(ok, { value: 'ancre', index: 1 });

    // une erreur du contrat n'est pas une panne : on ne change pas de pair, on la remonte
    const refused = [];
    await assert.rejects(tryEntries(entries, 0, async (entry) => {
        refused.push(entry.dir);
        throw new Error('E_ALREADY_ANCHORED: deja ancre avec un autre contenu');
    }), /E_ALREADY_ANCHORED/);
    assert.deepEqual(refused, ['clinic3']);

    // tous les pairs injoignables : une seule passe par pair, puis la derniere erreur
    let calls = 0;
    await assert.rejects(tryEntries(entries, 2, async () => { calls += 1; throw down; }), /UNAVAILABLE/);
    assert.equal(calls, 4);

    // on repart du pair memorise (ici l'indice 3), en bouclant sur la liste : chaque pair est essaye une fois
    const order = [];
    await tryEntries(entries, 3, async (entry) => { order.push(entry.dir); throw down; }).catch(() => {});
    assert.deepEqual(order, ['clinic2', 'clinic3', 'aggregator', 'clinic1']);
});
