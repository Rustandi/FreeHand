"""Verify a local subscription and pick a model without starting a real SDK worker."""
import pytest

from freehand import session
from freehand.runtime import agy, claude
import test_web_e2e as e2e
import test_workbench as wb
from test_web_workbench import start

client = wb.client
chrome_page = e2e.chrome_page


@pytest.mark.parametrize("provider,account,model,label", [
    ("claude-agent", claude, "claude-sonnet-4-6", "Verify subscription"),
    ("antigravity", agy, "gemini-4-carbon-low", "Verify sign-in"),
])
def test_verify_and_select_model(client, chrome_page, monkeypatch, isolated_home, provider, account, model, label):
    monkeypatch.setattr(account, "problem", lambda cfg: None)
    monkeypatch.setattr(account, "models", lambda: [model, session.DEFAULT_MODELS[provider]])
    page = chrome_page
    start(page, client, wb.create(client))
    page.eval(f"void openSettings('account', '{provider}')")
    verify = ("[...document.querySelectorAll('.models-simple button')]"
              f".find(b => b.textContent === '{label}')")
    page.wait_for(f"Boolean({verify})")
    assert not page.eval("Boolean(document.querySelector('.models-simple input[type=password]'))")
    page.eval(verify + ".click()")
    picker = "document.querySelector('.models-simple select[aria-label=Model]')"
    page.wait_for(f"Boolean({picker}?.querySelector('option[value={model}]'))")
    page.eval(f"{picker}.value = '{model}'; {picker}.dispatchEvent(new Event('change'))")
    page.wait_for("[...document.querySelectorAll('.toast')].some(n => n.textContent.includes('Model saved'))")
    settings = client.hub.settings(None)
    assert settings["provider"] == settings["current"] == provider
    assert settings["model"] == model and settings["connection_credential"]["ready"]
    assert not session.read_settings().get("api_key_env") and not (isolated_home / "auth.json").exists()
    assert not page.exceptions


def test_failed_verification_clears_status_without_switching_provider(client, monkeypatch, isolated_home):
    from freehand.runtime import copilot

    def signed_out(*args, **kwargs):
        raise copilot.CopilotError(claude.SIGN_IN, 401)

    monkeypatch.setattr(claude.Bridge, "request", signed_out)
    claude.remember(True)
    before = session.read_settings()
    assert client.request("/api/login", {"service": "claude-agent"})[0] == 400
    assert not claude.verified() and session.read_settings() == before
    assert not (isolated_home / "auth.json").exists()
