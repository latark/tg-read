import AppKit
import Observation
import ServiceManagement
import TgReadKit

@MainActor @Observable
final class AppModel {
    static let shared = AppModel()

    var snapshot = Snapshot(health: .connecting)
    var activity = Activity()
    var notice: String?
    var updateReady = false
    var starting = false
    var changing: AccessMode?
    /// Режим, который человек рассматривает, ещё не включив; nil — тот, что включён.
    // Не @State в окне: в SDK macOS 27 это макрос из Xcode, а собирать надо и с одними Command Line Tools
    var viewed: AccessMode?
    var accessNotice: String?
    var accountNotice: String?
    var tab = Tab.overview
    /// Сколько строк «Истории» показано: тысяча сразу открывалась бы секунды.
    var shown = page
    static let page = 100
    /// Чтение с открытыми подробностями и то, чью команду скопировали.
    var opened: Reading.ID?
    var copied: Reading.ID?
    var models: [Model]?
    var modelsFailed = false
    var connecting: Model.ID?
    var justConnected: Set<Model.ID> = []
    var modelNotice: String?
    var launchAtLogin = SMAppService.mainApp.status == .enabled
    let paths = Paths.standard
    let connector = Bundle.main.resourceURL?.appending(path: "client/tg_connect.py").path ?? ""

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

    func toggleDetails(_ r: Reading) {
        opened = opened == r.id ? nil : r.id
        copied = nil
    }

    func copy(_ r: Reading) {
        guard let command = r.resume else { return }
        NSPasteboard.general.clearContents()
        if NSPasteboard.general.setString(command, forType: .string) { copied = r.id }
    }

    /// Запуск службы. Ключ при этом читает она, окон не бывает.
    func startService() {
        guard !starting else { return }
        starting = true
        notice = nil
        let tool = paths.root.appending(path: "bin/tg-readd")
        Task {
            let ok = await Self.run(tool.path, ["kickstart"]).code == 0
            starting = false
            if !ok { notice = "Запустить не удалось. Причина записана в журнале." }
            await refresh()
        }
    }

    /// Программа без окна терминала: код выхода и вывод. Не запустилась — код -1.
    private static func run(_ tool: String, _ arguments: [String]) async -> (code: Int32, out: Data, errors: String) {
        await Task.detached {
            let p = Process()
            let (out, errors) = (Pipe(), Pipe())
            p.executableURL = URL(filePath: tool)
            p.arguments = arguments
            p.standardInput = FileHandle.nullDevice
            (p.standardOutput, p.standardError) = (out, errors)
            guard (try? p.run()) != nil else { return (-1, Data(), "") }
            let text = out.fileHandleForReading.readDataToEndOfFile()  // вывод короткий: в канал он помещается весь
            let problem = errors.fileHandleForReading.readDataToEndOfFile()
            p.waitUntilExit()
            return (p.terminationStatus, text, String(decoding: problem, as: UTF8.self))
        }.value
    }

    /// Основной аккаунт. Службе знать о нём не нужно: выбор читает tg_read.py при каждом запуске.
    func setMain(_ name: String) {
        do {
            try MainAccount.save(name, paths)
            snapshot.chosen = name
            accountNotice = nil
        } catch {
            accountNotice = Words.accountMainFailed
        }
    }

    var access: AccessMode { AccessMode(service: snapshot.status?.access) }

    /// Показать, что входит в режим. Сам режим не меняется.
    func look(at mode: AccessMode) {
        viewed = mode
        accessNotice = nil
    }

    /// Смена режима: согласие человека — пароль администратора в системном окне, режим записывает root. Отмена ничего не меняет.
    func setAccess(_ mode: AccessMode) {
        guard changing == nil, let status = snapshot.status, status.canSwitchAccess, mode != access else { return }
        changing = mode
        accessNotice = nil
        let tool = paths.root.appending(path: "bin/tg-readd").path
        Task {
            let r = await Self.run("/usr/bin/osascript", ["-e", mode.script])
            switch AccessMode.outcome(code: r.code, errors: r.errors) {
            case .saved:
                if await Self.run(tool, ["apply-access"]).code != 0 { accessNotice = Words.accessNotApplied }
            case .cancelled: break
            case .failed: accessNotice = Words.accessFailed
            }
            await refresh()
            if viewed == access { viewed = nil }
            changing = nil
        }
    }

    /// Какие программы установлены и подключены.
    func loadModels() async {
        guard FileManager.default.fileExists(atPath: connector) else { return }
        let r = await connect(["list", "--json"])
        let found = r.code == 0 ? Model.list(r.out) : nil
        modelsFailed = found == nil
        if let found, found != models { models = found }
    }

    func setModel(_ id: Model.ID, connected: Bool) {
        guard connecting == nil else { return }
        connecting = id
        modelNotice = nil
        Task {
            let r = await connect([connected ? "add" : "remove", id.rawValue])
            if r.code != 0 {
                let line = r.errors.split(separator: "\n").last.map(String.init) ?? ""
                modelNotice = r.code == 1 && !line.isEmpty ? line : Words.modelFailed
            }
            if connected, r.code == 0 { justConnected.insert(id) } else { justConnected.remove(id) }
            await loadModels()
            connecting = nil
        }
    }

    private func connect(_ arguments: [String]) async -> (code: Int32, out: Data, errors: String) {
        // Без инструментов Apple /usr/bin/python3 — заглушка, и она открывает окно установки
        let tools = ["/Library/Developer/CommandLineTools/usr/bin/python3", "/Applications/Xcode.app"]
        guard tools.contains(where: FileManager.default.fileExists(atPath:)) else { return (-1, Data(), "") }
        return await Self.run("/usr/bin/python3", ["-I", connector] + arguments)
    }

    /// Шаги с паролем и QR-кодом — в окне Терминала: профили лежат в папке службы, изменить их без пароля нельзя.
    func terminal(_ step: Step) {
        notice = nil
        let file = paths.root.appending(path: "share/tg-read-\(step.rawValue).terminal")
        guard FileManager.default.fileExists(atPath: file.path) else {
            notice = Words.stepMissing
            return
        }
        NSWorkspace.shared.open(file)
    }

    enum Tab { case overview, history }

    enum Step: String { case setup, login, reset, restart }

    func openLog() {
        NSWorkspace.shared.open(
            FileManager.default.homeDirectoryForCurrentUser.appending(path: "Library/Logs/tg-read/tg-readd.log"))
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
