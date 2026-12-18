"""Optional browser regression. Install playwright and run playwright install chromium."""

import threading
from pathlib import Path

import pytest
from werkzeug.serving import make_server

from test_app import (add_race, beerio, capture, client, confirm, login,
                      make_tournament, named_groups, tdata)


@pytest.fixture()
def browser_page(client):
    playwright = pytest.importorskip('playwright.sync_api')
    login(client)
    token = client.environ_base['HTTP_CF_ACCESS_JWT_ASSERTION']
    errors = []
    with playwright.sync_playwright() as pw:
        channel = None if Path(pw.chromium.executable_path).exists() else 'chrome'
        browser = pw.chromium.launch(channel=channel)
        context = browser.new_context(extra_http_headers={'Cf-Access-Jwt-Assertion': token})
        page = context.new_page()
        page.on('pageerror', lambda exc: errors.append(str(exc)))
        server = make_server('127.0.0.1', 0, beerio.app, threaded=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield page, f'http://127.0.0.1:{server.server_port}'
            assert not errors
        finally:
            browser.close()
            server.shutdown()
            thread.join()
            server.server_close()


def test_concurrent_dashboard_updates(client, browser_page):
    page, base = browser_page
    tid = make_tournament(client, groups=named_groups(4, 4, 4, 4),
                          races=3, switches=2, capture_switches=2).get_json()['id']
    a, b = [g['session_id'] for g in tdata(client, tid)['groups'][:2]]
    add_race(client, a, ['A1', 'A2', 'A3', 'A4'])
    add_race(client, b, ['B1', 'B2', 'B3', 'B4'])
    url = f'{base}/tournaments/{tid}/dashboard'
    page.goto(url)
    page.wait_for_selector('.finish')
    assert page.locator('.celebrate').count() == 0
    beerio._watcher_beat((tid, 1), a)
    page.evaluate('poll()')
    assert page.locator('.watcher.active .wheel').inner_text() == '1'
    beerio._watcher_beat((tid, 1), None)
    page.evaluate('poll()')
    assert page.locator('.watcher.standby .wheel').inner_text() == '1'
    assert page.locator('.watcher.offline .wheel').inner_text() == '2'
    assert page.locator('.race-count').all_text_contents() == [
        'Race 2 of 3', 'Race 2 of 3']
    # A feed that drops says so on its own panel. Switch 2 never had one.
    beerio._watcher_seen.clear()
    page.evaluate('poll()')
    assert page.locator('.race-count').all_text_contents() == [
        'Capture offline', 'Race 2 of 3']
    beerio._watcher_beat((tid, 1), a)
    page.evaluate('poll()')
    assert page.locator('.race-count.lost').count() == 0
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
    assert page.locator('.scorecard tbody tr').count() == 4
    assert page.locator('.scorecard').first.locator('.win').all_text_contents() == [
        '#1 +15', '#1 +15']

    # Advancing one console must leave the other and history intact.
    page.evaluate("window.other = document.querySelectorAll('.finish')[1]")
    add_race(client, a, ['A2', 'A3', 'A1', 'A4'])
    page.evaluate('poll()')
    assert page.evaluate("window.other === document.querySelectorAll('.finish')[1]")
    assert page.locator('.scorecard tbody tr').count() == 5
    assert page.locator('.lane-head strong').all_text_contents() == ['Group C', 'Group B']
    assert 'GROUP A' in page.locator('.finish').first.text_content()


def test_grand_final_dashboard(client, browser_page):
    page, base = browser_page
    tid = make_tournament(client, name='Friday Night Cup', final_races=3).get_json()['id']
    a, b = [g['session_id'] for g in tdata(client, tid)['groups']]
    for track in ['Riverside Park', 'Sunset Circuit']:
        add_race(client, a, ['Maya', 'Ishaan', 'Chris', 'Sam'], track)
        add_race(client, b, ['Dylan', 'Alex', 'Jordan'], track)
    url = f'{base}/tournaments/{tid}'
    page.goto(url)
    page.evaluate('openAdvanceModal()')
    page.select_option('#advanceSwitch', '2')
    assert page.input_value('#advanceRaces') == '3'
    page.select_option('#advanceRaces', '4')
    page.click('#advanceBtn')
    page.wait_for_selector('#advanceModal', state='hidden')
    final = tdata(client, tid)['final']
    assert final['switch'] == 2 and final['races_target'] == 4
    sid = final['session_id']
    page.goto(f'{url}/dashboard')
    page.wait_for_selector('.starter')
    assert page.locator('.starter strong').all_text_contents() == final['players']
    assert '30 pts' in page.locator('.starter').first.inner_text()
    # The finalists have the screen to themselves.
    assert page.locator('.finish').count() == 0
    assert page.locator('#dashMain aside').is_hidden()
    assert page.locator('#heatResults').is_hidden()
    rid = capture(client, sid, {'1st': 'Maya', '2nd': 'Alex', '3rd': 'Ishaan', '4th': 'Dylan'})
    page.evaluate('poll()')
    assert page.locator('.starter').count() == 4
    confirm(client, sid, rid, 'Summit Pass')
    page.evaluate('poll()')
    assert page.locator('.standings').count() == 1
    assert page.locator('#dashMain .scorecard td').all_text_contents() == [
        '#1 +15', '#4 +8', '#3 +10', '#2 +12']
    assert page.locator('.standing').count() == 4
    assert page.locator('#dashMain').locator('.starter, .placings, .curve').count() == 0
    add_race(client, sid, ['Dylan', 'Maya', 'Alex', 'Ishaan'], 'Harbor Loop')
    page.evaluate('poll()')
    assert page.locator('.finish strong').inner_text() == 'Dylan'
    assert page.locator('aside .through strong').inner_text() == 'Maya'
    assert page.locator('.lane-head h2').inner_text().lower() == 'switch 2'
    add_race(client, sid, ['Maya', 'Dylan', 'Alex', 'Ishaan'], 'Mountain Road')
    add_race(client, sid, ['Maya', 'Dylan', 'Alex', 'Ishaan'], 'Final Stretch')
    assert client.post(f'/tournaments/{tid}/complete', json={}).get_json()['success']
    page.evaluate('poll()')
    assert page.locator('.podium h2').inner_text() == 'Maya'
    assert page.locator('.podium.celebrate .crown').count() == 1
    assert page.locator('aside tbody tr').count() == 4
    assert page.locator('#heatResults').is_hidden()
    assert page.locator('#watchers').is_hidden()
    page.emulate_media(reduced_motion='reduce')
    page.set_viewport_size({'width': 375, 'height': 812})
    page.reload()
    page.wait_for_selector('.podium')
    assert page.locator('.celebrate').count() == 0
    assert page.locator('#heatResults tbody tr').count() == 4
    assert page.locator('#heatResults').is_visible()
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')


def test_final_ties_share_a_place(client, browser_page):
    page, base = browser_page
    tid = make_tournament(client, groups=[[{'name': n} for n in 'ABCD']],
                          races=2).get_json()['id']
    sid = tdata(client, tid)['final']['session_id']
    for order in ('ABCD', 'ABDC'):
        add_race(client, sid, list(order))
    page.goto(f'{base}/tournaments/{tid}/dashboard')
    page.wait_for_selector('aside .standing')
    # A 30, B 24, then C and D level on 18 with no wins.
    assert page.locator('aside .rank').all_text_contents() == ['1', '2', '3', '3']
    assert client.post(f'/tournaments/{tid}/complete', json={}).get_json()['success']
    page.evaluate('poll()')
    assert page.locator('.step b').all_text_contents() == ['2', '1', '3']
    assert page.locator('.podium p').inner_text().startswith('3rd')


def test_long_names_break_between_words(client, browser_page):
    page, base = browser_page
    names = ['Bartholomew The Magnificent', 'Alexandria von Hohenzollern',
             'Maximiliano', 'Christopher J']
    tid = make_tournament(client, groups=[[{'name': n} for n in names]],
                          races=2).get_json()['id']
    add_race(client, tdata(client, tid)['final']['session_id'], names)
    page.goto(f'{base}/tournaments/{tid}/dashboard')
    page.wait_for_selector('.scorecard')
    page.evaluate('document.fonts.ready')
    for size in ({'width': 1920, 'height': 1080}, {'width': 1280, 'height': 720},
                 {'width': 390, 'height': 844}):
        page.set_viewport_size(size)
        page.wait_for_timeout(200)
        # Every word sits on one line, inside its column.
        assert page.evaluate("""() => {
          const bad = [];
          for (const el of document.querySelectorAll('thead th:not(:first-child), .standing strong')) {
            const text = el.firstChild, box = el.getBoundingClientRect();
            for (const word of text.data.matchAll(/\\S+/g)) {
              const range = document.createRange();
              range.setStart(text, word.index);
              range.setEnd(text, word.index + word[0].length);
              const lines = range.getClientRects();
              if (lines.length > 1 || lines[0].right > box.right + 1) bad.push(word[0]);
            }
          }
          return bad;
        }""") == []


def test_every_race_fits_on_desktop(client, browser_page):
    page, base = browser_page
    page.emulate_media(reduced_motion='reduce')
    tid = make_tournament(client, groups=named_groups(4, 4, 4, 4), races=6,
                          switches=4, capture_switches=4).get_json()['id']
    url = f'/tournaments/{tid}'
    groups = tdata(client, tid)['groups']
    tracks = ['Riverside Park', 'Sunset Circuit', "DK’s Jungle Parkway (N64)",
              'Harbor Loop', 'Maple Treeway', 'Moonlight Road']
    for group in groups:
        for track in tracks:
            add_race(client, group['session_id'], group['players'], track)
    page.goto(base + url + '/dashboard')
    page.wait_for_selector('.scorecard')
    page.evaluate('document.fonts.ready')

    def check_desktop(races):
        assert page.locator('[data-result]').count() == races
        assert page.locator('button, a, dialog, select, input, [tabindex]').count() == 0
        for width, height in [(1280, 720), (1024, 768), (1920, 1080), (1080, 1920), (1536, 610)]:
            page.set_viewport_size({'width': width, 'height': height})
            # Chrome may settle the viewport and container queries on different frames.
            page.wait_for_function("""() => {
              const panels = document.querySelectorAll(
                'html, .lane, aside, .podium, .standings, .standing, .scorecard th, .scorecard td');
              return Array.from(panels).filter(el => el.checkVisibility()).every(el =>
                el.clientHeight > 0 && el.scrollWidth <= el.clientWidth + 1 &&
                el.scrollHeight <= el.clientHeight + 1);
            }""", timeout=2500)

    check_desktop(24)
    finalists = [group['players'][0] for group in groups]
    client.post(url + '/advance', json={'players': finalists, 'switch': 3})
    sid = tdata(client, tid)['final']['session_id']
    for track in tracks:
        add_race(client, sid, finalists, track)
    page.evaluate('poll()')
    check_desktop(30)
    client.post(url + '/complete', json={})
    page.evaluate('poll()')
    check_desktop(30)
    page.set_viewport_size({'width': 375, 'height': 812})
    page.wait_for_function('document.documentElement.scrollHeight > innerHeight')
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    assert page.locator('[data-result]').count() == 30


def timed_race(client, sid, order, track='Test Track', laps=3):
    """A captured race where every driver has lap times, slower down the order."""
    times = {name: [40 + i + lap % 2 * .5 - (lap == 1 and not i) for lap in range(laps)]
             for i, name in enumerate(order)}
    places = dict(zip(['1st', '2nd', '3rd', '4th'], order))
    confirm(client, sid, capture(client, sid, places, times), track)


# Every lap table is whole, inside its banner and clear of the winner's name,
# and the banner's own labels were not squeezed to make room for it.
LAPS_FIT = """() => Array.from(document.querySelectorAll('.finish.timed')).every(banner => {
  const box = banner.getBoundingClientRect();
  const table = banner.querySelector('.laps').getBoundingClientRect();
  const copy = banner.querySelector('.finish-copy').getBoundingClientRect();
  const cells = Array.from(banner.querySelectorAll('.laps td'));
  return !banner.querySelector('.eyebrow').style.fontSize &&
    table.height > 0 && table.top >= box.top - 1 && table.bottom <= box.bottom + 1 &&
    table.left >= box.left - 1 && table.right <= box.right + 1 &&
    (copy.bottom <= table.top + 1 || copy.right <= table.left + 1) &&
    cells.every(cell => cell.scrollWidth <= cell.clientWidth + 1 &&
                        cell.getBoundingClientRect().right <= table.right + 1);
})"""


def test_lap_times_sit_on_the_race_banner(client, browser_page):
    page, base = browser_page
    page.emulate_media(reduced_motion='reduce')
    screens = [(1920, 1080), (1280, 720), (1024, 768), (1080, 1920), (1536, 610), (375, 812)]

    def fits(tables):
        assert page.locator('.laps').count() == tables
        for width, height in screens:
            page.set_viewport_size({'width': width, 'height': height})
            page.wait_for_function(LAPS_FIT, timeout=2500)
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')

    # Four narrow lanes. The last heat was typed in, so it has no times to show.
    tid = make_tournament(client, groups=named_groups(4, 4, 4, 4), races=6,
                          switches=4, capture_switches=4).get_json()['id']
    groups = tdata(client, tid)['groups']
    for group in groups:
        for track in ['Riverside Park', 'Sunset Circuit', 'Harbor Loop', 'Maple Treeway']:
            add_race(client, group['session_id'], group['players'], track)
    for group in groups[:3]:
        timed_race(client, group['session_id'], group['players'], "DK’s Jungle Parkway (N64)")
    add_race(client, groups[3]['session_id'], groups[3]['players'])
    page.goto(f'{base}/tournaments/{tid}/dashboard')
    page.wait_for_selector('.laps')
    page.evaluate('document.fonts.ready')
    assert page.locator('.lane').nth(3).locator('.laps, .timed').count() == 0
    first = page.locator('.laps').first
    assert first.locator('thead').inner_text().split() == [
        'FINISH', 'LAP', '1', 'LAP', '2', 'LAP', '3', 'TOTAL']
    assert [row.split() for row in first.locator('tbody tr').all_inner_texts()] == [
        ['1', 'A1', '40.0', '39.5', '40.0', '–'], ['2', 'A2', '41.0', '41.5', '41.0', '–'],
        ['3', 'A3', '42.0', '42.5', '42.0', '–'], ['4', 'A4', '43.0', '43.5', '43.0', '–']]
    assert first.locator('.best').all_inner_texts() == ['39.5']
    fits(3)

    # Two wide lanes, one of them on a seven-lap course.
    tid = make_tournament(client, groups=named_groups(4, 4, 4, 4), races=3,
                          switches=2, capture_switches=2).get_json()['id']
    groups = tdata(client, tid)['groups']
    timed_race(client, groups[0]['session_id'], groups[0]['players'], 'Baby Park', laps=7)
    timed_race(client, groups[1]['session_id'], groups[1]['players'])
    page.set_viewport_size({'width': 1920, 'height': 1080})
    page.goto(f'{base}/tournaments/{tid}/dashboard')
    page.wait_for_selector('.laps')
    assert page.locator('.laps').first.locator('thead').inner_text().split() == [
        'FINISH', 'BEST', 'LAP', 'TOTAL']
    assert page.locator('.laps').first.locator('tbody tr').first.inner_text().split() == [
        '1', 'A1', '39.5', '–']
    fits(2)

    # The Grand Final, from its first race to its last.
    for i, group in enumerate(groups):
        for _ in range(2 if i < 2 else 3):
            add_race(client, group['session_id'], group['players'])
    finalists = [group['players'][0] for group in groups]
    client.post(f'/tournaments/{tid}/advance', json={'players': finalists, 'switch': 1})
    sid = tdata(client, tid)['final']['session_id']
    for _ in range(3):
        timed_race(client, sid, finalists)
        page.evaluate('poll()')
        fits(1)


def test_tournament_race_settings(client, browser_page):
    page, base = browser_page
    page.goto(base)
    page.evaluate("openNewTournamentModal('rotation')")
    assert page.locator('#finalRacesGroup').is_hidden()
    page.wait_for_selector('#tournamentNameInput:focus')
    page.evaluate("setTournamentMode('tournament')")
    page.fill('#tournamentNameInput', 'Sunday Cup')
    page.select_option('#tournamentRacesSelect', '2')
    page.select_option('#tournamentFinalRaces', '6')
    page.evaluate('addTournamentPlayerInput()')
    for i in range(5):
        page.locator('.t-player-name').nth(i).fill(f'Guest {i}')
    assert page.evaluate('currentTournamentNames().length') == 5
    page.wait_for_selector('.plan-total:has-text("10 races")', timeout=5000)
    page.click('#drawControls button')
    page.wait_for_selector('.draw-col:nth-child(2)')
    page.click('#createTournamentBtn')
    page.wait_for_url('**/tournaments/*')
    tid = int(page.url.split('/')[-1])
    page.evaluate('openEditTournamentModal()')
    assert page.input_value('#editTournamentRaces') == '2'
    assert page.input_value('#editFinalRaces') == '6'
    page.select_option('#editFinalRaces', '4')
    page.click('#editTournamentBtn')
    page.wait_for_selector('#editTournamentModal', state='hidden')
    o = tdata(client, tid)
    assert o['final_races'] == 4 and o['races_per_heat'] == 2


def test_crowned_dashboard_cycles_tracks_and_shows_penalties(client, browser_page):
    page, base = browser_page
    players = ['Maya', 'Alex', 'Dylan', 'Ishaan']
    tid = make_tournament(client, name='Friday Night Cup', races=6,
                          groups=[players]).get_json()['id']
    sid = tdata(client, tid)['final']['session_id']
    tracks = ['Crown City', 'Whistlestop Summit', 'DK Spaceport',
              'Mario Bros. Circuit', 'Great Block Ruins', 'Rainbow Road']
    for track in tracks:
        timed_race(client, sid, players, track)
    rid = client.get(f'/sessions/{sid}/data').get_json()['races'][0]['id']
    client.patch(f'/sessions/{sid}/races/{rid}', json={
        'drink_deductions': {'Maya': 5, 'Ishaan': 10, 'Alex': 3, 'Dylan': 2}})
    client.post(f'/tournaments/{tid}/complete', json={})
    page.emulate_media(reduced_motion='reduce')
    page.set_viewport_size({'width': 1280, 'height': 720})
    page.goto(f'{base}/tournaments/{tid}/dashboard')
    page.wait_for_selector('.lap-recap')
    page.evaluate('document.fonts.ready')
    assert page.locator('.lap-recap .page-count').inner_text() == '1 / 2'
    assert 'Maya' in page.locator('.recap-line').nth(1).inner_text()
    assert '−10 pts' in page.locator('.drink-grid').inner_text()
    assert '+-' not in page.locator('.scorecard').inner_text()
    assert page.evaluate("""() => {
        const recap = document.querySelector('#tournamentRecap').getBoundingClientRect();
        const drinks = document.querySelector('.drink-recap').getBoundingClientRect();
        return drinks.bottom <= recap.bottom + 1 && document.documentElement.scrollHeight <= innerHeight;
    }""")
    page.evaluate('recapPage++; renderRecap(tournament.recap)')
    assert 'Rainbow Road' in page.locator('.lap-recap').inner_text()
    assert 'Dylan' in page.locator('.drink-grid').inner_text()
    page.set_viewport_size({'width': 375, 'height': 812})
    page.locator('.lap-recap .page-count').wait_for(state='detached')
    assert page.locator('.lap-recap .recap-line > strong').all_text_contents() == tracks
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')


def test_penalty_refreshes_open_tournament_standings(client, browser_page):
    page, base = browser_page
    tid = make_tournament(client).get_json()['id']
    group = tdata(client, tid)['groups'][0]
    sid = group['session_id']
    add_race(client, sid, group['players'])
    rid = client.get(f'/sessions/{sid}/data').get_json()['races'][0]['id']
    page.goto(f'{base}/tournaments/{tid}')
    page.evaluate('pollTournamentState()')
    leader = page.locator('#tourneyGroups .player-name').first
    assert leader.inner_text() == 'Maya'
    client.patch(f'/sessions/{sid}/races/{rid}', json={'drink_deductions': {'Maya': 8}})
    page.evaluate('pollTournamentState()')
    assert leader.inner_text() == 'Ishaan'


def test_dashboard_item_review_and_crowned_leaders(client, browser_page):
    page, base = browser_page
    tid = make_tournament(client, name='Friday Night Cup', groups=named_groups(4),
                          races=6).get_json()['id']
    sid = tdata(client, tid)['final']['session_id']
    beerio.set_setting('auto_confirm', '1')
    headers = {'X-Capture-Token': 'testtoken'}
    places = {'1st': 'A1', '2nd': 'A2', '3rd': 'A3', '4th': 'A4'}

    def capture_items(key, status):
        return client.post('/api/capture/race', headers=headers, json={
            'session_id': sid, 'capture_id': key, 'track_name': 'Crown City',
            'results': {'places': places, 'item_review': status}}).get_json()['race_id']

    rid = capture_items('alpha', 'queued')
    url = f'/api/capture/race/{rid}/items'
    page.set_viewport_size({'width': 1280, 'height': 720})
    page.goto(f'{base}/tournaments/{tid}/dashboard')
    badge = page.locator('#itemStatus')
    badge.wait_for()
    assert '1 queued' in badge.inner_text()
    client.post(url, headers=headers, json={'capture_id': 'alpha', 'status': 'running'})
    page.evaluate('poll()')
    assert 'Reviewing 1' in badge.inner_text()
    capture_items('beta', 'recording')
    for track in ('Mario Bros. Circuit', 'Rainbow Road', 'DK Spaceport', 'Peach Beach'):
        timed_race(client, sid, list(places.values()), track)
    client.post(f'/tournaments/{tid}/complete', json={})
    page.evaluate('poll()')
    assert 'Recording unavailable' in badge.inner_text()
    assert page.locator('#itemLeaders').is_hidden()
    client.post(url, headers=headers, json={
        'capture_id': 'alpha', 'status': 'complete', 'events': [
            {'seat': 2, 'item': 'red shell', 'action': 'used', 'second': 40},
            {'seat': 4, 'item': 'red shell', 'action': 'hit', 'second': 41}]})
    page.evaluate('poll()')
    assert page.locator('#itemLeaders strong').all_text_contents() == ['A2', 'A2', 'A4']
    assert '1 failed' in badge.inner_text()
    assert 'Public Enemy #1' in page.locator('#awardWidget').inner_text()
    assert page.locator('.awards-stage').count() == 0
    assert page.evaluate('document.documentElement.scrollHeight <= innerHeight')
    page.set_viewport_size({'width': 375, 'height': 812})
    page.wait_for_selector('#dashFast')
    page.wait_for_selector('#awardWidget h3:has-text("Shell Magnet")')
    assert page.locator('#awardWidget strong').all_text_contents() == ['A4', 'A2', 'A4', 'A1']
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')


def test_awards_on_host_and_dashboard_before_champion(client, browser_page, monkeypatch):
    host, base = browser_page
    tid = make_tournament(client, name='Friday Night Cup', races=2,
                          groups=[['Alex', 'Maya', 'Dylan', 'Ishaan']]).get_json()['id']
    sid = tdata(client, tid)['final']['session_id']
    add_race(client, sid, ['Alex', 'Maya', 'Dylan', 'Ishaan'])
    rid = client.get(f'/sessions/{sid}/data').get_json()['races'][0]['id']
    client.patch(f'/sessions/{sid}/races/{rid}', json={'drink_deductions': {'Dylan': 4}})
    monkeypatch.setattr(beerio, 'AWARD_INTRO_MS', 650)
    monkeypatch.setattr(beerio, 'AWARD_CARD_MS', 2500)
    url = f'{base}/tournaments/{tid}'
    screen = host.context.new_page()
    screen.set_viewport_size({'width': 1280, 'height': 720})
    screen.goto(url + '/dashboard')
    screen.wait_for_selector('.finish')
    host.goto(url)
    host.on('dialog', lambda prompt: prompt.accept())
    host.locator('#finalPanel button:has-text("CROWN CHAMPION")').click()
    host.wait_for_selector('.awards-stage')
    screen.wait_for_selector('.awards-stage strong:has-text("Dylan")', timeout=3500)
    assert 'Unfinished Business' in host.locator('.awards-stage h2').text_content()
    assert screen.locator('.podium, #awardWidget, .awards-stage button').count() == 0
    host.set_viewport_size({'width': 375, 'height': 812})
    remote = host.locator('.award-remote button')
    assert remote.count() == 4 and all(b.is_visible() for b in remote.all())
    assert host.evaluate("document.querySelector('.awards-stage').scrollWidth <= innerWidth")
    screen.reload()
    screen.wait_for_selector('.awards-stage strong:has-text("Dylan")')
    screen.wait_for_selector('.awards-stage h2:has-text("Most Wins")', timeout=4500)
    assert screen.locator('.podium').count() == 0
    screen.wait_for_selector('.podium h2:has-text("Alex")', timeout=6000)
    host.wait_for_selector('#recordTakeover .rt-kicker:has-text("YOUR CHAMPION")', timeout=5000)
    assert screen.locator('#awardWidget strong').inner_text() == 'Dylan'
    assert screen.locator('.awards-stage').count() == 0
    screen.close()


def test_host_steps_back_and_replays_awards_on_every_screen(client, browser_page, monkeypatch):
    host, base = browser_page
    tid = make_tournament(client, name='Replay Cup', races=2,
                          groups=[['Alex', 'Maya', 'Dylan', 'Ishaan']]).get_json()['id']
    sid = tdata(client, tid)['final']['session_id']
    add_race(client, sid, ['Alex', 'Maya', 'Dylan', 'Ishaan'])
    rid = client.get(f'/sessions/{sid}/data').get_json()['races'][0]['id']
    client.patch(f'/sessions/{sid}/races/{rid}', json={'drink_deductions': {'Dylan': 4}})
    monkeypatch.setattr(beerio, 'AWARD_INTRO_MS', 300)
    monkeypatch.setattr(beerio, 'AWARD_CARD_MS', 60000)   # only the host moves it
    url = f'{base}/tournaments/{tid}'
    screen = host.context.new_page()
    screen.set_viewport_size({'width': 1280, 'height': 720})
    screen.goto(url + '/dashboard')
    screen.wait_for_selector('.finish')
    host.goto(url)
    host.on('dialog', lambda prompt: prompt.accept())
    host.locator('#finalPanel button:has-text("CROWN CHAMPION")').click()

    def both_show(title):
        for page in (host, screen):
            page.wait_for_selector(f'.awards-stage h2:has-text("{title}")', timeout=4000)

    both_show('Unfinished Business')
    host.keyboard.press('ArrowRight')
    both_show('Most Wins')
    host.locator('.award-remote button:has-text("Back")').click()
    both_show('Unfinished Business')
    host.keyboard.press(' ')
    for page in (host, screen):
        page.wait_for_selector('.awards-stage footer span:has-text("Paused")', timeout=4000)
    host.wait_for_selector('.award-remote button:has-text("Resume")')
    assert screen.locator('.award-remote').count() == 0
    host.locator('.award-remote button:has-text("Skip to champion")').click()
    screen.wait_for_selector('.podium h2:has-text("Alex")', timeout=4000)
    host.wait_for_selector('#recordTakeover .rt-kicker:has-text("YOUR CHAMPION")', timeout=4000)

    host.reload()
    host.locator('#finalPanel button:has-text("REPLAY AWARDS")').click()
    both_show('Unfinished Business')
    host.locator('.award-remote button:has-text("End replay")').click()
    for page in (host, screen):
        page.wait_for_selector('.awards-stage', state='detached', timeout=4000)
    host.wait_for_selector('#recordTakeover .rt-kicker:has-text("YOUR CHAMPION")', timeout=4000)
    assert tdata(client, tid)['champion'] == 'Alex'
    screen.close()
