"""Generate a print point code using the school's WeChat Mini Program."""

from contextlib import closing
from http.client import HTTPSConnection, HTTPException as HTTPClientError
from io import BytesIO
import json
import re
from urllib.parse import urlencode

from fastapi import HTTPException
from PIL import Image


PRINT_PAGE = "campus-print/pages/print/index"


def post_wechat(path: str, payload: dict, limit: int) -> bytes:
    try:
        with closing(HTTPSConnection("api.weixin.qq.com", timeout=6)) as connection:
            connection.request("POST", path, json.dumps(payload), {"Content-Type": "application/json"})
            response = connection.getresponse()
            if response.status == 200:
                data = response.read(limit + 1)
                if len(data) <= limit:
                    return data
    except (OSError, HTTPClientError):
        pass
    raise HTTPException(502, "暂时无法连接微信生成小程序码，请稍后重试。") from None


def generate_print_point_code(app_id: str, secret: str, device_id: str, version: str) -> bytes:
    # The scene includes the print point and is decoded by the native print route.
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,30}", device_id):
        raise HTTPException(409, "此打印点编号暂不支持直接生成小程序码。")
    token_bytes = post_wechat("/cgi-bin/stable_token", {
        "grant_type": "client_credential", "appid": app_id, "secret": secret, "force_refresh": False,
    }, 16384)
    try:
        token_reply = json.loads(token_bytes)
    except ValueError:
        token_reply = None
    token = token_reply.get("access_token") if isinstance(token_reply, dict) else None
    if not isinstance(token, str) or not token or len(token) > 4096:
        raise HTTPException(502, "微信未授权生成小程序码，请检查学校小程序后台配置。")
    code = post_wechat("/wxa/getwxacodeunlimit?" + urlencode({"access_token": token}), {
        "page": PRINT_PAGE, "scene": "d=" + device_id, "env_version": version,
        "check_path": version == "release", "width": 430,
    }, 2 * 1024 * 1024)
    try:
        with Image.open(BytesIO(code), formats=("PNG", "JPEG")) as image:
            if image.width == image.height and 280 <= image.width <= 1280:
                output = BytesIO()
                image.convert("RGB").save(output, format="PNG")
                return output.getvalue()
    except (OSError, ValueError, Image.DecompressionBombError):
        pass
    raise HTTPException(502, "微信未返回小程序码，请在学校小程序后台确认相应版本已就绪。")
