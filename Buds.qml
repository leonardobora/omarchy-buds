import QtQuick
import Quickshell
import Quickshell.Io
import qs.Commons
import qs.Ui

// Redmi Buds 6 Pro na barra do Omarchy.
//
// Barra: só o ícone (bateria é detalhe de painel, não de canto de tela).
// Painel: bateria L/R/case + cancelamento de ruído + preset de EQ, tudo em
// botões quadrados que se comportam como toggle.
//
// Estado e comandos passam pelo bridge.py (mesma pasta): ele abre o canal RFCOMM
// FD2D do fone, faz o handshake SAFER+ e FECHA em seguida — uma sessão por
// leitura, para não segurar o canal que o app do celular também usa.
//
// Clique esquerdo: painel. Clique direito: relê agora.
Panel {
  id: root
  moduleName: "io.github.leonardobora.buds"
  ipcTarget: "io.github.leonardobora.buds"

  readonly property int intervalMs: Math.max(5000, Math.min(120000, Number(setting("intervalMs", 20000)) || 20000))

  // ------------------------------------------------------------------ estado
  property bool connected: false
  property string devName: ""
  // 'left'/'right' são FINAL no Item do Quickshell: nomes próprios evitam o override
  property int leftPct: -1
  property int rightPct: -1
  property int casePct: -1
  property var charging: []
  property int noise: -1
  property int eq: -1
  property string lastError: ""
  property bool everLoaded: false
  property double lastRead: 0
  // rascunho local enquanto o write está em voo, para o botão responder na hora
  property int noiseDraft: -1
  property int eqDraft: -1

  readonly property string scriptPath: Qt.resolvedUrl("bridge.py").toString().replace("file://", "")
  readonly property string glyph: "\udb86\udc4f" // nf-md-earbuds (U+F184F)
  readonly property color fg: bar ? bar.barForeground : Color.foreground
  readonly property color dim: Qt.darker(fg, 1.6)

  readonly property var noiseNames: ["desligado", "cancelamento", "transparência"]
  readonly property var eqPresets: [
    { v: 0, n: "balanced" },
    { v: 1, n: "vocal" },
    { v: 5, n: "bass" },
    { v: 6, n: "treble" },
    { v: 7, n: "volume" }
  ]

  function pct(v) {
    return (v === undefined || v === null || v < 0) ? "—" : v + "%"
  }

  readonly property string labelText: glyph

  // sem fone conectado o widget não ocupa espaço nenhum na barra
  readonly property bool shown: everLoaded && connected
  implicitWidth: shown ? button.implicitWidth : 0
  implicitHeight: shown ? button.implicitHeight : 0

  // Prova de vida da UI no journal (é como sei que o shell carregou ESTA versão).
  Component.onCompleted: console.log("omarchy-buds: UI carregada")

  // abrir o painel é motivo para reler na hora (a barra já tem o poll de 20s)
  onOpenedChanged: if (opened) root.refresh(true)

  // ------------------------------------------------------------ barra (botão)
  WidgetButton {
    id: button
    visible: root.shown
    anchors.fill: parent
    bar: root.bar
    text: root.labelText
    fontSize: Style.font.caption
    horizontalMargin: 6
    foreground: root.connected ? root.fg : root.dim
    onPressed: function(mouse) {
      if (mouse === Qt.RightButton) root.refresh()
      else root.toggle()
    }
  }

  // ------------------------------------------------------------------ bridge
  // Leitura barata (só bateria) no poll; completa quando o painel abre, para o
  // firmware não gastar 2 s por config id a cada ciclo.
  function refresh(full) {
    if (getProc.running) return
    getProc.command = ["/usr/bin/python3", scriptPath, "--once"].concat(full ? ["--full"] : [])
    getProc.running = true
  }

  function parseState(text) {
    var line = String(text || "").trim().split("\n").pop()
    var data
    try {
      data = JSON.parse(line)
    } catch (e) {
      lastError = "resposta ilegível do bridge"
      return
    }
    if (!data) return
    // "canal ocupado" é só a outra sessão do próprio widget: não é erro de UI
    if (data.error && String(data.error).indexOf("ocupado") === -1) lastError = String(data.error)
    else lastError = ""
    connected = data.connected === true
    if (data.name) devName = String(data.name)
    if (data.left !== undefined) leftPct = Number(data.left)
    if (data.right !== undefined) rightPct = Number(data.right)
    if (data.case !== undefined) casePct = Number(data["case"])
    lastRead = Date.now()
    charging = data.charging || []
    if (data.noise !== undefined) { noise = Number(data.noise); noiseDraft = -1 }
    if (data.eq !== undefined) { eq = Number(data.eq); eqDraft = -1 }
    everLoaded = true
  }

  function parseAck(text) {
    var line = String(text || "").trim().split("\n").pop()
    try {
      var data = JSON.parse(line)
      if (data && data.ok === false) lastError = data.error ? String(data.error) : "write falhou"
    } catch (e) { /* o refresh seguinte mostra o estado real */ }
  }

  function send(args) {
    setProc.command = ["/usr/bin/python3", scriptPath].concat(args)
    if (!setProc.running) setProc.running = true
  }

  function setNoise(mode) {
    noiseDraft = mode
    send(["--set-noise", String(mode)])
  }

  function setEq(preset) {
    eqDraft = preset
    send(["--set-eq", String(preset)])
  }

  readonly property int activeNoise: noiseDraft >= 0 ? noiseDraft : noise
  readonly property int activeEq: eqDraft >= 0 ? eqDraft : eq

  // Sondagem barata (só o estado do BlueZ): decide se o widget aparece, sem
  // abrir o canal RFCOMM a cada 3s. A leitura cara só acontece quando conectado.
  function parseStatus(text) {
    var line = String(text || "").trim().split("\n").pop()
    var data
    try {
      data = JSON.parse(line)
    } catch (e) {
      return
    }
    if (!data) return
    var was = connected
    connected = data.connected === true
    everLoaded = true
    if (data.name) devName = String(data.name)
    if (!connected) {
      leftPct = -1
      rightPct = -1
      casePct = -1
      charging = []
      noise = -1
      eq = -1
      return
    }
    if (!was || (Date.now() - lastRead) > 12000) root.refresh()
  }

  Process {
    id: statusProc
    command: ["/usr/bin/python3", root.scriptPath, "--status"]
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: root.parseStatus(text)
    }
  }

  Timer {
    interval: 3000
    running: true
    repeat: true
    triggeredOnStart: true
    onTriggered: if (!statusProc.running) statusProc.running = true
  }

  Process {
    id: getProc
    command: ["/usr/bin/python3", root.scriptPath, "--once"]
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: root.parseState(text)
    }
  }

  Process {
    id: setProc
    command: ["/usr/bin/python3", root.scriptPath, "--once"]
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: root.parseAck(text)
    }
    onExited: root.refresh(true)
  }

  Timer {
    interval: root.intervalMs
    running: true
    repeat: true
    triggeredOnStart: true
    onTriggered: root.refresh()
  }

  // ------------------------------------------------------------------ painel
  KeyboardPanel {
    id: panel
    anchorItem: button
    owner: root
    bar: root.bar
    open: root.opened
    focusTarget: keyCatcher
    contentWidth: panel.fittedContentWidth(Style.space(300))
    contentHeight: panel.fittedContentHeight(column.implicitHeight, Style.space(420))

    PanelKeyCatcher {
      id: keyCatcher
      anchors.fill: parent
      onCloseRequested: root.close()
    }

    Column {
      id: column
      anchors.fill: parent
      spacing: Style.space(12)

      // ---- bateria (só aqui dentro, nunca na barra)
      Row {
        spacing: Style.space(14)

        Repeater {
          model: [
            { n: "L", v: root.leftPct, key: "left" },
            { n: "R", v: root.rightPct, key: "right" },
            { n: "case", v: root.casePct, key: "case" }
          ]

          Row {
            required property var modelData
            spacing: Style.space(5)
            visible: !(modelData.key === "case" && modelData.v < 0)

            Text {
              text: modelData.n
              color: root.dim
              font.family: Style.font.family
              font.pixelSize: Style.font.caption
              anchors.verticalCenter: parent.verticalCenter
            }

            Text {
              text: root.pct(modelData.v) + (root.charging.indexOf(modelData.key) >= 0 ? "⚡" : "")
              color: root.fg
              font.family: Style.font.family
              font.pixelSize: Style.font.bodySmall
              font.bold: true
              anchors.verticalCenter: parent.verticalCenter
            }
          }
        }
      }

      Text {
        visible: root.lastError !== ""
        width: parent.width
        text: root.lastError
        color: root.bar.urgent
        font.family: Style.font.family
        font.pixelSize: Style.font.caption
        wrapMode: Text.WordWrap
      }

      // ---- cancelamento de ruído
      Text {
        text: "ruído"
        color: root.dim
        font.family: Style.font.family
        font.pixelSize: Style.font.caption
      }

      Row {
        spacing: Style.space(6)

        Repeater {
          model: [0, 1, 2]

          Rectangle {
            required property int modelData
            readonly property bool ativo: root.activeNoise === modelData
            width: noiseLabel.implicitWidth + Style.space(18)
            height: Style.space(24)
            radius: Style.cornerRadius
            color: ativo ? Qt.rgba(root.fg.r, root.fg.g, root.fg.b, 0.16) : "transparent"
            border.width: 1
            border.color: ativo ? root.fg : root.dim
            opacity: root.connected ? 1.0 : 0.4

            Text {
              id: noiseLabel
              anchors.centerIn: parent
              text: root.noiseNames[modelData]
              color: root.fg
              font.family: Style.font.family
              font.pixelSize: Style.font.caption
              font.bold: parent.ativo
            }

            MouseArea {
              anchors.fill: parent
              enabled: root.connected
              cursorShape: Qt.PointingHandCursor
              onClicked: root.setNoise(modelData)
            }
          }
        }
      }

      // ---- equalização
      Text {
        text: "equalização"
        color: root.dim
        font.family: Style.font.family
        font.pixelSize: Style.font.caption
      }

      Row {
        spacing: Style.space(6)

        Repeater {
          model: root.eqPresets

          Rectangle {
            required property var modelData
            readonly property bool ativo: root.activeEq === modelData.v
            width: eqLabel.implicitWidth + Style.space(18)
            height: Style.space(24)
            radius: Style.cornerRadius
            color: ativo ? Qt.rgba(root.fg.r, root.fg.g, root.fg.b, 0.16) : "transparent"
            border.width: 1
            border.color: ativo ? root.fg : root.dim
            opacity: root.connected ? 1.0 : 0.4

            Text {
              id: eqLabel
              anchors.centerIn: parent
              text: modelData.n
              color: root.fg
              font.family: Style.font.family
              font.pixelSize: Style.font.caption
              font.bold: parent.ativo
            }

            MouseArea {
              anchors.fill: parent
              enabled: root.connected
              cursorShape: Qt.PointingHandCursor
              onClicked: root.setEq(modelData.v)
            }
          }
        }
      }
    }
  }
}
