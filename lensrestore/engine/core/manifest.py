import os
from pathlib import Path
PROJECT_ROOT = Path(__file__).resolve().parents[2]


def _rel_to_root(p):
    p = Path(p)
    try:
        return p.relative_to(PROJECT_ROOT)
    except ValueError:
        return p

def limit_threads(n: int | None=None) -> None:
    n = n or int(os.environ.get('PIPE_THREADS', '4'))
    os.environ.setdefault('OMP_NUM_THREADS', str(n))
    os.environ.setdefault('MKL_NUM_THREADS', str(n))
    try:
        import torch
        torch.set_num_threads(n)
    except Exception:
        pass
    limit_gpu()

def limit_gpu(fraction: float | None=None) -> None:
    try:
        import torch
        if torch.cuda.is_available() and os.environ.get('CUDA_VISIBLE_DEVICES', None) != '':
            frac = fraction if fraction is not None else float(os.environ.get('PIPE_GPU_FRACTION', '0.5'))
            torch.cuda.set_per_process_memory_fraction(frac)
    except Exception:
        pass
