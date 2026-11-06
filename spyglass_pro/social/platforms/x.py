"""X (Twitter) adapter — keyless profile + timeline over X's embed backend.

X publishes no anonymous profile API, but its own **embedded-timeline
widget** backend does serve one, without a key, a bearer or a browser:

    https://syndication.twitter.com/srv/timeline-profile/screen-name/<handle>

One GET returns an HTML page carrying a ``__NEXT_DATA__`` JSON blob; the
profile sits on the tweets inside it (X ships the author's legacy user
object with every entry) and the timeline is right there beside it. That is
why this adapter is ``browser=False``: the data arrives structured, so
driving a stealth browser at x.com — Instagram's shape — would add a
200 MB dependency and a DOM to parse for no gain.

What a keyless read yields: handle, name, bio, follower / following / post
counts, avatar, join date, verification, location, bio links, and the
account's recent posts. What it never yields: the follower and following
*lists* — there is no keyless list endpoint — so those are recorded as
walls, never as empty lists.

Honest limits, stated where they can be read:

* ``syndication.twitter.com`` rate-limits hard (a handful of requests earns
  a 429). A 429 is reported as rate-limited — never as "no such account";
* the profile is embedded in the timeline's tweets, so an account with no
  visible posts cannot be read through this backend at all. That refusal
  names the alternative instead of pretending the account does not exist;
* the endpoint is unofficial and its shape can change. When the data blob
  is missing the result says the shape changed;
* ``SPYGLASS_X_TOKEN`` (an official API v2 user-context token with
  ``users.read``) is the documented fallback: profile fields only, so
  posts are walled when it is the path that answered.

``normalize``, ``normalize_timeline`` and ``_page_props`` are pure and
offline-testable, mirroring the other adapters.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime

import httpx

from .. import registry
from ..schema import add_note, add_wall, set_fields

# What collection actually fills. "posts" is here because the embed backend
# returns the timeline; the follower/following *lists* are absent because no
# keyless endpoint serves them.
CAPABILITIES = (
    "profile", "bio", "followers", "following", "post_count", "posts",
    "avatar", "verified", "joined", "location", "links",
)

_EMBED = "https://syndication.twitter.com/srv/timeline-profile/screen-name/{handle}"
_API_V2 = "https://api.x.com/2"

# CHECK AGAIN compares like with like across platforms, so the window is the
# same 40 the harness pins for browser sessions.
_MAX_POSTS = 40

_TIMEOUT = 25.0
_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)

_NEXT_DATA = re.compile(
    r'<script id="__NEXT_DATA__" type="application/json">(.*?)</script>', re.S)

# Handles are 1-15 characters of letters, digits and underscores. Validated
# locally so a typo or a pasted URL never spends a rate-limited request.
_HANDLE_RE = re.compile(r"^[A-Za-z0-9_]{1,15}$")

_WS_RE = re.compile(r"\s+")

_WALL_LISTS = "follower/following lists require an authenticated session"
_WALL_POSTS_SYNDICATION = ("the account has no visible posts; X's embed backend "
                           "carries the profile on its timeline entries")
_WALL_POSTS_API = "the official API v2 profile endpoint returns no timeline"


def _text(value) -> str:
    return _WS_RE.sub(" ", str(value or "")).strip()


def _iso(value) -> str | None:
    """X's ``Mon Jun 10 12:00:00 +0000 2013`` → ISO 8601, or the raw text.

    A date the schema cannot parse is still better than a dropped field, so
    an unrecognised shape is passed through untouched rather than guessed.
    """
    text = _text(value)
    if not text:
        return None
    try:
        return datetime.strptime(text, "%a %b %d %H:%M:%S %z %Y").isoformat()
    except ValueError:
        return text


def _urls(user) -> list[str]:
    """Bio links: expanded description urls, the profile url's expansion, and
    the profile url itself only when no expansion stands in for it.

    X's ``entities.url`` block carries both the t.co short link and its
    expansion; keeping both would double every profile link.
    """
    if not isinstance(user, dict):
        return []
    out: list[str] = []
    shortened: set[str] = set()
    entities = user.get("entities") or {}
    for section in ("description", "url"):
        block = entities.get(section) or {}
        for entity in block.get("urls") or []:
            if not isinstance(entity, dict):
                continue
            short = entity.get("url")
            if short:
                shortened.add(short)
            expanded = entity.get("expanded_url") or short
            if expanded:
                out.append(expanded)
    profile_url = user.get("url")
    if profile_url and profile_url not in shortened:
        out.append(profile_url)

    seen, unique = set(), []
    for item in out:
        if item not in seen:
            seen.add(item)
            unique.append(item)
    return unique


def normalize(user: dict, result: dict) -> None:
    """Map an X user object onto the normalized schema.

    X ships two shapes for the same person: the embed backend's **flat**
    legacy object and the GraphQL/API **nested** one (``legacy`` + ``core``).
    Both are read here so one normalizer serves either path.

    Pure and offline-testable: no network.
    """
    if not isinstance(user, dict):
        return
    legacy = user.get("legacy") if isinstance(user.get("legacy"), dict) else {}
    core = user.get("core") if isinstance(user.get("core"), dict) else {}
    if not legacy and not core and not user.get("screen_name"):
        # Nothing to map. "no user object" and "a user with no fields" must
        # never look alike.
        return

    def val(*names):
        """First non-empty value across core → flat → legacy."""
        for name in names:
            for source in (core, user, legacy):
                value = source.get(name)
                if value not in (None, ""):
                    return value
        return None

    result["found"] = True
    result["handle"] = val("screen_name") or result.get("handle")

    set_fields(
        result,
        display_name=val("name"),
        bio=val("description"),
        follower_count=val("followers_count"),
        following_count=val("friends_count"),
        post_count=val("statuses_count"),
        verified=bool(val("verified") or val("verified_type")),
        private=bool(val("protected")),
        joined=_iso(val("created_at")),
        location=val("location"),
        avatar_url=val("profile_image_url_https") or val("profile_image_url"),
        external_links=_urls(user) or _urls(legacy),
    )

    if val("followers_count") is None:
        add_note(result, "follower count not present in the response")


def normalize_timeline(props: dict, handle: str, result: dict) -> bool:
    """Read the profile and posts out of the embed backend's page data.

    The author's user object rides on each timeline entry, so the profile is
    found by matching an entry's author against the handle we asked for —
    retweets of other accounts carry *their* user object and must not become
    this account's profile.

    Returns True when a profile was found. Pure and offline-testable.
    """
    entries = ((props or {}).get("timeline") or {}).get("entries") or []
    wanted = (handle or "").strip().lstrip("@").lower()
    user = None
    posts: list[dict] = []
    seen: set[str] = set()

    for entry in entries:
        tweet = ((entry or {}).get("content") or {}).get("tweet") or {}
        if not isinstance(tweet, dict):
            continue
        author = tweet.get("user") or {}
        screen_name = str(author.get("screen_name") or "").lower()
        if user is None and screen_name == wanted:
            user = author
        if screen_name != wanted:
            # A retweet of someone else is not this account's post.
            continue
        post_id = str(tweet.get("id_str") or tweet.get("id") or "")
        if not post_id or post_id in seen:
            continue
        seen.add(post_id)
        media = (tweet.get("entities") or {}).get("media") or []
        posts.append({
            "id": post_id,
            "url": tweet.get("permalink") or f"https://x.com/{handle}/status/{post_id}",
            "caption": _text(tweet.get("full_text") or tweet.get("text")),
            "media_type": "media" if media else None,
            "likes": tweet.get("favorite_count"),
            "comments": tweet.get("reply_count"),
            "timestamp": _iso(tweet.get("created_at")),
        })

    if user is None:
        return False
    normalize(user, result)
    result["posts"] = posts[:_MAX_POSTS]
    return True


def normalize_api_user(user: dict, result: dict) -> None:
    """Map an official API v2 user object onto the schema.

    ``public_metrics`` carries the same counts the embed object exposes, so
    both routes converge on one set of fields. Pure and offline-testable.
    """
    metrics = user.get("public_metrics") or {}
    result["found"] = True
    set_fields(
        result,
        display_name=user.get("name"),
        bio=user.get("description"),
        url=f"https://x.com/{user['username']}" if user.get("username") else None,
        follower_count=metrics.get("followers_count"),
        following_count=metrics.get("following_count"),
        post_count=metrics.get("tweet_count"),
        verified=bool(user.get("verified")),
        private=bool(user.get("protected")),
        joined=_iso(user.get("created_at")),
        location=user.get("location"),
        avatar_url=user.get("profile_image_url"),
    )


def _page_props(html: str) -> dict | None:
    """The ``__NEXT_DATA__`` page data, or None when the shape changed."""
    match = _NEXT_DATA.search(html or "")
    if not match:
        return None
    try:
        data = json.loads(match.group(1))
    except Exception:
        return None
    props = ((data or {}).get("props") or {}).get("pageProps")
    return props if isinstance(props, dict) else None


def _apply_walls(result: dict, posts_visible: bool) -> None:
    """Record what X will not show, and why.

    The lists are always walls: no keyless endpoint serves them. Posts are
    walled only when the path that answered had no timeline — silence there
    would read as "this account posts nothing".
    """
    add_wall(result, "followers", "followers list", _WALL_LISTS)
    add_wall(result, "following", "following list", _WALL_LISTS)
    if not posts_visible:
        add_wall(result, "posts", "posts",
                 _WALL_POSTS_API if result.get("source") == "api_v2"
                 else _WALL_POSTS_SYNDICATION)


def _embed(client: httpx.Client, handle: str, result: dict) -> bool:
    """Try the keyless embed backend. True when it produced a profile.

    A 429 is called out by name: this endpoint rate-limits after a handful
    of requests, and reporting that as a profile miss would be a lie the
    operator cannot untangle.
    """
    try:
        response = client.get(_EMBED.format(handle=handle))
    except Exception as exc:
        add_note(result, "X embed backend unreachable: "
                         f"{' '.join(str(exc).split())[:120]}")
        return False

    if response.status_code == 429:
        add_note(result, "X's embed backend rate-limited this request (HTTP 429) "
                         "— it allows only a few reads in a row; retry later")
        return False
    if response.status_code != 200:
        add_note(result, f"X embed backend answered HTTP {response.status_code}")
        return False

    props = _page_props(response.text)
    if props is None:
        add_note(result, "X's embed backend returned a page without its data "
                         "blob — the response shape changed")
        return False

    if normalize_timeline(props, handle, result):
        result["source"] = "embed timeline"
        return True

    add_note(result, "X's embed backend returned no entry authored by "
                     f"@{handle}: the account has no visible posts, is "
                     "protected, or does not exist. X carries the profile on "
                     "its timeline entries, so a profile with no posts is not "
                     "readable here — SPYGLASS_X_TOKEN takes the documented "
                     "API path instead.")
    return False


def _official(client: httpx.Client, handle: str, result: dict) -> bool:
    """Try the documented API v2 path. True only when it produced a profile.

    Profile fields only: this endpoint has no timeline, so the caller walls
    the posts rather than leaving them looking empty.
    """
    token = os.environ.get("SPYGLASS_X_TOKEN", "").strip()
    if not token:
        return False
    try:
        response = client.get(
            f"{_API_V2}/users/by/username/{handle}",
            headers={"authorization": f"Bearer {token}", "accept": "application/json"},
        )
    except Exception:
        add_note(result, "X API v2 unreachable")
        return False

    if response.status_code == 200:
        try:
            data = response.json()
        except Exception:
            data = None
        user = (data or {}).get("data") if isinstance(data, dict) else None
        if isinstance(user, dict) and user.get("id"):
            result["source"] = "api_v2"
            normalize_api_user(user, result)
            return True

    add_note(result, "X API v2 rejected the request "
                     f"(HTTP {response.status_code}) — check that "
                     "SPYGLASS_X_TOKEN is current and has users.read")
    return False


def collect(page, cfg, handle: str, result: dict) -> None:
    """Fill `result` with what X will give us for `handle`.

    ``page`` is always None here (``browser=False``) — kept in the signature
    so every adapter shares one call shape. ``cfg`` is unused: httpx honours
    the proxy the runner already exported into the environment.
    """
    handle = (handle or "").strip().lstrip("@").strip()
    if not handle:
        return
    if not _HANDLE_RE.match(handle):
        result["error"] = (f"{handle!r} is not a valid X handle (1-15 letters, "
                           "digits or underscores)")
        return
    result["handle"] = handle

    headers = {"User-Agent": _UA, "Accept": "text/html,application/json"}
    try:
        with httpx.Client(timeout=_TIMEOUT, headers=headers,
                          follow_redirects=True) as client:
            # Keyless first: it is the only path that also returns posts.
            if _embed(client, handle, result):
                _apply_walls(result, posts_visible=bool(result["posts"]))
                return
            if _official(client, handle, result):
                _apply_walls(result, posts_visible=False)
                return
    except httpx.TimeoutException:
        result["error"] = "X timed out — retry later"
        return
    except Exception as exc:
        result["error"] = f"X collection failed: {' '.join(str(exc).split())[:140]}"
        return

    # Neither path answered: say what that means instead of an empty result.
    reasons = " ".join(result.get("notes") or [])
    if "rate-limited" in reasons:
        result["error"] = ("X rate-limited this check — no data was collected. "
                           "Retry later; nothing was written over the baseline.")
    else:
        result["error"] = (f"X returned no readable profile for @{handle}. "
                           "Set SPYGLASS_X_TOKEN for the documented API path.")


platform = registry.register(registry.Platform(
    key="x",
    label="X",
    homepage="https://x.com",
    url="https://x.com/{handle}",
    capabilities=CAPABILITIES,
    login="none",
    browser=False,
    collect=collect,
))
