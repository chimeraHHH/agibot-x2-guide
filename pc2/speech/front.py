"""声学前端：回声消除、多麦对齐求和、噪声底估计。只依赖 numpy。

回声消除用分块频域卡尔曼滤波（PBFDKF）：机器人说话时顾客插话，步长会自动收小，
不需要单独的双讲检测。机器人不出声时整段旁路，不损伤音质。
"""

from __future__ import annotations

import math

import numpy as np

RATE = 16000
BLOCK = 480  # 与机器人原始采集帧一致，30 毫秒


class Canceller:
    """多路麦克风共用一路参考信号。输入输出都是 [-1, 1] 浮点。"""

    def __init__(self, mics=4, block=BLOCK, parts=8, keep=0.9992):
        self.C, self.N, self.P, self.A2 = mics, block, parts, keep
        self.F = block + 1
        self.reset()

    def reset(self):
        C, P, F, N = self.C, self.P, self.F, self.N
        self.W = np.zeros((C, P, F), np.complex64)
        self.S = np.ones((C, P, F), np.float32) * 1e-2  # 滤波器系数的不确定度
        self.X = np.zeros((P, F), np.complex64)
        self.x_old = np.zeros(N, np.float32)
        self.R = np.ones((C, F), np.float32) * 1e-3  # 近端语音加噪声的功率
        self.G = np.ones((C, F), np.float32)
        self.tail = np.zeros((C, N), np.float32)
        self.quiet = 0
        self.erle = 0.0
        self.trained = 0  # 听过多少帧自己的声音
        self.prime = [0, 0.0, 0.0]  # 起步时先估回声通路有多强，滤波器才知道该迈多大步
        self.poor = 0
        self._win = np.sqrt(np.hanning(2 * N + 1)[:-1]).astype(np.float32)
        self.e_old = np.zeros((C, N), np.float32)
        self.y_old = np.zeros((C, N), np.float32)

    def __call__(self, mic, ref):
        """mic: [路数, N]，ref: [N]。返回 (消回声后的 [路数, N], 参考是否有声)。"""
        N = self.N
        loud = float(np.sqrt(np.mean(ref * ref))) > 1e-4
        self.quiet = 0 if loud else self.quiet + 1
        self.trained += loud
        self.X = np.roll(self.X, 1, 0)
        self.X[0] = np.fft.rfft(np.concatenate([self.x_old, ref]))
        self.x_old = ref.copy()
        if self.quiet > self.P + 2:  # 尾音也过去了，直通
            self.e_old, self.y_old = mic.astype(np.float32), np.zeros_like(self.y_old)
            self.tail[:] = 0
            return self.e_old, False
        if loud and self.prime[0] < 4:
            self.prime = [self.prime[0] + 1, self.prime[1] + float(np.mean(mic * mic)), self.prime[2] + float(np.mean(ref * ref))]
            if self.prime[0] == 4:
                gain = min(1e4, self.prime[1] / self.prime[2])
                self.S = np.maximum(self.S * 0, gain * (0.6 ** np.arange(self.P, dtype=np.float32))[None, :, None] + 1e-6).astype(np.float32)
        Y = np.einsum("cpf,pf->cf", self.W, self.X)
        y = np.fft.irfft(Y, 2 * N)[:, N:].astype(np.float32)
        e = mic - y
        E = np.fft.rfft(np.concatenate([np.zeros_like(e), e], 1))
        pw = E.real**2 + E.imag**2
        self.R += 0.4 * (pw - self.R)
        X2 = self.X.real**2 + self.X.imag**2
        den = np.einsum("cpf,pf->cf", self.S, X2) + 2 * self.R + 1e-8
        K = self.S * np.conj(self.X)[None] / den[:, None]
        step = np.fft.irfft(K * E[:, None], 2 * N)
        step[..., N:] = 0  # 约束：每段滤波器只有前半是有效系数
        self.W += np.fft.rfft(step).astype(np.complex64)
        W2 = self.W.real**2 + self.W.imag**2
        self.S = np.maximum(self.A2 * (1 - 0.5 * (K * self.X[None]).real) * self.S + (1 - self.A2) * W2, 1e-10).astype(np.float32)
        a, b = float(np.mean(mic * mic)) + 1e-12, float(np.mean(e * e)) + 1e-12
        self.erle += 0.05 * (10 * math.log10(a / b) - self.erle)
        self.poor = self.poor + 1 if loud and self.erle < 2 else 0
        if self.poor > 60:  # 近两秒几乎没压下去：音量或位置变了，重新估一次
            self.poor, self.prime = 0, [0, 0.0, 0.0]
        return self._residual(e, y), True

    def _residual(self, e, y):
        """按估计出的回声谱轻度压低残余回声。压得太狠会伤识别，所以留 -14 dB 底。"""
        N = self.N
        fe = np.fft.rfft(np.concatenate([self.e_old, e], 1) * self._win)
        fy = np.fft.rfft(np.concatenate([self.y_old, y], 1) * self._win)
        pe, py = fe.real**2 + fe.imag**2, fy.real**2 + fy.imag**2
        g = np.clip(1 - 0.12 * py / (pe + 1e-10), 0.04, 1.0)
        self.G += 0.6 * (np.sqrt(g).astype(np.float32) - self.G)
        out = np.fft.irfft(fe * self.G, 2 * N).astype(np.float32) * self._win
        cur = self.tail + out[:, :N]
        self.tail = out[:, N:]
        self.e_old, self.y_old = e.astype(np.float32), y
        return cur


def align(seg, limit=14):
    """整句多麦对齐后加权求和。不需要知道麦克风的摆放。返回 (单路, 各路时延)。"""
    C, T = seg.shape
    if C == 1 or T < 1600:
        return seg.mean(0), [0.0] * C
    n = 1 << (T - 1).bit_length()
    F = np.fft.rfft(seg - seg.mean(1, keepdims=True), 2 * n)
    f = np.fft.rfftfreq(2 * n, 1 / RATE)
    band = (f > 250) & (f < 5000)
    lead = int(np.argmax((np.abs(F[:, band]) ** 2).sum(1)))
    power = seg.var(1) + 1e-12
    out, used, lags = np.zeros(F.shape[1], np.complex128), 0.0, []
    for c in range(C):
        if c == lead:
            lag, trust = 0.0, 1.0
        else:
            cross = F[c] * np.conj(F[lead])
            cross = np.where(band, cross / (np.abs(cross) + 1e-9), 0)
            r = np.fft.irfft(cross, 2 * n)
            r = np.concatenate([r[-limit:], r[: limit + 1]])
            k = int(np.argmax(r))
            lag, trust = k - limit, float(r[k] / (np.abs(r).mean() * 3 + 1e-12))
            if 0 < k < 2 * limit:  # 抛物线插值取小数时延
                a, b, d = r[k - 1], r[k], r[k + 1]
                lag += 0.5 * (a - d) / (a - 2 * b + d - 1e-12)
        lags.append(float(lag))
        w = min(1.0, trust) if power[c] > power[lead] * 1e-3 else 0.0  # 坏掉或对不上的麦少用
        out += w / math.sqrt(power[c]) * F[c] * np.exp(2j * np.pi * f * lag / RATE)
        used += w
    mono = np.fft.irfft(out / max(used, 1e-9), 2 * n)[:T] * math.sqrt(power[lead])
    return mono.astype(np.float32), lags


class Floor:
    """噪声底：最近几秒内较安静那一成的音量，单位 dB。"""

    def __init__(self, seconds=8.0, frame=0.03):
        self.buf = np.full(int(seconds / frame), np.nan, np.float32)
        self.i = 0

    def add(self, block):
        self.buf[self.i % len(self.buf)] = level(block)
        self.i += 1

    @property
    def db(self):
        ok = self.buf[~np.isnan(self.buf)]
        return float(np.percentile(ok, 15)) if len(ok) > 10 else -60.0


def level(x) -> float:
    return 10 * math.log10(float(np.mean(np.square(x))) + 1e-10)


def split(raw: bytes, mics: int, refs: int):
    """交织的 int16 → (麦克风 [路, N], 参考 [N])。"""
    a = np.frombuffer(raw, np.int16)
    n = mics + refs
    a = a[: len(a) // n * n].reshape(-1, n).T.astype(np.float32) / 32768
    if not refs:
        return a, np.zeros(a.shape[1], np.float32)
    ref = a[mics:]
    return a[:mics], ref[int(np.argmax(ref.var(1)))]
