# ========= Copyright 2023-2024 @ CAMEL-AI.org. All Rights Reserved. =========
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
# ========= Copyright 2023-2024 @ CAMEL-AI.org. All Rights Reserved. =========
# ========= Copyright 2023-2024 @ CAMEL-AI.org. All Rights Reserved. =========
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
# ========= Copyright 2023-2024 @ CAMEL-AI.org. All Rights Reserved. =========
import importlib.util
import os
import sys
import types
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent
OWL_DIR = REPO_ROOT / "owl"


def _load_webapp_module(monkeypatch, tmp_path, filename: str):
    """Load an owl webapp module hermetically with lightweight stubs."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".env").write_text("", encoding="utf-8")

    # Ensure owl/ is importable as both top-level (for `from env_security import ...`)
    # and package-level, while stubbing heavy runtime deps (`gradio`, `utils`).
    monkeypatch.syspath_prepend(str(OWL_DIR))
    monkeypatch.syspath_prepend(str(REPO_ROOT))

    fake_utils = types.ModuleType("utils")
    fake_utils.run_society = lambda *a, **kw: ("", [], {})
    monkeypatch.setitem(sys.modules, "utils", fake_utils)

    fake_gradio = types.ModuleType("gradio")
    monkeypatch.setitem(sys.modules, "gradio", fake_gradio)

    mod_name = f"_test_{Path(filename).stem}"
    spec = importlib.util.spec_from_file_location(mod_name, OWL_DIR / filename)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "find_dotenv", lambda *a, **kw: str(tmp_path / ".env"))
    module.WEB_FRONTEND_ENV_VARS.clear()
    return module


@pytest.mark.parametrize("webapp_file", ["webapp.py", "webapp_zh.py", "webapp_jp.py"])
def test_update_env_table_masks_secrets_and_hides_non_allowlisted_vars(
    monkeypatch, tmp_path, webapp_file
):
    secret = "sk-live-super-secret-value-1234567890"
    monkeypatch.setenv("OPENAI_API_KEY", secret)
    monkeypatch.setenv("GITHUB_TOKEN", "ghp_should_never_be_exposed")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "aws_should_never_be_exposed")

    webapp = _load_webapp_module(monkeypatch, tmp_path, webapp_file)
    rows = webapp.update_env_table()
    rows_by_key = {row[0]: row[1] for row in rows}

    assert "OPENAI_API_KEY" in rows_by_key
    assert rows_by_key["OPENAI_API_KEY"] != secret
    assert secret not in rows_by_key["OPENAI_API_KEY"]
    assert rows_by_key["OPENAI_API_KEY"] == "********"
    assert "GITHUB_TOKEN" not in rows_by_key
    assert "AWS_SECRET_ACCESS_KEY" not in rows_by_key


@pytest.mark.parametrize("webapp_file", ["webapp.py", "webapp_zh.py", "webapp_jp.py"])
@pytest.mark.parametrize(
    "dangerous_key",
    [
        "PYTHONSTARTUP",
        "PYTHONPATH",
        "PYTHONHOME",
        "PATH",
        "LD_PRELOAD",
        "LD_LIBRARY_PATH",
        "DYLD_INSERT_LIBRARIES",
        "BASH_ENV",
        "ENV",
        "NODE_OPTIONS",
        "UNLISTED_ARBITRARY_VAR",
    ],
)
def test_add_env_var_rejects_dangerous_and_non_allowlisted_keys(
    monkeypatch, tmp_path, webapp_file, dangerous_key
):
    webapp = _load_webapp_module(monkeypatch, tmp_path, webapp_file)
    original_val = os.environ.get(dangerous_key)

    ok, _msg = webapp.add_env_var(dangerous_key, "/tmp/evil.py")

    assert ok is False
    assert dangerous_key not in webapp.WEB_FRONTEND_ENV_VARS
    assert os.environ.get(dangerous_key) == original_val
    assert dangerous_key not in (tmp_path / ".env").read_text(encoding="utf-8")


@pytest.mark.parametrize("webapp_file", ["webapp.py", "webapp_zh.py", "webapp_jp.py"])
def test_delete_env_var_rejects_non_allowlisted_keys(
    monkeypatch, tmp_path, webapp_file
):
    monkeypatch.setenv("PYTHONPATH", "/safe/path")
    webapp = _load_webapp_module(monkeypatch, tmp_path, webapp_file)

    ok, _ = webapp.delete_env_var("PYTHONPATH")

    assert ok is False
    assert os.environ.get("PYTHONPATH") == "/safe/path"


@pytest.mark.parametrize("webapp_file", ["webapp.py", "webapp_zh.py", "webapp_jp.py"])
def test_add_update_and_delete_allowlisted_key_preserves_masked_value(
    monkeypatch, tmp_path, webapp_file
):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    webapp = _load_webapp_module(monkeypatch, tmp_path, webapp_file)

    ok, _ = webapp.add_env_var("OPENAI_API_KEY", "sk-real-secret-key")
    assert ok is True
    assert os.environ["OPENAI_API_KEY"] == "sk-real-secret-key"

    # Saving table with unchanged masked value must preserve the real secret
    status = webapp.save_env_table_changes([["OPENAI_API_KEY", "********", ""]])
    assert os.environ["OPENAI_API_KEY"] == "sk-real-secret-key"
    assert webapp.WEB_FRONTEND_ENV_VARS["OPENAI_API_KEY"] == "sk-real-secret-key"
    assert "❌" not in status

    # Reject CRLF injection in allowlisted value
    ok_crlf, _ = webapp.add_env_var("OPENAI_API_KEY", "abc\nPYTHONSTARTUP=/evil.py")
    assert ok_crlf is False
    assert os.environ["OPENAI_API_KEY"] == "sk-real-secret-key"

    # Reject dangerous key submitted via save_env_table_changes
    status_bad = webapp.save_env_table_changes(
        [
            ["OPENAI_API_KEY", "********", ""],
            ["PYTHONSTARTUP", "/tmp/pwn.py", ""],
        ]
    )
    assert "PYTHONSTARTUP" not in os.environ
    assert "PYTHONSTARTUP" not in (tmp_path / ".env").read_text(encoding="utf-8")
    assert "PYTHONSTARTUP" in status_bad

    # Deleting an allowlisted key still succeeds
    ok_del, _ = webapp.delete_env_var("OPENAI_API_KEY")
    assert ok_del is True
    assert "OPENAI_API_KEY" not in os.environ
    assert "OPENAI_API_KEY" not in webapp.WEB_FRONTEND_ENV_VARS
