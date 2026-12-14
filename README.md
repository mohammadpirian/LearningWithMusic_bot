# ربات تلگرام جست‌وجوی آهنگ و ترجمهٔ متن

اسم آهنگ یا خواننده را بفرست و یکی از نتیجه‌های MusicBrainz را انتخاب کن. ربات برای آهنگ انتخاب‌شده لینک جست‌وجو در Spotify می‌گذارد و اگر فایل کامل را از منابع تنظیم‌شده پیدا کند، آن را در تلگرام می‌فرستد. وقتی متن انگلیسی کامل در دسترس باشد، ترجمهٔ فارسی زیر هر خط انگلیسی در پاسخ به پیام آهنگ می‌آید.

برای دریافت مستقیم یک آهنگ، در برنامهٔ Spotify روی **Share** و بعد **Copy link** بزن و لینک همان آهنگ را در چت ربات بفرست. ربات لینک را مستقیماً بررسی می‌کند و در صورت دسترسی، فایل و متن را در همان گفتگو می‌فرستد. اگر فایل در دسترس باشد ولی مشخصات خواننده در لینک یا فایل پیدا نشود، می‌توانی در پاسخ به فایل فرمان `/lyrics Artist - Title` را بفرستی.

## راه‌اندازی در ویندوز

به Python 3.10 یا جدیدتر نیاز داری. برنامه با کتابخانهٔ استاندارد پایتون اجرا می‌شود.

1. در تلگرام با [@BotFather](https://t.me/BotFather) یک ربات بساز.
2. در PowerShell این دستورها را بزن و توکن را داخل فایل `.env` بگذار.

   ```powershell
   Set-Location -LiteralPath 'D:\_Traning\TelBot'
   Copy-Item -LiteralPath '.env.example' -Destination '.env'
   notepad .env
   python bot.py
   ```

3. چت خصوصی رباتت را باز کن و `/id` بفرست. شماره‌ای را که برمی‌گرداند در `TELEGRAM_USER_ID` وارد کن. برنامه را با Ctrl+C ببند و دوباره با `python bot.py` اجرا کن. فرمان‌های جست‌وجو و ترجمه فقط برای این شناسه فعال‌اند.

اگر دستور `python` روی این ویندوز اجرا نشد، می‌توانی از پایتون همراه Codex استفاده کنی.

```powershell
$telbotPython = Join-Path $env:USERPROFILE '.cache\codex-runtimes\codex-primary-runtime\dependencies\python\python.exe'
& $telbotPython bot.py
```

### تنظیم سرویس‌ها

| تنظیم | کاربرد |
| --- | --- |
| `MUSICBRAINZ_CONTACT` | اختیاری. ایمیل یا آدرس تماس برای شناسهٔ برنامه در درخواست‌های MusicBrainz. جست‌وجو به کلید نیاز ندارد. |
| `DEEZLOAD_ENABLED` | پیش‌فرض `true`. حالت Bot-to-Bot را در تنظیمات رباتت در BotFather فعال کن. |
| `JAMENDO_CLIENT_ID` | برای دانلود MP3 از [درگاه توسعه‌دهندگان Jamendo](https://devportal.jamendo.com/) شناسهٔ برنامه بگیر. |
| `MUSIXMATCH_API_KEY` | برای جست‌وجوی خودکار متن، دسترسی [Musixmatch Lyrics API](https://www.postman.com/musixmatch-dev/musixmatch-apis/collection/pqm8o6w/lyrics-api) لازم است. نوع دسترسی باید اجازهٔ دریافت متن کامل، نمایش آن در تلگرام و ترجمه را بدهد. |
| `GOOGLE_TRANSLATE_API_KEY` | [Cloud Translation Basic](https://docs.cloud.google.com/translate/docs/authentication#api-keys) را در پروژهٔ Google Cloud فعال کن و یک کلید محدودشده به همان API بساز. ترجمه با سهمیه و هزینهٔ پروژهٔ Google Cloud انجام می‌شود. |

کلیدها را فقط در فایل محلی `.env` یا متغیرهای محیطی بگذار. اگر یک کلید خالی باشد، قابلیت متناظر در دسترس نخواهد بود. برای اجرای دوباره، از همان فایل `.env` استفاده کن.

### دریافت فایل و متن

- **DeezLoad** به حالت Bot-to-Bot در هر دو ربات وابسته است. اگر ربات مقصد رد کند، پاسخ را با دکمهٔ انتخاب برگرداند یا فایل مرتبط با درخواست را در مهلت مقرر نفرستد، برنامه Jamendo را بررسی می‌کند. مسیر DeezLoad به پاسخ مستقیم صوتی نیاز دارد. [راهنمای Telegram](https://core.telegram.org/bots/features#bot-to-bot-communication)
- **لینک Spotify** برای شناسایی آهنگ و درخواست از DeezLoad استفاده می‌شود. در مسیر جایگزین، اگر MusicBrainz پیوندی برای همان ضبط داشته باشد، ربات نام آهنگ و خواننده را برای Jamendo و Musixmatch به کار می‌برد. [شناسه‌های Spotify](https://developer.spotify.com/business/documentation/web-api/concepts/spotify-uris-ids) · [جست‌وجوی پیوند در MusicBrainz](https://musicbrainz.org/doc/MusicBrainz_API#url_.28by_text.29)
- **Jamendo** فایل را وقتی می‌فرستد که نام آهنگ و خواننده تطبیق داشته باشد و دانلود همان نسخه فعال باشد. بعضی آهنگ‌ها در کاتالوگ Jamendo موجود نیستند. [مستندات Jamendo](https://developer.jamendo.com/v3.0/tracks)
- **فایل دلخواه** را مستقیم بفرست یا فوروارد کن. ربات عنوان و خواننده را از مشخصات پیام یا نام فایل با الگوی `Artist - Title` می‌خواند. اگر فایل مشخصات ندارد، در پاسخ به خود فایل بنویس `/lyrics Artist - Title`.
- **متن دلخواه** را می‌توانی بعد از `/translate` در همان پیام بفرستی. برای نمایش ترجمه زیر یک فایل مشخص، پیام را در پاسخ به همان فایل ارسال کن.

## آزمون محلی

```powershell
python -B -m unittest -v
```

آزمون‌ها از پاسخ‌های شبیه‌سازی‌شده استفاده می‌کنند و به کلید سرویس‌ها نیاز ندارند.
