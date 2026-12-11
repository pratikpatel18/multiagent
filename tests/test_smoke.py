from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_env_example_has_no_secrets():
    for line in (ROOT / ".env.example").read_text().splitlines():
        key, _, value = line.partition("=")
        if key in {"GEMINI_API_KEY", "ANTHROPIC_API_KEY", "TAVILY_API_KEY", "SERPAPI_API_KEY"}:
            assert value == "", f"{key} must be empty in .env.example"
