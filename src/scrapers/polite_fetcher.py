"""
A deliberately slow, honest HTTP client for scraping.

Rules it enforces:
- robots.txt is read first; a disallowed URL is never requested.
  If robots.txt cannot be read, nothing is requested.
- A fixed pause before every request (never shorter than MIN_DELAY).
- The client identifies itself with a plain User-Agent.
- Any sign of blocking (403, 429, 503 or a challenge page) stops the
  whole run. It never retries, rotates identities or solves challenges.
"""

import time
import urllib.error
import urllib.request
import urllib.robotparser
from urllib.parse import urlsplit


USER_AGENT = "IstanbulRentalScout/0.1 (personal use; low volume)"

MIN_DELAY = 5.0

BLOCK_STATUSES = {403, 429, 503}

CHALLENGE_MARKERS = ("captcha", "cf-chl", "challenge-platform")


class ScrapeStopped(Exception):
    """The site refused us or robots.txt forbids the request: stop."""


class PageNotFound(Exception):
    """The page does not exist (listing removed). Safe to skip."""


def urllib_transport(url, user_agent, timeout=20):
    """Fetch url and return (status, text). Never raises on HTTP errors."""

    request = urllib.request.Request(url, headers={
        "User-Agent": user_agent,
        "Accept-Language": "tr-TR,tr;q=0.9"
    })

    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, response.read().decode("utf-8", "replace")

    except urllib.error.HTTPError as error:
        return error.code, ""


class PoliteFetcher:

    def __init__(
        self,
        base_url,
        delay=8.0,
        transport=None,
        sleep=time.sleep,
        user_agent=USER_AGENT
    ):
        parts = urlsplit(base_url)
        self.origin = f"{parts.scheme}://{parts.netloc}"
        self.delay = max(float(delay), MIN_DELAY)
        # Looked up at call time so tests can block the network.
        self.transport = transport
        self.sleep = sleep
        self.user_agent = user_agent
        self.robots = None
        self.request_count = 0

    def _request(self, url):
        self.sleep(self.delay)
        self.request_count += 1

        try:
            transport = self.transport or urllib_transport
            return transport(url, self.user_agent)

        except OSError as error:
            raise ScrapeStopped(
                f"Network error for {url}: {type(error).__name__}"
            ) from error

    def _load_robots(self):
        status, text = self._request(self.origin + "/robots.txt")

        if status != 200:
            raise ScrapeStopped(
                f"robots.txt could not be read (HTTP {status}); "
                f"not scraping {self.origin}."
            )

        robots = urllib.robotparser.RobotFileParser()
        robots.parse(text.splitlines())
        self.robots = robots

    def fetch(self, url):
        """Return the page text, or raise ScrapeStopped / PageNotFound."""

        if not url.startswith(self.origin + "/"):
            raise ScrapeStopped(f"Refusing to leave {self.origin}: {url}")

        if self.robots is None:
            self._load_robots()

        if not self.robots.can_fetch(self.user_agent, url):
            raise ScrapeStopped(f"robots.txt disallows {url}")

        status, text = self._request(url)

        if status in BLOCK_STATUSES:
            raise ScrapeStopped(
                f"The site refused the request (HTTP {status}). Stopping."
            )

        if status in (404, 410):
            raise PageNotFound(url)

        if status != 200:
            raise ScrapeStopped(f"Unexpected HTTP {status} for {url}")

        lowered = text.lower()

        if any(marker in lowered for marker in CHALLENGE_MARKERS):
            raise ScrapeStopped(
                "The site returned a challenge page (bot check). Stopping."
            )

        return text
