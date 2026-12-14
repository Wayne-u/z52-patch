"""Unit tests for Custom Shutter Sound (prepare_wav.py, ShutterSoundFeature, PCM bounds & AArch64 build)."""
from __future__ import annotations

import math
import re
import struct
import tempfile
import unittest
import wave
import zlib
from pathlib import Path

from features.audio.shutter_sound.feature import ShutterSoundFeature
from firmware.z52_c120.symbols import FW_FUNCS
from tools import prepare_wav
from z52patch.linker import compile_and_link
from z52patch.menu_gen import allocate_menu_items

ROOT = Path(__file__).resolve().parents[1]
SHUTTER_DIR = ROOT / "features" / "audio" / "shutter_sound"


def _write_test_wav(
    path: Path,
    *,
    channels: int,
    sampwidth: int,
    framerate: int,
    n_frames: int,
    freq_hz: float = 1000.0,
) -> None:
    buf = bytearray()
    for i in range(n_frames):
        s = math.sin(2.0 * math.pi * freq_hz * (i / framerate))
        for ch in range(channels):
            val = s * (0.8 if ch == 0 else 0.5)
            if sampwidth == 1:
                buf.append(max(0, min(255, int(round(val * 127.0 + 128.0)))))
            elif sampwidth == 2:
                buf.extend(struct.pack("<h", max(-32768, min(32767, int(round(val * 32767.0))))))
            else:
                raise ValueError(f"Unsupported test sampwidth: {sampwidth}")
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(sampwidth)
        wf.setframerate(framerate)
        wf.writeframes(bytes(buf))


class TestPrepareWav(unittest.TestCase):
    def test_mono_8bit_22050hz_conversion(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            wav_path = Path(td) / "mono8.wav"
            _write_test_wav(wav_path, channels=1, sampwidth=1, framerate=22050, n_frames=500, freq_hz=880.0)
            pcm, meta = prepare_wav.convert_wav_to_pcm(wav_path)
            self.assertEqual(len(pcm), prepare_wav.SLOT8_MAX_BYTES)
            self.assertLessEqual(len(pcm), 7712)
            self.assertEqual(meta["out_rate"], 48000)
            self.assertEqual(meta["out_frames"], 1928)
            self.assertEqual(meta["crc32"], zlib.crc32(pcm) & 0xFFFFFFFF)
            # Mono input should produce L == R across all stereo frames
            non_zero = 0
            for i in range(0, len(pcm), 4):
                l, r = struct.unpack_from("<hh", pcm, i)
                self.assertEqual(l, r)
                if l != 0:
                    non_zero += 1
            self.assertGreater(non_zero, 100)

    def test_stereo_16bit_44100hz_truncation_and_fade(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            wav_path = Path(td) / "long_stereo16.wav"
            # 100 ms @ 44.1 kHz -> must truncate to 7,712 B (40.17 ms @ 48 kHz)
            _write_test_wav(wav_path, channels=2, sampwidth=2, framerate=44100, n_frames=4410, freq_hz=600.0)
            pcm, meta = prepare_wav.convert_wav_to_pcm(wav_path)
            self.assertEqual(len(pcm), 7712)
            self.assertEqual(meta["out_bytes"], 7712)
            # Last stereo frame should be faded down to ~0
            last_l, last_r = struct.unpack_from("<hh", pcm, len(pcm) - 4)
            self.assertLessEqual(abs(last_l), 2)
            self.assertLessEqual(abs(last_r), 2)
            # Stereo channels remain distinct earlier in the clip
            l0, r0 = struct.unpack_from("<hh", pcm, 40)
            self.assertNotEqual(l0, r0)

    def test_short_wav_no_pad_and_cli_outputs(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            wav_path = td_path / "short.wav"
            out_bin = td_path / "out.pcm"
            out_hdr = td_path / "out.h"
            _write_test_wav(wav_path, channels=1, sampwidth=2, framerate=48000, n_frames=400, freq_hz=1200.0)

            rc = prepare_wav.main([
                str(wav_path),
                "--out-bin", str(out_bin),
                "--out-header", str(out_hdr),
                "--symbol", "k_test_pcm",
                "--no-pad",
            ])
            self.assertEqual(rc, 0)
            raw = out_bin.read_bytes()
            self.assertEqual(len(raw), 400 * 4)
            self.assertLessEqual(len(raw), 7712)
            hdr_text = out_hdr.read_text(encoding="utf-8")
            self.assertIn("k_test_pcm[1600]", hdr_text)
            self.assertIn(f"0x{zlib.crc32(raw) & 0xFFFFFFFF:08X}u", hdr_text)

    def test_builtin_presets_distinct_and_within_bounds(self) -> None:
        leica = prepare_wav.synthesize_leica_m()
        dslr = prepare_wav.synthesize_mech_dslr()
        film = prepare_wav.synthesize_film_click()

        for name, buf in (("leica", leica), ("dslr", dslr), ("film", film)):
            self.assertEqual(len(buf), 7712, f"{name} must be exact 7,712 B")
            self.assertLessEqual(len(buf), 7712)
            self.assertTrue(any(b != 0 for b in buf), f"{name} must be non-silent")

        crcs = {zlib.crc32(b) & 0xFFFFFFFF for b in (leica, dslr, film)}
        self.assertEqual(len(crcs), 3, "All 3 built-in presets must have distinct waveforms")

        # Verify committed shutter_pcm.h matches freshly generated header
        hdr_path = SHUTTER_DIR / "shutter_pcm.h"
        self.assertTrue(hdr_path.is_file(), "features/audio/shutter_sound/shutter_pcm.h missing")
        hdr_text = hdr_path.read_text(encoding="utf-8")
        self.assertIn("#define Z52_SHUTTER_PCM_BYTES   7712u", hdr_text)
        self.assertIn(f"0x{zlib.crc32(leica) & 0xFFFFFFFF:08X}u", hdr_text)
        self.assertIn(f"0x{zlib.crc32(dslr) & 0xFFFFFFFF:08X}u", hdr_text)
        self.assertIn(f"0x{zlib.crc32(film) & 0xFFFFFFFF:08X}u", hdr_text)
        # Verify each C array dimension is <= 7712
        dims = [int(m) for m in re.findall(r"k_z52_shutter_pcm_\w+\[(\d+)\]", hdr_text)]
        self.assertEqual(dims, [7712, 7712, 7712])


class TestShutterSoundFeature(unittest.TestCase):
    def test_feature_metadata_and_menu_spec(self) -> None:
        feat = ShutterSoundFeature()
        self.assertEqual(feat.name, "shutter_sound")
        self.assertEqual(feat.domain, "audio")
        self.assertEqual(feat.requires, ("gate",))
        self.assertEqual(feat.tick_fn, "z52_shutter_sound_tick")
        self.assertEqual(feat.ram_bytes, 256)
        self.assertEqual(feat.MENU_ITEM_ID, 12183)
        self.assertEqual(feat.MENU_LABEL_EN, "Shutter sound")
        self.assertEqual(feat.MENU_LABEL_ZH, "自定义快门音")

        items = feat.menu_items()
        self.assertEqual(len(items), 1)
        spec = items[0]
        self.assertEqual(spec.id, "shutter_sound")
        self.assertEqual(spec.title, "Shutter sound")
        self.assertEqual(spec.options, ("Stock", "Leica M", "Mech DSLR", "Film Click"))
        self.assertEqual(spec.get_fn, "z52_shutter_sound_menu_get")
        self.assertEqual(spec.pick_fn, "z52_shutter_sound_menu_pick")

        alloc = allocate_menu_items(items, stock_count=46)
        self.assertEqual(len(alloc), 1)
        self.assertEqual(alloc[0]["options"], ["Stock", "Leica M", "Mech DSLR", "Film Click"])

    def test_aarch64_compile_and_link(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            gen_dir = Path(td)
            (gen_dir / "z52_ram_slots.h").write_text(
                "#ifndef Z52_RAM_SLOTS_H\n"
                "#define Z52_RAM_SLOTS_H\n"
                "#define Z52_RAM_SHUTTER_SOUND_VA   0x0A165F0D00ULL\n"
                "#define Z52_RAM_SHUTTER_SOUND_SIZE 0x100u\n"
                "#endif\n",
                encoding="utf-8",
            )
            stub_c = gen_dir / "dispatch_stub.c"
            stub_c.write_text("void z52_modules_tick(void) {}\n", encoding="utf-8")

            blob, syms, _relocs = compile_and_link(
                [
                    ROOT / "runtime" / "z52_gate.c",
                    ROOT / "runtime" / "z52_persist.c",
                    SHUTTER_DIR / "shutter_sound.c",
                    stub_c,
                ],
                cave_va=0x408D4000,
                limit_va=0x40900000,
                external_symbols=FW_FUNCS,
                include_dirs=[
                    ROOT / "firmware" / "z52_c120",
                    ROOT / "runtime",
                    SHUTTER_DIR,
                    gen_dir,
                ],
            )
            self.assertGreater(len(blob), 3 * 7712)
            self.assertIn("z52_shutter_sound_tick", syms)
            self.assertIn("z52_shutter_sound_menu_get", syms)
            self.assertIn("z52_shutter_sound_menu_pick", syms)


if __name__ == "__main__":
    unittest.main()
