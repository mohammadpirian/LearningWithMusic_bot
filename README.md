# ربات تلگرام جست‌وجوی آهنگ و ترجمهٔ متن

اسم آهنگ یا خواننده را بفرست و یکی از نتیجه‌ها را انتخاب کن. اگر هر دو را می‌دانی، بنویس `خواننده - آهنگ` تا ربات مستقیم دنبال فایل بگردد. ربات در صورت دسترسی، فایل کامل را در تلگرام می‌فرستد. وقتی متن انگلیسی کامل در دسترس باشد، ترجمهٔ فارسی زیر هر خط انگلیسی در پاسخ به پیام آهنگ می‌آید.

می‌توانی لینک یکی از آهنگ‌های Spotify را هم از **Share → Copy link** بفرستی. اگر لینک عمومی خود فایل MP3 یا M4A را داری، آن را در چت بفرست تا تلگرام فایل را دریافت کند.

## راه‌اندازی در ویندوز

به Python 3.10 یا جدیدتر نیاز داری. برای ترجمهٔ آفلاین، محیط پایتون پروژه و مدل فارسی را طبق بخش زیر آماده کن.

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
| `LRCLIB_ENABLED` | پیش‌فرض `true`. متن انگلیسی از LRCLIB بدون کلید درخواست می‌شود. `LRCLIB_CONTACT` اختیاری است و در حالت پیش‌فرض آدرس عمومی خود ربات فرستاده می‌شود. |
| `JAMENDO_CLIENT_ID` | اختیاری. برای اضافه کردن Jamendo به منابع دانلود، از [درگاه توسعه‌دهندگان Jamendo](https://devportal.jamendo.com/) شناسهٔ برنامه بگیر. |
| `MUSIXMATCH_API_KEY` | اختیاری. با کلید دارای دسترسی به متن کامل، ربات Musixmatch را پیش از LRCLIB بررسی می‌کند. |
| `GOOGLE_TRANSLATE_API_KEY` | اختیاری. با تنظیم این کلید، ترجمه با سهمیه و هزینهٔ پروژهٔ Google Cloud انجام می‌شود. پیش‌فرض Argos آفلاین است. |

کلیدها را در فایل محلی `.env` یا متغیرهای محیطی بگذار. برای اجرای دوباره، از همان فایل `.env` استفاده کن.

### ترجمهٔ آفلاین روی ویندوز

برای نصب یک‌باره، از پوشهٔ پروژه اجرا کن.

```powershell
python -m venv .venv
& '.\.venv\Scripts\python.exe' -m pip install -r requirements.txt
& '.\.venv\Scripts\python.exe' setup_translation.py
```

پس از نصب، برای اجرای معمول فقط این خط لازم است.

```powershell
& '.\.venv\Scripts\python.exe' bot.py
```

مدل انگلیسی به فارسی و کش ترجمه در `.translation` کنار ربات قرار می‌گیرند. متن آهنگ برای ترجمه به یک سرویس آنلاین فرستاده نمی‌شود، مگر اینکه خودت Google Cloud را تنظیم کرده باشی. [مدل‌های Argos](https://github.com/argosopentech/argospm-index) · [API متن LRCLIB](https://lrclib.net/docs)

### دریافت فایل و متن

- **جست‌وجو با اسم** ابتدا MusicBrainz را برای شناسایی آهنگ بررسی می‌کند. اگر نتیجه‌ای نداشته باشد، ربات در Internet Archive هم با اسم آهنگ یا خواننده جست‌وجو می‌کند.
- **لینک Spotify** برای شناسایی آهنگ استفاده می‌شود. اگر MusicBrainz پیوندی برای همان ضبط نداشته باشد، ربات عنوان و خواننده را از اطلاعات عمومی همان آهنگ در Spotify می‌خواند. [نمایش Spotify](https://developer.spotify.com/personal/documentation/embeds) · [جست‌وجوی پیوند در MusicBrainz](https://musicbrainz.org/doc/MusicBrainz_API#url_.28by_text.29)
- **فایل کامل** در Jamendo در صورت تنظیم شناسه و سپس در Internet Archive بررسی می‌شود. ربات تطبیق نام آهنگ و خواننده و اجازهٔ دانلود یا مجوز ثبت‌شده را بررسی می‌کند. Internet Archive به کلید نیاز ندارد. اگر فایل پیدا نشود، دکمهٔ **جست‌وجوی دانلود در گوگل** را می‌گیری. [مستندات Jamendo](https://developer.jamendo.com/v3.0/tracks) · [جست‌وجوی Internet Archive](https://archive.org/advancedsearch.php)
- **لینک مستقیم فایل** باید به فایل عمومی MP3 یا M4A برسد. تلگرام فایل را از همان URL دریافت می‌کند و سقف این روش ۲۰ مگابایت است. [راهنمای ارسال فایل در تلگرام](https://core.telegram.org/bots/api#sending-files)
- **فایل دلخواه** را مستقیم بفرست یا فوروارد کن. ربات عنوان و خواننده را از مشخصات پیام یا نام فایل با الگوی `Artist - Title` می‌خواند. اگر فایل مشخصات ندارد، در پاسخ به خود فایل بنویس `/lyrics Artist - Title`.
- **متن دلخواه** را می‌توانی بعد از `/translate` در همان پیام بفرستی. برای نمایش ترجمه زیر یک فایل مشخص، پیام را در پاسخ به همان فایل ارسال کن.

## آزمون محلی

```powershell
python -B -m unittest -v
```

آزمون‌ها از پاسخ‌های شبیه‌سازی‌شده استفاده می‌کنند و به کلید سرویس‌ها نیاز ندارند.
