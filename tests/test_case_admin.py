"""案例管理：编辑信息留痕；删除进回收站，可恢复，可永久删除。"""
import pytest

from docagent import service


def test_update_case_info_is_audited_and_validated(store):
    c = service.create_case(store, "旧名称")
    service.update_case_info(store, c.case_id, {"title": "新名称", "client_alias": "客户A", "case_id": "HACK"}, "彭同学")
    saved = store.load_case(c.case_id)
    assert saved.title == "新名称" and saved.client_alias == "客户A" and saved.case_id == c.case_id
    assert saved.reviews[-1].action == "修改案例信息" and saved.reviews[-1].actor == "彭同学"
    with pytest.raises(ValueError):
        service.update_case_info(store, c.case_id, {"title": "  "})
    with pytest.raises(Exception):
        service.update_case_info(store, c.case_id, {"target_language": "fr"})
    assert store.load_case(c.case_id).target_language == "zh"


def test_delete_moves_to_trash_and_restore_brings_it_back(store):
    c = service.create_case(store, "要删的案例")
    name = service.delete_case(store, c.case_id)
    assert not store.exists(c.case_id)
    items = service.list_trash(store)
    assert [x["case_id"] for x in items] == [c.case_id] and items[0]["title"] == "要删的案例"
    assert service.restore_case(store, name) == c.case_id and store.exists(c.case_id)
    assert service.list_trash(store) == []


def test_purge_is_permanent_and_names_are_checked(store):
    c = service.create_case(store, "永久删除")
    name = service.delete_case(store, c.case_id)
    for bad in ("../cases", "", "x/../../y-1"):
        with pytest.raises(ValueError):
            service.purge_trash(store, bad)
    service.purge_trash(store, name)
    assert service.list_trash(store) == [] and not store.exists(c.case_id)
    with pytest.raises(ValueError):
        service.restore_case(store, name)
