# Codex Bridge en AWS Ubuntu 24.04

El bridge está deshabilitado por defecto. Recibe solicitudes por un socket Unix y devuelve el objeto JSON final de una ejecución de Codex. Se conserva la selección global de motor en Integraciones. Para los trabajos de Codex, el CLI necesita alcanzar el servicio de OpenAI. Su sandbox read-only se comprueba por separado y la ejecución no acepta herramientas de shell ni la búsqueda web.

## Instalación manual

Ejecutar estos comandos como administrador de AWS desde un checkout de confianza. Si el checkout usa otra ruta, sustituir solamente el argumento de cd.

    cd /opt/dpia-agents
    git fetch origin fix/codex-bridge-deployment
    git switch fix/codex-bridge-deployment
    git pull --ff-only origin fix/codex-bridge-deployment
    sudo apt-get install --no-install-recommends bubblewrap ca-certificates curl xz-utils
    sudo bash deployment/install-codex-bridge.sh
    sudo systemctl restart dpia-codex-bridge.service
    sudo journalctl -u dpia-codex-bridge.service -n 30 --no-pager
    sudo stat -c '%A %U:%G %n' /run/dpia-codex /run/dpia-codex/bridge.sock

El instalador valida el checkout y aprovisiona Node.js 24.22.3 con SHA-256 fijado para Linux x64 y ARM64, y Codex CLI 0.172.0. El runtime y el espacio de trabajo están en /opt/dpia-codex, protegidos contra escritura del usuario de servicio. El HOME dedicado está en /var/lib/dpia-codex. El usuario dpia-codex tiene su propio grupo y carece de shell, grupos suplementarios y permisos sudo. El instalador conserva la autenticación que ya exista en el HOME dedicado y deja el servicio sin iniciar.

El journal debe mostrar enabled=False, isolation_verified=True y model_verified=True antes de la activación. El directorio debe ser 0750 y el socket 0660, ambos dpia-codex:dpia-codex. Un reinicio mediante systemctl restart conserva el directorio montado y recrea el socket. Después de un stop seguido de start o de un reinicio de la instancia, comprobar el montaje y recrear los contenedores autorizados si el inode del directorio cambió. Instalar el bridge después de iniciar esos contenedores también requiere recrearlos mediante el despliegue normal.

## Aislamiento en Ubuntu 24.04

La comprobación usa el binario instalado de Codex y su subcomando sandbox. Verifica que se creó un espacio de nombres de usuario y que un proceso del sandbox no puede escribir un archivo que sí era escribible para el servicio ni alcanzar un listener de loopback del host. El CLI además valida modelos visibles en su catálogo local. El archivo de servicio habilita ProtectHome y un sistema de archivos protegido. El proceso CLI recibe únicamente el entorno del usuario dedicado.

Si aparece isolation_verified=False:

    sudo aa-status
    sudo journalctl -k --since "10 minutes ago" --grep 'apparmor="DENIED"' --no-pager
    sudo apt-cache policy apparmor bubblewrap

Separar primero un rechazo de AppArmor de un problema del kernel, del empaquetado de bubblewrap o de otras restricciones de la unidad. En Noble existen revisiones con un perfil de bubblewrap. Confirmar la versión efectiva y los eventos de auditoría. Para un rechazo de user namespaces confirmado, la opción a evaluar es un perfil **nombrado** aplicado únicamente a esta unidad. Se basa en la excepción userns documentada por Ubuntu. El flag unconfined de esta plantilla significa que este perfil solo agrega la excepción de namespace, y que el hardening de systemd y la comprobación de Codex siguen siendo obligatorios. Preferir un perfil AppArmor plenamente confinado si el host ya cuenta con una política de servicio probada.

Si el administrador confirma esa opción para su host, preparar y validar el perfil mientras el bridge sigue deshabilitado:

    sudo tee /etc/apparmor.d/dpia-codex-userns >/dev/null <<'APPARMOR'
    abi <abi/4.0>,
    include <tunables/global>
    profile dpia-codex-userns flags=(unconfined) {
      userns,
    }
    APPARMOR
    sudo apparmor_parser -r /etc/apparmor.d/dpia-codex-userns
    sudo install -d -m 0755 /etc/systemd/system/dpia-codex-bridge.service.d
    printf '[Service]\nAppArmorProfile=dpia-codex-userns\n' \
      | sudo tee /etc/systemd/system/dpia-codex-bridge.service.d/10-apparmor.conf >/dev/null
    sudo systemctl daemon-reload
    sudo systemctl restart dpia-codex-bridge.service
    sudo journalctl -u dpia-codex-bridge.service -n 30 --no-pager

La aplicación a esta unidad evita una excepción global para Python o bubblewrap. Aun así, una transición a otro perfil de bubblewrap o una restricción del kernel puede impedir el arranque. Si la comprobación no pasa, mantener DPIA_CODEX_ENABLED=false. Esta propuesta de perfil no fue verificada en AWS. Referencias: [Notas de Ubuntu 24.04](https://documentation.ubuntu.com/release-notes/24.04/), [actualizaciones de Noble](https://documentation.ubuntu.com/release-notes/24.04/1/) y [sandbox Linux de Codex](https://github.com/openai/codex/tree/main/codex-rs/linux-sandbox).

## Autenticación dedicada y activación

Abrir una sesión de Codex para el usuario de servicio. La segunda orden comprueba esa misma sesión:

    sudo runuser -u dpia-codex -- env -i HOME=/var/lib/dpia-codex \
      CODEX_HOME=/var/lib/dpia-codex/.codex PATH=/opt/dpia-codex/runtime/bin:/usr/bin:/bin \
      /opt/dpia-codex/runtime/bin/codex login --device-auth
    sudo runuser -u dpia-codex -- env -i HOME=/var/lib/dpia-codex \
      CODEX_HOME=/var/lib/dpia-codex/.codex PATH=/opt/dpia-codex/runtime/bin:/usr/bin:/bin \
      /opt/dpia-codex/runtime/bin/codex login status

Solo con aislamiento comprobado y autenticación dedicada, habilitar explícitamente y reiniciar el servicio:

    sudo install -d -m 0755 /etc/systemd/system/dpia-codex-bridge.service.d
    printf '[Service]\nEnvironment="DPIA_CODEX_ENABLED=true"\n' \
      | sudo tee /etc/systemd/system/dpia-codex-bridge.service.d/20-enable.conf >/dev/null
    sudo systemctl daemon-reload
    sudo systemctl enable dpia-codex-bridge.service
    sudo systemctl restart dpia-codex-bridge.service
    sudo journalctl -u dpia-codex-bridge.service -n 30 --no-pager

Configurar DPIA_CODEX_ENABLED=true en el archivo de entorno que ya usa DPIA Agents antes de recrear sus contenedores mediante el flujo AWS existente. El bridge acepta modelos visibles del catálogo compilado del CLI. La sesión de ChatGPT todavía debe tener acceso al modelo elegido en Integraciones. El despliegue monta el directorio de solo lectura y añade el GID de socket únicamente en web, dispatcher y el worker scraper que también ejecuta análisis. La ausencia del socket deja los contenedores utilizables sin Codex.

Comprobar una conexión como el usuario efectivo de cada contenedor autorizado. Estas órdenes no envían un prompt:

    for name in ms202612agents ms202612agents-dispatcher ms202612agents-worker-scraper; do
      docker exec "$name" python -c 'import socket; s=socket.socket(socket.AF_UNIX); s.settimeout(2); s.connect("/run/dpia-codex/bridge.sock"); s.close()'
    done

En Integraciones, ejecutar la comprobación de Codex antes de seleccionarlo como motor global. Verificar primero el funcionamiento con una consulta de prueba sin datos sensibles. Para volver a deshabilitar la ejecución:

    sudo rm -f /etc/systemd/system/dpia-codex-bridge.service.d/20-enable.conf
    sudo systemctl daemon-reload
    sudo systemctl restart dpia-codex-bridge.service

## Contrato y límites

El cliente y el bridge conservan los frames JSON con longitud de cuatro bytes little-endian. El CLI recibe el prompt por stdin, el modelo por --model y emite eventos JSONL. El bridge extrae el último agent_message de un turno completado y lo valida como objeto JSON. Los límites se aplican a la entrada, la salida capturada, la respuesta del socket y la concurrencia. El journal registra códigos y resultados de arranque, sin copiar stdout, stderr ni los textos de entrada o salida. Véase la [referencia de Codex no interactivo](https://developers.openai.com/codex/noninteractive).
