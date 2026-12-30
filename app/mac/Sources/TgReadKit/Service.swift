import Foundation

/// Ответ службы tg-read на запрос status — только нужные значку поля.
public struct ServiceStatus: Decodable, Equatable, Sendable {
    public struct AuthLost: Decodable, Equatable, Sendable { public let error: String? }

    public struct Account: Decodable, Equatable, Identifiable, Sendable {
        public let name: String
        public let account: String?
        public let username: String?
        public let isDefault: Bool?
        public let authLost: AuthLost?
        public let online: Bool?
        public let network: String?
        public var id: String { name }

        enum CodingKeys: String, CodingKey {
            case name, account, username, online, network
            case isDefault = "default"
            case authLost = "auth_lost"
        }
    }

    public let started: Double
    public let online: Bool?
    public let readyAt: Double?
    public let offlineSince: Double?
    public let lastOk: Double?
    public let network: String?
    public let accounts: [Account]?
    public let authLost: AuthLost?
    public let access: String?  // read, write или full; прежние версии службы поля не знают
    public let telethon: String?

    /// Служба прежней версии режим из окна не примет: ей нужен терминал. Узнаём её по полю, которое появилось вместе с этим умением.
    public var canSwitchAccess: Bool { telethon != nil }

    enum CodingKeys: String, CodingKey {
        case started, online, network, accounts, access, telethon
        case readyAt = "ready_at"
        case offlineSince = "offline_since"
        case lastOk = "last_ok"
        case authLost = "auth_lost"
    }
}

/// Файл state.json службы: запускалась ли она и почему остановилась.
public struct ServiceState: Decodable, Equatable, Sendable {
    public let running: Bool?
    public let pid: Int32?
    public let gaveUp: Bool?
    public let lastStop: String?
    public let loggedOut: Bool?
    public let lost: [String: ServiceStatus.AuthLost]?

    enum CodingKeys: String, CodingKey {
        case running, pid
        case lost = "auth_lost_by"
        case gaveUp = "gave_up"
        case lastStop = "last_stop"
        case loggedOut = "logged_out"
    }
}

public enum Health: Equatable, Sendable {
    case notInstalled
    case neverStarted  // служба стоит, но ни разу не работала: входа не было
    case loggedOut  // вышли сами, аккаунтов не осталось: запускать нечего
    case stopped(String?)
    case gaveUp
    case silent  // процесс есть, но не отвечает
    case connecting
    case needsLogin([String])  // Telegram не принимает эти аккаунты; остальные работают, если не все
    case offline(since: Double?)
    case ready

    public var isProblem: Bool { self != .ready && self != .connecting }
}

public struct Paths: Sendable {
    public var run: URL
    public var activity: URL
    public var agent: URL
    public var root: URL

    public init(run: URL, activity: URL, agent: URL, root: URL) {
        self.run = run
        self.activity = activity
        self.agent = agent
        self.root = root
    }

    public static var standard: Paths {
        let home = FileManager.default.homeDirectoryForCurrentUser
        return Paths(
            run: home.appending(path: "Library/Application Support/tg-read"),
            activity: home.appending(path: "Library/Caches/tg-read/activity"),
            agent: URL(filePath: "/Library/LaunchAgents/local.tg-read.daemon.plist"),
            root: URL(filePath: "/usr/local/opt/tg-readd"))
    }
}

public struct Snapshot: Equatable, Sendable {
    public var health: Health
    public var status: ServiceStatus?
    /// Аккаунт, который человек выбрал основным; его могли с тех пор убрать.
    public var chosen: String?

    public init(health: Health, status: ServiceStatus? = nil, chosen: String? = nil) {
        self.health = health
        self.status = status
        self.chosen = chosen
    }

    /// Основной аккаунт: выбранный человеком, а пока он не выбирал — первый в службе. nil — выбранного больше нет.
    public var mainAccount: String? {
        status?.accounts?.first { chosen == nil ? $0.isDefault == true : $0.name == chosen }?.name
    }

    /// Выбранного аккаунта больше нет: tg_read.py читает первый, а писать отказывается, пока человек не выберет другой.
    public var mainLost: Bool { chosen != nil && mainAccount == nil }

    /// Показывать ли у аккаунта кнопку «Сделать основным».
    public func canBeMain(_ a: ServiceStatus.Account) -> Bool {
        ((status?.accounts?.count ?? 0) > 1 || mainLost) && a.name != mainAccount && a.authLost == nil
    }
}

/// Основной аккаунт: одна строка в файле, который читает tg_read.py (MAIN_FILE).
public enum MainAccount {
    static func file(_ paths: Paths) -> URL { paths.run.appending(path: "main-account") }

    /// nil — человек не выбирал; пустая строка — выбирал, но файл не прочитать.
    public static func load(_ paths: Paths) -> String? {
        guard FileManager.default.fileExists(atPath: file(paths).path) else { return nil }
        let text = (try? String(contentsOf: file(paths), encoding: .utf8)) ?? ""
        return text.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    public static func save(_ name: String, _ paths: Paths) throws {
        try Data((name + "\n").utf8).write(to: file(paths), options: .atomic)
        try FileManager.default.setAttributes([.posixPermissions: 0o600], ofItemAtPath: file(paths).path)
    }
}

public enum Service {
    /// Сокет держит launchd, и подключение к нему поднимает остановившуюся службу. Поэтому спрашиваем только ту, что
    /// числится запущенной: значок наблюдает и сам ничего не запускает.
    public static func probe(
        _ paths: Paths, alive: (Int32) -> Bool = isAlive, ask: (String) -> Data? = { askStatus(socket: $0) }
    ) -> Snapshot {
        guard FileManager.default.fileExists(atPath: paths.agent.path) else { return Snapshot(health: .notInstalled) }
        guard let data = try? Data(contentsOf: paths.run.appending(path: "state.json")),
            let state = try? JSONDecoder().decode(ServiceState.self, from: data)
        else { return Snapshot(health: .neverStarted) }
        if state.gaveUp == true, state.loggedOut != true { return Snapshot(health: .gaveUp) }
        guard state.running == true, let pid = state.pid, alive(pid) else {
            if state.loggedOut == true { return Snapshot(health: .loggedOut) }
            if let lost = state.lost, !lost.isEmpty { return Snapshot(health: .needsLogin(lost.keys.sorted())) }
            return Snapshot(health: .stopped(state.lastStop))
        }
        struct Reply: Decodable { let status: ServiceStatus }
        guard let reply = ask(paths.run.appending(path: "tg-readd.sock").path),
            let status = try? JSONDecoder().decode(Reply.self, from: reply).status
        else { return Snapshot(health: .silent) }
        return Snapshot(health: health(status), status: status, chosen: MainAccount.load(paths))
    }

    /// Вышла ли новая версия: так записала проверка обновлений (update_check.py), и с тех пор службу не обновляли.
    public static func updateReady(_ paths: Paths) -> Bool {
        struct Check: Decodable { let installed, ready: String }
        struct Build: Decodable { let commit: String }
        let check = paths.activity.deletingLastPathComponent().appending(path: "update-check.json")
        guard let a = try? Data(contentsOf: check), let c = try? JSONDecoder().decode(Check.self, from: a),
            let b = try? Data(contentsOf: paths.root.appending(path: "lib/build-info.json")),
            let build = try? JSONDecoder().decode(Build.self, from: b)
        else { return false }
        return !c.ready.isEmpty && c.installed == build.commit
    }

    public static func health(_ s: ServiceStatus) -> Health {
        let accounts = s.accounts ?? []
        let lost = accounts.filter { $0.authLost != nil }.map(\.name)
        if !lost.isEmpty { return .needsLogin(lost) }
        if s.authLost != nil { return .needsLogin([]) }
        if s.online ?? (s.readyAt != nil) { return .ready }
        return s.readyAt == nil && s.lastOk == nil ? .connecting : .offline(since: s.offlineSince)
    }

    /// Один запрос status по сокету Unix; нет ответа за timeout — nil.
    public static func askStatus(socket path: String, timeout: Int = 3) -> Data? {
        let fd = socket(AF_UNIX, SOCK_STREAM, 0)
        guard fd >= 0 else { return nil }
        defer { close(fd) }
        var limit = timeval(tv_sec: timeout, tv_usec: 0)
        var on: Int32 = 1
        setsockopt(fd, SOL_SOCKET, SO_RCVTIMEO, &limit, socklen_t(MemoryLayout<timeval>.size))
        setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &limit, socklen_t(MemoryLayout<timeval>.size))
        setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &on, socklen_t(MemoryLayout<Int32>.size))
        var address = sockaddr_un()
        address.sun_family = sa_family_t(AF_UNIX)
        let bytes = Array(path.utf8)
        guard bytes.count < MemoryLayout.size(ofValue: address.sun_path) else { return nil }
        withUnsafeMutableBytes(of: &address.sun_path) { $0.copyBytes(from: bytes) }
        let connected = withUnsafePointer(to: &address) {
            $0.withMemoryRebound(to: sockaddr.self, capacity: 1) {
                connect(fd, $0, socklen_t(MemoryLayout<sockaddr_un>.size))
            }
        }
        guard connected == 0 else { return nil }
        let request = Array("{\"op\":\"status\",\"id\":0}\n".utf8)
        guard send(fd, request, request.count, 0) == request.count else { return nil }
        var reply = Data()
        var chunk = [UInt8](repeating: 0, count: 65536)
        while reply.count < 4_000_000 {
            let n = recv(fd, &chunk, chunk.count, 0)
            guard n > 0 else { return nil }
            reply.append(contentsOf: chunk[0..<n])
            if reply.last == 0x0A { return reply }
        }
        return nil
    }
}
