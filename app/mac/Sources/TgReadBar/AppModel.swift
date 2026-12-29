import AppKit
import Observation
import ServiceManagement
import TgReadKit

@MainActor @Observable
final class AppModel {
    static let shared = AppModel()

    var snapshot = Snapshot(health: .connecting)
    var activity = Activity()
    // Не @State в окне: в SDK macOS 27 это макрос из Xcode, а собирать надо и с одними Command Line Tools
    var assistant = Assistant.claude
    var notice: String?
    var updateReady = false
    var starting = false
    var copied: Assistant?
    var launchAtLogin = SMAppService.mainApp.status == .enabled
    let uv = Assistant.findUV()
    let paths = Paths.standard
    /// Клиент и MCP-сервер лежат внутри приложения.
    let server = Bundle.main.resourceURL?.appending(path: "client/tg_read_mcp.py").path ?? ""

    private var watchers: [DispatchSourceFileSystemObject] = []
    private var pending: Task<Void, Never>?
    private var timer: Task<Void, Never>?

    var working: Bool { !activity.now.isEmpty }
    var menuSymbol: String { Words.menuSymbol(snapshot.health, working: working) }
    var summary: String { Words.summary(snapshot.health, activity.now) }

    /// Главный путь — изменения папок (чтение началось или закончилось, служба остановилась); опрос раз в минуту — ради
    /// связи с Telegram, о которой файлы не сообщают.
    func start() {
        guard timer == nil else { return }
        try? FileManager.default.createDirectory(
            at: paths.activity, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        timer = Task { [weak self] in
            while !Task.isCancelled {
                self?.watch()
                await self?.refresh()
                try? await Task.sleep(for: .seconds(60), tolerance: .seconds(20))
            }
        }
        NSWorkspace.shared.notificationCenter.addObserver(
            forName: NSWorkspace.didWakeNotification, object: nil, queue: .main
        ) { _ in MainActor.assumeIsolated { AppModel.shared.refreshSoon() } }
    }

    private func watch() {
        guard watchers.count < 2 else { return }
        watchers.forEach { $0.cancel() }
        watchers = [paths.activity, paths.run].compactMap { folder in
            let fd = open(folder.path, O_EVTONLY)
            guard fd >= 0 else { return nil }
            let source = DispatchSource.makeFileSystemObjectSource(
                fileDescriptor: fd, eventMask: [.write, .delete, .rename], queue: .main)
            source.setEventHandler { [weak source] in
                let gone = !(source?.data.isDisjoint(with: [.delete, .rename]) ?? true)
                MainActor.assumeIsolated {
                    if gone { AppModel.shared.watchers = [] }  // папку удалили: наблюдение вернёт следующий опрос
                    AppModel.shared.refreshSoon()
                }
            }
            source.setCancelHandler { close(fd) }
            source.resume()
            return source
        }
    }

    /// Несколько изменений подряд — один опрос.
    func refreshSoon() {
        pending?.cancel()
        pending = Task {
            try? await Task.sleep(for: .milliseconds(200))
            if !Task.isCancelled { await refresh() }
        }
    }

    func refresh() async {
        let paths = paths
        let (s, a, u) = await Task.detached {
            (Service.probe(paths), Activity.load(paths.activity), Service.updateReady(paths))
        }.value
        if s != snapshot { snapshot = s }
        if a != activity { activity = a }
        if u != updateReady { updateReady = u }
    }

    /// Запуск службы: единственное, что приложение делает с ней само. Ключ при этом читает она, окон не бывает.
    func startService() {
        guard !starting else { return }
        starting = true
        notice = nil
        let tool = paths.root.appending(path: "bin/tg-readd")
        Task {
            let ok = await Task.detached { () -> Bool in
                let p = Process()
                p.executableURL = tool
                p.arguments = ["kickstart"]
                p.standardInput = FileHandle.nullDevice
                p.standardOutput = FileHandle.nullDevice
                p.standardError = FileHandle.nullDevice
                guard (try? p.run()) != nil else { return false }
                p.waitUntilExit()
                return p.terminationStatus == 0
            }.value
            starting = false
            if !ok { notice = "Запустить не удалось. Причина записана в журнале." }
            await refresh()
        }
    }

    /// Шаги с паролем и QR-кодом — в окне Терминала: профили лежат в папке службы, изменить их без пароля нельзя.
    func terminal(_ step: Step) {
        notice = nil
        let file = paths.root.appending(path: "share/tg-read-\(step.rawValue).terminal")
        guard FileManager.default.fileExists(atPath: file.path) else {
            notice = Words.missing(step.rawValue, access: snapshot.status?.access)
            return
        }
        NSWorkspace.shared.open(file)
    }

    enum Step: String { case setup, login, reset, restart, access }

    func openLog() {
        NSWorkspace.shared.open(
            FileManager.default.homeDirectoryForCurrentUser.appending(path: "Library/Logs/tg-read/tg-readd.log"))
    }

    func copy(_ a: Assistant) {
        guard let uv else { return }
        // macOS открывает скачанное приложение из временной копии, пока его не перенесли: такой путь скоро пропадёт
        guard !server.contains("/AppTranslocation/") else {
            notice = "Сначала перенесите TG-Read в папку «Программы» и откройте оттуда."
            return
        }
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(a.config(uv: uv, server: server), forType: .string)
        copied = a
    }

    func setLaunchAtLogin(_ on: Bool) {
        do {
            if on { try SMAppService.mainApp.register() } else { try SMAppService.mainApp.unregister() }
        } catch {
            notice = "Настройка не сохранилась. Измените её в Системных настройках: Основные → Объекты входа."
        }
        launchAtLogin = SMAppService.mainApp.status == .enabled
    }
}
