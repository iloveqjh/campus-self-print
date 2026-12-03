"""Serve the real application, replacing only WeChat's external code exchange."""

import re

import uvicorn
from backend.app import wechat_mini_login


def fixture_exchange(app_id, app_secret, code):
    assert app_id == ("wx" + "01" * 8)
    assert app_secret == "local-fixture-secret"
    match = re.fullmatch(r"qa-([ab])-[0-9a-f]{32}", code)
    if not match:
        raise ValueError("Invalid local fixture code")
    return "mock-wechat-openid-" + match.group(1)


if __name__ == "__main__":
    wechat_mini_login.exchange_code = fixture_exchange
    uvicorn.run("backend.app.main:app", host="127.0.0.1", port=0, use_colors=False)
