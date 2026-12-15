import html
import json
import os
import re
import ssl
import sysconfig
import threading
import time
import unicodedata
from dataclasses import dataclass
from html.parser import HTMLParser
from http.client import HTTPException
from ipaddress import ip_address
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener, urlopen


MAX_AUDIO_BYTES = 49_000_000
SPOTIFY_INPUT = re.compile(
    r"(?<![\w./@])(?:spotify:[^\s<>\"']+|(?:https?://)?"
    r"(?:open\.spotify\.com|spotify\.link)(?=[:/?#\s]|$)[^\s<>\"']*)",
    re.IGNORECASE,
)
SPOTIFY_TRACK_PATH = re.compile(r"/(?:intl-[a-zA-Z-]+/)?(?:embed/)?track/([A-Za-z0-9]{22})/?")


class ServiceError(Exception):
    def __init__(self, service, status=None, retry_after=None):
        self.service = service
        self.status = status
        self.retry_after = retry_after
        super().__init__(f"{service}: {status or 'unavailable'}")


def request_json(service, url, *, params=None, payload=None, headers=None, timeout=15, context=None, response_type=dict):
    if params:
        url += "?" + urlencode(params, doseq=True)
    headers = {"Accept": "application/json", **(headers or {})}
    if isinstance(payload, dict):
        payload = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    try:
        with urlopen(Request(url, data=payload, headers=headers), timeout=timeout, context=context) as response:
            data = json.loads(response.read(4 * 1024 * 1024))
    except HTTPError as exc:
        retry_after = exc.headers.get("Retry-After", "")
        exc.close()
        raise ServiceError(service, exc.code, retry_after) from None
    except (URLError, OSError, HTTPException, ValueError):
        raise ServiceError(service) from None
    if not isinstance(data, response_type):
        raise ServiceError(service)
    return data


def verified_tls_context():
    context = ssl.create_default_context()
    # Some Windows runtimes ship additional public roots with pip.
    bundle = Path(sysconfig.get_path("purelib")) / "pip" / "_vendor" / "certifi" / "cacert.pem"
    if bundle.is_file():
        context.load_verify_locations(cafile=str(bundle))
    return context


def normalized(value):
    return "".join(
        char for char in unicodedata.normalize("NFKC", value or "").casefold()
        if char.isalnum()
    )


def spotify_track_link(text):
    """Return one normalized Spotify link, or None when this is a name search."""
    links = set()
    for candidate in SPOTIFY_INPUT.findall(text):
        candidate = candidate.rstrip(".,;:!?)]}")
        if match := re.fullmatch(r"spotify:track:([A-Za-z0-9]{22})", candidate, re.IGNORECASE):
            links.add(f"https://open.spotify.com/track/{match[1]}")
            continue
        url = urlsplit(candidate if "://" in candidate else "https://" + candidate)
        if url.netloc.lower() == "open.spotify.com":
            if track := SPOTIFY_TRACK_PATH.fullmatch(url.path):
                links.add(f"https://open.spotify.com/track/{track[1]}")
                continue
        if url.netloc.lower() == "spotify.link" and re.fullmatch(r"/[A-Za-z0-9_-]+/?", url.path):
            links.add("https://spotify.link" + url.path)
            continue
        raise ValueError("Unsupported Spotify link")
    if len(links) > 1:
        raise ValueError("More than one Spotify link")
    return next(iter(links), None)


def direct_audio_link(text):
    """Find a public audio URL for Telegram to fetch."""
    links = {url.rstrip(".,;:!?)]}") for url in re.findall(r"https?://[^\s<>\"']+", text, re.IGNORECASE)}
    if not links:
        return None
    if len(links) != 1:
        raise ValueError("Send one audio link")
    link = links.pop()
    parts = urlsplit(link)
    host = (parts.hostname or "").rstrip(".")
    try:
        public_host = ip_address(host).is_global
    except ValueError:
        public_host = "." in host and not host.endswith((".local", ".localhost", ".internal"))
    if (
        not public_host or parts.username is not None or "\\" in link
        or not parts.path.lower().endswith((".mp3", ".m4a"))
    ):
        raise ValueError("Unsupported audio link")
    return parts._replace(fragment="").geturl()


class SpotifyRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        try:
            parts = urlsplit(newurl)
            if parts.scheme != "https" or parts.netloc.lower() not in ("open.spotify.com", "spotify.link"):
                raise ValueError
            target = spotify_track_link(newurl)
            if not target:
                raise ValueError
        except ValueError:
            raise ServiceError("Spotify", 400) from None
        return super().redirect_request(req, fp, code, msg, headers, target)


class SpotifyEmbedArtists(HTMLParser):
    def __init__(self):
        super().__init__()
        self.artists = {}
        self.artist_id = None
        self.name_parts = []

    def handle_starttag(self, tag, attrs):
        if tag != "a":
            return
        parts = urlsplit(dict(attrs).get("href") or "")
        artist = re.fullmatch(r"/artist/([A-Za-z0-9]{22})/?", parts.path)
        if artist and parts.netloc.lower() in ("", "open.spotify.com"):
            self.artist_id = artist[1]
            self.name_parts = []

    def handle_data(self, data):
        if self.artist_id:
            self.name_parts.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.artist_id:
            name = " ".join("".join(self.name_parts).split())
            if name:
                self.artists.setdefault(self.artist_id, name)
            self.artist_id = None


class Spotify:
    @staticmethod
    def expand(url):
        if not url.startswith("https://spotify.link/"):
            return url
        try:
            opener = build_opener(SpotifyRedirects(), HTTPSHandler(context=verified_tls_context()))
            with opener.open(url, timeout=10) as response:
                target = spotify_track_link(response.geturl())
        except HTTPError as exc:
            exc.close()
            raise ServiceError("Spotify", exc.code) from None
        except (URLError, OSError, HTTPException, ValueError):
            raise ServiceError("Spotify") from None
        if not target or not target.startswith("https://open.spotify.com/track/"):
            raise ServiceError("Spotify", 404)
        return target

    @staticmethod
    def title(url):
        data = request_json(
            "Spotify", "https://open.spotify.com/oembed", params={"url": url}, timeout=8,
            context=verified_tls_context(),
        )
        return (data.get("title") or "").strip()

    @staticmethod
    def artist(url):
        path = urlsplit(url).path
        if not SPOTIFY_TRACK_PATH.fullmatch(path):
            raise ServiceError("Spotify", 400)
        request = Request(f"https://open.spotify.com/embed{path}", headers={"Accept": "text/html"})
        parser = SpotifyEmbedArtists()
        try:
            with urlopen(request, timeout=8, context=verified_tls_context()) as response:
                final = urlsplit(response.geturl())
                if final.hostname != "open.spotify.com" or final.path != f"/embed{path}":
                    raise ServiceError("Spotify")
                body = response.read(512 * 1024).decode("utf-8", "replace")
            parser.feed(body)
            parser.close()
        except HTTPError as exc:
            exc.close()
            raise ServiceError("Spotify", exc.code) from None
        except (URLError, OSError, HTTPException, ValueError):
            raise ServiceError("Spotify") from None
        return ", ".join(parser.artists.values())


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
            track = self.track_from_recording(recording)
            key = (normalized(track.title), normalized(track.artist), normalized(track.edition))
            if track.artist and key not in seen:
                results.append(track)
                seen.add(key)
            if len(results) == 8:
                break
        return results

    def search_field(self, query):
        return self.lookup(self.URL, {"query": query, "fmt": "json", "limit": 12}).get("recordings", [])

    @staticmethod
    def track_from_recording(recording):
        credits = recording.get("artist-credit", [])
        artist = "".join(credit["name"] + credit.get("joinphrase", "") for credit in credits)
        duration = round(recording["length"] / 1000) if recording.get("length") else None
        isrcs = recording.get("isrcs", [])
        return Track(
            recording["title"], artist, duration, recording.get("disambiguation", ""),
            isrcs[0] if len(isrcs) == 1 else "",
        )

    def recording_for_url(self, url):
        try:
            data = self.lookup(
                "https://musicbrainz.org/ws/2/url",
                {"resource": url, "inc": "recording-rels", "fmt": "json"},
            )
        except ServiceError as exc:
            if exc.status == 404:
                return None
            raise
        ids = {
            entry["recording"]["id"] for entry in data.get("relations", [])
            if re.fullmatch(r"[a-f0-9-]{36}", entry.get("recording", {}).get("id", ""))
        }
        if len(ids) != 1:
            return None
        recording = self.lookup(
            f"{self.URL}/{ids.pop()}", {"inc": "artist-credits+isrcs", "fmt": "json"},
        )
        track = self.track_from_recording(recording)
        return track if track.artist else None

    def lookup(self, url, params):
        with self.lock:
            for attempt in range(2):
                time.sleep(max(0, self.next_request - time.monotonic()))
                try:
                    data = request_json(
                        "MusicBrainz", url, params=params, headers={"User-Agent": self.user_agent},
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
                    return data


@dataclass(frozen=True)
class AudioDownload:
    url: str
    page: str
    license_url: str


def is_source_url(url, domain):
    try:
        parts = urlsplit(url)
        host = parts.hostname or ""
        return (
            parts.scheme == "https"
            and (host == domain or host.endswith(f".{domain}"))
            and not parts.username and not parts.password and parts.port in (None, 443)
        )
    except ValueError:
        return False


class AudioRedirects(HTTPRedirectHandler):
    def __init__(self, service, domain):
        self.service = service
        self.domain = domain

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not is_source_url(newurl, self.domain):
            raise ServiceError(self.service)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def download_audio(service, domain, url):
    if not is_source_url(url, domain):
        raise ServiceError(service)
    try:
        opener = build_opener(AudioRedirects(service, domain), HTTPSHandler(context=verified_tls_context()))
        with opener.open(url, timeout=25) as response:
            mime = response.headers.get_content_type()
            if not (mime.startswith("audio/") or mime == "application/octet-stream"):
                raise ServiceError(service)
            if int(response.headers.get("Content-Length", 0)) > MAX_AUDIO_BYTES:
                raise ServiceError(service, 413)
            data = response.read(MAX_AUDIO_BYTES + 1)
    except HTTPError as exc:
        exc.close()
        raise ServiceError(service, exc.code) from None
    except (URLError, OSError, HTTPException, ValueError):
        raise ServiceError(service) from None
    if not data or len(data) > MAX_AUDIO_BYTES:
        raise ServiceError(service, 413 if data else None)
    return data


class Jamendo:
    NAME = "Jamendo"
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
            if candidate.get("audiodownload_allowed") is True and is_source_url(url, "jamendo.com"):
                track_id = str(candidate.get("id", ""))
                if track_id.isascii() and track_id.isdecimal():
                    matches.append(AudioDownload(
                        url, f"https://www.jamendo.com/track/{track_id}", candidate.get("license_ccurl", ""),
                    ))
        return matches[0] if len(matches) == 1 else None

    @staticmethod
    def download(track):
        return download_audio(Jamendo.NAME, "jamendo.com", track.url)


class InternetArchive:
    NAME = "Internet Archive"
    URL = "https://archive.org"
    IDENTIFIER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,99}")
    LICENSE = re.compile(
        r"https?://(?:www\.)?creativecommons\.org"
        r"/(?:licenses/by(?:-nc)?(?:-sa|-nd)?|publicdomain/(?:zero|mark))/[0-9]+\.[0-9]+(?:/[a-z]{2})?/?",
        re.IGNORECASE,
    )

    def lookup(self, path, *, params=None):
        return request_json(
            self.NAME, self.URL + path, params=params, timeout=8, context=verified_tls_context(),
        )

    def search_rows(self, query):
        data = self.lookup("/advancedsearch.php", params={
            "q": f"mediatype:audio AND licenseurl:* AND ({query})",
            "fl[]": ["identifier", "title", "creator"], "rows": 8, "output": "json",
        })
        response = data.get("response")
        if not isinstance(response, dict) or not isinstance(response.get("docs"), list):
            raise ServiceError(self.NAME)
        return [row for row in response["docs"] if isinstance(row, dict)]

    @staticmethod
    def track_from_item(item):
        title, creator = item.get("title"), item.get("creator")
        if isinstance(creator, list):
            creator = ", ".join(name for name in creator if isinstance(name, str) and name.strip())
        if isinstance(title, str) and isinstance(creator, str) and title.strip() and creator.strip():
            prefix, _, song = title.partition(" - ")
            if song.strip() and normalized(prefix) == normalized(creator):
                title = song
            return Track(title.strip(), creator.strip())
        return None

    def search(self, text):
        phrase = json.dumps(" ".join(text.split()), ensure_ascii=False)
        tracks = {}
        for item in self.search_rows(f"title:{phrase} OR creator:{phrase}"):
            if track := self.track_from_item(item):
                tracks.setdefault((normalized(track.title), normalized(track.artist)), track)
        return list(tracks.values())

    def match(self, track):
        title = json.dumps(track.title, ensure_ascii=False)
        artist = json.dumps(track.artist, ensure_ascii=False)
        for item in self.search_rows(f"title:{title} AND creator:{artist}"):
            identifier = item.get("identifier")
            candidate = self.track_from_item(item)
            if not candidate or normalized(track.artist) != normalized(candidate.artist):
                continue
            if not isinstance(identifier, str) or not self.IDENTIFIER.fullmatch(identifier):
                continue
            try:
                record = self.lookup(f"/metadata/{identifier}")
            except ServiceError as exc:
                if exc.status != 404:
                    raise
                continue
            if match := self.file_for_track(record, identifier, track):
                return match
        return None

    def file_for_track(self, record, identifier, track):
        metadata = record.get("metadata") or {}
        license_url = metadata.get("licenseurl")
        identity = self.track_from_item(metadata)
        if (
            metadata.get("access-restricted-item") or record.get("is_dark") or not identity
            or normalized(track.artist) != normalized(identity.artist) or not isinstance(license_url, str)
            or not self.LICENSE.fullmatch(license_url.strip())
        ):
            return None
        mp3s = []
        for file in record.get("files", []):
            name = file.get("name")
            size = str(file.get("size", ""))
            if (
                isinstance(name, str) and name.lower().endswith(".mp3") and "\\" not in name
                and all(part not in ("", ".", "..") for part in name.split("/"))
                and not file.get("private") and re.fullmatch(r"[0-9]{1,8}", size)
                and 0 < int(size) <= MAX_AUDIO_BYTES
            ):
                mp3s.append(file)
        matches = {}
        for file in mp3s:
            name = file["name"]
            if len(mp3s) == 1 and track.matches(identity.title, identity.artist):
                default_title = identity.title
            else:
                default_title = Path(name).stem
            file_title = file.get("title") or default_title
            creator = file.get("creator") or identity.artist
            if not (isinstance(file_title, str) and isinstance(creator, str)):
                continue
            if track.matches(file_title, creator, self.duration(file.get("length"))):
                original = file.get("original")
                if not isinstance(original, str) or not original:
                    original = name
                if file.get("source") == "original" or original not in matches:
                    matches[original] = name
        if len(matches) != 1:
            return None
        name = next(iter(matches.values()))
        return AudioDownload(
            f"{self.URL}/download/{identifier}/{quote(name)}",
            f"{self.URL}/details/{identifier}", license_url.strip(),
        )

    @staticmethod
    def duration(length):
        if not isinstance(length, (str, int, float)):
            return None
        fields = str(length).split(":")
        if len(fields) <= 3 and all(field.isdecimal() for field in fields[:-1]):
            seconds = re.fullmatch(r"[0-9]{1,8}(?:\.[0-9]+)?", fields[-1])
            if seconds:
                return float(seconds[0]) + sum(60 ** i * int(field) for i, field in enumerate(reversed(fields[:-1]), 1))
        return None

    @staticmethod
    def download(track):
        return download_audio(InternetArchive.NAME, "archive.org", track.url)


@dataclass(frozen=True)
class Lyrics:
    text: str
    credit: str


class LRCLib:
    URL = "https://lrclib.net"

    def __init__(self, contact, enabled=True):
        self.contact = contact
        self.enabled = enabled

    def lookup(self, path, *, params=None, response_type=dict):
        contact = f" ({self.contact})" if self.contact else ""
        try:
            return request_json(
                "LRCLIB", self.URL + path, params=params, timeout=10,
                headers={"User-Agent": f"TelBotMusic/1.2{contact}"}, response_type=response_type,
            )
        except ServiceError as exc:
            if exc.status == 404:
                return response_type()
            raise

    def lyrics(self, track):
        if not self.enabled or not track.artist:
            return None
        candidates = self.lookup(
            "/api/v2/search", params={"track_name": track.title, "artist_name": track.artist}, response_type=list,
        )
        exact = [
            item for item in candidates
            if type(item.get("id")) is int and item["id"] > 0 and item.get("hasPlainLyrics")
            and not item.get("instrumental") and track.matches(
                item.get("trackName"), item.get("artistName"), item.get("duration"),
            )
        ]
        if track.duration and exact:
            exact.sort(key=lambda item: abs(track.duration - (item.get("duration") or 0)))
        if not exact:
            return None
        record_id = exact[0]["id"]
        record = self.lookup(f"/api/get/{record_id}")
        if record.get("instrumental") or not track.matches(
            record.get("trackName"), record.get("artistName"), record.get("duration"),
        ):
            return None
        text = (record.get("plainLyrics") or "").strip()
        if text and self.is_english(text):
            return Lyrics(text, f"LRCLIB · {self.URL}/api/get/{record_id}")
        return None

    @staticmethod
    def is_english(text):
        letters = [char for char in text if char.isalpha()]
        if not letters or sum("LATIN" in unicodedata.name(char, "") for char in letters) < len(letters) * 0.8:
            return False
        try:
            from langdetect import DetectorFactory, LangDetectException, detect
        except ImportError:
            return True
        DetectorFactory.seed = 0
        try:
            return detect(text) == "en"
        except LangDetectException:
            return False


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


class ArgosTranslation:
    URL = "https://data.argosopentech.com/argospm/v1/translate-en_fa-1_5.argosmodel"

    def __init__(self, data_dir):
        self.data_dir = data_dir
        self.model = None
        self.package = None

    def configure(self):
        # Keep the library's model and cache data beside the bot.
        os.environ.setdefault("XDG_DATA_HOME", str(self.data_dir))
        os.environ.setdefault("XDG_CACHE_HOME", str(self.data_dir))
        os.environ.setdefault("XDG_CONFIG_HOME", str(self.data_dir))
        os.environ.setdefault("ARGOS_PACKAGES_DIR", str(self.data_dir / "packages"))

    def translate(self, lines):
        if not lines:
            return []
        self.configure()
        try:
            if self.model is None:
                from argostranslate import package
                from ctranslate2 import Translator

                self.package = next(
                    item for item in package.get_installed_packages() if item.from_code == "en" and item.to_code == "fa"
                )
                self.model = Translator(str(self.package.package_path / "model"), device="cpu", intra_threads=2)
            # Each lyric line is already a translation unit, so no sentence splitter is needed.
            unique_lines = list(dict.fromkeys(lines))
            tokenizer = self.package.tokenizer
            prefix = self.package.target_prefix
            results = self.model.translate_batch(
                [tokenizer.encode(line) for line in unique_lines],
                target_prefix=[[prefix]] * len(unique_lines) if prefix else None,
                beam_size=4, max_batch_size=512, batch_type="tokens", replace_unknowns=True, length_penalty=0.2,
            )
            translations = {
                line: tokenizer.decode(result.hypotheses[0]).removeprefix(prefix).strip()
                for line, result in zip(unique_lines, results, strict=True)
            }
        except (ImportError, OSError, RuntimeError, ValueError, StopIteration, IndexError) as exc:
            raise ServiceError(f"Argos Translate ({type(exc).__name__})") from None
        if any(not value for value in translations.values()):
            raise ServiceError("Argos Translate")
        return [translations[line] for line in lines]
