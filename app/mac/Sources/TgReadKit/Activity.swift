import Foundation

/// Одно чтение: идущее (<pid>.json) или законченное (recent.json). Пишет tg_read.py, папка activity в его кэше.
public struct Reading: Decodable, Equatable, Identifiable, Sendable {
    public let pid: Int32
    public let cmd: String
    public let chat: String
    public let by: String
    /// Зачем — со слов ассистента. nil — запись прежней версии tg-read: про запуск она знала меньше.
    public let why: String?
    public let account: String
    public let folder: String
    /// Чат ассистента, из которого запустили.
    public let session: String
    public let started: Double
    public let ended: Double?
    public let ok: Bool?
    /// Сколько одинаковых чтений подряд сложено в эту строку.
    public var times = 1
    /// Самое раннее из них: по нему строка остаётся той же, когда добавляется ещё одно.
    var first: String?

    public var id: String { first ?? "\(pid)-\(started)" }

    enum CodingKeys: String, CodingKey {
        case pid, cmd, chat, by, why, account, folder, session, started, ended, ok
    }

    public init(
        pid: Int32, cmd: String, chat: String = "", by: String = "", why: String? = "", account: String = "",
        folder: String = "", session: String = "", started: Double, ended: Double? = nil, ok: Bool? = nil
    ) {
        self.pid = pid
        self.cmd = cmd
        self.chat = chat
        self.by = by
        self.why = why
        self.account = account
        self.folder = folder
        self.session = session
        self.started = started
        self.ended = ended
        self.ok = ok
    }

    public init(from decoder: any Decoder) throws {
        let c = try decoder.container(keyedBy: CodingKeys.self)
        self.init(
            pid: try c.decode(Int32.self, forKey: .pid), cmd: try c.decode(String.self, forKey: .cmd),
            chat: try c.decode(String.self, forKey: .chat), by: try c.decode(String.self, forKey: .by),
            why: try c.decodeIfPresent(String.self, forKey: .why),
            account: try c.decodeIfPresent(String.self, forKey: .account) ?? "",
            folder: try c.decodeIfPresent(String.self, forKey: .folder) ?? "",
            session: try c.decodeIfPresent(String.self, forKey: .session) ?? "",
            started: try c.decode(Double.self, forKey: .started),
            ended: try c.decodeIfPresent(Double.self, forKey: .ended), ok: try c.decodeIfPresent(Bool.self, forKey: .ok)
        )
    }

    /// Команда Терминала, которая откроет чат ассистента. Файл мог испортиться, поэтому id проверяется ещё раз, а папка — в кавычках.
    public var resume: String? {
        guard session.wholeMatch(of: /[0-9A-Za-z][0-9A-Za-z\-]{7,63}/) != nil,
            !folder.unicodeScalars.contains(where: { $0.properties.generalCategory == .control })
        else { return nil }
        // По скалярам: апостроф со знаком ударения Swift считает другим символом, а оболочка — всё тем же апострофом
        let quoted = folder.unicodeScalars.map { $0 == "'" ? "'\\''" : String($0) }.joined()
        let go = folder.unicodeScalars.first == "/" ? "cd '\(quoted)' && " : ""
        switch by {
        case "Claude Code": return go.isEmpty ? nil : "\(go)claude -r \(session)"  // чат ищется только в своей папке
        case "Codex": return "\(go)codex resume \(session)"
        default: return nil
        }
    }

    /// Удачные проверки связи и аккаунтов — не чтения. Новые версии tg-read их не записывают, прежние записывали.
    var isCheck: Bool { ok == true && ["status", "accounts"].contains(cmd) }

    func same(_ r: Reading) -> Bool {
        cmd == r.cmd && chat == r.chat && by == r.by && why == r.why && account == r.account && folder == r.folder
            && session == r.session && ok == r.ok
    }
}

public struct Activity: Equatable, Sendable {
    public var now: [Reading] = []
    public var recent: [Reading] = []  // сначала новые

    public init(now: [Reading] = [], recent: [Reading] = []) {
        self.now = now
        self.recent = recent
    }

    private struct Recent: Decodable { let recent: [Reading] }

    public static func load(_ folder: URL, alive: (Int32) -> Bool = isAlive) -> Activity {
        var out = Activity()
        let names = (try? FileManager.default.contentsOfDirectory(atPath: folder.path)) ?? []
        for name in names where name.hasSuffix(".json") {
            guard let data = try? Data(contentsOf: folder.appending(path: name)) else { continue }
            if name == "recent.json" {
                out.recent = folded(((try? JSONDecoder().decode(Recent.self, from: data))?.recent ?? []).reversed())
            } else if let r = try? JSONDecoder().decode(Reading.self, from: data), alive(r.pid) {
                out.now.append(r)
            }
        }
        out.now.sort { $0.started < $1.started }
        return out
    }

    /// Одинаковые чтения подряд — одной строкой: остаётся последнее.
    static func folded(_ all: [Reading]) -> [Reading] {
        var out: [Reading] = []
        for r in all where !r.isCheck {
            if let last = out.last, last.same(r) {
                out[out.count - 1].times += 1
                out[out.count - 1].first = r.id
            } else {
                out.append(r)
            }
        }
        return out
    }
}

public func isAlive(_ pid: Int32) -> Bool { pid > 0 && kill(pid, 0) == 0 }
