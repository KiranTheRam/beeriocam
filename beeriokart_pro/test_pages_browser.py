"""Browser checks for the everyday pages: the race modal, and the
layouts a phone gets. Uses the same Chromium fixture as the dashboard
tests."""

from test_app import (VIEWER_EMAIL, access_token, add_race, capture,
                      client, confirm, make_session, make_tournament,
                      named_groups, tdata)  # noqa: F401  (client: fixture)
from test_dashboard_browser import browser_page  # noqa: F401  (fixture)

PHONE = {'width': 390, 'height': 844}
DESKTOP = {'width': 1280, 'height': 800}

# How far past the right edge of the screen the widest of these goes.
OVERHANG = """sel => Math.max(0, ...[...document.querySelectorAll(sel)]
  .filter(el => el.getClientRects().length)
  .map(el => Math.round(el.getBoundingClientRect().right - innerWidth)))"""


def _raced_session(client):
    """A session with a captured race (lap times), one entered by hand,
    and one still waiting for review."""
    sid = make_session(client, players=('Ann', 'Bartholomew', 'Cy'))
    places = {'1st': 'Ann', '2nd': 'Bartholomew', '3rd': 'Cy'}
    laps = {'Ann': [40.0, 39.5], 'Bartholomew': [41.0, 40.2], 'Cy': [42.0, 43.1]}
    confirm(client, sid, capture(client, sid, places, laps), 'Crown City')
    add_race(client, sid, ['Cy', 'Ann', 'Bartholomew'], 'Baby Park')
    capture(client, sid, places, laps)
    return sid


def test_race_modal_opens_without_the_track_list(client, browser_page):
    """Opening Add, Review or Edit Race used to drop the track list over
    the finishing order. It opens when asked for, not on its own."""
    page, base = browser_page
    sid = _raced_session(client)
    page.set_viewport_size(DESKTOP)
    page.goto(f'{base}/sessions/{sid}')
    is_open = "document.querySelector('#trackDropdownList').classList.contains('open')"

    page.click('button[onclick="openRaceModal()"]')
    page.wait_for_selector('#trackSearch:focus')
    assert not page.evaluate(is_open)
    page.keyboard.type('ba')                       # typing asks for it
    assert page.evaluate(is_open)
    page.evaluate('closeRaceModal()')

    page.click('button[onclick^="reviewPendingRace"]')
    page.wait_for_selector('#raceModal.active')
    page.wait_for_timeout(120)
    assert not page.evaluate(is_open)
    page.click('#trackSearch')                     # so does a click
    assert page.evaluate(is_open)
    page.evaluate('closeRaceModal()')

    # A race that already has its track: no list, and no cursor parked
    # in the search either.
    page.click('button[onclick^="editRace"]')
    page.wait_for_selector('#raceModal.active')
    page.wait_for_timeout(120)
    assert page.input_value('#trackSearch') == 'Baby Park'
    assert not page.evaluate(is_open)
    assert page.evaluate("document.activeElement.id") != 'trackSearch'


def test_phone_pages_fit_the_screen(client, browser_page):
    page, base = browser_page
    sid = _raced_session(client)
    tid = make_tournament(client, name='Friday Night Cup',
                          groups=named_groups(4, 4)).get_json()['id']
    heat = tdata(client, tid)['groups'][0]['session_id']
    page.set_viewport_size(PHONE)

    page.goto(f'{base}/admin/users')
    assert page.evaluate(OVERHANG, '.users-table select, .users-table button') == 0
    # Each dropdown is wide enough to read, not a bare arrow.
    assert page.evaluate("""Math.min(...[...document.querySelectorAll(
        '.users-table select')].map(el => el.getBoundingClientRect().width))""") > 120

    for path in ('/tracks', '/tracks/Crown%20City', '/players/Bartholomew',
                 '/stats', f'/sessions/{sid}/recap'):
        page.goto(base + path)
        assert page.evaluate(OVERHANG, '.data-table') == 0, path

    page.goto(f'{base}/account')
    assert page.evaluate(OVERHANG, '.btn-row .btn') == 0

    # A heat's link back to its tournament wraps instead of running off.
    page.goto(f'{base}/sessions/{heat}')
    assert page.evaluate(OVERHANG, '.tourney-backlink .chip') == 0

    # The dashboard has a phone layout, so a phone gets the link to it.
    page.goto(f'{base}/tournaments/{tid}')
    assert page.locator(f'a[href="/tournaments/{tid}/dashboard"]').is_visible()
    assert page.evaluate(OVERHANG, '.status-strip > *') == 0


def test_phone_session_shows_standings_before_the_race_list(client, browser_page):
    page, base = browser_page
    sid = _raced_session(client)
    page.set_viewport_size(PHONE)
    page.goto(f'{base}/sessions/{sid}')
    top = "sel => document.querySelector(sel).getBoundingClientRect().top"
    review = page.evaluate(top, '#pendingSection')
    standings = page.evaluate(top, '.standings-block')
    races = page.evaluate(top, '#racesList')
    assert review < standings < races
    # Side by side on a wide screen, as before.
    page.set_viewport_size(DESKTOP)
    assert abs(page.evaluate(top, '.standings-block')
               - page.evaluate(top, '#pendingSection')) < 40


def test_standings_rows_carry_one_accent(client, browser_page):
    """The gold stripe is drawn once at the left of the row, not in
    front of every column."""
    page, base = browser_page
    sid = _raced_session(client)
    page.goto(f'{base}/sessions/{sid}')
    shadows = page.evaluate("""[...document.querySelectorAll(
        '.standings-table tr.rank-1 td')].map(td => getComputedStyle(td).boxShadow)""")
    assert shadows[0] != 'none' and set(shadows[1:]) == {'none'}


def test_viewer_is_not_asked_to_do_the_hosts_job(client, browser_page):
    page, base = browser_page
    tid = make_tournament(client, races=2, capture_switches=1,
                          groups=named_groups(4, 4)).get_json()['id']
    heat = tdata(client, tid)['groups'][0]
    # Group A has run its races, and the last one waits for review.
    add_race(client, heat['session_id'], heat['players'])
    capture(client, heat['session_id'],
            {f'{i + 1}': p for i, p in enumerate(heat['players'])})
    page.goto(f'{base}/tournaments/{tid}')
    page.wait_for_selector('.rs-line')
    assert 'Review' in page.inner_text('.rs-line')

    page.set_extra_http_headers(
        {'Cf-Access-Jwt-Assertion': access_token(VIEWER_EMAIL)})
    page.goto(f'{base}/tournaments/{tid}')
    page.wait_for_selector('.rs-line')
    assert 'Review' not in page.inner_text('.rs-line')
    assert page.inner_text('.rs-line').strip()
    # No links into a session page a viewer cannot open.
    assert page.locator('a.pending-chip:visible, a.rs-open:visible').count() == 0


def test_review_missing_times_and_fix_drink_penalty_on_phone(client, browser_page):
    page, base = browser_page
    sid = make_session(client, players=('Ann', 'Ben'))
    rid = capture(client, sid, {'1st': 'Ann', '2nd': 'Ben'}, {'Ann': [30.5]})
    page.set_viewport_size(PHONE)
    page.goto(f'{base}/sessions/{sid}')
    page.click('button[onclick^="reviewPendingRace"]')
    page.fill('#trackSearch', 'Crown City')
    page.locator('.track-option:visible').first.click()
    page.check('#timesNA')
    ann = page.get_by_label('Points to deduct from Ann')
    ann.fill('6')
    page.click('#saveRaceBtn')
    row = page.locator(f'#racesList [data-race-id="{rid}"]')
    row.wait_for()
    assert 'N/A' in row.inner_text() and 'Ann −6 pts' in row.inner_text()
    page.reload()
    row.locator('.race-drinks button').click()
    assert page.locator('#trackSearch').is_hidden()
    assert ann.input_value() == '6'
    ann.fill('24')
    page.click('#saveRaceBtn')
    row.get_by_text('Ann −24 pts', exact=False).wait_for()
    assert 'N/A' in row.inner_text() and '30.5s' in row.inner_text()
    assert page.locator('.pending-race-row').count() == 0
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    row.locator('.race-drinks button').click()
    ann.fill('')
    page.click('#saveRaceBtn')
    row.locator('.race-drinks span').wait_for(state='detached')
