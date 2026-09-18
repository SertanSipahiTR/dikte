# Dikte 1.5.0 — Konsey production-readiness kapanış raporu

Tarih: 2026-09-19  
Kapsam: beş Luna incelemesi, Astra doğrulaması ve ana ajan yeniden değerlendirmesi

## Karar

Kod tabanı ve paket klasörü **release candidate olmaya hazır**. Kontrollü iç
pilot için karar **GO**. Public dağıtım kararı, aşağıdaki dış yayın kapıları
tamamlandığında **GO** olur:

1. `Dikte.exe`, `dikte-cli.exe` ve setup Authenticode ile imzalanmalı.
2. Inno Setup ile setup artefact'i temiz ve tag'li committen üretilmeli.
3. Windows gerçek mikrofon + WASAPI loopback ve desteklenen Linux ses/masaüstü
   matrisi `RELEASE_CHECKLIST.md` uyarınca çalıştırılmalı.

Bu üçü kod kusuru değil; sertifika, build ortamı ve gerçek donanım gerektiren
yayın kanıtlarıdır. Bu makinede üretilen EXE'ler bilinçli olarak public artefact
sayılmıyor.

## Kapanan P1 bulguları

| Bulgu | Astra kararı | Uygulanan düzeltme | Kanıt |
|---|---|---|---|
| Meeting stop isteğinin senkron hata sırasında cevapsız kalması ve sonraki meeting tarafından cevaplanabilmesi | Doğrulandı, P1 | Her meeting'e benzersiz run kimliği verildi. Waiter, recorder stop çağrısından önce kaydediliyor. | Senkron `failed` sinyali ve ardışık run regresyon testleri |
| History/meeting JSONL dosyalarında süreçler arası stale-snapshot veri kaybı | Doğrulandı, P1 | Thread kilidine ek olarak Windows/POSIX süreç kilidi eklendi. Benzersiz private temp dosya, flush, fsync ve atomik replace kullanılıyor. | Gerçek iki Python süreciyle delete/append çakışma testi; thread yarış testleri |
| Windows loopback kanalının ölmesine rağmen toplantının sıfır doldurularak sağlıklı görünmesi | Doğrulandı, P1 | Mikrofon veya speaker kanalındaki backend hatası capture'ı non-zero kodla bitiriyor; recorder mevcut WAV'ı koruyup kullanıcıyı uyarıyor. | Speaker aygıtı kaybolma regresyon testi ve paket GUI smoke testi |

## Kapanan P2 bulguları

- Meeting başlamadan `transcribe_ready()` kontrol ediliyor. Sessizlik hâlâ
  geçerli başlangıçtır; konuşma ya da ses eşiği şartı getirilmedi.
- Index yazılamasa bile tamamlanmış meeting WAV dosyaları Minutes açıldığında
  otomatik keşfediliyor. Geçerli `.wav.tmp` son adına taşınıyor; bozuk temp
  dosyası manuel kurtarma için yerinde bırakılıyor. Hata mesajı gerçek dosya
  yolunu ve kurtarma davranışını söylüyor.
- `dikte doctor`, local whisper için sahte "missing key" göstermiyor; readiness
  raporluyor. Google, Z.ai ve OpenRouter cleanup kendi anahtarını raporluyor.
- Windows build bağımlılığı `requirements-build.txt` içinde PyInstaller 6.21.0
  olarak sabitlendi. Build hem CLI hem Qt GUI entry point'ini süre sınırlı
  çalıştırıyor ve SHA-256 içeren `build-manifest.json` üretiyor.
- Windows Start Menu PowerShell üretiminde tek tırnaklar güvenli kaçırılıyor.
- Linux installer meeting için `pactl` bağımlılığını kontrol ediyor ve Desktop
  Entry `Exec` argümanlarını boşluklu yollara uygun alıntılıyor.
- `update.sh`, tracking olmayan fork branchlerinde
  `DIKTE_UPDATE_REMOTE` + `DIKTE_UPDATE_BRANCH` ile açık release kanalı istiyor;
  upstream'i örtük olarak merge etmiyor.
- Cleanup CLI'ları home veya proje yerine her çağrıda yeni, boş ve işlem
  sonunda silinen bir dizinde çalışıyor. Bu Antigravity'nin proje talimatları
  ve kullanıcının sıradan home dosyalarıyla temasını kesiyor.
- Windowed uygulama ve yerel model server logları ilk yazımdan önce owner-only
  izinlerle oluşturuluyor.
- Windows installer kimliği fork için `io.github.sertansipahitr.dikte`, publisher
  `Sertan Sipahi` ve ayrı program dizini oldu. Kullanıcı ayarları/history için
  mevcut Dikte data namespace'i bilinçli olarak korunuyor.

## Release ve provenance

- Sürümün tek kaynağı `hub.VERSION = 1.5.0`; CLI ve Windows version resource
  buradan besleniyor.
- Windows paketinde kaynak commit, dirty-tree durumu ve bütün dosyaların
  SHA-256 değerleri bulunuyor.
- GitHub `windows package candidate` workflow'u testleri, pinned build
  toolchain'i, Inno Setup build'ini ve paket smoke testlerini çalıştırıyor.
  Ürettiği artefact açıkça `internal-unsigned` adını taşıyor.
- Public yayın için yapılacak imza, installer ve gerçek cihaz doğrulamaları
  `RELEASE_CHECKLIST.md` içinde zorunlu kapı olarak kayıtlı.

## Astra'nın yanlışladığı veya düşürdüğü maddeler

- Ask/meeting için genelleştirilmiş "yüksek prompt injection" iddiası kodla
  doğrulanmadı. Metin nonce'lı data fence içinde taşınıyor. Antigravity çalışma
  dizini izolasyonu yine savunma katmanı olarak eklendi.
- Local IPC farklı kullanıcıya açık değil; Qt `UserAccessOption` kullanıyor.
  Aynı kullanıcı için ek token P3 hardening olarak kaldı.
- Git updater'ın imzasız olması High/P1 değildir. Release kanalı artık açıkça
  seçiliyor; imzalı commit/tag politikası operasyonel hardening olarak kalır.
- Indexsiz WAV fiziksel ses kaybı değildi. Yeni recovery akışı dosyayı Minutes
  içinde de görünür ve yeniden işlenebilir hale getirdi.
- Coverage eşiğinin olmaması tek başına ürün bug'ı sayılmadı. Kritik yeni
  davranışların her biri deterministik regresyon testiyle kapatıldı.

## Son doğrulama kanıtı

- Tam suite: **2011 test, OK, 152 skipped** (`python -m unittest discover -q`)
- İlgili P1/P2 modül turu: **758 test**, düzeltme sonrası yeşil
- `python -m compileall -q .`: başarılı
- `pip check`: **No broken requirements found**
- `uvx pip-audit -r requirements.txt`: **No known vulnerabilities found**
- Gerçek PyInstaller klasör build'i: başarılı, yaklaşık **209 MB**
- Paket CLI: `dikte 1.5.0`; `--help` exit 0
- Paket GUI: `Dikte.exe --gui-smoke` exit 0
- Authenticode: iki EXE de **NotSigned**; public dağıtım öncesi açık dış kapı
- Bu makinede Inno Setup bulunmadığı için setup yerelde üretilmedi; workflow ve
  release checklist bunu yayın öncesi zorunlu kılıyor.

## Nihai değerlendirme

Konseyin doğruladığı kod kusurları kapanmıştır ve yeni davranışlar otomatik
testlerle korunmaktadır. 1.5.0 kaynak kodu ile paket klasörü kontrollü kullanım
için hazırdır. Public canlı kararı, imzalı setup ve gerçek cihaz matrisi kanıtı
olmadan verilmemelidir; bu kanıtlar tamamlandığında kod tarafında bilinen P1/P2
engel kalmamaktadır.
