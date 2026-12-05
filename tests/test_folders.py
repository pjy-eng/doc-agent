"""新建案例时按公司名称找文件夹、读取全部文件；重新扫描只读取新增文件；联系人来自文件夹说明。"""
import pytest

from docagent import service
from docagent.folders import find_folders, import_folder, normalize_company, resolve_contact, resolve_folder


@pytest.fixture
def root(tmp_path, monkeypatch):
    r = tmp_path / "company_files"
    a = r / "上海恒远智能科技有限公司"
    (a / "财务").mkdir(parents=True)
    (a / "营业执照.txt").write_text("营业执照 上海恒远智能科技有限公司", "utf-8")
    (a / "财务" / "审计报告.txt").write_text("审计报告 FY2024", "utf-8")
    (a / "_联系人.txt").write_text("公司: 恒远（虚构）\n联系人: 林晓\n邮箱: lin@hengyuan.example.com\n", "utf-8")
    (a / ".DS_Store").write_bytes(b"x")
    (a / "notes.xyz").write_text("不支持的格式", "utf-8")
    (r / "北京华辰医药有限公司").mkdir()
    monkeypatch.setenv("COMPANY_FILES_DIR", str(r))
    return r


def test_normalize_strips_city_suffix_and_notes():
    assert normalize_company("上海恒远智能科技有限公司（虚构）") == normalize_company("恒远智能科技") == "恒远智能科技"


def test_find_folder_by_short_or_full_name(root):
    for q in ("恒远智能科技", "上海恒远智能科技有限公司", "恒远"):
        best = find_folders(q)[0]
        assert best["folder"] == "上海恒远智能科技有限公司" and best["file_count"] == 2, q
    assert best["contact"]["email"] == "lin@hengyuan.example.com"
    assert find_folders("完全无关的名字") == []


def test_resolve_folder_rejects_escape(root):
    with pytest.raises(ValueError):
        resolve_folder("../")


def test_import_reads_all_files_then_rescan_only_new_ones(root, store):
    c = service.create_case(store, "t")
    r1 = import_folder(store, c.case_id, "上海恒远智能科技有限公司")
    assert sorted(r1["added"]) == ["审计报告.txt", "营业执照.txt"] and r1["batch"] == "initial"
    case = store.load_case(c.case_id)
    assert case.source_folder == "上海恒远智能科技有限公司" and resolve_contact(case, store)["name"] == "林晓"
    assert import_folder(store, c.case_id, "上海恒远智能科技有限公司")["added"] == []  # 没有新文件
    (root / "上海恒远智能科技有限公司" / "关联交易说明.txt").write_text("关联交易", "utf-8")
    r3 = import_folder(store, c.case_id, "上海恒远智能科技有限公司")
    assert r3["added"] == ["关联交易说明.txt"] and r3["batch"] == "supplement-1"


def test_city_only_query_lists_candidates_without_strong_match(root):
    best = find_folders("上海")[0]
    assert best["folder"] == "上海恒远智能科技有限公司" and best["score"] < 0.7  # 只列为候选，不自动选中
    assert find_folders("广州") == []


def test_create_company_folder_stays_inside_root(root):
    from docagent.folders import create_company_folder
    p = create_company_folder("  杭州新公司有限公司 ")
    assert p == (root / "杭州新公司有限公司").resolve() and p.is_dir()
    assert create_company_folder("../外面").parent == root.resolve()  # 路径符号被去掉，不会越出资料库
    assert create_company_folder("a/b").name == "ab"
    for bad in ("_隐藏", "", "..."):
        with pytest.raises(ValueError):
            create_company_folder(bad)
