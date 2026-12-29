import Foundation
import Testing

@testable import TgReadKit

private func temp() -> URL {
    let url = FileManager.default.temporaryDirectory.appending(path: "tgk-\(UUID().uuidString.prefix(8))")
    try? FileManager.default.createDirectory(at: url, withIntermediateDirectories: true)
    return url
}

private func paths(_ dir: URL, state: String?, installed: Bool = true) throws -> Paths {
    let agent = dir.appending(path: "agent.plist")
    if installed { try Data().write(to: agent) }
    try state.map { try Data($0.utf8).write(to: dir.appending(path: "state.json")) }
    return Paths(run: dir, activity: dir, agent: agent, root: dir)
}

private func status(_ json: String) throws -> ServiceStatus {
    try JSONDecoder().decode(ServiceStatus.self, from: Data(json.utf8))
}

@Test func stoppedServiceIsNotAsked() throws {
    // Подключение к сокету подняло бы остановленную службу
    let states: [(String?, Bool, Health)] = [
        (nil, false, .notInstalled), (nil, true, .neverStarted),
        (#"{"running":false,"last_stop":"команда stop"}"#, true, .stopped("команда stop")),
        (#"{"running":true,"pid":5}"#, true, .stopped(nil)),  // процесс умер, не записав остановку
        (#"{"running":false,"gave_up":true}"#, true, .gaveUp),
        (#"{"running":false,"last_stop":"команда stop","logged_out":true}"#, true, .loggedOut),
        (#"{"running":false,"auth_lost_by":{"work":{"error":"X","at":1.5}}}"#, true, .needsLogin(["work"])),
    ]
    for (state, installed, expected) in states {
        var asked = false
        let p = try paths(temp(), state: state, installed: installed)
        let got = Service.probe(p, alive: { _ in false }) { _ in
            asked = true
            return nil
        }
        #expect(got.health == expected)
        #expect(!asked)
    }
}

@Test func runningServiceAnswers() throws {
    let p = try paths(temp(), state: #"{"running":true,"pid":5}"#)
    #expect(Service.probe(p, alive: { _ in true }, ask: { _ in nil }).health == .silent)
    let reply = Data(#"{"id":0,"status":{"started":1,"online":true,"ready_at":2,"pid":5,"stats":{"calls":1}}}"#.utf8)
    #expect(Service.probe(p, alive: { _ in true }, ask: { _ in reply }).health == .ready)
}

@Test func healthFromStatus() throws {
    #expect(Service.health(try status(#"{"started":1,"online":false}"#)) == .connecting)
    #expect(
        Service.health(try status(#"{"started":1,"online":false,"ready_at":1,"offline_since":7}"#))
            == .offline(since: 7))
    let one =
        #"{"started":1,"online":true,"ready_at":1,"accounts":[{"name":"main"},{"name":"work","auth_lost":{"error":"X"}}]}"#
    #expect(Service.health(try status(one)) == .needsLogin(["work"]))
}

@Test func accessMode() throws {
    #expect(try status(#"{"started":1,"access":"write"}"#).access == "write")
    #expect(try status(#"{"started":1}"#).access == nil)
    #expect(Words.access(nil).title == "Только чтение")
    #expect(Words.access("admin").title == "Только чтение")
    #expect(Words.access("write").title == "Чтение и сообщения")
    #expect(Words.access("full").title == "Полный доступ")
    #expect(Words.missing("access", access: "read").contains("ещё раз"))
    #expect(Words.missing("access", access: nil).contains("новая версия"))
    #expect(Words.missing("login", access: "read").contains("новая версия"))
}

@Test func realSocket() async throws {
    let path = "/tmp/tgk-\(UUID().uuidString.prefix(8)).sock"
    let server = Process()
    server.executableURL = URL(filePath: "/usr/bin/nc")
    server.arguments = ["-lU", path]
    let (input, output) = (Pipe(), Pipe())
    (server.standardInput, server.standardOutput) = (input, output)
    try server.run()
    defer {
        server.terminate()
        unlink(path)
    }
    for _ in 0..<100 where !FileManager.default.fileExists(atPath: path) {
        try await Task.sleep(for: .milliseconds(50))
    }
    input.fileHandleForWriting.write(Data("{\"status\":{\"started\":1}}\n".utf8))
    let reply = Service.askStatus(socket: path, timeout: 10)
    #expect(reply == Data("{\"status\":{\"started\":1}}\n".utf8))
    #expect(output.fileHandleForReading.availableData == Data("{\"op\":\"status\",\"id\":0}\n".utf8))
    #expect(Service.askStatus(socket: "/tmp/нет-такого.sock") == nil)
}

@Test func activityFolder() throws {
    let dir = temp()
    let item = { (pid: Int, end: String) in
        #"{"pid":\#(pid),"cmd":"history","chat":"Дача","by":"Codex","started":\#(pid)\#(end)}"#
    }
    try Data(item(7, "").utf8).write(to: dir.appending(path: "7.json"))
    try Data(item(8, "").utf8).write(to: dir.appending(path: "8.json"))  // этот процесс уже мёртв
    try Data("{".utf8).write(to: dir.appending(path: "9.json"))
    let recent = "{\"recent\":[\(item(1, #","ended":2,"ok":true"#)),\(item(3, #","ended":4,"ok":false"#))]}"
    try Data(recent.utf8).write(to: dir.appending(path: "recent.json"))
    let a = Activity.load(dir) { $0 == 7 }
    #expect(a.now.map(\.pid) == [7])
    #expect(a.recent.map(\.pid) == [3, 1])
    #expect(Activity.load(dir.appending(path: "нет")) == Activity())
}

@Test func words() {
    let now = Date(timeIntervalSince1970: 10_000)
    let r = Reading(pid: 1, cmd: "history", chat: "Дача", by: "Codex", started: 9_000, ended: 9_400, ok: false)
    #expect(Words.doing(r) == "Читает: «Дача»")
    #expect(Words.details(r, now: now) == "Codex · 10 мин назад · не удалось")
    #expect(Words.done(Reading(pid: 1, cmd: "новая", started: 1)) == "Чтение")
    #expect(Words.summary(.ready, [r]) == "Читает: «Дача»")
    #expect(Words.summary(.offline(since: nil), [r]) == "Нет связи с Telegram")
}

@Test func strangeTime() {
    #expect(Words.age(-1e300).hasSuffix(" дн"))
    #expect(Words.age(1e300) == "меньше минуты")
}

@Test func updateNotice() throws {
    let dir = temp()
    let p = Paths(run: dir, activity: dir.appending(path: "activity"), agent: dir, root: dir)
    try FileManager.default.createDirectory(at: dir.appending(path: "lib"), withIntermediateDirectories: true)
    try Data(#"{"commit":"a"}"#.utf8).write(to: dir.appending(path: "lib/build-info.json"))
    #expect(!Service.updateReady(p))
    for (check, expected) in [
        (#"{"notified":"","installed":"a","ready":"b"}"#, true),
        (#"{"notified":"b","installed":"a","ready":""}"#, false),
        (#"{"notified":"b","installed":"0","ready":"a"}"#, false),  // с тех пор обновили
        (#"{"notified":"b"}"#, false),
    ] {
        try Data(check.utf8).write(to: dir.appending(path: "update-check.json"))
        #expect(Service.updateReady(p) == expected)
    }
}

@Test func assistantConfigs() throws {
    let (uv, server) = ("/a b/uv", "/Applications/tg-read.app/x \"y\".py")
    for a in [Assistant.claude, .cursor, .vscode] {
        let root = try #require(
            JSONSerialization.jsonObject(with: Data(a.config(uv: uv, server: server).utf8))
                as? [String: [String: [String: Any]]])
        let entry = try #require(root[a == .vscode ? "servers" : "mcpServers"]?["tg-read"])
        #expect(entry["command"] as? String == uv)
        let args = try #require(entry["args"] as? [String])
        #expect(args.last == server)
        #expect(args.contains("--no-config"))
        #expect(args.drop { $0 != "--directory" }.dropFirst().first == "/Applications/tg-read.app")
    }
    let toml = Assistant.codex.config(uv: uv, server: server)
    #expect(toml.contains("command = \"/a b/uv\""))
    #expect(toml.contains(#"x \"y\".py"]"#))
}
