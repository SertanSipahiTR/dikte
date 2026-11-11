"""Tiny translation helper.

Source strings are English; Turkish translations live in the TR table below.
No gettext, no .mo files; the string table is small enough to keep in code.
"""

import os
import sys

_lang = "en"


def _system_language_windows():
    """'tr-TR', or "" when Windows will not say.

    Windows sets none of the variables below, so without asking it directly
    every machine looks like one with no locale at all.
    """
    import ctypes

    size = 85  # LOCALE_NAME_MAX_LENGTH
    name = ctypes.create_unicode_buffer(size)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    if kernel32.GetUserDefaultLocaleName(name, size):
        return name.value
    return ""


def _system_language():
    """What this platform says the user's language is, outside the variables."""
    return _system_language_windows() if sys.platform == "win32" else ""


def resolve(code):
    """'auto' -> language guessed from the locale."""
    if code in ("tr", "en"):
        return code
    # The variables first wherever they are set, so that running Dikte under
    # a different language stays a matter of setting one.
    locale = (os.environ.get("LC_ALL") or os.environ.get("LC_MESSAGES")
              or os.environ.get("LANG") or _system_language())
    return "tr" if locale.lower().startswith("tr") else "en"


def set_language(code):
    global _lang
    _lang = resolve(code)


def language():
    return _lang


def t(text, /, **kwargs):
    # The string is positional-only so that every name is free to be a
    # placeholder: t("Discarded: {text}", text=…) would otherwise be two values
    # for one argument, and fail at the moment the message is shown.
    out = TR.get(text, text) if _lang == "tr" else text
    return out.format(**kwargs) if kwargs else out


# Turkish suffixes follow the vowels of the word they attach to, so "Claude'a"
# but "Codex'e". A name dropped into a sentence through t() cannot be inflected
# by the sentence, so it arrives already inflected. English takes the name as it
# is and puts the preposition in the sentence, where it belongs.
_TR_CASES = {
    "dative": {"Claude": "Claude'a", "Codex": "Codex'e", "OpenRouter": "OpenRouter'a",
               "Antigravity": "Antigravity'ye"},
    "accusative": {"Claude": "Claude'u", "Codex": "Codex'i",
                   "OpenRouter": "OpenRouter'ı", "Antigravity": "Antigravity'yi"},
}


def name(text, /, case=""):
    if _lang != "tr" or not case:
        return text
    return _TR_CASES.get(case, {}).get(text, text)


TR = {
    # --- tray ---------------------------------------------------------
    "Start recording": "Kaydı başlat",
    "Stop and transcribe": "Kaydı bitir ve yaz",
    "Working…": "İşleniyor…",
    "Discard the recording": "Kaydı iptal et",
    "Pause the recording": "Kaydı duraklat",
    "Unload the models": "Modelleri bellekten çıkar",
    "Unload the model": "Modeli bellekten çıkar",
    "No model loaded": "Yüklü model yok",
    "A model is loading or answering right now. Try again in a moment.":
        "Bir model şu an yükleniyor ya da cevap veriyor. Birazdan yeniden dene.",
    "Models on this machine": "Bu makinedeki modeller",
    "Unload a model that is sitting unused": "Kullanılmayan modeli bellekten çıkar",
    "A loaded model holds its memory whether anything is using it or not: over "
    "a gigabyte for whisper, several for an LLM. Unloading gives that back to "
    "the rest of the desktop, and the next dictation loads it again at the cost "
    "of the seconds that takes.":
        "Yüklü bir model kullanılsın kullanılmasın belleğini tutar: whisper için "
        "bir gigabayttan fazla, bir LLM için birkaç. Çıkarmak bunu masaüstünün "
        "geri kalanına verir; sonraki dikte modeli yeniden yükler, birkaç saniyeye.",
    "After": "Şu kadar sonra",
    " minute": " dakika",
    " minutes": " dakika",
    "Resume the recording": "Kayda devam et",
    "Dikte: paused": "Dikte: duraklatıldı",
    "Settings…": "Ayarlar…",
    "Home window": "Ana pencere",
    "Restart": "Yeniden başlat",
    "Quit": "Çık",
    "Dikte: ready": "Dikte: hazır",
    "Dikte: recording": "Dikte: kaydediyor",
    "Dikte: working": "Dikte: işleniyor",

    # --- overlay / pipeline -------------------------------------------
    "Transcribing…": "Yazıya çevriliyor…",
    "Cleaning up…": "Temizleniyor…",
    "Pasting…": "Yapıştırılıyor…",
    "Pasted": "Yapıştırıldı",
    "Copied": "Panoya kopyalandı",
    "{action}: {preview}": "{action}: {preview}",
    "Cleanup skipped: {error}": "Temizleme atlandı: {error}",
    "Pasted raw, cleanup failed: {error}": "Ham metin yapıştırıldı, temizleme başarısız: {error}",
    "Dikte: cleanup failed": "Dikte: temizleme başarısız",
    "Dikte: kept as it was heard": "Dikte: duyulduğu gibi bırakıldı",
    "ElevenLabs this month: {used}": "ElevenLabs bu ay: {used}",
    "ElevenLabs this month: {used} of {cap}": "ElevenLabs bu ay: {used} / {cap}",
    " (no custom server set up, so meetings stay on ElevenLabs)":
        " (özel sunucu kurulu değil, toplantılar ElevenLabs'te kalıyor)",
    " min a month": " dk / ay",
    "No cap": "Sınır yok",
    "ElevenLabs cap": "ElevenLabs sınırı",
    "Past this many minutes of ElevenLabs audio in a calendar month, as counted "
    "on this machine, meetings and audio files go to the custom server, when one "
    "is set up. Dictation is never held to it. The count starts again on the "
    "first of the month.":
        "Bir takvim ayında, bu makinede sayılan ElevenLabs sesi bu dakikayı "
        "geçince toplantılar ve ses dosyaları, kuruluysa kendi sunucuna gider. "
        "Dikte hiçbir zaman buna tabi değildir. Sayım ayın birinde baştan başlar.",
    "This month's ElevenLabs cap is reached, so this goes to the custom server "
    "instead.":
        "Bu ayın ElevenLabs sınırına ulaşıldı; bu, onun yerine kendi sunucuna gidiyor.",
    "Draft a mail": "Mail taslağı",
    "The summary, the decisions and the actions as a new mail in Outlook, to "
    "the people invited. It is only opened, never sent.":
        "Özet, kararlar ve aksiyonlar, davet edilenlere yeni bir Outlook maili "
        "olarak. Yalnızca açılır, asla gönderilmez.",
    "No minutes have been written for it yet.": "Bunun tutanağı henüz yazılmadı.",
    "The minutes file is missing: {path}": "Tutanak dosyası bulunamadı: {path}",
    "Opening a draft in Outlook…": "Outlook'ta taslak açılıyor…",
    "A draft is open in Outlook.": "Taslak Outlook'ta açık.",
    "A mail draft needs the classic Outlook on Windows.":
        "Mail taslağı için Windows'ta klasik Outlook gerekir.",
    "Outlook is not running. Open it and try again.":
        "Outlook açık değil. Açıp yeniden dene.",
    "Outlook did not make the draft: {error}": "Outlook taslağı oluşturamadı: {error}",
    "Outlook opened the draft but could not put the minutes in it: {error}":
        "Outlook taslağı açtı ama tutanağı içine koyamadı: {error}",
    "{service} rejected the API key (HTTP {code}). Open Settings and check it.":
        "{service} API anahtarını reddetti (HTTP {code}). Ayarlar'ı açıp kontrol et.",
    "{service} turned the Cloudflare Access token away (HTTP 401): it has "
    "expired or is wrong. Open Settings and check it.":
        "{service} için Cloudflare Access token'ı reddedildi (HTTP 401): süresi "
        "dolmuş ya da yanlış. Ayarlar'ı açıp kontrol et.",
    "{service} says the account is out of credit (HTTP 402).":
        "{service} hesapta kredi kalmadığını söylüyor (HTTP 402).",
    "{service} is rate limiting you (HTTP 429). Try again in a moment.":
        "{service} hız sınırı uyguluyor (HTTP 429). Birazdan tekrar dene.",
    "The shortcut seems to be echoing, so the built-in listener is "
    "off until Dikte restarts.":
        "Kısayol yankı gibi görünüyor, bu yüzden dahili dinleyici Dikte "
        "yeniden başlayana kadar kapalı.",
    "No speech detected": "Ses algılanmadı",
    "No speech detected ({level} dB)": "Ses algılanmadı ({level} dB)",
    "Discarded a stock phrase: “{text}”": "Kalıp cümle atıldı: “{text}”",
    "The cleanup changed a figure ({figures}), so the text is kept as it was heard.":
        "Temizlik bir rakamı değiştirdi ({figures}); metin duyulduğu gibi bırakıldı.",
    "Discard stock phrases models invent for near-silent audio":
        "Sessize yakın seste modelin uydurduğu kalıp cümleleri at",
    "Whisper answers silence with things like “Thanks for watching”.":
        "Whisper sessizliğe “Altyazı M.K.” gibi şeylerle karşılık verir.",
    "Speech also has to rise {margin} dB above the recording's own noise "
    "floor, so this absolute floor rarely needs touching. Lower it if quiet "
    "speech gets dropped; raise it if noise still gets through.":
        "Konuşmanın ayrıca kaydın kendi gürültü tabanının {margin} dB üstüne "
        "çıkması gerekir; bu mutlak taban nadiren değiştirilir. Kısık konuşma "
        "eleniyorsa düşür, gürültü hâlâ geçiyorsa yükselt.",
    "Recording too short, speak for at least 0.3 s": "Ses çok kısa, en az 0,3 saniye konuş",
    "Unexpected error: {error}": "Beklenmeyen hata: {error}",

    # --- audio / paste errors -----------------------------------------
    "Could not reserve a meeting recording: {error}":
        "Toplantı kaydı için yer ayrılamadı: {error}",
    "Could not start recording: {error}": "Kayıt başlatılamadı: {error}",
    "The recording is kept: {path}": "Kayıt saklandı: {path}",
    "The recording is at {path}": "Kayıt şurada: {path}",
    "Could not keep the recording: {error}. The audio is at {path}":
        "Kayıt yerine taşınamadı: {error}. Ses şurada duruyor: {path}",
    "Could not save the recording: {error}": "Kayıt kaydedilemedi: {error}",
    "No audio recorder found. Install pulseaudio-utils or pipewire-audio.":
        "Ses kayıt aracı bulunamadı. pulseaudio-utils ya da pipewire-audio kur.",
    "No audio recorder found. Install ffmpeg.":
        "Ses kayıt aracı bulunamadı. ffmpeg kur.",
    "Audio recorder stopped before receiving sound: {error}":
        "Ses kayıt aracı veri alamadan kapandı: {error}",
    "Could not copy to clipboard: {error}": "Panoya kopyalanamadı: {error}",
    "{tool} not found. Install {packages}.":
        "{tool} bulunamadı. {packages} paketlerini kur.",
    "{tool} exited with code {code}.": "{tool} {code} koduyla çıktı.",
    "{tool} not found, cannot paste automatically.":
        "{tool} bulunamadı, otomatik yapıştırma yapılamıyor.",
    "Unknown key: {key}": "Bilinmeyen tuş: {key}",
    "Could not run {tool}: {error}": "{tool} çalıştırılamadı: {error}",
    "{tool} failed: {error}": "{tool} hatası: {error}",
    "The call to {service} failed: {error}":
        "{service} çağrısı başarısız oldu: {error}",
    "Could not send the key press: {error}": "Tuş vuruşu gönderilemedi: {error}",
    "The key press was refused (error {code}, {sent} of {total} sent). "
    "A window running as administrator does not take one from a program "
    "that is not.":
        "Tuş vuruşu reddedildi (hata {code}; {total} olayın {sent} tanesi "
        "gönderildi). Yönetici olarak çalışan bir pencere, sıradan bir "
        "programdan gelen tuş vuruşunu kabul etmez.",
    "Is ydotoold running? (systemctl --user status ydotool)":
        "ydotoold çalışıyor mu? (systemctl --user status ydotool)",

    # --- api errors ----------------------------------------------------
    "{service} API key is empty. Add it in Settings.":
        "{service} API anahtarı boş. Ayarlar'dan gir.",
    "Transcript came back empty.": "Transkript boş döndü.",
    "The cleanup model returned an empty reply.": "Temizleme modeli boş yanıt döndü.",
    "Could not connect: {reason}": "Bağlantı kurulamadı: {reason}",
    "Could not parse the response: {error}": "Yanıt çözümlenemedi: {error}",
    "no reason given": "gerekçe belirtilmedi",
    "Google returned no transcript ({reason}).":
        "Google transkript döndürmedi ({reason}).",
    "{service} returns the words without timestamps, so meetings and subtitles "
    "need one of the other providers.":
        "{service} kelimeleri zaman damgası olmadan döndürür; toplantı ve "
        "altyazı için diğer sağlayıcılardan biri gerekir.",
    "The cleanup model spent its whole reply on thinking. Set Thinking to "
    "“Off”.":
        "Temizleme modeli bütün cevabını düşünmeye harcadı. Düşünme'yi "
        "“Kapalı” yap.",
    "Local whisper": "Yerel whisper",
    "Local model": "Yerel model",
    "Key works. {count} models visible.": "Anahtar çalışıyor. {count} model görünüyor.",
    "connection works, {count} models visible":
        "bağlantı çalışıyor, {count} model görünüyor",
    "connection works, and the key may transcribe":
        "bağlantı çalışıyor ve anahtar transkript alabiliyor",

    # --- settings: tabs and general ------------------------------------
    "Dikte Settings": "Dikte Ayarları",
    "General": "Genel",
    "API and models": "API ve modeller",
    "Cleanup rules": "Temizleme kuralları",
    "Profiles": "Profiller",
    "A dictation is for one application, and some want it another way: the "
    "chat informal and in Turkish, the editor with its English terms left "
    "alone, the terminal pasting with another key. The first row whose "
    "pattern fits the focused application when the recording starts is the "
    "profile; a field left empty keeps the general setting. The pattern is "
    "the program's file name, with or without .exe, and * stands for "
    "anything: “code”, “*teams*”.":
        "Her dikte bir uygulama içindir ve bazıları başka türlü ister: sohbet "
        "samimi ve Türkçe, editör İngilizce terimlerine dokunulmadan, terminal "
        "başka bir tuşla yapıştırarak. Kayıt başladığında odaktaki uygulamaya "
        "deseni uyan ilk satır profildir; boş bırakılan alan genel ayarı "
        "korur. Desen programın dosya adıdır, .exe'li ya da .exe'siz, ve * "
        "her şeyin yerine geçer: “code”, “*teams*”.",
    "Application": "Uygulama",
    "Language": "Dil",
    "Extra cleanup rules": "Ek temizleme kuralları",
    "Add": "Ekle",
    "Remove selected": "Seçileni kaldır",
    "Switch to the application you mean and back: its name appears here.":
        "Kastettiğin uygulamaya geçip geri gel: adı burada görünür.",
    "Focused a moment ago: {name}": "Az önce odaktaydı: {name}",
    "Audio file": "Ses dosyası",
    "Shortcut": "Kısayol",
    "Shortcuts": "Kısayollar",
    "History": "Geçmiş",
    "Settings categories": "Ayar kategorileri",
    "Your dictations and assistant replies will appear here.":
        "Dikte ettiklerin ve asistan yanıtları burada görünecek.",
    "Save": "Kaydet",
    "Saved successfully.": "Başarıyla kaydedildi.",
    "Could not save the settings: {error}": "Ayarlar kaydedilemedi: {error}",
    "Provider keys": "Sağlayıcı anahtarları",
    "Show all provider keys": "Tüm sağlayıcı anahtarlarını göster",
    "Assistant and Meeting can use a different provider. Show all keys to manage theirs.":
        "Asistan ve Toplantı farklı sağlayıcılar kullanabilir. Anahtarlarını yönetmek için tümünü göster.",
    "Show advanced local options": "Gelişmiş yerel seçenekleri göster",
    "Key changed. Fetch again.": "Anahtar değişti. Yeniden getir.",
    "Key changed. Try again.": "Anahtar değişti. Yeniden dene.",
    "Unexpected error. Please try again.": "Beklenmeyen bir hata oldu. Yeniden dene.",
    "Request timed out.": "İstek zaman aşımına uğradı.",
    "HTTP {code}: Could not read the error response: {error}":
        "HTTP {code}: Hata yanıtı okunamadı: {error}",
    "Could not prepare the agent directory {path}: {error}":
        "Ajan klasörü {path} hazırlanamadı: {error}",
    "Keep audio files": "Ses kayıtlarını sakla",
    "Interface language": "Arayüz dili",
    "Automatic (system)": "Otomatik (sistem)",
    "Turkish": "Türkçe",
    "English": "İngilizce",
    "Restart Dikte for the language change to reach every window.":
        "Dil değişikliğinin her pencereye işlemesi için Dikte'yi yeniden başlat.",
    "Microphone": "Mikrofon",
    "Default microphone": "Varsayılan mikrofon",
    "Speech language": "Konuşma dili",
    "Transcribe while you speak": "Konuşurken yazıya çevir",
    "The words go to ElevenLabs as they are said, over its realtime socket, "
    "and the corner shows them as they come: when you stop, the transcript "
    "is already there and only the cleanup is left. The recording is still "
    "kept, and transcribed the usual way whenever the socket fails. Billed "
    "by the audio hour like the rest; check your plan.":
        "Sözler söylendikçe ElevenLabs'ın gerçek zamanlı soketine gider ve köşe "
        "geldikçe gösterir: durduğunda transkript hazırdır, geriye yalnız "
        "temizlik kalır. Kayıt yine tutulur ve soket ne zaman aksarsa her "
        "zamanki yoldan çevrilir. Diğerleri gibi ses saati üzerinden "
        "faturalanır; planına bak.",
    "Send your names and terms as key terms (20% more on those requests)":
        "İsim ve terimlerini anahtar terim olarak gönder (bu isteklerde %20 "
        "daha pahalı)",
    "The names and terms under Cleanup rules, and a meeting's invitees, go to "
    "ElevenLabs as words to listen for, so they come out spelled right. "
    "ElevenLabs charges 20% more for a request that carries them. Off, they "
    "still reach the cleanup model as a glossary.":
        "Temizleme kurallarındaki isim ve terimler ile toplantı davetlileri, "
        "ElevenLabs'a dikkat etmesi gereken kelimeler olarak gider; böylece "
        "doğru yazılırlar. ElevenLabs bunları taşıyan bir isteği %20 daha "
        "pahalı ücretlendirir. Kapalıyken yine temizlik modeline sözlük "
        "olarak ulaşırlar.",
    "The model was stopped while it was being loaded.":
        "Model yüklenirken durduruldu.",
    "The live transcription was not running.":
        "Canlı transkripsiyon çalışmıyordu.",
    "The live transcription could not connect: {error}":
        "Canlı transkripsiyon bağlanamadı: {error}",
    "The live transcription connection dropped.":
        "Canlı transkripsiyon bağlantısı koptu.",
    "Live transcription: {error}": "Canlı transkripsiyon: {error}",
    "This Python is too old to unpack {file} safely.":
        "Bu Python, {file} dosyasını güvenle açmak için çok eski.",
    "No microphone was found. Connect one and try again.":
        "Mikrofon bulunamadı. Bir mikrofon bağlayıp tekrar deneyin.",
    "The microphone went away mid-recording; keeping what was captured.":
        "Mikrofon kayıt ortasında kayboldu; kaydedilen kısım korunuyor.",
    "Theme": "Tema",
    "System default": "Sistem varsayılanı",
    "Classic dark": "Koyu klasik",
    "Classic light": "Açık klasik",
    "The settings window, the main window and the recording indicator are "
    "painted in it; the system look is the platform's own.":
        "Ayarlar penceresi, ana pencere ve kayıt göstergesi bu paletle "
        "boyanır; sistem görünümü platformun kendisidir.",
    "Recommended for this machine": "Bu makine için önerilen",
    "Everything this publisher offers": "Bu yayıncının sunduğu her şey",
    "{bits}-bit": "{bits}-bit",
    "English only": "Yalnız İngilizce",
    "too big for this machine": "bu makine için fazla büyük",
    "recommended": "önerilen",
    "Already on this machine": "Bu makinede hazır",
    "Chosen, but not downloaded": "Seçili ama indirilmemiş",
    "Assistant": "Ajan",
    "Assistant reply": "Ajanın yanıtı",
    "Back to dictation": "Diktasyona dön",
    "Dictation: {sound} / Cleanup: {text}":
        "Dikte: {sound} / Temizlik: {text}",
    "Editing off": "Düzenleme kapalı",
    "Install the selected assistant CLI or configure its connection in Settings.":
        "Seçili ajan CLI'sını kurun ya da bağlantısını Ayarlar'dan yapın.",
    "Latest text": "Son metin",
    "Not assigned": "Atanmadı",
    "Not used": "Kullanılmıyor",
    "Open text": "Metni aç",
    "Paused": "Duraklatıldı",
    "Ready to speak": "Konuşmaya hazır",
    "Record a command": "Komut kaydet",
    "Record your microphone and the other participants. Use headphones.":
        "Mikrofonunuzu ve diğer katılımcıları kaydeder. Kulaklık kullanın.",
    "Set up assistant": "Ajanı kur",
    "Set up transcription": "Transkripsiyonu kur",
    "Settings": "Ayarlar",
    "Stop and send command": "Durdur ve komutu gönder",
    "The assistant's reply will appear here.":
        "Ajanın yanıtı burada görünecek.",
    "The local editing model is missing. Set it up in Settings; the "
    "original transcript is kept if editing fails.":
        "Yerel düzenleme modeli eksik. Ayarlar'dan kurun; düzenleme "
        "başarısız olursa ham metin korunur.",
    "Your first transcript will appear here.":
        "İlk transkriptiniz burada görünecek.",
    "{model} (API)": "{model} (API)",
    "{model} (Local)": "{model} (Yerel)",
    "{model} ({name})": "{model} ({name})",
    "{name}\nWorking directory: {directory}\nShortcut: {shortcut}":
        "{name}\nÇalışma dizini: {directory}\nKısayol: {shortcut}",
    "{name} default model": "{name} varsayılan modeli",
    "The address {url} speaks plaintext: the API key and the audio "
    "would travel unencrypted. Set an https address in Settings.":
        "{url} adresi şifresiz konuşur: API anahtarı ve ses şifresiz "
        "gönderilir. Ayarlar'dan https bir adres girin.",
    "Live transcription needs an https address: over http the API key "
    "would travel unencrypted.":
        "Canlı transkripsiyon https bir adres gerektirir: http üzerinden "
        "API anahtarı şifresiz gönderilir.",
    "The last sentence did not settle within {seconds} seconds.":
        "Son cümle {seconds} saniye içinde kesinleşmedi.",
    "Detect automatically": "Otomatik algıla",
    "German": "Almanca",
    "French": "Fransızca",
    "Spanish": "İspanyolca",
    "Arabic": "Arapça",
    "Paste the text into the focused window": "Metni odaktaki pencereye yapıştır",
    "Paste key": "Yapıştırma tuşu",
    "Terminals usually want ctrl+shift+v. Change this if pasting does nothing.":
        "Terminaller genelde ctrl+shift+v ister. Yapıştırma çalışmıyorsa bunu değiştir.",
    "Restore the previous clipboard after pasting":
        "Yapıştırdıktan sonra eski pano içeriğini geri koy",
    "Indicator corner": "Gösterge köşesi",
    "Indicator screen": "Gösterge ekranı",
    "Where the mouse is": "Farenin olduğu ekran",
    "{name} (not connected)": "{name} (bağlı değil)",
    "bottom-left": "sol-alt",
    "bottom-right": "sağ-alt",
    "top-left": "sol-üst",
    "top-right": "sağ-üst",
    "Longest recording": "En uzun kayıt",
    " s": " sn",
    "Stop after silence": "Sessizlikten sonra durdur",
    "Counting starts only after you have spoken, so a recording that never "
    "had a word in it does not stop itself. It applies to dictation and "
    "agent prompts alike. 0 keeps the keypress in charge.":
        "Sayım yalnızca konuştuktan sonra başlar; bu yüzden içinde hiç söz "
        "geçmeyen kayıt kendi kendine durmaz. Dikteye de ajan isteklerine de "
        "aynı şekilde uygulanır. 0'da durdurma tuşu söz sahibi kalır.",
    "Off": "Kapalı",
    "Skip silent recordings (don't call the API)":
        "Sessiz kayıtları atla (API'ye gönderme)",
    "Silence threshold": "Sessizlik eşiği",
    "Keep audio files ({path})": "Ses kayıtlarını sakla ({path})",

    # --- settings: api --------------------------------------------------
    "Keys": "Anahtarlar",
    "Speech to text": "Sesi yazıya çevirme",
    "Transcript cleanup": "Transkripti temizleme",
    "API key": "API anahtarı",
    "Model": "Model",
    "Provider": "Sağlayıcı",
    "sk-… (falls back to OPENAI_API_KEY)": "sk-… (boşsa OPENAI_API_KEY kullanılır)",
    "gsk_… (falls back to GROQ_API_KEY)": "gsk_… (boşsa GROQ_API_KEY kullanılır)",
    "sk-or-… (falls back to OPENROUTER_API_KEY)": "sk-or-… (boşsa OPENROUTER_API_KEY kullanılır)",
    "AIza… (falls back to GOOGLE_API_KEY)": "AIza… (boşsa GOOGLE_API_KEY kullanılır)",
    "sk_… (falls back to ELEVENLABS_API_KEY)": "sk_… (boşsa ELEVENLABS_API_KEY kullanılır)",
    "… (falls back to ZAI_API_KEY)": "… (boşsa ZAI_API_KEY kullanılır)",
    "Test": "Test et",
    "Trying…": "Deneniyor…",
    "Runs on OpenRouter.": "OpenRouter üzerinde çalışır.",
    "OpenAI": "OpenAI",
    "Groq": "Groq",
    "OpenRouter": "OpenRouter",
    "Google AI Studio": "Google AI Studio",
    "ElevenLabs": "ElevenLabs",
    "Z.ai": "Z.ai",
    "This machine (whisper.cpp)": "Bu bilgisayar (whisper.cpp)",
    "This machine (llama.cpp)": "Bu bilgisayar (llama.cpp)",
    "The transcript is sent to OpenRouter, whatever transcribed it.":
        "Transkript, hangi sağlayıcı yazıya çevirmiş olursa olsun OpenRouter'a "
        "gönderilir.",
    "Runs on this machine, on llama.cpp. Nothing is sent anywhere.":
        "Bu bilgisayarda, llama.cpp üzerinden çalışır. Hiçbir yere bir şey "
        "gönderilmez.",
    "Found: {path}. The transcript is sent to whichever service it answers to.":
        "Bulundu: {path}. Transkript, programın yanıtladığı servise gönderilir.",
    "Connection works. {count} audio models visible.":
        "Bağlantı tamam. {count} ses modeli görünüyor.",
    "Clean the transcript with a model": "Transkripti bir modelle temizle",
    "Turn spoken words into punctuation": "Söylenen sözcükleri noktalamaya çevir",
    "Saying the word for a mark leaves the mark. A Turkish dictation "
    "hears nokta, virgül, soru işareti, ünlem, iki nokta, noktalı "
    "virgül, açık parantez, kapat parantezi, yeni satır, yeni "
    "paragraf; an English one period, comma, question mark, "
    "exclamation mark, semicolon, open and close parenthesis, new "
    "line, new paragraph. Which of the two is heard follows the "
    "Speech language setting; a language not listed hears both. The "
    "words for a dash and the English word for a colon are ordinary "
    "words in a sentence as well, so they are never swapped; nokta, "
    "period and comma are swapped anyway, which is the trade every "
    "dictation tool makes. Dictations only — meetings, files and the "
    "agent are untouched. The swap happens on this machine, before "
    "the cleanup model runs, and costs nothing. Off means the words "
    "stay words. Words of your own can be added in the config file, "
    "as spoken_punctuation_extra lines.":
        "İşaretin sözcüğünü söylemek işaretin kendisini bırakır. Türkçe "
        "dikte nokta, virgül, soru işareti, ünlem, iki nokta, noktalı "
        "virgül, açık parantez, kapat parantezi, yeni satır, yeni paragraf "
        "duyar; İngilizce dikte period, comma, question mark, exclamation "
        "mark, semicolon, open and close parenthesis, new line, new "
        "paragraph. İkisinden hangisinin duyulacağını Konuşma dili ayarı "
        "belirler; listelenmeyen bir dil ikisini de duyar. Uzun çizginin "
        "sözcükleri (tire, dash) ve İngilizce colon sözcüğü cümle içinde de "
        "sıradan sözcükler oldukları için hiçbir zaman değiştirilmez; "
        "nokta, period ve comma yine de değiştirilir — bu, her dikte "
        "aracının kabul ettiği takastır. Yalnızca diktelere uygulanır — "
        "toplantılara, dosyalara ve ajana dokunulmaz. Bu değişim temizleme "
        "modeli çalışmadan önce, bu bilgisayarda yapılır ve hiçbir şeye mal "
        "olmaz. Kapalı olduğunda sözcükler sözcük olarak kalır. Kendi "
        "sözcüklerin config dosyasına spoken_punctuation_extra satırları "
        "olarak eklenebilir.",
    "OpenRouter is the quickest and the only one that needs nothing installed. "
    "Google AI Studio cleans up on the key speech to text already uses, "
    "and Z.ai on the key a GLM coding plan opens. "
    "llama.cpp runs here, on a model downloaded below. Claude Code, Codex and "
    "Antigravity clean up on the subscription you already have, without a "
    "second key, and take a few seconds longer because each one opens a "
    "session to do it.":
        "En hızlısı OpenRouter'dır ve kurulu bir program istemeyen tek "
        "seçenektir. Google AI Studio temizliği, sesi yazıya çevirmenin "
        "hâlihazırda kullandığı anahtarla, Z.ai ise bir GLM kodlama planı "
        "anahtarıyla yapar. llama.cpp burada çalışır, "
        "aşağıda indirilen modelle. Claude Code, Codex ve Antigravity, temizliği "
        "hâlihazırda ödediğin abonelik üzerinden yapar, ikinci bir anahtar "
        "istemez; her biri bunun için bir oturum açtığından birkaç saniye daha "
        "uzun sürer.",
    "The transcript is sent to Google AI Studio, on the key speech to text "
    "already uses.":
        "Transkript, sesi yazıya çevirmenin hâlihazırda kullandığı anahtarla "
        "Google AI Studio'ya gönderilir.",
    "The transcript is sent to Z.ai, on the key a GLM coding plan opens.":
        "Transkript, bir GLM kodlama planı anahtarının açtığı kapıdan "
        "Z.ai'ye gönderilir.",
    "{binary} is not on your PATH, so cleanup would fail and the raw transcript "
    "would be pasted. Install it, or pick another one above.":
        "{binary} PATH'te değil; temizleme başarısız olur ve ham transkript "
        "yapıştırılır. Kur ya da yukarıdan başka birini seç.",
    "Thinking": "Düşünme",
    "Model's own default": "Modelin kendi varsayılanı",
    "Minimal": "En az",
    "Low": "Düşük",
    "Medium": "Orta",
    "High": "Yüksek",
    "Very high": "Çok yüksek",
    "Maximum": "En yüksek",
    "How long a thinking model may reason before it answers. Cleanup is a light "
    "job, so more thinking mostly costs time and tokens. Models that cannot "
    "think ignore this.":
        "Düşünebilen bir modelin yanıtlamadan önce ne kadar düşüneceği. Temizleme "
        "hafif bir iş, fazla düşünmenin çoğunlukla getirisi süre ve token. "
        "Düşünemeyen modeller bunu yok sayar.",
    "Fetch model list": "Model listesini çek",
    "Fetching model list…": "Model listesi çekiliyor…",
    "Fetching the model list…": "Model listesi çekiliyor…",
    "Could not fetch the list: {error}": "Liste alınamadı: {error}",
    "{count} models loaded.": "{count} model yüklendi.",
    "Key works, no spending limit set.": "Anahtar çalışıyor, harcama sınırı yok.",
    "Key works. Used {usage} of {limit}.":
        "Anahtar çalışıyor. {limit} sınırının {usage} kadarı kullanılmış.",
    "The model list is unavailable ({error}), so the key was not checked.":
        "Model listesi şimdilik erişilemiyor ({error}); anahtar denenmedi.",
    "The key endpoint is unavailable ({error}), so the key was not checked.":
        "Anahtar uç noktası şimdilik erişilemiyor ({error}); anahtar denenmedi.",

    # --- settings: the local programs and their models ------------------
    "On this machine": "Bu bilgisayarda",
    "Program": "Program",
    "Download": "İndir",
    "A Hugging Face repository of GGUF files. The list is fetched; any other "
    "one can be typed in.":
        "GGUF dosyalarını barındıran bir Hugging Face deposu. Liste çekilerek "
        "doldurulur; başka bir deponun adı da elle yazılabilir.",
    "Publisher": "Yayıncı",
    "Delete": "Sil",
    "Not installed.": "Kurulu değil.",
    "Installed on the system: {path}": "Sistemde kurulu: {path}",
    "Downloaded, version {version}.": "İndirildi, sürüm {version}.",
    "Downloading…": "İndiriliyor…",
    "Downloading: {done} of {total}{share}": "İndiriliyor: {done} / {total}{share}",
    "Download stopped.": "İndirme durduruldu.",
    "downloaded": "indirildi",
    "not downloaded": "indirilmedi",
    "Delete model": "Modeli sil",
    "Delete {name} from this machine?": "{name} bu bilgisayardan silinsin mi?",
    "Nothing downloaded yet.": "Henüz bir şey indirilmedi.",
    "Ready: {name}.": "Hazır: {name}.",
    "{name} has not been downloaded yet.": "{name} henüz indirilmedi.",
    "not connected": "bağlı değil",
    "Use the graphics card": "Ekran kartını kullan",
    "whisper.cpp reaches the card through CUDA, ROCm or Vulkan when the build "
    "it is running was made with one. A build without any of them runs on the "
    "processor whatever this says.":
        "whisper.cpp, elindeki derleme hangisiyle yapıldıysa karta CUDA, ROCm "
        "ya da Vulkan üzerinden erişir. Bunların hiçbiriyle derlenmemiş bir "
        "sürüm, bu ayar ne derse desin işlemcide çalışır.",
    "Load the model when Dikte starts": "Modeli Dikte açılırken yükle",
    "A large model takes a second or two to load. Loading it up front spends "
    "that once instead of on the first dictation, at the cost of the memory it "
    "sits in.":
        "Büyük bir model bir iki saniyede yüklenir. Önden yüklemek bu süreyi "
        "ilk dikte sırasında değil açılışta bir kez harcar; bedeli, modelin "
        "bellekte kapladığı yerdir.",
    "An LLM is slower to load than a whisper model and sits in more memory. "
    "Off means it is loaded on the first cleanup instead.":
        "Bir LLM, whisper modelinden daha yavaş yüklenir ve daha çok bellek "
        "kaplar. Kapalı olduğunda bunun yerine ilk temizlemede yüklenir.",
    "Threads": "İş parçacıkları",
    "Automatic": "Otomatik",
    "A model trained to think will think unless it is told not to, and "
    "spending 300 tokens of reasoning on a comma is 300 tokens of waiting. "
    "Off is what cleanup wants.":
        "Düşünmek için eğitilmiş bir model, söyletilmedikçe düşünür; bir "
        "virgüle harcanan 300 token'lık muhakeme, 300 token'lık beklemektir. "
        "Temizliğin istediği ayar Kapalı'dır.",

    # --- settings: prompt ------------------------------------------------
    "System instruction given to the cleanup model. This is where you decide "
    "how much it may touch your words.":
        "Temizleme modeline verilen sistem talimatı. Ne kadar müdahale edeceğini "
        "burada belirlersin.",
    "Dictation": "Dikte",
    "File": "Dosya",
    "Used instead when an audio or video file is cleaned up. It is written for "
    "subtitles: lines stay where they are, nothing is shortened, and misheard "
    "words are repaired from the context.":
        "Bir ses ya da video dosyası temizlenirken bunun yerine bu kullanılır. "
        "Altyazı için yazılmıştır: satırlar yerinde kalır, hiçbir şey kısaltılmaz, "
        "yanlış duyulan kelimeler bağlamdan düzeltilir.",
    "Reset to default": "Varsayılana döndür",
    "Names and terms you say often (optional). They go to the transcription "
    "model as a hint, and to the cleanup model as a glossary, so it can repair "
    "the ones that still come out wrong.":
        "Sık kullandığın isimler ve terimler (isteğe bağlı). Transkripsiyon "
        "modeline ipucu, temizleme modeline sözlük olarak gider; böylece yanlış "
        "çıkanları düzeltebilir.",

    # --- settings: audio file --------------------------------------------
    "Transcribe an existing audio or video file with the same models.":
        "Var olan bir ses ya da video dosyasını aynı modellerle yazıya çevir.",
    "Choose file…": "Dosya seç…",
    "No file selected": "Dosya seçilmedi",
    "Select an audio file": "Bir ses dosyası seç",
    "Audio and video files": "Ses ve video dosyaları",
    "All files": "Tüm dosyalar",
    "Add timestamps": "Zaman damgası ekle",
    "Prefixes every segment with [mm:ss]. Uses whisper-1 on whichever provider "
    "you picked, the only model that returns segment times.":
        "Her bölümün başına [dd:ss] koyar. Bölüm zamanı döndüren tek model olan "
        "whisper-1, seçtiğin sağlayıcı üzerinden kullanılır.",
    "Run the cleanup model afterwards": "Sonrasında temizleme modelinden geçir",
    "With its own rules, under Cleanup rules: written for subtitles, so the "
    "lines keep their place and nothing is shortened.":
        "Kendi kurallarıyla, Temizleme kuralları sekmesinin altında: altyazı için "
        "yazılmıştır, satırlar yerinde kalır ve hiçbir şey kısaltılmaz.",
    "Transcribe": "Yazıya çevir",
    "Stop": "Durdur",
    "Copy": "Panoya kopyala",
    "Save as .txt": "'.txt' olarak kaydet",
    "Save as .srt": "'.srt' olarak kaydet",
    "Subtitles, timed from the segments. Needs the timestamps option.":
        "Altyazı; zamanlaması bölüm damgalarından gelir. Zaman damgası seçeneği "
        "işaretliyken çalışır.",
    "No timestamped lines to turn into subtitles.":
        "Altyazıya çevrilecek zaman damgalı satır yok.",
    "Save transcript": "Transkripti kaydet",
    "Text files": "Metin dosyaları",
    "Subtitle files": "Altyazı dosyaları",
    "Converting audio…": "Ses dönüştürülüyor…",
    "Splitting into {count} chunks…": "{count} parçaya bölünüyor…",
    "{service} gives segment times only through {model}, "
    "so it is doing the hearing instead of {selected}.":
        "{service} zaman damgalarını yalnızca {model} üzerinden veriyor, "
        "bu yüzden dinlemeyi {selected} yerine {model} yapıyor.",
    "Transcribing chunk {index}/{count}…": "{index}/{count} parça yazıya çevriliyor…",
    "Done: {chars} characters.": "Bitti: {chars} karakter.",
    "Stopped.": "Durduruldu.",
    "Failed: {error}": "Başarısız: {error}",
    "ffmpeg not found. Install it to transcribe files.":
        "ffmpeg bulunamadı. Dosya çevirmek için kur.",
    "Could not read the file: {error}": "Dosya okunamadı: {error}",
    "Saved: {path}": "Kaydedildi: {path}",

    # --- settings: shortcut ------------------------------------------------
    "A different application owns this shortcut":
        "Bu kısayolu başka bir uygulama kullanıyor",
    "Install as a KDE shortcut": "KDE kısayolu olarak kur",
    "Install as a global shortcut": "Global kısayol olarak kur",
    "Install as a {desktop} shortcut": "{desktop} kısayolu olarak kur",
    "Remove": "Kaldır",
    "Registered in KDE: {shortcut}": "KDE'de kayıtlı: {shortcut}",
    "No KDE shortcut installed.": "KDE kısayolu kurulu değil.",
    "Registered in {desktop}: {shortcut}": "{desktop}'da kayıtlı: {shortcut}",
    "No global shortcut installed.": "Global kısayol kurulu değil.",
    "No global shortcut installed. The tray menu starts a meeting too.":
        "Global kısayol kurulu değil. Toplantı tepsi menüsünden de başlatılabilir.",
    "No global shortcut installed. The tray menu asks it too.":
        "Global kısayol kurulu değil. Tepsi menüsünden de soru sorulabilir.",
    "Pause and resume": "Duraklat ve devam et",
    "No global shortcut installed. The tray menu pauses it too.":
        "Global kısayol kurulu değil. Tepsi menüsü de duraklatır.",
    "Holds the recording without ending it. Nothing said while it is paused "
    "is kept, and the clock stops with it.":
        "Kaydı bitirmeden bekletir. Duraklatılmışken söylenen hiçbir şey "
        "tutulmaz, saat de onunla durur.",
    "No global shortcut installed. The tray menu discards it too.":
        "Global kısayol kurulu değil. Kayıt tepsi menüsünden de iptal edilebilir.",
    "Start and stop": "Başlat ve bitir",
    "Throws the recording away without transcribing it. Works on a dictation "
    "and on a command for the agent alike, whichever is running.":
        "Kaydı yazıya dökmeden atar. Hangisi çalışıyorsa ona işler: dikteye de, "
        "ajana verilen komuta da.",
    "Shortcut saved: {shortcut}": "Kısayol kaydedildi: {shortcut}",
    "Could not register the GNOME shortcut: {error}":
        "GNOME kısayolu kaydedilemedi: {error}",
    "Use the built-in listener (/dev/input), for when the KDE shortcut is not active yet":
        "Yerleşik dinleyici kullan (/dev/input), KDE kısayolu henüz etkin değilken",
    "The shortcuts are held by Dikte itself while it is running":
        "Kısayolları Dikte çalışırken kendisi tutar",
    "Works immediately, no session restart. The only difference: the key "
    "combination also reaches the focused application.":
        "Anında çalışır, oturum yenilemek gerekmez. Tek farkı: tuş kombinasyonu "
        "odaktaki uygulamaya da iletilir.",
    "KWin only reads shortcut settings at startup. After 'Install' the shortcut "
    "shows up under System Settings → Shortcuts, but it will not fire until you "
    "log out and back in. Until then, use the built-in listener.":
        "KWin, kısayol ayarlarını yalnızca açılışta okur. 'Kur' dedikten sonra kısayol "
        "Sistem Ayarları → Kısayollar altında görünür ama oturumu yeniden açana kadar "
        "tetiklenmez. O zamana kadar yerleşik dinleyiciyi kullanabilirsin.",
    "Shortcut conflict": "Kısayol çakışması",
    "{shortcut} is also used by:\n\n{list}\n\nInstall anyway?":
        "{shortcut} şu girdilerde de kullanılıyor:\n\n{list}\n\nYine de kurulsun mu?",
    "Shortcut saved: {shortcut}\nKWin only reads this file at startup, so it "
    "will not fire until you log out and back in. To use it right away, turn on "
    "the built-in listener.":
        "Kısayol kaydedildi: {shortcut}\nKWin bu dosyayı yalnızca açılışta okuduğu için "
        "oturumu yeniden açana kadar tetiklenmez. Hemen kullanmak istersen "
        "yerleşik dinleyiciyi aç.",
    "Could not write the desktop file: {error}": "Desktop dosyası yazılamadı: {error}",
    "Could not write kglobalshortcutsrc: {error}": "kglobalshortcutsrc yazılamadı: {error}",
    "Could not parse the shortcut: {shortcut}": "Kısayol çözümlenemedi: {shortcut}",
    "{shortcut} is not a combination Dikte can listen for here, so nothing "
    "was saved.":
        "{shortcut}, Dikte'nin burada dinleyebileceği bir kombinasyon değil; "
        "hiçbir şey kaydedilmedi.",
    "{shortcut} is already taken by another program.":
        "{shortcut} başka bir program tarafından kullanılıyor.",
    "Held by Dikte while it is running: {shortcut}":
        "Dikte çalıştığı sürece kısayol onun elinde: {shortcut}",
    "Not set.": "Ayarlanmadı.",
    "Cannot read /dev/input. Your user needs to be in the 'input' group:\n"
    "  sudo usermod -aG input $USER   (then log out and back in)":
        "/dev/input okunamıyor. Kullanıcının 'input' grubunda olması gerekir:\n"
        "  sudo usermod -aG input $USER   (sonra oturumu yeniden aç)",

    # --- settings: history --------------------------------------------------
    "Copy selected to clipboard": "Seçiliyi panoya kopyala",
    "Delete selected": "Seçiliyi sil",
    "Clear history": "Geçmişi temizle",
    "Reload": "Yenile",
    "{ts}  ({duration} s)": "{ts}  ({duration} sn)",
    "Keep at most": "En fazla",
    " entries": " kayıt",
    "no limit": "sınırsız",
    "Once the history passes this many entries, the oldest one is dropped "
    "every time a new one arrives. Set it to 0 to keep everything.":
        "Geçmiş bu sayıyı aştıktan sonra, her yeni kayıt geldiğinde en eski kayıt "
        "silinir. Hepsini tutmak için 0 yaz.",
    "Delete the {count} selected entries?": "Seçili {count} kayıt silinsin mi?",
    "Delete the whole history? This cannot be undone.":
        "Geçmişin tamamı silinsin mi? Bu geri alınamaz.",

    # --- asking Claude Code -------------------------------------------------
    "Ask {name}": "{name} sor",
    "Stop and ask {name}": "Kaydı bitir ve {name} sor",
    "Start a new conversation": "Yeni konuşma başlat",
    "Start a new conversation now": "Şimdi yeni konuşma başlat",
    "Stop {name}": "{name} durdur",
    "Stopping…": "Durduruluyor…",
    "{name} starts fresh next time.": "{name} bir sonrakine sıfırdan başlayacak.",
    "Dikte: talking to Claude": "Dikte: ajanla konuşuyor",
    "Dikte: recording for Claude": "Dikte: ajan için kaydediyor",
    "Asking {name}…": "{name} soruluyor…",
    "{name}: {preview}": "{name}: {preview}",
    "{name} answered, but: {error}": "{name} cevapladı, ama: {error}",
    "Dikte: {name} could not do all of it": "Dikte: {name} her şeyi yapamadı",
    "Running a command…": "Komut çalıştırıyor…",
    "Reading…": "Okuyor…",
    "Looking through files…": "Dosyalara bakıyor…",
    "Searching the files…": "Dosyalarda arıyor…",
    "Editing a file…": "Dosya düzenliyor…",
    "Writing a file…": "Dosya yazıyor…",
    "Searching the web…": "İnternette arıyor…",
    "Reading a web page…": "Web sayfası okuyor…",
    "Handing it to a subagent…": "Alt ajana devrediyor…",
    "Planning…": "Planlıyor…",
    "Using {name}…": "{name} kullanıyor…",
    "Thinking…": "Düşünüyor…",
    "{binary} not found. Install it, or pick another provider under "
    "Settings → Agent.":
        "{binary} bulunamadı. Kur ya da Ayarlar → Ajan sekmesinden başka bir "
        "sağlayıcı seç.",
    "Could not run {binary}: {error}": "{binary} çalıştırılamadı: {error}",
    "{service} exited with code {code}.": "{service} {code} koduyla çıktı.",
    "It did not finish within {seconds} seconds.":
        "{seconds} saniye içinde bitmedi.",
    "Claude ended with an error.": "Claude bir hatayla sonlandı.",
    "Codex ended with an error.": "Codex bir hatayla sonlandı.",
    "{service} ended with an error.": "{service} bir hatayla sonlandı.",
    "Working in the browser…": "Tarayıcıda çalışıyor…",
    "Drawing…": "Çiziyor…",
    "{service} answered with nothing.": "{service} boş cevap verdi.",
    "It was not allowed to use: {tools}": "Şunları kullanmasına izin yoktu: {tools}",
    "The model returned an empty reply.": "Model boş cevap döndürdü.",

    # --- cleanup, when a CLI does it ----------------------------------------
    "{binary} not found. Install it, or have OpenRouter clean up instead, "
    "under Settings → API and models.":
        "{binary} bulunamadı. Kur ya da Ayarlar → API ve modeller sekmesinden "
        "temizliği OpenRouter'a bırak.",
    "{service} did not finish within {seconds} seconds.":
        "{service} {seconds} saniye içinde bitmedi.",
    "{service} answered with nothing ({reason}).":
        "{service} boş cevap verdi ({reason}).",

    # --- settings: the agent ------------------------------------------------
    "Agent": "Ajan",
    "This shortcut records the same way dictation does, but the transcript is "
    "not what gets pasted. It goes to an agent as a command, and what comes "
    "back is pasted instead: the answer to a question, or a sentence saying "
    "what was done. Claude Code, Codex and Antigravity run as the session you "
    "would have opened yourself, with your skills, your connected services and "
    "your account.":
        "Bu kısayol dikte ile aynı şekilde kaydeder, ama yapıştırılan şey "
        "transkript değildir. Transkript bir ajana komut olarak gider ve yerine "
        "oradan döneni yapıştırılır: bir sorunun cevabı ya da ne yapıldığını "
        "söyleyen bir cümle. Claude Code, Codex ve Antigravity, kendi açacağın "
        "oturumun aynısı olarak çalışır: skill'lerinle, bağlı servislerinle ve "
        "kendi hesabınla.",
    "How it runs": "Nasıl çalışıyor",
    "Runs on": "Şunun üstünde çalışır",
    "More thinking is slower, and you are standing in front of the screen while "
    "it happens. Worth it for a job that has to be worked out rather than "
    "looked up.":
        "Daha çok düşünmek daha yavaştır ve bu sırada ekranın başında bekliyor "
        "olursun. Bakılıp bulunacak değil, çözülmesi gereken işler için değer.",
    "Claude Code": "Claude Code",
    "Codex": "Codex",
    "Codex's own default": "Codex'in kendi varsayılanı",
    "Antigravity": "Antigravity",
    "Antigravity's own default": "Antigravity'nin kendi varsayılanı",
    "Antigravity has neither a permission mode nor a sandbox to hand it, so "
    "what it may do without asking is whatever its own allow-rules say. The "
    "working directory still applies.":
        "Antigravity'ye verilebilecek bir izin kipi ya da sandbox yok; sormadan "
        "ne yapabileceğini kendi allow-rule'ları belirler. Çalışma dizini "
        "burada da geçerli.",
    "Sandbox": "Kum havuzu",
    "Read anything, write in the working directory":
        "Her şeyi okusun, çalışma dizinine yazsın",
    "Read only": "Yalnızca okusun",
    "No sandbox at all": "Kum havuzu hiç olmasın",
    "A plain question and a plain answer, over the OpenRouter key you already "
    "have. It runs no commands, opens no files and reaches none of your "
    "services, so it can tell you what the capital of Peru is but not what is "
    "in your calendar. Working directory and permissions above mean nothing "
    "here.":
        "Elindeki OpenRouter anahtarı üzerinden düz bir soru ve düz bir cevap. "
        "Komut çalıştırmaz, dosya açmaz, servislerinin hiçbirine erişmez; yani "
        "Peru'nun başkentini söyler ama takviminde ne olduğunu söyleyemez. "
        "Yukarıdaki çalışma dizini ve izinler burada bir şey ifade etmez.",
    "Needs no program installed, only the OpenRouter key.":
        "Kurulu bir programa değil, yalnızca OpenRouter anahtarına ihtiyaç duyar.",
    "{binary} is not on your PATH, so this cannot run yet. Install it, or pick "
    "another one above.":
        "{binary} PATH'te değil, dolayısıyla bu henüz çalışamaz. Kur ya da "
        "yukarıdan başka birini seç.",
    "The conversation": "Konuşma",
    "The answer": "Cevap",
    "Found: {path}": "Bulundu: {path}",
    "No KDE shortcut installed. The tray menu asks it too.":
        "Kurulu KDE kısayolu yok. Tepsi menüsünden de sorulabilir.",
    "A name like “sonnet” always means the newest model of that line. Opus "
    "thinks harder and answers slower, which is felt here more than anywhere "
    "else: you are standing in front of the screen.":
        "“sonnet” gibi bir ad her zaman o serinin en yenisini seçer. Opus daha "
        "çok düşünür ve daha geç cevaplar; bu da en çok burada hissedilir, "
        "çünkü ekranın başında bekliyorsun.",
    "Permissions": "İzinler",
    "Disallow tools": "Dokunmayacağı araçlar",
    "Tools Claude Code may not touch, by the names it gives them and "
    "separated by commas — “Bash, WebFetch” for example. Left empty, the "
    "agent keeps its own defaults. Codex is held by its sandbox instead, and "
    "Antigravity by its own allow-rules: this does nothing there.":
        "Claude Code'un dokunmayacağı araçlar, onların kendi adlarıyla ve "
        "virgülle ayrılmış — örneğin “Bash, WebFetch”. Boş bırakılırsa ajan "
        "kendi varsayılanlarında kalır. Codex'i tutan kum havuzu, Antigravity'yi "
        "tutan kendi allow-rule'larıdır: bu ayar orada bir şey yapmaz.",
    "Decide on its own, with the safety checks on":
        "Kendi karar versin, güvenlik denetimleri açık",
    "Allow everything": "Her şeye izin ver",
    "Only what needs no permission": "Yalnızca izin gerektirmeyenler",
    "Working directory": "Çalışma dizini",
    "Choose…": "Seç…",
    "The directory the command runs in, which decides which project's "
    "instructions and files it can see. Your own skills and services are there "
    "whichever one it is.":
        "Komutun içinde çalıştığı dizin; hangi projenin talimatlarını ve "
        "dosyalarını göreceğini bu belirler. Kendi skill'lerin ve servislerin "
        "hangi dizin olursa olsun oradadır.",
    "Give up after": "Şu süreden sonra vazgeç",
    "A command still running after this is given up on. The tray menu can stop "
    "one earlier.":
        "Bu süreden sonra hâlâ süren komuttan vazgeçilir. Tepsi menüsünden daha "
        "erken de durdurulabilir.",
    "Carry on for": "Şu kadar süre sürsün",
    "every command on its own": "her komut ayrı",
    "Commands within this long of each other are one conversation, so “and move "
    "that to Thursday” knows what “that” is. After it, the next command starts "
    "fresh.":
        "Birbirinden bu kadar süre içinde gelen komutlar tek bir konuşmadır; "
        "böylece “onu perşembeye al” dediğinde “o”nun ne olduğu bilinir. Bu "
        "sürenin ardından bir sonraki komut sıfırdan başlar.",
    "No conversation going.": "Süren bir konuşma yok.",
    "Last used {minutes} min ago.": "En son {minutes} dk önce kullanıldı.",
    "Paste it into the focused window": "Odaktaki pencereye yapıştır",
    "It is copied to the clipboard either way.": "Panoya her hâlükârda kopyalanır.",
    "Clean the transcript up before sending it": "Göndermeden önce transkripti temizle",
    "Off by default: Claude reads through “erm” and “you know” without help, "
    "and cleanup costs an API call and a second or two.":
        "Varsayılan olarak kapalı: Claude “eee” ve “hani”yi yardımsız da okur, "
        "temizlik ise bir API çağrısına ve bir iki saniyeye mal olur.",
    "Told to the agent alongside every command, on top of whatever your own "
    "configuration already says.":
        "Her komutla birlikte ajana söylenir, kendi yapılandırmanın zaten "
        "söylediklerinin üstüne eklenir.",
    "  ·  asked assistant: {question}": "  ·  asistana soruldu: {question}",

    # --- meetings: tray and pipeline ---------------------------------------
    "Record a meeting": "Toplantı kaydet",
    "End the meeting and write it up": "Toplantıyı bitir ve tutanağı çıkar",
    "Writing the meeting up…": "Tutanak çıkarılıyor…",
    "Discard the meeting": "Toplantıyı iptal et",
    "Stop the minutes": "Tutanak yazımını durdur",
    "Ending the meeting…": "Toplantı bitiriliyor…",
    "Dikte: in a meeting": "Dikte: toplantıda",
    "Dikte: in a meeting ({time})": "Dikte: toplantıda ({time})",
    "Dikte: writing the meeting up": "Dikte: tutanak çıkarıyor",
    "Meeting recorded, writing it up…": "Toplantı kaydedildi, tutanak çıkarılıyor…",
    "Meeting written up: {title}": "Tutanak hazır: {title}",
    "Acknowledge": "Anladım",
    "Reconnecting audio": "Ses aygıtlarına yeniden bağlanılıyor",
    "Recording interrupted": "Kayıt kesildi",
    "Recording gaps": "Kayıtta ses eksikleri var",
    "Writing up the saved part of the meeting…":
        "Toplantının kaydedilen bölümünün tutanağı çıkarılıyor…",
    "Dikte: recording interrupted": "Dikte: kayıt kesildi",
    "Meeting recording stopped. Audio is no longer being saved.":
        "Toplantı kaydı durdu. Artık ses kaydedilmiyor.",
    "Dikte: interrupted meeting written up":
        "Dikte: kesilen toplantının tutanağı hazır",
    "The minutes cover only the saved part of the meeting. Recording stopped "
    "early.\n\n{title}\n{path}":
        "Tutanak yalnızca toplantının kaydedilen bölümünü kapsıyor. Kayıt "
        "erken durdu.\n\n{title}\n{path}",
    "Speaker output": "Hoparlör çıkışı",
    "System audio": "Sistem sesi",
    "Audio": "Ses",
    "{channel} disconnected. Reconnecting; available audio is still being "
    "saved. ({error})":
        "{channel} bağlantısı kesildi. Yeniden bağlanılıyor; alınabilen ses "
        "kaydedilmeye devam ediyor. ({error})",
    "Recording ended while audio was reconnecting. Some audio may be missing.":
        "Ses aygıtlarına yeniden bağlanılırken kayıt sonlandırıldı. Sesin "
        "bir bölümü eksik olabilir.",
    "Recording ended with audio interruptions. Some audio may be missing.":
        "Kayıt ses kesintileriyle tamamlandı. Sesin bir bölümü eksik olabilir.",
    "Audio devices reconnected. Recording continues; the interruption is "
    "marked in the meeting.":
        "Ses aygıtlarına yeniden bağlanıldı. Kayıt devam ediyor; kesinti "
        "toplantı kaydında işaretlendi.",
    "{channel} could not reconnect: {error}":
        "{channel} yeniden bağlanamadı: {error}",
    "The microphone stopped delivering audio.": "Mikrofondan ses akışı durdu.",
    "The audio device stopped responding.": "Ses aygıtı yanıt vermeyi durdurdu.",
    "The default audio device changed.": "Varsayılan ses aygıtı değişti.",
    "The chosen audio device left or came back.":
        "Seçilen ses aygıtı ayrıldı ya da geri geldi.",
    "the device is no longer connected": "aygıt artık bağlı değil",
    "Some audio is missing. The transcript and minutes cover only the "
    "captured audio.":
        "Sesin bir bölümü eksik. Döküm ve tutanak yalnızca kaydedilen "
        "sesi kapsıyor.",
    "Teams mute state could not be read. The microphone channel includes "
    "the moments you were muted.":
        "Teams mute durumu okunamadı. Mikrofon kanalı mute olduğunuz "
        "anları da içeriyor.",
    "Recording stopped: {error}": "Kayıt durdu: {error}",
    "unknown time": "bilinmeyen zaman",
    "end of recording": "kayıt sonu",
    "{count} more recording gaps.": "{count} ses kesintisi daha var.",
    "Dikte: the meeting is written up": "Dikte: tutanak hazır",
    "Meeting failed: {error}": "Toplantı başarısız: {error}",
    "Dikte: the meeting could not be written up": "Dikte: tutanak çıkarılamadı",
    "Meeting index failed: {error}": "Toplantı dizini yazılamadı: {error}",
    "Dikte: the recording needs recovery": "Dikte: kaydın kurtarılması gerekiyor",
    "{error}\n\nThe recording is safe at {path}. Dikte will add it automatically "
    "when Settings → Minutes is opened again.":
        "{error}\n\nKayıt {path} konumunda güvende. Ayarlar → Tutanaklar yeniden "
        "açıldığında Dikte kaydı otomatik olarak ekleyecek.",
    "{error}\n\nThe recording has been kept. Settings → Minutes can try again.":
        "{error}\n\nSes kaydı duruyor. Ayarlar → Tutanaklar üzerinden yeniden "
        "denenebilir.",
    "The recording stopped on its own; the sound device may have gone away. "
    "Keeping what was captured.":
        "Kayıt kendiliğinden durdu, ses aygıtı çekilmiş olabilir. O ana kadar "
        "kaydedilen saklanıyor.",
    "ffmpeg not found. Install it to record a meeting.":
        "ffmpeg bulunamadı. Toplantı kaydı için kur.",
    "{service} returns the words without timestamps, and a meeting needs them "
    "to tell who said what. Pick another provider under Settings → API and "
    "models before recording.":
        "{service} kelimeleri zaman damgası olmadan döndürür; kimin ne "
        "söylediğini ayırt etmek için toplantının onlara ihtiyacı vardır. Kayda "
        "başlamadan önce Ayarlar → API ve modeller altından başka bir sağlayıcı "
        "seç.",
    "{service} is not ready to transcribe the meeting. Add its API key, or "
    "install and download the configured local model, under Settings → API "
    "and models before recording.":
        "{service} toplantıyı yazıya dökmeye hazır değil. Kayda başlamadan önce "
        "Ayarlar → API ve modeller bölümünden API anahtarını ekle veya "
        "yapılandırılmış yerel modeli kurup indir.",
    "Recording a meeting needs the soundcard library. Install it with: "
    "pip install soundcard":
        "Toplantı kaydı için soundcard kitaplığı gerekir. Şöyle kur: "
        "pip install soundcard",
    "Recording a meeting needs the numpy library. Install it with: "
    "pip install numpy":
        "Toplantı kaydı için numpy kitaplığı gerekir. Şöyle kur: "
        "pip install numpy",
    "The minutes are written by whoever cleans the transcript up, and "
    "{binary} is not installed. Install it, or have OpenRouter clean up "
    "instead, under Settings → API and models.":
        "Tutanakları, transkripti temizleyen yazıyor ve {binary} kurulu "
        "değil. Kur ya da Ayarlar → API ve modeller sekmesinden temizliği "
        "OpenRouter'a bırak.",
    "Writing up a meeting is done by {service}, and there is no key "
    "for it. Add one under Settings → API and models before "
    "recording.":
        "Tutanakları {service} yazıyor ve anahtarı girili değil. "
        "Kayda başlamadan önce Ayarlar → API ve modeller sekmesinden bir "
        "tane ekle.",
    "Could not work out which speaker output to record. Pick one in "
    "Settings → Meeting.":
        "Hangi ses çıkışının kaydedileceği anlaşılamadı. Ayarlar → Toplantı "
        "sekmesinden seç.",
    "The meeting microphone has delivered almost no signal for {seconds} "
    "seconds. The meeting is still being recorded, including the other side. "
    "Check mute and Settings → Meeting.":
        "Toplantı mikrofonundan {seconds} saniyedir neredeyse hiç sinyal "
        "gelmiyor. Karşı taraf dahil toplantı kaydedilmeye devam ediyor. "
        "Sessizlik ayarını ve Ayarlar → Toplantı'yı kontrol et.",
    "Nothing was recorded: {error}": "Hiçbir şey kaydedilmedi: {error}",
    "Transcribing {side}: {index}/{count}…":
        "{side} yazıya çevriliyor: {index}/{count}…",
    "Transcribing {side}…": "{side} yazıya çevriliyor…",
    "Transcribing {side} in one piece did not work ({error}); trying again in "
    "pieces…":
        "{side} tek parça halinde yazıya çevrilemedi ({error}); parça parça "
        "deneniyor…",
    "words came back for only part of it": "yalnızca bir kısmının sözleri geldi",
    "Transcribing in one piece did not work ({error}); trying again in pieces…":
        "Tek parça halinde yazıya çevrilemedi ({error}); parça parça deneniyor…",
    "you": "sen",
    "the others": "karşı taraf",
    "Cleaning up {index}/{count}…": "Temizleniyor {index}/{count}…",
    "Writing the minutes…": "Tutanak yazılıyor…",
    "Neither side of the recording had any speech in it.":
        "Kaydın iki tarafında da konuşma yok.",
    "This recording is not a two-channel meeting.":
        "Bu kayıt iki kanallı bir toplantı kaydı değil.",
    "The recording is gone: {path}": "Ses kaydı yerinde yok: {path}",
    "Meeting": "Toplantı",
    "Transcript": "Transkript",
    "{minutes} min": "{minutes} dk",
    "{hours} h {minutes} min": "{hours} sa {minutes} dk",

    # --- settings: meeting --------------------------------------------------
    "Minutes": "Tutanaklar",
    "A meeting is recorded from two devices at once: your microphone and "
    "whatever comes out of your speakers. Nothing has to guess who was "
    "speaking, because the two never share a channel.":
        "Toplantı iki aygıttan aynı anda kaydedilir: mikrofonun ve hoparlöründen "
        "çıkan ses. Kimin konuştuğunun tahmin edilmesi gerekmez, çünkü ikisi hiç "
        "aynı kanala girmez.",
    "Sound": "Ses",
    "Same as dictation": "Diktedekiyle aynı",
    "Current output": "Geçerli çıkış",
    "The other participants": "Karşı tarafın sesi",
    "Wear headphones if you can. Through speakers your microphone hears the "
    "other side as well, and although a line that lands on both channels at "
    "once is dropped again, the repair is never as clean as not needing it.":
        "Yapabiliyorsan kulaklık tak. Hoparlörde mikrofonun karşı tarafı da "
        "duyar; aynı anda iki kanala birden düşen satır ayıklanıyor ama bu "
        "onarım, hiç gerekmemesi kadar temiz olmuyor.",
    "Who is talking": "Kimler konuşuyor",
    "Me": "Ben",
    "Other side": "Karşı taraf",
    "You": "Sen",
    "The other end": "Karşı taraf",
    "Expected": "Beklenen kişiler",
    "One name per line": "Her satıra bir isim",
    "The far end reaches you as a single mixed signal: on ElevenLabs its voices "
    "are told apart and numbered, elsewhere they share one label. The names go "
    "to the transcription model so they come out spelled right, and to the "
    "minutes, which may use one for a line only when the conversation itself "
    "makes clear who was speaking.":
        "Karşı taraf sana tek bir karışım olarak gelir: ElevenLabs'te sesler "
        "ayrılıp numaralanır, diğerlerinde hepsi tek etiketi paylaşır. İsimler, "
        "doğru yazılsınlar diye transkripsiyon modeline "
        "ve tutanağa gider; tutanak bir satıra ancak konuşmanın kendisi kimin "
        "konuştuğunu açık ediyorsa isim yazar.",
    "The model the minutes run on when the cleanup runs on OpenRouter, "
    "with its key. Summarising an hour of talk is not a job for the small "
    "model that may be doing the cleaning. Anywhere else the write-up "
    "follows the cleanup's own model, under Settings → API and models.":
        "Temizleme OpenRouter'da yapıldığında tutanakların yazıldığı model, "
        "anahtarıyla birlikte. Bir saatlik konuşmayı özetlemek, temizlemeyi "
        "yapan küçük modelin işi değil. Başka bir yerde tutanak, temizliğin "
        "kendi modelini izler; seçim Ayarlar → API ve modeller altında.",
    "Unlike cleanup, this one is worth some thinking: it has to hold a whole "
    "meeting in its head and work out what was actually decided.":
        "Temizlemenin aksine burada düşünmenin karşılığı var: model bütün "
        "toplantıyı aklında tutup neyin gerçekten karara bağlandığını çıkarmak "
        "zorunda.",
    "The minutes are written by whoever cleans the transcript up, "
    "currently {provider} on {model}. The choice lives under "
    "Settings → API and models.":
        "Tutanakları, transkripti temizleyen yazar; şu anda {provider}, "
        "{model} modeliyle. Seçim Ayarlar → API ve modeller altında.",
    "Clean the transcript up first": "Önce transkripti temizle",
    "Runs the cleanup model over the transcript before the minutes are written, "
    "keeping the timestamps and the speaker labels.":
        "Tutanak yazılmadan önce transkripti temizleme modelinden geçirir; zaman "
        "damgaları ve konuşmacı etiketleri korunur.",
    "Recording": "Kayıt",
    " min": " dk",
    "Longest meeting": "En uzun toplantı",
    "Keep the recording after the minutes are written":
        "Tutanak çıktıktan sonra ses kaydını sakla",
    "A run that fails keeps its recording either way, so it can be tried again "
    "from the Minutes tab. This is about the ones that worked.":
        "Başarısız olan bir işlemin kaydı zaten saklanır, Tutanaklar sekmesinden "
        "yeniden denenebilsin diye. Buradaki ayar başarıyla bitenler için.",
    "none": "yok",
    "Type a key combination first.": "Önce bir tuş kombinasyonu yaz.",
    "No KDE shortcut installed. The tray menu starts a meeting too.":
        "KDE kısayolu kurulu değil. Toplantıyı tepsi menüsünden de başlatabilirsin.",
    "System instruction given to the minutes model.":
        "Tutanak modeline verilen sistem talimatı.",
    "Pick a meeting to read it.": "Okumak için bir toplantı seç.",
    "No meetings yet. Record one to see its minutes here.":
        "Henüz toplantı yok. Tutanakları burada görmek için bir toplantı kaydet.",
    "Write it up": "Tutanağı çıkar",
    "Open the folder": "Klasörü aç",
    "waiting to be written up": "tutanak bekliyor",
    "transcript ready, minutes missing": "transkript hazır, tutanak eksik",
    "failed": "başarısız",
    "Nothing has been written yet.": "Henüz bir şey yazılmadı.",
    "Done: {title}": "Bitti: {title}",
    "This one is being written up right now.": "Bunun tutanağı şu anda çıkarılıyor.",
    "Delete this meeting, its minutes and its recording?":
        "Bu toplantı, tutanağı ve ses kaydı silinsin mi?",

    # --- the downloads: programs and models from GitHub and Hugging Face --
    "{name} is published without a checksum, so there is no way to tell what "
    "arrived. Nothing was installed.":
        "{name} sağlama toplamı olmadan yayınlanmış; gelenin ne olduğunu "
        "anlamanın yolu yok. Hiçbir şey kurulmadı.",
    "Could not create {path}: {error}": "{path} oluşturulamadı: {error}",
    "{name} is longer than it said it would be.": "{name}, bildirilenden uzun çıktı.",
    "The download stopped early ({done} of {total}).":
        "İndirme yarım kaldı ({done} / {total}).",
    "{name} does not match its published checksum. Nothing was installed.":
        "{name}, yayınlanan sağlama toplamıyla uyuşmuyor. Hiçbir şey kurulmadı.",
    "Could not download {name}: HTTP {code}": "{name} indirilemedi: HTTP {code}",
    "Could not download {name}: {error}": "{name} indirilemedi: {error}",
    "Could not write {name}: {error}": "{name} yazılamadı: {error}",
    "Could not unpack {name}: {error}": "{name} açılamadı: {error}",
    "{repo} {tag} has no build for this machine.":
        "{repo} {tag}, bu makine için bir derleme içermiyor.",
    "{name} was not in the download.": "İndirilenin içinde {name} yoktu.",
    "Could not install {name}: {error}": "{name} kurulamadı: {error}",
    "whisper.cpp is not installed. Settings → API and models → Download.":
        "whisper.cpp kurulu değil. Ayarlar → API ve modeller → İndir.",
    "No whisper model has been downloaded yet. Settings → API and models → "
    "Download.":
        "Henüz bir whisper modeli indirilmedi. Ayarlar → API ve modeller → İndir.",
    "llama.cpp is not installed. Settings → API and models → Download.":
        "llama.cpp kurulu değil. Ayarlar → API ve modeller → İndir.",
    "No local cleanup model has been downloaded yet. Settings → API and "
    "models → Download.":
        "Henüz yerel bir temizleme modeli indirilmedi. Ayarlar → API ve "
        "modeller → İndir.",
    "{name} did not start: {error}": "{name} başlamadı: {error}",
    "The model was stopped while it was waiting to load.":
        "Model yüklenmeyi beklerken durduruldu.",
    "Could not start {name}: {error}": "{name} başlatılamadı: {error}",
    "no output": "çıktı yok",
    "Could not delete the model: {error}": "Model silinemedi: {error}",
    "{url} answered HTTP {code}.": "{url} HTTP {code} ile yanıt verdi.",
    "Could not reach {url}: {error}": "{url} adresine ulaşılamadı: {error}",
    "Could not read the answer from {url}: {error}":
        "{url} adresinden yanıt okunamadı: {error}",
    "{repo} has no downloadable release.":
        "{repo} deposunda indirilebilir bir sürüm yok.",
    "{repo} did not return a file list.": "{repo} bir dosya listesi döndürmedi.",
    "Hugging Face did not return a model list.":
        "Hugging Face bir model listesi döndürmedi.",
    "  ·  transcription failed": "  ·  yazıya dönüştürme başarısız",
    "A short pattern marks recording start, stop, completion and failure.":
        "Kısa sesler kaydın başlamasını, durmasını, tamamlanmasını ve hataları bildirir.",
    "Audio file model": "Ses dosyası modeli",
    "Meetings and files": "Toplantılar ve dosyalar",
    "Meeting model": "Toplantı modeli",
    "Where meetings and audio files are transcribed. A long meeting can go to a more accurate service while dictation stays on a quick one.":
        "Toplantıların ve ses dosyalarının yazıya döküldüğü yer. Dikte hızlı bir sunucuda kalırken uzun bir toplantı daha isabetli bir servise gidebilir.",
    "The model meetings and files are heard by on that provider.":
        "Toplantıları ve dosyaları o sağlayıcıda dinleyen model.",
    "Copied: {preview}": "Kopyalandı: {preview}",
    "Could not read the model folder: {error}": "Model klasörü okunamadı: {error}",
    "Default audio file model": "Varsayılan ses dosyası modeli",
    "Downloads use the folder shown here. Save applies it to new runs. Existing models are not moved; the folder contains whisper and llm subfolders.":
        "İndirmeler burada gösterilen klasöre yapılır. Kaydet, yeni işlemlere uygular. Mevcut modeller taşınmaz; klasör whisper ve llm alt klasörlerini içerir.",
    "Labels voices as Speaker 1, Speaker 2… Available only for models known to label speakers. Labels may change in long recordings.":
        "Sesleri Konuşmacı 1, Konuşmacı 2… olarak etiketler. Yalnızca konuşmacı ayırmayı destekleyen modellerde kullanılabilir. Uzun kayıtlarda etiketler değişebilir.",
    "Model folder": "Model klasörü",
    "Only affects starting at sign-in; opening Dikte normally still shows the window.":
        "Yalnızca oturum açılışını etkiler; Dikte'yi normal açtığınızda pencere gösterilir.",
    "Play audio cues when recording changes": "Kayıt durumunu sesle bildir",
    "Prefixes every segment with [mm:ss]. Uses the selected file model when the provider supports timestamps.":
        "Her bölümün başına [dd:ss] ekler. Sağlayıcı zaman damgalarını destekliyorsa seçilen dosya modelini kullanır.",
    "Retry": "Yeniden dene",
    "Retry the saved recording and copy the text to the clipboard.":
        "Saklanan kaydı yeniden işle ve metni panoya kopyala.",
    "Speaker {number}": "Konuşmacı {number}",
    "Start in the tray when I log in": "Oturum açtığımda sistem tepsisinde başlat",
    "Stop transcription": "Yazıya dönüştürmeyi durdur",
    "Tell the speakers apart": "Konuşmacıları ayır",
    "The OpenRouter model for audio files and meeting transcripts. Leave empty to use the default. Short dictations keep the model above.":
        "Ses dosyaları ve toplantı dökümleri için OpenRouter modeli. Varsayılanı kullanmak için boş bırakın. Kısa dikteler yukarıdaki modeli kullanır.",
    "The model folder must be an absolute path.": "Model klasörü tam bir yol olmalıdır.",
    "The model folder points to a file.": "Model klasörü yolu bir dosyayı gösteriyor.",
    "The provider returned an invalid model catalog.": "Sağlayıcı geçersiz bir model listesi döndürdü.",
    "The recording is no longer there: {path}": "Kayıt artık bu konumda değil: {path}",
    "The shared folder for whisper and llama models. On Windows, choose an ASCII-only path if your user folder contains characters the local backend cannot open. Empty uses the default.":
        "Whisper ve llama modellerinin ortak klasörü. Windows kullanıcı klasörünüz yerel motorun açamadığı karakterler içeriyorsa yalnızca ASCII karakterlerden oluşan bir yol seçin. Boş bırakılırsa varsayılan kullanılır.",
    "Use default": "Varsayılanı kullan",
    "{error} Retrying in {seconds} s ({attempt}/{total})…":
        "{error} {seconds} sn sonra yeniden denenecek ({attempt}/{total})…",
    "{error} The transcript up to there is below.":
        "{error} Buraya kadar tamamlanan döküm aşağıda.",
    "{error} Trying again ({attempt}/{total})…":
        "{error} Yeniden deneniyor ({attempt}/{total})…",
    "{model} cannot tell speakers apart.": "{model} konuşmacıları ayıramıyor.",
    "Teams meeting": "Teams toplantısı",
    "Teams call": "Teams görüşmesi",
    "Teams": "Teams",
    "Record it for the minutes? Let the participants know you are recording.":
        "Tutanak için kaydedeyim mi? Katılımcılara kayıt aldığınızı bildirin.",
    "Teams is using the microphone, but the meeting could not be recognised. "
    "Record it?":
        "Teams mikrofonu kullanıyor, toplantı tanınamadı. Kaydedeyim mi?",
    "Record": "Kaydet",
    "Not this time": "Bu sefer değil",
    "Recording the Teams meeting.": "Teams toplantısı kaydediliyor.",
    "Cancel the recording": "Kaydı iptal et",
    "Ask": "Sor",
    "Start automatically": "Otomatik başlat",
    "Take the title and participants from the Outlook calendar":
        "Başlığı ve katılımcıları Outlook takviminden al",
    "Teams' window could not be read, so meetings are recognised only by the "
    "microphone and the mute state is unknown.":
        "Teams penceresi okunamadı. Toplantılar yalnız mikrofondan tanınıyor ve "
        "mute durumu bilinmiyor.",
    "A meeting is already being recorded, so {title} is not.":
        "Zaten bir toplantı kaydediliyor, bu yüzden {title} kaydedilmiyor.",
    "A meeting is already being recorded, so this one is not.":
        "Zaten bir toplantı kaydediliyor, bu yüzden bu toplantı kaydedilmiyor.",

    # --- asking about the selected text --------------------------------------
    "Selected ({count} characters): {preview}": "Seçili ({count} karakter): {preview}",
    "Nothing selected": "Seçim yok",
    "The clipboard holds a password or something that cannot be put back as "
    "it was, so no selection was read.":
        "Panoda bir parola ya da olduğu gibi geri konamayacak bir şey var, seçim okunmadı.",
    "This agent does not read the selection.": "Bu ajan seçimi okumaz.",
    "{name} cannot be run without tools, so it is not sent the selected text.":
        "{name} araçsız çalıştırılamıyor, bu yüzden seçili metin ona gönderilmez.",
    "Nothing was pasted. Use Copy instead.":
        "Hiçbir şey yapıştırılmadı. Bunun yerine Panoya kopyala'yı kullan.",
    "The clipboard could not be put back as it was.":
        "Pano eski hâline getirilemedi.",
    "A key was still held down, so no selection was read.":
        "Bir tuş hâlâ basılı olduğu için seçim okunmadı.",
    "{service} address must be a plain server address, like "
    "https://example.com/v1, with no user name, password or query.":
        "{service} adresi yalnızca sunucu adresi olmalı, örneğin "
        "https://example.com/v1; kullanıcı adı, parola ya da sorgu içermemeli.",
    "the server answered but does not list its models here; type the model "
    "name (most addresses end in /v1)":
        "sunucu yanıt verdi ama burada modellerini listelemiyor; model adını "
        "yaz (çoğu adres /v1 ile biter)",
    "The server lists no models. Type the model's name.":
        "Sunucu model listelemiyor. Model adını yaz.",
    "no address set, skipped": "adres girilmemiş, atlandı",
    "A key was still held down.": "Bir tuş hâlâ basılıydı.",
    "Pasted, but the clipboard could not be put back as it was.":
        "Yapıştırıldı, ama pano eski hâline getirilemedi.",
    "The window the text came from could not be brought back.":
        "Metnin geldiği pencere öne getirilemedi.",
    "The selection changed while the answer was on its way.":
        "Cevap gelirken seçim değişti.",
    "The clipboard holds a password or something that could not be put back "
    "as it was.":
        "Panoda bir parola ya da olduğu gibi geri konamayacak bir şey var.",
    "Copied, but pasting failed: {error}": "Panoya kopyalandı ama yapıştırılamadı: {error}",
    "Dikte: {name}": "Dikte: {name}",
    "You said: {text}": "Söylediğin: {text}",
    "About the selection ({count} characters): {preview}":
        "Seçim ({count} karakter): {preview}",
    "Apply": "Uygula",
    "Replaces the selected text in the window it came from. Nothing is pasted "
    "until you press this.":
        "Seçili metni geldiği pencerede değiştirir. Buna basmadan hiçbir şey "
        "yapıştırılmaz.",
    "Cancel": "İptal",
    "Closes this and leaves the original text alone.": "Kapatır, asıl metne dokunmaz.",
    "Copy failed": "Kopyalanamadı",
    "Selected text": "Seçili metin",
    "Select some text, press this shortcut and say what you want done with it. "
    "The answer opens in a window of its own, and nothing is pasted until you "
    "press Apply. Claude Code and OpenRouter read the selection with no tools; "
    "Codex and Antigravity never read it, and the question goes without it.":
        "Bir metni seçip bu kısayola bas, ne istediğini söyle. Cevap kendi "
        "penceresinde açılır, Uygula'ya basmadan hiçbir şey yapıştırılmaz. "
        "Claude Code ve OpenRouter seçimi araçsız okur; Codex ve Antigravity "
        "seçimi hiç okumaz, soru seçimsiz gider.",
    "Ask about the selected text with its own shortcut":
        "Seçili metin hakkında ayrı bir kısayolla sor",
    "Only on Windows for now.": "Şimdilik yalnız Windows'ta.",
    "Claude was given tools in a run that was to have none, so it was "
    "stopped and its answer thrown away.":
        "Claude'a araçsız olması gereken bir çalışmada araç verildi; çalışma "
        "durduruldu, cevabı atıldı.",
    # A speech server of one's own.
    "Custom server": "Özel sunucu",
    "{service} address is empty. Add it in Settings.":
        "{service} adresi boş. Ayarlar'dan gir.",
    "{service} address must start with http:// or https://.":
        "{service} adresi http:// ya da https:// ile başlamalı.",
    "{service} model is empty. Pick one in Settings.":
        "{service} modeli boş. Ayarlar'dan birini seç.",
    "Optional (falls back to CUSTOM_API_KEY)":
        "İsteğe bağlı (boşsa CUSTOM_API_KEY kullanılır)",
    "Server address": "Sunucu adresi",
    "Optional: ….access": "İsteğe bağlı: ….access",
    "A Cloudflare Access service token, for a server behind Cloudflare "
    "Access. It goes with every request to the server, beside its key, "
    "and is kept in Windows' Credential Manager, not in the settings file.":
        "Cloudflare Access arkasındaki bir sunucu için Cloudflare Access hizmet "
        "token'ı. Sunucuya giden her istekle, anahtarının yanında gider; ayarlar "
        "dosyasında değil, Windows Kimlik Bilgileri Yöneticisi'nde saklanır.",
    "Access client ID": "Access istemci kimliği",
    "Access client secret": "Access istemci gizli anahtarı",
    "Could not save the Cloudflare Access token: {error}":
        "Cloudflare Access token'ı kaydedilemedi: {error}",
    "The address of a server that answers OpenAI's /audio/transcriptions, up "
    "to and including /v1. It has to be https unless the server is on this "
    "machine.":
        "OpenAI'ın /audio/transcriptions ucunu cevaplayan bir sunucunun "
        "adresi, /v1 dahil. Sunucu bu makinede değilse https olmalı.",
    "Address changed. Fetch again.": "Adres değişti. Yeniden getir.",
    "Address changed. Try again.": "Adres değişti. Yeniden dene.",
    "{service} has no address it can be reached at. Set an https:// address "
    "under Settings → API and models before recording.":
        "{service} için ulaşılabilecek bir adres yok. Kayda başlamadan önce "
        "Ayarlar → API ve modeller altından bir https:// adresi gir.",
}
