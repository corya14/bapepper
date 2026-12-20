import importlib.util
from pathlib import Path
import struct
import tempfile
import unittest

from convert_atomicchat import TOOLS, widen_ple


@unittest.skipUnless((TOOLS / "gguf_reader.py").is_file() and importlib.util.find_spec("numpy"),
                     "Requires the Basalt checkout and its numpy environment")
class AtomicChatTest(unittest.TestCase):
    def test_widen_only_embedding_codes(self):
        name = b"per_layer_token_embd.weight"
        prefix = (struct.pack("<4sIQQQ", b"GGUF", 3, 1, 0, len(name)) + name
                  + struct.pack("<IQQ", 2, 32, 2))

        def header(kind):
            h = prefix + struct.pack("<IQ", kind, 0)
            return h + bytes(-len(h) % 32)

        with tempfile.TemporaryDirectory() as tmp:
            src, dst = Path(tmp) / "original", Path(tmp) / "widened"
            blocks = [struct.pack("<ee", 0.5, -3) + bytes(range(16)),
                      struct.pack("<ee", 0.25, 1) + bytes(range(240, 256))]
            original = header(3) + b"".join(blocks)
            src.write_bytes(original)
            widen_ple(src, dst)
            self.assertEqual(src.read_bytes(), original)
            self.assertEqual(dst.read_bytes(), header(7) + b"".join(
                b[:4] + bytes(4) + b[4:] for b in blocks))
            with self.assertRaises(ValueError):
                widen_ple(dst, Path(tmp) / "wrong-format")
