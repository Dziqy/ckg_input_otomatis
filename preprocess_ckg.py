#!/usr/bin/env python3
"""
Pra-proses CSV CKG Sekolah -> bersih.csv + laporan_warning.csv

Pemakaian:
    python preprocess_ckg.py data_siswa.csv
    python preprocess_ckg.py data_siswa.csv --out hasil
    python preprocess_ckg.py data_siswa.csv --ketat-nik      (ketidakcocokan NIK menahan baris; bawaan: hanya WARNING)

Catatan:
- Semua kolom dibaca sebagai teks (NIK tidak rusak jadi 3.3E+15).
- Kolom GULA DARAH dan LP diabaikan. KEBUGARAN hanya dipakai kelas 4-6.
- Kolom kosong tidak pernah diisi angka rekaan: dibiarkan kosong (dilewati saat input).
"""
import argparse
import csv
import re
import sys
from datetime import datetime
from pathlib import Path

# ---------------- Konfigurasi kebijakan tim ----------------
AKTIVITAS_FISIK_HARI = "6"          # kelas 4-6, dua pertanyaan jumlah hari
# Batas KERAS dari web SATUSEHAT: di luar batas -> nilai dikosongkan (web pasti menolak)
BATAS_WEB = {
    "TB": (70, 220),
    "TD SISTOLIK": (0.99, 300),
    "TD DIASTOLIK": (0.99, 300),
}
# Batas WAJAR: di luar batas -> hanya ditandai PERLU_KOREKSI, nilai tetap diisi
BATAS_WAJAR = {
    "BB": (8, 150),
}
OPSI_KEBUGARAN = ["Baik sekali", "Baik", "Cukup", "Kurang", "Kurang sekali"]
# -----------------------------------------------------------

KELUARAN = [
    "PROSES", "NIK", "NAMA", "KELAS", "SEKOLAH", "JENIS_KELAMIN", "TGL_LAHIR",
    "WA", "PROVINSI", "KAB_KOTA", "KECAMATAN", "KELURAHAN", "ALAMAT",
    "BB", "TB", "TD_SISTOL", "TD_DIASTOL", "KARIES", "KACAMATA",
    "KEBUGARAN", "MENSTRUASI", "AKTIVITAS_FISIK_HARI", "DEFAULT_DIPAKAI", "CATATAN_NIK", "PERLU_KOREKSI", "CATATAN_DATA",
]


def bersih(s):
    return re.sub(r"\s+", " ", (s or "").strip())


def parse_tanggal(s):
    s = bersih(s)
    for fmt in ("%Y/%m/%d", "%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            pass
    return None


def angka(s):
    s = bersih(s).replace(",", ".")
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return "BAD"


def fmt_angka(v):
    return str(int(v)) if float(v).is_integer() else str(v)


def map_karies(s):
    t = bersih(s).lower().replace(" ", "")
    if not t:
        return "", None
    if t in ("0", "tidakada", "tidak", "-", "nol"):
        return "Tidak ada", None
    if t in (">3", "≥4", "4+", ">=4", "lebihdari3"):
        return ">3", None
    if t in ("1", "2", "3"):
        return t, None
    if t.isdigit() and int(t) > 3:
        return ">3", None
    return "", f"nilai karies tidak dikenali: '{s}'"


def map_yatidak(s):
    t = bersih(s).lower()
    if not t:
        return "", None
    if t in ("ya", "y", "1", "iya"):
        return "Ya", None
    if t in ("tidak", "t", "n", "0", "tdk"):
        return "Tidak", None
    return "", f"nilai tidak dikenali (harus Ya/Tidak): '{s}'"


def map_kebugaran(s):
    t = bersih(s).lower()
    if not t:
        return "", None
    for opsi in OPSI_KEBUGARAN:
        if t == opsi.lower():
            return opsi, None
    return "", f"nilai kebugaran tidak dikenali: '{s}'"


def normal_wa(s):
    d = re.sub(r"\D", "", s or "")
    if d.startswith("62"):
        d = d[2:]
    d = d.lstrip("0")
    return d


def baca_csv(path):
    raw = Path(path).read_text(encoding="utf-8-sig", errors="replace")
    try:
        dialect = csv.Sniffer().sniff(raw.split("\n", 1)[0], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    rd = csv.reader(raw.splitlines(), dialect)
    baris = list(rd)
    header = [h.strip().upper() for h in baris[0]]
    data = []
    for i, r in enumerate(baris[1:], start=2):
        if not any(c.strip() for c in r):
            continue
        row = {h: (r[j] if j < len(r) else "") for j, h in enumerate(header) if h}
        data.append((i, row))
    return data


def proses(path, out_dir, ketat_nik, tukar=True):
    data = baca_csv(path)
    hasil, lap = [], []
    nik_terlihat = {}

    for no, r in data:
        pesan = []  # (level, kolom, teks)

        def add(level, kolom, teks):
            pesan.append((level, kolom, teks))

        nama = bersih(r.get("NAMA"))
        catatan_nik = []
        koreksi = []
        catatan_data = []
        nik_raw = bersih(r.get("NIK"))
        nik = re.sub(r"\D", "", nik_raw)
        if re.search(r"[eE]\+", nik_raw):
            add("ERROR", "NIK", f"NIK rusak (notasi ilmiah Excel): {nik_raw}")
        elif not re.fullmatch(r"\d{16}", nik):
            add("ERROR", "NIK", f"NIK harus 16 digit: '{nik_raw}'")

        if re.fullmatch(r"\d{16}", nik):
            if nik in nik_terlihat:
                add("ERROR", "NIK", f"NIK ganda (sudah ada di baris {nik_terlihat[nik]})")
            else:
                nik_terlihat[nik] = no

        # kelas
        m = re.search(r"\d+", bersih(r.get("KELAS")))
        kelas = int(m.group()) if m else None
        if kelas is None or not 1 <= kelas <= 6:
            add("ERROR", "KELAS", f"kelas harus 1-6: '{r.get('KELAS')}'")
            kelas = None

        # jenis kelamin
        jk_raw = bersih(r.get("JENIS KELAMIN")).upper()
        jk = {"L": "Laki-laki", "P": "Perempuan"}.get(jk_raw[:1]) if jk_raw else None
        if not jk:
            add("ERROR", "JENIS KELAMIN", f"harus L/P: '{r.get('JENIS KELAMIN')}'")

        # tanggal lahir + cek silang dengan NIK
        dob = parse_tanggal(r.get("TANGGAL LAHIR"))
        if not dob:
            add("ERROR", "TANGGAL LAHIR", f"format tanggal tidak dikenali: '{r.get('TANGGAL LAHIR')}'")
        if re.fullmatch(r"\d{16}", nik):
            dd, mm, yy = int(nik[6:8]), int(nik[8:10]), int(nik[10:12])
            nik_perempuan = dd > 40
            dd_asli = dd - 40 if nik_perempuan else dd
            lv = "ERROR" if ketat_nik else "WARNING"
            if dob and (dob.day, dob.month, dob.year % 100) != (dd_asli, mm, yy):
                catatan_nik.append("TGL_LAHIR_BEDA")
                add(lv, "NIK", f"tanggal lahir di NIK ({dd_asli:02d}-{mm:02d}-{yy:02d}) "
                               f"tidak cocok dengan kolom tanggal lahir ({dob:%d-%m-%Y})")
            if jk and (jk == "Perempuan") != nik_perempuan:
                catatan_nik.append("JK_BEDA")
                add(lv, "NIK", "jenis kelamin di NIK tidak cocok dengan kolom JENIS KELAMIN")

        # WA
        wa = normal_wa(r.get("NO WHATSAPP"))
        if not wa:
            add("WARNING", "NO WHATSAPP", "kosong (isi manual hanya diperlukan bila NIK tidak ditemukan di web)")
        elif not (wa.startswith("8") and 9 <= len(wa) <= 13):
            add("WARNING", "NO WHATSAPP", f"format tidak lazim setelah normalisasi: '{wa}'")

        # sekolah dan alamat
        sekolah = bersih(r.get("SEKOLAH")).upper()
        if not sekolah:
            add("ERROR", "SEKOLAH", "kosong")

        # angka pemeriksaan
        # --- penukaran otomatis BB/TB (sering tertukar di CSV) ---
        bb_r, tb_r = angka(r.get("BB")), angka(r.get("TB"))
        if tukar and isinstance(bb_r, float) and isinstance(tb_r, float):
            lo_tb, hi_tb = BATAS_WEB["TB"]
            asli_valid = lo_tb <= tb_r <= hi_tb and 0 < bb_r <= tb_r
            baru_tb, baru_bb = bb_r, tb_r          # hasil jika ditukar
            tukar_valid = (lo_tb <= baru_tb <= hi_tb and 0 < baru_bb <= 0.6 * baru_tb)
            if not asli_valid and tukar_valid:
                add("WARNING", "BB/TB", f"BB dan TB DITUKAR otomatis (CSV: BB={fmt_angka(bb_r)}, "
                                        f"TB={fmt_angka(tb_r)} -> BB={fmt_angka(baru_bb)}, TB={fmt_angka(baru_tb)})")
                r = dict(r)
                r["BB"], r["TB"] = str(fmt_angka(baru_bb)), str(fmt_angka(baru_tb))
                catatan_data.append("BB_TB_DITUKAR")

        val = {}
        tb_mentah = None
        for kol in ("BB", "TB", "TD SISTOLIK", "TD DIASTOLIK"):
            a = angka(r.get(kol))
            if a == "BAD":
                add("WARNING", kol, f"bukan angka, dilewati: '{r.get(kol)}'")
                koreksi.append(kol)
                a = None
            elif a is not None:
                if kol == "BB" and a <= 0:
                    add("WARNING", kol, f"harus > 0, dilewati: {fmt_angka(a)}")
                    koreksi.append(kol)
                    a = None
                if a is not None and kol in BATAS_WEB:
                    lo, hi = BATAS_WEB[kol]
                    if not lo <= a <= hi:
                        add("WARNING", kol, f"di luar batas web ({lo}-{hi}), dikosongkan: {fmt_angka(a)}")
                        koreksi.append(kol)
                        if kol == "TB":
                            tb_mentah = a
                        a = None
                if a is not None and kol in BATAS_WAJAR:
                    lo, hi = BATAS_WAJAR[kol]
                    if not lo <= a <= hi:
                        add("WARNING", kol, f"tidak wajar ({lo}-{hi}), TETAP DIISI, perlu koreksi: {fmt_angka(a)}")
                        koreksi.append(kol)
            val[kol] = a

        bb, tb = val["BB"], val["TB"]
        if (tb is None and tb_mentah is not None and bb is not None
                and 70 <= bb <= 220 and 8 <= tb_mentah <= bb):
            add("WARNING", "BB/TB", f"kemungkinan BB dan TB TERTUKAR (BB={fmt_angka(bb)}, "
                                    f"TB={fmt_angka(tb_mentah)}); cek dan perbaiki di CSV")
        if bb is not None and tb is not None and bb > tb:
            add("WARNING", "BB/TB", f"BB ({fmt_angka(bb)}) lebih tinggi dari TB ({fmt_angka(tb)}), "
                                    f"web menolak; BB dikosongkan")
            koreksi.append("BB")
            bb = None
        if (bb is None) != (tb is None):
            add("WARNING", "BB/TB", "hanya salah satu valid, KEDUANYA dikosongkan (web butuh berpasangan)")
            koreksi.append("BB_TB_TIDAK_LENGKAP")
            bb = tb = None
        sis, dia = val["TD SISTOLIK"], val["TD DIASTOLIK"]
        if (sis is None) != (dia is None):
            add("WARNING", "TD", "hanya salah satu valid, KEDUANYA dikosongkan (web butuh berpasangan)")
            koreksi.append("TD_TIDAK_LENGKAP")
            sis = dia = None
        if sis is not None and dia > sis:
            add("WARNING", "TD", f"diastolik ({fmt_angka(dia)}) lebih tinggi dari sistolik ({fmt_angka(sis)}), "
                                 f"web menolak; KEDUANYA dikosongkan")
            koreksi.append("TD_DIA_LEBIH_TINGGI")
            sis = dia = None

        karies, e = map_karies(r.get("KARIES"))
        if e:
            add("WARNING", "KARIES", e)
        kacamata, e = map_yatidak(r.get("KACAMATA"))
        if e:
            add("WARNING", "KACAMATA", e)

        default = ["mandiri_semua_tidak", "nakes_normal_telinga_mata",
                   "kusta_frambusia_skabies_tidak_ada"]
        kebugaran, menstruasi, aktivitas = "", "", ""
        if kelas == 1:
            default.append("imunisasi_ya")
        if kelas and kelas >= 4:
            kebugaran, e = map_kebugaran(r.get("KEBUGARAN"))
            if e:
                add("WARNING", "KEBUGARAN", e)
            aktivitas = AKTIVITAS_FISIK_HARI
            default.append(f"aktivitas_fisik={AKTIVITAS_FISIK_HARI}hari")
        if jk == "Perempuan":
            menstruasi, e = map_yatidak(r.get("MENSTRUASI"))
            if e:
                add("WARNING", "MENSTRUASI", e + " -> dipakai 'Tidak'")
            if not menstruasi:
                menstruasi = "Tidak"
                default.append("menstruasi_default_tidak")

        proses_ok = not any(p[0] == "ERROR" for p in pesan)
        hasil.append({
            "PROSES": "YA" if proses_ok else "TIDAK",
            "NIK": nik, "NAMA": nama.upper(), "KELAS": kelas or "",
            "SEKOLAH": sekolah, "JENIS_KELAMIN": jk or "",
            "TGL_LAHIR": dob.isoformat() if dob else "", "WA": wa,
            "PROVINSI": bersih(r.get("PROVINSI")).upper(),
            "KAB_KOTA": bersih(r.get("KAB/KOTA")).upper(),
            "KECAMATAN": bersih(r.get("KECAMATAN")).upper(),
            "KELURAHAN": bersih(r.get("KELURAHAN")).upper(),
            "ALAMAT": bersih(r.get("ALAMAT")),
            "BB": fmt_angka(bb) if bb is not None else "",
            "TB": fmt_angka(tb) if tb is not None else "",
            "TD_SISTOL": fmt_angka(sis) if sis is not None else "",
            "TD_DIASTOL": fmt_angka(dia) if dia is not None else "",
            "KARIES": karies, "KACAMATA": kacamata,
            "KEBUGARAN": kebugaran, "MENSTRUASI": menstruasi,
            "AKTIVITAS_FISIK_HARI": aktivitas,
            "DEFAULT_DIPAKAI": ";".join(default),
            "CATATAN_NIK": ";".join(catatan_nik),
            "PERLU_KOREKSI": ";".join(sorted(set(koreksi))),
            "CATATAN_DATA": ";".join(catatan_data),
        })
        for level, kolom, teks in pesan:
            lap.append({"BARIS_CSV": no, "NIK": nik_raw, "NAMA": nama,
                        "LEVEL": level, "KOLOM": kolom, "PESAN": teks})

    for h in hasil:  # pengaman: pasangan harus konsisten
        assert bool(h["BB"]) == bool(h["TB"]), f"BB/TB tidak berpasangan: {h['NIK']}"
        assert bool(h["TD_SISTOL"]) == bool(h["TD_DIASTOL"]), f"TD tidak berpasangan: {h['NIK']}"

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    with open(out / "bersih.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=KELUARAN)
        w.writeheader()
        w.writerows(hasil)
    with open(out / "laporan_warning.csv", "w", newline="", encoding="utf-8-sig") as f:
        w = csv.DictWriter(f, fieldnames=["BARIS_CSV", "NIK", "NAMA", "LEVEL", "KOLOM", "PESAN"])
        w.writeheader()
        w.writerows(lap)

    ok = sum(1 for h in hasil if h["PROSES"] == "YA")
    print(f"Total baris      : {len(hasil)}")
    print(f"Siap diproses    : {ok}")
    print(f"Ditahan (ERROR)  : {len(hasil) - ok}")
    print(f"BB/TB ditukar    : {sum(1 for h in hasil if 'BB_TB_DITUKAR' in h['CATATAN_DATA'])} baris")
    print(f"Perlu koreksi    : {sum(1 for h in hasil if h['PERLU_KOREKSI'])} baris (kolom PERLU_KOREKSI)")
    print(f"Jumlah catatan   : {len(lap)} (lihat laporan_warning.csv)")
    print(f"Hasil di folder  : {out.resolve()}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("csv")
    ap.add_argument("--out", default="hasil")
    ap.add_argument("--ketat-nik", action="store_true")
    ap.add_argument("--tanpa-tukar", action="store_true", help="matikan penukaran otomatis BB/TB")
    a = ap.parse_args()
    proses(a.csv, a.out, a.ketat_nik, not a.tanpa_tukar)
