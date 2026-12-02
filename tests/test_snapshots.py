from docagent.models import RoundRecord
from docagent.storage import CaseStore
from docagent import service


def test_snapshot_roundtrip_and_missing(tmp_settings):
    store = CaseStore(tmp_settings)
    c = service.create_case(store, "快照")
    assert store.load_snapshot(c.case_id, "R_NONE") is None
    store.save_snapshot(c.case_id, "R1", {"fingerprint": "abc", "x": "中文"})
    assert store.load_snapshot(c.case_id, "R1") == {"fingerprint": "abc", "x": "中文"}


def test_round_record_persists_on_case(tmp_settings):
    store = CaseStore(tmp_settings)
    c = service.create_case(store, "轮次")
    case = store.load_case(c.case_id)
    case.rounds.append(RoundRecord(run_id="R1", batch="initial", at="2026-12-02 10:00:00", mode="demo", docs_added=["a.pdf"], summary={"facts_added": 3}))
    store.save_case(case)
    r = store.load_case(c.case_id).rounds[0]
    assert (r.run_id, r.batch, r.docs_added, r.summary) == ("R1", "initial", ["a.pdf"], {"facts_added": 3})
