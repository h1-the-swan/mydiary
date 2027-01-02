# Spotify login

mydiary reads Spotify as the diarist, through a login saved in `token_cache/`.
Spotify ends a login 180 days after the sign-in, however often the token has
been refreshed since
([Spotify's announcement](https://developer.spotify.com/blog/2026-06-18-refresh-token-expiration)).

Without a working login, neither the hourly job nor a Source Sync saves plays.
Spotify lists only the latest 50, so older ones can be lost if it stays that way
for long.

## Signing in

The Spotify chip at the top of a Diary Day shows when the login runs out, and
warns ahead of time. Click it at any time to sign in again, or for the first
time on a new install; the dialog gives the steps.

- **No `code=` in the address you land on:** the page redirected again and
  dropped it. Set `SPOTIPY_REDIRECT_URI` to an address that doesn't redirect.
- **Moving to another Spotify account:** the dialog refuses a different account
  from the one in use. Delete `token_cache/spotify.json` first.

How the login is checked, saved and shared between stacks is in
[spotify_login.py](../backend/mydiary/spotify_login.py).
