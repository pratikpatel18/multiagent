# Multi-Agent Research System

Turns a business question into a cited report. Four agents (Retrieval, Verification, Synthesis, Critique) gather sources, check each claim against independent sources, write the report, and revise it up to 3 times. Conflicting facts are shown side by side.

**Status:** planning done, build starting (Phase 0). Goals and scope: [PROJECT_SPECS.md](PROJECT_SPECS.md). Build plan: [TODO.md](TODO.md).

## Set up

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
copy .env.example .env     # then fill in the keys; never commit .env
pytest -q
```

## What leaves your machine

Your queries and the text retrieved for them are sent to Anthropic (the LLM) and to Tavily (web search, plus SerpAPI if configured). Text from any internal documents you upload is sent to Anthropic too. Do not ingest confidential documents unless that is acceptable.

## License

MIT, see [LICENSE](LICENSE).
