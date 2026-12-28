"""把原实验的局部对比度、噪声与梯度方向一致性检验移到小型等面积预览。

不同传感器/显示产品无统一灰度门槛。只输出辅助质量面，绝不改变科学有效掩膜。
"""
import numpy as np


def _mean(a, r):
    p = np.pad(a.astype(float), r, mode="constant")
    s = np.pad(p.cumsum(0).cumsum(1), ((1, 0), (1, 0)))
    n = 2*r+1
    return (s[n:,n:] - s[n:,:-n] - s[:-n,n:] + s[:-n,:-n]) / n**2


def diagnose(a, valid, *, minimum_contrast=.015, minimum_isotropy=.1, minimum_snr=.65, risks=None,
             limits=None, return_scores=False):
    """比较局部信号和噪声。暗区的微弱细节也能通过，不对低灰度作欠曝归因。"""
    none = np.zeros_like(valid)
    empty=(none,none,0.,none) if return_scores else (none,none,0.)
    if risks is not None:
        risks.update(noisy=none,directional=none)
    if (limits is None and valid.sum() < 16) or min(a.shape)<3:
        return empty
    low, high = np.percentile(a[valid], [1,99]) if limits is None else limits
    if not high > low:
        return empty
    # 无量纲的稳健拉伸。零值、负值只由来源 NoData 判定。
    value = np.where(valid, np.arcsinh((a.astype(float)-low)*4/(high-low)), 0.)
    def smooth(radius):
        return _mean(value,radius) / np.maximum(_mean(valid,radius),1.e-12)
    small, trend = smooth(1), smooth(4)
    stable = _mean(valid,1)>.995
    count = np.maximum(_mean(stable,4),1.e-12)
    detail = np.sqrt(np.maximum(0.,_mean((small-trend)**2*stable,4)/count))
    noise = np.sqrt(np.maximum(0.,_mean((value-small)**2*stable,4)/count))
    snr = detail / np.maximum(noise,1.e-6)
    gradient_y,gradient_x = np.gradient(small)
    xx,yy,xy = [_mean(b*stable,4) for b in (gradient_x**2, gradient_y**2, gradient_x*gradient_y)]
    isotropy = np.clip(1.-np.hypot(xx-yy,2*xy)/(xx+yy+1.e-10),0,1)
    signal = valid & (count>.35) & (detail>=minimum_contrast)
    texture = signal & stable & (snr>=minimum_snr) & (isotropy>=minimum_isotropy)
    score = np.minimum(1, detail*np.minimum(snr,4)*np.sqrt(isotropy))
    if risks is not None:
        # 高频残差也可能来自真实地表细节。仅作判读，不计为缺测或仪器饱和。
        risks.update(noisy=signal & stable & (snr < minimum_snr),
                     directional=signal & stable & (isotropy < minimum_isotropy))
    result=signal, texture, round(float(score[texture].mean()) if texture.any() else 0.,6)
    return (*result,score) if return_scores else result
