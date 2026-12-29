#if DEBUG
    import AppKit
    import SwiftUI
    import TgReadKit

    /// Снимки окна на выдуманных данных: `swift run TgReadBar --snapshots <папка>`. Службы и чатов не касается.
    enum Snapshots {
        static var requested: URL? {
            let a = CommandLine.arguments
            guard let i = a.firstIndex(of: "--snapshots"), i + 1 < a.count else { return nil }
            return URL(filePath: a[i + 1])
        }

        @MainActor static func run(_ dir: URL) {
            let app = NSApplication.shared
            app.setActivationPolicy(.accessory)
            try? FileManager.default.createDirectory(at: dir, withIntermediateDirectories: true)
            let t = Date().timeIntervalSince1970
            let recent = [
                Reading(pid: 1, cmd: "search", by: "Codex", started: t - 400, ended: t - 390, ok: true),
                Reading(
                    pid: 2, cmd: "history", chat: "Дача", by: "Claude Desktop", started: t - 7300, ended: t - 7200,
                    ok: false),
                Reading(pid: 3, cmd: "unread", started: t - 90000, ended: t - 89990, ok: true),
            ]
            let reading = Reading(pid: 4, cmd: "history", chat: "Соседи по дому", by: "Claude Desktop", started: t - 5)
            let json = """
                {"started":1,"online":true,"ready_at":1,"access":"write","accounts":[{"name":"main","account":"Анна","online":true},
                {"name":"work","account":"Анна, работа","online":true}]}
                """
            let status = try? JSONDecoder().decode(ServiceStatus.self, from: Data(json.utf8))
            let scenes: [(String, Snapshot, Activity)] = [
                ("ready", Snapshot(health: .ready, status: status), Activity(now: [reading], recent: recent)),
                ("first", Snapshot(health: .neverStarted), Activity()),
                ("gave-up", Snapshot(health: .gaveUp), Activity(recent: recent)),
                ("logged-out", Snapshot(health: .loggedOut), Activity(recent: recent)),
                ("offline", Snapshot(health: .offline(since: t - 700), status: status), Activity(recent: recent)),
            ]
            let model = AppModel.shared
            for dark in [false, true] {
                app.appearance = NSAppearance(named: dark ? .darkAqua : .aqua)
                for (name, snapshot, activity) in scenes where !dark || name == "ready" {
                    (model.snapshot, model.activity) = (snapshot, activity)
                    model.updateReady = name == "offline"
                    let size = NSRect(x: -20000, y: -20000, width: 560, height: 780)
                    let window = NSWindow(contentRect: size, styleMask: [.titled], backing: .buffered, defer: false)
                    let host = NSHostingView(
                        rootView: MainWindow(model: model).background(Color(nsColor: .windowBackgroundColor)))
                    window.contentView = host
                    window.orderFrontRegardless()
                    RunLoop.main.run(until: Date().addingTimeInterval(0.8))
                    guard let rep = host.bitmapImageRepForCachingDisplay(in: host.bounds) else { continue }
                    host.cacheDisplay(in: host.bounds, to: rep)
                    let file = dir.appending(path: "\(name)\(dark ? "-dark" : "").png")
                    try? rep.representation(using: .png, properties: [:])?.write(to: file)
                    print(file.path)
                    window.close()
                }
            }
        }
    }
#endif
