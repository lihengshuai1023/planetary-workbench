"""Guard the 3 m / 8 m original-camera comparison against grid offsets."""
import unittest

try:
    import numpy as np
    import lunar_scale_check as scale
except ImportError:
    scale = None


@unittest.skipUnless(scale, "离线格网核验需要 GDAL、NumPy 和投影模块")
class ScaleComparison(unittest.TestCase):
    def test_fractional_bounds_clipped_edge_negative_and_masked_hole(self):
        values = np.array([[2., -1.e30, 12.], [-8., -4., 0.]])
        good = values > -1.e20
        x = np.array([-2., .5, 2.25, 4.])
        y = np.array([-.75, 1.5, 2., 3.])
        mean, support = scale.to_coarse(values, good, x, y)
        for j, i in np.ndindex(mean.shape):
            total = area = 0.
            for yy, xx in np.ndindex(values.shape):
                if good[yy, xx]:
                    dx = max(0, min(x[i+1],xx+1) - max(x[i],xx))
                    dy = max(0, min(y[j+1],yy+1) - max(y[j],yy))
                    area += dx*dy
                    total += dx*dy*values[yy,xx]
            self.assertAlmostEqual(support[j,i],area/(x[i+1]-x[i])/(y[j+1]-y[j]))
            self.assertAlmostEqual(mean[j,i],total/area if area else 0.)

    def test_projected_origin_offset_and_strips_agree(self):
        rng = np.random.default_rng(143)
        values = rng.normal(size=(103,131))
        good = rng.random(values.shape)>.2
        x = (np.arange(51)*8+1)/3.
        y = (np.arange(41)*8-4)/3.
        all_mean, all_valid = scale.to_coarse(values,good,x,y)
        for row in range(0,40,7):
            ys = y[row:min(row+7,40)+1]
            start, end = max(0, int(np.floor(ys[0]))), min(len(values), int(np.ceil(ys[-1])))
            strip = scale.to_coarse(values[start:end],good[start:end],x,ys-start)
            for a, b in zip((all_mean,all_valid),strip):
                np.testing.assert_allclose(a[row:row+7],b,atol=1.e-12)

    def test_only_centres_with_full_shared_neighbourhood(self):
        rng = np.random.default_rng(543)
        a = rng.normal(size=(32,41))
        ok = np.ones(a.shape,bool)
        ok[4:12,5:18] = False
        b = 2*a+1
        b[~ok] = np.nan
        scores = scale.ncc(a,b,ok)
        self.assertAlmostEqual(scores[0,0],1.)
        shifted = np.roll(a, (1,-1), axis=(0,1))
        scores = scale.ncc(a,shifted,ok)
        self.assertEqual(max(scores,key=scores.get),(-1,1))
        self.assertAlmostEqual(scores[-1,1],1.)
        self.assertFalse(scale.ncc(a,np.ones_like(a),ok))
        self.assertFalse(scale.ncc(a,b,~np.ones_like(ok)))
