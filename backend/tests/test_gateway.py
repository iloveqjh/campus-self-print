"""Cryptographic contract checks use synthetic merchant/platform keys, no network."""
import base64
from datetime import datetime, timezone
import json
import re

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from backend.app.payments_gateway import (
    GatewayError, GatewayHTTPError, GatewayVerificationError, HTTPReply,
    LivePaymentDisabled, WechatConfig, WechatPayV3, install_payment_readiness,
)

NOW = 1800000000
PUBLIC_ID = 'PUB_KEY_ID_0123456789'


@pytest.fixture(scope='module')
def keys():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048), rsa.generate_private_key(public_exponent=65537, key_size=2048)


@pytest.fixture
def config(keys):
    return WechatConfig('1900000001', 'wx0123456789abcdef', '0123456789ABCDEF', keys[0],
                        b'0123456789abcdef0123456789abcdef', {PUBLIC_ID: keys[1].public_key()},
                        'https://print.example.com/api/payment/notify', 'https://print.example.com/api/refund/notify')


def signed_reply(keys, value=None, *, raw=None, status=200, timestamp=NOW):
    body = raw if raw is not None else json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode()
    nonce = 'synthetic-platform-nonce'
    signature = keys[1].sign(f'{timestamp}\n{nonce}\n'.encode() + body + b'\n', padding.PKCS1v15(), hashes.SHA256())
    return HTTPReply(status, {'Wechatpay-Timestamp': str(timestamp), 'Wechatpay-Nonce': nonce,
                              'Wechatpay-Serial': PUBLIC_ID, 'Wechatpay-Signature': base64.b64encode(signature).decode()}, body)


def payment(config):
    return {'mchid': config.mchid, 'appid': config.appid, 'out_trade_no': 'ORDER_001', 'transaction_id': 'WX_TRANSACTION_001',
            'trade_state': 'SUCCESS', 'trade_type': 'NATIVE', 'amount': {'total': 90, 'currency': 'CNY', 'payer_total': 80}}


def notification(config, keys, transaction=None, *, event='TRANSACTION.SUCCESS'):
    nonce, associated = '0123456789ab', 'transaction'
    encrypted = AESGCM(config.api_v3_key).encrypt(nonce.encode(), json.dumps(transaction or payment(config)).encode(), associated.encode())
    payload = {'id': 'synthetic-event-001', 'event_type': event, 'resource_type': 'encrypt-resource',
               'resource': {'algorithm': 'AEAD_AES_256_GCM', 'nonce': nonce, 'associated_data': associated,
                            'ciphertext': base64.b64encode(encrypted).decode()}}
    return signed_reply(keys, payload)


@pytest.mark.parametrize('channel,response,extra', [
    ('native', {'code_url': 'weixin://wxpay/bizpayurl?pr=synthetic'}, {}),
    ('h5', {'h5_url': 'https://wx.tenpay.com/cgi-bin/mmpayweb-bin/checkmweb?prepay_id=synthetic'}, {'client_ip': '203.0.113.1'}),
    ('jsapi', {'prepay_id': 'wx_synthetic_001'}, {'openid': 'synthetic-openid'}),
])
def test_create_channels_sign_exact_request(config, keys, channel, response, extra):
    calls = []

    def transport(method, path, body, headers):
        calls.append(path)
        fields = dict(re.findall(r'(\w+)="([^"]*)"', headers['Authorization']))
        message = f"{method}\n{path}\n{fields['timestamp']}\n{fields['nonce_str']}\n".encode() + body + b'\n'
        keys[0].public_key().verify(base64.b64decode(fields['signature']), message, padding.PKCS1v15(), hashes.SHA256())
        assert fields['serial_no'] == config.merchant_serial
        assert headers['Wechatpay-Serial'] == PUBLIC_ID
        data = json.loads(body)
        assert data['amount'] == {'total': 90, 'currency': 'CNY'}
        assert data['out_trade_no'] == 'ORDER_001'
        if channel == 'h5':
            assert data['scene_info']['payer_client_ip'] == extra['client_ip']
        if channel == 'jsapi':
            assert data['payer']['openid'] == extra['openid']
        return signed_reply(keys, response)

    client = WechatPayV3(config, transport=transport, clock=lambda: NOW)
    assert client.create_order('ORDER_001', 90, '校园文档打印', channel=channel,
                               expires_at=datetime.fromtimestamp(NOW + 600, timezone.utc), **extra) == response
    assert calls == ['/v3/pay/transactions/' + channel]


def test_network_is_disabled_unless_explicit(config, monkeypatch):
    monkeypatch.setattr('backend.app.payments_gateway._network', lambda *_: pytest.fail('Network must never run'))
    with pytest.raises(LivePaymentDisabled):
        WechatPayV3(config).query_order('ORDER_001')


@pytest.mark.parametrize('amount', [0, -1, True, 0.9, '90', 100000001])
def test_invalid_amount_before_transport(config, amount):
    client = WechatPayV3(config, transport=lambda *_: pytest.fail('Invalid amount reached transport'))
    with pytest.raises(GatewayError):
        client.create_order('ORDER_001', amount, '打印')


@pytest.mark.parametrize('order', ['../other', 'x?mchid=other', 'x\n', 'x' * 33])
def test_identifiers_cannot_change_path(config, order):
    with pytest.raises(GatewayError):
        WechatPayV3(config).query_order(order)


def test_query_close_and_refund_contract(config, keys):
    calls = []

    def transport(method, path, body, headers):
        calls.append((method, path, json.loads(body) if body else None))
        return signed_reply(keys, raw=b'', status=204) if path.endswith('/close') else signed_reply(keys, {})

    client = WechatPayV3(config, transport=transport, clock=lambda: NOW)
    client.query_order('ORDER_001')
    assert client.close_order('ORDER_001') == {}
    client.refund('ORDER_001', 'REFUND_001', 90, 90, '已核实未打印')
    client.query_refund('REFUND_001')
    assert calls[0][:2] == ('GET', '/v3/pay/transactions/out-trade-no/ORDER_001?mchid=1900000001')
    assert calls[1][2] == {'mchid': config.mchid}
    assert calls[2][2]['amount'] == {'refund': 90, 'total': 90, 'currency': 'CNY'}
    assert calls[2][2]['out_refund_no'] == 'REFUND_001'


def test_unsigned_close_is_not_accepted(config):
    with pytest.raises(GatewayVerificationError):
        WechatPayV3(config, transport=lambda *_: HTTPReply(204, {}, b''), clock=lambda: NOW).close_order('ORDER_001')


@pytest.mark.parametrize('status,payload', [(200, b''), (204, b'{}')])
def test_signed_close_requires_204_and_an_empty_body(config, keys, status, payload):
    reply = signed_reply(keys, raw=payload, status=status)
    client = WechatPayV3(config, transport=lambda *_: reply, clock=lambda: NOW)
    with pytest.raises(GatewayVerificationError):
        client.close_order('ORDER_001')


@pytest.mark.parametrize('mutate', [
    lambda r: HTTPReply(r.status, r.headers, r.body + b' '),
    lambda r: HTTPReply(r.status, {**r.headers, 'Wechatpay-Serial': 'UNTRUSTED'}, r.body),
    lambda r: HTTPReply(r.status, {**r.headers, 'Wechatpay-Signature': 'WECHATPAY/SIGNTEST/probe'}, r.body),
    lambda r: HTTPReply(r.status, {**r.headers, 'Wechatpay-Signature': 'not-base64'}, r.body),
    lambda r: HTTPReply(r.status, {**r.headers, 'Wechatpay-Timestamp': str(NOW - 301)}, r.body),
])
def test_invalid_response_rejected_before_use(config, keys, mutate):
    reply = mutate(signed_reply(keys, {'code_url': 'weixin://wxpay/bizpayurl?pr=synthetic'}))
    with pytest.raises(GatewayVerificationError):
        WechatPayV3(config, transport=lambda *_: reply, clock=lambda: NOW).create_order('ORDER_001', 90, '打印')


def test_signed_error_is_safe_and_not_retried(config, keys):
    calls = []

    def transport(*_):
        calls.append(1)
        return signed_reply(keys, {'code': 'TRADE_ERROR', 'message': 'sensitive-account-info'}, status=400)

    with pytest.raises(GatewayHTTPError) as error:
        WechatPayV3(config, transport=transport, clock=lambda: NOW).close_order('ORDER_001')
    assert calls == [1] and 'sensitive-account-info' not in str(error.value)


def test_jsapi_launch_signature(config, keys):
    result = WechatPayV3(config, clock=lambda: NOW).jsapi_parameters('wx_synthetic_001')
    message = f"{result['appId']}\n{result['timeStamp']}\n{result['nonceStr']}\n{result['package']}\n".encode()
    keys[0].public_key().verify(base64.b64decode(result['paySign']), message, padding.PKCS1v15(), hashes.SHA256())
    assert result['package'] == 'prepay_id=wx_synthetic_001'


def test_signed_encrypted_payment_and_amount_identity(config, keys):
    reply = notification(config, keys)
    client = WechatPayV3(config, clock=lambda: NOW)
    event_id, data = client.decode_notification(reply.headers, reply.body, expected_event='TRANSACTION.SUCCESS')
    assert event_id == 'synthetic-event-001'
    evidence = client.verify_paid_transaction(data, order_id='ORDER_001', amount_cents=90, channel='native')
    assert evidence['status'] == 'paid' and evidence['amount_cents'] == 90  # not payer_total=80


@pytest.mark.parametrize('field,value', [('mchid', '1900000002'), ('appid', 'wxother'), ('out_trade_no', 'OTHER'),
                                        ('trade_state', 'NOTPAY'), ('transaction_id', '')])
def test_payment_evidence_must_match_saved_order(config, field, value):
    data = payment(config)
    data[field] = value
    with pytest.raises(GatewayVerificationError):
        WechatPayV3(config).verify_paid_transaction(data, order_id='ORDER_001', amount_cents=90)


@pytest.mark.parametrize('amount', [{'total': 91, 'currency': 'CNY'}, {'total': 90, 'currency': 'USD'}, {'total': True, 'currency': 'CNY'}])
def test_payment_evidence_amount_and_currency(config, amount):
    data = payment(config)
    data['amount'] = amount
    with pytest.raises(GatewayVerificationError):
        WechatPayV3(config).verify_paid_transaction(data, order_id='ORDER_001', amount_cents=90)


def test_corrupt_encrypted_notice_is_rejected_even_if_signature_valid(config, keys):
    payload = json.loads(notification(config, keys).body)
    payload['resource']['ciphertext'] = base64.b64encode(b'corrupt').decode()
    reply = signed_reply(keys, payload)
    with pytest.raises(GatewayVerificationError):
        WechatPayV3(config, clock=lambda: NOW).decode_notification(reply.headers, reply.body, expected_event='TRANSACTION.SUCCESS')


def test_wrong_notice_type_and_duplicate_fields(config, keys):
    client = WechatPayV3(config, clock=lambda: NOW)
    reply = notification(config, keys, event='REFUND.SUCCESS')
    with pytest.raises(GatewayVerificationError):
        client.decode_notification(reply.headers, reply.body, expected_event='TRANSACTION.SUCCESS')
    duplicate = signed_reply(keys, raw=b'{"code_url":"a","code_url":"b"}')
    client.transport = lambda *_: duplicate
    with pytest.raises(GatewayVerificationError):
        client.create_order('ORDER_001', 90, '打印')


def test_refund_notification_matches_original_payment(config):
    data = {'mchid': config.mchid, 'out_trade_no': 'ORDER_001', 'out_refund_no': 'REFUND_001',
            'transaction_id': 'WX_TRANSACTION_001',
            'refund_id': 'WX_REFUND_001', 'refund_status': 'SUCCESS', 'amount': {'refund': 90, 'total': 90}}
    client = WechatPayV3(config)
    assert client.verify_refund_result(data, order_id='ORDER_001', refund_id='REFUND_001',
                                       transaction_id='WX_TRANSACTION_001', amount_cents=90, total_cents=90, notification=True)['status'] == 'SUCCESS'
    data['mchid'] = 'OTHER'
    with pytest.raises(GatewayVerificationError):
        client.verify_refund_result(data, order_id='ORDER_001', refund_id='REFUND_001', transaction_id='WX_TRANSACTION_001', amount_cents=90, total_cents=90, notification=True)


def test_h5_paid_trade_type_is_mweb(config):
    data = payment(config)
    data['trade_type'] = 'MWEB'
    assert WechatPayV3(config).verify_paid_transaction(data, order_id='ORDER_001', amount_cents=90, channel='h5')['status'] == 'paid'


def test_refund_cannot_cross_original_transaction(config):
    data = {'out_trade_no': 'ORDER_001', 'out_refund_no': 'REFUND_001', 'transaction_id': 'OTHER_TRANSACTION',
            'refund_id': 'WX_REFUND_001', 'status': 'SUCCESS', 'amount': {'refund': 90, 'total': 90, 'currency': 'CNY'}}
    with pytest.raises(GatewayVerificationError):
        WechatPayV3(config).verify_refund_result(data, order_id='ORDER_001', refund_id='REFUND_001', transaction_id='WX_TRANSACTION_001', amount_cents=90, total_cents=90)


def test_refund_reason_limit_is_utf8_bytes(config):
    with pytest.raises(GatewayError):
        WechatPayV3(config).refund('ORDER_001', 'REFUND_001', 90, 90, '中' * 27)


def test_configuration_files_and_redacted_readiness(config, tmp_path, monkeypatch):
    private, public, api_key = tmp_path/'private.pem', tmp_path/'public.pem', tmp_path/'api.key'
    private.write_bytes(config.private_key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
    public.write_bytes(config.trusted_public_keys[PUBLIC_ID].public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo))
    api_key.write_bytes(config.api_v3_key + b'\n')
    values = {'WECHAT_PAY_MCH_ID': config.mchid, 'WECHAT_PAY_APP_ID': config.appid, 'WECHAT_PAY_CERT_SERIAL': config.merchant_serial,
              'WECHAT_PAY_PRIVATE_KEY_FILE': str(private), 'WECHAT_PAY_PUBLIC_KEY_FILE': str(public), 'WECHAT_PAY_API_V3_KEY_FILE': str(api_key),
              'WECHAT_PAY_PUBLIC_KEY_ID': PUBLIC_ID, 'WECHAT_PAY_NOTIFY_URL': config.notify_url}
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    assert WechatConfig.from_environment().mchid == config.mchid
    app = FastAPI()

    def admin(request: Request):
        if request.headers.get('Authorization') != 'Bearer private-test-admin':
            raise HTTPException(401)

    install_payment_readiness(app, admin)
    with TestClient(app) as client:
        assert client.get('/api/admin/payment-readiness').status_code == 401
        result = client.get('/api/admin/payment-readiness', headers={'Authorization': 'Bearer private-test-admin'}).json()
        assert result['configuration_valid'] and not result['real_money_enabled']
        assert str(private) not in json.dumps(result) and config.mchid not in json.dumps(result)
        assert config.api_v3_key.decode() not in json.dumps(result)
        assert client.get('/api/payment-capabilities').json()['mode'] == 'simulated'
