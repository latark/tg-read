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
                Reading(
                    pid: 1, cmd: "history", chat: "Дача", by: "Claude Code", why: "Собираю договорённости о поездке",
                    account: "main", folder: NSHomeDirectory() + "/projects/dacha",
                    session: "00000000-0000-0000-0000-000000000000", started: t - 400, ended: t - 390, ok: true),
                Reading(pid: 5, cmd: "search", by: "Codex", started: t - 800, ended: t - 790, ok: true),
                Reading(
                    pid: 2, cmd: "history", chat: "Дача", by: "Claude", started: t - 7300, ended: t - 7200,
                    ok: false),
                Reading(pid: 3, cmd: "unread", started: t - 90000, ended: t - 89990, ok: true),
            ]
            let reading = Reading(pid: 4, cmd: "history", chat: "Соседи по дому", by: "Claude", started: t - 5)
            let accounts = """
                [{"name":"main","account":"Анна","username":"anna_example","default":true,"online":true},
                {"name":"work","account":"Анна","username":"anna_work","default":false,"online":false},
                {"name":"shop","account":"Магазин «Ромашка» на Большой Садовой, заказы","username":"","online":true,
                "auth_lost":{"error":"X"}}]
                """
            func service(_ access: String, telethon: String = #","telethon":"1""#) -> ServiceStatus? {
                let json =
                    #"{"started":1,"online":true,"ready_at":1,"access":"\#(access)"\#(telethon),"accounts":\#(accounts)}"#
                return try? JSONDecoder().decode(ServiceStatus.self, from: Data(json.utf8))
            }
            let old =
                #"{"started":1,"online":true,"accounts":[{"name":"main","account":"Анна"},{"name":"work","account":"Анна"}]}"#
            let status = service("read")
            let many = (0..<1000).map { i in
                Reading(
                    pid: Int32(i), cmd: "history", chat: "Чат \(i)", by: "Codex", started: t - Double(i) * 600,
                    ended: t - Double(i) * 600, ok: true)
            }
            let ready = Snapshot(health: .ready, status: status)
            let scenes: [(String, Snapshot, Activity)] = [
                ("history", ready, Activity(now: [reading], recent: recent)),
                ("history-empty", ready, Activity()),
                ("history-many", ready, Activity(recent: many)),
                ("ready", Snapshot(health: .ready, status: status), Activity(now: [reading], recent: recent)),
                ("look-write", Snapshot(health: .ready, status: status, chosen: "work"), Activity(recent: recent)),
                ("look-full", Snapshot(health: .ready, status: status, chosen: "gone"), Activity(recent: recent)),
                ("write", Snapshot(health: .ready, status: service("write")), Activity(recent: recent)),
                ("full", Snapshot(health: .ready, status: service("full")), Activity(recent: recent)),
                (
                    "old-service",
                    Snapshot(
                        health: .ready, status: try? JSONDecoder().decode(ServiceStatus.self, from: Data(old.utf8))),
                    Activity(recent: recent)
                ),
                ("restarting", Snapshot(health: .connecting), Activity(recent: recent)),
                ("first", Snapshot(health: .neverStarted), Activity()),
                ("gave-up", Snapshot(health: .gaveUp), Activity(recent: recent)),
                ("logged-out", Snapshot(health: .loggedOut), Activity(recent: recent)),
                ("offline", Snapshot(health: .offline(since: t - 700), status: status), Activity(recent: recent)),
            ]
            let model = AppModel.shared
            let models = [
                Model(id: .claude, state: .connected), Model(id: .desktop, state: .available),
                Model(id: .codex, state: .available),
                Model(id: .antigravity, state: .available),
                Model(
                    id: .gemini, state: .conflict,
                    note:
                        "В ~/.gemini/settings.json уже есть другой сервер с именем tg-read. Уберите его, если он не нужен."
                ),
                Model(id: .kimi, state: .missing),
            ]
            let noGemini = models.filter { $0.state != .conflict && $0.id != .antigravity && $0.id != .kimi }
            model.justConnected = [.claude]
            for dark in [false, true] {
                app.appearance = NSAppearance(named: dark ? .darkAqua : .aqua)
                for (name, snapshot, activity) in scenes
                where !dark || ["ready", "write", "full", "history"].contains(name) {
                    (model.snapshot, model.activity) = (snapshot, activity)
                    model.models =
                        name == "first"
                        ? noGemini + [Model(id: .antigravity, state: .missing), Model(id: .kimi, state: .missing)]
                        : models
                    model.updateReady = name == "offline"
                    model.tab = name.hasPrefix("history") ? .history : .overview
                    model.opened = name == "history" ? recent[0].id : nil
                    model.copied = name == "history" && dark ? recent[0].id : nil
                    model.viewed = name == "look-write" ? .write : name == "look-full" ? .full : nil
                    model.changing = name == "restarting" || (name == "full" && !dark) ? .full : nil
                    model.accessNotice = name == "write" && !dark ? Words.accessFailed : nil
                    let size = NSRect(x: -20000, y: -20000, width: 560, height: 1500)
                    let window = NSWindow(contentRect: size, styleMask: [.titled], backing: .buffered, defer: false)
                    let host = NSHostingView(
                        rootView: MainWindow(model: model).background(Color(nsColor: .windowBackgroundColor)))
                    window.appearance = app.appearance
                    window.contentView = host
                    let begun = Date()
                    window.orderFrontRegardless()
                    RunLoop.main.run(until: Date().addingTimeInterval(0.8))
                    guard let rep = host.bitmapImageRepForCachingDisplay(in: host.bounds) else { continue }
                    host.cacheDisplay(in: host.bounds, to: rep)
                    let file = dir.appending(path: "\(name)\(dark ? "-dark" : "").png")
                    try? rep.representation(using: .png, properties: [:])?.write(to: file)
                    print(file.path, String(format: "%.2f", -begun.timeIntervalSinceNow))
                    window.close()
                }
            }
        }
    }
#endif
