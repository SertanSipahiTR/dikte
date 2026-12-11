# Dikte

> Bu depo [yusufipk/dikte](https://github.com/yusufipk/dikte)'nin fork'udur.
> Dikte'yi Yusuf İpek yazdı; bu fork onun emeğinin üstüne, ağırlıkla
> Windows 11 için geliştirildi ve aynı GPL-3.0 lisansıyla sürüyor. Teşekkürler Yusuf.

`Ctrl+Space`'e bas, konuş, tekrar bas. Ses varsayılan olarak bu makinede yazıya
çevrilir, bir model transkripti temizler (ıı'lar, tekrarlar, eksik noktalama),
sonuç panoya kopyalanır ve o an yazdığın pencereye yapıştırılır.

KDE Plasma 6 / Wayland için yazıldı, Windows 11'de de çalışır. Sistem
paketleri dışında bağımlılığı yok: Python standart kütüphanesi ve PyQt6,
Windows'ta buna toplantıda hoparlörü kaydetmek için `soundcard` ve `numpy`
eklenir.

*[English README](README.md)*

## Bu fork'un getirdiği: kendiliğinden kaydedilen Teams toplantıları

Orijinalden en büyük fark Windows'ta: bir Microsoft Teams toplantısına
katıldığında Dikte onu kaydeder ve tutanağını yazar. Görüşmeye bot girmez,
BT'den izin gerekmez.

- **Toplantıyı fark eder.** Teams masaüstü uygulaması açıkken Dikte onun
  penceresini Windows'un UI Automation'ı ile okur: yalnızca okur, hiçbir şeye
  tıklamaz, hiçbir şeyi değiştirmez. Teams'in katılma ekranında küçük bir kart
  kaydedilsin mi diye sorar. Ayarlar → Toplantı'da *Sor*, *Otomatik
  başlat* ya da *Kapalı* seçilebilir; toplantı değil de arama ise her zaman
  sorar.
- **İki taraf da kaydedilir.** Senin mikrofonun bir kanala, karşı taraf
  hoparlörden WASAPI loopback ile alınıp öbür kanala gider. Orijinalin Windows
  sürümü karşı tarafı hiç kaydedemiyor.
- **Yalnızca girmesi gereken girer.** Teams'te sesinin kapalı olduğu anlar
  kayda girmez. Toplantının ortasında kulaklık düşerse kayıt durmaz: Windows'un
  varsayılan cihazı devreye girer, boşluk tutanakta işaretlenir.
- **Toplantı bitince durur**, kısa bir bekleme payıyla; mikrofondaki anlık bir
  kesinti kaydı bitirmez.
- **Toplantının bir adı olur.** Klasik Outlook zaten açıksa toplantı
  takviminden adlandırılır, katılımcılar da adların doğru yazılmasına yardım
  eder. Değilse ad Teams penceresinden gelir.
- **Yalnızca transkript değil, tutanak.** Kayıt yazıya dökülür, konuşanlar
  ayrılır ve tutanak yazılır; istersen Outlook'ta mail taslağı olarak açılır.
  Arka arkaya toplantılar sorun değil: öncekinin tutanağı yazılırken sonraki
  kaydedilir.

Windows'a kurulum için [README.windows.md](README.windows.md).

<p align="center">
  <img src="docs/settings-general.webp" width="820" alt="Dikte ayarları, Genel sekmesi">
</p>

|  |  |
|---|---|
| <img src="docs/settings-api.webp" width="410" alt="API ve modeller"> | <img src="docs/settings-cleanup.webp" width="410" alt="Temizleme kuralları"> |
| <img src="docs/settings-agent.webp" width="410" alt="Ajan"> | <img src="docs/settings-meeting.webp" width="410" alt="Toplantı"> |
| <img src="docs/settings-audio-file.webp" width="410" alt="Ses dosyası"> | <img src="docs/settings-shortcuts.webp" width="410" alt="Kısayollar"> |

## Kurulum

```sh
sudo pacman -S --needed pipewire-audio wl-clipboard ydotool ffmpeg python-pyqt6
systemctl --user enable --now ydotool     # otomatik yapıştırma için

./install.sh                 # ya da:  ./install.sh "Meta+Space" "Meta+Shift+Space"
dikte                        # ana pencere açılır; ilk açılışta ayarlar da gelir
```

Ubuntu/GNOME X11 için kayıt PulseAudio üzerinden, pano ve yapıştırma ise X11
araçlarıyla çalışır:

```sh
sudo apt install pulseaudio-utils xclip xdotool ffmpeg
```

Windows'ta sürümlerdeki kurulum dosyasını al, kendi ffmpeg'ini taşır; ya da
[ffmpeg](https://ffmpeg.org/)'i PATH'e koyup depoyu çalıştır:

```powershell
pip install -r requirements.txt
python dikte.py                       # ya da kurulum dosyasını derle (Inno Setup ister):
python build_windows.py --setup       # dist\Dikte-<sürüm>-x64-setup.exe
```

Gerisi [README.windows.md](README.windows.md)'de.

Kısayollar orada `Ctrl+J` ve `Ctrl+Alt+J`; Dikte açılırken işletim sistemine
kaydedilir, yani aşağıdaki oturum kapatma notu Windows için geçerli değil.
Pano ve yapıştırma tuşu işletim sisteminin kendisininki, toplantı hoparlörün
kendisini kaydeder. Ayarlar `%APPDATA%\Dikte` altında; modeller, geçmiş,
toplantılar ve kayıtlar `%LOCALAPPDATA%\Dikte` altında, yalnız senin hesabının
okuyabileceği şekilde. Eski bir Dikte'nin `~\.config\dikte` ve
`~\.local\share\dikte` dizinleri bu sürümün ilk açılışında oraya taşınır.

`install.sh` `dikte` komutunu, menü girdisini, oturum açılışında otomatik
başlatmayı ve iki global kısayolu kurar; tuşları da iki argümanı. `./update.sh`
son sürümü çeker ve bunları senin seçtiğin tuşlarla yerine koyar;
`./uninstall.sh` hepsini geri alır, `--purge` demedikçe ayarlarına ve
diktelerine dokunmaz.

Sesi yazıya çevirme ve temizleme, ayarlar penceresinde ayrı ayrı sağlayıcı
seçer. Sesi yazıya çevirme varsayılan olarak burada, kendi modelinle çalışır;
temizleme varsayılan olarak OpenRouter'dadır (`google/gemini-3.5-flash-lite`):
anahtar girilmişse transkript metni makineden çıkıp OpenRouter'a gider, onu
makinede tutan seçenek burada llama.cpp'dir. Sesi yazıya çevirmeyi istersen
**OpenAI**, **Groq** ya da **OpenRouter**'da (`gpt-4o-transcribe`),
**Google AI Studio**'da ya da Türkçesi ve zaman damgası birlikte olan
**ElevenLabs** Scribe'da çalıştırabilirsin; temizleme de kuruluysa Claude
Code, Codex veya Antigravity'de çalıştırılabilir, sesi yazıya çevirmenin hâlihazırda
kullandığı Google anahtarıyla Google AI Studio'da, ya da bir GLM kodlama
planı anahtarının açtığı OpenAI-uyumlu uç nokta üzerinden Z.ai'de.
Anahtarları boş bırakırsan `OPENAI_API_KEY`, `GROQ_API_KEY`,
`OPENROUTER_API_KEY`, `GOOGLE_API_KEY`, `ELEVENLABS_API_KEY` ve
`ZAI_API_KEY` kullanılır; anahtarlar `~/.config/dikte/config.json`
(Windows'ta `%APPDATA%\Dikte\config.json`) içinde, izinler 600. Yanında, aynı dizinde, `config.json.bak` bir önceki
kaydı tutar — kaldırdığın ya da değiştirdiğin anahtar ona yazılmaz — ve
`config.json.corrupt` okunamayan son ayarları. Temizlemeyi tamamen
kapatabilirsin, o zaman ham transkript
yapıştırılır; modelin yanındaki kutudan düşünme seviyesini de seçebilirsin.

## Kullanım

| Ne | Nasıl |
| --- | --- |
| Kaydı başlat / bitir | `Ctrl+Space` (Windows'ta `Ctrl+J`), penceredeki mikrofon, ya da tepsi simgesine tıkla |
| Kaydı iptal et | `Ctrl+Alt+Space` (Windows'ta `Ctrl+Alt+J`), tepsi menüsü, ya da `dikte cancel` |
| Duraklat ve devam et | Ayarlar → Kısayollar'dan seçeceğin bir kısayol, tepsi menüsü, ya da `dikte pause` |
| Ajana sesle komut ver | Tepsi menüsü → *Claude'a sor*, penceredeki Ajan sekmesi, ya da `dikte ask` |
| Toplantıyı başlat / bitir | Tepsi menüsü → *Toplantı kaydet*, penceredeki Toplantı sekmesi, ya da `dikte meeting` |
| Söyleneni oku | Penceredeki *Son metin* kartı, ya da Geçmiş sekmesi |
| Tema seç | Ayarlar → Genel → Tema (pencere ve gösterge onu izler) |
| Ayarlar | Tepsi menüsü → *Ayarlar*, ya da `dikte settings` |
| Güncelleme sonrası yeniden yükle | Tepsi menüsü → *Yeniden başlat*, ya da `dikte restart` |
| Çık | Tepsi menüsü → *Çık*, ya da `dikte quit` |
| Ne yaptığını izle | Pencere gösterir; `dikte subscribe`, olay başına bir JSON satırı |

Ana pencere uygulamayla birlikte açılır ve onun yüzüdür: üstte modlar
(Dikte, Dosya, Toplantı, Ajan), iri bir mikrofon ve en son söylenenin
kendi kartı. Kapatmak Dikte'yi tepsiye bırakır; tepsidaki *Ana pencere*
girdisi geri getirir.

Ekranın köşesindeki gösterge kırmızı kayıt noktasını, canlı ses dalgasını ve
süreyi, ardından hangi aşamada olduğunu gösterir. Odak almaz. Bir önceki dikte
hâlâ temizlenirken yenisi söylenebilir: sırasını bekler ve her biri söylendiği
sırada bitirilir, yapıştırılır ve bildirilir. Başlatma yalnızca önceki kaydın
sonu henüz gelmeden o kısacık sürede reddedilir. Dikte ile ajana
verilen komut yalnızca mikrofon için birbirini bekler, o da tek aygıt olduğu
için; başka hiçbir şeyde beklemezler. Her birinin kendi göstergesi var, ikisi
birden ekrandayken ikincisi birincinin üstüne yerleşir.

Ayarlar penceresindeki her şeyin bir de komutu var; bir betik ya da bir ajan
yazılımın tamamını çalıştırabilsin diye: `dikte record --seconds 8` söyleneni
geri verir, `dikte transcribe konusma.mp4 --srt` altyazıyı yazar, ayarlar,
geçmiş ve toplantılar da yanlarında durur. Hepsini `dikte --help` sayar, hepsi
`--json` kabul eder, yalnızca mikrofona ihtiyacı olanlar uygulamanın açık
olmasını ister.

## Neler yapıyor

- **Sesi yazıya çevirme varsayılan olarak bu makinede çalışır.** whisper.cpp
  üzerinde; önceden kurman gerekmez: ayarlar penceresi programı ve modeli
  indirir, sha256'sını doğrular, checksum'suz yayınlanmış bir indirmeyi
  reddeder, sen dikte ettikçe sunucuyu ayakta tutar. İndirdiği derleme
  işlemcide çalışır; CUDA, ROCm ya da Vulkan için derlenmiş kendi
  whisper.cpp'n ekran kartına ulaşır. Temizleme ise
  varsayılan olarak OpenRouter'dadır: anahtar girilmişse transkript metni
  makineden çıkar. Temizlemeyi llama.cpp üzerinde çalıştırmak, işi makinede
  tutan seçenektir; indirme ve doğrulama aynı şekilde çalışır, anahtar yok,
  hesap yok, makineden çıkan bir şey yok.
- **Sessizlik API'ye gitmez.** Sessize yakın bir ses verildiğinde model boş dize
  döndürmez, bir cümle uydurur ("Altyazı M.K.", "Thanks for watching"). *O
  kaydın kendi* gürültü tabanının 10 dB üstüne en az 0,3 saniye çıkan bir şey
  yoksa kayıt atılır; ne kadar yüksek olursa olsun sabit fanı ya da cızırtıyı
  eleyen de budur. Kaydın gürültülü ucu -55 dBFS altındaysa da atılır. Gösterge
  ölçtüğü seviyeyi yazar, eşiği ona bakarak ayarlarsın.
- **Yanlış duyulan kelimeler düzeltilir.** Konuşma modelleri özel isimlerde sesçe
  benzer bir şeye kayıyor; temizleme modelinden bunları bağlamdan onarması,
  bağlam netleştirmiyorsa dokunmaması isteniyor. Temizleme kuralları sekmesine
  yazdığın isimler transkripsiyon modeline ipucu, temizleme modeline sözlük
  olarak gidiyor; "kuber netis"i tanımasını sağlayan da bu:

  ```
  ham    ıı bugün şey kuber netis üzerinde çalışan servisleri güncelledim
         yani sonra grafanada bir panel açtım hani ve pay kut ile arayüzü
         şey bitirdim işte

  sonuç  Bugün Kubernetes üzerinde çalışan servisleri güncelledim. Sonra
         Grafana'da bir panel açtım ve PyQt ile arayüzü bitirdim.
  ```
- **Başarısız temizleme sessizce geçmez.** Dikte kaybolmasın diye ham transkript
  yine yapıştırılır ama gösterge kehribar rengine döner ve nedenini söyler,
  normal bir çalışma gibi görünmez.
- **Dikte bunun yerine bir komut da olabilir.** Kendi kısayolu transkripti
  yapıştırmak yerine Claude Code'a (`claude -p`) gönderir ve oradan döneni
  yapıştırır: cevabı ya da ne yapıldığını söyleyen bir cümle. Kendi açacağın
  oturumun aynısıdır, yani skill'lerin ve bağlı servislerin oradadır; "bunu
  perşembe üçe takvime koy" cümlesini Claude olmayan bir pencerede söyleyebilir
  olmanı sağlayan da budur. Codex (`codex exec`) ile Antigravity (`agy -p`) da
  aynı şekilde çalışır; ama Antigravity'ye Dikte bir izin kipi ya da sandbox
  vermez, sormadan ne yapabileceğini kendi allow-rule'ları belirler. OpenRouter
  ise hiçbiri kurulu olmayan bir makinede düz soru cevap için duruyor.
  Sağlayıcı, model, izinler ve çalışma dizini Ayarlar → Ajan sekmesinde; arka
  arkaya verilen komutlar tek bir konuşmada kalır.
- **Konuşurken yazıya çevirme**, ElevenLabs'ta: Ayarlar → API ve modeller'den
  açılınca kayıt yakalandıkça ElevenLabs'ın gerçek zamanlı soketine gider ve
  köşe o ana kadar duyulanı gösterir; durduğunda transkript hazırdır, geriye
  yalnız temizlik kalır. Kayıt yine tutulur ve soket ne zaman aksarsa her
  zamanki yoldan çevrilir.
- **Uygulamaya göre profiller.** Ayarlar → Profiller'de, dikteyi başka türlü
  isteyen her program için dosya adına bir desenle (“code”, “*teams*”) bir
  satır: dil, genel kuralların ardına eklenen ek temizleme kuralları, kendi
  yapıştırma tuşu. Profil kayıt başladığında odaktaki pencerenin programına
  göre seçilir; boş bırakılan alan genel ayarı korur. Şimdilik Windows'ta;
  Linux genel ayarlarla çalışır.
- **Toplantılar** mikrofonla hoparlör çıkışından aynı anda kaydedilir; kimin ne
  dediği tahmin edilmez, sesin hangi kanaldan geldiğiyle belli olur. İki taraf
  ayrı ayrı yazıya çevrilip tek bir zaman damgalı transkriptte birleştirilir,
  ardından Ayarlar → Toplantı sekmesinden seçtiğin ikinci bir model kendi
  talimatıyla bunu tutanağa çevirir: kararlar, aksiyonlar, açık sorular. Sonuç
  `~/.local/share/dikte/meetings` (Windows'ta `%LOCALAPPDATA%\Dikte\meetings`)
  altına ve Ayarlar → Tutanaklar sekmesine
  düşer. Yarıda kalan bir işlem ses kaydını saklar, yeniden denemede parası
  ödenmiş transkriptin üstünden devam eder.
- **Ses ve video dosyaları** Ayarlar → Ses dosyası sekmesinde aynı modellerden
  geçer; istersen `[dd:ss]` zaman damgalarıyla, uzun dosyalar ffmpeg ile
  parçalanarak, sonuç `.txt` ya da `.srt` altyazı olarak kaydedilerek; temizleme
  burada kendi kurallarıyla, altyazı için yazılmış haliyle çalışır: satırlar
  yerinde kalır, hiçbir şey kısaltılmaz.
- **Geçmiş** Ayarlar → Geçmiş sekmesinde ve ana penceredeki kartta; boyut
  sınırı var, sağ tıklayıp silebilirsin.
- **Kendi teman** pencereler ve gösterge için - Nord, Koyu klasik, Açık
  klasik, Dracula ya da sistemin kendi görünümü - ve model listeleri
  modele göre gruplu, bu makinenin kaldırabileceği işaretli gelir.
- **Türkçe ve İngilizce arayüz**, varsayılan olarak sistem dilini izler.

## Global kısayollar için bir kez oturum kapatmak gerekir

KWin `kglobalshortcutsrc` dosyasını yalnızca açılışta okur, yani `install.sh`'ın
yazdığı kısayollar oturumu yeniden açana kadar tetiklenmez. O zamana kadar Ayarlar →
Kısayollar → **yerleşik dinleyici** `/dev/input` üzerinden kombinasyonu kendisi
yakalar. Tek farkı: tuşu yutmaz, yani `Ctrl+Space` odaktaki uygulamaya da iletilir
(bazı editörlerde otomatik tamamlama açılabilir). Dinleyici kullanıcının `input`
grubunda olmasını gerektirir: `sudo usermod -aG input $USER`.

## Dosyalar

```
dikte.py          giriş noktası, tepsi simgesi, koşuların çevresindeki kablolama
home_ui.py        ana pencere: modlar, mikrofon, son metin
runstate.py       üç koşunun durumu, mikrofonun sahibi, kimin neyi beklediği
focus.py          odaktaki pencerenin programı ve onun için yazılmış profil
cli.py            komut satırı: bütün fiiller ve verdikleri cevap
ipc.py            yerel sokette ya da adlandırılmış boruda bir istek, bir cevap
config.py         diskteki ayarlar, geçmiş ve toplantı dizini
paths.py          bunların her sistemde nerede durduğu, eski yerden taşınma
audio.py          PCM kaydı: diktede pw-record ya da ffmpeg, toplantıda ffmpeg ve hoparlör
stream.py         konuşurken yazıya çevirme, ElevenLabs'ın gerçek zamanlı soketi üzerinden
meeting.py        kanal ayırma, konuşmacı etiketi, temizleme, tutanak
meetingcontrol.py çalışan uygulamanın toplantı ve Teams denetimi
assistant.py      dikteyi Claude Code, Codex, Antigravity ya da OpenRouter'dan geçirme
api.py            transkript ve temizleme istekleri (yalnız stdlib)
cleanup.py        transkripti kim temizler: OpenRouter, Google, Z.ai, burası, Claude, Codex ya da Antigravity
ggml.py           whisper.cpp ve llama.cpp'yi indirip burada çalıştırma
hub.py            GitHub ve Hugging Face'te bugün ne olduğu
worker.py         transkript → temizleme → pano → yapıştırma
vad.py            kayıtta gerçekten konuşma var mı kararı
filetranscribe.py dosyadan transkript: ffmpeg, parçalama, zaman damgaları
overlay.py        köşedeki gösterge
theme.py          pencerelerin ve göstergenin boyandığı paletler
settings_ui.py    ayarlar penceresi: sekmeler bir arada, tek Kaydet
settings_*.py     sekme başına bir modül: general, api, rules, agent, meeting, minutes, file, shortcuts, history
modelbox.py       yerel modeli listeleyen, indiren ve silen kutu
hotkey.py         kısayol kurulumu (KDE, GNOME, Windows) ile evdev ve RegisterHotKey dinleyicileri
paste.py          pano ve yapıştırma tuşu: wl-clipboard/ydotool, xclip/xdotool ya da Win32
trayicon.py       simge, dosya olarak değil çizilerek
spawn.py          konsol penceresi açmadan program başlatma, derlemenin kendi programlarının yeri
i18n.py           metin tablosu
```

Gösterge XWayland üzerinden çizilir; Wayland'da bir pencereyi belirli bir köşeye
yerleştirmenin yolu yok, `dikte.py` bu yüzden `QT_QPA_PLATFORM=xcb` ayarlar.

## Lisans

GPL-3.0, [LICENSE](LICENSE) dosyasına bak.
