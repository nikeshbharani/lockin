import QtQuick
import Quickshell.Io
import qs.Commons
import qs.Commons as Commons
import qs.Ui

// LockIN on the Omarchy bar: done out of planned for today, and a card with today's tasks to tick. Its data comes
// from `lockin bar` (JSON); a tick runs `lockin done --id`. Installed by LockIN's install.sh, which puts the path
// of the `lockin` command in place of @LOCKIN@.
BarWidget {
  id: root
  moduleName: "lockin.today"
  implicitWidth: button.implicitWidth
  implicitHeight: button.implicitHeight

  readonly property string lockin: "@LOCKIN@"
  readonly property int maxRows: 12

  property int done: 0
  property int planned: 0
  property var tasks: []
  property bool readable: true
  property bool popupOpen: false

  function close() { popupOpen = false }

  // A title is the user's own text: never markup. (The rows show plain text; the tooltip may not.)
  function plain(text) {
    return String(text).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
  }

  function refresh() {
    if (!readProc.running) readProc.running = true
  }

  function update(text) {
    try {
      var data = JSON.parse(text)
      var list = Array.isArray(data.tasks) ? data.tasks : []
      root.tasks = list.filter(function(t) { return t && typeof t.id === "string" && /^[A-Za-z0-9_-]{1,64}$/.test(t.id) })
                       .map(function(t) { return { id: t.id, title: String(t.title || "").slice(0, 200), done: t.done === true,
                                                   time: typeof t.time === "string" ? t.time.slice(0, 5) : "" } })
      root.done = Number(data.done) || 0
      root.planned = Number(data.planned) || 0
      root.readable = true
    } catch (e) {
      root.readable = false
    }
  }

  function toggle(id) {
    if (tickProc.running) return
    tickProc.command = [root.lockin, "done", "--id", id]
    tickProc.running = true
  }

  function openLockin() {
    root.popupOpen = false
    openProc.running = true
  }

  readonly property var nextTask: {
    for (var i = 0; i < tasks.length; i++) if (!tasks[i].done) return tasks[i]
    return null
  }

  Translations { id: strings; directory: Qt.resolvedUrl("i18n") }

  Process {
    id: readProc
    command: [root.lockin, "bar"]
    stdout: StdioCollector {
      waitForEnd: true
      onStreamFinished: root.update(text)
    }
    onExited: function(exitCode) { if (exitCode !== 0) root.readable = false }
  }

  Process {
    id: tickProc
    onExited: root.refresh()
  }

  Process {
    id: openProc
    command: ["omarchy-launch-or-focus-tui", root.lockin]
  }

  // Once a minute: ticks made in LockIN itself, or a new day, show up without a click
  Timer {
    interval: 60000
    running: true
    repeat: true
    triggeredOnStart: true
    onTriggered: root.refresh()
  }

  onPopupOpenChanged: if (popupOpen) refresh()

  WidgetButton {
    id: button
    anchors.fill: parent
    bar: root.bar
    text: !root.readable ? "\u{F0756}"
        : root.planned === 0 ? "\u{F0756}"
        : root.done >= root.planned ? "\u{F012D}"
        : "\u{F0756} " + Commons.I18n.formatNumber(root.done) + "/" + Commons.I18n.formatNumber(root.planned)
    tooltipText: !root.readable ? strings.t("unavailable")
        : root.nextTask ? strings.t("next").arg(root.plain(root.nextTask.title))
        : root.planned > 0 ? strings.t("allDone") : strings.t("nothing")
    onPressed: function(mouseButton) {
      if (mouseButton === Qt.RightButton) root.openLockin()
      else root.popupOpen = !root.popupOpen
    }
  }

  PopupCard {
    id: popup
    anchorItem: root
    bar: root.bar
    owner: root
    open: root.popupOpen
    contentWidth: popup.fittedContentWidth(Style.space(320))
    contentHeight: popup.fittedContentHeight(column.implicitHeight)

    Column {
      id: column
      width: parent.width
      spacing: Style.space(4)

      Text {
        textFormat: Text.PlainText
        text: strings.t("title") + (root.planned > 0 ? "  ·  " + Commons.I18n.formatNumber(root.done) + "/" + Commons.I18n.formatNumber(root.planned) : "")
        color: Commons.Color.popups.text
        font.family: Style.font.family
        font.pixelSize: Style.font.subtitle
        font.bold: true
      }

      Text {
        visible: root.tasks.length === 0
        textFormat: Text.PlainText
        text: root.readable ? strings.t("nothing") : strings.t("unavailable")
        color: Commons.Color.popups.text
        opacity: 0.7
        font.family: Style.font.family
        font.pixelSize: Style.font.body
      }

      Repeater {
        model: root.tasks.slice(0, root.maxRows)
        PopupMenuRow {
          required property var modelData
          text: (modelData.time ? modelData.time + "  " : "") + modelData.title
          checked: modelData.done
          opacity: modelData.done ? 0.6 : 1
          onTriggered: root.toggle(modelData.id)
        }
      }

      Text {
        visible: root.tasks.length > root.maxRows
        textFormat: Text.PlainText
        text: strings.tn("more", root.tasks.length - root.maxRows).arg(Commons.I18n.formatNumber(root.tasks.length - root.maxRows))
        color: Commons.Color.popups.text
        opacity: 0.7
        font.family: Style.font.family
        font.pixelSize: Style.font.body
      }

      PopupMenuRow {
        text: strings.t("open")
        onTriggered: root.openLockin()
      }
    }
  }
}
