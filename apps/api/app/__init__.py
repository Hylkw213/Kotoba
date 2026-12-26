import os

# Before anything imports numpy: with threads of its own, its BLAS (OpenBLAS)
# waits for them at every fork. uvloop forks to start ffmpeg, and when another
# thread is multiplying at that moment (matching words, #325), both wait for
# ever and the whole api hangs.
os.environ["OPENBLAS_NUM_THREADS"] = "1"
