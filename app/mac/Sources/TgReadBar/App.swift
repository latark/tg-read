import AppKit
import SwiftUI
import TgReadKit

@main
enum Entry {
    @MainActor static func main() {
        #if DEBUG
            if let dir = Snapshots.requested { return Snapshots.run(dir) }
        #endif
        TgReadApp.main()
    }
}

struct TgReadApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) private var delegate
    private let model = AppModel.shared

    var body: some Scene {
        MenuBarExtra {
            MenuContent(model: model)
        } label: {
            MenuIcon(model: model)
        }
        .menuBarExtraStyle(.menu)

        Window("TG-Read", id: "main") { MainWindow(model: model) }
            .defaultSize(width: 560, height: 640)
            .windowResizability(.contentMinSize)
    }
}

struct MenuIcon: View {
    let model: AppModel
    @Environment(\.openWindow) private var openWindow

    var body: some View {
        Image(systemName: model.menuSymbol)
            .accessibilityLabel("TG-Read: \(model.summary)")
            .task {
                AppDelegate.openMain = { openWindow(id: "main") }
                model.start()
            }
    }
}

struct MenuContent: View {
    let model: AppModel

    var body: some View {
        Text(Words.title(model.snapshot.health))
        ForEach(model.activity.now) { r in
            Text(Words.doing(r) + (r.by.isEmpty ? "" : " · \(r.by)"))
        }
        Divider()
        if case .stopped = model.snapshot.health {
            Button("Запустить службу") { model.startService() }.disabled(model.starting)
        }
        Button("Открыть TG-Read") { AppDelegate.show() }
        Divider()
        Button("Выйти") { NSApp.terminate(nil) }.keyboardShortcut("q")
    }
}

final class AppDelegate: NSObject, NSApplicationDelegate {
    @MainActor static var openMain: (() -> Void)?

    @MainActor static func show() {
        openMain?()
        NSApp.activate()
    }

    /// Открыли ещё раз из Finder или Spotlight: если значок скрыт вырезом экрана, другого пути к окну нет.
    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows: Bool) -> Bool {
        MainActor.assumeIsolated { Self.show() }
        return false
    }
}
