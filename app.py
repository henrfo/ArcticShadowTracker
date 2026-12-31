"""Fly.io server for the same one-page site that GitHub Pages serves.

The data files are produced by the GitHub Actions jobs and published to
GitHub Pages; this server only passes them through.

It also starts those jobs on time. GitHub's own scheduler runs them hours late (two AIS runs on
2026-12-07 against a five-minute schedule), so when the secret GH_DISPATCH_TOKEN is set (a GitHub token
that may start workflows in this repository), a timer here starts each job when its last run is old enough.
"""

import fcntl
import os
import random
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import requests
from flask import Flask, Response, redirect, send_file, send_from_directory

import visits

PAGES = 'https://henrfo.github.io/ArcticShadowTracker'
PAGE = Path(__file__).parent / 'web' / 'index.html'

app = Flask(__name__)
visits.start(app)

WORKFLOWS = 'https://api.github.com/repos/henrfo/ArcticShadowTracker/actions/workflows'
JOBS = {'arctic_monitor.yml': 15, 'satellite_monitor.yml': 180, 'alarm.yml': 60}      # minutes between runs
DISPATCH_TOKEN = os.getenv('GH_DISPATCH_TOKEN')
TIMER = {'on': bool(DISPATCH_TOKEN), 'started': {}, 'error': None, 'machine': os.getenv('FLY_MACHINE_ID')}


def due(workflow: str, every: int, headers: dict) -> bool:
    """No run of this job is waiting or running, and the newest one that was not cancelled is old enough."""
    resp = requests.get(f'{WORKFLOWS}/{workflow}/runs', params={'per_page': 5}, headers=headers, timeout=15)
    resp.raise_for_status()
    runs = resp.json()['workflow_runs']
    if any(r['status'] != 'completed' for r in runs):
        return False
    kept = [r for r in runs if r['conclusion'] != 'cancelled'][:1]
    if not kept:
        return True
    age = (datetime.now(timezone.utc) - datetime.fromisoformat(kept[0]['created_at'].replace('Z', '+00:00'))).total_seconds() / 60
    return age >= every


def start_due_jobs() -> None:
    """Start each job whose newest run, by anyone, is older than its interval."""
    headers = {'Authorization': f'Bearer {DISPATCH_TOKEN}', 'Accept': 'application/vnd.github+json'}
    for workflow, every in JOBS.items():
        if not due(workflow, every, headers):
            continue
        time.sleep(random.uniform(2, 20))        # another machine may be about to start it: look once more
        if due(workflow, every, headers):
            requests.post(f'{WORKFLOWS}/{workflow}/dispatches', headers=headers, json={'ref': 'main'},
                          timeout=15).raise_for_status()
            TIMER['started'][workflow] = datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def timer() -> None:
    lock = open('/tmp/timer.lock', 'w')          # two server processes on a machine: only one runs the timer.
    try:                                         # (On 2026-12-08 both started the AIS job in the same second, every
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)     # 15 minutes for hours; the second copy failed each time.)
    except OSError:
        TIMER['on'] = 'held by the other process'
        return
    while True:
        try:
            start_due_jobs()
            TIMER['error'] = None
        except Exception as exc:
            TIMER['error'] = str(exc)[:200]
        time.sleep(60)


if DISPATCH_TOKEN:
    threading.Thread(target=timer, daemon=True).start()


@app.route('/')
def index():
    return send_file(PAGE)


DATA_TYPES = {'json': 'application/json', 'geojson': 'application/geo+json', 'csv': 'text/csv'}


@app.route('/<any("watch.json", "cases.json", "verified.json", "seen.json", "status.json", "others.json", "jamming.json",'
           ' "echoes.json", "replay.json", "ships.csv", "ships.geojson", "cases.csv", "cases.geojson"):name>')
def data(name):
    upstream = requests.get(f'{PAGES}/{name}', timeout=15)
    return Response(upstream.content, status=upstream.status_code, mimetype=DATA_TYPES[name.rsplit('.', 1)[1]],
                    headers={'Cache-Control': 'no-store'})


@app.route('/feed.xml')
def feed():
    upstream = requests.get(f'{PAGES}/feed.xml', timeout=15)
    return Response(upstream.content, status=upstream.status_code, mimetype='application/atom+xml',
                    headers={'Cache-Control': 'no-store'})


@app.route('/finding/<name>')
def finding(name):                   # finding/AST-2026-005.html and its link-preview image, built by scripts/pages.py
    import re
    m = re.fullmatch(r'AST-\d{4}-\d{3}\.(html|png|json)', name)
    if not m:
        return Response('Not found', status=404)
    upstream = requests.get(f'{PAGES}/finding/{name}', timeout=15)
    return Response(upstream.content, status=upstream.status_code,
                    mimetype={'html': 'text/html', 'png': 'image/png', 'json': 'application/json'}[m.group(1)], headers={'Cache-Control': 'no-store'})


@app.route('/ship/')
@app.route('/ship/<name>')
def ship(name='index.html'):         # one page per ship radar did not find, and which have one, built by scripts/ships.py
    import re
    m = re.fullmatch(r'(?:\d{9}|index)\.(html)|pages\.(json)', name)
    if not m:
        return Response('Not found', status=404)
    if name == 'index.html':
        return redirect('/')
    upstream = requests.get(f'{PAGES}/ship/{name}', timeout=15)
    if upstream.status_code == 404 and m.group(1):          # until 30 December 2026 every watched ship had a page
        return redirect(f'/#ship={name[:9]}')
    return Response(upstream.content, status=upstream.status_code, mimetype='text/html' if m.group(1) else 'application/json',
                    headers={'Cache-Control': 'no-store'})


@app.route('/kola/')
@app.route('/kola/<any("marks.json", "kola.csv"):name>')
def kola(name='index.html'):         # every ship in and out past 31E, built by scripts/kola_page.py
    upstream = requests.get(f'{PAGES}/kola/{name}', timeout=15)
    return Response(upstream.content, status=upstream.status_code, headers={'Cache-Control': 'no-store'},
                    mimetype={'html': 'text/html', 'json': 'application/json', 'csv': 'text/csv'}[name.rsplit('.', 1)[1]])


@app.route('/methodology.html')
def method():
    return redirect('/about.html', 301)


@app.route('/layers.json')
def layers():
    return send_file(PAGE.parent / 'layers.json', mimetype='application/json')


@app.route('/<path:name>')
def static_file(name):          # font, tab icon, link preview image (404 for anything not in web/)
    return send_from_directory(PAGE.parent, name)


@app.route('/health')
def health():
    return {'status': 'ok', 'timer': TIMER, 'visits': visits.STATE}


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=8080)
