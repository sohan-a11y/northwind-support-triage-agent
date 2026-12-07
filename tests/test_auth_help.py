"""The 401 help message must explain the setup problem without ever echoing the key."""
from run import auth_help
from triage.config import Settings


def test_auth_help_names_provider_and_model_but_not_key(monkeypatch):
    secret = "sk-test-secret-value-that-must-never-be-printed"
    monkeypatch.setenv("LLM_API_KEY", secret)
    s = Settings()
    msg = auth_help(s, RuntimeError("401 from provider"))
    assert secret not in msg
    assert s.base_url in msg
    assert s.primary_model in msg
    assert "not a code bug" in msg
    assert "Go subscription" in msg
