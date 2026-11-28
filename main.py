import os
import io
import json
import time
import base64
import hashlib
import threading
import webbrowser
import requests
from gtts import gTTS
from PIL import Image
import PyPDF2

from kivy.app import App
from kivy.clock import Clock, mainthread
from kivy.core.audio import SoundLoader
from kivy.core.window import Window
from kivy.graphics import Color, Rectangle, RoundedRectangle
from kivy.metrics import dp
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.button import Button
from kivy.uix.image import Image as KivyImage
from kivy.uix.label import Label
from kivy.uix.modalview import ModalView
from kivy.uix.screenmanager import ScreenManager, Screen
from kivy.uix.scrollview import ScrollView
from kivy.uix.textinput import TextInput
from kivy.utils import platform
from kivy.core.image import Image as CoreImage

# ===================== AYARLAR =====================
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_MODELS_URL = "https://api.groq.com/openai/v1/models"
GROQ_KONSOL = "https://console.groq.com/keys"
POLLINATIONS_URL = "https://image.pollinations.ai/prompt/{}?width=512&height=512&nologo=true"

LIMIT_MESAJI = (
    "Üzgünüm, şu an hiçbir Groq modeli cevap veremedi. Limit dolmuş olabilir "
    "veya bağlantıda sorun var. Lütfen 1 dakika sonra tekrar deneyin."
)

YEDEK_METIN_MODELLER = ["llama-3.3-70b-versatile", "llama-3.1-8b-instant"]
YEDEK_GORSEL_MODELLER = [
    "meta-llama/llama-4-scout-17b-16e-instruct",
    "meta-llama/llama-4-maverick-17b-128e-instruct",
]

HARIC_KELIMELER = [
    "whisper", "tts", "guard", "embed", "orpheus", "moderation",
    "safeguard", "transcri", "prompt-guard"
]

GORSEL_IPUCLARI = [
    "vision", "scout", "maverick", "llama-4", "pixtral", "gemma-3",
    "-vl", "llava", "qwen2.5-vl"
]

GORSEL_HATA = (
    "⚠️ Görsel analiz edilemedi. Groq hesabınızda görsel destekli çalışan bir model "
    "bulunamadı. Görsel modelleri Groq tarafından kaldırılmış veya hesabınızda kapalı olabilir."
)

API_KEYS = []
mevcut_api_indeks = 0
model_listesi = []
bozuk_modeller = set()
bozuk_metin = set()
bozuk_gorsel = set()
calisan_metin = None
calisan_gorsel = None
model_lock = threading.Lock()


def veri_klasoru():
    app = App.get_running_app()
    if app and getattr(app, "user_data_dir", None):
        os.makedirs(app.user_data_dir, exist_ok=True)
        return app.user_data_dir
    return os.getcwd()


def hafiza_yolu():
    return os.path.join(veri_klasoru(), "memo_hafiza.json")


def config_yolu():
    return os.path.join(veri_klasoru(), "memo_config.json")


def ses_yolu():
    return os.path.join(veri_klasoru(), "memo_vocal.mp3")


# ===================== METİN TEMİZLEME =====================
def temizle_cevap(metin):
    if not metin:
        return ""
    if "* Draft:" in metin:
        metin = metin.split("* Draft:")[-1]
    elif "*Draft:*" in metin:
        metin = metin.split("*Draft:*")[-1]
    elif "Draft:" in metin:
        metin = metin.split("Draft:")[-1]

    temiz = []
    for satir in metin.split("\n"):
        s = satir.strip()
        if s.startswith("*") and any(
            k in s
            for k in [
                "User says", "Persona", "Greeting", "Language",
                "Draft", "Constraint", "Establishing"
            ]
        ):
            continue
        temiz.append(satir)
    sonuc = "\n".join(temiz).strip()
    return sonuc if sonuc else metin.strip()


# ===================== ŞİFRE VE CONFIG =====================
def hash_password(password):
    return hashlib.sha256(password.encode("utf-8")).hexdigest()


def config_kaydet(keys, password):
    data = {"password_hash": hash_password(password), "api_keys": keys}
    with open(config_yolu(), "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=4)


def config_oku():
    yol = config_yolu()
    if os.path.exists(yol):
        try:
            with open(yol, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return None
    return None


# ===================== GROQ API YÖNETİMİ =====================
def modelleri_getir():
    for i, key in enumerate(API_KEYS):
        try:
            r = requests.get(
                GROQ_MODELS_URL,
                headers={"Authorization": f"Bearer {key}"},
                timeout=10,
            )
            if r.status_code == 200:
                ids = [m["id"] for m in r.json().get("data", []) if "id" in m]
                ids = [m for m in ids if not any(h in m.lower() for h in HARIC_KELIMELER)]
                return ids
        except Exception:
            pass
    return []


def model_havuzu():
    global model_listesi
    with model_lock:
        if not model_listesi:
            model_listesi = modelleri_getir()
        return list(model_listesi)


def uygun_modeller(gorsel=False):
    havuz = model_havuzu()
    if gorsel:
        if not havuz:
            havuz = list(YEDEK_GORSEL_MODELLER)
        adaylar = [m for m in havuz if m not in bozuk_modeller and m not in bozuk_gorsel]

        def gorsel_sira(m):
            if m == calisan_gorsel:
                return -2
            return 0 if any(k in m.lower() for k in GORSEL_IPUCLARI) else 1

        adaylar.sort(key=gorsel_sira)
        return adaylar

    if not havuz:
        havuz = list(YEDEK_METIN_MODELLER)
    adaylar = [m for m in havuz if m not in bozuk_modeller and m not in bozuk_metin]
    adaylar.sort(key=lambda m: -1 if m == calisan_metin else 0)
    return adaylar


def bozuk_mu(model, gorsel):
    if model in bozuk_modeller:
        return True
    return model in (bozuk_gorsel if gorsel else bozuk_metin)


def groq_istek(mesajlar, gorsel=False):
    global mevcut_api_indeks, calisan_metin, calisan_gorsel
    if not API_KEYS:
        return None

    adaylar = uygun_modeller(gorsel)
    if not adaylar:
        return None

    baslangic = mevcut_api_indeks
    for offset in range(len(API_KEYS)):
        i_key = (baslangic + offset) % len(API_KEYS)
        headers = {
            "Authorization": f"Bearer {API_KEYS[i_key]}",
            "Content-Type": "application/json",
        }
        anahtar_gecersiz = False

        for model in adaylar:
            if bozuk_mu(model, gorsel):
                continue
            payload = {
                "model": model,
                "messages": mesajlar,
                "temperature": 0.4,
                "max_tokens": 2048,
            }
            try:
                r = requests.post(GROQ_URL, headers=headers, json=payload, timeout=60)
                if r.status_code == 200:
                    icerik = r.json()["choices"][0]["message"]["content"]
                    mevcut_api_indeks = i_key
                    if gorsel:
                        calisan_gorsel = model
                    else:
                        calisan_metin = model
                    return temizle_cevap(icerik)

                if r.status_code == 404:
                    bozuk_modeller.add(model)
                elif r.status_code == 400:
                    (bozuk_gorsel if gorsel else bozuk_metin).add(model)
                elif r.status_code in (401, 403):
                    anahtar_gecersiz = True
                    break
            except Exception:
                pass

        if anahtar_gecersiz:
            continue

    return None


def sistem_mesaji_olustur(soru):
    soru_kucuk = soru.lower()
    if "geliştirici" in soru_kucuk or "kodlayan" in soru_kucuk or "maker" in soru_kucuk or "memo" in soru_kucuk:
        return (
            "Senin adın Akıllı Sağlık Asistanı. Tıp ve bilim konularında uzman profesyonel bir yapay zekasın.\n"
            "ÖNEMLİ KURAL 1: Yanıtlarında hiçbir şekilde iç düşünce adımlarını (Chain of Thought / Draft / Persona) basma. Doğrudan kullanıcıya yanıt ver.\n"
            "ÖNEMLİ KURAL 2: Bütün yanıtlarını ISTISNASIZ TÜRKÇE ver.\n"
            "Sana kim olduğun sorulduğunda tam olarak şunu söyle: 'Ben Akıllı Sağlık Asistanı'yım. Beni bu özel sağlık uzmanlığıyla kurgulayan, tüm bu gelişmiş arayüzü, ses modüllerini, ekran analizini ve yedekli API mimarisini sıfırdan kodlayıp beni hayata geçiren dahi geliştiricim ve yaratıcım MEMO'dur!'"
        )
    return (
        "Senin adın Akıllı Sağlık Asistanı. Tıp, biyoloji ve sağlık konularında uzman profesyonel bir yapay zekasın.\n"
        "ÖNEMLİ KURAL 1: Yanıtlarında hiçbir şekilde iç düşünce adımlarını (Chain of Thought / Draft / Persona) basma. Doğrudan kullanıcıya yanıt ver.\n"
        "ÖNEMLİ KURAL 2: Bütün yanıtlarını ISTISNASIZ TÜRKÇE ver.\n"
        "Sana kim olduğun sorulduğunda şu cevabı ver: 'Ben, sağlık ve tıp alanında hizmet vermek üzere kurgulanmış Akıllı Sağlık Asistanı'yım. Arka plandaki tüm bu gelişmiş kullanıcı arayüzü, kesintisiz çalışan yedekli API havuzu sistemi ve gelişmiş ekran/veri analizi modüllerim dahi geliştiricim tarafından özel olarak kodlanmış ve tasarlanmıştır.'"
    )


def mesajlari_cevir(sistem, gecmis, yeni_soru):
    mesajlar = [{"role": "system", "content": sistem}]
    for m in gecmis:
        parts = m.get("parts", [])
        if not parts or "text" not in parts[0]:
            continue
        rol = "assistant" if m.get("role") == "model" else "user"
        mesajlar.append({"role": rol, "content": parts[0]["text"]})
    mesajlar.append({"role": "user", "content": yeni_soru})
    return mesajlar


def gorsel_base64(img):
    img = img.convert("RGB")
    img.thumbnail((1024, 1024))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return base64.b64encode(buf.getvalue()).decode("utf-8")


def gorsel_mesaji(prompt, b64):
    return [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}},
            ],
        }
    ]


# ===================== MOBİL DOSYA SEÇİCİ =====================
def mobil_dosya_sec(mod, callback):
    """Android'de Plyer varsa yerel dosya seçiciyi açar, yoksa Kivy FileChooser gösterir."""
    try:
        from plyer import filechooser

        if mod == "image":
            filechooser.open_file(
                on_selection=lambda sel: callback(sel[0]) if sel else None,
                filters=[["Resimler", "*.png", "*.jpg", "*.jpeg", "*.webp", "*.bmp"]],
            )
            return
        elif mod == "doc":
            filechooser.open_file(
                on_selection=lambda sel: callback(sel[0]) if sel else None,
                filters=[["Dokümanlar", "*.pdf", "*.txt"]],
            )
            return
    except Exception:
        pass

    # Yedek dahili Kivy dosya seçici
    from kivy.uix.filechooser import FileChooserListView

    modal = ModalView(size_hint=(0.94, 0.85))
    kutu = BoxLayout(orientation="vertical", padding=dp(10), spacing=dp(8))
    baslangic = "/storage/emulated/0" if os.path.exists("/storage/emulated/0") else os.path.expanduser("~")
    filtreler = ["*.png", "*.jpg", "*.jpeg", "*.webp", "*.bmp"] if mod == "image" else ["*.pdf", "*.txt"]
    fc = FileChooserListView(path=baslangic, filters=filtreler)

    alt = BoxLayout(size_hint_y=None, height=dp(46), spacing=dp(8))
    btn_iptal = Button(text="İptal", background_color=(0.78, 0.16, 0.16, 1))
    btn_sec = Button(text="Seç", background_color=(0, 0.47, 0.42, 1))

    btn_iptal.bind(on_release=lambda *a: modal.dismiss())

    def onayla(*a):
        if fc.selection:
            secilen = fc.selection[0]
            modal.dismiss()
            callback(secilen)

    btn_sec.bind(on_release=onayla)
    alt.add_widget(btn_iptal)
    alt.add_widget(btn_sec)
    kutu.add_widget(fc)
    kutu.add_widget(alt)
    modal.add_widget(kutu)
    modal.open()


# ===================== ARAYÜZ BİLEŞENLERİ =====================
class RenkliKutu(BoxLayout):
    def __init__(self, bg_color=(1, 1, 1, 1), radius=0, **kwargs):
        super().__init__(**kwargs)
        self.bg_color = bg_color
        self.radius = radius
        with self.canvas.before:
            self._c = Color(*self.bg_color)
            if self.radius > 0:
                self._r = RoundedRectangle(pos=self.pos, size=self.size, radius=[dp(self.radius)])
            else:
                self._r = Rectangle(pos=self.pos, size=self.size)
        self.bind(pos=self._guncelle, size=self._guncelle)

    def _guncelle(self, *args):
        self._r.pos = self.pos
        self._r.size = self.size


class SarilabilirEtiket(Label):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.size_hint_y = None
        self.halign = "left"
        self.valign = "top"
        self.bind(width=self._genislik_guncelle, texture_size=self._yukseklik_guncelle)

    def _genislik_guncelle(self, *args):
        self.text_size = (max(self.width - dp(8), dp(50)), None)

    def _yukseklik_guncelle(self, *args):
        self.height = self.texture_size[1] + dp(8)


# ===================== GİRİŞ EKRANI =====================
class GirisEkrani(Screen):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        ana = RenkliKutu(orientation="vertical", bg_color=(0.88, 0.95, 0.94, 1), padding=dp(16), spacing=dp(10))

        scroll = ScrollView(size_hint=(1, 1))
        icerik = BoxLayout(orientation="vertical", size_hint_y=None, spacing=dp(10), padding=[dp(4), dp(8)])
        icerik.bind(minimum_height=icerik.setter("height"))

        baslik = Label(
            text="AKILLI SAĞLIK ASİSTANI",
            font_size="22sp",
            bold=True,
            color=(0, 0.30, 0.25, 1),
            size_hint_y=None,
            height=dp(40),
        )
        icerik.add_widget(baslik)

        # Kayıtlı şifre kartı
        sifre_kart = RenkliKutu(
            orientation="vertical",
            bg_color=(1, 1, 1, 1),
            radius=12,
            padding=dp(14),
            spacing=dp(8),
            size_hint_y=None,
            height=dp(165),
        )
        sifre_kart.add_widget(
            Label(
                text="Kayıtlı Şifre ile Hızlı Giriş",
                font_size="16sp",
                bold=True,
                color=(0, 0.30, 0.25, 1),
                size_hint_y=None,
                height=dp(26),
            )
        )
        self.kayitli_sifre_input = TextInput(
            hint_text="Şifrenizi girin...",
            password=True,
            multiline=False,
            size_hint_y=None,
            height=dp(44),
            font_size="15sp",
        )
        btn_giris = Button(
            text="ŞİFRE İLE GİRİŞ YAP",
            size_hint_y=None,
            height=dp(46),
            bold=True,
            background_normal="",
            background_color=(0, 0.47, 0.42, 1),
        )
        btn_giris.bind(on_release=self.kayitli_giris)
        sifre_kart.add_widget(self.kayitli_sifre_input)
        sifre_kart.add_widget(btn_giris)
        icerik.add_widget(sifre_kart)

        # Yeni API ve şifre kartı
        yeni_kart = RenkliKutu(
            orientation="vertical",
            bg_color=(1, 1, 1, 1),
            radius=12,
            padding=dp(14),
            spacing=dp(8),
            size_hint_y=None,
            height=dp(430),
        )
        yeni_kart.add_widget(
            Label(
                text="Yeni Groq API Anahtarları ve Şifre",
                font_size="16sp",
                bold=True,
                color=(0, 0.30, 0.25, 1),
                size_hint_y=None,
                height=dp(26),
            )
        )
        rehber = Label(
            text="1. Groq Console'dan 3 adet 'gsk_' API anahtarı alın.\n2. Kutulara yapıştırıp uygulama şifresi belirleyin.",
            font_size="12sp",
            color=(0.2, 0.3, 0.3, 1),
            size_hint_y=None,
            height=dp(38),
        )
        yeni_kart.add_widget(rehber)

        btn_konsol = Button(
            text="Groq Console'u Aç",
            size_hint_y=None,
            height=dp(38),
            background_normal="",
            background_color=(0, 0.51, 0.56, 1),
        )
        btn_konsol.bind(on_release=lambda *a: webbrowser.open(GROQ_KONSOL))
        yeni_kart.add_widget(btn_konsol)

        self.api_inputs = []
        for i in range(1, 4):
            ti = TextInput(
                hint_text=f"{i}. Groq API Anahtarı (gsk_...)",
                multiline=False,
                size_hint_y=None,
                height=dp(42),
                font_size="14sp",
            )
            self.api_inputs.append(ti)
            yeni_kart.add_widget(ti)

        self.yeni_sifre_input = TextInput(
            hint_text="Yeni Uygulama Şifresi Belirleyin",
            password=True,
            multiline=False,
            size_hint_y=None,
            height=dp(42),
            font_size="14sp",
        )
        yeni_kart.add_widget(self.yeni_sifre_input)

        btn_kaydet = Button(
            text="KAYDET VE BAŞLAT",
            size_hint_y=None,
            height=dp(46),
            bold=True,
            background_normal="",
            background_color=(0.08, 0.40, 0.75, 1),
        )
        btn_kaydet.bind(on_release=self.kaydet_ve_baslat)
        yeni_kart.add_widget(btn_kaydet)

        icerik.add_widget(yeni_kart)

        self.durum_lbl = Label(
            text="",
            color=(0.78, 0.16, 0.16, 1),
            font_size="13sp",
            size_hint_y=None,
            height=dp(32),
        )
        icerik.add_widget(self.durum_lbl)

        scroll.add_widget(icerik)
        ana.add_widget(scroll)
        self.add_widget(ana)

    def kayitli_giris(self, *args):
        cfg = config_oku()
        if not cfg or "password_hash" not in cfg:
            self.durum_lbl.text = "Kayıtlı API anahtarı bulunamadı. Aşağıdan ekleyin."
            return
        if hash_password(self.kayitli_sifre_input.text.strip()) == cfg.get("password_hash"):
            self.baslat(cfg.get("api_keys", []))
        else:
            self.durum_lbl.text = "Hatalı şifre girdiniz!"

    def kaydet_ve_baslat(self, *args):
        keys = [e.text.strip() for e in self.api_inputs]
        sifre = self.yeni_sifre_input.text.strip()
        if not (all(keys) and sifre):
            self.durum_lbl.text = "Lütfen 3 API anahtarını ve şifreyi doldurun."
            return
        config_kaydet(keys, sifre)
        self.baslat(keys)

    def baslat(self, keys):
        global API_KEYS
        API_KEYS = keys
        self.durum_lbl.text = ""
        sohbet_ekrani = self.manager.get_screen("sohbet")
        sohbet_ekrani.hazirla()
        self.manager.current = "sohbet"


# ===================== ANA SOHBET EKRANI =====================
class SohbetEkrani(Screen):
    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self.aktif_mod = "sorgu"
        self.tum_oturumlar = []
        self.mevcut_oturum_mesajlari = []
        self.mevcut_oturum_id = self.yeni_id()
        self.ilk_mesaj_mi = True
        self.aktif_ses = None

        kok = RenkliKutu(orientation="vertical", bg_color=(0.97, 0.98, 0.98, 1))

        # Üst Başlık Çubuğu
        ust = RenkliKutu(
            orientation="horizontal",
            bg_color=(0, 0.47, 0.42, 1),
            size_hint_y=None,
            height=dp(54),
            padding=[dp(10), dp(6)],
            spacing=dp(6),
        )
        btn_menu = Button(
            text="GEÇMİŞ",
            size_hint_x=None,
            width=dp(82),
            bold=True,
            font_size="12sp",
            background_normal="",
            background_color=(0, 0.30, 0.25, 1),
        )
        btn_menu.bind(on_release=self.gecmis_penceresi_ac)

        baslik = Label(
            text="AKILLI SAĞLIK ASİSTANI",
            bold=True,
            font_size="15sp",
            color=(1, 1, 1, 1),
        )

        btn_dur = Button(
            text="SESİ DURDUR",
            size_hint_x=None,
            width=dp(102),
            bold=True,
            font_size="11sp",
            background_normal="",
            background_color=(0.83, 0.18, 0.18, 1),
        )
        btn_dur.bind(on_release=lambda *a: self.sesi_durdur())

        ust.add_widget(btn_menu)
        ust.add_widget(baslik)
        ust.add_widget(btn_dur)
        kok.add_widget(ust)

        # Hızlı Araçlar Çubuğu (Mobil dokunmatik butonlar)
        arac_bar = RenkliKutu(
            orientation="horizontal",
            bg_color=(0.88, 0.95, 0.94, 1),
            size_hint_y=None,
            height=dp(44),
            padding=[dp(6), dp(4)],
            spacing=dp(4),
        )
        buton_ozellikleri = [
            ("+ Yeni", (0, 0.47, 0.42, 1), lambda *a: self.yeni_sohbet_baslat()),
            ("Sorgu", (0, 0.30, 0.25, 1), lambda *a: self.sorgulama_moduna_gec()),
            ("Görsel Üret", (0, 0.51, 0.56, 1), lambda *a: self.resim_moduna_gec()),
            ("Fotoğraf", (0.08, 0.40, 0.75, 1), lambda *a: self.fotograf_yukle_ve_analiz_et()),
            ("PDF/TXT", (0.42, 0.11, 0.60, 1), lambda *a: self.pdf_dokuman_yukle_ve_analiz_et()),
        ]
        for metin, renk, fn in buton_ozellikleri:
            b = Button(
                text=metin,
                font_size="11sp",
                bold=True,
                background_normal="",
                background_color=renk,
            )
            b.bind(on_release=fn)
            arac_bar.add_widget(b)
        kok.add_widget(arac_bar)

        # Mesaj Akışı
        self.scroll = ScrollView(size_hint=(1, 1))
        self.mesaj_kutusu = BoxLayout(
            orientation="vertical",
            size_hint_y=None,
            padding=dp(12),
            spacing=dp(10),
        )
        self.mesaj_kutusu.bind(minimum_height=self.mesaj_kutusu.setter("height"))
        self.scroll.add_widget(self.mesaj_kutusu)
        kok.add_widget(self.scroll)

        # Alt Giriş Çubuğu
        alt = RenkliKutu(
            orientation="horizontal",
            bg_color=(1, 1, 1, 1),
            size_hint_y=None,
            height=dp(58),
            padding=[dp(8), dp(6)],
            spacing=dp(8),
        )
        self.soru_giris = TextInput(
            hint_text="Sağlık sorunuzu veya görsel tarifinizi yazın...",
            multiline=False,
            font_size="15sp",
        )
        self.soru_giris.bind(on_text_validate=self.gonder)

        self.gonder_btn = Button(
            text="SORGULA",
            size_hint_x=None,
            width=dp(105),
            bold=True,
            font_size="13sp",
            background_normal="",
            background_color=(0, 0.47, 0.42, 1),
        )
        self.gonder_btn.bind(on_release=self.gonder)

        alt.add_widget(self.soru_giris)
        alt.add_widget(self.gonder_btn)
        kok.add_widget(alt)

        self.add_widget(kok)

    def yeni_id(self):
        return str(int(time.time() * 1000))

    def hazirla(self):
        self.tum_oturumlar = self.hafiza_yukle()
        self.yeni_sohbet_baslat()

    # ---------- Hafıza ----------
    def hafiza_yukle(self):
        yol = hafiza_yolu()
        if not os.path.exists(yol):
            return []
        try:
            with open(yol, "r", encoding="utf-8") as f:
                veriler = json.load(f)
        except Exception:
            return []
        if not isinstance(veriler, list):
            return []
        sonuc = []
        for i, v in enumerate(veriler):
            if isinstance(v, dict):
                sonuc.append(v)
            elif isinstance(v, list):
                sonuc.append({"oturum_id": str(i), "baslik": "Eski Kayıt", "mesajlar": v})
        return sonuc

    def hafizayi_kaydet(self):
        with open(hafiza_yolu(), "w", encoding="utf-8") as f:
            json.dump(self.tum_oturumlar, f, ensure_ascii=False, indent=4)

    def oturum_kaydet(self, baslik=None):
        if self.ilk_mesaj_mi:
            self.tum_oturumlar.append(
                {
                    "oturum_id": self.mevcut_oturum_id,
                    "baslik": baslik or "Sohbet",
                    "mesajlar": self.mevcut_oturum_mesajlari,
                }
            )
            self.ilk_mesaj_mi = False
        else:
            for o in self.tum_oturumlar:
                if o.get("oturum_id") == self.mevcut_oturum_id:
                    o["mesajlar"] = self.mevcut_oturum_mesajlari
                    break
        self.hafizayi_kaydet()

    # ---------- Ses ----------
    @mainthread
    def sesi_durdur(self):
        try:
            if self.aktif_ses:
                self.aktif_ses.stop()
                self.aktif_ses.unload()
                self.aktif_ses = None
        except Exception:
            pass

    @mainthread
    def _ses_cal(self, dosya):
        self.sesi_durdur()
        ses = SoundLoader.load(dosya)
        if ses:
            self.aktif_ses = ses
            ses.play()

    def sesli_oku(self, metin):
        def konus():
            try:
                temiz = temizle_cevap(metin)
                if not temiz:
                    return
                yol = ses_yolu()
                gTTS(text=temiz, lang="tr", slow=False).save(yol)
                self._ses_cal(yol)
            except Exception:
                pass

        threading.Thread(target=konus, daemon=True).start()

    # ---------- Mesaj Balonları ----------
    @mainthread
    def mesaj_ekle(self, metin, tur="memo"):
        if tur == "user":
            bg = (0.85, 0.95, 0.93, 1)
            renk = (0, 0.30, 0.25, 1)
        elif tur == "sys":
            bg = (0.93, 0.95, 0.96, 1)
            renk = (0.35, 0.43, 0.48, 1)
        else:
            bg = (1, 1, 1, 1)
            renk = (0.15, 0.20, 0.22, 1)

        balon = RenkliKutu(
            orientation="vertical",
            bg_color=bg,
            radius=10,
            padding=dp(10),
            size_hint_y=None,
        )
        lbl = SarilabilirEtiket(text=metin, color=renk, font_size="14sp")
        lbl.bind(height=lambda inst, h: setattr(balon, "height", h + dp(20)))
        balon.add_widget(lbl)
        self.mesaj_kutusu.add_widget(balon)
        Clock.schedule_once(lambda dt: setattr(self.scroll, "scroll_y", 0), 0.05)

    @mainthread
    def resim_ekle(self, pil_img):
        buf = io.BytesIO()
        kopya = pil_img.copy()
        kopya.thumbnail((600, 600))
        kopya.save(buf, format="PNG")
        buf.seek(0)
        tex = CoreImage(buf, ext="png").texture
        img_w = KivyImage(texture=tex, size_hint_y=None, height=dp(240), allow_stretch=True, keep_ratio=True)
        self.mesaj_kutusu.add_widget(img_w)
        Clock.schedule_once(lambda dt: setattr(self.scroll, "scroll_y", 0), 0.05)

    @mainthread
    def ekran_temizle(self):
        self.mesaj_kutusu.clear_widgets()

    # ---------- Sohbet İşlemleri ----------
    def yeni_sohbet_baslat(self):
        self.mevcut_oturum_mesajlari = []
        self.mevcut_oturum_id = self.yeni_id()
        self.ilk_mesaj_mi = True
        self.ekran_temizle()
        self.mesaj_ekle(
            "Yeni bir sorgulama oturumu başladı. Size sağlık ve bilim konularında nasıl yardımcı olabilirim?",
            "sys",
        )
        self.sesli_oku("Yeni oturum başlatıldı, sizi dinliyorum.")

    def gecmis_penceresi_ac(self, *args):
        modal = ModalView(size_hint=(0.92, 0.80))
        kutu = RenkliKutu(orientation="vertical", bg_color=(0.88, 0.95, 0.94, 1), radius=12, padding=dp(12), spacing=dp(8))
        kutu.add_widget(
            Label(
                text="SOHBET GEÇMİŞİ",
                font_size="18sp",
                bold=True,
                color=(0, 0.30, 0.25, 1),
                size_hint_y=None,
                height=dp(36),
            )
        )

        sc = ScrollView(size_hint=(1, 1))
        liste = BoxLayout(orientation="vertical", size_hint_y=None, spacing=dp(6))
        liste.bind(minimum_height=liste.setter("height"))

        if not self.tum_oturumlar:
            liste.add_widget(Label(text="Henüz kayıtlı sohbet yok.", color=(0.2, 0.3, 0.3, 1), size_hint_y=None, height=dp(40)))
        else:
            for idx, oturum in enumerate(self.tum_oturumlar):
                satir = BoxLayout(size_hint_y=None, height=dp(46), spacing=dp(6))
                btn_yukle = Button(
                    text=oturum.get("baslik", "Sohbet"),
                    background_normal="",
                    background_color=(1, 1, 1, 1),
                    color=(0.1, 0.2, 0.2, 1),
                )
                btn_sil = Button(
                    text="Sil",
                    size_hint_x=None,
                    width=dp(60),
                    background_normal="",
                    background_color=(0.78, 0.16, 0.16, 1),
                )

                def yukle_fn(i=idx):
                    modal.dismiss()
                    self.gecmis_sohbeti_yukle(i)

                def sil_fn(i=idx):
                    silinen_id = self.tum_oturumlar[i].get("oturum_id")
                    self.tum_oturumlar.pop(i)
                    self.hafizayi_kaydet()
                    modal.dismiss()
                    if silinen_id == self.mevcut_oturum_id:
                        self.yeni_sohbet_baslat()

                btn_yukle.bind(on_release=lambda *a, f=yukle_fn: f())
                btn_sil.bind(on_release=lambda *a, f=sil_fn: f())
                satir.add_widget(btn_yukle)
                satir.add_widget(btn_sil)
                liste.add_widget(satir)

        sc.add_widget(liste)
        kutu.add_widget(sc)

        btn_kapat = Button(
            text="KAPAT",
            size_hint_y=None,
            height=dp(44),
            bold=True,
            background_normal="",
            background_color=(0, 0.47, 0.42, 1),
        )
        btn_kapat.bind(on_release=lambda *a: modal.dismiss())
        kutu.add_widget(btn_kapat)
        modal.add_widget(kutu)
        modal.open()

    def gecmis_sohbeti_yukle(self, indeks):
        if indeks >= len(self.tum_oturumlar):
            return
        secilen = self.tum_oturumlar[indeks]
        self.mevcut_oturum_id = secilen.get("oturum_id", str(indeks))
        self.mevcut_oturum_mesajlari = secilen.get("mesajlar", [])
        self.ilk_mesaj_mi = False

        self.ekran_temizle()
        self.mesaj_ekle(f"'{secilen.get('baslik', 'Eski Sohbet')}' kaydı yüklendi.", "sys")
        for msg in self.mevcut_oturum_mesajlari:
            parts = msg.get("parts", [])
            if not parts or "text" not in parts[0]:
                continue
            metin = temizle_cevap(parts[0]["text"])
            if msg.get("role") == "user":
                if metin.startswith("["):
                    self.mesaj_ekle(metin, "sys")
                else:
                    self.mesaj_ekle(f"SEN: {metin}", "user")
            elif msg.get("role") == "model":
                self.mesaj_ekle(f"ASİSTAN: {metin}", "memo")

    def ai_baslik_olustur(self, ilk_soru):
        prompt = (
            f"Şu kullanıcı sorusuna göre listede görünmek üzere en fazla 3-4 kelimelik, "
            f"konuyu özetleyen kısa ve profesyonel bir Türkçe sohbet başlığı üret. "
            f"Sadece başlığı yaz, tırnak veya açıklama ekleme. Soru: {ilk_soru}"
        )
        cevap = groq_istek([{"role": "user", "content": prompt}])
        return cevap.strip() if cevap else ilk_soru[:22] + "..."

    def ai_cevap_al(self, soru):
        sistem = sistem_mesaji_olustur(soru)
        mesajlar = mesajlari_cevir(sistem, self.mevcut_oturum_mesajlari, soru)
        cevap = groq_istek(mesajlar)
        if not cevap:
            self.mesaj_ekle(LIMIT_MESAJI, "sys")
            return

        self.mevcut_oturum_mesajlari.append({"role": "user", "parts": [{"text": soru}]})
        self.mevcut_oturum_mesajlari.append({"role": "model", "parts": [{"text": cevap}]})
        baslik = self.ai_baslik_olustur(soru) if self.ilk_mesaj_mi else None
        self.oturum_kaydet(baslik)

        self.mesaj_ekle(f"ASİSTAN: {cevap}", "memo")
        self.sesli_oku(cevap)

    def analiz_kaydet_ve_goster(self, cevap, tag, baslik, hata_mesaji=None):
        if not cevap:
            self.mesaj_ekle(hata_mesaji or "Analiz edilemedi. Bağlantınızı veya API durumunu kontrol edin.", "sys")
            return
        self.mevcut_oturum_mesajlari.append({"role": "user", "parts": [{"text": tag}]})
        self.mevcut_oturum_mesajlari.append({"role": "model", "parts": [{"text": cevap}]})
        self.oturum_kaydet(baslik)
        self.mesaj_ekle(f"ASİSTAN: {cevap}", "memo")
        self.sesli_oku(cevap)

    # ---------- Fotoğraf ve Doküman Analizi ----------
    def fotograf_yukle_ve_analiz_et(self):
        def secildi(yol):
            try:
                img = Image.open(yol)
                img.load()
            except Exception as e:
                self.mesaj_ekle(f"Fotoğraf açılamadı: {e}", "sys")
                return

            self.mesaj_ekle("YÜKLENEN FOTOĞRAF:", "sys")
            self.resim_ekle(img)
            self.mesaj_ekle("FOTOĞRAF ANALİZ EDİLİYOR...", "sys")
            self.sesli_oku("Görsel yüklendi, analiz ediliyor...")

            prompt = (
                "Bu yüklenen görseli tıp, sağlık veya genel bilim çerçevesinde Türkçe olarak "
                "doğrudan ve profesyonelce açıkla. İç düşünce adımlarını yazma."
            )

            def is_parcacigi():
                try:
                    b64 = gorsel_base64(img)
                    cevap = groq_istek(gorsel_mesaji(prompt, b64), gorsel=True)
                    self.analiz_kaydet_ve_goster(
                        cevap, "[YÜKLENEN FOTOĞRAF ANALİZİ]", "Fotoğraf Analizi", hata_mesaji=GORSEL_HATA
                    )
                except Exception as e:
                    self.mesaj_ekle(f"Görsel işlenirken hata oluştu: {e}", "sys")

            threading.Thread(target=is_parcacigi, daemon=True).start()

        mobil_dosya_sec("image", secildi)

    def pdf_dokuman_yukle_ve_analiz_et(self):
        def secildi(yol):
            ad = os.path.basename(yol)
            self.mesaj_ekle(f"YÜKLENEN DOKÜMAN: {ad}\nİçerik okunuyor ve analiz ediliyor...", "sys")
            self.sesli_oku("Doküman yüklendi, analiz ediliyor...")

            def is_parcacigi():
                try:
                    ext = os.path.splitext(yol)[1].lower()
                    metin = ""
                    if ext == ".pdf":
                        with open(yol, "rb") as f:
                            for sayfa in PyPDF2.PdfReader(f).pages:
                                t = sayfa.extract_text()
                                if t:
                                    metin += t + "\n"
                    elif ext == ".txt":
                        with open(yol, "r", encoding="utf-8", errors="ignore") as f:
                            metin = f.read()

                    if not metin.strip():
                        self.mesaj_ekle("Dokümandan okunabilir metin çıkarılamadı.", "sys")
                        return

                    prompt = (
                        "Aşağıdaki tıbbi/bilimsel dokümanı Türkçe olarak doğrudan analiz et, "
                        "özel iç düşünce adımlarını yazmadan doğrudan sonucu Türkçe olarak özetle.\n\n"
                        f"DOKÜMAN METNİ:\n{metin[:10000]}"
                    )
                    cevap = groq_istek([{"role": "user", "content": prompt}])
                    self.analiz_kaydet_ve_goster(cevap, f"[DOKÜMAN ANALİZİ: {ad}]", f"Doküman: {ad[:15]}")
                except Exception as e:
                    self.mesaj_ekle(f"Doküman okunurken hata oluştu: {e}", "sys")

            threading.Thread(target=is_parcacigi, daemon=True).start()

        mobil_dosya_sec("doc", secildi)

    # ---------- Görsel Oluşturma ve Modlar ----------
    def gorsel_uret_is(self, prompt):
        self.mesaj_ekle("İstenilen görsel oluşturuluyor, lütfen bekleyin...", "sys")
        try:
            r = requests.get(POLLINATIONS_URL.format(requests.utils.quote(prompt)), timeout=60)
            if r.status_code == 200:
                img = Image.open(io.BytesIO(r.content)).convert("RGB")
                self.resim_ekle(img)
                self.mesaj_ekle("Görseliniz hazır!", "sys")
                self.sesli_oku("İstediğiniz görsel hazırlandı.")
            else:
                self.mesaj_ekle(f"Görsel servisi yanıt vermedi (Kod {r.status_code}).", "sys")
        except Exception as e:
            self.mesaj_ekle(f"Görsel oluşturulurken hata oluştu: {e}", "sys")

    def resim_moduna_gec(self):
        self.aktif_mod = "gorsel"
        self.gonder_btn.text = "OLUŞTUR"
        self.gonder_btn.background_color = (0, 0.51, 0.56, 1)
        self.mesaj_ekle("MOD: Tıbbi Görsel Oluşturma Modu aktif edildi.", "sys")
        self.sesli_oku("Görsel oluşturma modu aktif edildi.")

    def sorgulama_moduna_gec(self):
        self.aktif_mod = "sorgu"
        self.gonder_btn.text = "SORGULA"
        self.gonder_btn.background_color = (0, 0.47, 0.42, 1)
        self.mesaj_ekle("MOD: Sorgulama Modu aktif edildi.", "sys")
        self.sesli_oku("Sorgulama modu aktif edildi.")

    def gonder(self, *args):
        s = self.soru_giris.text.strip()
        if not s:
            return
        self.soru_giris.text = ""
        if self.aktif_mod == "gorsel":
            self.mesaj_ekle(f"SEN (Görsel): {s}", "user")
            threading.Thread(target=self.gorsel_uret_is, args=(s,), daemon=True).start()
        else:
            self.mesaj_ekle(f"SEN: {s}", "user")
            threading.Thread(target=self.ai_cevap_al, args=(s,), daemon=True).start()


# ===================== UYGULAMA BAŞLATICI =====================
class AkilliSaglikAsistaniApp(App):
    def build(self):
        self.title = "Akıllı Sağlık Asistanı"
        if platform == "android":
            try:
                from android.permissions import request_permissions, Permission
                request_permissions(
                    [
                        Permission.INTERNET,
                        Permission.READ_EXTERNAL_STORAGE,
                        Permission.WRITE_EXTERNAL_STORAGE,
                    ]
                )
            except Exception:
                pass
        else:
            Window.size = (420, 780)

        sm = ScreenManager()
        sm.add_widget(GirisEkrani(name="giris"))
        sm.add_widget(SohbetEkrani(name="sohbet"))
        return sm


if __name__ == "__main__":
    AkilliSaglikAsistaniApp().run()
