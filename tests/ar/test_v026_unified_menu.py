from pathlib import Path
import json
ROOT=Path(__file__).resolve().parents[2]

def test_single_primary_command():
    assert [p.name for p in ROOT.glob("*.command")] == ["LLM_AR.command"]
    shell=(ROOT/"LLM_AR.command").read_text()
    menu=(ROOT/"hermes_cli/ar_commands.py").read_text()
    assert "hermes ar menu" in shell
    # Menu numbers may grow; assert the discoverable first-run surface stays present.
    for label in (
        "本機快速 Runtime",
        "受保護安裝",
        "修復／更新",
        "設定模型",
        "設定 embedding 模型",
        "向量 RAG 狀態／同步／重建",
        "驗證框架",
        "解除安裝",
        "local-setup",
    ):
        assert label in menu

def test_manifest_v025_features():
    d=json.loads((ROOT/"LLM_AR_MANIFEST.json").read_text())
    # Invariant: package metadata stays self-consistent (not a frozen version snapshot).
    assert d["ar_version"] == d["architecture_version"]
    assert d["ar_version"]
    assert d["product_name"]=="LLM A.R."
    assert d["unified_menu"]["entrypoint"].startswith("hermes ar")
    assert "local_setup_venv" in d["unified_menu"]["options"]
    assert d["finder_compatibility_entrypoint"]=="LLM_AR.command -> hermes ar menu"

def test_uninstall_export_and_cleanup_contracts():
    text=(ROOT/"tools/uninstall_llm_ar.sh").read_text()
    assert "匯出記憶資料庫" in text
    assert "DELETE LLM A.R." in text
    for token in ("LLM_AR_INSTALL_DIR","LLM_AR_RUNTIME_ROOT","LLM_AR_WORKSPACE","LLM_AR_GLOBAL_STATE_DIR","LaunchAgents"):
        assert token in text

def test_embedding_configurator_probes_embeddings():
    text=(ROOT/"tools/configure_embedding.py").read_text()
    assert "/embeddings" in text
    assert "dimensions" in text
    assert "llm-ar.embedding.v0.2.8" in text

def test_unified_menu_is_a_thin_local_first_shell():
    text=(ROOT/"LLM_AR.command").read_text()
    assert 'if [ -x "$SCRIPT_DIR/hermes" ]' in text
    assert 'exec "$SCRIPT_DIR/hermes" ar menu' in text
    assert 'exec hermes ar menu' in text
    assert "tools/admin_manage_llm_ar.sh" not in text

def test_repair_update_migrates_prior_025_install():
    text=(ROOT/'tools/install_protected_macos.sh').read_text()
    assert 'LEGACY_MIGRATION=1' in text
    assert 'recover_from_manifest_candidates' in text
    assert 'recover_from_gateway_plist' in text
    assert '修復／更新無法驗證既有拓撲' in text


def test_retired_product_name_removed_from_package():
    retired='M2'+'AB'
    for path in ROOT.rglob('*'):
        assert retired not in path.name
        if not path.is_file() or path.stat().st_size > 2_000_000:
            continue
        if path.suffix.lower() in {'.png','.jpg','.jpeg','.gif','.pdf','.zip','.pyc','.sqlite','.db'}:
            continue
        try:
            assert retired not in path.read_text(encoding='utf-8')
        except UnicodeDecodeError:
            pass
