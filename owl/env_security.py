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
"""Security helpers for OWL web UI environment variable management."""

import re

MASKED_ENV_VALUE = "********"

_ENV_NAME_PATTERN = re.compile(r"^[A-Z][A-Z0-9_]*$")

# Defense-in-depth blocklist for runtime / process-control environment variables.
BLOCKED_ENV_VAR_PREFIXES: tuple[str, ...] = (
    "PYTHON",
    "LD_",
    "DYLD_",
    "GIT_",
    "SSH_",
)

BLOCKED_ENV_VARS: frozenset[str] = frozenset(
    {
        "PATH",
        "BASH_ENV",
        "ENV",
        "NODE_OPTIONS",
        "SHELL",
        "HOME",
        "IFS",
        "CDPATH",
        "PERL5OPT",
        "RUBYOPT",
        "JAVA_TOOL_OPTIONS",
        "SSLKEYLOGFILE",
    }
)

# Explicit allowlist of LLM provider and tool configuration variables used by OWL.
ALLOWED_ENV_VARS: frozenset[str] = frozenset(
    {
        # Model & LLM provider APIs
        "OPENAI_API_KEY",
        "OPENAI_API_BASE_URL",
        "QWEN_API_KEY",
        "QWEN_API_BASE_URL",
        "DASHSCOPE_API_KEY",
        "DEEPSEEK_API_KEY",
        "DEEPSEEK_API_BASE_URL",
        "PPIO_API_KEY",
        "GROQ_API_KEY",
        "GROQ_API_BASE_URL",
        "AZURE_OPENAI_API_KEY",
        "AZURE_OPENAI_BASE_URL",
        "AZURE_API_VERSION",
        "AZURE_DEPLOYMENT_NAME",
        "GEMINI_API_KEY",
        "NOVITA_API_KEY",
        "ANTHROPIC_API_KEY",
        "ANTHROPIC_API_BASE_URL",
        "MISTRAL_API_KEY",
        "COHERE_API_KEY",
        "OPENROUTER_API_KEY",
        "OPENROUTER_API_BASE_URL",
        "TOGETHER_API_KEY",
        "XAI_API_KEY",
        "PERPLEXITY_API_KEY",
        "SILICONFLOW_API_KEY",
        "MINIMAX_API_KEY",
        "ZHIPUAI_API_KEY",
        "MOONSHOT_API_KEY",
        "BAICHUAN_API_KEY",
        "VLLM_API_KEY",
        "VLLM_API_URL",
        "VLLM_MODEL_NAME",
        "SGLANG_API_KEY",
        "SGLANG_API_URL",
        "OLLAMA_BASE_URL",
        "HF_TOKEN",
        "HUGGINGFACE_API_KEY",
        # Tools & search services
        "GOOGLE_API_KEY",
        "SEARCH_ENGINE_ID",
        "CHUNKR_API_KEY",
        "FIRECRAWL_API_KEY",
        "FIRECRAWL_API_URL",
        "SERPER_API_KEY",
        "TAVILY_API_KEY",
        "BRAVE_API_KEY",
        "EXA_API_KEY",
        "WOLFRAMALPHA_APP_ID",
    }
)


def is_allowed_env_var(key: str) -> bool:
    """Return True iff ``key`` is an explicitly allowlisted OWL config variable."""
    if not isinstance(key, str):
        return False
    normalized = key.strip()
    if not normalized or not _ENV_NAME_PATTERN.match(normalized):
        return False
    if normalized in BLOCKED_ENV_VARS or any(
        normalized.startswith(prefix) for prefix in BLOCKED_ENV_VAR_PREFIXES
    ):
        return False
    return normalized in ALLOWED_ENV_VARS


def validate_env_var_name(key: str) -> tuple[bool, str]:
    """Validate an environment variable name against the OWL allowlist."""
    if not isinstance(key, str) or not key.strip():
        return False, "Variable name cannot be empty"
    normalized = key.strip()
    if not is_allowed_env_var(normalized):
        return (
            False,
            f"Environment variable '{normalized}' is not permitted for modification via the web UI",
        )
    return True, normalized


def validate_env_var_value(value: str) -> tuple[bool, str]:
    """Validate an environment variable value (reject CR/LF injection into .env)."""
    if not isinstance(value, str):
        value = str(value)
    if "\r" in value or "\n" in value:
        return False, "Environment variable value must not contain newline characters"
    return True, value.strip()


def mask_env_value(value: str) -> str:
    """Mask non-empty environment variable values before returning them to the browser."""
    if not value or not str(value).strip():
        return ""
    return MASKED_ENV_VALUE


def is_masked_env_value(value: str) -> bool:
    """Return True if ``value`` is the unchanged masked placeholder."""
    return isinstance(value, str) and value.strip() == MASKED_ENV_VALUE
