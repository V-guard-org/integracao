#!/usr/bin/env bash
# V-GUARD: deixa a Pi pronta para o ensaio no carro e sobe o programa principal, com a câmera
# (uma webcam USB ou a OV5647 no CSI) e o ESP32 com o firmware do carro (o esp32 do firmware_esp32).
# Fica na Pi em ~/vguard/carro.sh, copiado deste repositório (tools/carro.sh, #25) sem trocar o ramo:
#   git fetch origin <ramo> && git show <commit>:tools/carro.sh > ~/vguard/carro.sh && chmod +x ~/vguard/carro.sh
# É a versão para o carro do demo.sh da apresentação: escolhe a câmera, calibra na própria Pi e
# mostra o OBD no status.
#
# Uso, no terminal da Pi:
#   ~/vguard/carro.sh verificar  só confere (ESP32, câmera, modem, rede, segredos e perfil), sem subir nada
#   ~/vguard/carro.sh calibrar   calibra o motorista com a câmera escolhida: num terminal da TELA da Pi
#                                (compartilhamento de tela do Connect), com a câmera já presa no lugar
#   ~/vguard/carro.sh            confere tudo e sobe o principal (o "Remote shell" do Connect serve)
#   ~/vguard/carro.sh status     o que está no ar, o OBD, o firmware do ESP32 e por onde os dados saem
#   ~/vguard/carro.sh log        acompanha o log (Ctrl+C só para de mostrar; o principal continua)
#   ~/vguard/carro.sh parar      encerra o principal e o túnel. Antes de tirar a chave: parar e sudo poweroff
#
# A câmera, nesta ordem (Thiago, 07/12): a OV5647 no CSI; se ela não estiver ligada, uma webcam
# USB; sem nenhuma das duas, o aviso de que não achou câmera. CAMERA=csi ou CAMERA=usb na frente
# força uma delas. Cada câmera tem a própria calibração (calibration-driver-ir.json, -dia.json e
# -usb.json). Com o principal rodando, vale a câmera com que ele subiu.
# A OV5647 fica com o perfil infravermelho (--infrared). Para o perfil de dia dela, rode tudo com
# DIA=1 na frente (DIA=1 ~/vguard/carro.sh calibrar, DIA=1 ~/vguard/carro.sh). Com a webcam, o DIA
# não muda nada. A taxa do OBD é 12,5 pedidos/s; OBD_HZ=5 na frente usa outra.
# A rede é o 4G do modem (usb0). Sem o modem, REDE=wifi na frente usa o Wi-Fi (wlan0) no lugar
# dele, sem o GPS, que é o do modem (REDE=wifi ~/vguard/carro.sh verificar, REDE=wifi ~/vguard/carro.sh).
# Com o principal rodando, vale a rede com que ele subiu.
set -u

VM=137.131.134.255
BACKEND=https://vguard-projeto.mytunnel.org/api
DEVICE=${DEVICE:-vguard-01}
SEGREDOS=$HOME/vguard-mqtt
DADOS=$HOME/vguard/dados-carro
CODIGO=$HOME/vguard/integracao
PY_PRINCIPAL=$HOME/vguard/venv-principal/bin/python
PY_VISAO=$CODIGO/.venv/bin/python
OBD_HZ=${OBD_HZ:-12.5}
V4L_DIR=${V4L_DIR:-/dev/v4l/by-id}      # outra pasta só nos testes (tools/test_carro.py)
PID_PRINCIPAL=$DADOS/principal.pid
CAMERA_EM_USO=$DADOS/camera.em-uso     # a câmera com que o principal subiu: tipo, webcam e DIA
# Preenchidos pelo escolher_camera, só nos comandos que usam a câmera (verificar, calibrar e subir):
# procurar a OV5647 leva alguns segundos.
TIPO=nenhuma; WEBCAM=""; CSI_ACHADA=0; DIA_USADO=0
CAM_ARGS=(); CONTEXTO=""; PERFIL=""; MODO="câmera não escolhida"
PID_TUNEL=$DADOS/tunel.pid
# Diferente da demo.sh, mostra as mudanças do obd e do sd do ESP32: no carro, são o que importa.
FILTRO='^W0000|^INFO: Created|cpuinfo|absl|^WARNING: All log|landmark_projection|inference_feedback|ESP32 (obd_hz|imu|estado):|esp32: ESP32: IMU'

mkdir -p "$DADOS"
ok()    { printf '  \033[32mOK\033[0m   %s\n' "$*"; }
falha() { printf '  \033[31mFALHA\033[0m %s\n' "$*"; }
aviso() { printf '  \033[33mAVISO\033[0m %s\n' "$*"; }
titulo(){ printf '\n\033[1m== %s\033[0m\n' "$*"; }
vivo()  { [ -f "$1" ] && kill -0 "$(cat "$1")" 2>/dev/null; }
log_atual() { ls -t "$DADOS"/principal-*.log 2>/dev/null | head -1; }

# A rede, como a câmera: com o principal rodando, a com que ele subiu; senão, a do REDE.
REDE_EM_USO=$DADOS/rede.em-uso
if vivo "$PID_PRINCIPAL" && [ -s "$REDE_EM_USO" ]; then REDE_USADA=$(cat "$REDE_EM_USO"); else REDE_USADA=${REDE:-4g}; fi
case "$REDE_USADA" in
  4g)   REDE_NOME=4G;;
  wifi) REDE_NOME=Wi-Fi;;
  *)    echo "REDE=$REDE_USADA: use REDE=4g (o padrão) ou REDE=wifi"; exit 1;;
esac

# ---------------------------------------------------------------- rede
rede() {   # $1 = "so-conferir": não espera nem põe a rota
  if [ "$REDE_USADA" = wifi ]; then
    rede_wifi || return 1
  else
    rede_4g "${1:-}" || return 1
  fi

  local codigo i
  codigo=$(curl -s -o /dev/null -w '%{http_code}' --max-time 25 "$BACKEND/" || true)
  if [ -n "$codigo" ] && [ "$codigo" != "000" ]; then
    ok "o backend responde (HTTP $codigo)"
  elif [ "$REDE_USADA" = wifi ]; then
    falha "o backend não respondeu em 25 s: o Wi-Fi tem internet? Confira a rede (ou o roteador do celular) e rode de novo."
    return 1
  else
    falha "o backend não respondeu em 25 s: sinal fraco? Confira as antenas e rode de novo."
    return 1
  fi

  for i in $(seq 1 30); do
    [ "$(timedatectl show -p NTPSynchronized --value)" = yes ] && break
    [ "${1:-}" = so-conferir ] && break
    [ "$i" = 1 ] && echo "  esperando o relógio sincronizar (até 60 s)..."
    sleep 2
  done
  if [ "$(timedatectl show -p NTPSynchronized --value)" = yes ]; then
    ok "relógio sincronizado: $(date '+%d/%m/%Y %H:%M:%S')"
  else
    aviso "o relógio ainda não sincronizou ($(date '+%d/%m %H:%M')). Sem a hora, a Pi não manda o \$H, e o ESP32 entra sozinho no modo autônomo depois de 120 s (t desde o boot no SD dele)."
  fi
}

# REDE=wifi: o Wi-Fi no lugar do modem. O servidor sai pela rota padrão, sem rota posta à mão.
rede_wifi() {
  titulo "Rede: o Wi-Fi (wlan0), sem o 4G (REDE=wifi)"
  local ip dev
  ip=$(ip -4 -o addr show wlan0 2>/dev/null | awk '{print $4}' | cut -d/ -f1)
  if [ -z "$ip" ]; then
    falha "o wlan0 não tem endereço: conecte a Pi ao Wi-Fi e rode de novo"
    return 1
  fi
  ok "wlan0 com o endereço $ip"
  dev=$(ip -o route get "$VM" 2>/dev/null | awk '{for (i=1;i<NF;i++) if ($i=="dev") print $(i+1)}')
  if [ "$dev" = wlan0 ]; then
    ok "o servidor ($VM) sai pelo Wi-Fi"
  else
    aviso "o tráfego até o servidor sairia pelo ${dev:-nada}, e não pelo Wi-Fi: o modem ainda está na USB da Pi?"
  fi
}

rede_4g() {   # $1 = "so-conferir": não espera nem põe a rota
  titulo "Rede: o modem 4G (usb0)"
  local ip="" i
  for i in $(seq 1 45); do
    ip=$(ip -4 -o addr show usb0 2>/dev/null | awk '{print $4}' | cut -d/ -f1)
    [ -n "$ip" ] && break
    [ "${1:-}" = so-conferir ] && break
    [ "$i" = 1 ] && echo "  esperando o modem subir (até 90 s)..."
    sleep 2
  done
  if [ -z "$ip" ]; then
    falha "o usb0 não tem endereço. Confira se o modem está ligado (LED) e na USB da Pi, espere 1 min e rode de novo."
    return 1
  fi
  ok "usb0 com o endereço $ip"

  local gw dev
  gw=$(ip -4 route show dev usb0 default | awk '{print $3; exit}')
  gw=${gw:-192.168.0.1}
  dev=$(ip -o route get "$VM" | awk '{for (i=1;i<NF;i++) if ($i=="dev") print $(i+1)}')
  if [ "$dev" != "usb0" ]; then
    if [ "${1:-}" = so-conferir ]; then
      aviso "o tráfego até o servidor sairia pelo $dev, não pelo 4G (o ~/vguard/carro.sh põe a rota)"
    else
      echo "  o tráfego até o servidor sairia pelo $dev; pondo a rota pelo 4G (o sudo pede a senha da Pi):"
      sudo ip route replace "$VM/32" via "$gw" dev usb0 || { falha "não consegui pôr a rota"; return 1; }
    fi
  fi
  [ "$(ip -o route get "$VM" | awk '{for (i=1;i<NF;i++) if ($i=="dev") print $(i+1)}')" = usb0 ] &&
    ok "o servidor ($VM) sai pelo 4G"
  return 0
}

# ---------------------------------------------------------------- por onde os dados saem
caminho() {
  local ip4g dev origem mb
  ip4g=$(ip -4 -o addr show usb0 2>/dev/null | awk '{print $4}' | cut -d/ -f1)
  dev=$(ip -o route get "$VM" 2>/dev/null | awk '{for (i=1;i<NF;i++) if ($i=="dev") print $(i+1)}')
  origem=$(ss -tn | awk -v d="$VM:22" '$5==d {print $4; exit}' | sed 's/:[0-9]*$//')
  if [ "$REDE_USADA" = wifi ]; then
    if [ -z "$dev" ]; then
      falha "sem rota até o servidor: o Wi-Fi caiu? Confira a rede da Pi"
    elif [ "$dev" = wlan0 ]; then
      ok "a rota até o servidor é pelo Wi-Fi (wlan0; REDE=wifi)"
    else
      aviso "a rota até o servidor é pelo $dev, e não pelo Wi-Fi (REDE=wifi)"
    fi
    if [ -z "$origem" ]; then
      echo "  (o túnel do MQTT não está aberto agora)"
    else
      ok "o túnel do MQTT saiu de $origem"
    fi
    return 0
  fi
  if [ "$dev" = usb0 ]; then
    ok "a rota até o servidor é pelo 4G (usb0, $ip4g)"
  else
    falha "a rota até o servidor é pelo ${dev:-nada}, NÃO pelo 4G: rode ~/vguard/carro.sh parar  e depois  ~/vguard/carro.sh"
  fi
  if [ -z "$origem" ]; then
    echo "  (o túnel do MQTT não está aberto agora)"
  elif [ -n "$ip4g" ] && [ "$origem" = "$ip4g" ]; then
    ok "o túnel do MQTT saiu do endereço do 4G ($origem)"
  else
    falha "o túnel do MQTT saiu de $origem, que NÃO é o 4G ($ip4g): rode ~/vguard/carro.sh parar  e depois  ~/vguard/carro.sh"
  fi
  mb=$(awk '{s+=$1} END {printf "%.2f", s/1e6}' /sys/class/net/usb0/statistics/rx_bytes /sys/class/net/usb0/statistics/tx_bytes 2>/dev/null)
  [ -n "$mb" ] && echo "  tráfego no 4G desde que a Pi ligou: $mb MB"
}

# ---------------------------------------------------------------- túnel do MQTT
tunel() {
  titulo "Túnel do MQTT até o servidor"
  if ss -ltn | grep -q "127.0.0.1:18883 "; then
    if vivo "$PID_TUNEL"; then ok "túnel já no ar (religa sozinho)"; else ok "túnel já no ar (aberto à mão; não religa sozinho)"; fi
  else
    setsid bash -c "echo \$\$ > '$PID_TUNEL'; while true; do
        ssh -NT -i \$HOME/.ssh/vguard_mqtt_tunel -o IdentitiesOnly=yes -o BatchMode=yes \
          -o ExitOnForwardFailure=yes -o ServerAliveInterval=15 -o ServerAliveCountMax=3 \
          -o ConnectTimeout=20 -L 127.0.0.1:18883:127.0.0.1:8883 ubuntu@$VM
        sleep 5
      done" > "$DADOS/tunel.log" 2>&1 < /dev/null &
    sleep 1
    local i
    for i in $(seq 1 15); do ss -ltn | grep -q "127.0.0.1:18883 " && break; sleep 2; done
    if ss -ltn | grep -q "127.0.0.1:18883 "; then
      ok "túnel aberto (se o 4G cair, ele religa sozinho)"
    else
      falha "o túnel não abriu em 30 s. Veja $DADOS/tunel.log"
      return 1
    fi
  fi
  caminho
}

# ---------------------------------------------------------------- a câmera
tem_ov5647()   { timeout 20 rpicam-hello --list-cameras 2>/dev/null | grep -q ov5647; }
achar_webcam() { ls "$V4L_DIR"/usb-*-video-index0 2>/dev/null | head -1; }

escolher_camera() {
  local dia=${DIA:-0}
  WEBCAM=$(achar_webcam); CSI_ACHADA=0
  if vivo "$PID_PRINCIPAL" && [ -s "$CAMERA_EM_USO" ]; then
    { read -r TIPO; read -r WEBCAM; read -r dia; } < "$CAMERA_EM_USO"
  else
    case "${CAMERA:-auto}" in
      csi) TIPO=csi;;
      usb) TIPO=usb;;
      *)   if tem_ov5647; then TIPO=csi; CSI_ACHADA=1
           elif [ -n "$WEBCAM" ]; then TIPO=usb
           else TIPO=nenhuma; fi;;
    esac
  fi
  DIA_USADO=$dia
  case "$TIPO" in
    csi)
      if [ "$dia" = 1 ]; then
        CAM_ARGS=(--source picamera2)
        CONTEXTO="source=picamera2;camera=0;infrared=False"
        PERFIL=$DADOS/calibration-driver-dia.json
        MODO="OV5647, perfil de dia"
      else
        CAM_ARGS=(--source picamera2 --infrared)
        # O mesmo context e o mesmo nome do perfil da CSI no --source auto (integracao #22).
        CONTEXTO="source=picamera2;camera=0;infrared=True"
        PERFIL=$DADOS/calibration-driver-ir.json
        MODO="OV5647, perfil infravermelho"
      fi;;
    usb)
      # Pelo nome fixo, e não pelo número: com a OV5647 ligada, o /dev/video0 é a CSI (proposta §6.6).
      # O perfil fica preso a esta webcam: outra webcam pede outra calibração.
      CAM_ARGS=(--source "$WEBCAM")
      CONTEXTO="source=$WEBCAM;camera=0;infrared=False"
      PERFIL=$DADOS/calibration-driver-usb.json
      MODO="webcam USB";;
    *)
      TIPO=nenhuma; CAM_ARGS=(); CONTEXTO=""; PERFIL=""
      MODO="nenhuma câmera";;
  esac
}

camera() {
  if vivo "$PID_PRINCIPAL"; then ok "câmera em uso pelo principal ($MODO)"; return 0; fi
  case "$TIPO" in
    csi)
      if [ "$CSI_ACHADA" = 1 ] || tem_ov5647; then
        ok "OV5647 no CSI ($MODO)"
      else
        falha "a OV5647 não aparece no rpicam-hello --list-cameras: com a Pi DESLIGADA e fora da tomada, confira o cabo flat no conector CAMERA"
        return 1
      fi;;
    usb)
      if [ -n "$WEBCAM" ] && [ -e "$WEBCAM" ]; then
        ok "webcam USB em $(readlink -f "$WEBCAM") ($(basename "$WEBCAM" | sed 's/^usb-//; s/-video-index0$//'))"
        [ "${CAMERA:-auto}" = auto ] && echo "        (a OV5647 não foi achada no CSI, por isso a webcam)"
      else
        falha "webcam USB não encontrada em $V4L_DIR/: ligue a USB dela direto na Pi e rode de novo"
        return 1
      fi;;
    *)
      falha "nenhuma câmera encontrada: nem a OV5647 no CSI, nem uma webcam USB"
      echo "        Com a OV5647: com a Pi DESLIGADA e fora da tomada, confira o cabo flat no conector CAMERA."
      echo "        Com uma webcam USB: ligue-a direto na Pi (ls $V4L_DIR/ tem de mostrar um usb-...-video-index0)."
      return 1;;
  esac
}

# ---------------------------------------------------------------- aparelhos

aparelhos() {
  titulo "ESP32, câmera, modem e segredos"
  local esp at erro=0
  esp=$(ls /dev/serial/by-id/*CP2102*if00-port0 2>/dev/null | head -1)
  if [ -n "$esp" ]; then ok "ESP32 em $(readlink -f "$esp")"; else falha "ESP32 não encontrado: ligue o cabo USB do ESP32 na Pi"; erro=1; fi
  camera || erro=1
  at=$(ls /dev/serial/by-id/*SIMCom*if04-port0 2>/dev/null | head -1)
  if [ -n "$at" ]; then ok "porta AT do modem (o GPS) em $(readlink -f "$at")"
  elif [ "$REDE_USADA" = wifi ]; then aviso "sem o modem (REDE=wifi): o principal roda sem GPS"
  else aviso "porta AT do modem não encontrada: o principal roda sem GPS"; fi
  local f
  for f in ca.crt senha-$DEVICE token-$DEVICE; do
    [ -s "$SEGREDOS/$f" ] || { falha "falta o $SEGREDOS/$f"; erro=1; }
  done
  [ $erro = 0 ] && ok "segredos do $DEVICE no lugar"
  return $erro
}

# ---------------------------------------------------------------- perfil da calibração
confere_perfil() {   # $1 = arquivo; sai 0 se a Pi aceita
  ( cd "$CODIGO/vision" && "$PY_VISAO" -B - "$1" "$CONTEXTO" <<'EOF'
import sys
sys.path.insert(0, ".")
from calibration import CalibrationProfile, CalibrationSession
path, context = sys.argv[1], sys.argv[2]
try:
    profile = CalibrationProfile.load(path)
    CalibrationSession(path, context=context)
    if (profile.width, profile.height) != (640, 480):
        raise ValueError(f"resolução {profile.width}x{profile.height}, e a Pi usa 640x480")
except Exception as exc:
    print(f"  perfil recusado: {exc}")
    sys.exit(1)
pitch, yaw, roll = profile.neutral_pose
print(f"  640x480; postura: pitch {pitch:.1f}, yaw {yaw:.1f}, roll {roll:.1f} graus; "
      f"olhos: {'sim' if profile.left_eye else 'não (só a postura)'}")
EOF
  )
}

perfil() {   # $1 = "so-conferir": não pergunta
  titulo "Perfil da calibração ($MODO)"
  if [ "$TIPO" = nenhuma ]; then falha "sem câmera, não há perfil a conferir"; return 1; fi
  if [ -f "$PERFIL" ] && confere_perfil "$PERFIL"; then
    echo "  feito em $(date -r "$PERFIL" '+%d/%m às %H:%M')"
    [ "${1:-}" = so-conferir ] && { ok "perfil em $PERFIL"; return 0; }
    local r
    read -r -p "  usar este perfil? Só se a câmera não saiu do lugar e o motorista é o mesmo [s/N] " r
    case "$r" in s|S|sim) ok "usando o perfil"; return 0;; esac
  else
    falha "sem perfil válido em $PERFIL"
  fi
  echo "  Calibre com a câmera já presa na posição do carro, num terminal da TELA da Pi (Connect):"
  echo "      ${DIA:+DIA=1 }~/vguard/carro.sh calibrar"
  return 1
}

calibrar() {
  titulo "Calibração do motorista ($MODO)"
  if vivo "$PID_PRINCIPAL"; then falha "o principal está usando a câmera: ~/vguard/carro.sh parar  antes"; return 1; fi
  if [ -z "${DISPLAY:-}${WAYLAND_DISPLAY:-}" ]; then
    falha "a calibração abre uma janela: rode num terminal da TELA da Pi (compartilhamento de tela do Connect), e não no Remote shell nem pelo SSH"
    return 1
  fi
  camera || return 1
  echo "  A câmera presa na posição do carro, e o motorista sentado como se dirigisse."
  echo "  Clique na janela. ESPAÇO começa; olhar para a frente; fechar os olhos até o 'pode abrir';"
  echo "  depois a conferência (lado, bocejo, estrada). O perfil é gravado sozinho. No fim, Q sai."
  [ -f "$PERFIL" ] && cp "$PERFIL" "$PERFIL.$(date +%Y%m%d-%H%M%S)"
  ( cd "$CODIGO" && QT_QPA_PLATFORM=xcb VGUARD_DATA="$DADOS" "$PY_PRINCIPAL" -B vguard.py "${CAM_ARGS[@]}" \
      --no-esp32 --no-gps --no-sync --calibration-file "$PERFIL" --calibrate )
  if [ -f "$PERFIL" ] && confere_perfil "$PERFIL"; then
    ok "perfil gravado em $PERFIL. Agora: ${DIA:+DIA=1 }~/vguard/carro.sh"
  else
    falha "o perfil não foi gravado: rode de novo e siga a tela até o fim dos olhos"
    return 1
  fi
}

# ---------------------------------------------------------------- principal
subir() {
  titulo "Programa principal"
  if vivo "$PID_PRINCIPAL"; then ok "o principal já está rodando (pid $(cat "$PID_PRINCIPAL"))"; return 0; fi
  local esp log
  esp=$(ls /dev/serial/by-id/*CP2102*if00-port0 2>/dev/null | head -1)
  log="$DADOS/principal-$(date +%Y%m%d-%H%M%S).log"
  cd "$CODIGO" || return 1
  setsid bash -c 'echo $$ > "$0"; exec "$@"' "$PID_PRINCIPAL" env \
      VGUARD_DATA="$DADOS" VGUARD_ESP32="$esp" VGUARD_DEVICE="$DEVICE" VGUARD_OBD_HZ="$OBD_HZ" \
      VGUARD_MQTT_HOST=127.0.0.1 VGUARD_MQTT_PORT=18883 VGUARD_MQTT_CA="$SEGREDOS/ca.crt" \
      VGUARD_MQTT_PASSWORD_FILE="$SEGREDOS/senha-$DEVICE" \
      VGUARD_BACKEND="$BACKEND" VGUARD_TOKEN_FILE="$SEGREDOS/token-$DEVICE" \
      "$PY_PRINCIPAL" -B vguard.py --headless "${CAM_ARGS[@]}" --calibration-file "$PERFIL" \
      > "$log" 2>&1 < /dev/null &
  printf '%s\n%s\n%s\n' "$TIPO" "$WEBCAM" "$DIA_USADO" > "$CAMERA_EM_USO"
  echo "$REDE_USADA" > "$REDE_EM_USO"
  sleep 1
  echo "  subindo (pid $(cat "$PID_PRINCIPAL"), $MODO); log em $log"
  echo "  esperando a visão, o MQTT e o ESP32 (até 60 s)..."
  local i
  for i in $(seq 1 30); do
    sleep 2
    vivo "$PID_PRINCIPAL" || break
    grep -q "FPS em" "$log" && grep -q "MQTT conectado" "$log" && grep -q "ESP32 validado" "$log" && break
  done
  if ! vivo "$PID_PRINCIPAL"; then
    falha "o principal saiu. As últimas linhas do log:"
    grep -vE "$FILTRO" "$log" | tail -15 | sed 's/^/    /'
    return 1
  fi
  grep -q "FPS em" "$log"         && ok "visão: $(grep -o 'visão: [0-9.]* FPS' "$log" | tail -1 | cut -d' ' -f2-)" || falha "a visão ainda não mostrou o FPS"
  grep -q "MQTT conectado" "$log" && ok "MQTT conectado ao servidor"                                            || falha "o MQTT ainda não conectou"
  grep -q "ESP32 validado" "$log" && ok "ESP32 mandando dados"                                                   || falha "o ESP32 ainda não validou"
  grep -q "primeira posição" "$log" && ok "GPS com posição" || aviso "GPS ainda sem posição (pode levar minutos)"
  esp32_obd "$log"
}

# O firmware e o OBD, pelo que o leitor do ESP32 registrou no log.
esp32_obd() {
  local log=$1 firmware obd pids
  firmware=$(grep -o 'ESP32 ligou: firmware [^,]*' "$log" | tail -1 | awk '{print $4}')
  obd=$(grep -o 'ESP32 obd: .*' "$log" | tail -1 | sed 's/.*→ //; s/ESP32 obd: //')
  pids=$(grep -o 'ESP32: PIDs suportados .*' "$log" | tail -1 | sed 's/ESP32: PIDs suportados //')
  [ -n "$firmware" ] && echo "  firmware do ESP32: $firmware"
  case "$obd" in
    LENDO)        ok "OBD lendo a central (PIDs: $pids)";;
    DESCOBRINDO)  ok "OBD descobrindo os PIDs da central";;
    ESCUTANDO)    aviso "OBD escutando, sem tráfego no CAN: o OBD não está ligado, ou o motor (a ignição) está desligado";;
    SEM_RESPOSTA) aviso "OBD: há tráfego no CAN, mas a central não responde (tenta de novo a cada 15 s)";;
    FALHA)        falha "OBD: o MCP2515 não respondeu. ~/vguard/carro.sh parar, tire e ponha a USB do ESP32 e suba de novo";;
    "")           echo "  OBD: ainda sem estado no log";;
    *)            echo "  OBD: $obd";;
  esac
}

# ---------------------------------------------------------------- comandos
verificar() {
  echo "V-GUARD: conferindo a Pi para o carro ($(date '+%d/%m %H:%M')), sem subir nada"
  escolher_camera
  local erro=0
  aparelhos || erro=1
  rede so-conferir || erro=1
  perfil so-conferir || erro=1
  titulo "Resultado"
  if [ $erro = 0 ]; then ok "tudo pronto: ${DIA:+DIA=1 }${REDE:+REDE=$REDE }~/vguard/carro.sh"; else falha "corrija o que falhou acima"; fi
  return $erro
}

status() {
  titulo "Status"
  if vivo "$PID_PRINCIPAL"; then ok "principal rodando (pid $(cat "$PID_PRINCIPAL"))"; else falha "principal parado"; fi
  if ss -ltn | grep -q "127.0.0.1:18883 "; then ok "túnel no ar"; else falha "túnel fora"; fi
  caminho
  local log; log=$(log_atual)
  [ -n "$log" ] || return 0
  esp32_obd "$log"
  echo "  log: $log"
  echo "  eventos enviados ao servidor: $(grep -c 'events.sender: evento .* enviado' "$log")"
  echo "  últimas linhas:"
  grep -vE "$FILTRO" "$log" | grep -vE "INFO pi: Pi: " | tail -8 | sed 's/^/    /'
  echo "  $(grep 'INFO pi: Pi: ' "$log" | tail -1 | sed 's/.*Pi: /Pi: /')"
}

parar() {
  titulo "Parando"
  if vivo "$PID_PRINCIPAL"; then
    kill -TERM "$(cat "$PID_PRINCIPAL")"     # o principal encerra a visão e grava o banco
    local i; for i in $(seq 1 20); do vivo "$PID_PRINCIPAL" || break; sleep 1; done
    vivo "$PID_PRINCIPAL" && pkill -KILL -s "$(cat "$PID_PRINCIPAL")"
    ok "principal encerrado"
  else
    echo "  o principal não estava rodando"
  fi
  if vivo "$PID_TUNEL"; then
    pkill -TERM -s "$(cat "$PID_TUNEL")" 2>/dev/null
    ok "túnel encerrado"
  fi
  rm -f "$PID_PRINCIPAL" "$PID_TUNEL"
  echo "  Antes de tirar a chave do carro: sudo poweroff (e esperar o LED verde da Pi parar)."
}

case "${1:-}" in
  "")
    escolher_camera
    echo "V-GUARD: preparando a Pi para o carro ($(date '+%d/%m %H:%M'); $MODO; rede: $REDE_NOME; OBD a $OBD_HZ pedidos/s)"
    if vivo "$PID_PRINCIPAL"; then
      echo "O principal já está rodando. Para recomeçar: ~/vguard/carro.sh parar  e depois  ~/vguard/carro.sh"
      status; exit 0
    fi
    aparelhos || { echo; echo "Corrija o que falhou e rode ~/vguard/carro.sh de novo."; exit 1; }
    perfil || exit 1
    rede || exit 1
    tunel || exit 1
    subir || exit 1
    titulo "Pronto"
    echo "  O V-GUARD está rodando e mandando ao servidor pelo $REDE_NOME."
    echo "  ~/vguard/carro.sh status   o OBD, o ESP32 e por onde os dados saem"
    echo "  ~/vguard/carro.sh log      acompanha os eventos (Ctrl+C só para de mostrar)"
    echo "  ~/vguard/carro.sh parar    encerra; antes de tirar a chave, depois disso: sudo poweroff"
    echo "  Se a câmera sair do lugar: parar, ${DIA:+DIA=1 }~/vguard/carro.sh calibrar (na tela) e subir de novo"
    ;;
  verificar) verificar;;
  calibrar)  escolher_camera; calibrar;;
  status)    status;;
  log)       l=$(log_atual); [ -n "$l" ] || { echo "sem log ainda"; exit 1; }
             echo "(Ctrl+C para de mostrar; o principal continua)"; tail -n 30 -f "$l" | grep --line-buffered -vE "$FILTRO|INFO pi: Pi: ";;
  parar)     parar;;
  *)         sed -n '2,/^set -u/p' "$0" | sed '$d'; exit 1;;
esac
