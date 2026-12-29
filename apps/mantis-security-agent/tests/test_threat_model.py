from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any, Dict, List

from harness.okf import query_okf_concepts, record_okf_concept
from harness.threat_model import (
    DEFAULT_HAOS_FP_RULES,
    _env_context_hash,
    _target_slug,
    apply_fp_rules,
    load_fp_rules,
    load_or_bootstrap_threat_model,
)


def test_load_fp_rules_defaults_and_yaml(tmp_path: Path):
    # Defaults only when no repo files exist
    default_rules = load_fp_rules(tmp_path)
    assert any(r["id"] == "ha-ingress-cwe939" for r in default_rules)
    assert default_rules is not DEFAULT_HAOS_FP_RULES

    # Write valid .mantis-fp-rules.yaml
    (tmp_path / ".mantis-fp-rules.yaml").write_text(
        """
rules:
  - id: allow-test-eval
    cwe: ["CWE-95", "CWE-94"]
    check_id: "python.lang.security.audit.eval*"
    path_glob: "tests/**/*.py"
    when_context_contains: ["pytest", "ci"]
    disposition: suppress
    reason: "Test fixtures intentionally invoke eval on constant inputs."
  - id: ha-internal-ssrf
    cwe: "CWE-918"
    path_glob: "src/*.py"
    disposition: info
    reason: "Targets local Supervisor endpoint."
""",
        encoding="utf-8",
    )

    rules = load_fp_rules(tmp_path)
    rule_ids = [r["id"] for r in rules]
    assert "ha-ingress-cwe939" in rule_ids
    assert "allow-test-eval" in rule_ids
    assert "ha-internal-ssrf" in rule_ids

    eval_rule = next(r for r in rules if r["id"] == "allow-test-eval")
    assert eval_rule["disposition"] == "suppress"
    assert eval_rule["cwe"] == ["CWE-95", "CWE-94"]
    assert eval_rule["path_glob"] == "tests/**/*.py"


def test_load_fp_rules_yml_fallback_and_txt(tmp_path: Path):
    (tmp_path / ".mantis-fp-rules.yml").write_text(
        """
rules:
  - id: yml-rule
    check_id: "hadolint.DL3008"
    disposition: info
    reason: "Base packages intentionally track security updates."
""",
        encoding="utf-8",
    )
    (tmp_path / ".mantis-fp-rules.txt").write_text(
        """
# Comment line should be ignored

python.lang.security.audit.dynamic-urllib-use-detected
hardcoded fixture warning
""",
        encoding="utf-8",
    )

    rules = load_fp_rules(tmp_path)
    ids = [r["id"] for r in rules]
    assert "yml-rule" in ids
    txt_rules = [r for r in rules if r["id"].startswith("txt-rule-")]
    assert len(txt_rules) == 2
    assert all(r["disposition"] == "suppress" for r in txt_rules)
    assert txt_rules[0]["check_id"] == "python.lang.security.audit.dynamic-urllib-use-detected"
    assert txt_rules[1]["check_id"] == "hardcoded fixture warning"


def test_load_fp_rules_rejects_yaml_aliases_and_malformed(tmp_path: Path):
    # YAML anchor / alias billion-laughs style payload must be rejected by _NoAnchorLoader
    (tmp_path / ".mantis-fp-rules.yaml").write_text(
        """
base: &base_rule
  id: anchor-rule
  cwe: CWE-79
  disposition: suppress
  reason: "should never load"
rules:
  - *base_rule
""",
        encoding="utf-8",
    )
    rules = load_fp_rules(tmp_path)
    assert [r["id"] for r in rules] == [r["id"] for r in DEFAULT_HAOS_FP_RULES]

    # Malformed YAML must also fail safely to defaults
    (tmp_path / ".mantis-fp-rules.yaml").write_text("rules: [unclosed: {yaml", encoding="utf-8")
    rules_malformed = load_fp_rules(tmp_path)
    assert [r["id"] for r in rules_malformed] == [r["id"] for r in DEFAULT_HAOS_FP_RULES]


def test_load_fp_rules_ignores_symlinks_and_oversize(tmp_path: Path):
    real_yaml = tmp_path / "external.yaml"
    real_yaml.write_text(
        "rules:\n  - id: from-symlink\n    cwe: CWE-79\n    disposition: suppress\n    reason: nope\n",
        encoding="utf-8",
    )
    (tmp_path / ".mantis-fp-rules.yaml").symlink_to(real_yaml)

    # Oversize .txt (> 64 KB)
    (tmp_path / ".mantis-fp-rules.txt").write_text("x\n" * 40000, encoding="utf-8")

    rules = load_fp_rules(tmp_path)
    assert [r["id"] for r in rules] == [r["id"] for r in DEFAULT_HAOS_FP_RULES]


def test_apply_fp_rules_suppress_vs_info(tmp_path: Path):
    (tmp_path / ".mantis-fp-rules.yaml").write_text(
        """
rules:
  - id: suppress-test-sql
    cwe: ["CWE-89"]
    check_id: "semgrep.sql.*"
    path_glob: "tests/**/*.py"
    disposition: suppress
    reason: "Synthetic SQL fixture in unit tests."
""",
        encoding="utf-8",
    )
    (tmp_path / ".mantis-fp-rules.txt").write_text("legacy.noise.rule\n", encoding="utf-8")
    rules = load_fp_rules(tmp_path)

    test_file = tmp_path / "tests" / "unit" / "test_db.py"
    test_file.parent.mkdir(parents=True)
    test_file.write_text("# test\n", encoding="utf-8")

    leads = [
        # 1. Matches default HAOS info rule (CWE-939 via metadata.cwe + HAOS context)
        {
            "id": "L-1",
            "title": "Dynamic urllib open",
            "file": str(tmp_path / "app" / "ha_client.py"),
            "severity": "WARNING",
            "rationale": "urllib.request.urlopen detected",
            "metadata": {"cwe": ["CWE-939: Improper Authorization in Handler for Custom URL Scheme"]},
        },
        # 2. Matches YAML suppress rule (all criteria match)
        {
            "id": "L-2",
            "check_id": "semgrep.sql.raw-format",
            "title": "Raw SQL query",
            "file": str(test_file),
            "cwe": "cwe-89",
            "severity": "HIGH",
            "rationale": "f-string SQL",
        },
        # 3. Does NOT match suppress-test-sql because path is outside tests/
        {
            "id": "L-3",
            "check_id": "semgrep.sql.raw-format",
            "title": "Raw SQL query in prod",
            "file": str(tmp_path / "app" / "db.py"),
            "cwe": "CWE-89",
            "severity": "HIGH",
            "rationale": "f-string SQL in prod",
        },
        # 4. Matches .txt rule by title substring
        {
            "id": "L-4",
            "title": "Triggered legacy.noise.rule in helper",
            "file": str(tmp_path / "app" / "helper.py"),
            "cwe": "CWE-200",
            "severity": "MEDIUM",
            "rationale": "noisy check",
        },
    ]

    active, suppressed = apply_fp_rules(
        leads,
        rules,
        env_context="Home Assistant OS Add-on behind Ingress",
        target_dir=tmp_path,
    )

    assert [l["id"] for l in active] == ["L-1", "L-3"]
    assert [l["id"] for l in suppressed] == ["L-2", "L-4"]

    # Check info disposition details on L-1
    l1 = active[0]
    assert l1["severity"] == "INFO"
    assert l1["original_severity"] == "WARNING"
    assert "[FP Rule - ha-ingress-cwe939]:" in l1["rationale"]

    # Check untouched lead L-3
    l3 = active[1]
    assert l3["severity"] == "HIGH"
    assert "original_severity" not in l3

    # Check suppress disposition details on L-2 & L-4
    l2 = suppressed[0]
    assert l2["verification"] == "dismissed_fp"
    assert l2["suppressed_by_rule"] == "suppress-test-sql"
    assert l2["dismissal_reason"] == "Synthetic SQL fixture in unit tests."
    assert l2["severity"] == "INFO"

    l4 = suppressed[1]
    assert l4["verification"] == "dismissed_fp"
    assert l4["suppressed_by_rule"] == "txt-rule-1"
    assert l4["severity"] == "INFO"


def test_default_haos_rule_requires_matching_context(tmp_path: Path):
    leads = [
        {
            "id": "L-1",
            "cwe": "CWE-939",
            "severity": "WARNING",
            "rationale": "urllib call",
        }
    ]
    active, suppressed = apply_fp_rules(
        leads,
        DEFAULT_HAOS_FP_RULES,
        env_context="Public internet CLI tool",
        target_dir=tmp_path,
    )
    assert len(suppressed) == 0
    assert len(active) == 1
    assert active[0]["severity"] == "WARNING"


def test_repo_local_precedence_over_cache_and_okf(tmp_path: Path):
    target_dir = tmp_path / "my-addon"
    target_dir.mkdir()
    cache_dir = tmp_path / "cache"
    knowledge_db = tmp_path / "knowledge.db"

    # Populate all three sources: repo-local, cache, and OKF
    (target_dir / "THREAT_MODEL.md").write_text(
        "# Repo Threat Model\n\nAuthoritative boundary.\napi_key: 'dummy_test_secret_12345'\n",
        encoding="utf-8",
    )
    slug = _target_slug(target_dir)
    cache_file = cache_dir / "threat_models" / f"{slug}.md"
    cache_file.parent.mkdir(parents=True)
    ctx_hash = _env_context_hash("")
    cache_file.write_text(
        f"<!-- mantis-tm: snapshot= ctx={ctx_hash} -->\n# Cached Threat Model\n",
        encoding="utf-8",
    )

    record_okf_concept(
        knowledge_db,
        {
            "concept_id": "tm_okf_1",
            "type": "Threat Boundary",
            "title": "OKF Boundary",
            "resource": str(target_dir.resolve()),
            "trust_tier": "human_reviewed",
            "body_markdown": "From OKF DB",
        },
    )

    llm_called = False

    def should_not_run(*args: Any, **kwargs: Any) -> Dict[str, Any]:
        nonlocal llm_called
        llm_called = True
        return {"text": "unexpected", "tokens_in": 10, "tokens_out": 5}

    # 1. Repo-local wins
    res_repo = load_or_bootstrap_threat_model(
        target_dir=target_dir,
        knowledge_db=knowledge_db,
        cache_dir=cache_dir,
        llm_cfg={"provider": "ollama", "model": "llama3"},
        llm_fn=should_not_run,
    )
    assert res_repo["source"] == "repo_local"
    assert "Authoritative boundary." in res_repo["markdown"]
    assert "dummy_test_secret_12345" not in res_repo["markdown"]
    assert "[REDACTED_SECRET]" in res_repo["markdown"]
    assert res_repo["tokens_in"] == 0
    assert res_repo["tokens_out"] == 0
    assert not llm_called

    # 2. Removing repo-local falls back to cache
    (target_dir / "THREAT_MODEL.md").unlink()
    res_cache = load_or_bootstrap_threat_model(
        target_dir=target_dir,
        knowledge_db=knowledge_db,
        cache_dir=cache_dir,
        llm_cfg={"provider": "ollama", "model": "llama3"},
        llm_fn=should_not_run,
    )
    assert res_cache["source"] == "cache"
    assert "Cached Threat Model" in res_cache["markdown"]
    assert "mantis-tm:" not in res_cache["markdown"]
    assert not llm_called

    # 3. Removing cache falls back to OKF
    cache_file.unlink()
    res_okf = load_or_bootstrap_threat_model(
        target_dir=target_dir,
        knowledge_db=knowledge_db,
        cache_dir=cache_dir,
        llm_cfg={"provider": "ollama", "model": "llama3"},
        llm_fn=should_not_run,
    )
    assert res_okf["source"] == "okf"
    assert "From OKF DB" in res_okf["markdown"]
    assert not llm_called


def test_llm_bootstrap_caches_and_stores_okf(tmp_path: Path):
    target_dir = tmp_path / "sample-addon"
    target_dir.mkdir()
    cache_dir = tmp_path / "cache"
    knowledge_db = tmp_path / "knowledge.db"

    (target_dir / "config.yaml").write_text(
        "name: Sample Addon\ningress: true\ningress_port: 8099\nhost_network: false\n",
        encoding="utf-8",
    )
    (target_dir / "README.md").write_text(
        "# Sample Addon\nExposed only via Ingress.\npassword: 'synthetic_test_password_999'\n",
        encoding="utf-8",
    )
    (target_dir / "ARCHITECTURE.md").write_text(
        "# Architecture\nFastAPI backend communicating with HA Supervisor.\n",
        encoding="utf-8",
    )
    (target_dir / "server.py").write_text(
        "@app.get('/api/health')\ndef health():\n    return {'ok': True}\n",
        encoding="utf-8",
    )

    captured: List[Dict[str, Any]] = []

    def fake_llm(prompt: str, system_instruction: str, cfg: Dict[str, Any]) -> Dict[str, Any]:
        captured.append({"prompt": prompt, "system": system_instruction, "cfg": cfg})
        return {
            "text": "## Assets\n- HA Supervisor token\n## Trust Boundaries\n- Ingress proxy\n",
            "tokens_in": 420,
            "tokens_out": 85,
        }

    res = load_or_bootstrap_threat_model(
        target_dir=target_dir,
        knowledge_db=knowledge_db,
        cache_dir=cache_dir,
        env_context="HAOS Ingress Add-on",
        llm_cfg={"provider": "gemini", "model": "gemini-2.5-flash", "api_key": "fake-unit-test-key"},
        llm_fn=fake_llm,
        snapshot_id="snap-abc123",
    )

    assert res["source"] == "bootstrapped"
    assert res["tokens_in"] == 420
    assert res["tokens_out"] == 85
    assert "HA Supervisor token" in res["markdown"]
    assert any(r["id"] == "ha-ingress-cwe939" for r in res["fp_rules"])

    # Verify prompt sent to LLM was redacted and capped <= 12 KB
    assert len(captured) == 1
    sent_prompt = captured[0]["prompt"]
    assert len(sent_prompt) <= 12 * 1024
    assert "synthetic_test_password_999" not in sent_prompt
    assert "[REDACTED_SECRET]" in sent_prompt
    assert "/api/health" in sent_prompt
    assert "FastAPI backend" in sent_prompt

    # Verify cache file was written with provenance header
    expected_ctx_hash = hashlib.sha256("HAOS Ingress Add-on".encode("utf-8")).hexdigest()[:12]
    slug = _target_slug(target_dir)
    cache_file = cache_dir / "threat_models" / f"{slug}.md"
    assert cache_file.exists()
    cache_raw = cache_file.read_text(encoding="utf-8")
    assert cache_raw.splitlines()[0] == f"<!-- mantis-tm: snapshot=snap-abc123 ctx={expected_ctx_hash} -->"
    assert "HA Supervisor token" in cache_raw

    # Verify OKF concept was recorded as Threat Boundary + unverified with snapshot_id & env_context_hash
    concepts = query_okf_concepts(knowledge_db, resource=str(target_dir.resolve()), concept_type="Threat Boundary")
    assert len(concepts) == 1
    assert concepts[0]["trust_tier"] == "unverified"
    assert concepts[0]["frontmatter"]["snapshot_id"] == "snap-abc123"
    assert concepts[0]["frontmatter"]["env_context_hash"] == expected_ctx_hash
    assert concepts[0]["frontmatter"]["target_slug"] == slug
    assert "HA Supervisor token" in concepts[0]["body_markdown"]

    # Subsequent call with matching snapshot_id and env_context hits cache without re-invoking LLM
    res_second = load_or_bootstrap_threat_model(
        target_dir=target_dir,
        knowledge_db=knowledge_db,
        cache_dir=cache_dir,
        env_context="HAOS Ingress Add-on",
        llm_cfg={"provider": "gemini", "model": "gemini-2.5-flash", "api_key": "fake-unit-test-key"},
        llm_fn=fake_llm,
        snapshot_id="snap-abc123",
    )
    assert res_second["source"] == "cache"
    assert "mantis-tm:" not in res_second["markdown"]
    assert "HA Supervisor token" in res_second["markdown"]
    assert len(captured) == 1


def test_deterministic_surface_fallback_without_llm_or_on_llm_error(tmp_path: Path):
    target_dir = tmp_path / "offline-addon"
    target_dir.mkdir()
    cache_dir = tmp_path / "cache"
    knowledge_db = tmp_path / "knowledge.db"

    (target_dir / "config.yaml").write_text(
        "name: Offline Addon\nhost_network: true\ningress: false\n",
        encoding="utf-8",
    )
    (target_dir / "app.py").write_text(
        "@app.post('/api/run')\ndef run():\n    return {}\n",
        encoding="utf-8",
    )

    # No llm_fn / unconfigured llm_cfg
    res = load_or_bootstrap_threat_model(
        target_dir=target_dir,
        knowledge_db=knowledge_db,
        cache_dir=cache_dir,
        env_context="HAOS local",
        llm_cfg={"provider": "gemini", "api_key": ""},
        llm_fn=None,
    )
    assert res["source"] == "deterministic_surface"
    assert res["tokens_in"] == 0
    assert res["tokens_out"] == 0
    assert "host_network_exposed_routes" in res["markdown"]
    assert "/api/run" in res["markdown"]

    # Raising llm_fn fails open to deterministic_surface
    def failing_llm(*args: Any, **kwargs: Any) -> Dict[str, Any]:
        raise RuntimeError("simulated provider outage")

    res_fail = load_or_bootstrap_threat_model(
        target_dir=target_dir,
        knowledge_db=knowledge_db,
        cache_dir=cache_dir,
        llm_cfg={"provider": "ollama", "model": "llama3"},
        llm_fn=failing_llm,
    )
    assert res_fail["source"] == "deterministic_surface"
    assert "offline-addon" in res_fail["markdown"]
    assert "host_network_exposed_routes" in res_fail["markdown"]


def test_symlink_threat_model_ignored_and_okf_architecture_summary(tmp_path: Path):
    target_dir = tmp_path / "sym-addon"
    target_dir.mkdir()
    cache_dir = tmp_path / "cache"
    knowledge_db = tmp_path / "knowledge.db"

    external_tm = tmp_path / "outside.md"
    external_tm.write_text("# Should Not Be Read\n", encoding="utf-8")
    (target_dir / "THREAT_MODEL.md").symlink_to(external_tm)

    record_okf_concept(
        knowledge_db,
        {
            "concept_id": "arch_sym_1",
            "type": "Architecture Summary",
            "title": "Sym Addon Architecture",
            "resource": str(target_dir.resolve()),
            "trust_tier": "machine_confirmed",
            "body_markdown": "Runs behind HA Ingress with read-only mounts.",
        },
    )

    res = load_or_bootstrap_threat_model(
        target_dir=target_dir,
        knowledge_db=knowledge_db,
        cache_dir=cache_dir,
    )
    assert res["source"] == "okf"
    assert "Should Not Be Read" not in res["markdown"]
    assert "Runs behind HA Ingress" in res["markdown"]


def test_changed_snapshot_id_invalidates_cache_and_unverified_okf(tmp_path: Path):
    target_dir = tmp_path / "snap-addon"
    target_dir.mkdir()
    cache_dir = tmp_path / "cache"
    knowledge_db = tmp_path / "knowledge.db"
    (target_dir / "app.py").write_text("@app.get('/ping')\ndef ping():\n    return 'ok'\n", encoding="utf-8")

    calls: List[str] = []

    def fake_llm(prompt: str, system_instruction: str, cfg: Dict[str, Any]) -> Dict[str, Any]:
        call_num = len(calls) + 1
        calls.append(prompt)
        return {
            "text": f"## Assets\n- Bootstrap version {call_num}\n",
            "tokens_in": 100,
            "tokens_out": 20,
        }

    llm_cfg = {"provider": "ollama", "model": "llama3"}

    # Initial bootstrap under snap-v1
    res1 = load_or_bootstrap_threat_model(
        target_dir=target_dir,
        knowledge_db=knowledge_db,
        cache_dir=cache_dir,
        env_context="HAOS Ingress",
        llm_cfg=llm_cfg,
        llm_fn=fake_llm,
        snapshot_id="snap-v1",
    )
    assert res1["source"] == "bootstrapped"
    assert "Bootstrap version 1" in res1["markdown"]
    assert len(calls) == 1

    # Same snapshot_id hits cache
    res1_cached = load_or_bootstrap_threat_model(
        target_dir=target_dir,
        knowledge_db=knowledge_db,
        cache_dir=cache_dir,
        env_context="HAOS Ingress",
        llm_cfg=llm_cfg,
        llm_fn=fake_llm,
        snapshot_id="snap-v1",
    )
    assert res1_cached["source"] == "cache"
    assert "Bootstrap version 1" in res1_cached["markdown"]
    assert len(calls) == 1

    # Changed snapshot_id invalidates BOTH cache and unverified OKF -> re-bootstraps
    res2 = load_or_bootstrap_threat_model(
        target_dir=target_dir,
        knowledge_db=knowledge_db,
        cache_dir=cache_dir,
        env_context="HAOS Ingress",
        llm_cfg=llm_cfg,
        llm_fn=fake_llm,
        snapshot_id="snap-v2",
    )
    assert res2["source"] == "bootstrapped"
    assert "Bootstrap version 2" in res2["markdown"]
    assert len(calls) == 2

    # Removing cache file: snap-v2 hits fresh unverified OKF, snap-v3 skips stale unverified OKF
    cache_file = cache_dir / "threat_models" / f"{_target_slug(target_dir)}.md"
    cache_file.unlink()

    res2_okf = load_or_bootstrap_threat_model(
        target_dir=target_dir,
        knowledge_db=knowledge_db,
        cache_dir=cache_dir,
        env_context="HAOS Ingress",
        snapshot_id="snap-v2",
    )
    assert res2_okf["source"] == "okf"
    assert "Bootstrap version 2" in res2_okf["markdown"]

    res3_det = load_or_bootstrap_threat_model(
        target_dir=target_dir,
        knowledge_db=knowledge_db,
        cache_dir=cache_dir,
        env_context="HAOS Ingress",
        snapshot_id="snap-v3",
    )
    assert res3_det["source"] == "deterministic_surface"
    assert "Bootstrap version 2" not in res3_det["markdown"]

    # Human-reviewed OKF concept remains valid across snapshot changes
    record_okf_concept(
        knowledge_db,
        {
            "concept_id": "human_tm_snap_addon",
            "type": "Threat Boundary",
            "title": "Human Reviewed Boundary",
            "resource": str(target_dir.resolve()),
            "trust_tier": "human_reviewed",
            "body_markdown": "Verified human architecture notes.",
        },
    )
    res_human = load_or_bootstrap_threat_model(
        target_dir=target_dir,
        knowledge_db=knowledge_db,
        cache_dir=cache_dir,
        env_context="HAOS Ingress",
        snapshot_id="snap-v99",
    )
    assert res_human["source"] == "okf"
    assert "Verified human architecture notes." in res_human["markdown"]
    assert "Bootstrap version 2" not in res_human["markdown"]


def test_changed_env_context_invalidates_cache_and_unverified_okf(tmp_path: Path):
    target_dir = tmp_path / "ctx-addon"
    target_dir.mkdir()
    cache_dir = tmp_path / "cache"
    knowledge_db = tmp_path / "knowledge.db"

    calls: List[str] = []

    def fake_llm(prompt: str, system_instruction: str, cfg: Dict[str, Any]) -> Dict[str, Any]:
        call_num = len(calls) + 1
        calls.append(prompt)
        return {
            "text": f"## Auth\n- Context model {call_num}\n",
            "tokens_in": 90,
            "tokens_out": 25,
        }

    llm_cfg = {"provider": "ollama", "model": "llama3"}

    res1 = load_or_bootstrap_threat_model(
        target_dir=target_dir,
        knowledge_db=knowledge_db,
        cache_dir=cache_dir,
        env_context="HAOS Ingress Add-on",
        llm_cfg=llm_cfg,
        llm_fn=fake_llm,
        snapshot_id="snap-same",
    )
    assert res1["source"] == "bootstrapped"
    assert len(calls) == 1

    # Equivalent env_context (differing only in surrounding whitespace) hits cache
    res1_ws = load_or_bootstrap_threat_model(
        target_dir=target_dir,
        knowledge_db=knowledge_db,
        cache_dir=cache_dir,
        env_context="  HAOS Ingress Add-on  ",
        llm_cfg=llm_cfg,
        llm_fn=fake_llm,
        snapshot_id="snap-same",
    )
    assert res1_ws["source"] == "cache"
    assert len(calls) == 1

    # Changed env_context with same snapshot_id invalidates cache & unverified OKF
    res2 = load_or_bootstrap_threat_model(
        target_dir=target_dir,
        knowledge_db=knowledge_db,
        cache_dir=cache_dir,
        env_context="Public internet exposed API",
        llm_cfg=llm_cfg,
        llm_fn=fake_llm,
        snapshot_id="snap-same",
    )
    assert res2["source"] == "bootstrapped"
    assert "Context model 2" in res2["markdown"]
    assert len(calls) == 2

    # Legacy cache file without provenance header is treated as stale
    cache_file = cache_dir / "threat_models" / f"{_target_slug(target_dir)}.md"
    cache_file.write_text("# Untrusted legacy cache without header\n", encoding="utf-8")
    res_legacy = load_or_bootstrap_threat_model(
        target_dir=target_dir,
        knowledge_db=knowledge_db,
        cache_dir=cache_dir,
        env_context="Public internet exposed API",
        snapshot_id="snap-same",
    )
    # Falls through stale cache to fresh unverified OKF (not the legacy cache)
    assert res_legacy["source"] == "okf"
    assert "Untrusted legacy cache" not in res_legacy["markdown"]
    assert "Context model 2" in res_legacy["markdown"]


def test_shared_basename_targets_do_not_collide(tmp_path: Path):
    target_a = tmp_path / "a" / "app"
    target_b = tmp_path / "b" / "app"
    target_a.mkdir(parents=True)
    target_b.mkdir(parents=True)
    cache_dir = tmp_path / "cache"
    knowledge_db = tmp_path / "knowledge.db"

    assert _target_slug(target_a) != _target_slug(target_b)

    # Record verified OKF concept for /a/app and an ambiguous bare-basename "app" concept
    record_okf_concept(
        knowledge_db,
        {
            "concept_id": "tm_target_a",
            "type": "Threat Boundary",
            "title": "Repo A Boundary",
            "resource": str(target_a.resolve()),
            "trust_tier": "human_reviewed",
            "body_markdown": "Secret architecture for repo A only.",
        },
    )
    record_okf_concept(
        knowledge_db,
        {
            "concept_id": "tm_bare_app",
            "type": "Architecture Summary",
            "title": "Bare App Basename",
            "resource": "app",
            "trust_tier": "human_reviewed",
            "body_markdown": "Ambiguous bare-basename entry must never match.",
        },
    )

    # Write cache for /a/app
    ctx_hash = _env_context_hash("HAOS")
    cache_a = cache_dir / "threat_models" / f"{_target_slug(target_a)}.md"
    cache_a.parent.mkdir(parents=True, exist_ok=True)
    cache_a.write_text(
        f"<!-- mantis-tm: snapshot=snap-1 ctx={ctx_hash} -->\n# Cached Repo A\n",
        encoding="utf-8",
    )

    # /a/app hits its own cache
    res_a = load_or_bootstrap_threat_model(
        target_dir=target_a,
        knowledge_db=knowledge_db,
        cache_dir=cache_dir,
        env_context="HAOS",
        snapshot_id="snap-1",
    )
    assert res_a["source"] == "cache"
    assert "Cached Repo A" in res_a["markdown"]

    # /b/app must NOT collide with /a/app cache, /a/app OKF, or bare basename "app" OKF
    res_b = load_or_bootstrap_threat_model(
        target_dir=target_b,
        knowledge_db=knowledge_db,
        cache_dir=cache_dir,
        env_context="HAOS",
        snapshot_id="snap-1",
    )
    assert res_b["source"] == "deterministic_surface"
    assert "Cached Repo A" not in res_b["markdown"]
    assert "Secret architecture for repo A only." not in res_b["markdown"]
    assert "Ambiguous bare-basename entry" not in res_b["markdown"]


def test_logical_target_dir_identity_for_frozen_snapshot(tmp_path: Path):
    logical_dir = tmp_path / "repos" / "my-addon"
    logical_dir.mkdir(parents=True)

    snap_dir_1 = tmp_path / "frozen" / "job-1-snapshot"
    snap_dir_2 = tmp_path / "frozen" / "job-2-snapshot"
    snap_dir_1.mkdir(parents=True)
    snap_dir_2.mkdir(parents=True)

    for snap_dir in (snap_dir_1, snap_dir_2):
        (snap_dir / "config.yaml").write_text(
            "name: My Addon\ningress: true\ningress_port: 8080\n",
            encoding="utf-8",
        )
        (snap_dir / "README.md").write_text("# My Addon\nFrozen snapshot readme.\n", encoding="utf-8")
        (snap_dir / ".mantis-fp-rules.yaml").write_text(
            "rules:\n  - id: frozen-fp\n    cwe: CWE-79\n    disposition: info\n    reason: from snapshot\n",
            encoding="utf-8",
        )

    cache_dir = tmp_path / "cache"
    knowledge_db = tmp_path / "knowledge.db"

    calls: List[str] = []

    def fake_llm(prompt: str, system_instruction: str, cfg: Dict[str, Any]) -> Dict[str, Any]:
        calls.append(prompt)
        return {
            "text": "## Assets\n- Frozen snapshot derived threat model\n",
            "tokens_in": 150,
            "tokens_out": 40,
        }

    llm_cfg = {"provider": "ollama", "model": "llama3"}

    # 1. Bootstrap from frozen snap_dir_1 keyed on logical_dir
    res1 = load_or_bootstrap_threat_model(
        target_dir=snap_dir_1,
        knowledge_db=knowledge_db,
        cache_dir=cache_dir,
        env_context="HAOS Ingress",
        llm_cfg=llm_cfg,
        llm_fn=fake_llm,
        snapshot_id="snap-frozen-1",
        logical_target_dir=logical_dir,
    )
    assert res1["source"] == "bootstrapped"
    assert len(calls) == 1
    assert "Target: my-addon" in calls[0]
    assert "Frozen snapshot readme." in calls[0]
    assert any(r["id"] == "frozen-fp" for r in res1["fp_rules"])

    logical_slug = _target_slug(logical_dir)
    snap_slug = _target_slug(snap_dir_1)
    assert (cache_dir / "threat_models" / f"{logical_slug}.md").exists()
    assert not (cache_dir / "threat_models" / f"{snap_slug}.md").exists()

    concepts = query_okf_concepts(knowledge_db, concept_type="Threat Boundary")
    assert len(concepts) == 1
    assert concepts[0]["resource"] == str(logical_dir.resolve())
    assert concepts[0]["frontmatter"]["target_slug"] == logical_slug
    assert concepts[0]["frontmatter"]["snapshot_id"] == "snap-frozen-1"
    assert concepts[0]["frontmatter"]["env_context_hash"] == _env_context_hash("HAOS Ingress")

    # 2. Second run against a DIFFERENT frozen dir snap_dir_2 with SAME logical_target_dir hits cache
    res2 = load_or_bootstrap_threat_model(
        target_dir=snap_dir_2,
        knowledge_db=knowledge_db,
        cache_dir=cache_dir,
        env_context="HAOS Ingress",
        llm_cfg=llm_cfg,
        llm_fn=fake_llm,
        snapshot_id="snap-frozen-1",
        logical_target_dir=logical_dir,
    )
    assert res2["source"] == "cache"
    assert "Frozen snapshot derived threat model" in res2["markdown"]
    assert len(calls) == 1

    # 3. Deleting cache falls back to OKF keyed on logical_target_dir
    (cache_dir / "threat_models" / f"{logical_slug}.md").unlink()
    res3 = load_or_bootstrap_threat_model(
        target_dir=snap_dir_2,
        knowledge_db=knowledge_db,
        cache_dir=cache_dir,
        env_context="HAOS Ingress",
        llm_cfg=llm_cfg,
        llm_fn=fake_llm,
        snapshot_id="snap-frozen-1",
        logical_target_dir=logical_dir,
    )
    assert res3["source"] == "okf"
    assert "Frozen snapshot derived threat model" in res3["markdown"]
    assert "# Threat Model (OKF): my-addon" in res3["markdown"]
    assert len(calls) == 1

    # 4. Repo-local THREAT_MODEL.md is read from frozen target_dir (snap_dir_2), not logical_dir
    (logical_dir / "THREAT_MODEL.md").write_text("# Logical Dir Copy (must not be read)\n", encoding="utf-8")
    (snap_dir_2 / "THREAT_MODEL.md").write_text("# Frozen Snapshot Threat Model\n", encoding="utf-8")
    res4 = load_or_bootstrap_threat_model(
        target_dir=snap_dir_2,
        knowledge_db=knowledge_db,
        cache_dir=cache_dir,
        env_context="HAOS Ingress",
        snapshot_id="snap-frozen-1",
        logical_target_dir=logical_dir,
    )
    assert res4["source"] == "repo_local"
    assert "Frozen Snapshot Threat Model" in res4["markdown"]
    assert "Logical Dir Copy" not in res4["markdown"]


def test_llm_bootstrap_empty_text_and_cache_write_oserror_preserve_billed_tokens(tmp_path: Path, monkeypatch):
    # Case 1: LLM returns empty text with non-zero billed tokens -> deterministic fallback preserves tokens
    target_empty = tmp_path / "empty_resp_repo"
    target_empty.mkdir()
    (target_empty / "config.yaml").write_text("name: EmptyResp\ningress: true\n", encoding="utf-8")

    def empty_text_llm(prompt: str, system_instruction: str, cfg: Dict[str, Any]) -> Dict[str, Any]:
        return {"text": "   ", "tokens_in": 410, "tokens_out": 25}

    res_empty = load_or_bootstrap_threat_model(
        target_dir=target_empty,
        knowledge_db=tmp_path / "kb_empty.db",
        cache_dir=tmp_path / "cache_empty",
        env_context="HAOS",
        llm_cfg={"provider": "ollama", "model": "llama3"},
        llm_fn=empty_text_llm,
        snapshot_id="snap-empty-1",
    )
    assert res_empty["source"] == "deterministic_surface"
    assert res_empty["tokens_in"] == 410
    assert res_empty["tokens_out"] == 25

    # Case 2: LLM returns valid markdown, but writing cache file raises OSError -> preserves billed tokens
    target_err = tmp_path / "cache_err_repo"
    target_err.mkdir()
    (target_err / "config.yaml").write_text("name: CacheErr\ningress: true\n", encoding="utf-8")
    cache_dir = tmp_path / "cache_err"

    def valid_llm(prompt: str, system_instruction: str, cfg: Dict[str, Any]) -> Dict[str, Any]:
        return {"text": "## Assets\n- Valid model\n", "tokens_in": 520, "tokens_out": 95}

    real_write_text = Path.write_text

    def fail_cache_write(self: Path, data: str, *args, **kwargs):
        if "threat_models" in self.parts:
            raise OSError("Read-only cache filesystem")
        return real_write_text(self, data, *args, **kwargs)

    monkeypatch.setattr(Path, "write_text", fail_cache_write)

    res_err = load_or_bootstrap_threat_model(
        target_dir=target_err,
        knowledge_db=tmp_path / "kb_err.db",
        cache_dir=cache_dir,
        env_context="HAOS",
        llm_cfg={"provider": "ollama", "model": "llama3"},
        llm_fn=valid_llm,
        snapshot_id="snap-err-1",
    )
    assert res_err["source"] == "deterministic_surface"
    assert res_err["tokens_in"] == 520
    assert res_err["tokens_out"] == 95

