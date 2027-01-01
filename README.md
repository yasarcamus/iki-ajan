# iki-ajan

Tek mesaj kutusundan iki farklı tam yetkili kodlama ajanını (**Claude Code**, **Codex**, **Antigravity / Gemini**) aynı anda paralel çalıştıran, yanıtlarını yan yana gösteren ve tek tık **"birbirinizin yanıtını okuyun"** butonuyla çapraz tartıştıran yerel web arayüzü.

- **Sıfır ekstra API ücreti:** Bilgisayarınızda zaten giriş yapılı olan resmi CLI aboneliklerini (`claude`, `codex`, `agy`) doğrudan kullanır.
- **Sıfır Python bağımlılığı:** Sadece Python 3 standart kütüphanesiyle çalışır (`pip install` gerekmez).
- **Tam ajan yetkinliği:** Dosya okuma/yazma, terminal komutu, git ve çalışma klasörü (`cwd`) desteği; her iki sütun için bağımsız düşünme seviyesi (`düşük / orta / yüksek / çok yüksek / maks`).
- **Sütun başına sistem promptu:** Her sütuna ayrı talimat yazılır; sohbetle birlikte saklanır, sohbetin ortasında değiştirilince oturum sıfırlanmadan sonraki mesajdan itibaren geçerli olur. Talimat CLI'nin kendi sistem promptuna değil, her mesajın başına eklenir.
- **Görsel ekleme:** Dosya seçici, doğrudan `Ctrl+V` ekran görüntüsü yapıştırma ve sürükle-bırak ile PNG/JPG/WEBP/GIF görselleri iki modele aynı anda gönderir (Codex'te `-i`, Claude ve Gemini'de `--add-dir` + dosya okuma ile).
- **Çapraz okuma & ortak hafıza:** Her iki yanıt bitince çıkan `⇄ birbirinizin yanıtını okuyun` butonuyla sol model sağdakini, sağ model soldakini okuyup itirazlarını yazar. Sonraki her normal mesajınızda da iki model diğerinin son cevabını otomatik görür (`--resume` ile oturumu sürdürür).
- **⚖ Karar çıkar:** İki yanıt (ve varsa çapraz okuma itirazları) bitince seçtiğiniz tek model hakem olur; tartışmayı okuyup tek nihai karar yazar: hüküm, adımlar, hangi itirazı neden kabul/ret ettiği, size kalan açık karar. Yalnız hakem çalışır, öbür model kota harcamaz.
- **Serbest çalışma klasörü:** Klasör seçicide `📁 başka klasör…` ile herhangi bir yolu yapıştırın (Windows'un "yol olarak kopyala" tırnakları da olur); son kullanılanlar yalnız tarayıcınızda hatırlanır.
- **Okunur yanıtlar:** Tablolar, numaralı listeler ve linkler düzgün görünür (yalnız `http/https` linkleri tıklanır).
- **Kopyala ve süre:** Her kod bloğunda ve her sütun başlığında tek tık kopyala butonu; her sütunda canlı süre sayacı (bitince `tamam · 42 sn` olarak kalır).
- **T3 Code entegrasyonu (isteğe bağlı):** Bilgisayarınızda T3 Code kuruluysa geçmiş sohbetleri salt-okunur okuyabilir ve tek tıkla bağlama ekleyebilirsiniz (`t3_oku.py`).

## Gereksinimler

- **Python 3.10+**
- Kullanmak istediğiniz en az bir resmi CLI (giriş yapılı):
  - `claude` (Claude Code CLI)
  - `codex` (OpenAI Codex CLI)
  - `agy` (Antigravity CLI — Gemini modelleri için)

## Hızlı Başlangıç

```bash
git clone https://github.com/yasarcamus/iki-ajan.git
cd iki-ajan
python server.py
```

Tarayıcıda aç: `http://127.0.0.1:4747`

*(Port değiştirmek için: `IKI_AJAN_PORT=5050 python server.py`)*

## Kişisel Ayarlar (İsteğe Bağlı)

Kendi proje klasörlerinizi, başlangıç bağlam dosyanızı veya stil kuralınızı eklemek için `config.example.json` dosyasını `config.local.json` olarak kopyalayıp düzenleyin (`config.local.json`, `sessions/` ve `uploads/` `.gitignore` içindedir, repoya gitmez).

## Dosya Yapısı

- `server.py` — `ThreadingHTTPServer` + SSE canlı akış + paralel CLI çalıştırıcı + oturum kaydı (`sessions/*.json`)
- `index.html` — Koyu tema 2 sütunlu arena arayüzü (sıfır harici CDN bağımlılığı)
- `t3_oku.py` — T3 Code `statev2.sqlite` salt-okunur sohbet okuyucu (`--son`, `--ara`, `--oku`)
- `config.example.json` — İsteğe bağlı yerel yapılandırma şablonu

Sunucu yalnız kendi sayfasından gelen isteği kabul eder (Host/Origin/Content-Type denetimi).

## Lisans

MIT
