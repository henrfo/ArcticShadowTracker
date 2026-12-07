"""Fly.io server for the same one-page site that GitHub Pages serves.

The data files are produced by the GitHub Actions jobs and published to
GitHub Pages; this server only passes them through.
"""

from pathlib import Path

import requests
from flask import Flask, Response, send_file, send_from_directory

PAGES = 'https://henrfo.github.io/ArcticShadowTracker'
PAGE = Path(__file__).parent / 'web' / 'index.html'

app = Flask(__name__)


@app.route('/')
def index():
    return send_file(PAGE)


DATA_TYPES = {'json': 'application/json', 'geojson': 'application/geo+json', 'csv': 'text/csv; charset=utf-8'}


@app.route('/<any("watch.json", "cases.json", "verified.json", "seen.json", "digest.json", "status.json",'
           ' "ships.csv", "ships.geojson", "cases.csv", "cases.geojson"):name>')
def data(name):
    upstream = requests.get(f'{PAGES}/{name}', timeout=15)
    return Response(upstream.content, status=upstream.status_code, mimetype=DATA_TYPES[name.rsplit('.', 1)[1]],
                    headers={'Cache-Control': 'no-store'})


@app.route('/layers.json')
def layers():
    return send_file(PAGE.parent / 'layers.json', mimetype='application/json')


@app.route('/<path:name>')
def static_file(name):          # font, tab icon, link preview image (404 for anything not in web/)
    return send_from_directory(PAGE.parent, name)


@app.route('/health')
def health():
    return {'status': 'ok'}


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=8080)
