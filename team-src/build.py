#!/usr/bin/env python3
"""Build the trail with team mode: python3 build.py <source index.html> <output html>
Inserts three blocks (head, entry markup, script). Re-running on an already built page replaces them."""
import sys, re, hashlib, pathlib
here = pathlib.Path(__file__).parent
src, out = pathlib.Path(sys.argv[1]), pathlib.Path(sys.argv[2])
# admin-hash.txt holds sha256('odyssea-admin:' + passcode). The passcode itself is never stored here.
# To change it: python3 -c "import hashlib,sys;print(hashlib.sha256(('odyssea-admin:'+sys.argv[1]).encode()).hexdigest())" NEWPASS > admin-hash.txt
h = (here / 'admin-hash.txt').read_text().strip()
s = src.read_text(encoding='utf-8')
for name in ('head', 'entry', 'script'):
    s = re.sub(r'<!-- TEAM MODE %s: start.*?<!-- TEAM MODE %s: end -->\n?' % (name, name), '', s, flags=re.S)
head = (here / 'page/head.html').read_text(encoding='utf-8')
body = (here / 'page/body.html').read_text(encoding='utf-8')
tail = (here / 'page/tail.html').read_text(encoding='utf-8').replace('__ADMIN_HASH__', h)
assert s.count('</head>') == 1 and s.count('<body>') == 1 and s.count('</body>') == 1
s = s.replace('</head>', head + '</head>', 1)
s = s.replace('<body>\n', '<body>\n' + body, 1)
s = s.replace('</body>', tail + '</body>', 1)
out.write_text(s, encoding='utf-8')
print('built', out, len(s.encode()), 'bytes; admin hash', h[:12] + '…')
