#!/usr/bin/env python3
"""Mostra e troca a APN do modem A7670SA, para quando o chip da operadora muda (#23).

O código da Pi não depende da operadora: a APN e o usuário e a senha dela ficam gravados
no próprio modem (contexto 1). Com o chip da Claro, são `claro.com.br`, `claro` e `claro`.

Uso, na Pi, com o principal parado (~/vguard/carro.sh parar):

  python3 modem_apn.py
      só mostra: o chip, a operadora, o registro, o sinal, a APN e a autenticação

  python3 modem_apn.py --apn zap.vivo.com.br --user vivo --password vivo
      grava a APN e a autenticação no contexto 1, confere, reinicia o modem e testa
      a internet pelo usb0. Sem --user, a APN fica sem autenticação.

Opções: --port /dev/ttyUSBn (sem ela, o nome fixo da porta AT), --yes (não pergunta),
--no-reset (grava sem reiniciar o modem).

Só usa a biblioteca padrão. A porta AT é achada pelo nome fixo, nunca varrendo as ttyUSB:
abrir a porta do ESP32 o reinicia.
"""
import argparse
import glob
import os
import re
import select
import subprocess
import sys
import termios
import time

PORT_GLOB = "/dev/serial/by-id/*SIMCom*if04-port0"   # a interface 04 é a porta AT (proposta §7)
CONTEXT = 1
AUTH_TYPES = {"none": 0, "pap": 1, "chap": 2}
# Aspas e quebras de linha quebrariam o comando AT; o modem aceita até 64 caracteres.
SAFE_TEXT = re.compile(r'^[^"\\\r\n\x00-\x1f]{1,64}$')
SAFE_APN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.\-_]{0,62}$")

CEREG_STATES = {
    "0": "não registrado, sem procurar",
    "1": "registrado na operadora",
    "2": "procurando a rede",
    "3": "registro NEGADO (chip sem plano, bloqueado ou sem cadastro)",
    "4": "desconhecido",
    "5": "registrado em roaming",
}

STATUS_QUERIES = [
    ("AT+CPIN?", "chip"),
    ("AT+COPS?", "operadora"),
    ("AT+CEREG?", "registro 4G"),
    ("AT+CSQ", "sinal (10 a 31 é bom, 99 é sem sinal)"),
    ("AT+CGDCONT?", "APN gravada"),
    ("AT+CGAUTH?", "autenticação da APN"),
    ("AT+DIALMODE?", "conexão automática (0 é a ligada)"),
]


# ------------------------------------------------------------------ a porta serial

class AtPort:
    """A porta AT do modem: manda um comando e junta as linhas até o OK ou o ERROR."""

    def __init__(self, path):
        self.path = path
        self.fd = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
        attrs = termios.tcgetattr(self.fd)
        attrs[0] = 0                                             # iflag
        attrs[1] = 0                                             # oflag
        attrs[2] = termios.CS8 | termios.CREAD | termios.CLOCAL  # cflag
        attrs[3] = 0                                             # lflag
        attrs[4] = attrs[5] = termios.B115200
        termios.tcsetattr(self.fd, termios.TCSANOW, attrs)
        termios.tcflush(self.fd, termios.TCIOFLUSH)

    def command(self, cmd, timeout=5.0):
        os.write(self.fd, (cmd + "\r").encode())
        data = b""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            ready, _, _ = select.select([self.fd], [], [], 0.1)
            if not ready:
                continue
            try:
                chunk = os.read(self.fd, 4096)
            except (BlockingIOError, OSError):
                continue
            data += chunk
            text = data.decode(errors="replace")
            if "\r\nOK\r\n" in text or "ERROR" in text:
                break
        return [line.strip() for line in data.decode(errors="replace").splitlines()
                if line.strip() and line.strip() != cmd]

    def close(self):
        try:
            os.close(self.fd)
        except OSError:
            pass


def find_port():
    found = sorted(glob.glob(PORT_GLOB))
    return found[0] if found else None


def port_users(path, proc="/proc", own_pid=None):
    """Os processos que estão com o arquivo aberto, como [(pid, linha de comando)]."""
    own_pid = os.getpid() if own_pid is None else own_pid
    target = os.path.realpath(path)
    users = []
    for entry in os.listdir(proc):
        if not entry.isdigit() or int(entry) == own_pid:
            continue
        fd_dir = os.path.join(proc, entry, "fd")
        try:
            fds = os.listdir(fd_dir)
        except OSError:
            continue                    # processo de outro usuário, ou que já saiu
        links = set()
        for fd in fds:
            try:
                links.add(os.readlink(os.path.join(fd_dir, fd)))
            except OSError:
                pass                    # descritor fechado no meio (o do próprio listdir, por exemplo)
        if target in links:
            try:
                with open(os.path.join(proc, entry, "cmdline"), "rb") as f:
                    cmdline = f.read().replace(b"\0", b" ").decode(errors="replace").strip()
            except OSError:
                cmdline = "?"
            users.append((int(entry), cmdline))
    return users


# ------------------------------------------------------------------ as respostas

def ok(lines):
    return "OK" in lines


def field(lines, prefix):
    """O texto depois do prefixo (ex.: '+CEREG:') na primeira linha que o tem."""
    for line in lines:
        if line.startswith(prefix):
            return line[len(prefix):].strip()
    return None


def split_fields(text):
    """Separa os campos de uma resposta AT pelas vírgulas, respeitando as aspas."""
    fields, current, quoted = [], "", False
    for char in text:
        if char == '"':
            quoted = not quoted
        elif char == "," and not quoted:
            fields.append(current.strip())
            current = ""
            continue
        else:
            current += char
    fields.append(current.strip())
    return fields


def contexts(lines):
    """{cid: (tipo, APN)} pelo AT+CGDCONT?."""
    result = {}
    for line in lines:
        if line.startswith("+CGDCONT:"):
            parts = split_fields(line[len("+CGDCONT:"):])
            if len(parts) >= 3 and parts[0].isdigit():
                result[int(parts[0])] = (parts[1], parts[2])
    return result


def auth(lines, cid=CONTEXT):
    """(tipo, primeiro texto, segundo texto) do contexto pelo AT+CGAUTH?, ou None.

    A nota da SIMCom dá a leitura como <cid>,<auth_type>[,<user>,<passwd>].
    """
    for line in lines:
        if line.startswith("+CGAUTH:"):
            parts = split_fields(line[len("+CGAUTH:"):])
            if parts and parts[0] == str(cid):
                parts += [""] * (4 - len(parts))
                return parts[1], parts[2], parts[3]
    return None


def registration(lines):
    """O estado do +CEREG (o segundo campo), ou None."""
    text = field(lines, "+CEREG:")
    if text is None:
        return None
    parts = split_fields(text)
    return parts[1] if len(parts) >= 2 else None


# ------------------------------------------------------------------ o que a ferramenta faz

def show_status(port, out=print):
    for cmd, what in STATUS_QUERIES:
        lines = port.command(cmd)
        out(f"\n> {cmd}   ({what})")
        for line in lines:
            out(f"  {line}")
        if cmd == "AT+CPIN?":
            pin = field(lines, "+CPIN:")
            if pin and pin != "READY":
                out(f"  ATENÇÃO: o chip pede {pin}. Desligue o PIN do chip num celular e ponha de volta.")
        if cmd == "AT+CEREG?":
            state = registration(lines)
            if state is not None:
                out(f"  = {CEREG_STATES.get(state, 'estado ' + state)}")


def write_auth(port, auth_type, user, password):
    """Grava a autenticação e confere pela leitura. Devolve (deu certo, mensagem)."""
    if auth_type == 0:
        if not ok(port.command(f"AT+CGAUTH={CONTEXT},0")):
            return False, "o modem recusou o AT+CGAUTH sem autenticação"
        return True, "sem autenticação"
    # A nota da SIMCom se contradiz sobre a ordem: a sintaxe é <passwd>,<user> e o exemplo,
    # "username","password". Grava na ordem do exemplo, confere e, se vier trocada, inverte.
    orders = [(user, password), (password, user)] if user != password else [(user, password)]
    for first, second in orders:
        if not ok(port.command(f'AT+CGAUTH={CONTEXT},{auth_type},"{first}","{second}"')):
            continue
        read = auth(port.command("AT+CGAUTH?"))
        if read is None:
            return True, "gravada; a leitura não mostrou a autenticação para conferir"
        read_type, read_user, _ = read
        if read_type == str(auth_type) and read_user in ("", user):
            return True, f"gravada e conferida (usuário {user})"
    return False, "não consegui gravar a autenticação de um jeito que a leitura confirme"


def write_apn(port, apn, auth_type, user, password, out=print):
    if not ok(port.command(f'AT+CGDCONT={CONTEXT},"IP","{apn}"')):
        out("  FALHA: o modem recusou o AT+CGDCONT")
        return False
    saved = contexts(port.command("AT+CGDCONT?")).get(CONTEXT)
    if saved is None or saved[1] != apn:
        out(f"  FALHA: a APN lida de volta é {saved}, e não {apn}")
        return False
    out(f"  OK   APN do contexto {CONTEXT}: {apn}")
    done, message = write_auth(port, auth_type, user, password)
    out(f"  {'OK  ' if done else 'FALHA:'} autenticação: {message}")
    return done


def usb0_address():
    try:
        text = subprocess.run(["ip", "-4", "-o", "addr", "show", "usb0"],
                              capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    match = re.search(r"inet (\d+\.\d+\.\d+\.\d+)", text)
    return match.group(1) if match else None


def ping_usb0():
    try:
        return subprocess.run(["ping", "-c", "3", "-W", "3", "-I", "usb0", "8.8.8.8"],
                              capture_output=True, timeout=20).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def reset_and_check(port, path, out=print, wait=time.sleep):
    """Reinicia o modem, espera ele voltar e registrar, e testa a internet pelo usb0."""
    out("\n== Reiniciando o modem (AT+CRESET); ele some da USB e volta em ~10 s")
    port.command("AT+CRESET", timeout=3)
    port.close()
    wait(8)
    new_port = None
    for _ in range(40):                       # até ~60 s para a porta voltar e aceitar o AT
        found = find_port() or (path if os.path.exists(path) else None)
        if found:
            try:
                candidate = AtPort(found)
                if ok(candidate.command("AT", timeout=1)):
                    new_port = candidate
                    break
                candidate.close()
            except OSError:
                pass
        wait(1.5)
    if new_port is None:
        out("  FALHA: o modem não voltou em 60 s. Tire e ponha a energia do modem e rode de novo sem --apn.")
        return False
    out("  OK   o modem voltou")
    state = None
    for _ in range(45):                       # até ~90 s para registrar
        state = registration(new_port.command("AT+CEREG?"))
        if state in ("1", "5"):
            break
        wait(2)
    new_port.close()
    out(f"  registro: {CEREG_STATES.get(state, state)}")
    if state not in ("1", "5"):
        out("  FALHA: o modem não registrou na operadora. Confira o chip, o plano e a antena.")
        return False
    for _ in range(30):                       # até ~60 s para o usb0 e os dados
        if usb0_address() and ping_usb0():
            out(f"  OK   internet pelo usb0 ({usb0_address()}): o ping respondeu")
            return True
        wait(2)
    out("  FALHA: registrado, mas sem internet pelo usb0. A APN, o usuário e a senha estão certos?")
    return False


# ------------------------------------------------------------------ comando

def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Mostra e troca a APN do modem A7670SA (#23)")
    parser.add_argument("--port", help=f"porta AT do modem (padrão: {PORT_GLOB})")
    parser.add_argument("--apn", help="a APN nova, ex.: zap.vivo.com.br")
    parser.add_argument("--user", help="usuário da APN, se a operadora pedir")
    parser.add_argument("--password", help="senha da APN, se a operadora pedir")
    parser.add_argument("--auth", choices=sorted(AUTH_TYPES), default=None,
                        help="tipo de autenticação (padrão: pap com --user, none sem)")
    parser.add_argument("--yes", action="store_true", help="grava sem perguntar")
    parser.add_argument("--no-reset", action="store_true", help="grava sem reiniciar o modem")
    args = parser.parse_args(argv)
    if args.apn is None and (args.user or args.password or args.auth):
        parser.error("--user, --password e --auth só valem com --apn")
    if args.apn is not None and not SAFE_APN.match(args.apn):
        parser.error("APN inválida: só letras, números, ponto, hífen e sublinhado")
    if (args.user is None) != (args.password is None):
        parser.error("use --user e --password juntos")
    for name in ("user", "password"):
        value = getattr(args, name)
        if value is not None and not SAFE_TEXT.match(value):
            parser.error(f"--{name} inválido: sem aspas, barra invertida nem quebra de linha, até 64 caracteres")
    if args.auth is None:
        args.auth = "pap" if args.user else "none"
    if args.auth != "none" and not args.user:
        parser.error(f"--auth {args.auth} pede --user e --password")
    return args


def main(argv=None):
    args = parse_args(argv)
    path = args.port or find_port()
    if path is None:
        sys.exit(f"Porta AT do modem não encontrada ({PORT_GLOB}). O modem está ligado e na USB da Pi?")
    users = port_users(path)
    if users:
        for pid, cmdline in users:
            print(f"  a porta {path} está aberta pelo pid {pid}: {cmdline[:100]}")
        sys.exit("Outro programa está usando o modem. Rode ~/vguard/carro.sh parar e tente de novo.")

    port = AtPort(path)
    print(f"Modem na porta {path} ({os.path.realpath(path)})")
    port.command("ATE0", timeout=1)
    if args.apn is None:
        show_status(port)
        port.close()
        return 0

    print("\n== Antes")
    show_status(port)
    who = f", usuário {args.user}" if args.user else ""
    print(f"\n== Gravar no contexto {CONTEXT}: APN {args.apn}, autenticação {args.auth}{who}")
    if not args.yes:
        answer = input("  Gravar? A APN antiga deixa de valer [s/N] ").strip().lower()
        if answer not in ("s", "sim"):
            print("  Nada foi gravado.")
            port.close()
            return 1
    if not write_apn(port, args.apn, AUTH_TYPES[args.auth], args.user, args.password):
        port.close()
        return 1
    if args.no_reset:
        port.close()
        print("\n  Gravado. O modem só usa a APN nova depois de reiniciar (tire e ponha a energia dele).")
        return 0
    return 0 if reset_and_check(port, path) else 1


if __name__ == "__main__":
    sys.exit(main())
