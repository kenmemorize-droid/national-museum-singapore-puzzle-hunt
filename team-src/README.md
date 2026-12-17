# Team mode for Singapore Odyssea

Up to 4 players, each on their own phone, share a list of solved items. When one of them solves a puzzle, the others see
"Solved by <name> (<team>). Clear it" beside it and can take the solve with a tap, or play the puzzle themselves.

## Files

| File | What it is |
|---|---|
| `page/head.html`, `page/body.html`, `page/tail.html` | The three blocks added to the trail: styles and a head script, the Solo / Team entry screen, and the team script. |
| `src/core.js` | The team backend: create, join, push solves, leave, listen. |
| `src/real.js` | Connects `core.js` to Firebase (anonymous sign-in and Cloud Firestore). Bundled into `../odyssea-team.js`. |
| `src/fake.js` | Test double for Firestore, used by the tests only. |
| `firestore.rules` | Security rules. Paste into Firebase console > Firestore > Rules and publish. |
| `build.py` | Inserts (or replaces) the three blocks in the trail. |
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
- "Clear it" calls the same four functions, so pearls, tiles, stars and scenes behave as for a normal solve.
  It only shows on items already open to that player.
- The player record is `localStorage['odyssea-player-v1']` and survives "Reset progress". Cleared items are in `S.tc`.
- Admin mode needs the passcode. This keeps casual players out; it is a page-only lock and does not stop someone
  with developer tools.

## Keeping the page in step with the artifact

`index.html` here is the claude.ai artifact's `index.html` plus the three team blocks, and nothing else. When a newer
`index.html` is copied over from the artifact, run `python3 team-src/build.py index.html index.html` before pushing,
or team mode disappears from the live page. The artifact does not carry team mode: its pages cannot call Firebase.
