"""Faceless Video Studio core."""

import os

# NumPy's OpenBLAS reserves a work buffer for every CPU thread when it is imported (370 MB
# on a 12-thread PC), and FVS only does simple audio arithmetic with it. One thread is
# enough; this must run before anything imports NumPy.
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")

__version__ = "0.1.4"
