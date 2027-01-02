# -*- coding: utf-8 -*-

"""The saved Spotify login, over a real token file, with Spotify's own
endpoints faked."""

import json
import os
import threading

import pendulum
import pytest
import requests

from mydiary.spotify_connector import scopes
from mydiary.spotify_login import (
    LOGIN_LIFETIME,
    LoginFileHandler,
    SpotifyLogin,
    SpotifyLoginFailed,
    SpotifyUnavailable,
)

REDIRECTED = "https://app.example/callback?code=fake-code"
REFUSED = (400, {"error": "invalid_grant", "error_description": "Refused"})
OUTAGE = (503, {"error": "server_error"})
ISSUED = (
    200,
    {
        "access_token": "new-access",
        "refresh_token": "new-refresh",
        "expires_in": 3600,
        "scope": " ".join(scopes),
    },
)


class FakeSpotify(requests.Session):
    """Answers the token endpoint with `token`, and /me by access token."""

    def __init__(self, token=ISSUED, accounts=None):
        super().__init__()
        self.token = token
        self.accounts = accounts or {"old-access": "diarist", "new-access": "diarist"}
        self.token_requests = []
        self.before_answer = lambda: None

    def request(self, method, url, data=None, headers=None, **kwargs):
        if url.endswith("/api/token"):
            self.token_requests.append(data)
            self.before_answer()
            if isinstance(self.token, Exception):
                raise self.token
            status_code, payload = self.token
        else:
            assert url.rstrip("/").endswith("/me"), url
            access_token = headers["Authorization"].removeprefix("Bearer ")
            status_code, payload = 200, {"id": self.accounts[access_token]}
        response = requests.Response()
        response.status_code = status_code
        response._content = json.dumps(payload).encode()
        return response


@pytest.fixture
def token_file(tmp_path):
    return tmp_path / "spotify.json"


@pytest.fixture
def login(token_file):
    """Build a login from the saved token's remaining time and extra fields."""

    def _login(spotify, expires_in=None, **fields):
        if expires_in is not None:
            token_file.write_text(json.dumps({
                "access_token": "old-access",
                "refresh_token": "old-refresh",
                "scope": " ".join(scopes),
                "expires_at": pendulum.now("UTC").int_timestamp + expires_in,
                **fields,
            }))
        return SpotifyLogin(
            cache_path=str(token_file),
            client_id="fake-id",
            client_secret="fake-secret",
            redirect_uri="https://app.example/callback",
            scope=scopes,
            requests_session=spotify,
        )

    return _login


def days_ago(n):
    return pendulum.now("UTC").subtract(days=n)


class TestStatus:
    @pytest.mark.parametrize("age,expires_soon", [(1, False), (149, False), (151, True)])
    def test_dates(self, login, age, expires_soon):
        spotify, since = FakeSpotify(), days_ago(age)
        status = login(spotify, 3000, logged_in_at=since.isoformat()).status()
        assert status.signed_in
        assert status.expires_at == since + LOGIN_LIFETIME
        assert status.expires_soon is expires_soon
        assert spotify.token_requests == []

    def test_unknown_date(self, login):
        status = login(FakeSpotify(), 3000).status()
        assert status.signed_in and status.expires_at is None

    def test_a_refresh_keeps_the_date_and_account(self, login, token_file):
        spotify, since = FakeSpotify(), days_ago(10)
        status = login(
            spotify, -10, logged_in_at=since.isoformat(), account_id="diarist"
        ).status()
        assert spotify.token_requests[0]["refresh_token"] == "old-refresh"
        assert status.expires_at == since + LOGIN_LIFETIME
        saved = json.loads(token_file.read_text())
        assert saved["access_token"] == "new-access"
        assert saved["account_id"] == "diarist"

    def test_refused_or_missing(self, login):
        assert not login(FakeSpotify()).status().signed_in
        assert not login(FakeSpotify(REFUSED), -10).status().signed_in

    def test_missing_permission(self, login):
        assert not login(FakeSpotify(), 3000, scope="user-top-read").status().signed_in

    @pytest.mark.parametrize("token", [OUTAGE, requests.ConnectionError("no network")])
    def test_an_outage_is_not_a_lost_login(self, login, token):
        with pytest.raises(SpotifyUnavailable):
            login(FakeSpotify(token), -10).status()


class TestSignIn:
    def test_replaces_an_expired_login(self, login, token_file):
        auth = login(FakeSpotify(), -10, logged_in_at=days_ago(200).isoformat())
        auth.sign_in(f" {REDIRECTED}\n")
        status = auth.status()
        assert status.signed_in and not status.expires_soon
        saved = json.loads(token_file.read_text())
        assert saved["refresh_token"] == "new-refresh"
        assert saved["account_id"] == "diarist"

    def test_first_sign_in(self, login):
        auth = login(FakeSpotify())
        auth.sign_in(REDIRECTED)
        assert auth.status().expires_at is not None

    def test_after_the_old_login_was_refused(self, login):
        # nothing left to compare the account with
        spotify = FakeSpotify(REFUSED)
        auth = login(spotify, -10)
        spotify.before_answer = lambda: (
            setattr(spotify, "token", ISSUED) if len(spotify.token_requests) == 2 else None
        )
        auth.sign_in(REDIRECTED)
        assert auth.status().signed_in

    @pytest.mark.parametrize("fields", [{"account_id": "diarist"}, {}])
    def test_another_account_is_refused(self, login, token_file, fields):
        # recorded with the login, or asked of Spotify when it isn't
        spotify = FakeSpotify(accounts={"old-access": "diarist", "new-access": "guest"})
        auth = login(spotify, 3000, **fields)
        before = token_file.read_text()
        with pytest.raises(SpotifyLoginFailed, match="different Spotify account"):
            auth.sign_in(REDIRECTED)
        assert token_file.read_text() == before

    @pytest.mark.parametrize("url,token,error", [
        ("https://app.example/callback", ISSUED, SpotifyLoginFailed),
        ("https://app.example/callback?error=access_denied", ISSUED, SpotifyLoginFailed),
        (REDIRECTED, REFUSED, SpotifyLoginFailed),
        (REDIRECTED, OUTAGE, SpotifyUnavailable),
        (REDIRECTED, requests.ConnectionError("no network"), SpotifyUnavailable),
    ])
    def test_a_failure_keeps_the_saved_login(self, login, token_file, url, token, error):
        auth = login(FakeSpotify(token), 3000)
        before = token_file.read_text()
        with pytest.raises(error):
            auth.sign_in(url)
        assert token_file.read_text() == before

    def test_a_login_that_cannot_be_saved(self, login, token_file, monkeypatch):
        def full_disk(*args):
            raise OSError("no space left")

        auth = login(FakeSpotify(), 3000)
        before = token_file.read_text()
        monkeypatch.setattr("mydiary.spotify_login.os.replace", full_disk)
        with pytest.raises(SpotifyLoginFailed):
            auth.sign_in(REDIRECTED)
        assert token_file.read_text() == before

    def test_always_shows_the_approval_page(self, login):
        assert "show_dialog=True" in login(FakeSpotify()).get_authorize_url()


def test_a_refresh_does_not_undo_a_sign_in(login, token_file):
    # the refresh read the old token, then waited while a sign-in was saved
    spotify = FakeSpotify()
    auth = login(spotify, -10)
    handler = auth.cache_handler
    signed_in = {
        "access_token": "signed-in",
        "refresh_token": "signed-in-refresh",
        "scope": " ".join(scopes),
        "expires_at": pendulum.now("UTC").int_timestamp + 3600,
    }
    result = []
    refresh = threading.Thread(
        target=lambda: result.append(auth.refresh_access_token("old-refresh"))
    )
    with handler.lock():
        refresh.start()
        refresh.join(0.2)
        assert refresh.is_alive()
        handler.save_token_to_cache(signed_in)
    refresh.join(5)
    assert result == [signed_in]
    assert json.loads(token_file.read_text()) == signed_in
    assert spotify.token_requests == []


def test_saving_writes_through_a_symlink(tmp_path):
    real, link = tmp_path / "real.json", tmp_path / "link.json"
    real.write_text("{}")
    link.symlink_to(real)
    LoginFileHandler(cache_path=str(link)).save_token_to_cache({"a": 1})
    assert link.is_symlink()
    assert json.loads(real.read_text()) == {"a": 1}
    assert os.stat(real).st_mode & 0o777 == 0o600
