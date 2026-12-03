"""Exchange a WeChat Mini Program login code for the verified user identifier."""

from contextlib import closing
from http.client import HTTPSConnection, HTTPException as HTTPClientError
import json
import re
from threading import BoundedSemaphore
from urllib.parse import urlencode

from fastapi import HTTPException


_upstream_slots = BoundedSemaphore(8)


def exchange_code(app_id: str, app_secret: str, code: str) -> str:
    query = urlencode({
        "appid": app_id,
        "secret": app_secret,
        "js_code": code,
        "grant_type": "authorization_code",
    })
    if not _upstream_slots.acquire(blocking=False):
        raise HTTPException(503, "微信登录繁忙，请稍后重试。")
    try:
        # HTTPSConnection neither follows redirects nor forwards the secret to a proxy.
        with closing(HTTPSConnection("api.weixin.qq.com", timeout=5)) as connection:
            connection.request("GET", "/sns/jscode2session?" + query, headers={"Accept": "application/json"})
            response = connection.getresponse()
            if response.status != 200:
                raise HTTPException(503, "暂时无法连接微信登录，请稍后重试。")
            body = response.read(16385)
            if len(body) > 16384:
                raise HTTPException(503, "微信登录服务返回异常，请稍后重试。")
            result = json.loads(body)
    except (OSError, HTTPClientError, ValueError):
        # The upstream URL contains credentials. Return a generic error without recording it.
        raise HTTPException(503, "暂时无法连接微信登录，请稍后重试。") from None
    finally:
        _upstream_slots.release()

    if not isinstance(result, dict):
        raise HTTPException(503, "微信登录服务返回异常，请稍后重试。")
    error = result.get("errcode", 0)
    if str(error) in {"40029", "40163", "40226", "41008"}:
        raise HTTPException(401, "微信登录凭证已失效，请重试。")
    openid = result.get("openid")
    if str(error) != "0" or not isinstance(openid, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", openid):
        raise HTTPException(503, "微信登录暂时不可用，请稍后重试。")
    return openid
