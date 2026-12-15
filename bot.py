import json
import logging
import os
import secrets
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlencode

from services import (
    ArgosTranslation, GoogleTranslation, InternetArchive, Jamendo, LRCLib, MusicBrainz, Musixmatch,
    ServiceError, Spotify, Track, direct_audio_link, request_json, spotify_track_link,
)


LOG = logging.getLogger("telbot")
MEDIA_EXTENSIONS = {".mp3", ".m4a", ".flac", ".ogg", ".opus", ".wav", ".aac"}


def load_config(path):
    settings = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8-sig").splitlines():
            if line.strip() and not line.lstrip().startswith("#"):
                name, separator, value = line.partition("=")
                if not separator:
                    raise ValueError(f"خط نامعتبر در {path.name}")
                value = value.strip()
                if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
                    value = value[1:-1]
                settings[name.strip()] = value
    return settings | os.environ


class Telegram:
    def __init__(self, token):
        self.url = f"https://api.telegram.org/bot{token}/"

    def call(self, method, *, request_timeout=15, **fields):
        data = request_json("Telegram", self.url + method, payload=fields, timeout=request_timeout)
        if not data.get("ok"):
            raise ServiceError("Telegram", data.get("error_code"))
        return data["result"]

    def text(self, chat_id, text, *, reply_to=None, keyboard=None):
        fields = {"chat_id": chat_id, "text": text, "link_preview_options": {"is_disabled": True}}
        if reply_to is not None:
            fields["reply_parameters"] = {"message_id": reply_to, "allow_sending_without_reply": True}
        if keyboard:
            fields["reply_markup"] = {"inline_keyboard": keyboard}
        return self.call("sendMessage", **fields)

    def audio(self, chat_id, track, data, caption, keyboard, *, reply_to=None):
        fields = {
            "chat_id": chat_id, "title": track.title[:160], "performer": track.artist[:160],
            "caption": caption, "reply_markup": json.dumps({"inline_keyboard": keyboard}, ensure_ascii=False),
        }
        if reply_to is not None:
            fields["reply_parameters"] = json.dumps({"message_id": reply_to, "allow_sending_without_reply": True})
        boundary = secrets.token_hex(24)
        parts = [
            f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'.encode()
            for name, value in fields.items()
        ]
        parts.extend([
            f'--{boundary}\r\nContent-Disposition: form-data; name="audio"; filename="track.mp3"\r\n'
            'Content-Type: audio/mpeg\r\n\r\n'.encode(),
            data,
            f"\r\n--{boundary}--\r\n".encode(),
        ])
        result = request_json(
            "Telegram", self.url + "sendAudio", payload=b"".join(parts), timeout=90,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        )
        if not result.get("ok"):
            raise ServiceError("Telegram", result.get("error_code"))
        return result["result"]


def audio_from_message(message):
    if audio := message.get("audio"):
        return "audio", audio
    document = message.get("document") or {}
    extension = Path(document.get("file_name", "")).suffix.lower()
    if document.get("file_id") and (extension in MEDIA_EXTENSIONS or document.get("mime_type", "").startswith("audio/")):
        return "document", document
    return None


def track_from_audio(metadata):
    artist = (metadata.get("performer") or "").strip()
    title = (metadata.get("title") or "").strip()
    if not (artist and title):
        artist, _, title = Path(metadata.get("file_name") or "").stem.partition(" - ")
    if artist.strip() and title.strip():
        return Track(title.strip(), artist.strip(), metadata.get("duration"))
    return None


def google_search_button(query):
    return {
        "text": "جست‌وجوی دانلود در گوگل",
        "url": "https://www.google.com/search?" + urlencode({"q": f"{query} official download"}),
    }


def lyric_messages(original, translated, credit=""):
    limit = 3800
    pairs = iter(translated) if translated is not None else None
    blocks = []
    for line in original.splitlines():
        if not line.strip():
            if blocks and blocks[-1]:
                blocks.append("")
            continue
        text = f"\u2066{line.strip()}\u2069"
        if pairs is not None:
            text += f"\n\u2067{next(pairs)}\u2069"
        blocks.append(text)
    if credit:
        blocks.extend(["", credit])
    output = []
    current = ""
    for block in blocks:
        # Reserve room for separators and count UTF-16 units conservatively.
        if len((current + "\n\n" + block).encode("utf-16-le")) // 2 <= limit:
            separator = "\n\n" if current and not current.endswith("\n") else ""
            current += separator + block
            continue
        if current.strip():
            output.append(current.strip())
        current = ""
        length = 0
        for char in block:
            units = 2 if ord(char) > 0xFFFF else 1
            if length + units > limit:
                output.append(current)
                current, length = "", 0
            current += char
            length += units
    if current.strip():
        output.append(current.strip())
    return output


@dataclass(frozen=True)
class SearchResults:
    token: str
    tracks: list[Track]


class Bot:
    def __init__(self, telegram, config, project_dir=None):
        self.api = telegram
        self.owner = int(config.get("TELEGRAM_USER_ID") or "0")
        self.catalog = MusicBrainz(config.get("MUSICBRAINZ_CONTACT", ""))
        self.jamendo = Jamendo(config.get("JAMENDO_CLIENT_ID", ""))
        self.archive = InternetArchive()
        self.musixmatch = Musixmatch(config.get("MUSIXMATCH_API_KEY", ""))
        self.lrclib = LRCLib(
            config.get("LRCLIB_CONTACT") or config.get("MUSICBRAINZ_CONTACT", ""),
            enabled=config.get("LRCLIB_ENABLED", "true").lower() in {"1", "true", "yes"},
        )
        self.translator = GoogleTranslation(config.get("GOOGLE_TRANSLATE_API_KEY", ""))
        self.local_translator = ArgosTranslation((project_dir or Path(__file__).parent) / ".translation")
        self.results = None
        self.busy = threading.Lock()

    def run(self):
        me = self.api.call("getMe")
        if not self.lrclib.contact:
            self.lrclib.contact = f"https://t.me/{me['username']}"
        LOG.info("Started @%s.", me["username"])
        if not self.owner:
            LOG.info("Send /id in your bot's private chat, set TELEGRAM_USER_ID, and restart.")
        offset = 0
        with ThreadPoolExecutor(max_workers=1) as self.worker:
            while True:
                try:
                    updates = self.api.call(
                        "getUpdates", offset=offset, allowed_updates=["message", "callback_query"],
                        timeout=25, request_timeout=35,
                    )
                except ServiceError as exc:
                    if exc.status in (401, 403, 409):
                        raise
                    LOG.warning("%s", exc)
                    time.sleep(3)
                    continue
                for update in updates:
                    offset = update["update_id"] + 1
                    try:
                        self.handle(update)
                    except ServiceError as exc:
                        LOG.warning("%s", exc)

    def submit(self, chat, action, *args):
        if not self.busy.acquire(blocking=False):
            return False
        self.worker.submit(self.run_action, chat, action, args)
        return True

    def run_action(self, chat, action, args):
        try:
            action(chat, *args)
        except ServiceError as exc:
            LOG.warning("%s", exc)
            try:
                self.api.text(chat, "ارتباط با سرویس برقرار نشد. کمی بعد دوباره امتحان کن.")
            except ServiceError as response_error:
                LOG.warning("%s", response_error)
        except Exception:
            LOG.exception("Unexpected error while processing a request")
            try:
                self.api.text(chat, "خطایی رخ داد. جزئیات در خروجی برنامه ثبت شده است.")
            except ServiceError as response_error:
                LOG.warning("%s", response_error)
        finally:
            self.busy.release()

    def handle(self, update):
        if callback := update.get("callback_query"):
            self.handle_callback(callback)
            return
        message = update.get("message", {})
        sender = message.get("from") or {}
        chat = message.get("chat", {})
        if chat.get("type") != "private" or sender.get("is_bot") or not sender.get("id"):
            return
        chat_id = chat["id"]
        text = (message.get("text") or "").strip()
        command, _, argument = text.partition(" ")
        command = command.split("@", 1)[0].split("\n", 1)[0]
        if command == "/id":
            self.api.text(chat_id, str(sender["id"]))
            return
        if sender["id"] != self.owner:
            return
        if command in ("/start", "/help"):
            self.api.text(
                chat_id, "اسم آهنگ یا خواننده، لینک آهنگ Spotify یا لینک عمومی MP3 یا M4A را بفرست.\n"
                "اگر اسم هر دو را داری، بنویس: خواننده - آهنگ\n"
                "می‌توانی فایل صوتی را هم بفرستی تا متن و ترجمه زیر آن بیاید.\n"
                "اگر فایل مشخصات ندارد، در پاسخ به آن بنویس: /lyrics خواننده - آهنگ\n"
                "برای ترجمهٔ متن انگلیسی خودت، /translate را پیش از متن بنویس.",
            )
            return
        if command == "/translate":
            original = text[len(text.split(maxsplit=1)[0]):].strip()
            if not original:
                self.api.text(chat_id, "بعد از /translate متن انگلیسی را بفرست.")
                return
            anchor = (message.get("reply_to_message") or message)["message_id"]
            accepted = self.submit(chat_id, self.publish_lyrics, anchor, original)
        elif command == "/lyrics":
            parent = message.get("reply_to_message") or {}
            artist, separator, title = argument.partition(" - ")
            if not audio_from_message(parent) or not separator or not artist.strip() or not title.strip():
                self.api.text(chat_id, "در پاسخ به فایل صوتی بنویس: /lyrics خواننده - آهنگ")
                return
            accepted = self.submit(chat_id, self.find_lyrics, parent["message_id"], Track(title.strip(), artist.strip()))
        elif attachment := audio_from_message(message):
            accepted = self.submit(chat_id, self.handle_audio, message["message_id"], attachment[1])
        elif text and not text.startswith("/"):
            try:
                link = spotify_track_link(text)
            except ValueError:
                self.api.text(
                    chat_id, "در Spotify لینک یک آهنگ را با Share → Copy link بگیر و بفرست.",
                    reply_to=message["message_id"],
                )
                return
            try:
                audio_link = None if link else direct_audio_link(text)
            except ValueError:
                self.api.text(
                    chat_id, "یک لینک آهنگ Spotify، لینک مستقیم MP3 یا M4A، یا اسم آهنگ و خواننده را بفرست.",
                    reply_to=message["message_id"],
                )
                return
            if link:
                accepted = self.submit(chat_id, self.deliver_spotify, link, message["message_id"])
            elif audio_link:
                accepted = self.submit(chat_id, self.deliver_direct_audio, audio_link, message["message_id"])
            elif len(text) > 160:
                self.api.text(chat_id, "اسم آهنگ یا خواننده را حداکثر در ۱۶۰ نویسه بفرست.")
                return
            else:
                accepted = self.submit(chat_id, self.search, text, message["message_id"])
        else:
            return
        if not accepted:
            self.api.text(chat_id, "درخواست قبلی هنوز در حال انجام است.")

    def handle_callback(self, callback):
        if callback.get("from", {}).get("id") != self.owner:
            return
        message = callback.get("message", {})
        data = callback.get("data") or ""
        prefix, _, index = data.partition(":")
        results = self.results
        alert = "دوباره اسم آهنگ یا خواننده را جست‌وجو کن."
        if (
            results and prefix == results.token and index.isascii() and index.isdecimal()
            and len(index) == 1 and int(index) < len(results.tracks)
            and message.get("chat", {}).get("id") == self.owner
        ):
            accepted = self.submit(message["chat"]["id"], self.deliver, results.tracks[int(index)])
            alert = "در حال پیدا کردن فایل و متن آهنگ…" if accepted else "درخواست قبلی هنوز در حال انجام است."
        self.api.call("answerCallbackQuery", callback_query_id=callback["id"], text=alert)

    def search(self, chat, query, anchor):
        self.results = None
        artist, _, title = query.partition(" - ")
        if artist.strip() and title.strip():
            self.deliver(chat, Track(title.strip(), artist.strip()), reply_to=anchor)
            return
        tracks = []
        for catalog in (self.catalog, self.archive):
            try:
                tracks = catalog.search(query)
            except ServiceError as exc:
                LOG.warning("%s", exc)
            if tracks:
                break
        if not tracks:
            self.api.text(
                chat, "آهنگی با این نام پیدا نشد. اگر اسم هر دو را داری، بنویس: خواننده - آهنگ",
                keyboard=[[google_search_button(query)]], reply_to=anchor,
            )
            return
        results = SearchResults(secrets.token_hex(6), tracks)
        keyboard = []
        for index, track in enumerate(tracks):
            label = f"{track.label} ({track.edition})" if track.edition else track.label
            keyboard.append([{"text": label[:80], "callback_data": f"{results.token}:{index}"}])
        self.results = results
        self.api.text(chat, "یکی از آهنگ‌ها را انتخاب کن.", keyboard=keyboard, reply_to=anchor)

    def deliver_spotify(self, chat, link, anchor):
        try:
            url = Spotify.expand(link)
        except ServiceError as exc:
            LOG.warning("%s", exc)
            self.api.text(chat, "این لینک باز نشد. لینک مستقیم همان آهنگ را بفرست.", reply_to=anchor)
            return
        track = None
        try:
            track = self.catalog.recording_for_url(url)
        except ServiceError as exc:
            LOG.warning("%s", exc)
        if not track:
            try:
                title = Spotify.title(url)
            except ServiceError as exc:
                LOG.warning("%s", exc)
            else:
                if title:
                    artist = ""
                    try:
                        artist = Spotify.artist(url)
                    except ServiceError as exc:
                        LOG.warning("%s", exc)
                    track = Track(title, artist)
        self.deliver(chat, track, spotify_url=url, reply_to=anchor)

    def deliver_direct_audio(self, chat, url, anchor):
        try:
            message = self.api.call(
                "sendAudio", chat_id=chat, audio=url, request_timeout=35,
                reply_parameters={"message_id": anchor, "allow_sending_without_reply": True},
            )
        except ServiceError as exc:
            LOG.warning("%s", exc)
            self.api.text(
                chat, "تلگرام نتوانست فایل این لینک را دریافت کند. می‌توانی خود فایل را بفرستی.",
                reply_to=anchor,
            )
            return
        self.handle_audio(chat, message["message_id"], message.get("audio") or {})

    def deliver(self, chat, track, *, spotify_url=None, reply_to=None):
        keyboard = [[{
            "text": "باز کردن آهنگ در Spotify" if spotify_url else "جست‌وجوی آهنگ در Spotify",
            "url": spotify_url or track.spotify_url,
        }]]
        artist_known = bool(track and track.artist)
        message = self.send_track(chat, track, keyboard, reply_to=reply_to) if artist_known else None
        if not message:
            label = f"{track.label}\n\n" if track else ""
            status = "فایل کامل دریافت نشد."
            if track:
                query = f'"{track.title}"'
                if artist_known:
                    query += f' "{track.artist}"'
                keyboard.append([google_search_button(query)])
            if not artist_known:
                status += "\nاسم خواننده و آهنگ را به شکل «خواننده - آهنگ» بفرست."
            message = self.api.text(
                chat, f"{label}{status} اگر فایل را داری، همین‌جا بفرست.", keyboard=keyboard, reply_to=reply_to,
            )
            if not (artist_known and (self.lrclib.enabled or self.musixmatch.key)):
                return
        self.find_lyrics(chat, message["message_id"], track)

    def send_track(self, chat, track, keyboard, *, reply_to=None):
        for provider in (self.jamendo, self.archive):
            try:
                match = provider.match(track)
                if not match:
                    continue
                data = provider.download(match)
            except ServiceError as exc:
                LOG.warning("%s", exc)
                continue
            source = [{"text": f"صفحهٔ آهنگ در {provider.NAME}", "url": match.page}]
            license_line = f"\n{match.license_url}" if match.license_url else ""
            return self.api.audio(
                chat, track, data, f"{track.label[:700]}\nمنبع: {provider.NAME}{license_line}",
                [*keyboard, source], reply_to=reply_to,
            )
        return None

    def handle_audio(self, chat, anchor, metadata):
        track = track_from_audio(metadata)
        if not track:
            self.api.text(
                chat, "اسم آهنگ و خواننده در فایل پیدا نشد. در پاسخ به فایل بنویس: /lyrics خواننده - آهنگ",
                reply_to=anchor,
            )
            return
        self.find_lyrics(chat, anchor, track)

    def find_lyrics(self, chat, anchor, track):
        failed = False
        for provider in (self.musixmatch, self.lrclib):
            try:
                lyrics = provider.lyrics(track)
            except ServiceError as exc:
                LOG.warning("%s", exc)
                failed = True
                continue
            if lyrics:
                self.publish_lyrics(chat, anchor, lyrics.text, lyrics.credit)
                return
        if failed:
            self.api.text(chat, "سرویس متن آهنگ پاسخ نداد. می‌توانی بعداً دوباره امتحان کنی.", reply_to=anchor)
            return
        self.api.text(
            chat, "متن کامل انگلیسی در دسترس نبود. اگر متن را داری، در پاسخ به همین فایل یا پیام "
            "با /translate بفرست.", reply_to=anchor,
        )

    def publish_lyrics(self, chat, anchor, original, credit=""):
        lines = [line.strip() for line in original.splitlines() if line.strip()]
        translated = None
        try:
            if self.translator.key:
                translated = self.translator.translate(lines)
            else:
                translated = self.local_translator.translate(lines)
        except ServiceError as exc:
            LOG.warning("%s", exc)
            self.api.text(chat, "ترجمهٔ فارسی فعلاً در دسترس نیست. متن انگلیسی را می‌فرستم.", reply_to=anchor)
        for part in lyric_messages(original, translated, credit):
            self.api.text(chat, part, reply_to=anchor)


def main():
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    try:
        config = load_config(Path(__file__).with_name(".env"))
        token = config.get("TELEGRAM_BOT_TOKEN", "").strip()
        if not token:
            raise ValueError("TELEGRAM_BOT_TOKEN را در فایل .env تنظیم کن.")
        Bot(Telegram(token), config, Path(__file__).parent).run()
    except KeyboardInterrupt:
        return 0
    except (ValueError, ServiceError) as exc:
        LOG.error("%s", exc)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
