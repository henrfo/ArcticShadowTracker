"""
The top of every page: the site's name and the menu, the same everywhere, with the page you are on in the lighter colour.

The pages made by scripts use CSS and nav() directly. web/index.html and web/methodology.html are written by hand and hold the same
text; tests/test_kola.py checks that they do.
"""

PAGES = (('Map', ''), ('Kola', 'kola/'), ('Ships', 'ship/'), ('Method', 'methodology.html'), ('About', '#about'))
CSS = '''  header { display:grid; grid-template-columns:minmax(285px,1fr) minmax(0,auto) minmax(285px,1fr); gap:0 28px; align-items:baseline; padding:26px 36px 16px; border-bottom:1px solid var(--line); line-height:1.5; }
  header .site { margin:0; font-size:22px; font-weight:650; letter-spacing:-.01em; color:var(--fg); text-decoration:none; } header .site a { color:inherit; text-decoration:none; }
  header nav { grid-column:3; justify-self:end; display:flex; gap:22px; } header nav a { font-size:14.5px; font-weight:400; color:var(--muted); text-decoration:none; }
  header nav a:hover, header nav a[aria-current] { color:var(--fg); }
  @media (max-width:800px) { header { grid-template-columns:1fr; gap:8px; justify-items:center; text-align:center; padding:16px 18px; } header .site { font-size:19px; } header nav { grid-column:1; justify-self:center; } }
'''


def nav(on: str = '', up: str = './') -> str:
    """The menu. on: the page you are on; up: the way to the front page."""
    return '<nav>' + ''.join(f'<a href="{up if not to or to[0] == "#" or up != "./" else ""}{to}"{" aria-current=page" if name == on else ""}>{name}</a>' for name, to in PAGES) + '</nav>'


def top(on: str = '', up: str = '../') -> str:
    return f'<header><a class="site" href="{up}">Arctic Shadow Tracker</a>{nav(on, up)}</header>'
