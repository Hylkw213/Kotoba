import QtQuick
import Quickshell
import Quickshell.Io
import Quickshell.Wayland
import qs.Commons
import qs.Ui

// Kotoba's "screen overlay": a "Live Captions"-style glass panel at the top of
// the screen (previous sentence dimmed above, current sentence below with the
// spoken word highlighted), showing the sentence the Kotoba desktop app is reading right now, drawn over
// other apps (games included) while the Kotoba window is hidden.
//
// The app (apps/desktop/src/overlay.js) writes
//   $XDG_RUNTIME_DIR/kotoba/now-reading.json
//   { "visible": bool, "text": str, "title": str, "prev": str,
//     "wordStart": int, "wordEnd": int, "updated": <ms epoch> }
// in place whenever the sentence or word changes, and this service just
// watches it.
// `omarchy-shell kotoba-overlay toggle|show|hide` is a separate user-level
// mute that works regardless of the app's own setting.
Item {
  id: root

  // Host injection (unused, but harmless to accept).
  property var shell: null

  readonly property string stateFile: Quickshell.env("XDG_RUNTIME_DIR") + "/kotoba/now-reading.json"

  // A visible state older than this means the app most likely died without
  // writing visible:false. Generous because it is only refreshed per word
  // and a long sentence at a slow speed can take a while.
  readonly property int staleMs: 90000

  // Last good state from the file (an unparseable read keeps the previous one).
  property bool fileVisible: false
  property string text: ""
  property string title: ""
  // Previous sentence, and the spoken word's [start, end) within `text`
  // (-1/-1 = unknown -> no highlight).
  property string prev: ""
  property int wordStart: -1
  property int wordEnd: -1
  property real updated: 0
  // Ticks every 2s: drives the staleness check and the file re-check.
  property real now: Date.now()
  // User mute, toggled over IPC.
  property bool muted: false

  readonly property bool fresh: updated > 0 && (now - updated) <= staleMs
  readonly property bool shown: !muted && fileVisible && text !== "" && fresh

  function applyContent(raw) {
    // Empty or half-written (the app truncates + writes in place) -> keep state.
    if (!raw || raw.trim() === "") return
    try {
      var s = JSON.parse(raw)
      if (typeof s !== "object" || s === null) return
      fileVisible = s.visible === true
      text = typeof s.text === "string" ? s.text : ""
      title = typeof s.title === "string" ? s.title : ""
      prev = typeof s.prev === "string" ? s.prev : ""
      wordStart = Number.isInteger(s.wordStart) ? s.wordStart : -1
      wordEnd = Number.isInteger(s.wordEnd) ? s.wordEnd : -1
      updated = typeof s.updated === "number" ? s.updated : 0
    } catch (e) {}
  }

  FileView {
    id: stateView
    path: root.stateFile
    watchChanges: true
    // The file is normally absent (app closed / setting off); don't log a
    // warning on every 2 s re-check.
    printErrors: false
    onFileChanged: reload()
    onLoaded: root.applyContent(stateView.text())
    // File not created yet (app not started / setting never enabled): stay
    // hidden; the timer below keeps retrying.
    onLoadFailed: function(error) {}
  }

  // Safety net: a watch on a path that does not exist yet can't fire, and a
  // missed inotify event would leave a stale sentence up, so re-read cheaply.
  Timer {
    interval: 2000
    running: true
    repeat: true
    onTriggered: {
      root.now = Date.now()
      stateView.reload()
    }
  }

  IpcHandler {
    target: "kotoba-overlay"
    function toggle(): string { root.muted = !root.muted; return root.muted ? "hidden" : "shown" }
    function show(): string { root.muted = false; return "shown" }
    function hide(): string { root.muted = true; return "hidden" }
    function state(): string { return root.muted ? "hidden" : "shown" }
  }

  // Escape for Text.StyledText.
  function esc(s) {
    return s.replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;").replace(/\s+/g, " ")
  }

  // Current sentence as styled text: spoken words normal, the current word in
  // the accent colour, upcoming words dimmer. Offsets index the raw string,
  // so slice first and escape each piece separately.
  function styled(t, ws, we) {
    function piece(x) { return esc(x) }
    if (ws < 0 || we <= ws || we > t.length) return piece(t)
    var done = "#e6ffffff", next = "#b3ffffff"
    return "<font color=\"" + done + "\">" + piece(t.slice(0, ws)) + "</font>"
      + "<font color=\"" + Color.accent + "\">" + piece(t.slice(ws, we)) + "</font>"
      + "<font color=\"" + next + "\">" + piece(t.slice(we)) + "</font>"
  }

  PanelWindow {
    id: panel
    visible: root.shown || card.opacity > 0.01
    anchors { top: true; left: true; right: true }
    implicitHeight: card.y + card.height + Style.space(8)
    color: "transparent"
    WlrLayershell.namespace: "kotoba-overlay"
    WlrLayershell.layer: WlrLayer.Overlay
    WlrLayershell.keyboardFocus: WlrKeyboardFocus.None
    exclusionMode: ExclusionMode.Ignore
    // Visual-only: an empty input region lets every click fall through.
    mask: Region {}

    readonly property int padX: 20
    readonly property int padY: 14

    Rectangle {
      id: card
      // An Overlay-layer surface with exclusionMode Ignore starts at the very
      // top of the screen, over the bar, so clear the bar plus the shell's gap.
      y: Style.bar.sizeHorizontal + Style.gapsOut * 2 + Style.space(6)
      anchors.horizontalCenter: parent.horizontalCenter
      // Fixed width so it does not resize on every sentence.
      width: Math.min(Math.round(panel.width * 0.6), 900)
      height: content.height + 2 * panel.padY
      radius: 14
      color: Qt.rgba(0, 0, 0, 0.72)
      border.width: 1
      border.color: Qt.rgba(1, 1, 1, 0.06)
      opacity: root.shown ? 1 : 0
      Behavior on opacity { NumberAnimation { duration: 200; easing.type: Easing.OutCubic } }

      Column {
        id: content
        x: panel.padX
        y: panel.padY
        width: card.width - 2 * panel.padX
        spacing: 6

        Text {
          id: prevLine
          width: parent.width
          visible: text !== ""
          text: root.prev
          textFormat: Text.PlainText
          color: Qt.rgba(1, 1, 1, 0.45)
          font.family: "sans-serif"
          font.pixelSize: 16
          maximumLineCount: 1
          wrapMode: Text.NoWrap
          elide: Text.ElideLeft
          horizontalAlignment: Text.AlignLeft
        }

        Text {
          id: body
          width: parent.width
          text: root.styled(root.text, root.wordStart, root.wordEnd)
          textFormat: Text.StyledText
          color: Qt.rgba(1, 1, 1, 0.9)
          font.family: "sans-serif"
          font.pixelSize: 20
          wrapMode: Text.WordWrap
          maximumLineCount: 3
          elide: Text.ElideRight
          horizontalAlignment: Text.AlignLeft

          transform: Translate { id: slide; y: 0 }

          // Short fade + slide on each new sentence (not on word changes).
          Connections {
            target: root
            function onTextChanged() { if (root.shown) enter.restart() }
          }
          ParallelAnimation {
            id: enter
            NumberAnimation { target: body; property: "opacity"; from: 0; to: 1; duration: 180; easing.type: Easing.OutCubic }
            NumberAnimation { target: slide; property: "y"; from: 8; to: 0; duration: 180; easing.type: Easing.OutCubic }
          }
        }
      }
    }
  }
}
