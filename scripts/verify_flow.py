"""Verify real HTTP and a separate simulator process with isolated temporary data."""
from __future__ import annotations

import hashlib
import argparse
import io
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import time

import httpx
from pypdf import PdfReader
from process_control import stop_owned_process

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--api-only', action='store_true', help='Verify before the frontend has been built.')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='campus-print-qa-') as scratch:
        test_root = Path(scratch)
        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            port = sock.getsockname()[1]
        env = os.environ.copy()
        env.update(PRINT_DATA_DIR=str(test_root / 'server'),
                   PRINT_AGENT_STATE_DIR=str(test_root / 'agent'),
                   PRINT_API_URL=f'http://127.0.0.1:{port}',
                   PRINT_AGENT_ID='integration-simulator', PRINT_AGENT_MODE='simulator',
                   PRINT_SIMULATION_SECONDS='0', ADMIN_TOKEN=secrets.token_urlsafe(32),
                   AGENT_TOKEN=secrets.token_urlsafe(32), PYTHONUTF8='1')
        flags = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
        with (test_root / 'server.log').open('w+', encoding='utf-8') as log:
            process = subprocess.Popen([sys.executable, '-m', 'uvicorn', 'backend.app.main:app',
                                        '--host', '127.0.0.1', '--port', str(port), '--no-access-log'],
                                       cwd=ROOT, env=env, stdout=log, stderr=log, creationflags=flags)
            try:
                with httpx.Client(base_url=env['PRINT_API_URL'], timeout=10, trust_env=False,
                                  headers={'X-Session-Token': secrets.token_urlsafe(32)}) as client:
                    for _ in range(100):
                        try:
                            if client.get('/api/health').status_code == 200:
                                break
                        except (httpx.ConnectError, httpx.TimeoutException):
                            time.sleep(0.1)
                    else:
                        raise AssertionError('API did not start')

                    def check(response, expected=200):
                        assert response.status_code == expected, (response.status_code, response.text[:300])
                        return response.json()

                    def run_agent():
                        result = subprocess.run([sys.executable, '-m', 'agent.main', '--once'], cwd=ROOT,
                                                env=env, capture_output=True, timeout=30, creationflags=flags)
                        assert result.returncode == 0, result.stderr.decode('utf-8', errors='replace')

                    payload = (ROOT / 'samples/demo-3-pages.pdf').read_bytes()
                    upload = check(client.post('/api/files', files={'file': ('demo.pdf', payload, 'application/pdf')}), 201)
                    assert upload['page_count'] == 3
                    quote = check(client.post('/api/quotes', json={
                        'file_id': upload['id'], 'pages': 'all', 'copies': 2, 'duplex': True}), 201)
                    assert (quote['faces'], quote['sheets'], quote['amount_cents']) == (6, 4, 90)
                    final = client.get(quote['preview_url'])
                    assert final.status_code == 200 and hashlib.sha256(final.content).hexdigest() == quote['sha256']
                    assert len(PdfReader(io.BytesIO(final.content)).pages) == 3
                    foreign = {'X-Session-Token': secrets.token_urlsafe(32)}
                    assert client.get(quote['preview_url'], headers=foreign).status_code == 404
                    body = {'quote_id': quote['id'], 'device_id': 'sim-hp-01',
                            'mode': 'onsite', 'release_mode': 'immediate'}
                    order = check(client.post('/api/orders', json=body), 201)
                    duplicate = check(client.post('/api/orders', json=body), 201)
                    assert duplicate['id'] == order['id']
                    url = '/api/orders/' + order['id']
                    assert client.get(url, headers=foreign).status_code == 404
                    for _ in range(2):
                        assert check(client.post(url + '/pay-simulated'))['print_status'] == 'queued'
                    run_agent()
                    first = check(client.get(url))
                    assert first['print_status'] == 'simulated'
                    assert sum(e['type'] == 'simulated_payment' for e in first['events']) == 1
                    assert sum(e['type'] == 'leased' for e in first['events']) == 1
                    run_agent()  # Restart with the same durable agent state.
                    second = check(client.get(url))
                    assert sum(e['type'] == 'leased' for e in second['events']) == 1
                    print('PASS: HTTP upload, final PDF hash, 6 faces / 4 sheets, guest isolation, idempotent payment and restart.')

                    quote2 = check(client.post('/api/quotes', json={
                        'file_id': upload['id'], 'pages': '1,3', 'copies': 1, 'duplex': False}), 201)
                    assert quote2['page_count'] == 2
                    body.update(quote_id=quote2['id'], mode='remote', release_mode='on_arrival')
                    held = check(client.post('/api/orders', json=body), 201)
                    held_url = '/api/orders/' + held['id']
                    assert check(client.post(held_url + '/pay-simulated'))['print_status'] == 'held'
                    run_agent()
                    assert check(client.get(held_url))['print_status'] == 'held'
                    assert check(client.post(held_url + '/release'))['print_status'] == 'queued'
                    run_agent()
                    assert check(client.get(held_url))['print_status'] == 'simulated'
                    assert client.get('/api/admin/overview').status_code == 401
                    admin = {'Authorization': 'Bearer ' + env['ADMIN_TOKEN']}
                    overview = check(client.get('/api/admin/overview', headers=admin))
                    assert overview['stats']['order_count'] == 2
                    if not args.api_only:
                        for page in ('/', '/admin', '/demo-3-pages.pdf'):
                            assert client.get(page).status_code == 200, page
                    assert client.get('/api/does-not-exist').status_code == 404
                    print('PASS: selected pages, held remote order, release, separate agent execution and admin authentication.')
            except BaseException:
                log.flush()
                log.seek(0)
                print(log.read()[-2500:], file=sys.stderr)
                raise
            finally:
                stop_owned_process(process)


if __name__ == '__main__':
    main()
