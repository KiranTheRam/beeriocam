"""Optional browser regression. Install playwright and run playwright install chromium."""

import threading
from pathlib import Path

import pytest
from werkzeug.serving import make_server

from test_app import (add_race, beerio, capture, client, confirm, login,
                      make_tournament, named_groups, tdata)


def test_concurrent_dashboard_updates(client):
    playwright = pytest.importorskip('playwright.sync_api')
    login(client)
    tid = make_tournament(client, groups=named_groups(4, 4, 4, 4),
                          races=3, switches=2, capture_switches=2).get_json()['id']
    a, b = [g['session_id'] for g in tdata(client, tid)['groups'][:2]]
    add_race(client, a, ['A1', 'A2', 'A3', 'A4'])
    add_race(client, b, ['B1', 'B2', 'B3', 'B4'])
    token = client.environ_base['HTTP_CF_ACCESS_JWT_ASSERTION']
    errors = []
    with playwright.sync_playwright() as pw:
        channel = None if Path(pw.chromium.executable_path).exists() else 'chrome'
        browser = pw.chromium.launch(channel=channel)
        page = browser.new_page(extra_http_headers={'Cf-Access-Jwt-Assertion': token})
        page.on('pageerror', lambda exc: errors.append(str(exc)))
        server = make_server('127.0.0.1', 0, beerio.app, threaded=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = f'http://127.0.0.1:{server.server_port}/tournaments/{tid}/dashboard'
            page.goto(url)
            page.wait_for_selector('.finish')
            assert page.locator('.celebrate').count() == 0
            beerio._watcher_beat((tid, 1), a)
            page.evaluate('poll()')
            beerio._watcher_beat((tid, 1), None)
            page.evaluate('poll()')
            assert page.locator('.race-count').all_text_contents() == [
                'Capture offline', 'Race 2 of 3']
            # Deliver both finishes in one poll, including a formatted lap time.
            for sid, label in ((a, 'A'), (b, 'B')):
                rid = capture(client, sid, {'1st': label + '3', '2nd': label + '2',
                                            '3rd': label + '4', '4th': label + '1'},
                              laps={label + '3': [63.5]})
                confirm(client, sid, rid)
            page.evaluate('poll()')
            assert page.locator('#dashConn').inner_text() == 'LIVE'
            assert page.locator('#dashFast b').inner_text() == '1:03.5'
            assert page.locator('.celebrate strong').all_text_contents() == ['A3', 'B3']
            assert page.locator('.standing .up').count() >= 2
            page.locator('.finish').first.click()
            pinned = page.locator('#dashRace').input_value()

            # Advancing one console must leave the other and history intact.
            page.evaluate("window.other = document.querySelectorAll('.finish')[1]")
            add_race(client, a, ['A2', 'A3', 'A1', 'A4'])
            page.evaluate('poll()')
            assert page.evaluate("window.other === document.querySelectorAll('.finish')[1]")
            assert page.locator('#dashRace').input_value() == pinned
            page.locator('#closeHistory').click()
            assert page.locator('.lane-head strong').all_text_contents() == ['Group C', 'Group B']
            assert 'GROUP A' in page.locator('.finish').first.text_content()
            assert not errors
        finally:
            browser.close()
            server.shutdown()
            thread.join()
            server.server_close()
