"""Run with basalt's venv: python convert_atomicchat.py PATH_TO_ATOMICCHAT_GGUF_DIR."""

import argparse
from pathlib import Path
import struct
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
TOOLS = ROOT / "basalt" / "tools"
STEM = "Qwen4-35B-A3B-Uncensored-AD-IQ4_XS"


def widen_ple(source, dest):
    """Losslessly represent the standalone Q4_1 embedding table as supported Q5_1."""
    import numpy as np

    sys.path.insert(0, str(TOOLS))
    from gguf_reader import GGUFFile

    gguf = GGUFFile(source)
    tensor, = gguf.tensors
    if (tensor.name != "per_layer_token_embd.weight" or tensor.type_name != "Q4_1"
            or tensor.offset != 0 or not tensor.expected_bytes()
            or source.stat().st_size != gguf.data_start + tensor.expected_bytes()):
        raise ValueError("Expected a single Q4_1 embedding table in shard 2")
    name = tensor.name.encode()
    descriptor = (struct.pack("<Q", len(name)) + name + struct.pack("<I", len(tensor.shape))
                  + struct.pack(f"<{len(tensor.shape)}Q", *tensor.shape))
    previous = descriptor + struct.pack("<IQ", 3, 0)
    with source.open("rb") as inp, dest.open("xb") as out:
        header = inp.read(gguf.data_start)
        if header.count(previous) != 1:
            raise ValueError("Unexpected GGUF tensor descriptor")
        out.write(header.replace(previous, descriptor + struct.pack("<IQ", 7, 0)))
        while raw := inp.read(20 * 1024 * 1024):
            # Both formats use the same fp16 scale, fp16 minimum and 16 packed
            # nibble bytes. Q5_1 inserts 32 high bits, all zero for values 0..15.
            blocks = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 20)
            wide = np.zeros((len(blocks), 24), dtype=np.uint8)
            wide[:, :4] = blocks[:, :4]
            wide[:, 8:] = blocks[:, 4:]
            out.write(wide)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    first, second = [args.directory / f"{STEM}-{n:05}-of-00002.gguf" for n in (1, 2)]
    projector = args.directory / "mmproj-Qwen4-35B-A3B-F16.gguf"
    target = ROOT / "models" / f"AtomicChat-{STEM}.basalt"
    if target.exists():
        parser.error(f"Move the existing pack before converting: {target}")
    for path in (first, second, projector):
        if not path.is_file():
            parser.error(f"Missing {path}")
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        widened = Path(tmp) / second.name
        pack = Path(tmp) / target.name
        widen_ple(second, widened)
        cmd = [sys.executable, TOOLS / "convert" / "convert.py", "--gguf", first, "--gguf", widened]
        subprocess.run([*cmd, "--mmproj", projector, "--compat-bf16", "--out", pack], check=True)
        subprocess.run([*cmd, "--verify", pack], check=True)
        pack.rename(target)


if __name__ == "__main__":
    main()
