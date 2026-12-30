"""nrmib.py: 5G NR PBCH and MIB from ESP32-C6 snapshots, written from TS 38.211 7.3.3, 7.4.1.4, 7.4.2, 7.4.3, TS 38.212 7.1, TS 38.331 (MIB). Receive only, offline.
Copyright (C) 2026 Keven Crick. SPDX-License-Identifier: GPL-3.0-only"""
import os
for k in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "NUMEXPR_NUM_THREADS"): os.environ.setdefault(k, "1")
import ctypes, struct, functools, sys, numpy as np
from tables38212 import RELIABILITY, INTERLEAVER, SUBBLOCK
HERE = os.path.dirname(os.path.abspath(__file__))


class _Lib:
    """the list decoder, loaded when it is first needed (build: make -C decoders)"""
    def __getattr__(s, name): s.__dict__["lib"] = lib = ctypes.CDLL(HERE + ("/polar_scl.dll" if sys.platform == "win32" else "/polar_scl.so")); s.__dict__[name] = f = getattr(lib, name); return f


_C = _Lib()
HDR = struct.Struct("<IIQQIIHHBBBBhhII"); RATE = {0: 80e6, 1: 40e6, 6: 16e6}; PPM = float(os.environ.get("NR_PPM", 0))      # clock error of the board in ppm; every LTE or NR cell measures it

# ---------- recording -> snapshots
def load(path):
    """complex samples [snapshots, n], start times in s (board clock corrected), LO in MHz, sample rate"""
    b = np.fromfile(path, np.uint8); i = 0; X = []; T = []; g = None
    while i + 5 <= len(b):
        tag = b[i]; n = struct.unpack_from("<I", b, i + 1)[0]
        if i + 5 + n > len(b): break
        if tag != 70: i += 5 + n; continue
        if n < 8 + HDR.size: raise ValueError("truncated frame header")
        g = HDR.unpack_from(b, i + 13)
        if 8 + HDR.size + g[15] > n or g[6] != 16380 or g[9] != 4 or g[8] not in RATE: raise ValueError("unsupported frame format")
        q = b[i + 13 + HDR.size:i + 13 + HDR.size + g[15]]
        I = ((q & 15) ^ 8).astype(np.int8) - 8; Q = ((q >> 4) ^ 8).astype(np.int8) - 8; X.append((I - 1j * Q).astype(np.complex64)); T.append(g[2] / 160e6); i += 5 + n
    if not X: raise ValueError("no valid snapshots in recording")
    return np.array(X), np.array(T) / (1 + PPM * 1e-6), g[7], RATE[g[8]]

def spectra(X, fs):
    """whole-snapshot spectra (16000 samples), levelled every 20 kHz over the recording, steady lines removed"""
    N = 16000; Z = np.fft.fft(X[:, :N] - X[:, :N].mean(1, keepdims=True), axis=1); p = (np.abs(Z) ** 2).mean(0); w = max(3, int(round(60e3 * N / fs))); s = np.array([np.median(np.take(p, range(k - w, k + w + 1), mode="wrap")) for k in range(0, N, 8)]).repeat(8)
    return Z * np.where((s <= 0) | (p > 6 * s), 0, 1 / np.sqrt(np.where(s > 0, s, 1.)))

def baseband(Z, fs, f0, scs):
    """the band around f0 (Hz from the LO) at 512 samples per symbol; carrier 0 is the centre of the block"""
    if abs(f0) + 120 * scs > fs / 2: raise ValueError("block outside the recording")
    N = 16000; r = fs / N; M = int(round(512 * scs / r)); c = int(round(f0 / r)); k = np.arange(-M // 2, M // 2); keep = np.abs(k * r) <= 121 * scs; G = np.zeros((len(Z), M), np.complex64)
    lo, hi = -N // 2, N // 2; ok = keep & (c + k >= lo) & (c + k < hi); G[:, k[ok] % M] = Z[:, (c + k[ok]) % N]
    return np.fft.ifft(G, axis=1) * np.sqrt(M) * np.exp(-2j * np.pi * (f0 - c * r) * np.arange(M) / (512 * scs))

# ---------- sequences
def lfsr(taps, init, n):
    x = list(init)
    while len(x) < n + 7: x.append(sum(x[len(x) - 7 + t] for t in taps) & 1)
    return np.array(x[:n])
_p = lfsr((0, 4), (0, 1, 1, 0, 1, 1, 1), 127); _a = lfsr((0, 4), (1, 0, 0, 0, 0, 0, 0), 127); _b = lfsr((0, 1), (1, 0, 0, 0, 0, 0, 0), 127); _n = np.arange(127)
PSS = np.array([1 - 2 * _p[(_n + 43 * u) % 127] for u in range(3)])
def sss(pci): q, u = divmod(pci, 3); return (1 - 2 * _a[(_n + 15 * (q // 112) + 5 * u) % 127]) * (1 - 2 * _b[(_n + q % 112) % 127])
@functools.lru_cache(4096)
def gold(c, n):
    a = np.zeros(n + 1631, np.uint8); b = a.copy(); a[0] = 1; b[:31] = [(c >> i) & 1 for i in range(31)]
    for i in range(0, n + 1600, 28): a[i + 31:i + 59] = (a[i + 3:i + 31] ^ a[i:i + 28])[:len(a[i + 31:i + 59])]; b[i + 31:i + 59] = (b[i + 3:i + 31] ^ b[i + 2:i + 30] ^ b[i + 1:i + 29] ^ b[i:i + 28])[:len(b[i + 31:i + 59])]
    return (a ^ b)[1600:1600 + n]
@functools.lru_cache(4096)
def dmrs(pci, i): c = gold(((i + 1) * (pci // 4 + 1) << 11) + ((i + 1) << 6) + pci % 4, 288).astype(int); return ((1 - 2 * c[::2]) + 1j * (1 - 2 * c[1::2])) / np.sqrt(2)
_SK = np.r_[0:48, 192:240]
@functools.lru_cache(8)
def places(v):
    """(symbol, carrier) of the 144 reference and 432 data elements for PCI mod 4 = v"""
    e = [(1, k) for k in range(240)] + [(2, k) for k in _SK] + [(3, k) for k in range(240)]; r = np.array([x for x in e if x[1] % 4 == v]); d = np.array([x for x in e if x[1] % 4 != v]); return (r[:, 0], r[:, 1]), (d[:, 0], d[:, 1])

# ---------- one block
SYM = 548                                                                # samples of one symbol, 36 of them cyclic prefix
def pss_peaks(y, u, qmin=.08, most=3):
    """places (first sample of the useful PSS symbol) where sequence u holds at least the share qmin of the energy in its own band"""
    M = y.shape[-1]
    if M < 512: return []
    ref = np.zeros(512, complex); ref[(_n - 64) % 512] = PSS[u]; r = np.fft.ifft(ref) * 512; R = np.conj(np.fft.fft(r, M)); F = np.fft.fft(y); k = np.fft.fftfreq(M, 1 / 512); F = np.where((k >= -64.5) & (k <= 63.5), F, 0)
    z = np.fft.ifft(F); c = np.abs(np.fft.ifft(F * R)) ** 2; e = np.r_[0, np.cumsum(np.abs(z) ** 2)]
    if e[-1] <= 0: return []
    E = e[512:] - e[:-512]; q = c[:M - 511] / (np.maximum(E, .3 * e[-1] * 512 / M) * 512 * 127); o = []
    for _ in range(most):
        j = int(q.argmax())
        if q[j] < qmin: break
        o.append(j); q[max(0, j - 20):j + 21] = 0
    return o
_W = np.exp(-2j * np.pi * np.outer(np.arange(-120, 120), np.arange(512)) / 512) / np.sqrt(512); BACK = 6
def turn(fc_mhz, scs):
    """turns per symbol of the transmitter's carrier, restarted at every symbol (TS 38.211 5.4), as seen by a receiver that mixes without restart"""
    return fc_mhz * 1e6 * (SYM / 512 / scs) % 1
def grid(y, at, tn=0.):
    """4 x 240 elements of the block whose useful PSS symbol starts at sample `at`; tn: turn()"""
    if at < BACK or at - BACK + 3 * SYM + 512 > len(y): return None
    j = at - BACK + SYM * np.arange(4)[:, None] + np.arange(512); return y[j] @ _W.T * np.exp(2j * np.pi * (np.arange(-120, 120) * BACK / 512 + tn * np.arange(4)[:, None]))
@functools.lru_cache(512)
def wiener(v, us, scs, snr, ss):
    """linear least mean square channel estimate for all 240 carriers from the pilots; delays spread evenly over +-us"""
    p = places(v)[0]; k = np.r_[p[1], _n + 56] if ss else p[1]; R = lambda a, b: np.sinc(2 * us * 1e-6 * scs * (a[:, None] - b[None])); return R(np.arange(240), k) @ np.linalg.inv(R(k, k) + np.eye(len(k)) / snr)
def equalise(g, pci, i, scs, us=.8, ss=True):
    """soft bits of PBCH for DMRS index i (positive = 0), DMRS score (share of the pilot energy a channel of limited delay explains) and SNR in dB"""
    r, d = places(pci % 4); l = g[r] * dmrs(pci, i).conj(); s = g[2, 56:183] * sss(pci); p = np.r_[l, s] if ss else l; sy = np.r_[r[0], np.full(127, 2)] if ss else r[0]
    P = (np.abs(p) ** 2).mean(); best = None
    if P <= 0: return np.zeros(864), 0.0, -30.0
    for f in np.arange(-3, 4) * .07:                                     # phase turn per symbol, rad
        q = p * np.exp(-1j * f * (sy - 2)); h = wiener(pci % 4, us, scs, .5, ss) @ q; e = (np.abs(h) ** 2).mean()
        if best is None or e > best[0]: best = (e, f, h)
    e, f, h = best; H = h[None] * np.exp(1j * f * (np.arange(4) - 2))[:, None]; res = np.abs(l - H[r]) ** 2; nv = max(res.mean(), .1 * P); x = g[d] * H[d].conj() * 2 * np.sqrt(2) / nv; return np.c_[x.real, x.imag].ravel(), float(e / P), float(10 * np.log10(max(1e-3, (P - nv) / nv)))

# ---------- TS 38.212
K, E, N = 56, 864, 512
_info = np.sort([x for x in RELIABILITY if x < N][-K:]); _fro = np.ones(N, np.uint8); _fro[_info] = 0
_il = np.array([x - (164 - K) for x in INTERLEAVER if x >= 164 - K]); _sb = np.array([SUBBLOCK[32 * n // N] * (N // 32) + n % (N // 32) for n in range(N)])
def crc24c(b, poly=0xB2B117):
    r = 0
    for x in list(b) + [0] * 24: r = (r << 1) | int(x); r ^= ((r >> 24) & 1) * (0x1000000 | poly)
    return [(r >> (23 - i)) & 1 for i in range(24)]
def encode(c):
    """56 bits -> 864 transmitted bits, before scrambling"""
    u = np.zeros(N, np.uint8); u[_info] = np.asarray(c, np.uint8)[_il]; h = 1
    while h < N: u = u.reshape(-1, 2, h); u[:, 0] ^= u[:, 1]; u = u.reshape(-1); h *= 2
    return np.resize(u[_sb], E)
def polar(llr, L=8):
    """list decoder; -> candidate words of 56 bits, best first"""
    y = np.zeros(N, np.float32); y[:] = llr[:N]; y[:E - N] += llr[N:]; x = np.empty(N, np.float32); x[_sb] = y; out = np.empty((L, N), np.uint8); m = np.empty(L, np.float32)
    n = _C.scl(x.ctypes.data_as(ctypes.c_void_p), _fro.ctypes.data_as(ctypes.c_void_p), N, L, out.ctypes.data_as(ctypes.c_void_p), m.ctypes.data_as(ctypes.c_void_p)); c = np.empty((n, K), np.uint8); c[:, _il] = out[:n][:, _info]; return c
_syn = np.array([crc24c([int(j == i) for j in range(32)]) for i in range(32)], np.uint8)
def crc_ok(c): return not (((c[..., :32] @ _syn) & 1) ^ c[..., 32:]).any(-1) if c.ndim == 1 else ~((((c[:, :32] @ _syn) & 1) ^ c[:, 32:]).any(-1))
def scramble(pci, v): return gold(pci, E * (v + 1))[E * v:]
def decode(llr, pci, v, L=8):
    """PBCH word (56 bits, CRC-24C = 0) or None. v: block index mod 4 (Lmax 4) or mod 8. No energy, no word: the all-zero word satisfies any CRC"""
    if not np.isfinite(llr).all() or np.count_nonzero(llr) < E // 2: return None
    for c in polar(llr * (1 - 2. * scramble(pci, v)), L):
        if crc_ok(c): return c
    return None
_G = [16, 23, 18, 17, 8, 30, 10, 6, 24, 7, 0, 5, 3, 2, 1, 4, 9, 11, 12, 13, 14, 15, 19, 20, 21, 22, 25, 26, 27, 28, 29, 31]
_pos = []; _s, _o = 0, 14
for _i in range(32):                                                      # payload bit i sits at interleaved place _pos[i]
    if 1 <= _i <= 6 or 24 <= _i <= 27: _pos.append(_G[_s]); _s += 1
    elif _i == 28: _pos.append(_G[10])
    elif _i > 28: _pos.append(_G[_i - 18])
    else: _pos.append(_G[_o]); _o += 1
def _mask(pci, v):
    s = gold(pci, 116); skip = {_pos[25], _pos[26], _pos[28]}; m = np.zeros(32, np.uint8); j = 29 * v
    for i in range(32):
        if i not in skip: m[i] = s[j]; j += 1
    return m
def payload(c, pci): a = np.asarray(c[:32], np.uint8); v = 2 * int(a[_pos[25]]) + int(a[_pos[26]]); return (a ^ _mask(pci, v))[_pos]
def word(p, pci): p = np.asarray(p, np.uint8); a = np.empty(32, np.uint8); a[_pos] = p; a ^= _mask(pci, 2 * int(p[25]) + int(p[26])); return np.r_[a, crc24c(a)].astype(np.uint8)
def val(b): return int("".join(str(int(x)) for x in b), 2)
def mib(c, pci):
    p = payload(c, pci); return dict(message_is_mib=not p[0], sfn=val(p[1:7]) * 16 + val(p[24:28]), half_frame=int(p[28]), subCarrierSpacingCommon_khz=30 if p[7] else 15, k_ssb=int(p[29]) * 16 + val(p[8:12]), dmrs_TypeA_Position=3 if p[12] else 2, pdcch_ConfigSIB1=val(p[13:21]),
        controlResourceSetZero=val(p[13:17]), searchSpaceZero=val(p[17:21]), cellBarred=not p[21], intraFreqReselection_allowed=not p[22], spare=int(p[23]), reserved=val(p[30:32]), mib_hex="%06x" % val(p[:24]))
