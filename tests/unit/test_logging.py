import io
import json
import logging

from core.logging_setup import run_id_var, setup_logging


def test_secrets_never_logged():
    buf = io.StringIO()
    setup_logging("INFO", buf)
    run_id_var.set("run-1")
    log = logging.getLogger("t")
    log.info("key sk-ant-api03-ABCDEFGH12345678 and Bearer abc.def and api_key=hunter2xyz")
    try:
        raise RuntimeError("tvly-SECRETSECRET123")
    except RuntimeError:
        log.exception("boom")
    out = buf.getvalue()
    for s in ("sk-ant-api03-ABCDEFGH12345678", "abc.def", "hunter2xyz", "tvly-SECRETSECRET123"):
        assert s not in out
    assert json.loads(out.splitlines()[0])["run_id"] == "run-1"
