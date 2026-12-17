# Singapore Odyssea

A puzzle trail for the Singapore History Gallery at the National Museum of Singapore, played on a phone.

Play: https://kenmemorize-droid.github.io/national-museum-singapore-puzzle-hunt/

The trail is one page, `index.html`. It loads its cup fragments from `cups/` and its poster from `poster/`. Progress is saved in each player's browser (localStorage), so it stays on that phone only.

It can be played solo or as a team of up to 4 phones. Team mode needs `odyssea-team.js` beside `index.html`; its source, security rules, build and tests are in `team-src/`. `team.html` only redirects to the main page.

Beta. Built by Kenneth Tan.
