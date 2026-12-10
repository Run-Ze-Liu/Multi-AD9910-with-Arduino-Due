import math
from pathlib import Path
import tempfile
import unittest

from frequency_corr import (corrected_with_coefficients, fit_channel,
                            load_correction)

MAXIMUM = 499_999_999


class CalibrationTests(unittest.TestCase):
    def test_hz_formula_and_nearest_even_rounding(self):
        for f, k, b, expected in [(100_000_000,0,-10,100_000_010),
                                   (100_000_000,0,10,99_999_990),
                                   (0,0,-10,0), (1,1,0,0), (5,1,0,2),
                                   (499_000_000,0,-10,499_000_010)]:
            with self.subTest(f=f, k=k, b=b):
                self.assertEqual(corrected_with_coefficients(f,k,b,MAXIMUM), expected)

    def test_low_frequency_line_meets_linear_corrected_1khz_result(self):
        for f, b, expected in [(0,-10,0),(1,-10,1),(50,-10,50),(500,-10,505),
                               (999,-10,1009),(1000,-10,1010),(1001,-10,1011),
                               (1,10,1),(150,10,148),(500,10,495),(999,10,989),
                               (1000,10,990),(1001,10,991),(70,450,38),
                               (500,100,450),(1000,100,900),(1001,100,901)]:
            with self.subTest(f=f,b=b):
                self.assertEqual(corrected_with_coefficients(f,0,b,MAXIMUM),expected)

    def test_linear_inverse_uses_fit_slope_and_offset(self):
        for f,k,b,expected in [(1000,0,100,900),(2000,0,100,1900),
                               (100_000_000,0,-2_000_000,102_000_000),
                               (100_000_000,0.1,100,90_909_000),
                               (1000,1,1,500),(1000,1,-1,500)]:
            with self.subTest(f=f,k=k,b=b):
                self.assertEqual(corrected_with_coefficients(f,k,b,MAXIMUM),expected)

    def test_nonfinite_nonpositive_domain_and_serial_overflow_are_rejected(self):
        for f, k, b in [(1,-1,0),(1000,-2,2000),(500,0,2000),
                         (100,math.nan,0), (100,0,math.inf),
                         (-1,0,0), (500_000_000,0,0), (499_000_000,0,-2_000_000)]:
            with self.subTest(f=f,k=k,b=b), self.assertRaises(ValueError):
                corrected_with_coefficients(f,k,b,MAXIMUM)

    def test_channel_ids_and_file_validation(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'calibration.txt'
            path.write_text('0,0,100000000\n2,0,0\n1,-10,-10\n')
            k, b = fit_channel(1,path)
            self.assertAlmostEqual(k,0,places=12)
            self.assertAlmostEqual(b,-10,places=10)
            self.assertEqual(corrected_with_coefficients(100_000_000,k,b,MAXIMUM),100_000_010)
            for data in ('0,0,0\n1,0,0\n', '0,0,10\n1,nan,0\n',
                         '0,0,10\n1,0,0\n1,0,0\n', '0,0,10\n1,0\n'):
                path.write_text(data)
                with self.assertRaises(ValueError):
                    load_correction(path)


if __name__ == '__main__':
    unittest.main()
