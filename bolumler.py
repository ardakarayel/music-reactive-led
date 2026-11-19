"""bolumler.py - kutuphane haritasindan sarki bolumlerini (giris, kita, ana,
kirilma, buildup, drop, enst, cikis) cikarir ve calma sirasinda anlik bolum
bilgisi verir. Yalniz numpy + standart kutuphane.

Akis: saniyelik kare ozellikleri -> kare durumu (K=kick, B=bas, V=vokal)
-> aralik (run) listesi, kisa aralik birlestirme -> tur atama -> drop
hizalama. Tum esikler sarkiya gore goreli (medyan / yuzdelik)."""

import bisect
import math

import numpy as np

TURLER = ("giris", "kita", "ana", "kirilma", "buildup", "drop", "enst", "cikis")

# --- ayarlar (hepsi oran ya da sure; sarkiya gore mutlak seviye icermez) ---
KICK_PENCERE = 2.0      # kick yogunlugu penceresi (sn)
KICK_ORAN = 0.5         # yogunluk < medyan*0.5 -> kick yok
BAS_ORAN = 0.25         # bas < p90*0.25 -> bas yok
BAS_YOK_SARKI = 0.15    # p90 bunun altindaysa sarkida bas bilgisi yok say
VOKAL_ORAN = 0.35       # vokal_var ortalamasi bunun altindaysa vokalsiz
MIN_BOLUM = 3.0         # bundan kisa aralik komsuya katilir
MINI_KIRILMA = 1.0      # iki yanı kickli kisa kick boslugu kirilma kalir
DROP_UZUN = 16.0        # drop bolumunun en cok suresi
DROP_MIN_ONCE = 6.0     # drop sayilmak icin kirilma+buildup en az bu kadar
KICK_HIZA = 0.5         # drop hizalama: sinirdan en cok bu kadar sonraki kick
CIKIS_SON = 0.0         # (ayrildi) sondaki kicksiz aralik cikis olur


def _yumusat(a):
    """3 karelik (3 sn) hareketli ortalama; uclarda en yakin deger tekrarlanir."""
    if a.size < 3:
        return a
    p = np.concatenate(([a[0]], a, [a[-1]]))
    return (p[:-2] + p[1:-1] + p[2:]) / 3.0


def _kick_hizala(bolumler, kick, iv):
    """Kicksiz (giris/kirilma/cikis) ile kickli bolum arasindaki siniri gercek
    kick anina oturtur: kickin kesildigi an = son kick + 1 vurus; geri geldigi
    an = ilk kick. Saniye karesinin 1-2 sn'lik belirsizligini giderir."""
    kicksiz = ("giris", "kirilma", "cikis")
    if len(kick) == 0 or iv is None:
        return
    for i in range(1, len(bolumler)):
        sol, sag = bolumler[i - 1], bolumler[i]
        b = sag[0]
        if sag[2] == "drop":
            continue
        a, z = np.searchsorted(kick, b - 2.0), np.searchsorted(kick, b + 2.0)
        pencere = kick[a:z]
        if pencere.size == 0:
            continue
        if sol[2] not in kicksiz and sag[2] in kicksiz:
            nb = float(pencere[-1]) + iv
        elif sol[2] in kicksiz and sag[2] not in kicksiz:
            nb = float(pencere[0])
        else:
            continue
        if nb - sol[0] >= 0.5 and sag[1] - nb >= 0.5:
            sol[1] = nb
            sag[0] = nb


def _kare_ozellikleri(h):
    sure = float(h["sure"])
    hz = float(h.get("hz", 50))
    n = max(1, int(math.ceil(sure)))
    kick = np.asarray(h.get("kick", []), dtype=float)
    kick = np.sort(kick[np.isfinite(kick)])
    bas = np.nan_to_num(np.asarray(h.get("bas", []), dtype=float))
    vok = np.nan_to_num(np.asarray(h.get("vokal_var", []), dtype=float))

    i = np.arange(n, dtype=float)
    lo = i + 0.5 - KICK_PENCERE / 2.0
    hi = i + 0.5 + KICK_PENCERE / 2.0
    kd = (np.searchsorted(kick, hi) - np.searchsorted(kick, lo)) / KICK_PENCERE

    def saniyelik(a):
        out = np.zeros(n)
        if a.size == 0:
            return out
        for s in range(n):
            seg = a[int(s * hz):int((s + 1) * hz)]
            if seg.size:
                out[s] = seg.mean()
        return out

    return n, kd, _yumusat(saniyelik(bas)), _yumusat(saniyelik(vok)), bas, kick, hz


def _durumlar(kd, bas_s, vok_s, bas_ham):
    nz = kd[kd > 0]
    ref_k = float(np.median(nz)) if nz.size else 0.0
    K = kd >= KICK_ORAN * ref_k if ref_k > 0 else np.zeros(len(kd), bool)
    p90 = float(np.percentile(bas_ham, 90)) if bas_ham.size else 0.0
    if p90 < BAS_YOK_SARKI:
        B = K.copy()           # bas bilgisi yok: kick'li kisim "dolu" sayilir
        bas_esik = None
    else:
        bas_esik = BAS_ORAN * p90
        B = bas_s > bas_esik
    V = vok_s >= VOKAL_ORAN
    return K, B, V, bas_esik


def _kod(k, b):
    # S: kick yok bas yok, O: yalniz bas, K: yalniz kick, D: ikisi de
    if k and b:
        return "D"
    if k:
        return "K"
    if b:
        return "O"
    return "S"


def _araliklar(K, B, V):
    """Kare dizilerini (kod, vokal) aralik listesine cevirir: [bas, son, kod, vokal]."""
    n = len(K)
    runs = []
    for i in range(n):
        kod = _kod(bool(K[i]), bool(B[i]))
        v = bool(V[i]) if kod == "D" else True   # vokal ayrimi yalniz kick+bas'ta
        if runs and runs[-1][2] == kod and runs[-1][3] == v:
            runs[-1][1] = i + 1
        else:
            runs.append([i, i + 1, kod, v])
    return runs


def _birlestir(runs, min_bolum):
    """3 sn'den kisa aralik komsuya katilir (en kisa once). Iki yani kickli
    1 sn+ kick boslugu (S/O) 'mini kirilma' olarak korunur."""
    def korunur(idx):
        r = runs[idx]
        if idx == 0 or idx == len(runs) - 1:
            return False
        if r[2] not in ("S", "O"):
            return False
        if r[1] - r[0] < MINI_KIRILMA:
            return False
        return runs[idx - 1][2] in ("K", "D") and runs[idx + 1][2] in ("K", "D")

    while len(runs) > 1:
        aday = [(r[1] - r[0], i) for i, r in enumerate(runs)
                if (r[1] - r[0]) < min_bolum and not korunur(i)]
        if not aday:
            break
        _, i = min(aday)
        if i == 0:
            j = 1
        elif i == len(runs) - 1:
            j = i - 1
        else:
            sol = runs[i - 1][1] - runs[i - 1][0]
            sag = runs[i + 1][1] - runs[i + 1][0]
            j = i - 1 if sol >= sag else i + 1
        a, b = sorted((i, j))
        runs[a] = [runs[a][0], runs[b][1],
                   runs[j][2], runs[j][3]]
        del runs[b]
        # birlesen aralik komsu ile ayni durumdaysa kaynastir
        k = a
        while k > 0 and runs[k - 1][2] == runs[k][2] and runs[k - 1][3] == runs[k][3]:
            runs[k - 1][1] = runs[k][1]
            del runs[k]
            k -= 1
        while k + 1 < len(runs) and runs[k + 1][2] == runs[k][2] and runs[k + 1][3] == runs[k][3]:
            runs[k][1] = runs[k + 1][1]
            del runs[k + 1]
    return runs


def _tur_ata(runs, sure):
    """Aralik durumlarindan bolum turlerini atar. Donus:
    [[bas, son, tur, drop_adayi_mi], ...]"""
    out = []
    n = len(runs)
    ilk_dolu_goruldu = False   # kick+bas bolumu goruldu mu
    onceki_kirilma_sure = 0.0  # son kirilma(+buildup) zinciri uzunlugu
    for idx, (bas, son, kod, v) in enumerate(runs):
        uz = son - bas
        tur = None
        drop_adayi = False
        if kod in ("S", "O"):
            if all(r[2] in ("S", "O") for r in runs[:idx + 1]):
                tur = "giris"
            elif idx == n - 1 or all(r[2] in ("S", "O") for r in runs[idx:]):
                tur = "cikis"
            else:
                tur = "kirilma"
            if tur == "kirilma":
                onceki_kirilma_sure = uz
        elif kod == "K":
            onceki = out[-1][2] if out else None
            if onceki == "kirilma":
                tur = "buildup"
                onceki_kirilma_sure += uz
            elif ilk_dolu_goruldu and idx + 1 < n and runs[idx + 1][2] == "D":
                tur = "buildup"
                onceki_kirilma_sure = uz
            else:
                tur = "kita"
                onceki_kirilma_sure = 0.0
        else:  # D: kick+bas
            onceki = out[-1][2] if out else None
            if onceki in ("kirilma", "buildup") and onceki_kirilma_sure >= DROP_MIN_ONCE:
                drop_adayi = True
            tur = "enst" if not v else "ana"
            ilk_dolu_goruldu = True
            if not drop_adayi:
                onceki_kirilma_sure = 0.0
        out.append([float(bas), float(son), tur, drop_adayi])
    return out


def _drop_ve_hizala(parcalar, sure, bas_ham, bas_esik, kick, hz):
    """drop_adayi olan bolumun ilk DROP_UZUN sn'sini 'drop' yapar; sinirini
    onceki bas girisine ve en yakin kick'e hizalar. (bolumler, droplar)"""
    droplar = []
    yeni = []
    drop_bitis = -1.0       # aktif drop'un bitis zamani (devam eden D araliklari icin)
    for idx, p in enumerate(parcalar):
        bas, son, tur, aday = p
        if not aday:
            if tur in ("ana", "enst") and bas < drop_bitis - 1e-6:
                # drop'un 16 sn'si bu araligi da kapsiyor (vokal ayrimi drop'u bolmesin)
                kes = min(son, drop_bitis)
                if son - kes < MIN_BOLUM:
                    kes = son
                yeni.append([bas, kes, "drop"])
                if kes < son:
                    yeni.append([kes, son, tur])
            else:
                if tur not in ("ana", "enst"):
                    drop_bitis = -1.0   # araya baska bolum girdi: drop zinciri biter
                yeni.append([bas, son, tur])
            continue
        t0 = bas
        # bas girisini 50 Hz'de incele: [t0-1.5, t0+1.5] icinde ilk kalici bas
        if bas_esik is not None and bas_ham.size:
            a = max(0, int((t0 - 1.5) * hz))
            b = min(bas_ham.size, int((t0 + 1.5) * hz))
            hit = np.nonzero(bas_ham[a:b] > bas_esik)[0]
            for h in hit:   # kalici: ardisik 0.2 sn esik ustu
                seg = bas_ham[a + h:a + h + 10]
                if seg.size >= 5 and np.all(seg > bas_esik):
                    t0 = (a + h) / hz
                    break
        # en yakin kick: sinirdan en cok KICK_HIZA sn sonra (ya da hemen oncesi 0.15)
        j = int(np.searchsorted(kick, t0 - 0.15))
        if j < len(kick) and kick[j] <= t0 + KICK_HIZA:
            t0 = float(kick[j])
        t0 = min(max(t0, yeni[-1][0] if yeni else 0.0), son)
        if yeni:
            yeni[-1][1] = t0
        uz = son - t0
        bitis = son if uz <= DROP_UZUN + MIN_BOLUM else t0 + DROP_UZUN
        yeni.append([t0, bitis, "drop"])
        droplar.append(t0)
        drop_bitis = t0 + DROP_UZUN
        if bitis < son:
            yeni.append([bitis, son, tur])
    # bos kalan (sifir uzunluklu) bolumleri at, komsu ayni turleri kaynastir
    temiz = []
    for b in yeni:
        if b[1] - b[0] <= 1e-6:
            continue
        if temiz and temiz[-1][2] == b[2]:
            temiz[-1][1] = b[1]
        else:
            temiz.append(b)
    return temiz, droplar


def _bpm(kick):
    if len(kick) < 9:
        return None
    d = np.diff(kick)
    d = d[(d > 0.25) & (d < 1.6)]
    if d.size < 8:
        return None
    bpm = 60.0 / d
    # 70-175 araligina katla
    bpm = np.where(bpm < 70, bpm * 2, bpm)
    bpm = np.where(bpm < 70, bpm * 2, bpm)
    bpm = np.where(bpm > 175, bpm / 2, bpm)
    hist, kenar = np.histogram(bpm, bins=np.arange(60, 200, 1.0))
    # 3 bin'lik kayan toplamla mod
    kay = np.convolve(hist, np.ones(3), mode="same")
    m = int(np.argmax(kay))
    merkez = kenar[m] + 0.5
    yakin = bpm[np.abs(bpm - merkez) <= 1.5]
    if yakin.size < 5:
        return None
    return float(np.median(yakin))


def bolumle(harita: dict) -> dict:
    """Haritadan bolum listesi, drop anlari ve bpm cikarir. Bozuk/bos
    haritada tek parca 'giris' (sure>0) ya da bos liste doner."""
    try:
        sure = float(harita.get("sure", 0.0))
    except (TypeError, ValueError, AttributeError):
        sure = 0.0
    if not math.isfinite(sure) or sure <= 0:
        return {"bolumler": [], "droplar": [], "bpm": None}
    n, kd, bas_s, vok_s, bas_ham, kick, hz = _kare_ozellikleri(harita)
    K, B, V, bas_esik = _durumlar(kd, bas_s, vok_s, bas_ham)
    runs = _araliklar(K, B, V)
    runs = _birlestir(runs, MIN_BOLUM)
    # son aralik sure'ye kadar uzar (kare sayisi ceil)
    runs[-1][1] = sure
    parcalar = _tur_ata(runs, sure)
    bolumler, droplar = _drop_ve_hizala(parcalar, sure, bas_ham, bas_esik, kick, hz)
    if not bolumler:
        bolumler = [[0.0, sure, "giris"]]
    bpm = _bpm(kick)
    iv = 60.0 / bpm if bpm else None
    _kick_hizala(bolumler, kick, iv)
    bolumler[0][0] = 0.0
    bolumler[-1][1] = sure
    return {
        "bolumler": [{"bas": round(b[0], 3), "son": round(b[1], 3), "tur": b[2]}
                     for b in bolumler],
        "droplar": [round(d, 3) for d in droplar],
        "bpm": bpm,
    }


class BolumIzleyici:
    """Calma sirasinda an(t) ile bolum bilgisi verir. Her cagri O(log n)."""

    def __init__(self, sonuc: dict):
        bl = list((sonuc or {}).get("bolumler") or [])
        self._bas = [float(b["bas"]) for b in bl]
        self._son = [float(b["son"]) for b in bl]
        self._tur = [str(b["tur"]) for b in bl]
        self._droplar = sorted(float(d) for d in ((sonuc or {}).get("droplar") or []))
        self._son_t = None
        self._son_idx = None

    def _idx(self, t):
        if not self._bas:
            return -1
        i = bisect.bisect_right(self._bas, t) - 1
        return max(0, min(i, len(self._bas) - 1))

    def an(self, t: float) -> dict:
        try:
            t = float(t)
        except (TypeError, ValueError):
            t = 0.0
        if not math.isfinite(t):
            t = 0.0
        i = self._idx(t)
        # bayraklar
        yeni = (i != self._son_idx)
        drop = False
        if self._son_t is not None and self._droplar:
            ileri = t - self._son_t
            if 0.0 < ileri <= 2.0:
                a = bisect.bisect_right(self._droplar, self._son_t)
                b = bisect.bisect_right(self._droplar, t)
                drop = b > a
        self._son_t = t
        self._son_idx = i
        # drop_kalan
        j = bisect.bisect_right(self._droplar, t)
        drop_kalan = (self._droplar[j] - t) if j < len(self._droplar) else None
        if i < 0:
            return {"tur": "giris", "ilerleme": 0.0, "kalan": 0.0,
                    "drop_kalan": drop_kalan, "yeni": yeni, "drop": drop}
        bas, son = self._bas[i], self._son[i]
        uz = son - bas
        ilerleme = 0.0 if uz <= 0 else min(1.0, max(0.0, (t - bas) / uz))
        return {"tur": self._tur[i], "ilerleme": ilerleme,
                "kalan": max(0.0, son - t), "drop_kalan": drop_kalan,
                "yeni": yeni, "drop": drop}
