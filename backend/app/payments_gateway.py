"""Offline-tested WeChat API v3 adapter; the application exposes no live-money route.

No network calls occur on import, configuration checks, or application startup.
Business integration must persist payment/refund evidence idempotently before it
can acknowledge a callback or dispatch any physical print job.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass, field
from datetime import datetime, timezone
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import time
from typing import Callable, Mapping
import urllib.error
import urllib.parse
import urllib.request

from cryptography.exceptions import InvalidSignature, InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import Depends

API_ORIGIN = 'https://api.mch.weixin.qq.com'
MAX_MESSAGE = 1024 * 1024
MAX_SKEW = 300


class GatewayError(ValueError):
    """Safe, non-secret diagnostic suitable for an administrator."""


class LivePaymentDisabled(GatewayError):
    pass


class GatewayVerificationError(GatewayError):
    pass


class GatewayHTTPError(GatewayError):
    def __init__(self, status: int, code: str = 'REQUEST_FAILED'):
        self.status, self.code = status, code
        super().__init__(f'微信支付请求未成功（HTTP {status}，{code}），请先查单核实，不要重复创建交易。')


def _json(body: bytes) -> dict:
    if len(body) > MAX_MESSAGE:
        raise GatewayVerificationError('支付报文超过大小限制。')

    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise GatewayVerificationError('支付报文包含重复字段。')
            result[key] = value
        return result

    try:
        value = json.loads(body.decode('utf-8'), object_pairs_hook=unique)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise GatewayVerificationError('支付报文格式无效。') from exc
    if not isinstance(value, dict):
        raise GatewayVerificationError('支付报文必须为对象。')
    return value


def _identifier(value: str, maximum: int = 32) -> str:
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,' + str(maximum) + '}', value):
        raise GatewayError('支付订单或退款编号格式不正确。')
    return value


def _cents(value: int) -> int:
    if type(value) is not int or not 1 <= value <= 100_000_000:
        raise GatewayError('支付金额须为有效的整数分。')
    return value


def _public_https(value: str) -> str:
    try:
        parsed = urllib.parse.urlsplit(value)
        port = parsed.port
    except (ValueError, TypeError) as exc:
        raise GatewayError('支付通知地址格式不正确。') from exc
    if (parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password
            or parsed.fragment or parsed.query or port not in (None, 443)
            or any(ord(c) <= 32 for c in value) or '\\' in value):
        raise GatewayError('支付通知地址须为不含凭据或查询参数的公网 HTTPS 地址。')
    host = parsed.hostname.lower()
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        if '.' not in host or host.endswith(('.localhost', '.local', '.invalid', '.test')):
            raise GatewayError('支付通知地址需要正式公网域名。') from None
    else:
        if not address.is_global:
            raise GatewayError('支付通知地址不能指向本机或局域网。')
    return value


@dataclass(frozen=True)
class WechatConfig:
    mchid: str
    appid: str
    merchant_serial: str
    private_key: rsa.RSAPrivateKey = field(repr=False)
    api_v3_key: bytes = field(repr=False)
    trusted_public_keys: Mapping[str, rsa.RSAPublicKey] = field(repr=False)
    notify_url: str = ''
    refund_notify_url: str = ''

    def __post_init__(self):
        if not re.fullmatch(r'[0-9]{6,20}', self.mchid) or not re.fullmatch(r'wx[A-Za-z0-9]{16}', self.appid):
            raise GatewayError('微信商户号或应用编号格式不正确。')
        if not re.fullmatch(r'[A-Fa-f0-9]{10,64}', self.merchant_serial):
            raise GatewayError('商户证书序列号格式不正确。')
        if not isinstance(self.private_key, rsa.RSAPrivateKey) or self.private_key.key_size != 2048:
            raise GatewayError('商户私钥须为 RSA 2048 位私钥。')
        if not isinstance(self.api_v3_key, bytes) or len(self.api_v3_key) != 32:
            raise GatewayError('API v3 密钥须为 32 字节。')
        if not self.trusted_public_keys:
            raise GatewayError('尚未配置可信微信支付公钥。')
        for key_id, key in self.trusted_public_keys.items():
            if not re.fullmatch(r'PUB_KEY_ID_[A-Za-z0-9_]{1,90}', key_id):
                raise GatewayError('微信支付公钥 ID 格式不正确。')
            if not isinstance(key, rsa.RSAPublicKey) or key.key_size != 2048:
                raise GatewayError('微信支付公钥须为 RSA 2048 位公钥。')
        _public_https(self.notify_url)
        if self.refund_notify_url:
            _public_https(self.refund_notify_url)

    @classmethod
    def from_environment(cls, env: Mapping[str, str] | None = None):
        values = os.environ if env is None else env
        try:
            private = serialization.load_pem_private_key(Path(values['WECHAT_PAY_PRIVATE_KEY_FILE']).read_bytes(), password=None)
            public = serialization.load_pem_public_key(Path(values['WECHAT_PAY_PUBLIC_KEY_FILE']).read_bytes())
            api_key = Path(values['WECHAT_PAY_API_V3_KEY_FILE']).read_bytes().rstrip(b'\r\n')
            return cls(values['WECHAT_PAY_MCH_ID'], values['WECHAT_PAY_APP_ID'], values['WECHAT_PAY_CERT_SERIAL'],
                       private, api_key, {values['WECHAT_PAY_PUBLIC_KEY_ID']: public},
                       values['WECHAT_PAY_NOTIFY_URL'], values.get('WECHAT_PAY_REFUND_NOTIFY_URL', ''))
        except (OSError, KeyError, TypeError, ValueError) as exc:
            if isinstance(exc, GatewayError):
                raise
            raise GatewayError('支付配置不完整，或密钥文件不可读取/格式不正确。') from None


@dataclass(frozen=True)
class HTTPReply:
    status: int
    headers: Mapping[str, str]
    body: bytes


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _network(method: str, path: str, body: bytes, headers: Mapping[str, str]) -> HTTPReply:
    # Fixed origin, verified system TLS, no redirects, no credential-forwarding
    # system proxy, bounded response and timeout. No automatic POST retries.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    request = urllib.request.Request(API_ORIGIN + path, data=body if method != 'GET' else None,
                                     headers=dict(headers), method=method)
    try:
        response = opener.open(request, timeout=15)
    except urllib.error.HTTPError as exc:
        response = exc
    except (OSError, urllib.error.URLError) as exc:
        raise GatewayError('支付网络请求未确认，请先查单核实；系统没有自动重试扣款。') from exc
    with response:
        raw = response.read(MAX_MESSAGE + 1)
        if len(raw) > MAX_MESSAGE:
            raise GatewayVerificationError('支付响应超过大小限制。')
        return HTTPReply(response.status, dict(response.headers.items()), raw)


class WechatPayV3:
    """Explicit adapter calls only. A test transport never reaches the network."""
    def __init__(self, config: WechatConfig, *, transport: Callable | None = None,
                 allow_network: bool = False, clock: Callable[[], float] = time.time):
        self.config, self.transport = config, transport
        self.allow_network, self.clock = allow_network, clock

    def _sign(self, message: bytes) -> str:
        return base64.b64encode(self.config.private_key.sign(message, padding.PKCS1v15(), hashes.SHA256())).decode('ascii')

    def verify_signature(self, headers: Mapping[str, str], body: bytes) -> None:
        fields = {key.lower(): value for key, value in headers.items()}
        timestamp, nonce = fields.get('wechatpay-timestamp', ''), fields.get('wechatpay-nonce', '')
        serial, signature = fields.get('wechatpay-serial', ''), fields.get('wechatpay-signature', '')
        if (len(body) > MAX_MESSAGE or not re.fullmatch(r'[0-9]{10,12}', timestamp)
                or abs(int(timestamp) - self.clock()) > MAX_SKEW
                or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', nonce)
                or serial not in self.config.trusted_public_keys or signature.startswith('WECHATPAY/SIGNTEST/')
                or len(signature) > 4096):
            raise GatewayVerificationError('微信支付签名头无效、过期或公钥不受信任。')
        signature_type = fields.get('wechatpay-signature-type', 'WECHATPAY2-SHA256-RSA2048')
        if signature_type != 'WECHATPAY2-SHA256-RSA2048':
            raise GatewayVerificationError('微信支付签名算法不受支持。')
        message = timestamp.encode() + b'\n' + nonce.encode() + b'\n' + body + b'\n'
        try:
            decoded = base64.b64decode(signature, validate=True)
            self.config.trusted_public_keys[serial].verify(decoded, message, padding.PKCS1v15(), hashes.SHA256())
        except (ValueError, InvalidSignature) as exc:
            raise GatewayVerificationError('微信支付响应或通知签名校验失败。') from exc

    def _request(self, method: str, path: str, payload: dict | None = None, *, no_content: bool = False) -> dict:
        if not path.startswith('/v3/') or '\n' in path or '\r' in path:
            raise GatewayError('支付接口路径无效。')
        if self.transport is None and not self.allow_network:
            raise LivePaymentDisabled('此适配器默认禁止真实网络交易；当前应用未开放真实收款入口。')
        body = json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode() if payload is not None else b''
        timestamp, nonce = str(int(self.clock())), secrets.token_hex(16)
        signature = self._sign(f'{method}\n{path}\n{timestamp}\n{nonce}\n'.encode() + body + b'\n')
        authorization = (f'WECHATPAY2-SHA256-RSA2048 mchid="{self.config.mchid}",nonce_str="{nonce}",'
                         f'timestamp="{timestamp}",serial_no="{self.config.merchant_serial}",signature="{signature}"')
        headers = {'Authorization': authorization, 'Accept': 'application/json', 'Content-Type': 'application/json',
                   'Wechatpay-Serial': next(iter(self.config.trusted_public_keys)),
                   'User-Agent': 'CampusPrint/1.0-WechatContract'}
        reply = (self.transport or _network)(method, path, body, headers)
        # Verify raw bytes before parsing or accepting success, including 204.
        self.verify_signature(reply.headers, reply.body)
        result = _json(reply.body) if reply.body else {}
        if reply.status not in (200, 201, 202, 204):
            code = result.get('code', '')
            raise GatewayHTTPError(reply.status, code if isinstance(code, str) and re.fullmatch(r'[A-Z_]{1,60}', code) else 'REQUEST_FAILED')
        if no_content and (reply.status != 204 or reply.body):
            raise GatewayVerificationError('微信关单应答格式未确认，请查单核实。')
        return result

    def create_order(self, order_id: str, amount_cents: int, description: str, *, channel: str = 'native',
                     expires_at: datetime | None = None, client_ip: str = '', openid: str = '') -> dict:
        _identifier(order_id)
        _cents(amount_cents)
        if not isinstance(description, str) or not 1 <= len(description.encode('utf-8')) <= 127 or any(ord(c) < 32 for c in description):
            raise GatewayError('支付商品说明须为 1 至 127 字节的简短文本。')
        if channel not in ('native', 'h5', 'jsapi'):
            raise GatewayError('不支持此支付方式。')
        payload = {'appid': self.config.appid, 'mchid': self.config.mchid, 'description': description,
                   'out_trade_no': order_id, 'notify_url': self.config.notify_url,
                   'amount': {'total': amount_cents, 'currency': 'CNY'}}
        if expires_at is not None:
            if expires_at.tzinfo is None or not 60 <= expires_at.timestamp() - self.clock() <= 7200:
                raise GatewayError('支付截止时间须带时区，且在未来 1 分钟至 2 小时内。')
            payload['time_expire'] = expires_at.isoformat(timespec='seconds')
        if channel == 'h5':
            try:
                ipaddress.ip_address(client_ip)
            except ValueError:
                raise GatewayError('H5 支付需要经可信代理规则取得的实际客户端 IP。') from None
            payload['scene_info'] = {'payer_client_ip': client_ip, 'h5_info': {'type': 'Wap'}}
        elif channel == 'jsapi':
            if not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', openid):
                raise GatewayError('微信内支付需要对应应用取得的有效 OpenID。')
            payload['payer'] = {'openid': openid}
        result = self._request('POST', '/v3/pay/transactions/' + channel, payload)
        if channel == 'native' and not (isinstance(result.get('code_url'), str) and result['code_url'].startswith('weixin://wxpay/bizpayurl?')):
            raise GatewayVerificationError('微信扫码支付链接格式不正确。')
        if channel == 'h5':
            parsed = urllib.parse.urlsplit(result.get('h5_url', ''))
            if parsed.scheme != 'https' or parsed.hostname != 'wx.tenpay.com' or parsed.username or parsed.password:
                raise GatewayVerificationError('微信 H5 支付链接格式不正确。')
        if channel == 'jsapi' and not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', result.get('prepay_id', '')):
            raise GatewayVerificationError('微信预支付编号格式不正确。')
        return result

    def jsapi_parameters(self, prepay_id: str) -> dict:
        _identifier(prepay_id, 128)
        timestamp, nonce, package = str(int(self.clock())), secrets.token_hex(16), 'prepay_id=' + prepay_id
        signature = self._sign(f'{self.config.appid}\n{timestamp}\n{nonce}\n{package}\n'.encode())
        return {'appId': self.config.appid, 'timeStamp': timestamp, 'nonceStr': nonce,
                'package': package, 'signType': 'RSA', 'paySign': signature}

    def query_order(self, order_id: str) -> dict:
        return self._request('GET', '/v3/pay/transactions/out-trade-no/' + _identifier(order_id) + '?mchid=' + self.config.mchid)

    def close_order(self, order_id: str) -> dict:
        return self._request('POST', '/v3/pay/transactions/out-trade-no/' + _identifier(order_id) + '/close',
                             {'mchid': self.config.mchid}, no_content=True)

    def refund(self, order_id: str, refund_id: str, amount_cents: int, total_cents: int, reason: str) -> dict:
        _identifier(order_id)
        _identifier(refund_id, 64)
        if (_cents(amount_cents) > _cents(total_cents) or not isinstance(reason, str)
                or not 1 <= len(reason.encode('utf-8')) <= 80 or any(ord(c) < 32 for c in reason)):
            raise GatewayError('退款金额或原因无效。')
        payload = {'out_trade_no': order_id, 'out_refund_no': refund_id, 'reason': reason,
                   'amount': {'refund': amount_cents, 'total': total_cents, 'currency': 'CNY'}}
        if self.config.refund_notify_url:
            payload['notify_url'] = self.config.refund_notify_url
        return self._request('POST', '/v3/refund/domestic/refunds', payload)

    def query_refund(self, refund_id: str) -> dict:
        return self._request('GET', '/v3/refund/domestic/refunds/' + _identifier(refund_id, 64))

    def decode_notification(self, headers: Mapping[str, str], raw: bytes, *, expected_event: str) -> tuple[str, dict]:
        self.verify_signature(headers, raw)
        notice = _json(raw)
        if (notice.get('event_type') != expected_event or notice.get('resource_type') != 'encrypt-resource'
                or not isinstance(notice.get('id'), str) or not 1 <= len(notice['id']) <= 128):
            raise GatewayVerificationError('支付通知类型或事件编号不正确。')
        resource = notice.get('resource')
        if (not isinstance(resource, dict) or resource.get('algorithm') != 'AEAD_AES_256_GCM'
                or not isinstance(resource.get('nonce'), str) or len(resource['nonce'].encode()) != 12
                or not isinstance(resource.get('associated_data', ''), str)
                or not isinstance(resource.get('ciphertext'), str)):
            raise GatewayVerificationError('支付通知加密格式不正确。')
        try:
            plain = AESGCM(self.config.api_v3_key).decrypt(resource['nonce'].encode(),
                base64.b64decode(resource['ciphertext'], validate=True), resource.get('associated_data', '').encode())
        except (InvalidTag, ValueError) as exc:
            raise GatewayVerificationError('支付通知无法通过解密完整性校验。') from exc
        return notice['id'], _json(plain)

    def verify_paid_transaction(self, transaction: dict, *, order_id: str, amount_cents: int, channel: str | None = None) -> dict:
        amount = transaction.get('amount')
        if (transaction.get('mchid') != self.config.mchid or transaction.get('appid') != self.config.appid
                or transaction.get('out_trade_no') != _identifier(order_id) or not isinstance(amount, dict)
                or type(amount.get('total')) is not int or amount['total'] != _cents(amount_cents)
                or amount.get('currency') != 'CNY' or transaction.get('trade_state') != 'SUCCESS'
                or not isinstance(transaction.get('transaction_id'), str) or not transaction['transaction_id']
                or (channel and transaction.get('trade_type') != {'native': 'NATIVE', 'h5': 'MWEB', 'jsapi': 'JSAPI'}.get(channel))):
            raise GatewayVerificationError('交易身份、订单、金额、币种或成功状态与本地记录不一致。')
        return {'order_id': order_id, 'transaction_id': transaction['transaction_id'], 'amount_cents': amount_cents,
                'currency': 'CNY', 'provider': 'wechat', 'status': 'paid'}

    def verify_refund_result(self, result: dict, *, order_id: str, refund_id: str, transaction_id: str,
                             amount_cents: int, total_cents: int, notification: bool = False) -> dict:
        amount = result.get('amount')
        status = result.get('refund_status') if notification else result.get('status')
        if (result.get('out_trade_no') != _identifier(order_id) or result.get('out_refund_no') != _identifier(refund_id, 64)
                or not isinstance(transaction_id, str) or not transaction_id or result.get('transaction_id') != transaction_id
                or not isinstance(amount, dict) or type(amount.get('refund')) is not int
                or type(amount.get('total')) is not int or amount['refund'] != _cents(amount_cents)
                or amount['total'] != _cents(total_cents) or amount_cents > total_cents or amount.get('currency', 'CNY') != 'CNY'
                or not isinstance(result.get('refund_id'), str) or not result['refund_id']
                or status not in {'SUCCESS', 'PROCESSING', 'CLOSED', 'ABNORMAL'}
                or (notification and result.get('mchid') != self.config.mchid)):
            raise GatewayVerificationError('退款身份、订单、金额、币种或状态与本地记录不一致。')
        return {'order_id': order_id, 'refund_id': refund_id, 'provider_refund_id': result['refund_id'],
                'amount_cents': amount_cents, 'status': status}


CONFIGURATION = (
    ('WECHAT_PAY_MCH_ID', '微信商户号'), ('WECHAT_PAY_APP_ID', '已关联的微信应用编号'),
    ('WECHAT_PAY_CERT_SERIAL', '商户 API 证书序列号'), ('WECHAT_PAY_PRIVATE_KEY_FILE', '商户私钥文件'),
    ('WECHAT_PAY_API_V3_KEY_FILE', 'API v3 密钥文件'), ('WECHAT_PAY_PUBLIC_KEY_ID', '微信支付公钥 ID'),
    ('WECHAT_PAY_PUBLIC_KEY_FILE', '微信支付公钥文件'), ('WECHAT_PAY_NOTIFY_URL', '公网 HTTPS 支付通知地址'),
)


def payment_capabilities():
    return {'mode': 'simulated', 'real_money_enabled': False, 'merchant_live_verified': False,
            'channels': [
                {'id': 'simulated', 'label': '模拟付款', 'available': True, 'stage': 'demo', 'reason': '用于完整流程演示，无真实扣款。'},
                *[{'id': identity, 'label': label, 'available': False, 'stage': 'offline_adapter', 'reason': reason} for identity, label, reason in (
                    ('wechat_native', '微信扫码支付', '接口适配已准备，待真实商户、正式部署及联调。'),
                    ('wechat_h5', '手机浏览器微信支付', '待商户 H5 权限、支付域名及联调；不用于微信内浏览器。'),
                    ('wechat_jsapi', '微信内支付', '待公众号应用、网页授权和对应 OpenID 及联调。'),
                )]]}


def payment_readiness():
    items = [{'key': key, 'label': label, 'configured': bool(os.getenv(key, '').strip())} for key, label in CONFIGURATION]
    valid = False
    message = '商户配置尚未补齐。'
    if all(item['configured'] for item in items):
        try:
            WechatConfig.from_environment()
            valid, message = True, '配置格式与密钥类型检查通过；尚未进行真实商户交易验收。'
        except GatewayError as exc:
            message = str(exc)
    return {**payment_capabilities(), 'stage': 'offline_adapter', 'configuration': items,
            'configuration_valid': valid, 'configuration_message': message,
            'blockers': ['确认学校授权商户、收费与退款责任。', '配置商户资料、密钥与正式公网 HTTPS 地址。',
                         '开通对应支付产品；微信内支付需应用及网页授权。', '接入并验收支付流水持久化、回调幂等、查单与对账。',
                         '完成实体打印、异常处理与收费试点验收。'],
            'note': '当前应用始终使用模拟付款；补齐配置也不会自动启用真实收款。'}


def install_payment_readiness(app, require_admin):
    @app.get('/api/payment-capabilities')
    def capabilities():
        return payment_capabilities()

    @app.get('/api/admin/payment-readiness', dependencies=[Depends(require_admin)])
    def readiness():
        return payment_readiness()
