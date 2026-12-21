#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Input otomatis CKG Sekolah (SATUSEHAT) dari bersih.csv  -- VERSI 2

Perubahan dari versi 1:
  - temukan_tab: bila pencarian NIK sudah menyisakan SATU tombol Mulai, baris itu
    dipercaya dan diklik (identitas tetap diverifikasi di halaman detail lewat
    identitas_halaman). Pencarian ulang hanya bila ada banyak baris tapi tak ada
    yang cocok.
  - Teks baris yang dicetak diperpanjang (200 karakter) untuk memudahkan diagnosis.

Login dilakukan MANUAL (ada captcha). Skrip tidak menyimpan email/kata sandi.

Contoh pemakaian:
  # 1) Uji tanpa mengubah data: hanya cek posisi siswa (tab) di web
  python ckg_input.py hasil/bersih.csv --fase b --nik 3307150000000001 --dry-run

  # 2) Satu siswa sungguhan, berhenti dulu sebelum "Selesaikan Layanan"
  python ckg_input.py hasil/bersih.csv --fase b --nik 3307150000000001 --tanya-sebelum-selesai

  # 3) Satu kelas, maksimal 5 siswa
  python ckg_input.py hasil/bersih.csv --fase b --sekolah "SD NEGERI 1 DEPOK" --kelas 1 --maks 5

  # 4) Pendaftaran (Fase A), maksimal 3 siswa
  python ckg_input.py hasil/bersih.csv --fase a --maks 3

Hasil per siswa dicatat di log_input.csv. Jalankan ulang aman: siswa yang sudah
berstatus akhir (TERDAFTAR/SUDAH_TERDAFTAR/SELESAI/CLEAR) dilewati.
"""
import argparse
import csv
import re
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

BASE = "https://sehatindonesiaku.kemkes.go.id"
URL_PROFIL = BASE + "/profile"
URL_DAFTAR = BASE + "/ckg-pendaftaran-anak-sekolah"
URL_PELAYANAN = BASE + "/ckg-pelayanan-sekolah"
PULIH = {"url": URL_PELAYANAN}      # halaman tujuan saat refresh (diatur per fase)
PROFIL_DIR = "profil_browser"      # menyimpan sesi browser antar-jalankan
LOG_FILE = "log_input.csv"
GAGAL_DIR = "gagal"
TIMEOUT = 15_000
JEDA = 1.0                          # detik antar siswa

# --- selektor yang ditebak dari rekaman; ubah di sini bila web berbeda ---
SEL_BAGIAN = '[id^="rowfrm"], [id^="row-FRM"]'
SEL_PERTANYAAN = ".sd-question"
SEL_JUDUL = ".sd-element__title, .sd-question__title, h5"
# -------------------------------------------------------------------------

SKIP = "SKIP"                       # data CSV kosong -> seluruh bagian tidak dikirim
BOLEH_KOSONG = "BOLEH_KOSONG"       # pertanyaan opsional, dibiarkan kosong
STATUS_AKHIR = {"a": {"TERDAFTAR", "SUDAH_TERDAFTAR", "SUDAH_TERDAFTAR_SEKOLAH", "SUDAH_TERDAFTAR_UMUM",
                "DATA_TIDAK_VALID", "NIK_TIDAK_ADA_DUKCAPIL"},
                "b": {"SELESAI", "CLEAR", "SELESAI_SEBELUMNYA", "TIDAK_DITEMUKAN", "BELUM_TERDAFTAR"}}
TAK_TERDAFTAR = {"DATA_TIDAK_VALID", "NIK_TIDAK_ADA_DUKCAPIL", "SUDAH_TERDAFTAR_UMUM", "PERLU_MANUAL"}
BAGIAN_BERMASALAH = {"TAK_DIKENAL", "GAGAL_KIRIM", "FORM_TIDAK_TERBACA", "ERROR"}


# ===================== aturan jawaban (fungsi murni, bisa diuji) =====================
def norm(s):
    return re.sub(r"\s+", " ", (s or "").strip())


def ada(s):
    return bool(norm(s))


def cocok(opsi, target):
    t = norm(target).lower()
    for o in opsi:
        if norm(o).lower() == t:
            return o
    return None


def awalan(opsi, prefix):
    p = prefix.lower()
    for o in opsi:
        if norm(o).lower().startswith(p):
            return o
    return None


def usia_menarche(d):
    """Usia haid pertama dari kolom CSV USIA_MENARCHE (angka), atau None bila tidak ada."""
    try:
        return int(re.sub(r"\D", "", d.get("USIA_MENARCHE") or "") or "x")
    except ValueError:
        return None


def pilih_opsi_usia(opsi, d):
    """Pilihan usia haid pertama hanya dua: '8 tahun - 16 tahun' atau '<8 tahun atau >16 tahun'.

    Bawaan: rentang 8-16 tahun. Opsi di luar rentang hanya dipilih bila kolom CSV
    USIA_MENARCHE berisi angka di bawah 8 atau di atas 16.
    """
    n = usia_menarche(d)
    luar = [o for o in opsi if "<" in o or ">" in o or re.search(r"\batau\b", o, re.I)]
    dalam = [o for o in opsi if o not in luar]
    if n is not None and (n < 8 or n > 16):
        return luar[0] if luar else None
    return dalam[0] if dalam else None


def jawab_radio(judul, opsi, d):
    """Return teks opsi yang dipilih, SKIP (data CSV kosong), atau None (tak dikenal)."""
    j = norm(judul).lower()
    if "kacamata" in j:
        return cocok(opsi, d["KACAMATA"]) if ada(d["KACAMATA"]) else SKIP
    if "gigi karies" in j or "jumlah gigi" in j:
        return cocok(opsi, d["KARIES"]) if ada(d["KARIES"]) else SKIP
    if awalan(opsi, "baik sekali"):                      # hasil kebugaran jasmani
        return cocok(opsi, d["KEBUGARAN"]) if ada(d["KEBUGARAN"]) else SKIP
    if "usia berapa" in j and "menstruasi" in j:
        w = pilih_opsi_usia(opsi, d)
        print(f"      usia menstruasi pertama: dipilih '{w}' "
              f"(bawaan rentang 8-16 tahun; isi kolom CSV USIA_MENARCHE bila di luar rentang)")
        return w
    if "menstruasi" in j and "sudah" in j:
        return cocok(opsi, d["MENSTRUASI"] if ada(d["MENSTRUASI"]) else "Tidak")
    if "batuk" in j:
        return awalan(opsi, "tidak batuk")
    if "sudah mendapatkan imunisasi" in j:
        return cocok(opsi, "Sudah")
    if "memperoleh imunisasi" in j or "catatan" in j:
        return cocok(opsi, "Ya")
    if "gangguan pendengaran" in j or "selaput mata" in j or "tajam penglihatan" in j:
        return awalan(opsi, "normal")
    if "serumen" in j:
        return awalan(opsi, "tidak ada serumen")
    if "infeksi" in j and "telinga" in j:
        return awalan(opsi, "tidak ada infeksi")
    # kebijakan tim: semua pertanyaan lain dijawab Tidak / Tidak ada
    return cocok(opsi, "Tidak") or awalan(opsi, "tidak ada")


def jawab_angka(judul, d):
    j = norm(judul).lower()
    if "kadar co" in j:
        return BOLEH_KOSONG
    if "berat badan" in j:
        return d["BB"] if ada(d["BB"]) else SKIP
    if "tinggi badan" in j:
        return d["TB"] if ada(d["TB"]) else SKIP
    if "diastol" in j:
        return d["TD_DIASTOL"] if ada(d["TD_DIASTOL"]) else SKIP
    if "sistol" in j:
        return d["TD_SISTOL"] if ada(d["TD_SISTOL"]) else SKIP
    if "hari" in j and ("aktif" in j or "fisik" in j):
        return d.get("AKTIVITAS_FISIK_HARI") or "6"
    return None


# ============================ utilitas umum ============================
def sekarang():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def ulang(fn, kali=3, jeda=1.0):
    for k in range(kali):
        try:
            return fn()
        except Exception:
            if k == kali - 1:
                raise
            time.sleep(jeda)


RINGKAS = Counter()
KOLOM_LOG = ["waktu", "fase", "nik", "nama", "sekolah", "kelas", "status", "pesan", "rincian"]


LOG_CADANGAN = "log_input_cadangan.csv"


def _tulis_baris(path, baris):
    baru = not Path(path).exists()
    with open(path, "a", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        if baru:
            w.writerow(KOLOM_LOG)
        w.writerow(baris)


def tulis_log(fase, d, status, pesan="", rincian=""):
    RINGKAS[(fase, status)] += 1
    baris = [sekarang(), fase, d["NIK"], d["NAMA"], d["SEKOLAH"], d["KELAS"],
             status, pesan[:700], rincian[:600]]
    try:
        _tulis_baris(LOG_FILE, baris)
    except PermissionError:
        _tulis_baris(LOG_CADANGAN, baris)
        print(f"  !! {LOG_FILE} terkunci (terbuka di Excel?). Dicatat ke {LOG_CADANGAN}. "
              f"Tutup Excel agar log kembali normal.")
    print(f"  [{fase.upper()}] {d['NIK'][-4:].rjust(4, '*')} {d['NAMA'][:28]:28} -> {status} {pesan[:90]}")


def baca_log_selesai():
    hasil = {}
    for path in (LOG_FILE, LOG_CADANGAN):
        if Path(path).exists():
            try:
                with open(path, encoding="utf-8-sig", newline="") as f:
                    for r in csv.DictReader(f):
                        hasil[(r["fase"], r["nik"])] = r["status"]
            except PermissionError:
                pass
    return hasil


def foto_gagal(page, d, fase):
    try:
        Path(GAGAL_DIR).mkdir(exist_ok=True)
        page.screenshot(path=f"{GAGAL_DIR}/{fase}_{d['NIK'][-4:]}_{datetime.now():%H%M%S}.png")
    except Exception:
        pass


def tangani_popup(page):
    teks = ""
    try:
        ok = page.get_by_role("button", name="Ok", exact=True).first
        ok.wait_for(state="visible", timeout=2500)
        dlg = page.locator('[role="dialog"], .swal2-popup, .modal-content').first
        if dlg.count():
            teks = norm(dlg.inner_text())[:200]
        if not teks and page.get_by_text(re.compile(r"Gagal memproses data", re.I)).first.is_visible():
            teks = "Gagal memproses data"
        ok.click()
    except Exception:
        pass
    return teks


def muat_ulang(page):
    """Refresh halaman tempat bug terjadi (Pelayanan, detail pemeriksaan, atau halaman form),
    bukan pindah ke halaman lain."""
    for k in range(2):
        try:
            page.reload(wait_until="domcontentloaded", timeout=45_000)
            return
        except Exception as e:
            if "has been closed" in str(e) or k == 1:
                raise
            page.wait_for_timeout(2000)


def atasi_bug(page, cepat=False, tunggu_memuat=10):
    """Tangani bug situs yang diketahui. Return None | 'popup' | 'refresh'.

    - popup 'Gagal memproses data'  -> klik Ok                       ('popup')
    - halaman putih 'Service Unavailable' -> refresh                 ('refresh')
    - 'Memuat data..' > 10 detik     -> refresh                      ('refresh')
    Refresh = muat ulang halaman tempat bug terjadi (reload di tempat).
    """
    try:
        if page.get_by_text(re.compile(r"Gagal memproses data", re.I)).first.is_visible():
            print("    !! situs: 'Gagal memproses data', klik Ok")
            klik_opsional(page, "Ok", exact=True)
            return "popup"
    except Exception as e:
        if "has been closed" in str(e):
            raise
    try:
        teks = norm(page.inner_text("body"))
    except Exception as e:
        if "has been closed" in str(e):
            raise
        teks = ""
    if "service unavailable" in teks.lower() and len(teks) < 200:
        print("    !! situs: 'Service Unavailable', memuat ulang halaman ini")
        muat_ulang(page)
        return "refresh"
    if not cepat:
        try:
            memuat = page.get_by_text(re.compile(r"Memuat data", re.I)).first
            if memuat.is_visible():
                akhir = time.time() + tunggu_memuat
                while time.time() < akhir:
                    if not memuat.is_visible():
                        return None
                    page.wait_for_timeout(500)
                print(f"    !! situs: 'Memuat data..' lebih dari {tunggu_memuat} detik, memuat ulang halaman ini")
                muat_ulang(page)
                return "refresh"
        except Exception as e:
            if "has been closed" in str(e):
                raise
    return None


def tunggu_hasil_tab(page, timeout=10):
    """Setelah tab hasil pencarian dibuka: 'ada' (ada tombol Mulai), 'kosong' (situs menampilkan
    'Data tidak ditemukan'), atau 'tidak_jelas' (belum termuat / bug)."""
    akhir = time.time() + timeout
    while time.time() < akhir:
        try:
            if tombol_mulai(page).count():
                return "ada"
            if page.get_by_text(re.compile(r"Data tidak ditemukan", re.I)).first.is_visible():
                return "kosong"
        except Exception as e:
            if "has been closed" in str(e):
                raise
        page.wait_for_timeout(500)
    return "tidak_jelas"


def goto_aman(page, url, kali=2):
    """Buka URL dengan menunggu DOM saja (bukan seluruh load) dan batas waktu lebih longgar."""
    for k in range(kali):
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=45_000)
            return
        except Exception:
            if k == kali - 1:
                raise
            page.wait_for_timeout(2000)


# ============================ navigasi ============================
def tunggu_login(page):
    goto_aman(page, URL_PROFIL)
    print("\n>>> Jika diminta login, LOGIN MANUAL di jendela browser (termasuk captcha).")
    print(">>> Skrip lanjut otomatis setelah menu 'CKG Sekolah' terlihat (maks 15 menit).\n")
    page.get_by_role("button", name="CKG Sekolah").wait_for(timeout=15 * 60 * 1000)


def buka_menu(page, menu_id):
    if not page.get_by_role("button", name="CKG Sekolah").count():
        goto_aman(page, PULIH["url"])
        page.get_by_role("button", name="CKG Sekolah").wait_for(timeout=TIMEOUT)
    item = page.locator(f'[id="{menu_id}"]')
    if not (item.count() and item.first.is_visible()):
        page.get_by_role("button", name="CKG Sekolah").click()
    item.first.click()


def atur_cari_nik(page):
    box = page.get_by_placeholder("Masukkan NIK")
    if box.count() and box.first.is_visible():
        return
    page.locator(".border-rd-r-0.w-\\[20\\%\\] > .relative > .m-auto").click()
    page.locator("div").filter(has_text=re.compile(r"^NIK$")).first.click()
    page.get_by_placeholder("Masukkan NIK").wait_for(timeout=TIMEOUT)


def pilih_filter(page, sekolah, kelas, segar=False):
    """Pilih sekolah dan kelas di halaman Pelayanan.

    Filter dari siswa sebelumnya sering masih tersisa (kolom 'Pilih sekolah' sudah tidak ada).
    Bila sekolah/kelas yang tampil sudah sesuai, langsung pakai; bila beda, error agar
    pemanggil memuat ulang halaman (segar=True).
    """
    if segar:
        goto_aman(page, URL_PELAYANAN)
    buka_menu(page, "menu_pelayanan")
    placeholder = page.locator("div").filter(has_text=re.compile(r"^Pilih sekolah$")).nth(4)
    try:
        placeholder.wait_for(state="visible", timeout=4000)
    except Exception:
        isi = norm(page.inner_text("body"))
        if (re.search(re.escape(sekolah), isi, re.I)
                and re.search(r"Kelas\s*" + re.escape(str(kelas)) + r"(?!\d)", isi, re.I)):
            print("    - sekolah/kelas masih terpilih, klik 'Tampilkan Pencarian' lalu cari NIK")
            page.get_by_role("button", name="Tampilkan Pencarian").click()
            atur_cari_nik(page)
            return
        raise RuntimeError("filter sekolah/kelas di halaman berbeda dari yang diminta")
    placeholder.click()
    page.locator("#sekolah").fill(sekolah)
    page.get_by_text(sekolah).first.click()
    page.locator("div").filter(has_text=re.compile(r"^Pilih kelas$")).nth(4).click()
    page.get_by_text(f"Kelas {kelas}", exact=True).click()
    page.get_by_role("button", name="Tampilkan Pencarian").click()
    atur_cari_nik(page)


def siapkan_filter(page, sekolah, kelas):
    """pilih_filter; bila gagal, ulangi dari halaman yang dimuat ulang (segar)."""
    try:
        pilih_filter(page, sekolah, kelas)
    except Exception as e:
        if "has been closed" in str(e):
            raise
        pilih_filter(page, sekolah, kelas, segar=True)


def buka_halaman_daftar(page):
    """Langsung ke halaman pendaftaran CKG Sekolah (tanpa lewat profil/menu)."""
    tombol = page.get_by_role("button", name="Daftar Baru")
    try:
        if tombol.first.is_visible():
            return
    except Exception:
        pass
    goto_aman(page, URL_DAFTAR)
    try:
        tombol.first.wait_for(state="visible", timeout=8000)
        return
    except Exception:
        pass
    buka_menu(page, "menu_cari/daftarkan_individu")          # cadangan bila halaman tak sesuai harapan


def kembali_ke_filter(page, sekolah, kelas):
    """Setelah layanan selesai/gagal: langsung pilih ulang sekolah dan kelas lewat menu Pelayanan.

    Dicoba dulu tanpa memuat ulang (batas waktu pendek). Bila tertahan dialog/lapisan sisa,
    baru memuat ulang halaman lalu mengulang sekali lagi.
    """
    page.set_default_timeout(6000)
    try:
        pilih_filter(page, sekolah, kelas)
        return
    except Exception:
        pass
    finally:
        page.set_default_timeout(TIMEOUT)
    print("    - menu Pelayanan tertahan, memuat ulang halaman Pelayanan lalu mencoba lagi")
    goto_aman(page, URL_PELAYANAN)
    ulang(lambda: siapkan_filter(page, sekolah, kelas))


def cari_nik(page, nik, ketik=False):
    box = page.get_by_placeholder("Masukkan NIK")
    box.click()
    box.fill("")
    if ketik:                                   # percobaan ke-2: ketik per karakter
        ketikan = getattr(box, "press_sequentially", None) or box.type
        ketikan(nik, delay=40)
    else:
        box.fill(nik)
    box.press("Enter")
    try:
        page.wait_for_load_state("networkidle", timeout=8000)
    except Exception:
        pass
    page.wait_for_timeout(1200)
    aksi = atasi_bug(page)
    if aksi:
        raise RuntimeError(f"situs bermasalah saat mencari NIK ({aksi}); halaman dipulihkan")


def tombol_mulai(page):
    return page.get_by_role("button", name=re.compile(r"^\s*Mulai", re.I))


def daftar_tombol(page):
    try:
        t = page.eval_on_selector_all(
            "button", "els => els.map(e => (e.innerText||'').trim()).filter(t => t)")
        return ", ".join(dict.fromkeys(t))[:200]
    except Exception:
        return ""


def token_nama(teks):
    return [t for t in re.sub(r"[^A-Z0-9 ]", " ", (teks or "").upper()).split() if t]


def teks_cocok(teks, d):
    """True bila teks memuat NIK siswa (utuh atau tersamar), atau namanya (utuh atau tersamar).

    Situs menyamarkan data: NIK tampil '3307xxxxxxxx0001' dan nama tampil 'Dxxx Rxxx'.
    """
    teks = teks or ""
    nik = d["NIK"]
    if nik in re.sub(r"\D", "", teks):
        return True
    # NIK tersamar: 4 digit awal + penanda sensor + 4 digit akhir
    if len(nik) == 16 and re.search(
            re.escape(nik[:4]) + r"[xX*\u2022]{4,}" + re.escape(nik[-4:]), teks):
        return True
    tok = token_nama(d["NAMA"])
    if not tok:
        return False
    t = " " + " ".join(token_nama(teks)) + " "
    ada_ = sum(1 for x in tok if f" {x} " in t)
    if ada_ >= -(-len(tok) * 4 // 5):            # pembulatan ke atas 80%
        return True
    # nama tersamar: cocokkan huruf awal tiap kata ('Dxxx Rxxx' -> D, R)
    awal = re.findall(r"\b([A-Z])[x*\u2022]{2,}(?![A-Za-z0-9])", teks)
    if len(awal) >= min(2, len(tok)):
        n = min(len(awal), len(tok))
        return awal[:n] == [x[0] for x in tok[:n]]
    return False


JS_BARIS = """
el => {
  const sendiri = (el.innerText || '').length;
  let n = el.parentElement;
  for (let i = 0; i < 8 && n; i++, n = n.parentElement) {
    if (n.matches('tr, [role=row]')) return n.innerText || '';
    const t = n.innerText || '';
    if (t.length > sendiri + 20) return t;      // leluhur pertama yang memuat isi selain tombol
  }
  return '';
}
"""


def baris_mulai(page):
    """Daftar (indeks, teks baris) untuk setiap tombol Mulai. Teks '' = baris tak bisa dibaca."""
    btn = tombol_mulai(page)
    hasil = []
    for i in range(btn.count()):
        try:
            teks = btn.nth(i).evaluate(JS_BARIS)
        except Exception:
            teks = ""
        hasil.append((i, teks if len(teks) <= 800 else ""))
    return hasil


def identitas_halaman(page, d):
    """Pastikan halaman pemeriksaan yang terbuka memang milik siswa yang dimaksud."""
    for _ in range(16):
        try:
            if teks_cocok(page.inner_text("body"), d):
                return True
        except Exception:
            pass
        page.wait_for_timeout(500)
    return False


def temukan_tab(page, d):
    """Return (tab, indeks_tombol, info). tab=None bila tidak ada; "FILTER_GAGAL" bila daftar tak tersaring."""
    info = ""
    for nama in ("Belum Pemeriksaan", "Sedang Pemeriksaan"):
        page.get_by_text(re.compile(nama)).first.click()
        page.wait_for_timeout(1000)
        tersaring_gagal = False
        for percobaan in range(2):
            hasil_tab = tunggu_hasil_tab(page)
            if hasil_tab == "tidak_jelas":
                atasi_bug(page)
                raise RuntimeError(f"hasil pencarian di tab {nama} tidak termuat (loading/bug situs)")
            baris = baris_mulai(page) if hasil_tab == "ada" else []
            if not baris:
                print(f"    - tab {nama}: tidak ada tombol Mulai")
                break
            cocok_ = [i for i, t in baris if t and teks_cocok(t, d)]
            info = " || ".join((t or "(teks baris tidak terbaca)")[:200].replace("\n", " ")
                               for _, t in baris[:3])
            print(f"    - tab {nama}: {len(baris)} tombol Mulai, baris cocok: {cocok_}")
            if cocok_:
                return nama, cocok_[0], info
            if len(baris) == 1:
                # pencarian NIK sudah menyisakan satu baris -> itu siswanya.
                # Identitas tetap diverifikasi di halaman detail (identitas_halaman).
                print(f"    - hanya 1 hasil setelah cari NIK, dipercaya. Teks baris: [{info}]")
                return nama, 0, info
            if percobaan == 0:      # banyak baris tapi tak ada yang cocok: filter mungkin belum jalan
                cari_nik(page, d["NIK"], ketik=True)
                page.get_by_text(re.compile(nama)).first.click()
                page.wait_for_timeout(800)
            else:
                tersaring_gagal = True
        if tersaring_gagal:
            return "FILTER_GAGAL", None, info
    return None, None, info


# ============================ form pemeriksaan ============================
def baca_judul(q):
    for sel in SEL_JUDUL.split(","):
        el = q.locator(sel.strip())
        if el.count():
            t = norm(el.first.inner_text())
            if t:
                return t
    return norm((q.inner_text() or "").split("\n")[0])


def daftar_bagian(page):
    ids = page.eval_on_selector_all(SEL_BAGIAN, "els => els.map(e => e.id)")
    return list(dict.fromkeys(i for i in ids if i))


JS_WARNA = """
el => {
  const out = [];
  const nodes = el.querySelectorAll('svg, svg *, i, img, [class*="icon"], [class*="check"]');
  for (const n of nodes) {
    if (n.closest('button, a')) continue;      // abaikan ikon di dalam tombol
    const cs = getComputedStyle(n);
    out.push([cs.color, cs.fill, cs.stroke, cs.backgroundColor]);
  }
  return out;
}
"""


def hijau(warna):
    """True bila string warna CSS (rgb/rgba) berwarna kehijauan."""
    angka_ = re.findall(r"[\d.]+", warna or "")
    if len(angka_) < 3:
        return False
    if warna.startswith("rgba") and len(angka_) >= 4 and float(angka_[3]) == 0:
        return False
    r, g, b = (float(x) for x in angka_[:3])
    return g >= 120 and (g - max(r, b)) >= 15 and (max(r, g, b) - min(r, g, b)) >= 40


JS_STATUS = """
el => {
  const tr = el.closest('tr');
  if (tr) {                                  // baris tabel: ikon status = <img> di kolom Status
    const src = Array.from(tr.querySelectorAll('img'))
                     .map(x => (x.getAttribute('src') || '') + ' ' + (x.getAttribute('alt') || ''));
    return {teks: (tr.innerText || '').slice(0, 300), warna: [], src: src};
  }
  const sel = '[id^="rowfrm"], [id^="row-FRM"]';
  const kecil = x => { const r = x.getBoundingClientRect();
                       return r.width >= 8 && r.width <= 40 && r.height >= 8 && r.height <= 40; };
  let n = el;
  for (let i = 0; i < 8 && n; i++, n = n.parentElement) {
    if (i > 0 && n.querySelectorAll(sel).length > 1) break;      // sudah mencakup baris lain
    const warna = [], src = [];
    for (const x of n.querySelectorAll('*')) {
      if (x.closest('button, a')) continue;                      // abaikan isi tombol (Input Data)
      const tag = x.tagName.toLowerCase();
      const ikon = tag === 'svg' || x.closest('svg') || tag === 'i' || tag === 'img'
                   || /icon|check/i.test(x.getAttribute('class') || '');
      if (!ikon && !kecil(x)) continue;                          // ikon bulat kecil apa pun bentuknya
      const cs = getComputedStyle(x);
      warna.push([cs.color, cs.fill, cs.stroke, cs.backgroundColor]);
      if (tag === 'img') src.push((x.getAttribute('src') || '') + ' ' + (x.getAttribute('alt') || ''));
    }
    const teks = n.innerText || '';
    if (warna.length || /pemeriksaan/i.test(teks)) return {teks: teks.slice(0, 300), warna: warna, src: src};
  }
  return null;
}
"""
DUMP_STATUS = set()


def simpan_html_baris(page, rid):
    """Simpan HTML baris bagian ke folder gagal (untuk menyetel deteksi status bila 'TIDAK_TAHU')."""
    if rid in DUMP_STATUS:
        return ""
    DUMP_STATUS.add(rid)
    try:
        html = page.locator(f'[id="{rid}"]').first.evaluate(
            "el => { let n = el; for (let i = 0; i < 3 && n.parentElement; i++) n = n.parentElement;"
            " return n.outerHTML; }")
        Path(GAGAL_DIR).mkdir(exist_ok=True)
        path = Path(GAGAL_DIR) / f"status_{rid}.html"
        path.write_text(html[:8000], encoding="utf-8")
        return str(path)
    except Exception:
        return ""


def status_bagian(page, rid):
    """Return (SUDAH|BELUM|TIDAK_TAHU, cara).

    Pemeriksaan mandiri: ikon ceklis bulat hijau = sudah, abu-abu = belum.
    Pemeriksaan nakes: teks 'Selesai Pemeriksaan' = sudah, 'Belum Pemeriksaan' = belum.
    """
    row = page.locator(f'[id="{rid}"]').first
    try:
        info = row.evaluate(JS_STATUS)
    except Exception:
        return "TIDAK_TAHU", "baris tidak terbaca"
    if not info:
        return "TIDAK_TAHU", f"teks status/ikon tidak ditemukan {simpan_html_baris(page, rid)}".strip()
    teks = norm(info.get("teks", "")).lower()
    if "selesai pemeriksaan" in teks or "sudah pemeriksaan" in teks:
        return "SUDAH", "teks"
    if "belum pemeriksaan" in teks:
        return "BELUM", "teks"
    for sumber in info.get("src") or []:
        if re.search(r"gr[ae]y|disable|pending|belum|unchecked", sumber, re.I):
            return "BELUM", "ikon abu-abu (belum input)"      # icon-success-gray.svg
        if re.search(r"success|green|done|selesai|checked|complete", sumber, re.I):
            return "SUDAH", "ikon ceklis (sudah input)"       # icon-success.svg
    warna = info.get("warna") or []
    if any(hijau(w) for kel in warna for w in kel):
        return "SUDAH", "ikon hijau"
    if warna:
        return "BELUM", "ikon tidak hijau"
    return "TIDAK_TAHU", f"ikon tidak ditemukan {simpan_html_baris(page, rid)}".strip()


def buka_bagian(page, rid):
    row = page.locator(f'[id="{rid}"]').first
    row.scroll_into_view_if_needed()
    tombol = row.get_by_role("button", name="Input Data")
    if tombol.count():
        tombol.first.click()
    else:
        row.locator(".w-fill").first.click()


def pilih_dropdown_usia(page, q, d):
    """Pertanyaan usia haid pertama berbentuk dropdown: pilih opsi sesuai pilih_opsi_usia."""
    klik_kuat(q.locator(".sd-dropdown, [role=combobox]").first)
    page.wait_for_timeout(400)
    opsi = page.get_by_role("option")
    teks = []
    for i in range(opsi.count()):
        try:
            if opsi.nth(i).is_visible():
                teks.append((norm(opsi.nth(i).inner_text()), i))
        except Exception:
            pass
    pilih = pilih_opsi_usia([t for t, _ in teks], d)
    if not pilih:
        raise RuntimeError("opsi dropdown usia tidak ditemukan")
    klik_kuat(opsi.nth(dict(teks)[pilih]))
    return pilih


def isi_form(page, d):
    """Isi form yang terbuka, lalu klik Kirim. Return (status, catatan, jawaban)."""
    try:
        page.locator(SEL_PERTANYAAN).first.wait_for(state="visible", timeout=8000)
    except Exception:
        aksi = atasi_bug(page)                       # popup / Service Unavailable / loading macet
        try:
            if aksi == "refresh":
                page.locator(SEL_PERTANYAAN).first.wait_for(state="visible", timeout=12000)
            else:
                raise RuntimeError("form tidak termuat")
        except Exception:
            return "FORM_TIDAK_TERBACA", f"elemen '{SEL_PERTANYAAN}' tidak ditemukan", []

    jawaban, skip_alasan, tak_dikenal = [], [], []
    sudah, ada_perubahan = set(), False

    for _ in range(8):                      # pertanyaan lanjutan bisa muncul setelah menjawab
        n_awal = len(sudah)
        qs = page.locator(SEL_PERTANYAAN)
        for i in range(qs.count()):
            q = qs.nth(i)
            try:
                if not q.is_visible():
                    continue
                judul = baca_judul(q)
            except Exception:
                continue
            if not judul or judul in sudah:
                continue

            if q.locator("input[type=radio]").count():
                if q.locator("input[type=radio]:checked").count():
                    sudah.add(judul)
                    continue
                lab = q.locator(".sd-selectbase__label")
                if lab.count() == 0:
                    lab = q.locator("label")
                pasangan = [(norm(lab.nth(k).inner_text()), k) for k in range(lab.count())]
                pasangan = [(t, k) for t, k in pasangan if t]
                opsi = [t for t, _ in pasangan]
                w = jawab_radio(judul, opsi, d)
                sudah.add(judul)
                if w == SKIP:
                    skip_alasan.append(judul[:60])
                elif w is None:
                    tak_dikenal.append(f"{judul[:80]} | opsi={opsi}")
                else:
                    k = dict(pasangan)[w]
                    lab.nth(k).click()
                    ada_perubahan = True
                    jawaban.append(f"{judul[:35]}={w}")
                continue

            spin = q.get_by_role("spinbutton")
            if spin.count():
                if norm(spin.first.input_value()):
                    sudah.add(judul)
                    continue
                w = jawab_angka(judul, d)
                sudah.add(judul)
                if w == SKIP:
                    skip_alasan.append(judul[:60])
                elif w == BOLEH_KOSONG:
                    pass
                elif w is None:
                    tak_dikenal.append(f"{judul[:80]} | isian angka")
                else:
                    spin.first.fill(str(w))
                    ada_perubahan = True
                    jawaban.append(f"{judul[:35]}={w}")
                continue

            if ("usia berapa" in judul.lower() and "menstruasi" in judul.lower()
                    and q.locator(".sd-dropdown, [role=combobox]").count()):
                sudah.add(judul)
                try:
                    t = pilih_dropdown_usia(page, q, d)
                    ada_perubahan = True
                    jawaban.append(f"{judul[:35]}={t}")
                except Exception as e:
                    tak_dikenal.append(f"{judul[:80]} | dropdown usia: {detail_error(e, 80)}")
                continue

            sudah.add(judul)
            tak_dikenal.append(f"{judul[:80]} | tipe isian tidak dikenal")
        if len(sudah) == n_awal:
            break

    if tak_dikenal:
        return "TAK_DIKENAL", " ; ".join(tak_dikenal), jawaban
    if skip_alasan:
        return "DILEWATI_DATA_KOSONG", " ; ".join(skip_alasan), jawaban
    if not ada_perubahan:
        return "SUDAH_TERISI", "", jawaban

    popup = ""
    for percobaan in range(3):
        kirim = page.get_by_role("button", name="Kirim", exact=True).first
        kirim.scroll_into_view_if_needed()
        kirim.click()
        popup = tangani_popup(page)
        if "gagal memproses" in popup.lower() and percobaan < 2:
            print("      situs: 'Gagal memproses data', klik Ok lalu kirim ulang")
            page.wait_for_timeout(2000)
            continue
        break
    try:
        kirim.wait_for(state="hidden", timeout=10_000)
    except Exception:
        return "GAGAL_KIRIM", popup or "form masih terbuka setelah Kirim (validasi gagal?)", jawaban
    return "TERKIRIM", popup, jawaban


# ============================ Fase B: pelayanan ============================
def selesaikan_layanan(page, opts):
    print("    - menuju 'Selesaikan Layanan'")
    btn = page.get_by_role("button", name="Selesaikan Layanan").first
    try:
        btn.wait_for(state="visible", timeout=TIMEOUT)
    except Exception:
        foto_gagal(page, {"NIK": "0000"}, "b")
        return "PERLU_CEK", ("tombol 'Selesaikan Layanan' tidak ditemukan di halaman. "
                             f"Tombol terlihat: {daftar_tombol(page)}")
    btn.scroll_into_view_if_needed()
    for _ in range(20):                         # tunggu sampai aktif (maks 10 detik)
        if btn.is_enabled():
            break
        page.wait_for_timeout(500)
    else:
        return "PERLU_CEK", "tombol 'Selesaikan Layanan' tidak aktif (ada bagian wajib belum terisi)"
    if opts.tanya_sebelum_selesai:
        jawab = input("    Tekan Enter untuk 'Selesaikan Layanan' (ketik s lalu Enter untuk lewati): ")
        if jawab.strip().lower() == "s":
            return "DITAHAN_MANUAL", "dilewati oleh operator"
    btn.click()
    print("    - tombol 'Selesaikan Layanan' diklik, menunggu dialog konfirmasi")
    konf = page.get_by_role("button", name="Konfirmasi", exact=True).first
    try:
        konf.wait_for(state="visible", timeout=TIMEOUT)
    except Exception:
        popup = tangani_popup(page)
        return "PERLU_CEK", ("dialog 'Konfirmasi' tidak muncul setelah klik Selesaikan Layanan"
                             + (f"; popup: {popup}" if popup else ""))
    konf.click()
    try:
        konf.wait_for(state="hidden", timeout=TIMEOUT)
    except Exception:
        return "PERLU_CEK", "dialog 'Konfirmasi' masih terbuka setelah diklik"
    popup = tangani_popup(page)
    if "gagal" in popup.lower():
        raise RuntimeError("situs: Gagal memproses data saat menyelesaikan layanan")
    try:
        page.locator(".w-\\[24px\\]").first.click(timeout=3000)
    except Exception:
        pass
    print("    - layanan diselesaikan")
    return "SELESAI", popup


def tunggu_bagian(page, timeout=TIMEOUT):
    """Tunggu daftar bagian pemeriksaan terlihat; bila akordeon 'Jumlah Pemeriksaan' tertutup, buka."""
    bag = page.locator(SEL_BAGIAN).first
    try:
        bag.wait_for(state="visible", timeout=6000)
        return
    except Exception:
        pass
    aksi = atasi_bug(page)
    if aksi == "refresh":
        try:
            bag.wait_for(state="visible", timeout=12000)
            return
        except Exception:
            pass
    for _ in range(2):
        try:
            hdr = page.get_by_text(re.compile(r"Jumlah Pemeriksaan", re.I)).first
            if hdr.is_visible():
                klik_kuat(hdr)
        except Exception:
            pass
        try:
            bag.wait_for(state="visible", timeout=4000)
            return
        except Exception:
            pass
    bag.wait_for(state="visible", timeout=3000)


def ada_di_tab_selesai(page, d):
    """True bila tab 'Selesai Pemeriksaan' (setelah cari NIK) menampilkan siswa ini.

    Nama di daftar tersamar ('Dxxx Rxxx'): dianggap cocok bila jumlah kata dan huruf awalnya sama
    dan hanya satu siswa yang tampil.
    """
    try:
        page.get_by_text(re.compile("Selesai Pemeriksaan")).first.click()
        page.wait_for_timeout(1200)
        teks = page.inner_text("body")
    except Exception:
        return False
    if d["NIK"] in re.sub(r"\D", "", teks):
        return True
    tok = token_nama(d["NAMA"])
    awal = re.findall(r"\b([A-Z])[x*\u2022]{2,}(?![A-Za-z0-9])", teks)
    return bool(tok) and len(awal) == len(tok) and awal == [x[0] for x in tok]


def proses_pelayanan(page, d, opts):
    print("    - mencari NIK di halaman Pelayanan")
    cari_nik(page, d["NIK"])
    tab, idx, info = temukan_tab(page, d)
    if tab == "FILTER_GAGAL":
        foto_gagal(page, d, "b")
        return ("GAGAL", "tidak ada baris yang cocok dengan siswa setelah 2 kali pencarian; "
                f"TIDAK ada yang diklik. Baris terbaca: [{info}]. "
                f"Tombol terlihat: {daftar_tombol(page)}", "")
    print(f"    - posisi siswa: {tab or 'tidak ada di tab Belum/Sedang'}")
    if tab is None:
        if d.get("_A") in TAK_TERDAFTAR:
            return "BELUM_TERDAFTAR", f"tidak ditemukan di web; pendaftaran sebelumnya: {d['_A']}", ""
        if ada_di_tab_selesai(page, d):
            return "SELESAI_SEBELUMNYA", "siswa sudah ada di tab Selesai Pemeriksaan", ""
        foto_gagal(page, d, "b")
        return ("TIDAK_DITEMUKAN", "situs menampilkan 'Data tidak ditemukan' di tab Belum/Sedang Pemeriksaan "
                "dan siswa tidak ada di tab Selesai: data CSV kemungkinan tidak valid dengan KTP "
                "(nama/NIK salah) atau terdaftar di CKG Umum; dilewati", "")
    if opts.dry_run:
        return "DRY_RUN", f"akan diproses, posisi di tab '{tab}', baris terverifikasi", ""

    tombol_mulai(page).nth(idx).click()
    if not identitas_halaman(page, d):
        foto_gagal(page, d, "b")
        try:
            page.go_back()
        except Exception:
            pass
        return ("IDENTITAS_TIDAK_COCOK", "halaman pemeriksaan tidak menampilkan nama/NIK siswa yang "
                "dicari; TIDAK ada data yang diisi", "")
    print("    - identitas siswa terverifikasi di halaman pemeriksaan")
    if opts.hanya_selesaikan:
        if tab == "Belum Pemeriksaan":
            return ("PERLU_CEK", "siswa belum memulai pemeriksaan; --hanya-selesaikan hanya untuk "
                    "siswa di tab Sedang Pemeriksaan", "")
        tunggu_bagian(page)
        print("    - mode --hanya-selesaikan: tidak mengisi form, langsung selesaikan layanan")
        st, pesan = selesaikan_layanan(page, opts)
        return st, pesan, "hanya-selesaikan"
    if tab == "Belum Pemeriksaan":
        page.get_by_role("button", name="Mulai Pemeriksaan").click()
        page.get_by_role("button", name="Simpan").first.click()
    tunggu_bagian(page)
    list_url = page.url
    print(f"    - mengisi {len(daftar_bagian(page))} bagian pemeriksaan")

    rincian, bermasalah = [], False
    for rid in daftar_bagian(page):
        if tab == "Sedang Pemeriksaan" and not opts.abaikan_status:
            stt, cara = status_bagian(page, rid)
            print(f"      {rid}: {stt} ({cara})")
            if stt == "SUDAH":
                rincian.append(f"{rid}:LEWAT_SUDAH({cara})")
                continue
        try:
            buka_bagian(page, rid)
            st, cat, jw = isi_form(page, d)
        except Exception as e:
            st, cat, jw = "ERROR", str(e)[:150], []
        rincian.append(f"{rid}:{st}" + (f"({cat[:60]})" if cat and st != "TERKIRIM" else ""))
        if st in BAGIAN_BERMASALAH:
            bermasalah = True
        if st != "TERKIRIM" or not page.locator(SEL_BAGIAN).first.is_visible():
            goto_aman(page, list_url)
            tunggu_bagian(page)
    teks_rincian = " | ".join(rincian) + f" | default={d.get('DEFAULT_DIPAKAI', '')}"

    if bermasalah:
        foto_gagal(page, d, "b")
        return "PERLU_CEK", "ada bagian bermasalah, layanan TIDAK diselesaikan", teks_rincian
    if opts.tahan_koreksi and d.get("PERLU_KOREKSI"):
        return "DITAHAN_KOREKSI", f"PERLU_KOREKSI={d['PERLU_KOREKSI']}, tidak diselesaikan", teks_rincian
    # semua bagian sudah diproses: muat ulang halaman agar status terbaru terbaca,
    # lalu lanjut otomatis ke Selesaikan Layanan
    print("    - rincian bagian: " + " | ".join(rincian))
    try:
        goto_aman(page, list_url)
        tunggu_bagian(page)
        page.wait_for_timeout(1500)
    except Exception:
        pass
    st, pesan = selesaikan_layanan(page, opts)
    return st, pesan, teks_rincian


def fase_b(page, data, opts, selesai):
    PULIH["url"] = URL_PELAYANAN
    grup = {}
    for d in data:
        grup.setdefault((d["SEKOLAH"], d["KELAS"]), []).append(d)
    diproses = 0
    for (sekolah, kelas), baris in sorted(grup.items()):
        antrian = [d for d in baris if selesai.get(("b", d["NIK"])) not in STATUS_AKHIR["b"]]
        if not antrian:
            st_log = ", ".join(sorted({f"{x['NIK'][-4:]}={selesai.get(('b', x['NIK']))}" for x in baris}))
            print(f"\n== Pelayanan: {sekolah} / Kelas {kelas} DILEWATI: sudah berstatus akhir di "
                  f"{LOG_FILE} ({st_log}). Pakai --ulangi untuk memproses ulang ==")
            continue
        print(f"\n== Pelayanan: {sekolah} / Kelas {kelas} ({len(antrian)} siswa) ==")
        print("  - memilih sekolah dan kelas di halaman Pelayanan")
        try:
            ulang(lambda: siapkan_filter(page, sekolah, kelas))
        except Exception as e:
            if "has been closed" in str(e):
                print("\n!! Browser/halaman ditutup. Proses dihentikan; progres tersimpan di", LOG_FILE)
                return
            print(f"  !! gagal memilih sekolah/kelas, kelompok ini dilewati: {detail_error(e, 200)}")
            continue
        for d in antrian:
            if opts.maks and diproses >= opts.maks:
                return
            diproses += 1
            d["_A"] = selesai.get(("a", d["NIK"]), "")
            for percobaan in (1, 2):
                try:
                    if not page.get_by_placeholder("Masukkan NIK").is_visible():
                        ulang(lambda: siapkan_filter(page, sekolah, kelas))
                    st, pesan, rinci = proses_pelayanan(page, d, opts)
                    tulis_log("b", d, st, pesan, rinci)
                    if st not in ("CLEAR", "TIDAK_DITEMUKAN", "BELUM_TERDAFTAR", "SELESAI_SEBELUMNYA", "DRY_RUN"):
                        # setelah layanan selesai/ditahan: kembali ke menu Pelayanan, pilih ulang sekolah/kelas
                        print("    - kembali ke menu Pelayanan, memilih ulang sekolah/kelas")
                        try:
                            kembali_ke_filter(page, sekolah, kelas)
                        except Exception as e2:
                            if "has been closed" in str(e2):
                                raise
                            print(f"    !! gagal menyiapkan halaman untuk siswa berikutnya: {detail_error(e2, 150)}")
                    break
                except Exception as e:
                    if "has been closed" in str(e):
                        print("\n!! Browser/halaman ditutup. Proses dihentikan; progres tersimpan di", LOG_FILE)
                        return
                    foto_gagal(page, d, "b")
                    try:
                        kembali_ke_filter(page, sekolah, kelas)
                    except Exception as e3:
                        if "has been closed" in str(e3):
                            print("\n!! Browser/halaman ditutup. Proses dihentikan; progres tersimpan di", LOG_FILE)
                            return
                    if percobaan == 2 or opts.dry_run:
                        tulis_log("b", d, "GAGAL", detail_error(e, 500))
                        break
                    print(f"    !! gagal ({detail_error(e, 120)}); halaman dipulihkan, mencoba siswa ini sekali lagi")
            time.sleep(JEDA)


# ============================ Fase A: pendaftaran ============================
BULAN = {1: ["Jan"], 2: ["Feb"], 3: ["Mar"], 4: ["Apr"], 5: ["Mei", "May"], 6: ["Jun"],
         7: ["Jul"], 8: ["Agu", "Agt", "Aug"], 9: ["Sep"], 10: ["Okt", "Oct"],
         11: ["Nov"], 12: ["Des", "Dec"]}


def pilih_tanggal_lahir(page, iso):
    """iso = YYYY-MM-DD. Mengikuti rekaman a2: ikon kalender -> tahun -> bulan -> hari."""
    th, bl, hr = (int(x) for x in iso.split("-"))
    page.locator(".mr-4 > .icon").first.click()
    page.get_by_role("button", name=re.compile(r"^\d{4}$")).first.click()
    sel = page.get_by_role("cell", name=str(th), exact=True)
    for _ in range(8):
        if sel.count() and sel.first.is_visible():
            break
        page.get_by_role("button").filter(has_text=re.compile(r"^$")).nth(1).click()
        page.wait_for_timeout(300)
    sel.first.click()
    for nama in BULAN[bl]:
        c = page.get_by_role("cell", name=nama, exact=True)
        if c.count() and c.first.is_visible():
            c.first.click()
            break
    else:
        raise RuntimeError(f"bulan {bl} tidak ditemukan di kalender")
    hari = page.get_by_text(str(hr), exact=True)
    # hari akhir bulan sebelumnya tampil lebih dulu di grid; hari awal bulan berikutnya tampil terakhir
    (hari.last if hr > 15 else hari.first).click()


def isi_manual(page, d):
    page.get_by_role("textbox", name="Nama Lengkap *").fill(d["NAMA"])
    pilih_tanggal_lahir(page, d["TGL_LAHIR"])
    page.locator("div:nth-child(5) > div > .relative > .m-auto").click()
    page.get_by_text(d["JENIS_KELAMIN"], exact=True).click()
    page.get_by_role("textbox", name=re.compile(r"No\. Whatsapp Aktif")).fill(d["WA"])


POLA_TAK_DITEMUKAN = re.compile(r"data (peserta )?tidak ditemukan", re.I)
POLA_LAYANAN = re.compile(r"layanan\s*:\s*(ckg\s+\w+)", re.I)
WAJIB_PENDUKUNG = ["SEKOLAH", "KELAS", "PROVINSI", "KAB_KOTA", "KECAMATAN", "KELURAHAN", "ALAMAT"]


def detail_error(e, maks=320):
    """Ringkas pesan error Playwright, termasuk baris alasan (waiting for / intercepts / not visible)."""
    baris = [b.strip() for b in str(e).splitlines()
             if b.strip() and not b.strip().startswith("Call log")]
    return " | ".join(baris)[:maks]


def klik_kuat(loc):
    """Klik bertahap: biasa -> dipaksa (abaikan elemen yang menutupi) -> klik lewat JavaScript."""
    try:
        loc.click(timeout=4000)
        return
    except Exception:
        pass
    try:
        loc.click(timeout=3000, force=True)
        return
    except Exception:
        pass
    loc.evaluate("e => e.click()", timeout=3000)


def klik_terlihat(page, nama, exact=True, timeout=TIMEOUT):
    """Klik tombol bernama `nama` yang terlihat (abaikan salinan tersembunyi di DOM)."""
    akhir = time.time() + timeout / 1000
    while time.time() < akhir:
        btn = page.get_by_role("button", name=nama, exact=exact)
        for i in range(btn.count()):
            try:
                if btn.nth(i).is_visible():
                    btn.nth(i).scroll_into_view_if_needed()
                    btn.nth(i).click()
                    return
            except Exception:
                pass
        page.wait_for_timeout(300)
    raise RuntimeError(f"tombol '{nama}' tidak terlihat")


def klik_opsional(page, nama, exact=True):
    """Seperti klik_terlihat, tapi diam bila tombol tidak ada (mis. popup sudah tertutup)."""
    try:
        klik_terlihat(page, nama, exact=exact, timeout=3000)
    except Exception:
        pass


def klik_opsi(page, nama_opsi, nilai, timeout=6000):
    """Pilih opsi (tombol) di daftar dropdown: nama persis dulu, lalu yang memuat `nilai`."""
    akhir = time.time() + timeout / 1000
    pola = re.compile(re.escape(nilai), re.I)
    while time.time() < akhir:
        for nm in nama_opsi:
            btn = page.get_by_role("button", name=nm, exact=True)
            for i in reversed(range(btn.count())):   # tab tingkat aktif di DOM lebih awal dari opsi daftar
                if btn.nth(i).is_visible():
                    klik_kuat(btn.nth(i))
                    return nm
        btn = page.get_by_role("button", name=pola)
        for i in reversed(range(btn.count())):      # opsi daftar ada setelah tombol ringkasan di DOM
            if btn.nth(i).is_visible():
                klik_kuat(btn.nth(i))
                return nilai
        page.wait_for_timeout(300)
    raise RuntimeError(f"opsi '{nilai}' tidak ditemukan di daftar")


def status_sudah(layanan):
    l = (layanan or "").upper()
    if "SEKOLAH" in l:
        return "SUDAH_TERDAFTAR_SEKOLAH"
    if "UMUM" in l:
        return "SUDAH_TERDAFTAR_UMUM"
    return "SUDAH_TERDAFTAR"


def baca_hasil_validasi(page, tunggu=20):
    """Setelah klik Selanjutnya: kenali popup hasil. Return (kode, layanan).

    kode: sudah | dukcapil | tidak_valid | valid | tidak_jelas
    """
    for _ in range(int(tunggu / 0.5)):
        if atasi_bug(page, cepat=True):
            return "bug", ""
        try:
            teks = norm(page.inner_text("body"))
        except Exception:
            teks = ""
        low = teks.lower()
        if "sudah menerima layanan" in low:
            m = POLA_LAYANAN.search(teks)
            return "sudah", (norm(m.group(1)).upper() if m else "")
        if "database kependudukan" in low:
            return "dukcapil", ""
        if "tidak valid" in low:
            return "tidak_valid", ""
        try:
            if page.get_by_role("button", name="Lanjutkan").first.is_visible():
                return "valid", ""
            if page.get_by_role("button", name="Periksa Kembali").first.is_visible():
                return "tidak_valid", ""
        except Exception:
            pass
        page.wait_for_timeout(500)
    return "tidak_jelas", ""


def buka_alamat(page):
    """Buka pemilih alamat domisili (provinsi/kabupaten/kecamatan/kelurahan)."""
    kotak = page.get_by_role("textbox", name="Cari Provinsi")
    kandidat = [
        page.get_by_text(re.compile(r",\s*(KABUPATEN|KOTA)\s", re.I)),
        page.get_by_text(re.compile(r"Pilih (alamat|provinsi|domisili)", re.I)),
    ]
    for loc in kandidat:
        for i in range(loc.count()):
            try:
                if not loc.nth(i).is_visible():
                    continue
                klik_kuat(loc.nth(i))
                kotak.wait_for(state="visible", timeout=3000)
                return
            except Exception:
                page.keyboard.press("Escape")
                page.wait_for_timeout(300)
                continue
    raise RuntimeError("pemilih alamat domisili tidak ditemukan")


def isi_wilayah(page, kotak, nilai, nama_opsi):
    try:
        tb = page.get_by_role("textbox", name=kotak)
        tb.wait_for(state="visible", timeout=6000)
        klik_kuat(tb)
        tb.fill(nilai)
        page.wait_for_timeout(600)
        klik_opsi(page, nama_opsi, nilai)
    except Exception as e:
        raise RuntimeError(f"{kotak} '{nilai}': {detail_error(e)}")


def ganti_level(page, i, bagian_sekarang, prov, kab, kec, kel):
    """Ganti satu tingkat alamat (0=provinsi, 1=kab/kota, 2=kecamatan, 3=kelurahan).

    Bila kotak cari tingkat itu belum tampil, klik dulu tombol tingkat tersebut
    (bernama nilai yang sekarang terpilih, mis. 'DEMPEL'), lalu pilih nilai dari CSV.
    """
    kotak_nama, nilai, nama_opsi = [
        ("Cari Provinsi", prov, [prov]),
        ("Cari Kabupaten/Kota", kab, [kab, f"KABUPATEN {kab}", f"KOTA {kab}"]),
        ("Cari Kecamatan", kec, [kec]),
        ("Cari Kelurahan", kel, [kel]),
    ][i]
    try:
        tb = page.get_by_role("textbox", name=kotak_nama)
        if not tb.is_visible() and bagian_sekarang and len(bagian_sekarang) > i:
            sekarang = bagian_sekarang[i]
            klik_opsi(page, [sekarang], sekarang, timeout=4000)      # aktifkan tingkat ini
        try:
            tb.wait_for(state="visible", timeout=5000)
            klik_kuat(tb)
            tb.fill(nilai)
            page.wait_for_timeout(600)
        except Exception:
            pass                                    # daftar bisa tampil tanpa kotak cari
        klik_opsi(page, nama_opsi, nilai)
    except Exception as e:
        raise RuntimeError(f"{kotak_nama} '{nilai}': {detail_error(e)}")


POLA_RINGKAS_ALAMAT = re.compile(r"^\s*[A-Z][A-Z .'\-]+,\s*(KABUPATEN|KOTA)\s", re.I)
AWALAN_WILAYAH = re.compile(r"^(KABUPATEN|KOTA|KECAMATAN|KELURAHAN|DESA|KEL\.?|KEC\.?)\s+")
POLA_JENJANG = re.compile(r"^\s*Kelas\s*\d+\s*$")
SEL_JENJANG_IKON = "div:nth-child(6) > div > div > div > div:nth-child(2) > .relative > .m-auto > .icon"


def bersih_wilayah(s):
    return AWALAN_WILAYAH.sub("", norm(s).upper())


def alamat_sama(teks, prov, kab, kec, kel):
    """Bandingkan teks ringkasan alamat di form ('JAWA TENGAH, KABUPATEN WONOSOBO, ...') dengan CSV."""
    bagian = [bersih_wilayah(p) for p in (teks or "").split(",")]
    target = [bersih_wilayah(x) for x in (prov, kab, kec, kel)]
    return bagian[:4] == target or all(t in bagian for t in target)


def ringkasan_alamat(page):
    """Elemen ringkasan alamat domisili yang sudah terisi (bila ada)."""
    loc = page.get_by_text(POLA_RINGKAS_ALAMAT)
    for i in range(loc.count()):
        try:
            if loc.nth(i).is_visible():
                return loc.nth(i)
        except Exception:
            pass
    return None


def kandidat_ringkasan(page, prov):
    """Semua teks bentuk 'X, KABUPATEN Y, ...' yang terlihat, urut dari yang paling mirip kolom
    alamat domisili (berawalan provinsi CSV, bagian paling banyak). Baris lokasi sekolah
    ('KALIBAWANG, KABUPATEN WONOSOBO') ikut terdaftar tapi di urutan belakang."""
    hasil = []
    loc = page.get_by_text(POLA_RINGKAS_ALAMAT)
    for i in range(loc.count()):
        try:
            if not loc.nth(i).is_visible():
                continue
            teks = norm(loc.nth(i).inner_text())
        except Exception:
            continue
        bagian = [b for b in teks.split(",") if b.strip()]
        awal_prov = bersih_wilayah(bagian[0]) == bersih_wilayah(prov) if bagian else False
        hasil.append((0 if awal_prov else 1, -len(bagian), i, loc.nth(i), teks))
    hasil.sort(key=lambda x: x[:3])
    return [(h[3], h[4]) for h in hasil]


def jenjang_terpilih(page):
    """Elemen yang menampilkan jenjang yang sudah terpilih ('Kelas 2'), bila ada."""
    loc = page.get_by_text(POLA_JENJANG)
    for i in range(loc.count()):
        try:
            if loc.nth(i).is_visible():
                return loc.nth(i)
        except Exception:
            pass
    return None


SEL_JENJANG_BOX = "div:nth-child(6) > div > div > div > div:nth-child(2) > .relative"


def baca_jenjang(page):
    """Return (angka, teks). angka='5' bila sudah terpilih, '' bila masih kosong, None bila tak terbaca."""
    # 1) kotak jenjang menurut rekaman
    try:
        box = page.locator(SEL_JENJANG_BOX).first
        if box.count() and box.is_visible():
            teks = norm(box.inner_text())
            m = re.search(r"kelas\s*(\d+)", teks, re.I)
            if m:
                return m.group(1), teks
            if re.search(r"pilih jenjang", teks, re.I):
                return "", teks
    except Exception:
        pass
    # 2) teks 'Kelas N' yang terlihat di form langkah 2 (boleh ada teks lain di elemen yang sama)
    ruang = page.locator(".step-2")
    akar = ruang.first if ruang.count() else page
    loc = akar.get_by_text(re.compile(r"Kelas\s*\d+", re.I))
    for i in range(loc.count()):
        try:
            if not loc.nth(i).is_visible():
                continue
            teks = norm(loc.nth(i).inner_text())
            m = re.search(r"kelas\s*(\d+)", teks, re.I)
            if m and len(teks) <= 40:
                return m.group(1), teks
        except Exception:
            pass
    # 3) masih kosong
    t = page.get_by_text("Pilih jenjang pendidikan")
    if t.count() and t.first.is_visible():
        return "", "Pilih jenjang pendidikan"
    return None, ""


def teks_form(page):
    """Teks yang tampil di form langkah 2 ditambah nilai semua kolom isian (input/textarea)."""
    ruang = page.locator(".step-2")
    akar = ruang.first if ruang.count() else page.locator("body")
    try:
        teks = norm(akar.inner_text())
    except Exception:
        teks = ""
    try:
        nilai = akar.evaluate("el => Array.from(el.querySelectorAll('input, textarea'))"
                              ".map(i => i.value).filter(v => v).join(' | ')")
    except Exception:
        nilai = ""
    return teks + " | " + norm(nilai)


def isi_data_pendukung(page, d):
    """Isi/cek form data pendukung (langkah 2 pendaftaran).

    Bila sebagian sudah terisi dari data peserta, isian dicek terhadap CSV dan
    hanya yang berbeda yang diubah (jenjang, alamat domisili, detail alamat).
    """
    kelas = norm(d["KELAS"])
    jenjang = kelas if kelas.lower().startswith("kelas") else f"Kelas {kelas}"
    sekolah_csv = norm(d["SEKOLAH"])
    alamat_csv = norm(d["ALAMAT"])
    prov, kab, kec, kel = (norm(d[k]).upper() for k in ("PROVINSI", "KAB_KOTA", "KECAMATAN", "KELURAHAN"))

    def langkah(nama, fn):
        try:
            fn()
        except Exception as e:
            raise RuntimeError(f"form data pendukung gagal di '{nama}': {detail_error(e)} "
                               f"[tombol terlihat: {daftar_tombol(page)[:100]}]")

    def terlihat(pola):
        """True bila ada teks sesuai `pola` yang tampil di form (langkah 2)."""
        ruang = page.locator(".step-2")
        akar = ruang.first if ruang.count() else page
        loc = akar.get_by_text(pola)
        for i in range(loc.count()):
            try:
                if loc.nth(i).is_visible():
                    return True
            except Exception:
                pass
        return False

    def status_nikah():
        if terlihat(re.compile(r"^\s*Belum Menikah\s*$", re.I)):
            print("      status pernikahan sudah 'Belum Menikah', dilewati")
            return
        page.locator(".step-2 > div > div > .relative > .m-auto > .icon").first.click()
        page.get_by_text("Belum Menikah").last.click()

    def disabilitas():
        if terlihat(re.compile(r"^\s*Tidak memiliki disabilitas\s*$", re.I)):
            print("      disabilitas sudah 'Tidak memiliki disabilitas', dilewati")
            return
        page.locator(".step-2 > div:nth-child(2) > div > .relative > .m-auto > .icon").first.click()
        page.get_by_text("Tidak memiliki disabilitas").last.click()

    def sekolah():
        isi = teks_form(page)
        if re.search(re.escape(sekolah_csv), isi, re.I):
            print("      nama sekolah sudah sesuai CSV, dilewati")
            return
        m = re.search(r"\b(SD|MI|SMP|MTS|SMA|MA)\b[A-Z0-9 .'\-]{3,40}", isi)
        print(f"      nama sekolah di form: '{m.group(0).strip() if m else 'tidak terbaca'}', "
              f"dipilih '{sekolah_csv}' (jenjang bisa ter-reset, akan dicek lagi)")
        page.locator(".relative.border-1.border-solid.rounded-lg > .m-auto > .icon").first.click()
        klik_opsi(page, [sekolah_csv], sekolah_csv)

    def pilih_jenjang():
        target = re.sub(r"\D", "", jenjang)
        angka, teks = baca_jenjang(page)
        if angka is None:
            ruang = page.locator(".step-2")
            mentah = norm(ruang.first.inner_text())[:160] if ruang.count() else ""
            raise RuntimeError(f"kolom jenjang tidak terbaca; isi form: {mentah}")
        if angka == target:
            print(f"      jenjang sudah sesuai ({teks}), dilewati")
            return
        print(f"      jenjang di form '{teks}', diganti menjadi '{jenjang}'")
        pembuka = [page.locator(SEL_JENJANG_IKON).first,
                   page.get_by_text("Pilih jenjang pendidikan").first,
                   page.locator(SEL_JENJANG_BOX).first]
        galat = ""
        for loc in pembuka:
            try:
                if not loc.is_visible():
                    continue
                klik_kuat(loc)
                klik_opsi(page, [jenjang], jenjang, timeout=3000)
                break
            except Exception as e:
                galat = detail_error(e, 120)
        else:
            raise RuntimeError(f"dropdown jenjang tidak bisa dibuka/dipilih ({galat})")
        page.wait_for_timeout(500)
        angka2, teks2 = baca_jenjang(page)
        if angka2 != target:
            raise RuntimeError(f"jenjang setelah dipilih masih '{teks2}', seharusnya '{jenjang}'")

    def detail():
        tb = page.get_by_role("textbox", name="Detail Alamat Domisili *")
        if norm(tb.input_value()) == alamat_csv:
            return
        tb.click()
        tb.press("ControlOrMeta+a")
        tb.fill(alamat_csv)

    def alamat():
        kotak = page.get_by_role("textbox", name="Cari Provinsi")
        bagian_sekarang = None
        if not kotak.is_visible():
            kandidat = kandidat_ringkasan(page, prov)
            for _, teks in kandidat:
                if alamat_sama(teks, prov, kab, kec, kel):
                    print("      alamat domisili sudah sesuai CSV, dilewati")
                    return
            terbuka = False
            for loc, teks in kandidat:
                print(f"      mencoba membuka alamat domisili lewat teks: ({teks[:70]})")
                try:
                    klik_kuat(loc)
                    kotak.wait_for(state="visible", timeout=3000)
                    terbuka = True
                    bagian_sekarang = [b.strip() for b in teks.split(",") if b.strip()]
                    break
                except Exception:
                    page.keyboard.press("Escape")        # tutup dropdown lain yang tak sengaja terbuka
                    page.wait_for_timeout(300)
            if not terbuka:
                buka_alamat(page)
        else:
            print("      pemilih alamat sudah terbuka")

        target = [prov, kab, kec, kel]
        mulai = 0
        if bagian_sekarang and len(bagian_sekarang) >= 4:
            for i in range(4):
                if bersih_wilayah(bagian_sekarang[i]) != bersih_wilayah(target[i]):
                    mulai = i
                    break
        nama_tingkat = ["provinsi", "kabupaten/kota", "kecamatan", "kelurahan"]
        print(f"      alamat berbeda mulai dari {nama_tingkat[mulai]}, diganti sesuai CSV")
        for i in range(mulai, 4):
            ganti_level(page, i, bagian_sekarang if i == mulai else None, prov, kab, kec, kel)
        page.wait_for_timeout(800)
        # pastikan ringkasan alamat di form kini sama dengan CSV (bila ringkasan lengkap terbaca)
        utama = [t for _, t in kandidat_ringkasan(page, prov)
                 if len([b for b in t.split(",") if b.strip()]) >= 4]
        if utama and not any(alamat_sama(t, prov, kab, kec, kel) for t in utama):
            raise RuntimeError(f"alamat setelah diganti masih '{utama[0][:70]}'")

    def verifikasi():
        # memilih alamat bisa mengubah isian lain: cek jenjang dan detail alamat sekali lagi
        pilih_jenjang()
        detail()

    try:                                   # tunggu form + data bawaan selesai dimuat
        page.locator(".step-2").first.wait_for(state="visible", timeout=8000)
    except Exception:
        pass
    page.wait_for_timeout(1200)

    langkah("status pernikahan", status_nikah)
    langkah("penyandang disabilitas", disabilitas)
    langkah("nama sekolah", sekolah)
    langkah("jenjang pendidikan", pilih_jenjang)
    langkah("detail alamat", detail)
    langkah("alamat domisili", alamat)
    langkah("verifikasi jenjang/detail alamat", verifikasi)
    # RT dan RW sengaja dikosongi


def proses_daftar(page, d, opts):
    buka_halaman_daftar(page)
    klik_terlihat(page, "Daftar Baru", exact=False)
    page.get_by_role("textbox", name="NIK *").fill(d["NIK"])
    page.get_by_role("button", name="Cek NIK").click()

    hasil = None
    for _ in range(40):
        if atasi_bug(page, cepat=True):
            raise RuntimeError("situs bermasalah setelah Cek NIK (popup/Service Unavailable)")
        if page.get_by_role("button", name="Gunakan Data").first.is_visible():
            hasil = "ditemukan"
            break
        if page.get_by_text(POLA_TAK_DITEMUKAN).first.is_visible():
            hasil = "tidak_ditemukan"
            break
        page.wait_for_timeout(500)
    if hasil is None:
        foto_gagal(page, d, "a")
        atasi_bug(page)
        raise RuntimeError("tidak ada respon dari Cek NIK dalam 20 detik (loading/bug situs)")
    if opts.dry_run:
        return "DRY_RUN", f"NIK {hasil.replace('_', ' ')}, akan didaftarkan" + (
            " (isi manual)" if hasil == "tidak_ditemukan" else "")

    if hasil == "ditemukan":
        klik_terlihat(page, "Gunakan Data", exact=False)
    else:
        if not (ada(d["WA"]) and ada(d["TGL_LAHIR"]) and ada(d["JENIS_KELAMIN"]) and ada(d["NAMA"])):
            return "PERLU_MANUAL", "NIK tidak ditemukan dan data manual (nama/tgl lahir/JK/WA) tidak lengkap"
        tangani_popup(page)
        isi_manual(page, d)

    klik_terlihat(page, "Selanjutnya", exact=False)
    kode, layanan = baca_hasil_validasi(page)
    if kode == "bug":
        raise RuntimeError("situs bermasalah setelah klik Selanjutnya (popup/Service Unavailable)")

    if kode == "sudah":                                   # skenario 1 dan 2
        klik_opsional(page, "Kembali", exact=True)
        return status_sudah(layanan), f"sudah menerima layanan {layanan or '(jenis tidak terbaca)'}"
    if kode == "dukcapil":                                # skenario 5
        klik_opsional(page, "Periksa Kembali", exact=False)
        return "NIK_TIDAK_ADA_DUKCAPIL", ("NIK tidak terdapat di database Kependudukan "
                                          "(kemungkinan NIK di CSV salah); dilewati")
    if kode == "tidak_valid":                             # skenario 6
        klik_opsional(page, "Periksa Kembali", exact=False)
        return "DATA_TIDAK_VALID", "data peserta tidak valid (tidak cocok dengan KTP); dilewati sesuai kebijakan"
    if kode == "tidak_jelas":
        foto_gagal(page, d, "a")
        return "PERLU_MANUAL", "setelah Selanjutnya tidak muncul popup hasil yang dikenali"

    # kode == "valid": skenario 3 dan 4
    kosong = [k for k in WAJIB_PENDUKUNG if not ada(d.get(k))]
    if kosong:
        return "PERLU_MANUAL", f"kolom CSV untuk data pendukung kosong: {', '.join(kosong)}"
    klik_terlihat(page, "Lanjutkan", exact=False)
    try:
        isi_data_pendukung(page, d)
    except Exception as e:
        foto_gagal(page, d, "a")
        return "PERLU_MANUAL", str(e)[:650]

    klik_terlihat(page, "Selanjutnya", exact=False)
    for _ in range(40):
        if page.get_by_role("button", name="Tutup").first.is_visible():
            klik_opsional(page, "Tutup", exact=False)
            return "TERDAFTAR", "diisi manual" if hasil == "tidak_ditemukan" else ""
        if page.get_by_text(re.compile("sudah menerima layanan", re.I)).first.is_visible():
            m = POLA_LAYANAN.search(norm(page.inner_text("body")))
            lay = norm(m.group(1)).upper() if m else ""
            klik_opsional(page, "Kembali", exact=True)
            return status_sudah(lay), f"sudah menerima layanan {lay}"
        page.wait_for_timeout(500)
    foto_gagal(page, d, "a")
    return "PERLU_MANUAL", "hasil akhir tidak dikenali (ada kolom wajib yang belum terisi?)"


def fase_a(page, data, opts, selesai):
    antrian = [d for d in data if selesai.get(("a", d["NIK"])) not in STATUS_AKHIR["a"]]
    PULIH["url"] = URL_DAFTAR
    print(f"\n== Pendaftaran: {len(antrian)} siswa ==")
    if not antrian and data:
        st_log = ", ".join(sorted({f"{x['NIK'][-4:]}={selesai.get(('a', x['NIK']))}" for x in data}))
        print(f"  (dilewati: sudah berstatus akhir di {LOG_FILE}: {st_log}. "
              f"Pakai --ulangi untuk memproses ulang)")
    for n, d in enumerate(antrian, 1):
        if opts.maks and n > opts.maks:
            return
        st = None
        for percobaan in (1, 2):
            try:
                st, pesan = proses_daftar(page, d, opts)
                tulis_log("a", d, st, pesan)
                break
            except Exception as e:
                if "has been closed" in str(e):
                    print("\n!! Browser/halaman ditutup. Proses dihentikan; progres tersimpan di", LOG_FILE)
                    return
                foto_gagal(page, d, "a")
                try:
                    goto_aman(page, URL_DAFTAR)
                except Exception as e3:
                    if "has been closed" in str(e3):
                        print("\n!! Browser/halaman ditutup. Proses dihentikan; progres tersimpan di", LOG_FILE)
                        return
                if percobaan == 2 or opts.dry_run:
                    st = "GAGAL"
                    tulis_log("a", d, "GAGAL", detail_error(e, 500))
                    break
                print(f"    !! gagal ({detail_error(e, 120)}); halaman dimuat ulang, mencoba NIK ini sekali lagi")
        if opts.berhenti_saat_gagal and st in ("PERLU_MANUAL", "GAGAL"):
            input("    Halaman dibiarkan terbuka untuk diperiksa. Tekan Enter untuk lanjut (halaman akan dimuat ulang): ")
        try:
            goto_aman(page, URL_DAFTAR)
        except Exception:
            pass
        time.sleep(JEDA)


# ============================ main ============================
def main():
    ap = argparse.ArgumentParser(description="Input otomatis CKG Sekolah dari bersih.csv")
    ap.add_argument("csv", help="path bersih.csv")
    ap.add_argument("--fase", choices=["a", "b", "ab"], default="b")
    ap.add_argument("--sekolah")
    ap.add_argument("--kelas")
    ap.add_argument("--nik")
    ap.add_argument("--maks", type=int, default=0, help="batasi jumlah siswa (0 = semua)")
    ap.add_argument("--dry-run", action="store_true", help="tidak mengubah data di web")
    ap.add_argument("--tanya-sebelum-selesai", action="store_true")
    ap.add_argument("--abaikan-status", action="store_true",
                    help="di tab Sedang Pemeriksaan tetap buka semua bagian (jangan lewati yang sudah hijau/Sudah)")
    ap.add_argument("--berhenti-saat-gagal", action="store_true",
                    help="fase A: bila PERLU_MANUAL/GAGAL, biarkan halaman terbuka dan tunggu Enter "
                         "sebelum dimuat ulang (untuk memeriksa kondisi form)")
    ap.add_argument("--ulangi", action="store_true",
                    help="abaikan status akhir di log_input.csv: proses ulang siswa yang tercatat "
                         "TERDAFTAR/SELESAI/CLEAR")
    ap.add_argument("--hanya-selesaikan", action="store_true",
                    help="jangan isi form; buka siswa di tab Sedang Pemeriksaan lalu langsung klik "
                         "'Selesaikan Layanan' (untuk siswa yang semua bagiannya sudah terisi)")
    ap.add_argument("--tahan-koreksi", action="store_true",
                    help="baris dengan PERLU_KOREKSI tidak diselesaikan layanannya")
    opts = ap.parse_args()

    with open(opts.csv, encoding="utf-8-sig", newline="") as f:
        data = [r for r in csv.DictReader(f) if r.get("PROSES") == "YA"]
    if opts.sekolah:
        data = [d for d in data if d["SEKOLAH"].upper() == opts.sekolah.upper()]
    if opts.kelas:
        data = [d for d in data if d["KELAS"] == str(opts.kelas)]
    if opts.nik:
        daftar_nik = {x.strip() for x in opts.nik.split(",") if x.strip()}
        data = [d for d in data if d["NIK"] in daftar_nik]
    if not data:
        sys.exit("Tidak ada baris yang cocok (PROSES=YA) dengan filter yang diberikan.")
    print(f"{len(data)} siswa akan dipertimbangkan. Dry-run: {opts.dry_run}")

    from playwright.sync_api import sync_playwright
    selesai = {} if opts.ulangi else baca_log_selesai()
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(PROFIL_DIR, headless=False, viewport=None)
        ctx.set_default_timeout(TIMEOUT)
        page = ctx.pages[0] if ctx.pages else ctx.new_page()
        page.on("dialog", lambda dlg: dlg.accept())   # 'Tinggalkan halaman?' tidak menahan navigasi
        try:
            tunggu_login(page)
            if "a" in opts.fase:
                fase_a(page, data, opts, selesai)
                selesai = {} if opts.ulangi else baca_log_selesai()
            if "b" in opts.fase:
                fase_b(page, data, opts, selesai)
        except KeyboardInterrupt:
            print("\nDihentikan operator. Progres tersimpan di", LOG_FILE)
        finally:
            try:
                ctx.close()
            except Exception:
                pass
    if RINGKAS:
        print("\nRingkasan:")
        for (fs, st), n in sorted(RINGKAS.items()):
            print(f"  fase {fs.upper()}  {st:22} {n}")
    print(f"\nSelesai. Lihat {LOG_FILE} dan folder '{GAGAL_DIR}' (screenshot kegagalan).")


if __name__ == "__main__":
    main()
