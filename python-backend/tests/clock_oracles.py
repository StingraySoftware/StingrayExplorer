"""Independent exact-dyadic checks of native mission FFT clock translation."""

from fractions import Fraction

import numpy as np


def expected_fft_origin(intervals, step):
    """Return the expected native clock translation for actual mission GTIs.

    At these finite normal mission epochs, a segment addition is exact when
    its mathematical dyadic sum fits the native floating-point significand.
    Count those bits with rational arithmetic, independently of NumPy's
    rounded epoch addition or the application's translation implementation.
    """
    intervals = np.asarray(intervals, dtype=np.longdouble)
    origin = intervals[0, 0]
    if abs(origin) <= intervals[-1, 1] - origin:
        return np.longdouble(0)
    width = Fraction(*np.longdouble(step).as_integer_ratio())
    precision = np.finfo(np.longdouble).nmant + 1
    for start in intervals[:, 0]:
        exact = Fraction(*start.as_integer_ratio()) + width
        numerator = abs(exact.numerator)
        if numerator:
            # Removing factors of two leaves the significant binary digits.
            significand = numerator // (numerator & -numerator)
            if significand.bit_length() > precision:
                return origin
    return np.longdouble(0)
