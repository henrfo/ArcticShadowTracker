"""The visitor counter (visits.py): people are counted, programs and the owner are not, and no address is kept."""

import json
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from flask import Flask  # noqa: E402

import visits  # noqa: E402

FIREFOX = {'User-Agent': 'Mozilla/5.0 Firefox/140', 'Sec-Fetch-Dest': 'document', 'Fly-Client-IP': '192.0.2.7'}


def test_people_are_counted_once_a_day_and_nobody_can_be_traced():
    keep = visits.TOKEN, visits.FOLDER, visits.read, visits.write
    with tempfile.TemporaryDirectory() as d:
        repo = {}
        visits.TOKEN, visits.FOLDER = 'x', Path(d) / 'v'
        visits.read, visits.write = lambda n: (repo.get(n, ''), None), lambda n, text, sha, message: repo.update({n: text})
        try:
            app = Flask('t')
            app.after_request(visits.note)
            app.add_url_rule('/', 'a', lambda: '<p>map')
            app.add_url_rule('/kola/', 'b', lambda: '<p>kola')
            app.add_url_rule('/x.json', 'c', lambda: {'a': 1})
            get = lambda path, **more: app.test_client().get(path, headers={**FIREFOX, **more})
            get('/', Referer='https://www.nrk.no/x'), get('/kola/', Referer='https://arcticshadowtracker.eu/'), get('/', **{'Fly-Client-IP': '192.0.2.8'})
            get('/x.json'), get('/nothing'), get('/', **{'User-Agent': 'Googlebot/2.1'}), get('/', **{'Sec-Fetch-Dest': 'empty'}), app.test_client().get('/')
            me = app.test_client()
            me.get('/?me', headers=FIREFOX, base_url='https://localhost'), me.get('/kola/', headers=FIREFOX, base_url='https://localhost')
            visits.save()
            day, = json.loads(repo['days.json']).values()
            assert list(day.values()) == [{'visitors': 2, 'opened': 3, 'pages': {'Map': 2, 'Kola': 1}, 'from': {'nrk.no': 1}}]
            assert '| 2 | 2 | 1 |  |  |  | `nrk.no` 1 |' in repo['README.md']
            assert '192.0.2' not in ''.join(f.read_text() for f in visits.FOLDER.glob('*')) + ''.join(repo.values())
            old = visits.FOLDER / '2020-01-01.txt'
            old.write_text('a\tMap\t\n'), visits.save()
            assert not old.exists() and '| 2020-01-01 | 1 |' in repo['README.md']            # a day that is over: saved, then thrown away
        finally:
            visits.TOKEN, visits.FOLDER, visits.read, visits.write = keep
