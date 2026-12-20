#!/usr/bin/env python3
"""Build the trail for GitHub Pages: python3 build.py <source index.html> <output html>

1. Team mode: inserts three blocks (head, entry markup, script). Re-running on an already built page replaces them.
2. Gallery lock (20 Dec 2026): cuts the History Gallery out of the page (the IMG pictures and everything from
   "v3: gallery puzzles" up to "init") and writes it, encrypted with AES-256-GCM, to gallery.bin beside the output.
   Small stand-ins take its place until a player with a valid gallery code opens it (see page/tail.html).
   The key is in gallery-key.txt (git ignores it; a copy is in the Claude project). Firebase keeps the same key in
   vault/gallery and gives it only to phones with a valid code. If gallery-key.txt is missing a new key is made:
   then vault/gallery must be set again from the admin screen.

The source is the claude.ai artifact's index.html, which keeps the whole trail and no lock."""
import sys, re, os, base64, hashlib, pathlib
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

here = pathlib.Path(__file__).parent
src, out = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
# admin-hash.txt holds sha256('odyssea-admin:' + passcode). The passcode itself is never stored here.
# To change it: python3 -c "import hashlib,sys;print(hashlib.sha256(('odyssea-admin:'+sys.argv[1]).encode()).hexdigest())" NEWPASS > admin-hash.txt
h = (here / 'admin-hash.txt').read_text().strip()
s = src.read_text(encoding='utf-8')
for name in ('head', 'entry', 'script', 'stubs'):
    s = re.sub(r'<!-- (?:TEAM MODE|GALLERY LOCK) %s: start.*?<!-- (?:TEAM MODE|GALLERY LOCK) %s: end -->\n?' % (name, name), '', s, flags=re.S)

# ---------- 2. the gallery lock ----------
G_START = '/* ---------- v3: gallery puzzles ---------- */\n'
G_END = '/* ---------- init ---------- */\n'
IMG_RE = re.compile(r'^const IMG = \{.*\n', re.M)
assert s.count(G_START) == 1 and s.count(G_END) == 1, 'gallery markers not found exactly once'
a, b = s.index(G_START), s.index(G_END)
assert a < b
gallery = s[a:b]
m = IMG_RE.search(s)
assert m and m.end() <= a, 'IMG line not found before the gallery code'
img = m.group(0)
s = s[:m.start()] + s[m.end():a] + s[b:]           # page without IMG and the gallery code
code = img + gallery
for word in ('HORSEMAN', 'EPERGNE', 'MICROPHONE', 'f3b6808637855144'):   # spot checks: answers must not stay in the page
    assert word not in s, word + ' is still in the page'
kf = pathlib.Path(os.environ['GALLERY_KEY_FILE']) if os.environ.get('GALLERY_KEY_FILE') else here / 'gallery-key.txt'   # a test build may use its own key
if not kf.exists():
    kf.write_text(base64.urlsafe_b64encode(os.urandom(32)).decode().rstrip('=') + '\n')
    print('NEW gallery key made in', kf, '- set it in vault/gallery from the admin screen')
key = base64.urlsafe_b64decode(kf.read_text().strip() + '==')
assert len(key) == 32
iv = os.urandom(12)
blob = iv + AESGCM(key).encrypt(iv, code.encode('utf-8'), None)
(out.parent / 'gallery.bin').write_bytes(blob)
stubs = (here / 'page/stubs.html').read_text(encoding='utf-8').replace('__GALLERY_SHA__', hashlib.sha256(blob).hexdigest()[:16])
mains = list(re.finditer(r'\n<script>\n\s*const TURTLE = ', s))   # the trail's main script, now that IMG has gone from its top
assert len(mains) == 1, 'main script not found'
s = s[:mains[0].start() + 1] + stubs + s[mains[0].start() + 1:]

# ---------- 1. team mode ----------
head = (here / 'page/head.html').read_text(encoding='utf-8')
body = (here / 'page/body.html').read_text(encoding='utf-8')
tail = (here / 'page/tail.html').read_text(encoding='utf-8').replace('__ADMIN_HASH__', h)
assert s.count('</head>') == 1 and s.count('<body>') == 1 and s.count('</body>') == 1
s = s.replace('</head>', head + '</head>', 1)
s = s.replace('<body>\n', '<body>\n' + body, 1)
s = s.replace('</body>', tail + '</body>', 1)
out.write_text(s, encoding='utf-8')
print('built', out, len(s.encode()), 'bytes; gallery.bin', len(blob), 'bytes; admin hash', h[:12] + '…')
