# Ders Notu Paylaşım Panosu

YMH437 Bulut Bilişim dönem projesi. Sınıf arkadaşlarının ders notlarını (PDF/PNG/JPG) yükleyip
ders bazında paylaştığı bir web uygulaması. Aynı kod iki ortamda yayımlanır:

| | PaaS – Render | IaaS – Ubuntu sanal sunucu |
|---|---|---|
| Çalışma zamanı | Render Python ortamı | Elle kurulan Python 3 + venv |
| Uygulama sunucusu | Gunicorn (Render başlatır) | Gunicorn + systemd (elle) |
| Ters vekil / HTTPS | Render sağlar | Nginx (elle) |
| Veri tabanı | Render Postgres (yönetilen) | PostgreSQL (elle kurulur) |
| Dosya depolama | Postgres içinde (`STORAGE_BACKEND=db`), disk kalıcı değil | Ek disk birimi `/data/uploads` (`STORAGE_BACKEND=local`) |
| Dağıtım | GitHub'a push → otomatik | `git pull` + `systemctl restart` |

Ortamlar arasındaki tek fark ortam değişkenleridir. Hepsi [.env.example](.env.example) dosyasında açıklanmıştır.

## Yerelde çalıştırma

```bash
python -m venv .venv
.venv\Scripts\activate          # Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
copy .env.example .env          # SECRET_KEY ve INVITE_CODE girin
python app.py                   # http://127.0.0.1:5000
```

`DATABASE_URL` boş kalırsa yerel SQLite kullanılır.

## PaaS: Render

1. Depoyu GitHub'a gönderin (`.env` gönderilmez, `.gitignore` engeller).
2. Render panosunda **New → Blueprint** seçip depoyu bağlayın. [render.yaml](render.yaml) web servisini ve ücretsiz Postgres'i birlikte oluşturur.
3. Panonun sorduğu `INVITE_CODE` (ve isterseniz `ADMIN_USERNAMES`) değerlerini girin. `SECRET_KEY` otomatik üretilir.
4. Bundan sonra `main` dalına yapılan her push otomatik olarak yayımlanır.

**Ücretsiz planın sınırları:** Servis 15 dakika istek almazsa uyur ve ilk istekte yaklaşık 30-60 saniyede uyanır. Sunumdan birkaç dakika önce `/health` adresini açın. Disk kalıcı olmadığı için dosyalar Postgres'te tutulur. Ücretsiz Postgres'in kullanım süresi sınırlıdır (oluşturulduktan yaklaşık 30 gün sonra sona erer).

## IaaS: Ubuntu sanal sunucu (örn. AWS EC2)

1. Ubuntu 24.04 sanal sunucu açın (t3.micro yeterli). Güvenlik grubunda 22 (yalnızca kendi IP'niz) ve 80 numaralı portları açın.
2. Ayrı bir depolama birimi (örn. 8 GB EBS) oluşturup sunucuya bağlayın. Aygıt adını `lsblk` ile bulun (örn. `/dev/nvme1n1`).
3. Sunucuda:
   ```bash
   sudo git clone https://github.com/<kullanici>/<depo>.git /opt/ders-notu
   sudo bash /opt/ders-notu/deploy/setup_ubuntu.sh <DAVET_KODU> /dev/nvme1n1 "IaaS - AWS EC2"
   ```
   Betik sırasıyla şunları yapar: paketleri kurar, ek diski `/data` altına bağlar, PostgreSQL kullanıcısını ve veri tabanını oluşturur, rastgele şifre ve anahtarları `/etc/ders-notu.env` dosyasına yazar (izin 600), Gunicorn'u systemd servisi olarak başlatır ve Nginx'i ters vekil olarak ayarlar.
4. Güncelleme: `cd /opt/ders-notu && sudo git pull && sudo systemctl restart ders-notu`

Yapılandırma dosyaları: [deploy/nginx.conf](deploy/nginx.conf), [deploy/ders-notu.service](deploy/ders-notu.service), [deploy/setup_ubuntu.sh](deploy/setup_ubuntu.sh)

## Sunumda gösterilecek örnek istek

```bash
curl http://<adres>/health
# {"status":"ok","environment":"IaaS - AWS EC2","database":"postgresql","storage_backend":"local","note_count":3,...}
```

## Güvenlik önlemleri

- Kayıt için davet kodu gerekir. Yükleme ve silme yalnızca giriş yapmış kullanıcılara açıktır.
- Kullanıcı yalnızca kendi notunu düzenleyip silebilir. `ADMIN_USERNAMES` listesindekiler her notu düzenleyip silebilir.
- Şifre değiştirmek için mevcut şifre istenir.
- Yalnızca PDF, PNG ve JPG kabul edilir. Uzantı ve dosyanın ilk baytları birlikte kontrol edilir. Boyut sınırı 5 MB'dir.
- Dosyalar her zaman indirme olarak sunulur, tarayıcıda çalıştırılmaz.
- Tüm formlarda CSRF anahtarı vardır. Şifreler hash'lenerek saklanır.
