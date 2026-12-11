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
        for key in ("CAMERA", "DIA", "REDE"):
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

    # ---------------------------------------------------------------- a rede: 4G ou REDE=wifi

    def fake_net(self, wlan0="172.20.10.12", usb0="", dev="wlan0"):
        """O ip, o curl e o timedatectl falsos: os endereços do wlan0 e do usb0 ("" = sem
        endereço) e a interface por onde sai a rota até o servidor ("" = sem rota)."""
        ip = f"""#!/bin/sh
case "$*" in
  *"addr show wlan0"*) [ -n "{wlan0}" ] && echo "3: wlan0    inet {wlan0}/28 brd 172.20.10.15 scope global wlan0";;
  *"addr show usb0"*) [ -n "{usb0}" ] && echo "4: usb0    inet {usb0}/24 brd 192.168.0.255 scope global usb0";;
  *"route get"*) [ -n "{dev}" ] || {{ echo "RTNETLINK answers: Network is unreachable" >&2; exit 2; }}
                 echo "137.131.134.255 via 172.20.10.1 dev {dev} src 172.20.10.12 uid 1000";;
esac
exit 0
"""
        for name, text in (("ip", ip), ("curl", "#!/bin/sh\necho 200\n"),
                           ("timedatectl", "#!/bin/sh\necho yes\n")):
            path = os.path.join(self.bin, name)
            with open(path, "w") as f:
                f.write(text)
            os.chmod(path, 0o755)

    def test_default_network_still_needs_the_modem(self):
        self.with_webcam()
        self.fake_net()                                  # só o Wi-Fi
        _, out = self.run_script("verificar")
        self.assertIn("Rede: o modem 4G (usb0)", out)
        self.assertIn("o usb0 não tem endereço", out)

    def test_wifi_network_without_the_modem(self):
        self.with_webcam()
        self.fake_net()
        _, out = self.run_script("verificar", REDE="wifi")
        self.assertIn("Rede: o Wi-Fi (wlan0), sem o 4G (REDE=wifi)", out)
        self.assertIn("wlan0 com o endereço 172.20.10.12", out)
        self.assertIn("o servidor (137.131.134.255) sai pelo Wi-Fi", out)
        self.assertIn("o backend responde (HTTP 200)", out)
        self.assertIn("relógio sincronizado", out)
        self.assertIn("sem o modem (REDE=wifi): o principal roda sem GPS", out)
        self.assertNotIn("usb0", out)

    def test_wifi_network_without_wifi(self):
        self.fake_net(wlan0="", dev="")
        code, out = self.run_script("verificar", REDE="wifi")
        self.assertNotEqual(code, 0)
        self.assertIn("o wlan0 não tem endereço", out)
        self.assertNotIn("o backend responde", out)

    def test_wifi_network_warns_when_the_modem_still_routes(self):
        self.fake_net(usb0="192.168.0.100", dev="usb0")
        _, out = self.run_script("verificar", REDE="wifi")
        self.assertIn("sairia pelo usb0, e não pelo Wi-Fi: o modem ainda está na USB da Pi?", out)

    def test_status_keeps_the_network_the_principal_started_with(self):
        # O principal subiu com REDE=wifi; o status, sem o REDE, vale a rede dele.
        self.fake_net()
        data = os.path.join(self.home, "vguard", "dados-carro")
        os.makedirs(data)
        with open(os.path.join(data, "principal.pid"), "w") as f:
            f.write(str(os.getpid()))                 # um processo vivo
        with open(os.path.join(data, "rede.em-uso"), "w") as f:
            f.write("wifi\n")
        _, out = self.run_script("status")
        self.assertIn("a rota até o servidor é pelo Wi-Fi (wlan0; REDE=wifi)", out)
        self.assertNotIn("NÃO pelo 4G", out)

    def test_status_on_4g_still_flags_wifi(self):
        # O caso das telas de 11/12: o principal subiu pelo 4G e a rota foi para o wlan0.
        self.fake_net()
        data = os.path.join(self.home, "vguard", "dados-carro")
        os.makedirs(data)
        with open(os.path.join(data, "principal.pid"), "w") as f:
            f.write(str(os.getpid()))
        with open(os.path.join(data, "rede.em-uso"), "w") as f:
            f.write("4g\n")
        _, out = self.run_script("status")
        self.assertIn("a rota até o servidor é pelo wlan0, NÃO pelo 4G", out)

    def test_unknown_network_is_refused(self):
        code, out = self.run_script("status", REDE="wi-fi")
        self.assertEqual(code, 1)
        self.assertIn("use REDE=4g (o padrão) ou REDE=wifi", out)


if __name__ == "__main__":
    unittest.main()
