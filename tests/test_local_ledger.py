"""Le registre local : chaîne de blocs hash-chaînée sur fichier. Ce qu'on lui demande :
persistance, détection de toute altération, reprise après coupure, panne simulée, plusieurs écrivains."""
import json
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from anchoring.errors import ContractError, LedgerUnavailable
from anchoring.filelock import FileLock
from anchoring.local_ledger import GENESIS_HASH, LedgerCorrupted, LocalLedger, _LocalStub
from common import signing

ROOT = Path(__file__).resolve().parent.parent


def key_hex(seed: int) -> str:
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    return signing.public_key_hex(Ed25519PrivateKey.from_private_bytes(bytes([seed]) * 32).public_key())


def fill(ledger: LocalLedger, n: int = 5, start: int = 1) -> None:
    for i in range(start, start + n):
        ledger.submit(f"Clinic{i}MSP", "RegisterClinicKey", [key_hex(i)])


def lines(path: Path) -> list:
    return path.read_bytes().splitlines()


def write_lines(path: Path, items: list) -> None:
    path.write_bytes(b"\n".join(items) + b"\n")


@pytest.fixture
def path(tmp_path):
    return tmp_path / "ledger" / "chain.jsonl"


def test_blocks_are_chained_numbered_and_persistent(path):
    led = LocalLedger(path)
    fill(led, 4)
    assert led.height() == 4
    blocks = led.blocks()
    assert [b["number"] for b in blocks] == [0, 1, 2, 3]
    assert blocks[0]["previousHash"] == GENESIS_HASH
    assert all(blocks[i]["previousHash"] == blocks[i - 1]["hash"] for i in range(1, 4))
    reopened = LocalLedger(path)                                  # autre « processus » : relit le fichier
    assert reopened.height() == 4 and reopened.head() == led.head()
    assert json.loads(reopened.evaluate("AuditorMSP", "GetClinicKey", ["clinic_3"]))["publicKey"] == key_hex(3)
    assert reopened.verify_chain().ok


def test_reads_and_idempotent_replays_do_not_add_blocks(path):
    led = LocalLedger(path)
    fill(led, 2)
    led.evaluate("AuditorMSP", "GetSummary", ["fedtrace-ra"])
    led.submit("Clinic1MSP", "RegisterClinicKey", [key_hex(1)])      # même clé : idempotent
    assert led.height() == 2


def test_refused_transaction_writes_nothing(path):
    led = LocalLedger(path)
    fill(led, 1)
    with pytest.raises(ContractError):
        led.submit("Clinic1MSP", "RegisterClinicKey", [key_hex(9)])  # autre clé : E_KEY_CONFLICT
    assert led.height() == 1 and led.verify_chain().ok


def test_modified_block_is_detected_and_the_ledger_refuses_to_serve(path):
    led = LocalLedger(path)
    fill(led, 4)
    rows = lines(path)
    block = json.loads(rows[1])
    block["args"][0] = key_hex(99)                                  # on réécrit la clé enregistrée au bloc 1
    rows[1] = json.dumps(block, sort_keys=True, separators=(",", ":")).encode()
    write_lines(path, rows)
    report = LocalLedger(path).verify_chain()
    assert not report.ok and report.first_bad_block == 1
    assert any("contenu modifié" in e for e in report.errors)
    with pytest.raises(LedgerCorrupted):                           # fail-closed : plus aucune réponse
        LocalLedger(path).evaluate("AuditorMSP", "GetSummary", ["fedtrace-ra"])
    with pytest.raises(LedgerCorrupted):
        LocalLedger(path).submit("Clinic8MSP", "RegisterClinicKey", [key_hex(8)])


def test_rewriting_a_block_AND_its_hash_still_breaks_the_chain(path):
    """Un falsificateur soigneux recalcule l'empreinte du bloc modifié : le bloc suivant ne se rattache plus."""
    from anchoring.local_ledger import block_hash
    led = LocalLedger(path)
    fill(led, 4)
    rows = lines(path)
    block = json.loads(rows[1])
    block["args"][0] = key_hex(99)
    block["hash"] = block_hash(block)
    rows[1] = json.dumps(block, sort_keys=True, separators=(",", ":")).encode()
    write_lines(path, rows)
    report = LocalLedger(path).verify_chain()
    assert not report.ok and any("ne se rattache pas" in e for e in report.errors)


def test_deleted_or_reordered_blocks_are_detected(path):
    led = LocalLedger(path)
    fill(led, 5)
    rows = lines(path)
    write_lines(path, rows[:2] + rows[3:])                          # le bloc 2 disparaît
    assert not LocalLedger(path).verify_chain().ok
    write_lines(path, [rows[0], rows[2], rows[1], *rows[3:]])       # deux blocs échangés
    assert not LocalLedger(path).verify_chain().ok


def test_truncating_the_tail_is_invisible_to_the_chain_but_visible_to_anchoring_agents(path):
    """Limite connue d'une chaîne locale : retirer les DERNIERS blocs ne casse aucun chaînage.
    C'est pourquoi les files d'ancrage (agent) gardent la trace de ce qui a été confirmé, et pourquoi
    Fabric (réplication sur 4 organisations) apporte une garantie que le fichier local ne peut pas donner."""
    led = LocalLedger(path)
    fill(led, 5)
    write_lines(path, lines(path)[:3])
    report = LocalLedger(path).verify_chain()
    assert report.ok and report.height == 3


def test_interrupted_write_is_ignored_then_cut_before_the_next_append(path):
    led = LocalLedger(path)
    fill(led, 3)
    good = path.read_bytes()
    path.write_bytes(good + b'{"number":3,"previousHash":"abc')       # coupure pendant l'écriture du bloc 3
    fresh = LocalLedger(path)
    assert fresh.height() == 3                                          # la ligne incomplète est ignorée
    fresh.submit("Clinic4MSP", "RegisterClinicKey", [key_hex(4)])
    assert fresh.height() == 4 and fresh.verify_chain().ok
    assert b'"abc' not in path.read_bytes()


def test_outage_flag_stops_every_reader_and_writer(path):
    led = LocalLedger(path)
    fill(led, 1)
    other = LocalLedger(path)                                           # un autre processus
    led.set_down(True)
    assert other.is_down()
    with pytest.raises(LedgerUnavailable):
        other.submit("Clinic2MSP", "RegisterClinicKey", [key_hex(2)])
    with pytest.raises(LedgerUnavailable):
        other.evaluate("AuditorMSP", "GetSummary", ["fedtrace-ra"])
    led.set_down(False)
    other.submit("Clinic2MSP", "RegisterClinicKey", [key_hex(2)])
    assert other.height() == 2


def test_transaction_does_not_see_its_own_writes_like_fabric(path):
    led = LocalLedger(path)
    stub = _LocalStub(led, "Clinic1MSP", "tx", "2026-01-01T00:00:00.000Z")
    stub.put_state("CONTRIB:x", "{}")
    assert stub.get_state("CONTRIB:x") is None                          # lecture de l'état VALIDÉ seulement
    assert stub.writes == {"CONTRIB:x": "{}"}


def test_deterministic_with_a_fixed_clock(tmp_path):
    clock = lambda: "2026-01-01T00:00:00.000Z"
    a, b = LocalLedger(tmp_path / "a.jsonl", clock=clock), LocalLedger(tmp_path / "b.jsonl", clock=clock)
    fill(a, 3)
    fill(b, 3)
    assert a.head() == b.head()


def test_threads_writing_the_same_ledger(path):
    """Plusieurs écrivains dans le même processus (la console lance des étapes en parallèle)."""
    ledgers = [LocalLedger(path) for _ in range(4)]
    errors = []

    def work(k):
        try:
            for i in range(k * 5 + 1, k * 5 + 6):
                ledgers[k].submit(f"Clinic{i}MSP", "RegisterClinicKey", [key_hex(i)])
        except Exception as exc:          # pragma: no cover - échec visible dans l'assertion
            errors.append(exc)

    threads = [threading.Thread(target=work, args=(k,)) for k in range(4)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors
    final = LocalLedger(path)
    assert final.height() == 20 and final.verify_chain().ok


def test_processes_writing_the_same_ledger(path):
    """Les cliniques et le serveur sont des PROCESSUS distincts : le verrou de fichier sérialise leurs écritures."""
    code = (
        "import sys; sys.path.insert(0, %r)\n"
        "from anchoring.local_ledger import LocalLedger\n"
        "from tests.test_local_ledger import key_hex\n"
        "k = int(sys.argv[2]); led = LocalLedger(sys.argv[1])\n"
        "for i in range(k * 8 + 1, k * 8 + 9):\n"
        "    led.submit(f'Clinic{i}MSP', 'RegisterClinicKey', [key_hex(i)])\n"
    ) % str(ROOT)
    path.parent.mkdir(parents=True, exist_ok=True)
    procs = [subprocess.Popen([sys.executable, "-c", code, str(path), str(k)], cwd=ROOT) for k in range(4)]
    assert [p.wait(timeout=120) for p in procs] == [0, 0, 0, 0]
    final = LocalLedger(path)
    assert final.height() == 32 and final.verify_chain().ok
    assert len({b["caller"] for b in final.blocks()}) == 32


def test_stale_lock_is_recovered_and_busy_lock_times_out(tmp_path):
    lock = tmp_path / "x.lock"
    lock.write_text("123")
    old = time.time() - 120
    import os
    os.utime(lock, (old, old))
    with FileLock(lock, timeout=2, stale=30):                           # verrou abandonné : récupéré
        assert lock.exists()
    assert not lock.exists()
    lock.write_text("123")                                              # verrou récent : on attend, puis on abandonne
    with pytest.raises(LedgerUnavailable):
        FileLock(lock, timeout=0.2, stale=30).acquire()


def test_truncated_tail_is_caught_by_the_receipts_kept_by_the_actors(ws, done):
    """Retirer les derniers blocs ne casse aucun chaînage, mais les acteurs ont gardé leurs accusés de réception."""
    from anchoring.crosscheck import crosscheck
    from services.provenance import AuditReport, check_chain
    assert crosscheck(ws, done.backend)["problems"] == [] and crosscheck(ws, done.backend)["checked"] == 27
    rows = lines(ws.ledger_path)
    write_lines(ws.ledger_path, rows[:-3])                                # on retire les 3 derniers blocs
    backend = LocalLedger(ws.ledger_path)
    assert backend.verify_chain().ok                                       # la chaîne seule ne voit rien...
    report = AuditReport("x")
    assert check_chain(report, backend, ws) is False                       # ...le recoupement, si
    assert any(c.id == "receipts" and not c.ok for c in report.checks)
    assert "tronquée" in report.checks[-1].detail


def test_resealed_block_with_a_stale_tx_id_is_caught_by_the_chain_itself(ws, done):
    """Modifier un bloc et recalculer son empreinte ne suffit plus : l'identifiant de transaction se dérive du contenu."""
    from anchoring.local_ledger import block_hash
    rows = lines(ws.ledger_path)
    last = json.loads(rows[-1])
    last["args"][-1] += " "                                                # contenu modifié, identifiant conservé
    last["hash"] = block_hash(last)                                        # bloc re-scellé : le hachage est cohérent
    rows[-1] = json.dumps(last, sort_keys=True, separators=(",", ":")).encode()
    write_lines(ws.ledger_path, rows)
    report = LocalLedger(ws.ledger_path).verify_chain()
    assert not report.ok and report.first_bad_block == last["number"]
    assert "identifiant de transaction" in " ".join(report.errors)
    with pytest.raises(LedgerCorrupted):
        LocalLedger(ws.ledger_path).evaluate("AggregatorMSP", "GetSummary", [ws.federation])


def test_fully_recomputed_chain_is_still_caught_by_the_receipts_of_the_actors(ws, done):
    """Pire cas : on modifie une contribution puis on recalcule TOUTE la chaîne (hachages ET identifiants). La chaîne est
    parfaitement cohérente... mais ni la clinique ni l'agrégateur ne reconnaissent plus leurs transactions."""
    from anchoring.crosscheck import crosscheck
    from anchoring.local_ledger import GENESIS_HASH, block_hash, derive_tx_id
    blocks = [json.loads(r) for r in lines(ws.ledger_path)]
    i = next(k for k, b in enumerate(blocks) if b["function"] == "AnchorContribution" and k > 5)
    blocks[i]["args"][3] = str(int(blocks[i]["args"][3]) + 1)              # le nombre d'échantillons déclaré est gonflé
    prev = blocks[i - 1]["hash"] if i else GENESIS_HASH
    for b in blocks[i:]:
        b["previousHash"] = prev
        b["txId"] = derive_tx_id(b["number"], prev, b["caller"], b["function"], b["args"])
        b["hash"] = block_hash(b)
        prev = b["hash"]
    write_lines(ws.ledger_path, [json.dumps(b, sort_keys=True, separators=(",", ":")).encode() for b in blocks])
    backend = LocalLedger(ws.ledger_path)
    assert backend.verify_chain().ok                                       # la chaîne seule ne voit rien...
    problems = crosscheck(ws, backend)["problems"]
    assert len(problems) >= len(blocks) - i - 3 and all("réécrite" in p for p in problems)   # ...les accusés de réception, si


def test_tx_id_is_derived_from_the_content_and_the_whole_history(ws, done):
    from anchoring.local_ledger import derive_tx_id
    for b in done.backend.blocks():
        assert b["txId"] == derive_tx_id(b["number"], b["previousHash"], b["caller"], b["function"], b["args"])
    a = derive_tx_id(1, "0" * 64, "Clinic1MSP", "AnchorContribution", ["x", 1])
    assert a == derive_tx_id(1, "0" * 64, "Clinic1MSP", "AnchorContribution", ["x", "1"])     # entiers ou textes : même identifiant
    assert a != derive_tx_id(1, "1" * 64, "Clinic1MSP", "AnchorContribution", ["x", 1])       # dépend de tout ce qui précède
