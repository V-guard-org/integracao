"""
Testes da troca da APN do modem (tools/modem_apn.py, #23): a leitura das respostas,
a gravação conferida e as opções, sem o modem.

    cd tools && python3 test_modem_apn.py
"""

import os
import tempfile
import unittest

from modem_apn import (auth, contexts, parse_args, port_users, registration, show_status,
                       split_fields, write_apn, write_auth)


class FakeModem:
    """Responde aos comandos AT como o A7670SA, guardando o contexto e a autenticação.

    `swapped` faz o modem guardar os dois textos do AT+CGAUTH na ordem da sintaxe da nota
    da SIMCom (<passwd>,<user>), e a leitura mostrar <user>,<passwd>.
    """

    def __init__(self, apn="claro.com.br", swapped=False, refuse=()):
        self.apn = apn
        self.auth = ("1", "claro", "claro")
        self.swapped = swapped
        self.refuse = refuse
        self.sent = []

    def command(self, cmd, timeout=5.0):
        self.sent.append(cmd)
        if any(cmd.startswith(prefix) for prefix in self.refuse):
            return ["ERROR"]
        if cmd == "AT+CGDCONT?":
            return [f'+CGDCONT: 1,"IP","{self.apn}","0.0.0.0",0,0,0,0,0,0', "OK"]
        if cmd.startswith("AT+CGDCONT=1,"):
            self.apn = split_fields(cmd[len("AT+CGDCONT="):])[2]
            return ["OK"]
        if cmd == "AT+CGAUTH?":
            kind, user, password = self.auth
            if kind == "0":
                return ["+CGAUTH: 1,0", "OK"]
            return [f'+CGAUTH: 1,{kind},"{user}","{password}"', "OK"]
        if cmd.startswith("AT+CGAUTH=1,"):
            parts = split_fields(cmd[len("AT+CGAUTH="):]) + ["", ""]
            first, second = parts[2], parts[3]
            self.auth = (parts[1], second, first) if self.swapped else (parts[1], first, second)
            return ["OK"]
        if cmd == "AT+CPIN?":
            return ["+CPIN: READY", "OK"]
        if cmd == "AT+CEREG?":
            return ["+CEREG: 0,1", "OK"]
        return ["OK"]


class ParseTest(unittest.TestCase):
    """Respostas no formato visto no modem em 10/11 e na nota da SIMCom."""

    def test_split_respects_quotes(self):
        self.assertEqual(split_fields(' 1,"IP","a,b",0'), ["1", "IP", "a,b", "0"])

    def test_contexts(self):
        lines = ['+CGDCONT: 1,"IP","claro.com.br","0.0.0.0",0,0,0,0,0,0',
                 '+CGDCONT: 2,"IPV4V6","ims","0.0.0.0",0,0,0,0,0,0', "OK"]
        self.assertEqual(contexts(lines), {1: ("IP", "claro.com.br"), 2: ("IPV4V6", "ims")})

    def test_auth(self):
        self.assertEqual(auth(['+CGAUTH: 1,1,"claro","claro"', "OK"]), ("1", "claro", "claro"))
        self.assertEqual(auth(["+CGAUTH: 1,0", "OK"]), ("0", "", ""))
        self.assertIsNone(auth(["+CGAUTH: 2,1,\"x\",\"y\"", "OK"]))
        self.assertIsNone(auth(["ERROR"]))

    def test_registration(self):
        self.assertEqual(registration(["+CEREG: 0,1", "OK"]), "1")
        self.assertEqual(registration(["+CEREG: 0,3", "OK"]), "3")
        self.assertIsNone(registration(["ERROR"]))


class WriteTest(unittest.TestCase):

    def quiet(self, *_):
        pass

    def test_writes_apn_and_pap(self):
        modem = FakeModem()
        self.assertTrue(write_apn(modem, "zap.vivo.com.br", 1, "vivo", "vivo", out=self.quiet))
        self.assertEqual(modem.apn, "zap.vivo.com.br")
        self.assertEqual(modem.auth, ("1", "vivo", "vivo"))
        self.assertIn('AT+CGDCONT=1,"IP","zap.vivo.com.br"', modem.sent)

    def test_without_auth(self):
        modem = FakeModem()
        self.assertTrue(write_apn(modem, "internet.exemplo", 0, None, None, out=self.quiet))
        self.assertIn("AT+CGAUTH=1,0", modem.sent)
        self.assertEqual(modem.auth[0], "0")

    def test_swapped_order_is_fixed(self):
        # O modem que guarda na ordem da sintaxe (<passwd>,<user>): a leitura denuncia,
        # e a ferramenta grava de novo na outra ordem.
        modem = FakeModem(swapped=True)
        done, _ = write_auth(modem, 1, "usuario", "segredo")
        self.assertTrue(done)
        self.assertEqual(modem.auth, ("1", "usuario", "segredo"))
        writes = [c for c in modem.sent if c.startswith("AT+CGAUTH=1,")]
        self.assertEqual(writes, ['AT+CGAUTH=1,1,"usuario","segredo"', 'AT+CGAUTH=1,1,"segredo","usuario"'])

    def test_same_user_and_password_writes_once(self):
        modem = FakeModem(swapped=True)
        done, _ = write_auth(modem, 1, "tim", "tim")
        self.assertTrue(done)
        self.assertEqual(len([c for c in modem.sent if c.startswith("AT+CGAUTH=1,")]), 1)

    def test_refused_apn_stops(self):
        modem = FakeModem(refuse=("AT+CGDCONT=",))
        self.assertFalse(write_apn(modem, "zap.vivo.com.br", 1, "vivo", "vivo", out=self.quiet))
        self.assertFalse(any(c.startswith("AT+CGAUTH=") for c in modem.sent))

    def test_status_only_reads(self):
        modem = FakeModem()
        lines = []
        show_status(modem, out=lines.append)
        self.assertTrue(all("=" not in c for c in modem.sent), modem.sent)
        self.assertIn("  = registrado na operadora", lines)


class ArgsTest(unittest.TestCase):

    def test_defaults(self):
        args = parse_args([])
        self.assertIsNone(args.apn)
        self.assertEqual(args.auth, "none")

    def test_pap_by_default_with_user(self):
        args = parse_args(["--apn", "zap.vivo.com.br", "--user", "vivo", "--password", "vivo"])
        self.assertEqual(args.auth, "pap")

    def test_rejects(self):
        bad = [
            ["--apn", 'x",1'],                                  # aspas na APN
            ["--apn", "ok.br", "--user", "a"],                   # usuário sem senha
            ["--apn", "ok.br", "--user", 'a"b', "--password", "c"],
            ["--apn", "ok.br", "--user", "a", "--password", "b\nAT+CFUN=0"],
            ["--user", "a", "--password", "b"],                  # sem --apn
            ["--apn", "ok.br", "--auth", "chap"],                # chap sem usuário
        ]
        for argv in bad:
            with self.subTest(argv=argv), self.assertRaises(SystemExit):
                parse_args(argv)


class PortUsersTest(unittest.TestCase):

    def test_finds_this_process(self):
        with tempfile.NamedTemporaryFile() as f:
            users = port_users(f.name, own_pid=-1)
            self.assertIn(os.getpid(), [pid for pid, _ in users])
            self.assertEqual(port_users(f.name), [])       # o próprio processo não conta


if __name__ == "__main__":
    unittest.main()
