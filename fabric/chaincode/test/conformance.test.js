'use strict';

/*
 * Conformite : rejoue les vecteurs du contrat Python (tests/vectors/contract_vectors.json) sur le chaincode
 * JavaScript, avec un faux "stub" Fabric en memoire. Pour chaque appel, la reponse (ou le code d'erreur) et
 * l'etat final du registre doivent etre IDENTIQUES a ceux produits par le moteur Python.
 *
 * Conventions communes (voir tests/vector_harness.py) :
 *   - appel n (1, 2, 3...) : txId "tx000n", horodatage 2026-01-01T00:00:00Z + n secondes
 *   - une transaction acceptee applique ses ecritures ; refusee : aucune
 *   - un appel ne voit jamais ses propres ecritures (comme sous Fabric)
 *
 * Lancer : npm test   (dans fabric/chaincode)
 */

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const FedTrace = require('../lib/fedtrace');

const VECTORS = process.env.FEDTRACE_VECTORS
    || path.join(__dirname, '..', '..', '..', 'tests', 'vectors', 'contract_vectors.json');
const doc = JSON.parse(fs.readFileSync(VECTORS, 'utf8'));
const START = Date.UTC(2026, 0, 1, 0, 0, 0);

class World {
    constructor() {
        this.state = new Map();
        this.history = new Map();
    }

    keysSorted() {
        return [...this.state.keys()].sort();
    }

    commit(writes, txId, seconds) {
        for (const [k, v] of writes) {
            this.state.set(k, v);
            if (!this.history.has(k)) {
                this.history.set(k, []);
            }
            this.history.get(k).push({ txId, timestamp: { seconds, nanos: 0 }, isDelete: false, value: Buffer.from(v) });
        }
    }
}

function iterator(items) {
    let i = 0;
    return {
        async next() {
            if (i < items.length) {
                return { value: items[i++], done: i >= items.length };
            }
            return { value: undefined, done: true };
        },
        async close() {},
    };
}

function makeCtx(world, msp, n) {
    const writes = new Map();
    const seconds = Math.floor(START / 1000) + n;
    const stub = {
        getTxID: () => `tx${String(n).padStart(4, '0')}`,
        getTxTimestamp: () => ({ seconds, nanos: 0 }),
        // Fabric : on ne voit PAS les ecritures de la transaction en cours
        getState: async (key) => (world.state.has(key) ? Buffer.from(world.state.get(key)) : Buffer.alloc(0)),
        putState: async (key, value) => { writes.set(key, Buffer.from(value).toString('utf8')); },
        getStateByRange: async (start, end) => iterator(world.keysSorted()
            .filter((k) => k >= start && k < end)
            .map((k) => ({ key: k, value: Buffer.from(world.state.get(k)) }))),
        getHistoryForKey: async (key) => iterator(world.history.get(key) || []),
    };
    return { ctx: { stub, clientIdentity: { getMSPID: () => msp } }, writes, seconds };
}

function errorCode(e) {
    const m = /^(E_[A-Z_]+):/.exec(String(e && e.message));
    return m ? m[1] : `UNEXPECTED(${e && e.message})`;
}

const contract = new FedTrace();

for (const scenario of doc.scenarios) {
    test(`conformite : ${scenario.name} (${scenario.steps.length} appels)`, async () => {
        const world = new World();
        let n = 0;
        for (const step of scenario.steps) {
            n += 1;
            const { ctx, writes, seconds } = makeCtx(world, step.caller, n);
            const label = `${scenario.name} #${n} ${step.fn} (${step.note})`;
            let outcome;
            if (typeof contract[step.fn] !== 'function' || ['constructor'].includes(step.fn)) {
                outcome = { ok: false, code: 'E_BAD_ARGUMENT' };
            } else {
                try {
                    const value = await contract[step.fn](ctx, ...step.args);
                    world.commit(writes, `tx${String(n).padStart(4, '0')}`, seconds);
                    outcome = { ok: true, result: JSON.parse(value) };
                } catch (e) {
                    outcome = { ok: false, code: errorCode(e) };
                }
            }
            assert.deepEqual(outcome, step.expect, label);
        }
        const finalState = {};
        for (const k of world.keysSorted()) {
            finalState[k] = JSON.parse(world.state.get(k));
        }
        assert.deepEqual(finalState, scenario.finalState, `${scenario.name} : etat final du registre`);
    });
}

test('un appel ne peut pas appeler une fonction interne', async () => {
    // les utilitaires sont hors de la classe : ils ne sont pas exposes comme transactions
    for (const name of ['readJSON', 'writeJSON', 'checkHash', 'requireClinic', 'callerOf']) {
        assert.equal(typeof contract[name], 'undefined', name);
    }
});
