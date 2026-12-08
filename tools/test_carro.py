"""
Testes do tools/carro.sh (#25) que rodam sem a Pi: a sintaxe, a ajuda e a escolha da câmera
(primeiro a OV5647, depois uma webcam USB, senão nenhuma).

A OV5647 é simulada por um rpicam-hello falso no PATH, e a webcam por uma pasta by-id falsa
(V4L_DIR). Cada teste usa um HOME temporário, porque o script cria o ~/vguard/dados-carro.

    cd tools && python3 test_carro.py
"""

import os
import shutil
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "carro.sh")


class CarroTest(unittest.TestCase):

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.home = os.path.join(self.tmp, "home")
        self.bin = os.path.join(self.tmp, "bin")
        self.v4l = os.path.join(self.tmp, "by-id")
        for d in (self.home, self.bin, self.v4l):
            os.makedirs(d)
        # Sem a OV5647: um rpicam-hello que não lista câmera (o do sistema, se houver, fica de fora).
        self.fake_rpicam("No cameras available!")

    def tearDown(self):
        shutil.rmtree(self.tmp)

    def fake_rpicam(self, text):
        path = os.path.join(self.bin, "rpicam-hello")
        with open(path, "w") as f:
            f.write(f"#!/bin/sh\necho '{text}'\n")
        os.chmod(path, 0o755)

    def with_ov5647(self):
        self.fake_rpicam("0 : ov5647 [2592x1944 10-bit GBRG] (/base/soc/i2c0mux/i2c@1/ov5647@36)")

    def with_webcam(self, name="usb-Fake_Cam_123-video-index0"):
        os.symlink("/dev/null", os.path.join(self.v4l, name))
        return os.path.join(self.v4l, name)

    def run_script(self, *args, **env):
        full_env = dict(os.environ, HOME=self.home, V4L_DIR=self.v4l,
                        PATH=self.bin + os.pathsep + os.environ["PATH"], **env)
        for key in ("CAMERA", "DIA"):
            if key not in env:
                full_env.pop(key, None)
        result = subprocess.run(["bash", SCRIPT, *args], capture_output=True, text=True,
                                env=full_env, timeout=90)
        return result.returncode, result.stdout + result.stderr

    def test_syntax(self):
        self.assertEqual(subprocess.run(["bash", "-n", SCRIPT]).returncode, 0)

    def test_help_shows_whole_header(self):
        code, out = self.run_script("ajuda")
        self.assertEqual(code, 1)
        self.assertIn("carro.sh verificar", out)
        self.assertIn("OBD_HZ=5", out)            # a última linha do cabeçalho
        self.assertNotIn("set -u", out)

    # ---------------------------------------------------------------- a ordem das câmeras

    def test_ov5647_first_even_with_webcam(self):
        self.with_ov5647()
        self.with_webcam()
        _, out = self.run_script("verificar")
        self.assertIn("OV5647 no CSI (OV5647, perfil infravermelho)", out)
        self.assertIn("calibration-driver-ir.json", out)
        self.assertNotIn("webcam USB em", out)

    def test_webcam_when_no_ov5647(self):
        self.with_webcam()
        _, out = self.run_script("verificar")
        self.assertIn("webcam USB em /dev/null (Fake_Cam_123)", out)
        self.assertIn("a OV5647 não foi achada no CSI, por isso a webcam", out)
        self.assertIn("Perfil da calibração (webcam USB)", out)
        self.assertIn("calibration-driver-usb.json", out)

    def test_no_camera(self):
        code, out = self.run_script("verificar")
        self.assertNotEqual(code, 0)
        self.assertIn("nenhuma câmera encontrada: nem a OV5647 no CSI, nem uma webcam USB", out)
        self.assertIn("sem câmera, não há perfil a conferir", out)

    def test_calibrate_without_camera_stops(self):
        code, out = self.run_script("calibrar", DISPLAY=":0")
        self.assertNotEqual(code, 0)
        self.assertIn("nenhuma câmera encontrada", out)

    # ---------------------------------------------------------------- forçar e o perfil de dia

    def test_forced_webcam_skips_ov5647(self):
        self.with_ov5647()
        self.with_webcam()
        _, out = self.run_script("verificar", CAMERA="usb")
        self.assertIn("webcam USB em", out)
        self.assertNotIn("por isso a webcam", out)

    def test_forced_webcam_missing(self):
        code, out = self.run_script("verificar", CAMERA="usb")
        self.assertNotEqual(code, 0)
        self.assertIn("webcam USB não encontrada", out)

    def test_forced_csi_missing(self):
        self.with_webcam()
        code, out = self.run_script("verificar", CAMERA="csi")
        self.assertNotEqual(code, 0)
        self.assertIn("a OV5647 não aparece no rpicam-hello", out)

    def test_day_profile_for_ov5647(self):
        self.with_ov5647()
        _, out = self.run_script("verificar", DIA="1")
        self.assertIn("calibration-driver-dia.json", out)
        self.assertIn("OV5647, perfil de dia", out)

    # ---------------------------------------------------------------- com o principal rodando

    def test_running_principal_keeps_its_camera(self):
        # O principal subiu com a webcam; depois a OV5647 apareceu. Vale a câmera dele.
        self.with_ov5647()
        data = os.path.join(self.home, "vguard", "dados-carro")
        os.makedirs(data)
        with open(os.path.join(data, "principal.pid"), "w") as f:
            f.write(str(os.getpid()))                 # um processo vivo
        with open(os.path.join(data, "camera.em-uso"), "w") as f:
            f.write("usb\n/dev/v4l/by-id/usb-Fake-video-index0\n0\n")
        _, out = self.run_script("verificar")
        self.assertIn("câmera em uso pelo principal (webcam USB)", out)
        self.assertIn("calibration-driver-usb.json", out)


if __name__ == "__main__":
    unittest.main()
