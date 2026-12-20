# Team mode for Singapore Odyssea

Up to 4 players, each on their own phone, share a list of solved items. When one of them solves a puzzle, the others see
its pearl, tile, star or artefact on their own phones as soon as that item is open to them, and it counts towards the next
stage, the found moment and the ending. The puzzle itself stays open there ("<name> found this piece. Try it yourself.").

## Files

| File | What it is |
|---|---|
| `page/head.html`, `page/body.html`, `page/tail.html` | The three blocks added to the trail: styles and a head script, the Solo / Team entry screen, and the team script. |
| `src/core.js` | The team backend: create, join, push solves, leave, listen. |
| `src/real.js` | Connects `core.js` to Firebase (anonymous sign-in and Cloud Firestore). Bundled into `../odyssea-team.js`. |
| `src/fake.js` | Test double for Firestore, used by the tests only. |
| `firestore.rules` | Security rules. Paste into Firebase console > Firestore > Rules and publish. |
| `build.py` | Inserts (or replaces) the three team blocks, and cuts the History Gallery out of the page into the encrypted `../gallery.bin` (see Gallery lock). |
| `page/stubs.html` | Small stand-ins for the gallery's names, used until a gallery code opens the gallery. |
| `test_team.py` | Several headless phones against the test double, with the rules ported to Python. |
| `admin-hash.txt` | SHA-256 of `odyssea-admin:` + the admin passcode. The passcode itself is not in this repository. |

## Build

Team mode is built into `../index.html` as three marked blocks (`<!-- TEAM MODE head / entry / script -->`).
Edit the files in `page/`, then put them back into the page:

```
cd team-src
npm install
npm run bundle                          # writes ../odyssea-team.js (the Firebase code, loaded only for teams)
python3 build.py ../index.html ../index.html
```

`build.py` replaces the three blocks if they are already there, so it is safe to run again. Edits to the rest of
`index.html` can be made directly; leave the three blocks in place.

## Test

```
npm run bundle:fake
mkdir -p site && cp -r ../cups ../poster ../index.html ../odyssea-team.js dist/fake-team.js site/
ODY_ADMIN_PASS=<the passcode> python3 test_team.py site
```

Needs Python Playwright and Chrome at `/usr/bin/google-chrome`. The tests never reach Firebase.

## How it works

- Firebase project `national-museum-hunt`. One document per team at `teams/{CODE}`:
  `name`, `leader`, `created`, `members { uid: { name, at } }`, `solves { item: { by, at } }`.
- Item keys: `p1001`…`p1013` (panels), `lL0`…`lL3`, `lMETA` (hatches and the last seal), `g1_0`…`g7_3` (gallery puzzles),
  `a1`…`a7` (artefacts), `g8_0` (the last line). 58 in all.
- The page wraps `solvePanel`, `solveLock`, `gSolve` and `artFound`. A solve goes into a queue kept on the phone and is
  sent in a transaction that only adds items nobody has yet, so the first solver keeps the credit and solves made
  offline are sent later.
- A teammate's solve is applied quietly (state only: no toasts, scenes, found moment or ending) once the item is open to
  that player, so the trail's order holds. Applied items are in `S.tc` (item -> solver). While a practice item is drawn,
  its solved mark is lifted for a moment so the trail draws it unsolved; solving it then is recorded in `S.ty`
  (1 solved, 'rev' revealed), plays the found moment or the ending where there is one, and is not sent to the team.
- Ending stats and the share picture add "Team" and "Solved yourself n of 58". After "Reset progress", the player's own
  earlier solves come back as their own (`P.own`), with no note.
- The player record is `localStorage['odyssea-player-v1']` and survives "Reset progress".
- Admin mode needs the passcode. This keeps casual players out; it is a page-only lock and does not stop someone
  with developer tools.

## Keeping the page in step with the artifact

`index.html` here is the claude.ai artifact's `index.html` plus the three team blocks, and nothing else. When a newer
`index.html` is copied over from the artifact, run `python3 team-src/build.py index.html index.html` before pushing,
or team mode disappears from the live page. The artifact does not carry team mode: its pages cannot call Firebase.

## Gallery lock (20 Dec 2026)

The History Gallery (part two) opens with a gallery code; Singapore Odyssea (part one) stays free.

- **Build.** `build.py` takes the artifact's page (which keeps the whole trail), removes the `IMG` pictures and every line
  from `/* ---------- v3: gallery puzzles ---------- */` up to `/* ---------- init ---------- */`, and writes them to
  `../gallery.bin`, encrypted with AES-256-GCM (12-byte IV, then the ciphertext). It stops if a sample answer is still in
  the page. `page/stubs.html` goes in front of the main script to stand in for the gallery's names.
- **Key.** `gallery-key.txt` (git ignores it; a copy is kept in the Claude project). If it is missing, `build.py` makes a
  new one, and the owner must then paste the new key on the admin screen ("Save key"), or every phone is locked out.
  Keep using the same key from build to build.
- **Codes.** `codes/{XXXX-XXXX}` from 32 letters and digits (no 0, O, 1, I). Made on the admin screen. First use ties the
  code to the player's team (up to 4 of its phones) or to one solo phone, and starts 30 days. The team's code is kept in
  `teams/{code}.pass`, so teammates who reach the gallery open it without typing. `passes/{uid}` records each phone's code.
- **Key release.** `vault/gallery` (`{ k }`) can be read only by a phone whose code is still running, or by the owner.
  The phone keeps the key and the end date in `localStorage['odyssea-gallery-v1']`, and `gallery.bin` in the Cache API, so
  the gallery opens offline until the code runs out.
- **Admin.** In admin mode, Settings > Gallery codes: sign in with Google (a second Firebase app, so the phone's player
  is untouched). Allowed for Google accounts listed in `admins/{uid}` (added by hand in the Firebase console).
  Make codes, list them with team, first use, days left and phones, open the gallery on this phone, save the key.
- **Limits.** Someone who has a running code can still copy what the gallery shows, or the key from their phone's storage.
  The lock keeps the answers out of the public page and away from anyone who only has the link.

