# -*- coding: utf-8 -*-

DESCRIPTION = """The saved Spotify login: signing in, refreshing it, and when it ends.

spotipy handles OAuth itself, but it knows nothing of a login's age or account,
and it saves the token without guarding against another thread or stack doing the
same. Spotify doesn't report when a login was made, so the date is recorded at
the sign-in. It and the account are kept in the token file with the token, so the
three are always saved together."""

import fcntl
import json
import os
from contextlib import contextmanager
from datetime import datetime
from typing import Dict, Optional

import pendulum
import requests
import spotipy
from spotipy import SpotifyException
from spotipy.cache_handler import CacheFileHandler, MemoryCacheHandler
from spotipy.oauth2 import SpotifyOAuth, SpotifyOauthError
from sqlmodel import SQLModel

import logging

root_logger = logging.getLogger()
logger = root_logger.getChild(__name__)

# Spotify ends a login this long after the user signed in, however often the
# token has been refreshed since
LOGIN_LIFETIME = pendulum.duration(days=180)
LOGIN_WARNING_PERIOD = pendulum.duration(days=30)
TIMEOUT = 5

# what this module adds to spotipy's token info
LOGIN_FIELDS = ("logged_in_at", "account_id")


class SpotifyUnavailable(Exception):
    """Spotify couldn't be asked: network error, auth failure, rate limit, 5xx"""


class SpotifyLoginFailed(Exception):
    """A sign-in that didn't go through. The message is for the user."""


class SpotifyLoginStatus(SQLModel):
    # False when there is no saved login, Spotify refuses it, or it lacks a
    # permission the app asks for
    signed_in: bool
    # None for a login that wasn't made through `sign_in`, whose date is unknown
    expires_at: Optional[datetime] = None
    expires_soon: bool = False


class LoginFileHandler(CacheFileHandler):
    """spotipy's token file, replaced in one step so no reader sees half of it."""

    def save_token_to_cache(self, token_info: Dict) -> None:
        """Raises OSError if it can't be written, unlike spotipy's own."""
        # a worktree's file is a symlink to the primary's; write through it
        path = os.path.realpath(self.cache_path)
        tmp = f"{path}.tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(token_info, f)
        if os.path.exists(path) and os.geteuid() == 0:
            # the container runs as root; leave the file to its owner on the host
            owner = os.stat(path)
            os.chown(tmp, owner.st_uid, owner.st_gid)
        os.replace(tmp, path)

    @contextmanager
    def lock(self):
        """Held by one writer at a time, across threads and stacks."""
        folder = os.path.dirname(os.path.realpath(self.cache_path))
        fd = os.open(folder, os.O_RDONLY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            os.close(fd)


class SpotifyLogin(SpotifyOAuth):
    def __init__(self, cache_path: Optional[str] = None, **kwargs) -> None:
        super().__init__(
            open_browser=False,
            # without this Spotify can skip its approval page, which is where
            # the user sees which account they are signing in with
            show_dialog=True,
            requests_timeout=TIMEOUT,
            cache_handler=LoginFileHandler(cache_path=cache_path),
            **kwargs,
        )

    def _unsaved(self) -> SpotifyOAuth:
        # for asking Spotify for a token without spotipy saving the answer
        return SpotifyOAuth(
            client_id=self.client_id,
            client_secret=self.client_secret,
            redirect_uri=self.redirect_uri,
            scope=self.scope,
            open_browser=False,
            requests_timeout=self.requests_timeout,
            requests_session=self._session,
            cache_handler=MemoryCacheHandler(),
        )

    def refresh_access_token(self, refresh_token: str) -> Dict:
        with self.cache_handler.lock():
            # a sign-in or another refresh may have finished during the wait
            saved = self.cache_handler.get_cached_token() or {}
            if saved and not self.is_token_expired(saved):
                return saved
            token = self._unsaved().refresh_access_token(
                saved.get("refresh_token", refresh_token)
            )
            token.update({k: saved[k] for k in LOGIN_FIELDS if k in saved})
            try:
                self.cache_handler.save_token_to_cache(token)
            except OSError as e:
                logger.warning(f"couldn't save the refreshed Spotify token: {e}")
        return token

    def status(self) -> SpotifyLoginStatus:
        """Whether the saved login works, and when it runs out.

        Asks Spotify only when the access token is due a refresh. Raises
        SpotifyUnavailable when that leaves the answer unknown."""
        token = self._working_token()
        if token is None:
            return SpotifyLoginStatus(signed_in=False)
        if "logged_in_at" not in token:
            return SpotifyLoginStatus(signed_in=True)
        expires_at = pendulum.parse(token["logged_in_at"]) + LOGIN_LIFETIME
        return SpotifyLoginStatus(
            signed_in=True,
            expires_at=expires_at,
            expires_soon=pendulum.now("UTC") >= expires_at - LOGIN_WARNING_PERIOD,
        )

    def sign_in(self, redirected_url: str) -> None:
        """Finish a sign-in, from the address Spotify sent the browser to.

        The saved login is replaced only if the new one works and is for the
        same account. Raises SpotifyLoginFailed or SpotifyUnavailable."""
        now = pendulum.now("UTC")
        unsaved = self._unsaved()
        try:
            _, code = self.parse_auth_response_url(redirected_url.strip())
            if not code:
                raise SpotifyLoginFailed("That address has no sign-in code in it")
            # before the code is spent, since this can find Spotify unavailable
            expected_account = self._saved_account_id()
            unsaved.get_access_token(code, as_dict=False, check_cache=False)
        except SpotifyOauthError as e:
            if e.error not in ("invalid_grant", "access_denied"):
                raise SpotifyUnavailable(str(e)) from e
            raise SpotifyLoginFailed(e.error_description or e.error) from e
        except requests.exceptions.RequestException as e:
            raise SpotifyUnavailable(str(e)) from e
        token = unsaved.cache_handler.get_cached_token()
        account = self._account_id(token["access_token"])
        if expected_account not in (None, account):
            raise SpotifyLoginFailed(
                "That is a different Spotify account from the one mydiary uses"
            )
        token.update(logged_in_at=now.isoformat(), account_id=account)
        try:
            with self.cache_handler.lock():
                self.cache_handler.save_token_to_cache(token)
        except OSError as e:
            logger.error(f"couldn't save the new Spotify login: {e}")
            raise SpotifyLoginFailed("The new login couldn't be saved") from e

    def _working_token(self) -> Optional[Dict]:
        try:
            return self.validate_token(self.cache_handler.get_cached_token())
        except SpotifyOauthError as e:
            if e.error != "invalid_grant":
                raise SpotifyUnavailable(str(e)) from e
            return None
        except requests.exceptions.RequestException as e:
            raise SpotifyUnavailable(str(e)) from e

    def _saved_account_id(self) -> Optional[str]:
        # None if there is no login to compare with, or it ended unrecorded
        saved = self.cache_handler.get_cached_token() or {}
        if "account_id" in saved:
            return saved["account_id"]
        token = self._working_token()
        return self._account_id(token["access_token"]) if token else None

    def _account_id(self, access_token: str) -> str:
        sp = spotipy.Spotify(
            auth=access_token,
            requests_session=self._session,
            requests_timeout=TIMEOUT,
            retries=0,
            status_retries=0,
        )
        try:
            return sp.current_user()["id"]
        except (SpotifyException, requests.exceptions.RequestException) as e:
            raise SpotifyUnavailable(str(e)) from e
