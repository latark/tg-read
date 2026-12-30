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

    var finished: Double { ended ?? started }
    /// Предел: время в испорченном файле может быть любым, а календарь рассчитан на обычные даты.
    var date: Date { Date(timeIntervalSince1970: min(max(0, finished), 1e11)) }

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

    private struct Recent: Decodable { let recent: [Item] }
    /// Одна испорченная запись не скрывает остальные.
    private struct Item: Decodable {
        let reading: Reading?
        init(from decoder: any Decoder) { reading = try? Reading(from: decoder) }
    }

    /// Столько дней видно в «Истории»; старше tg_read.py удаляет при следующем чтении.
    public static let days = 7

    public static func load(_ folder: URL, now: Date = Date(), alive: (Int32) -> Bool = isAlive) -> Activity {
        var out = Activity()
        let names = (try? FileManager.default.contentsOfDirectory(atPath: folder.path)) ?? []
        for name in names where name.hasSuffix(".json") {
            guard let data = try? Data(contentsOf: folder.appending(path: name)) else { continue }
            if name == "recent.json" {
                let all = (try? JSONDecoder().decode(Recent.self, from: data))?.recent ?? []
                let time = now.timeIntervalSince1970
                let range = (time - Double(days) * 86400)...(time + 86400)  // позже — часы компьютера переводили
                out.recent = folded(
                    all.compactMap(\.reading).filter { range.contains($0.finished) }.sorted {
                        $0.finished > $1.finished
                    })
            } else if let r = try? JSONDecoder().decode(Reading.self, from: data), alive(r.pid) {
                out.now.append(r)
            }
        }
        out.now.sort { $0.started < $1.started }
        return out
    }

    /// Чтения одного дня.
    public struct Day: Identifiable, Sendable {
        public let id: Date
        public var readings: [Reading]
    }

    public func byDay(_ calendar: Calendar = .current, first count: Int = .max) -> [Day] {
        var out: [Day] = []
        for r in recent.prefix(count) {
            let day = calendar.startOfDay(for: r.date)
            if out.last?.id == day {
                out[out.count - 1].readings.append(r)
            } else {
                out.append(Day(id: day, readings: [r]))
            }
        }
        return out
    }

    /// Одинаковые чтения подряд за один день — одной строкой: остаётся последнее.
    static func folded(_ all: [Reading], _ calendar: Calendar = .current) -> [Reading] {
        var out: [Reading] = []
        for r in all where !r.isCheck {
            if let last = out.last, last.same(r), calendar.isDate(last.date, inSameDayAs: r.date) {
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
