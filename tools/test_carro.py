"""
Testes do tools/carro.sh (#25) que rodam sem a Pi: a sintaxe, a ajuda e a escolha da câmera.
Cada teste usa um HOME temporário, porque o script cria o ~/vguard/dados-carro.

    cd tools && python3 test_carro.py
"""

import glob
import os
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "carro.sh")
HAS_WEBCAM = bool(glob.glob("/dev/v4l/by-id/usb-*-video-index0"))


def run(*args, **env):
    with tempfile.TemporaryDirectory() as home:
        full_env = dict(os.environ, HOME=home, **env)
        result = subprocess.run(["bash", SCRIPT, *args], capture_output=True, text=True,
                                env=full_env, timeout=90)
        return result.returncode, result.stdout + result.stderr


class CarroTest(unittest.TestCase):

    def test_syntax(self):
        self.assertEqual(subprocess.run(["bash", "-n", SCRIPT]).returncode, 0)

    def test_help_shows_whole_header(self):
        code, out = run("ajuda")
        self.assertEqual(code, 1)
        self.assertIn("carro.sh verificar", out)
        self.assertIn("OBD_HZ=5", out)            # a última linha do cabeçalho
        self.assertNotIn("set -u", out)

    @unittest.skipIf(HAS_WEBCAM, "há uma webcam USB neste computador")
    def test_forced_webcam_missing(self):
        code, out = run("verificar", CAMERA="usb")
        self.assertNotEqual(code, 0)
        self.assertIn("webcam USB não encontrada", out)
        self.assertIn("calibration-driver-usb.json", out)

    @unittest.skipIf(HAS_WEBCAM, "há uma webcam USB neste computador")
    def test_auto_without_webcam_uses_csi(self):
        code, out = run("verificar")
        self.assertIn("Perfil da calibração (OV5647, perfil infravermelho)", out)
        self.assertTrue("OV5647 no CSI" in out or "nenhuma câmera" in out, out)

    @unittest.skipIf(HAS_WEBCAM, "há uma webcam USB neste computador")
    def test_day_profile_for_csi(self):
        _, out = run("verificar", DIA="1")
        self.assertIn("calibration-driver-dia.json", out)

    @unittest.skipUnless(HAS_WEBCAM, "sem webcam USB neste computador")
    def test_auto_with_webcam(self):
        _, out = run("verificar")
        self.assertIn("OK", out)
        self.assertIn("webcam USB em", out)
        self.assertIn("calibration-driver-usb.json", out)


if __name__ == "__main__":
    unittest.main()
