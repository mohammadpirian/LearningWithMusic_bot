import html
import json
import re
import threading
import time
import unicodedata
from dataclasses import dataclass
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen


MAX_AUDIO_BYTES = 49_000_000


class ServiceError(Exception):
    def __init__(self, service, status=None, retry_after=None):
        self.service = service
        self.status = status
        self.retry_after = retry_after
        super().__init__(f"{service}: {status or 'unavailable'}")


def request_json(service, url, *, params=None, payload=None, headers=None, timeout=15):
    if params:
        url += "?" + urlencode(params)
    headers = {"Accept": "application/json", **(headers or {})}
    if isinstance(payload, dict):
        payload = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    try:
        with urlopen(Request(url, data=payload, headers=headers), timeout=timeout) as response:
            data = json.loads(response.read(4 * 1024 * 1024))
    except HTTPError as exc:
        retry_after = exc.headers.get("Retry-After", "")
        exc.close()
        raise ServiceError(service, exc.code, retry_after) from None
    except (URLError, OSError, HTTPException, ValueError):
        raise ServiceError(service) from None
    if not isinstance(data, dict):
        raise ServiceError(service)
    return data


def normalized(value):
    return "".join(
        char for char in unicodedata.normalize("NFKC", value or "").casefold()
        if char.isalnum()
    )


@dataclass(frozen=True)
class Track:
    title: str
    artist: str
    duration: int | None = None
    edition: str = ""
    isrc: str = ""

    @property
    def label(self):
        return f"{self.title} — {self.artist}" if self.artist else self.title

    @property
    def spotify_url(self):
        return "https://open.spotify.com/search/" + quote(f"{self.title} {self.artist}".strip(), safe="")

    def matches(self, title, artist, duration=None):
        if not normalized(self.artist) or normalized(self.title) != normalized(title):
            return False
        if normalized(self.artist) != normalized(artist):
            return False
        return not (self.duration and duration and abs(self.duration - duration) > 5)


class MusicBrainz:
    URL = "https://musicbrainz.org/ws/2/recording"

    def __init__(self, contact):
        self.user_agent = "TelBotMusic/1.0" + (f" ({contact})" if contact else "")
        self.lock = threading.Lock()
        self.next_request = 0.0

    def search(self, text):
        escaped = re.sub(r'([+\-!(){}\[\]^"~*?:\\/|&])', r'\\\1', text)
        recordings = []
        error = None
        for field in ("recording", "artist"):
            try:
                recordings.extend(self.search_field(f'{field}:"{escaped}"'))
            except ServiceError as exc:
                error = exc
        if not recordings and error:
            raise error
        recordings.sort(key=lambda result: result.get("score", 0), reverse=True)

        results = []
        seen = set()
        for recording in recordings:
            credits = recording.get("artist-credit", [])
            artist = "".join(credit["name"] + credit.get("joinphrase", "") for credit in credits)
            title = recording["title"]
            duration = round(recording["length"] / 1000) if recording.get("length") else None
            edition = recording.get("disambiguation", "")
            isrcs = recording.get("isrcs", [])
            key = (normalized(title), normalized(artist), normalized(edition))
            if artist and key not in seen:
                results.append(Track(title, artist, duration, edition, isrcs[0] if len(isrcs) == 1 else ""))
                seen.add(key)
            if len(results) == 8:
                break
        return results

    def search_field(self, query):
        with self.lock:
            for attempt in range(2):
                time.sleep(max(0, self.next_request - time.monotonic()))
                try:
                    data = request_json(
                        "MusicBrainz", self.URL, params={"query": query, "fmt": "json", "limit": 12},
                        headers={"User-Agent": self.user_agent},
                    )
                except ServiceError as exc:
                    retry_after = exc.retry_after or ""
                    if retry_after and not retry_after.isdecimal():
                        self.next_request = time.monotonic() + 2
                        raise
                    delay = max(2, int(retry_after or "0"))
                    self.next_request = time.monotonic() + delay
                    if attempt or exc.status not in (429, 503) or delay > 10:
                        raise
                else:
                    self.next_request = time.monotonic() + 1.05
                    return data.get("recordings", [])


@dataclass(frozen=True)
class JamendoTrack:
    url: str
    page: str
    license_url: str


def is_jamendo_url(url):
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        return (
            parts.scheme == "https"
            and (host == "jamendo.com" or host.endswith(".jamendo.com"))
            and not parts.username and not parts.password and parts.port in (None, 443)
        )
    except ValueError:
        return False


class JamendoRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not is_jamendo_url(newurl):
            raise ServiceError("Jamendo")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class Jamendo:
    URL = "https://api.jamendo.com/v3.0/tracks/"

    def __init__(self, client_id):
        self.client_id = client_id

    def match(self, track):
        if not self.client_id or not track.artist:
            return None
        result = request_json(
            "Jamendo", self.URL,
            params={
                "client_id": self.client_id, "format": "json", "limit": 30,
                "namesearch": track.title, "artist_name": track.artist, "audiodlformat": "mp32",
            },
        )
        if result.get("headers", {}).get("status") != "success":
            raise ServiceError("Jamendo")
        matches = []
        for candidate in result.get("results", []):
            duration = int(candidate["duration"]) if candidate.get("duration") else None
            if not track.matches(candidate.get("name"), candidate.get("artist_name"), duration):
                continue
            url = candidate.get("audiodownload") or ""
            if candidate.get("audiodownload_allowed") is True and is_jamendo_url(url):
                track_id = str(candidate.get("id", ""))
                if track_id.isascii() and track_id.isdecimal():
                    matches.append(JamendoTrack(
                        url, f"https://www.jamendo.com/track/{track_id}", candidate.get("license_ccurl", ""),
                    ))
        return matches[0] if len(matches) == 1 else None

    @staticmethod
    def download(track):
        if not is_jamendo_url(track.url):
            raise ServiceError("Jamendo")
        try:
            with build_opener(JamendoRedirects()).open(track.url, timeout=25) as response:
                mime = response.headers.get_content_type()
                if not (mime.startswith("audio/") or mime == "application/octet-stream"):
                    raise ServiceError("Jamendo")
                if int(response.headers.get("Content-Length", 0)) > MAX_AUDIO_BYTES:
                    raise ServiceError("Jamendo", 413)
                data = response.read(MAX_AUDIO_BYTES + 1)
        except HTTPError as exc:
            exc.close()
            raise ServiceError("Jamendo", exc.code) from None
        except (URLError, OSError, HTTPException, ValueError):
            raise ServiceError("Jamendo") from None
        if not data or len(data) > MAX_AUDIO_BYTES:
            raise ServiceError("Jamendo", 413 if data else None)
        return data


@dataclass(frozen=True)
class Lyrics:
    text: str
    credit: str


class Musixmatch:
    URL = "https://api.musixmatch.com/ws/1.1/"

    def __init__(self, key):
        self.key = key

    def lookup(self, method, params):
        reply = request_json("Musixmatch", self.URL + method, params={**params, "apikey": self.key})
        message = reply.get("message", {})
        status = message.get("header", {}).get("status_code")
        if status == 404:
            return {}
        if status != 200:
            raise ServiceError("Musixmatch", status)
        return message.get("body") or {}

    def lyrics(self, track):
        if not self.key or not track.artist:
            return None
        params = {"q_track": track.title, "q_artist": track.artist}
        if track.isrc:
            params["track_isrc"] = track.isrc
        match = self.lookup("matcher.track.get", params).get("track", {})
        track_id = match.get("track_id")
        if not track_id or match.get("restricted") or match.get("instrumental"):
            return None
        if not track.matches(match.get("track_name"), match.get("artist_name"), match.get("track_length")):
            return None
        data = self.lookup("track.lyrics.get", {"track_id": track_id}).get("lyrics", {})
        body = (data.get("lyrics_body") or "").strip()
        if data.get("restricted") or data.get("instrumental") or not body:
            return None
        if (data.get("lyrics_language") or "").lower().split("-")[0] != "en":
            return None
        if "this lyrics is not for commercial use" in body.casefold() or re.search(r"(?m)^\*{5,}\s*$", body):
            return None
        source = match.get("track_share_url") or "https://www.musixmatch.com/"
        return Lyrics(body, "\n".join(filter(None, [data.get("lyrics_copyright"), f"Musixmatch · {source}"])))


class GoogleTranslation:
    URL = "https://translation.googleapis.com/language/translate/v2"

    def __init__(self, key):
        self.key = key

    def translate(self, lines):
        if not self.key:
            raise ServiceError("Google Cloud Translation")
        translated = []
        batch = []
        size = 0
        for line in lines:
            if len(line) > 4500:
                raise ServiceError("Google Cloud Translation", 413)
            if len(batch) == 100 or size + len(line) > 4500:
                translated.extend(self.request_batch(batch))
                batch, size = [], 0
            batch.append(line)
            size += len(line)
        if batch:
            translated.extend(self.request_batch(batch))
        return translated

    def request_batch(self, batch):
        data = request_json(
            "Google Cloud Translation", self.URL,
            headers={"X-Goog-Api-Key": self.key},
            payload={"q": batch, "source": "en", "target": "fa", "format": "text"},
        )
        results = data.get("data", {}).get("translations", [])
        if len(results) != len(batch) or any(not item.get("translatedText") for item in results):
            raise ServiceError("Google Cloud Translation")
        return [html.unescape(item["translatedText"]) for item in results]
