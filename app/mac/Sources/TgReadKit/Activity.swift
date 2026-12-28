import Foundation

/// Одно чтение: идущее (<pid>.json) или законченное (recent.json). Пишет tg_read.py, папка activity в его кэше.
public struct Reading: Decodable, Equatable, Identifiable, Sendable {
    public let pid: Int32
    public let cmd: String
    public let chat: String
    public let by: String
    public let started: Double
    public let ended: Double?
    public let ok: Bool?

    public var id: String { "\(pid)-\(started)" }

    public init(
        pid: Int32, cmd: String, chat: String = "", by: String = "", started: Double, ended: Double? = nil,
        ok: Bool? = nil
    ) {
        self.pid = pid
        self.cmd = cmd
        self.chat = chat
        self.by = by
        self.started = started
        self.ended = ended
        self.ok = ok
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
                out.recent = ((try? JSONDecoder().decode(Recent.self, from: data))?.recent ?? []).reversed()
            } else if let r = try? JSONDecoder().decode(Reading.self, from: data), alive(r.pid) {
                out.now.append(r)
            }
        }
        out.now.sort { $0.started < $1.started }
        return out
    }
}

public func isAlive(_ pid: Int32) -> Bool { pid > 0 && kill(pid, 0) == 0 }
