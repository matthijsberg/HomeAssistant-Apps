from __future__ import annotations

import os
from pathlib import Path

from harness.slicer import (
    MAX_FILE_BYTES,
    TRUNCATION_MARKER,
    extract_code_slice,
    extract_diff_slices,
)


def test_python_single_file_caller_callee_and_decorators(tmp_path: Path) -> None:
    app_py = tmp_path / "app.py"
    app_py.write_text(
        '''import subprocess

def sanitize_arg(val: str) -> str:
    return val.strip()

def log_audit(msg: str) -> None:
    print(msg)

@app.post(
    "/api/exec",
    tags=["admin"],
)
@require_auth
def run_command(user_input: str) -> str:
    clean = sanitize_arg(user_input)
    log_audit(clean)
    return subprocess.check_output(clean, shell=True).decode()

def api_entry(payload: dict) -> str:
    return run_command(payload["cmd"])
''',
        encoding="utf-8",
    )

    # Line 17 is inside run_command (subprocess.check_output)
    res = extract_code_slice(tmp_path, "app.py", start_line=17)

    assert res["file"] == "app.py"
    assert res["symbol"] == "run_command"
    assert res["truncated"] is False
    assert res["redactions"] == 0
    assert len(res["decorators"]) == 2
    assert '@app.post(\n    "/api/exec",\n    tags=["admin"],\n)' in res["decorators"][0]
    assert res["decorators"][1] == "@require_auth"
    assert res["callees"] == ["app.py:sanitize_arg", "app.py:log_audit"]
    assert res["callers"] == ["app.py:api_entry"]

    text = res["slice_text"]
    assert "--- TARGET app.py:run_command" in text
    assert "--- DECORATORS ---" in text
    assert "--- CALLEES ---" in text
    assert "--- CALLERS ---" in text
    assert "def sanitize_arg" in text
    assert "def log_audit" in text
    assert "def api_entry" in text

    # Hitting a decorator line directly should still resolve run_command
    dec_res = extract_code_slice(tmp_path, "app.py", start_line=13)
    assert dec_res["symbol"] == "run_command"
    assert "@require_auth" in dec_res["decorators"]


def test_python_multifile_caller_callee_and_skip_dirs(tmp_path: Path) -> None:
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "executor.py").write_text(
        '''def run_shell(cmd: str) -> str:
    return f"ran:{cmd}"
''',
        encoding="utf-8",
    )
    (tmp_path / "pkg" / "service.py").write_text(
        '''from pkg.executor import run_shell as exec_cmd

async def process_job(job_cmd: str) -> str:
    return exec_cmd(job_cmd)
''',
        encoding="utf-8",
    )
    (tmp_path / "routes.py").write_text(
        '''from pkg.service import process_job

async def handle_http(req: dict) -> str:
    return await process_job(req["cmd"])
''',
        encoding="utf-8",
    )
    # Caller inside SKIP_HASH_DIRS (.venv) must be ignored
    venv_dir = tmp_path / ".venv" / "lib"
    venv_dir.mkdir(parents=True)
    (venv_dir / "ignored.py").write_text(
        '''def venv_caller():
    return process_job("nope")
''',
        encoding="utf-8",
    )

    res = extract_code_slice(tmp_path, "pkg/service.py", start_line=4)

    assert res["file"] == "pkg/service.py"
    assert res["symbol"] == "process_job"
    assert res["callees"] == ["pkg/executor.py:run_shell"]
    assert res["callers"] == ["routes.py:handle_http"]
    assert "venv_caller" not in res["slice_text"]
    assert "def run_shell" in res["slice_text"]
    assert "async def handle_http" in res["slice_text"]


def test_python_innermost_method_and_cap_of_three(tmp_path: Path) -> None:
    (tmp_path / "helpers.py").write_text(
        "\n".join(f"def callee_{i}():\n    return {i}\n" for i in range(5)),
        encoding="utf-8",
    )
    (tmp_path / "callers.py").write_text(
        "\n".join(f"def caller_{i}(svc):\n    return svc.execute()\n" for i in range(5)),
        encoding="utf-8",
    )
    (tmp_path / "worker.py").write_text(
        '''from helpers import callee_0, callee_1, callee_2, callee_3, callee_4

class Worker:
    def execute(self):
        callee_0()
        callee_1()
        callee_2()
        callee_3()
        callee_4()
        return True
''',
        encoding="utf-8",
    )

    # Line 7 is inside Worker.execute (innermost inside ClassDef Worker)
    res = extract_code_slice(tmp_path, "worker.py", start_line=7)
    assert res["symbol"] == "Worker.execute"
    assert len(res["callees"]) == 3
    assert len(res["callers"]) == 3

    # Line 3 is on ClassDef Worker outside execute
    cls_res = extract_code_slice(tmp_path, "worker.py", start_line=3)
    assert cls_res["symbol"] == "Worker"


def test_python_module_level_and_syntax_error_fallback(tmp_path: Path) -> None:
    lines = [f"VAL_{i} = {i}" for i in range(1, 61)]
    mod_py = tmp_path / "constants.py"
    mod_py.write_text("\n".join(lines) + "\n", encoding="utf-8")

    res = extract_code_slice(tmp_path, "constants.py", start_line=30)
    assert res["symbol"] is None
    assert res["callers"] == []
    assert res["callees"] == []
    assert "VAL_10 = 10" in res["slice_text"]
    assert "VAL_50 = 50" in res["slice_text"]
    assert "VAL_5 = 5" not in res["slice_text"]

    broken_py = tmp_path / "broken.py"
    broken_py.write_text("def oops(:\n    pass\n", encoding="utf-8")
    broken_res = extract_code_slice(tmp_path, "broken.py", start_line=1)
    assert broken_res["symbol"] is None
    assert "def oops(:" in broken_res["slice_text"]


def test_non_python_js_and_bash_fallback(tmp_path: Path) -> None:
    # JS file where route header is >25 lines above target line
    js_lines = [
        "const express = require('express');",
        "const app = express();",
        "app.post('/api/deploy', async (req, res) => {",
    ]
    js_lines.extend([f"  const step_{i} = {i};" for i in range(1, 35)])
    js_lines.append("  exec(req.body.cmd);")
    js_lines.append("  res.send('ok');")
    js_lines.append("});")
    (tmp_path / "server.js").write_text("\n".join(js_lines) + "\n", encoding="utf-8")

    target_line = len(js_lines) - 2  # exec(req.body.cmd);
    js_res = extract_code_slice(tmp_path, "server.js", start_line=target_line)
    assert js_res["file"] == "server.js"
    assert js_res["symbol"] == "POST /api/deploy"
    assert "app.post('/api/deploy'" in js_res["slice_text"]
    assert "exec(req.body.cmd);" in js_res["slice_text"]

    # Bash file with function header
    sh_lines = [
        "#!/usr/bin/env bash",
        "set -euo pipefail",
        "",
        "deploy_release() {",
        '  local target="$1"',
        '  eval "$target"',
        "}",
    ]
    (tmp_path / "deploy.sh").write_text("\n".join(sh_lines) + "\n", encoding="utf-8")
    sh_res = extract_code_slice(tmp_path, "deploy.sh", start_line=6)
    assert sh_res["file"] == "deploy.sh"
    assert sh_res["symbol"] == "deploy_release"
    assert "deploy_release() {" in sh_res["slice_text"]
    assert 'eval "$target"' in sh_res["slice_text"]

    # Dockerfile header
    (tmp_path / "Dockerfile").write_text(
        "FROM python:3.11-slim AS builder\nRUN apt-get update\nUSER root\n",
        encoding="utf-8",
    )
    dk_res = extract_code_slice(tmp_path, "Dockerfile", start_line=3)
    assert dk_res["symbol"] == "FROM python:3.11-slim AS builder"
    assert "USER root" in dk_res["slice_text"]

    # YAML header
    (tmp_path / "docker-compose.yml").write_text(
        "services:\n  api:\n    image: alpine:latest\n    privileged: true\n",
        encoding="utf-8",
    )
    yml_res = extract_code_slice(tmp_path, "docker-compose.yml", start_line=4)
    assert yml_res["symbol"] == "api"
    assert "privileged: true" in yml_res["slice_text"]


def test_path_traversal_and_absolute_path_validation(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    outside = tmp_path / "outside.py"
    outside.write_text("def secret():\n    return 1\n", encoding="utf-8")

    inside = repo / "ok.py"
    inside.write_text("def fine():\n    return 2\n", encoding="utf-8")

    # Traversal relative path rejected
    trav1 = extract_code_slice(repo, "../outside.py", start_line=1)
    assert trav1["symbol"] is None
    assert trav1["slice_text"] == ""
    assert trav1["truncated"] is False
    assert trav1["redactions"] == 0

    # Absolute path outside repo rejected
    trav2 = extract_code_slice(repo, str(outside.resolve()), start_line=1)
    assert trav2["slice_text"] == ""
    assert trav2["symbol"] is None

    # Missing file rejected safely
    missing = extract_code_slice(repo, "does_not_exist.py", start_line=1)
    assert missing["slice_text"] == ""
    assert missing["symbol"] is None

    # Valid absolute path inside repo is allowed
    valid_abs = extract_code_slice(repo, str(inside.resolve()), start_line=2)
    assert valid_abs["file"] == "ok.py"
    assert valid_abs["symbol"] == "fine"
    assert "def fine" in valid_abs["slice_text"]


def test_symlink_rejection(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    real_file = repo / "real.py"
    real_file.write_text("def real_fn():\n    return 42\n", encoding="utf-8")

    # Direct symlink inside repo
    sym_file = repo / "link.py"
    os.symlink(real_file, sym_file)
    res_sym = extract_code_slice(repo, "link.py", start_line=1)
    assert res_sym["slice_text"] == ""
    assert res_sym["symbol"] is None

    # File inside symlinked directory
    real_dir = repo / "real_dir"
    real_dir.mkdir()
    (real_dir / "mod.py").write_text("def inner():\n    pass\n", encoding="utf-8")
    os.symlink(real_dir, repo / "sym_dir")
    res_dir_sym = extract_code_slice(repo, "sym_dir/mod.py", start_line=1)
    assert res_dir_sym["slice_text"] == ""
    assert res_dir_sym["symbol"] is None

    # Symlinked caller file must not be indexed during AST scan
    outside_caller = tmp_path / "ext_caller.py"
    outside_caller.write_text("def sneaked():\n    return real_fn()\n", encoding="utf-8")
    os.symlink(outside_caller, repo / "sym_caller.py")
    res_real = extract_code_slice(repo, "real.py", start_line=1)
    assert res_real["symbol"] == "real_fn"
    assert res_real["callers"] == []
    assert "sneaked" not in res_real["slice_text"]


def test_denied_path_rejection(tmp_path: Path) -> None:
    (tmp_path / "secrets.yaml").write_text("ha_token: supersecretvalue123456\n", encoding="utf-8")
    (tmp_path / ".env").write_text("API_KEY=abcdef1234567890\n", encoding="utf-8")
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "leaked.py").write_text("def leaked_caller():\n    return public_fn()\n", encoding="utf-8")
    (tmp_path / "app.py").write_text("def public_fn():\n    return 'ok'\n", encoding="utf-8")

    for denied in ("secrets.yaml", ".env", "data/leaked.py"):
        res = extract_code_slice(tmp_path, denied, start_line=1)
        assert res["symbol"] is None
        assert res["slice_text"] == ""
        assert res["truncated"] is False
        assert res["redactions"] == 0

    # Denied .py file must not show up as a caller
    pub = extract_code_slice(tmp_path, "app.py", start_line=1)
    assert pub["callers"] == []
    assert "leaked_caller" not in pub["slice_text"]


def test_oversized_file_skipped(tmp_path: Path) -> None:
    huge = tmp_path / "huge.py"
    # Strictly > 512,000 bytes
    huge.write_text("def huge_fn():\n    pass\n" + ("#" * (MAX_FILE_BYTES + 100)), encoding="utf-8")
    assert huge.stat().st_size > MAX_FILE_BYTES

    res = extract_code_slice(tmp_path, "huge.py", start_line=1)
    assert res["symbol"] is None
    assert res["slice_text"] == ""
    assert res["truncated"] is False
    assert res["redactions"] == 0

    # Oversized sibling file should also be skipped during caller scan
    small = tmp_path / "small.py"
    small.write_text("def target_fn():\n    return 1\n", encoding="utf-8")
    huge_caller = tmp_path / "huge_caller.py"
    huge_caller.write_text(
        "def giant_caller():\n    return target_fn()\n" + ("#" * (MAX_FILE_BYTES + 50)),
        encoding="utf-8",
    )
    small_res = extract_code_slice(tmp_path, "small.py", start_line=1)
    assert small_res["symbol"] == "target_fn"
    assert small_res["callers"] == []


def test_secret_redaction_and_truncation(tmp_path: Path) -> None:
    dummy_gh = "ghp_" + "A" * 36
    dummy_jwt = "eyJhbGciOi" + "J" * 20 + ".e30.sig12345"
    (tmp_path / "auth.py").write_text(
        f'''def authenticate():
    gh = "{dummy_gh}"
    jwt = "{dummy_jwt}"
    api_key = "super_secret_token_9999"
    padding = "{'X' * 1200}"
    return gh, jwt, api_key, padding
''',
        encoding="utf-8",
    )

    # Full redaction without truncation
    res = extract_code_slice(tmp_path, "auth.py", start_line=2, max_chars=6000)
    assert res["truncated"] is False
    assert res["redactions"] >= 3
    assert dummy_gh not in res["slice_text"]
    assert dummy_jwt not in res["slice_text"]
    assert "super_secret_token_9999" not in res["slice_text"]
    assert "[REDACTED_GITHUB_TOKEN]" in res["slice_text"]
    assert "[REDACTED_JWT_TOKEN]" in res["slice_text"]
    assert "[REDACTED_SECRET]" in res["slice_text"]

    # Truncation cap enforced cleanly
    trunc_res = extract_code_slice(tmp_path, "auth.py", start_line=2, max_chars=180)
    assert trunc_res["truncated"] is True
    assert len(trunc_res["slice_text"]) <= 180
    assert trunc_res["slice_text"].endswith(TRUNCATION_MARKER)
    assert dummy_gh not in trunc_res["slice_text"]
    assert dummy_jwt not in trunc_res["slice_text"]


def test_extract_diff_slices_multifile_cap_and_redaction(tmp_path: Path) -> None:
    dummy_gh = "ghp_" + "Z" * 36
    for idx in range(1, 7):
        (tmp_path / f"mod{idx}.py").write_text(
            f'''def func_{idx}():
    token = "{dummy_gh}"
    return {idx}
''',
            encoding="utf-8",
        )
    (tmp_path / "secrets.yaml").write_text("password: verysecretpassword123\n", encoding="utf-8")

    # Diff contains: deleted file (/dev/null), denied file (secrets.yaml),
    # plus 6 hunks across mod1..mod6 (only first 5 parsed hunks should be processed)
    diff_text = """diff --git a/deleted.py b/deleted.py
--- a/deleted.py
+++ /dev/null
@@ -1,2 +0,0 @@
-def gone():
-    pass
diff --git a/mod1.py b/mod1.py
--- a/mod1.py
+++ b/mod1.py
@@ -1,3 +1,3 @@
 def func_1():
+    token = "ghp_..."
     return 1
diff --git a/mod2.py b/mod2.py
--- a/mod2.py
+++ b/mod2.py
@@ -1,3 +1,3 @@
 def func_2():
     return 2
diff --git a/mod3.py b/mod3.py
--- a/mod3.py
+++ b/mod3.py
@@ -1,3 +1,3 @@
 def func_3():
     return 3
diff --git a/mod4.py b/mod4.py
--- a/mod4.py
+++ b/mod4.py
@@ -1,3 +1,3 @@
 def func_4():
     return 4
diff --git a/mod5.py b/mod5.py
--- a/mod5.py
+++ b/mod5.py
@@ -1,3 +1,3 @@
 def func_5():
     return 5
diff --git a/mod6.py b/mod6.py
--- a/mod6.py
+++ b/mod6.py
@@ -1,3 +1,3 @@
 def func_6():
     return 6
"""

    combined = extract_diff_slices(tmp_path, diff_text, max_chars=8000)
    assert "=== DIFF SLICE: mod1.py (L1-L3) ===" in combined
    assert "=== DIFF SLICE: mod5.py (L1-L3) ===" in combined
    # 6th hunk must be capped out
    assert "mod6.py" not in combined
    assert "deleted.py" not in combined
    # Secrets redacted
    assert dummy_gh not in combined
    assert "[REDACTED_GITHUB_TOKEN]" in combined

    # Denied path and traversal inside diff are silently skipped
    unsafe_diff = """--- a/secrets.yaml
+++ b/secrets.yaml
@@ -1,1 +1,1 @@
+password: verysecretpassword123
--- a/../../etc/passwd
+++ b/../../etc/passwd
@@ -1,1 +1,1 @@
+root:x:0:0
"""
    assert extract_diff_slices(tmp_path, unsafe_diff) == ""

    # Diff max_chars truncation
    capped = extract_diff_slices(tmp_path, diff_text, max_chars=250)
    assert len(capped) <= 250
    assert capped.endswith(TRUNCATION_MARKER)
    assert dummy_gh not in capped
